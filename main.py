import discord
from discord.ext import commands
import asyncio
import os
import sys
import time
import traceback
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

from utils.logger import log
from utils.exceptions import ConfigurationError, UserFacingError
from utils.ui import ErrorEmbed
from utils.validator import validate_environment
from utils.i18n import i18n
from utils.tasks import task_manager
from utils.davey_shim import ensure_davey_loaded
from services.music_service import ensure_opus_loaded
from database import db

# Initialize low-level voice protocols
ensure_davey_loaded()
ensure_opus_loaded()

class SyncInkRadioBot(commands.Bot):
    def __init__(self, enable_presences: bool = True):
        self.start_time: float = time.time()
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True
        intents.guilds = True
        intents.voice_states = True
        if enable_presences:
            intents.presences = True
        
        super().__init__(
            command_prefix="?",
            intents=intents,
            help_command=None,
            case_insensitive=True
        )
        
    async def setup_hook(self):
        """Initializes dependencies, DB, background tasks, and loads cogs."""
        log.info("Setting up SyncInk Radio Engine...")
        
        # Load localizations
        i18n.load_locales()
        
        # Connect to Database (PostgreSQL or local SQLite)
        try:
            await db.connect()
        except Exception as e:
            log.critical(f"Failed to connect to database: {e}")
            sys.exit(1)

        # Clean old rollback backups (>30 days) on startup and every 24 hours
        try:
            from services.backup_service import cleanup_old_backups

            async def _daily_backup_cleanup():
                await asyncio.to_thread(cleanup_old_backups, None, 30)

            task_manager.start("backup_cleanup", _daily_backup_cleanup, interval=86400)
        except Exception as be:
            log.warning(f"Could not initialize 30-day backup cleanup task: {be}")

        # Start embedded Unified Dashboard and OAuth Web Server
        try:
            from services.web import start_web_server
            await start_web_server(bot=self)
        except Exception as e:
            log.warning(f"Could not start Unified Dashboard web server: {e}")

        # Load Cogs dynamically from cogs/
        cogs_dir = os.path.join(os.path.dirname(__file__), "cogs")
        if os.path.exists(cogs_dir):
            for filename in os.listdir(cogs_dir):
                if filename.endswith(".py") and not filename.startswith("__"):
                    cog_name = f"cogs.{filename[:-3]}"
                    try:
                        await self.load_extension(cog_name)
                        log.info(f"Loaded extension: {cog_name}")
                    except Exception as e:
                        log.error(f"Failed to load extension {cog_name}: {e}")
                        traceback.print_exc()

        # Application Slash Command Tree Synchronization
        try:
            target_guild_raw = os.getenv("TARGET_GUILD_ID") or os.getenv("DISCORD_GUILD_ID")
            if target_guild_raw and target_guild_raw.strip():
                target_guild_id = int(target_guild_raw.strip())
                target_guild = discord.Object(id=target_guild_id)
                self.tree.copy_global_to(guild=target_guild)
                synced_guild = await self.tree.sync(guild=target_guild)
                log.info(f"Instantly synced {len(synced_guild)} slash commands to target guild ({target_guild_id}).")
            
            synced_global = await self.tree.sync()
            log.info(f"Globally synced {len(synced_global)} slash commands.")
        except Exception as e:
            log.warning(f"Failed to sync slash commands: {e}")

    async def on_message(self, message: discord.Message):
        """Global message processor; ignores DMs and bots."""
        if message.guild is None or message.author.bot:
            return
        await self.process_commands(message)

    async def on_ready(self):
        log.info(f"Logged in as {self.user} (ID: {self.user.id})")
        log.info("SyncInk Radio Platform is online and ready.")
        try:
            from utils.emoji_manager import EmojiManager
            await EmojiManager.sync_application_emojis(self)
        except Exception as ee:
            log.warning(f"EmojiManager sync error: {ee}")
        try:
            activity = discord.Activity(
                type=discord.ActivityType.listening,
                name="/play | SyncInk Radio • Audia AI"
            )
            await self.change_presence(status=discord.Status.online, activity=activity)
        except Exception as e:
            log.debug(f"Could not update presence: {e}")

    async def close(self):
        """Graceful shutdown handler."""
        log.info("Shutting down bot gracefully...")
        task_manager.cancel_all()
        try:
            from services.web import stop_web_server
            await stop_web_server()
        except Exception:
            pass
        await db.close()
        await super().close()

    async def on_command_error(self, ctx: commands.Context, error: commands.CommandError):
        """Global error handler for prefix commands."""
        if ctx.guild is None:
            return

        if isinstance(error, commands.CommandNotFound):
            return

        if isinstance(error, (commands.MissingPermissions, commands.NotOwner)):
            await ctx.send(embed=ErrorEmbed("You do not have permission to execute this command."), delete_after=5)
            return

        if isinstance(error, commands.CheckFailure):
            return
            
        if hasattr(error, 'original') and isinstance(error.original, UserFacingError):
            await ctx.send(embed=ErrorEmbed(error.original.message))
            return

        log.error(f"Exception in command {ctx.command}: {error}")
        traceback.print_exception(type(error), error, error.__traceback__)
        try:
            await ctx.send(embed=ErrorEmbed(i18n.get("error_generic")))
        except discord.HTTPException:
            pass

def main():
    validate_environment()
    token = os.getenv("DISCORD_TOKEN")
    data_dir = os.path.join(os.path.dirname(__file__), "data")
    os.makedirs(data_dir, exist_ok=True)
    pid_file = os.path.join(data_dir, "bot.pid")
    try:
        with open(pid_file, "w", encoding="utf-8") as pf:
            pf.write(str(os.getpid()))
    except OSError:
        pass

    def run_bot(enable_presences: bool):
        bot = SyncInkRadioBot(enable_presences=enable_presences)
        
        @bot.tree.error
        async def on_app_command_error(interaction: discord.Interaction, error: discord.app_commands.AppCommandError):
            if hasattr(error, 'original') and isinstance(error.original, UserFacingError):
                if not interaction.response.is_done():
                    await interaction.response.send_message(embed=ErrorEmbed(error.original.message), ephemeral=True)
                return
                
            orig = getattr(error, 'original', error)
            if isinstance(orig, discord.errors.NotFound) and orig.code == 10062:
                return

            if isinstance(error, discord.app_commands.CheckFailure) or isinstance(orig, discord.app_commands.CheckFailure):
                return

            cog = interaction.command.binding if interaction.command else None
            if cog and hasattr(cog, "cog_app_command_error"):
                return

            log.error(f"Exception in app command {ctx.command if hasattr(interaction, 'command') else interaction}: {error}") if False else log.error(f"Exception in app command {interaction.command}: {error}")
            traceback.print_exception(type(error), error, error.__traceback__)

            try:
                from utils.emojis import Emojis, format_discord_emojis
                err_msg = format_discord_emojis(
                    f"### {Emojis.REFUSED} Something went wrong while running the command, "
                    "please try again or contact server administrator on "
                    "https://discord.com/channels/1520457643842342912/1520460764937322566"
                )
                err_embed = discord.Embed(description=err_msg, color=0xED4245)
                if interaction.response.is_done():
                    await interaction.followup.send(embed=err_embed, ephemeral=True)
                else:
                    await interaction.response.send_message(embed=err_embed, ephemeral=True)
            except discord.HTTPException:
                pass

        bot.run(token, log_handler=None)

    try:
        run_bot(enable_presences=True)
    except discord.errors.PrivilegedIntentsRequired:
        log.warning("Privileged Presence Intent is not enabled in Discord Developer Portal. Running with standard intents...")
        run_bot(enable_presences=False)
    finally:
        try:
            if os.path.isfile(pid_file):
                with open(pid_file, "r", encoding="utf-8") as pf:
                    recorded = pf.read().strip()
                if recorded == str(os.getpid()):
                    os.remove(pid_file)
        except OSError:
            pass

if __name__ == "__main__":
    main()
