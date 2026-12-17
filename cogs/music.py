import asyncio
import math
import os
import random
import sys
import time
from typing import Any, Dict, Literal, Optional, Union

import discord
from discord.ext import commands
from discord import app_commands

from services.music_service import (
    MusicService,
    GuildMusicQueue,
    Track,
    RADIO_STATIONS,
    clean_title,
    format_duration,
    sanitize_log_text,
)
from services.radio_service import (
    RadioService,
    COUNTRY_FLAGS,
    POPULAR_RADIO_COUNTRIES,
    get_country_flag,
)
from services.autoplay_service import AutoPlayService, normalize_title
from services.filter_config import (
    CUSTOM_FILTER_LIMITS,
    CUSTOM_FILTER_STEPS,
    FILTER_PRESETS,
    build_filter_graph,
    format_custom_param_value,
    get_filter_emoji_tag,
    get_filter_partial_emoji,
    get_filter_thumbnail_url,
    get_preset_display_name,
    normalize_custom_params,
    resolve_preset_id,
    step_custom_param,
)
from services.filter_service import FilterService
from utils.emojis import Emojis, EmojiPartials, format_discord_emojis
from utils.logger import log

ERROR_MESSAGE = (
    f"### {Emojis.REFUSED} Something went wrong while running the command, "
    "please try again or contact server administrator on "
    "https://discord.com/channels/1520457643842342912/1520460764937322566"
)

BRAND_COLOR = 0x7b2cbf  # SyncInk Cyber Violet
BRAND_LOGO_URL = "https://syncink.site/dashboard/radio/static/radio-bot.jpg"
MAIN_LOGO_URL = "https://syncink.site/dashboard/radio/static/syncink-main.jpg"

def get_music_booster_role_id() -> Optional[int]:
    raw = os.getenv("MUSIC_BOOSTER_ROLE_ID")
    if raw and raw.strip() and raw.strip() != "0":
        try:
            return int(raw)
        except ValueError:
            pass
    return None

def get_music_command_channel_id() -> Optional[int]:
    raw = os.getenv("MUSIC_COMMAND_CHANNEL_ID")
    if raw and raw.strip() and raw.strip() != "0":
        try:
            return int(raw)
        except ValueError:
            pass
    return None

def make_radio_track(station: dict, country_name: str, requester: discord.Member, flag: Optional[str] = None) -> Track:
    if not flag:
        flag = get_country_flag(country_name)
    name = station.get("name", "Live Radio").strip()
    stream_url = station.get("url") or station.get("url_resolved")
    homepage = station.get("homepage") or stream_url
    favicon = station.get("favicon", "").strip() if station.get("favicon") else ""
    if not favicon or not (favicon.startswith("http://") or favicon.startswith("https://")):
        favicon = MAIN_LOGO_URL
    return Track(
        title=name,
        clean_title=name,
        author=f"{flag} {country_name} Live Radio",
        duration=0,
        url=homepage,
        stream_url=stream_url,
        thumbnail=favicon,
        platform="radio",
        requested_by=requester,
        is_live=True,
        is_radio=True,
        radio_station_id=station.get("stationuuid") or country_name
    )

def make_error_embed(
    description: str = ERROR_MESSAGE,
    details: Optional[str] = None,
    is_warning: bool = False
) -> discord.Embed:
    icon = Emojis.WARNING
    color = 0xFEE75C if is_warning else 0xED4245

    is_raw_header = description.strip().startswith("###")

    formatted_desc = description
    if not (description.startswith("<") or description.startswith(":") or description.startswith("⚠️") or description.startswith("❌") or is_raw_header):
        formatted_desc = f"### {icon} {description}"
    elif is_raw_header and not any(tag in description for tag in ("<a:sync_alert", "<:sync_alert", "<a:syncwarning", "<:syncwarning", "<a:refused", "<:refused", "<a:approved", "<:approved", "<a:sync_check_yes")):
        formatted_desc = description.replace("### ", f"### {icon} ", 1)

    if details:
        formatted_desc += f"\n\n> {details}"

    formatted_desc = format_discord_emojis(formatted_desc)

    embed = discord.Embed(
        description=formatted_desc,
        color=color
    )
    return embed

def make_success_embed(description: str, color: int = BRAND_COLOR) -> discord.Embed:
    formatted_desc = format_discord_emojis(description)
    embed = discord.Embed(description=formatted_desc, color=color)
    return embed

async def _delayed_delete_msg(msg: discord.Message, delay: int = 30):
    """Safely delete a message after delay seconds."""
    try:
        await asyncio.sleep(delay)
        await msg.delete()
    except Exception:
        pass

def build_now_playing_embed(queue: GuildMusicQueue) -> discord.Embed:
    current = queue.current_track
    separator = "───────────────────────────────"

    if not current:
        chan_id = get_music_command_channel_id()
        chan_ref = f"<#{chan_id}>" if chan_id else "a music channel"
        embed = discord.Embed(
            description=(
                f"{Emojis.SYNCINK_MUSIC} **Nothing is currently playing.**\n\n"
                f"{separator}\n\n"
                f"Use `/play` or `/radio` in {chan_ref} to begin playback."
            ),
            color=BRAND_COLOR,
        )
        embed.set_footer(text="SyncInk Platform", icon_url=BRAND_LOGO_URL)
        return embed

    next_track = queue.tracks[0] if queue.tracks else None
    if next_track:
        up_next = f"**[{next_track.clean_title}]({next_track.url})**  •  *{next_track.author}* [{next_track.formatted_duration}]"
    elif queue.autoplay:
        if getattr(queue, "prefetched_autoplay_track", None):
            pref = queue.prefetched_autoplay_track
            up_next = f"{Emojis.AUDIA_AI} **Audia AI AutoPlay Next:** [{pref.clean_title}]({pref.url}) • *{pref.author}*"
        elif getattr(queue, "last_autoplay_meta", None):
            up_next = f"{Emojis.AUDIA_AI} **Audia AI AutoPlay Active** (`{queue.last_autoplay_meta.get('genre', 'Smart Selection')}`)"
        else:
            up_next = f"{Emojis.AUDIA_AI} **Audia AI AutoPlay:** Intelligently matching upcoming tracks..."
    elif (current.is_radio or current.platform == "radio") and queue.active_radio_station:
        up_next = f"{Emojis.RADIO} **24/7 Continuous Radio Station**"
    else:
        up_next = "End of queue (Add tracks with `/play`)"

    station_tag = f"  •  {Emojis.RADIO} `{RADIO_STATIONS[queue.active_radio_station]['genre']}`" if (current.is_radio or current.platform == "radio") and queue.active_radio_station and queue.active_radio_station in RADIO_STATIONS else ""
    loop_tag = f"  •  🔁 `{queue.repeat_mode.upper()}`" if queue.repeat_mode != "off" else ""

    embed = discord.Embed(
        color=BRAND_COLOR,
    )

    embed.description = (
        f"### {Emojis.PLAYING} Now Playing\n"
        f"[{current.clean_title}]({current.url})\n\n"
        f"{current.platform_emoji} **Artist:** {current.author}  •  `{current.formatted_duration}`\n"
        f"{Emojis.TIME} `{queue.get_progress_bar()}`\n\n"
        f"{Emojis.MEMBER} **Requested by:** <@{current.requested_by.id if current.requested_by else 1520522990280769727}>{station_tag}{loop_tag}\n\n"
        f"⏭️ **Up Next:** {up_next}"
    )

    if current.thumbnail and current.thumbnail.startswith("http"):
        embed.set_thumbnail(url=current.thumbnail)
    else:
        embed.set_thumbnail(url=MAIN_LOGO_URL)

    embed.set_footer(
        text="SyncInk Platform",
        icon_url=BRAND_LOGO_URL,
    )
    return embed

class MusicPlayerLayoutView(discord.ui.LayoutView):
    """
    Discord Components V2 Player Card matching Chip bot layout:
    - Left accent border with SyncInk brand color (0x7b2cbf)
    - Top Section with title, artist, duration, and right Thumbnail accessory
    - Controls Action Row (Pause/Resume, Previous, Next, Stop, Queue)
    - Discord Native Component Separator (type: 14)
    - Requester subtext at the bottom
    """
    def __init__(self, music_cog: 'Music', queue: GuildMusicQueue):
        super().__init__(timeout=None)
        self.music_cog = music_cog
        self.queue = queue
        self.btn_pause_resume: Optional[discord.ui.Button] = None
        self.btn_prev: Optional[discord.ui.Button] = None
        self.btn_skip: Optional[discord.ui.Button] = None
        self.btn_stop: Optional[discord.ui.Button] = None
        self.btn_queue: Optional[discord.ui.Button] = None
        self.btn_like: Optional[discord.ui.Button] = None
        self.btn_dislike: Optional[discord.ui.Button] = None
        self.build_components()

    def build_components(self):
        self.clear_items()
        current = self.queue.current_track
        if not current:
            txt = discord.ui.TextDisplay("### ▶ Nothing is currently playing")
            self.add_item(discord.ui.Container(txt, accent_color=BRAND_COLOR))
            return

        # 1. Top Section: Track Title, Artist, and Duration with Thumbnail accessory
        title_text = f"### {Emojis.PLAYING} Now Playing\n[{current.clean_title}]({current.url}) by **{current.author}** `[{current.formatted_duration}]`"
        text_disp = discord.ui.TextDisplay(title_text)
        thumb_url = current.thumbnail if (current.thumbnail and current.thumbnail.startswith("http")) else MAIN_LOGO_URL
        self.rendered_thumb = thumb_url
        sec = discord.ui.Section(text_disp, accessory=discord.ui.Thumbnail(thumb_url))

        # 2. Controls Action Row (Clean, icon-only buttons matching Chip bot reference)
        is_paused = bool(self.queue.voice_client and self.queue.voice_client.is_paused())
        self.btn_pause_resume = discord.ui.Button(
            emoji=EmojiPartials.PLAY_BUTTON if is_paused else EmojiPartials.PAUSE_BUTTON,
            style=discord.ButtonStyle.secondary,
            custom_id="m_pause_resume"
        )
        self.btn_pause_resume.callback = self.on_pause_resume

        self.btn_prev = discord.ui.Button(
            emoji=EmojiPartials.PREVIOUS,
            style=discord.ButtonStyle.secondary,
            custom_id="m_prev"
        )
        self.btn_prev.callback = self.on_prev

        self.btn_skip = discord.ui.Button(
            emoji=EmojiPartials.NEXT,
            style=discord.ButtonStyle.secondary,
            custom_id="m_skip"
        )
        self.btn_skip.callback = self.on_skip

        self.btn_stop = discord.ui.Button(
            emoji=EmojiPartials.DELETE,
            style=discord.ButtonStyle.danger,
            custom_id="m_stop"
        )
        self.btn_stop.callback = self.on_stop

        self.btn_queue = discord.ui.Button(
            emoji=EmojiPartials.QUEUE,
            style=discord.ButtonStyle.secondary,
            custom_id="m_queue"
        )
        self.btn_queue.callback = self.on_queue

        row = discord.ui.ActionRow(self.btn_pause_resume, self.btn_prev, self.btn_skip, self.btn_stop, self.btn_queue)
        items = [sec, row]

        # 2b. Like & Dislike Action Row (Displayed ONLY when current track was selected by AutoPlay)
        is_autoplay_track = bool(getattr(current, "is_autoplay", False))
        if is_autoplay_track:
            self.btn_like = discord.ui.Button(
                label="Like",
                emoji=EmojiPartials.LIKE,
                style=discord.ButtonStyle.secondary,
                custom_id="m_ap_like"
            )
            self.btn_like.callback = self.on_ap_like

            self.btn_dislike = discord.ui.Button(
                label="Dislike",
                emoji=EmojiPartials.DISLIKE,
                style=discord.ButtonStyle.secondary,
                custom_id="m_ap_dislike"
            )
            self.btn_dislike.callback = self.on_ap_dislike

            row_ap = discord.ui.ActionRow(self.btn_like, self.btn_dislike)
            items.append(row_ap)

        # 3. Separator component
        sep = discord.ui.Separator(visible=True, spacing=discord.enums.SeparatorSpacing.small)
        items.append(sep)

        # 4. Requester / AutoPlay footer (Support Bot writing format)
        if is_autoplay_track:
            genre_info = "Smart Selection"
            if getattr(self.queue, "last_autoplay_meta", None) and isinstance(self.queue.last_autoplay_meta, dict):
                genre_info = self.queue.last_autoplay_meta.get("genre") or self.queue.last_autoplay_meta.get("mood") or "Smart Selection"
            else:
                req = current.requested_by if current and getattr(current, "requested_by", None) else None
                prof = AutoPlayService.get_instance().get_user_profile(req.id if (req and hasattr(req, "id")) else 0)
                if prof.manual_genre and prof.manual_mood:
                    genre_info = f"{prof.manual_genre}/{prof.manual_mood}"
                elif prof.manual_genre:
                    genre_info = prof.manual_genre
                elif prof.manual_mood:
                    genre_info = prof.manual_mood
                elif getattr(current, "genre", None):
                    genre_info = current.genre

            footer_text = f"-# {Emojis.AUDIA_AI} Audia AI AutoPlay Active (`{genre_info}`) • Rate with {Emojis.LIKE} or {Emojis.DISLIKE}"
        else:
            req_id = current.requested_by.id if (current.requested_by and hasattr(current.requested_by, "id")) else 1520522990280769727
            footer_text = f"-# {Emojis.MEMBER} Track requested by <@{req_id}>"

        footer = discord.ui.TextDisplay(footer_text)
        items.append(footer)

        cnt = discord.ui.Container(*items, accent_color=BRAND_COLOR)
        self.add_item(cnt)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        # 1. Booster role restriction (if configured)
        if not self.music_cog._is_booster_or_admin(interaction.user, interaction.guild):
            role_id = get_music_booster_role_id()
            embed = discord.Embed(
                description=f"### {Emojis.WARNING} Music & Radio commands are exclusive for <@&{role_id}>!",
                color=0xED4245
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return False

        # 2. Channel restriction (if configured)
        if not self.music_cog._is_allowed_channel(interaction.channel_id, interaction.guild):
            chan_id = get_music_command_channel_id()
            embed = discord.Embed(
                description=f"### {Emojis.WARNING} Music commands can only be used in <#{chan_id}>!",
                color=0xED4245
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return False

        # 3. Voice channel checks
        if not interaction.user.voice or not interaction.guild.voice_client:
            embed = discord.Embed(
                description=f"### {Emojis.WARNING} You must be in the voice channel to use music controls.",
                color=0xFEE75C
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return False

        if interaction.user.voice.channel.id != interaction.guild.voice_client.channel.id:
            embed = discord.Embed(
                description=f"### {Emojis.WARNING} You must be in the same voice channel as the bot.",
                color=0xFEE75C
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return False

        return True

    async def on_pause_resume(self, interaction: discord.Interaction):
        vc = self.queue.voice_client
        if not vc:
            embed = discord.Embed(description=f"### {Emojis.WARNING} Not currently connected to voice.", color=0xFEE75C)
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return

        if vc.is_paused():
            vc.resume()
            if self.queue.paused_at is not None:
                self.queue.total_paused_duration += (time.time() - self.queue.paused_at)
                self.queue.paused_at = None
            msg = f"{Emojis.PLAY_BUTTON} Music playback resumed."
        else:
            vc.pause()
            if self.queue.paused_at is None:
                self.queue.paused_at = time.time()
            msg = f"{Emojis.PAUSE_BUTTON} Music playback paused."

        self.build_components()
        await interaction.response.edit_message(view=self)
        self.music_cog.notify_dashboard(self.queue.guild_id)
        embed_status = discord.Embed(description=f"### {msg}", color=BRAND_COLOR)
        await interaction.followup.send(embed=embed_status, ephemeral=True)

    async def on_prev(self, interaction: discord.Interaction):
        if not self.queue.history:
            embed = discord.Embed(description=f"### {Emojis.WARNING} No previous track in history.", color=0xFEE75C)
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return
        prev_track = self.queue.history.pop()
        if self.queue.current_track:
            self.queue.tracks.insert(0, self.queue.current_track)
        self.queue.tracks.insert(0, prev_track)
        if self.queue.voice_client:
            self.queue.voice_client.stop()
        self.music_cog.notify_dashboard(self.queue.guild_id)
        embed_prev = discord.Embed(
            description=f"### {Emojis.PREVIOUS} Jumped back to previous track: **{prev_track.clean_title}**",
            color=BRAND_COLOR
        )
        await interaction.response.send_message(embed=embed_prev, ephemeral=True)

    async def on_skip(self, interaction: discord.Interaction):
        vc = self.queue.voice_client
        if not vc or not self.queue.current_track:
            embed = discord.Embed(description=f"### {Emojis.WARNING} Nothing is currently playing.", color=0xFEE75C)
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return

        is_radio = (
            self.queue.current_track.is_radio
            or getattr(self.queue.current_track, "platform", "") == "radio"
            or bool(self.queue.active_radio_station)
        )
        if is_radio:
            await interaction.response.defer(ephemeral=True)
            success = await self.music_cog.skip_to_next_radio_station(self.queue, user=interaction.user)
            self.music_cog.notify_dashboard(self.queue.guild_id)
            st_name = (
                self.queue.active_radio_station_info.get("name", "Next Station")
                if self.queue.active_radio_station_info else "Next Station"
            )
            embed_skip = discord.Embed(
                description=f"### {Emojis.NEXT} Tuned into next radio station: **{st_name}**",
                color=BRAND_COLOR
            )
            await interaction.followup.send(embed=embed_skip, ephemeral=True)
            return

        played_sec = self.queue.get_playback_time()
        dur = self.queue.current_track.duration if self.queue.current_track else None
        AutoPlayService.get_instance().record_track_skip(interaction.user.id, self.queue.current_track, played_sec, dur)
        skipped_name = self.queue.current_track.clean_title
        self.queue.manual_skip = True
        vc.stop()
        self.music_cog.notify_dashboard(self.queue.guild_id)
        embed_skip = discord.Embed(
            description=f"### {Emojis.NEXT} Skipped: **{skipped_name}**",
            color=BRAND_COLOR
        )
        await interaction.response.send_message(embed=embed_skip, ephemeral=True)

    async def on_stop(self, interaction: discord.Interaction):
        self.queue.tracks.clear()
        self.queue.active_radio_station = None
        self.queue.active_radio_station_info = None
        self.queue.active_country_stations = None
        self.queue.autoplay = False
        if self.queue.voice_client:
            self.queue.voice_client.stop()
        self.queue.current_track = None
        if self.queue.now_playing_message:
            try:
                await self.queue.now_playing_message.delete()
            except Exception:
                pass
            self.queue.now_playing_message = None
        self.music_cog.start_inactivity_countdown(self.queue, delay=30, reason="stopped")
        self.music_cog.notify_dashboard(self.queue.guild_id)
        embed = discord.Embed(
            description=f"{Emojis.DELETE} Playback stopped and queue cleared.",
            color=BRAND_COLOR
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    async def on_queue(self, interaction: discord.Interaction):
        if self.queue.autoplay and not getattr(self.queue, "prefetched_autoplay_track", None):
            AutoPlayService.get_instance().trigger_prefetch(self.queue, self.music_cog.service)
        await self.music_cog._send_or_refresh_queue_view(
            interaction, self.queue, interaction.user.id, is_interaction=True, ephemeral=True
        )

    async def on_ap_like(self, interaction: discord.Interaction):
        current = self.queue.current_track
        if not current:
            embed = discord.Embed(description=format_discord_emojis(f"### {Emojis.WARNING} Nothing is currently playing."), color=0xFEE75C)
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return

        ok, msg = AutoPlayService.get_instance().record_explicit_feedback(
            interaction.user.id, current, "like"
        )
        embed = discord.Embed(
            description=format_discord_emojis(
                f"### {Emojis.LIKE} Preference Recorded Successfully\n"
                f"Thank you for rating! Your positive feedback for **{current.clean_title}** by **{current.author}** has been incorporated into your personal taste profile.\n\n"
                f"{Emojis.S_ARROW} **Impact:** AutoPlay will prioritize similar melodies, artists, and acoustic vibes for your future recommendations."
            ),
            color=BRAND_COLOR
        )
        embed.set_footer(text="Audia AI by SyncInk", icon_url=BRAND_LOGO_URL)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    async def on_ap_dislike(self, interaction: discord.Interaction):
        current = self.queue.current_track
        if not current:
            embed = discord.Embed(description=format_discord_emojis(f"### {Emojis.WARNING} Nothing is currently playing."), color=0xFEE75C)
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return

        ok, msg = AutoPlayService.get_instance().record_explicit_feedback(
            interaction.user.id, current, "dislike"
        )

        # Invalidate current prefetch so next song immediately avoids this style and provides a better recommendation
        self.queue.prefetched_autoplay_track = None
        self.queue.prefetched_autoplay_meta = None
        AutoPlayService.get_instance().trigger_prefetch(self.queue, self.music_cog.service)

        # Do NOT stop playback directly; let current song finish smoothly and refine next recommendation
        embed = discord.Embed(
            description=format_discord_emojis(
                f"### {Emojis.DISLIKE} Preference Recorded Successfully\n"
                f"Your feedback has been noted. We've marked **{current.clean_title}** by **{current.author}** as disliked in your profile.\n\n"
                f"{Emojis.S_ARROW} **Impact:** Current playback will continue smoothly without interruption, and AutoPlay will refine upcoming selections to avoid this style and deliver better recommendations."
            ),
            color=BRAND_COLOR
        )
        embed.set_footer(text="Audia AI by SyncInk", icon_url=BRAND_LOGO_URL)
        await interaction.response.send_message(embed=embed, ephemeral=True)

MusicPlayerView = MusicPlayerLayoutView


class PlayProgressLayoutView(discord.ui.LayoutView):
    """Lightweight Discord Components V2 status card shown within <1s while resolving audio."""
    def __init__(self, query: str, status_text: str = "Searching for track & joining voice..."):
        super().__init__(timeout=60.0)
        q_disp = (query or "").strip()[:85]
        txt = discord.ui.TextDisplay(
            f"### {Emojis.LOOKING} Resolving Playback\n"
            f"`{q_disp}`\n"
            f"-# {status_text}"
        )
        self.add_item(discord.ui.Container(txt, accent_color=BRAND_COLOR))


class TrackEnqueuedLayoutView(discord.ui.LayoutView):
    """
    Discord Components V2 Track Added notification matching Chip bot layout:
    - Accent colored Container
    - Top Section with position, title, author, duration and right Thumbnail
    - Native Separator
    - Helpful hint footer about /search
    """
    def __init__(self, track: Track, position: int):
        super().__init__(timeout=None)
        self.track = track
        self.position = position
        self.build_components()

    def build_components(self):
        self.clear_items()
        thumb_url = self.track.thumbnail if (self.track.thumbnail and self.track.thumbnail.startswith("http")) else MAIN_LOGO_URL
        header_text = (
            f"### Queued at position #{self.position}\n"
            f"[{self.track.clean_title}]({self.track.url}) by **{self.track.author}** `[{self.track.formatted_duration}]`"
        )
        sec = discord.ui.Section(
            discord.ui.TextDisplay(header_text),
            accessory=discord.ui.Thumbnail(thumb_url)
        )
        sep = discord.ui.Separator(visible=True, spacing=discord.enums.SeparatorSpacing.small)
        hint = discord.ui.TextDisplay("Not the correct track? Try being more specific or use `/search`")
        cnt = discord.ui.Container(sec, sep, hint, accent_color=BRAND_COLOR)
        self.add_item(cnt)


class NowPlayingLayoutView(discord.ui.LayoutView):
    """
    Discord Components V2 Now Playing Card matching Chip bot layout:
    - Left accent border with SyncInk brand color (0x7b2cbf)
    - Top Section with title, artist and album thumbnail
    - Native Separator (visible=True)
    - Playback progress bar with elapsed, total duration, volume and repeat state
    - Native Separator (visible=True)
    - Requester footer with custom member emoji (<:member:1559185207033077901>)
    """
    def __init__(self, queue: GuildMusicQueue):
        super().__init__(timeout=None)
        self.queue = queue
        self.build_components()

    def build_components(self):
        self.clear_items()
        current = self.queue.current_track
        if not current:
            txt = discord.ui.TextDisplay(f"### {Emojis.WARNING} Nothing is currently playing.")
            self.add_item(discord.ui.Container(txt, accent_color=BRAND_COLOR))
            return

        thumb_url = current.thumbnail if (current.thumbnail and current.thumbnail.startswith("http")) else MAIN_LOGO_URL
        sec = discord.ui.Section(
            discord.ui.TextDisplay(f"### {Emojis.PLAYING} Now Playing\n[{current.clean_title}]({current.url}) by **{current.author}**"),
            accessory=discord.ui.Thumbnail(thumb_url)
        )
        sep1 = discord.ui.Separator(visible=True, spacing=discord.enums.SeparatorSpacing.small)

        info_lines = [self.queue.get_progress_bar()]

        extra = [f"Volume: `{self.queue.volume}%`", f"Repeat: `{self.queue.repeat_mode.upper()}`"]
        if current.is_radio or current.platform == "radio":
            if self.queue.active_radio_station:
                station_info = RADIO_STATIONS.get(self.queue.active_radio_station)
                if station_info:
                    genre = station_info.get("genre", "Radio")
                    extra.append(f"Station: `{genre}`")
                else:
                    extra.append(f"Radio: `{self.queue.active_radio_station}`")
            elif current.clean_title:
                extra.append(f"Radio: `{current.clean_title}`")
        elif self.queue.autoplay:
            extra.append("Autoplay: `ON`")

        info_lines.append("• " + " • ".join(extra))
        mid_display = discord.ui.TextDisplay("\n".join(info_lines))

        sep2 = discord.ui.Separator(visible=True, spacing=discord.enums.SeparatorSpacing.small)

        req_id = current.requested_by.id if (current.requested_by and hasattr(current.requested_by, "id")) else 1520522990280769727
        footer = discord.ui.TextDisplay(f"{Emojis.MEMBER} Track requested by <@{req_id}>")

        cnt = discord.ui.Container(sec, sep1, mid_display, sep2, footer, accent_color=BRAND_COLOR)
        self.add_item(cnt)


class QueueLayoutView(discord.ui.View):
    """Interactive queue view with a Shuffle button."""
    def __init__(self, music_cog: 'Music', queue: GuildMusicQueue, user_id: int):
        super().__init__(timeout=60.0)
        self.music_cog = music_cog
        self.queue = queue
        self.user_id = user_id

        self.btn_shuffle = discord.ui.Button(
            label="Shuffle",
            emoji=EmojiPartials.SHUFFLE,
            style=discord.ButtonStyle.secondary,
            custom_id="queue_shuffle_btn"
        )
        self.btn_shuffle.callback = self.on_shuffle
        self.add_item(self.btn_shuffle)

    async def on_shuffle(self, interaction: discord.Interaction):
        if interaction.user.id != self.user_id:
            embed = discord.Embed(
                description=f"### {Emojis.WARNING} Only the requester can shuffle this queue view.",
                color=0xED4245
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return

        if len(self.queue.tracks) < 2:
            embed = discord.Embed(
                description=f"### {Emojis.WARNING} Need at least 2 upcoming tracks in queue to shuffle.",
                color=0xFEE75C
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return

        random.shuffle(self.queue.tracks)
        new_embed = self.music_cog.build_queue_embed(self.queue)
        await interaction.response.edit_message(embed=new_embed, view=self)
        embed_shuf = discord.Embed(description=f"### {Emojis.SHUFFLE} Upcoming tracks shuffled!", color=BRAND_COLOR)
        await interaction.followup.send(embed=embed_shuf, ephemeral=True)


class LyricsPaginationView(discord.ui.View):
    """Interactive Discord view displaying synchronized or full song lyrics with live voice re-sync."""

    def __init__(
        self,
        music_cog: 'Music',
        guild_id: int,
        author_id: int,
        lyrics_data: dict,
        artwork_url: Optional[str] = None,
        is_live_track: bool = False,
        target_track_url: Optional[str] = None,
    ):
        super().__init__(timeout=240.0)
        self.music_cog = music_cog
        self.guild_id = guild_id
        self.author_id = author_id
        self.lyrics_data = lyrics_data
        self.artwork_url = artwork_url
        self.is_live_track = is_live_track
        self.target_track_url = target_track_url
        self.current_page = 0
        self.pages: list[discord.Embed] = []
        self._chunk_ranges: list[tuple[int, int]] = []
        self._build_pages(jump_to_live=True)
        self._build_buttons()

    def _get_live_position(self) -> float:
        queue = self.music_cog.service.get_queue(self.guild_id)
        if not queue.current_track or not self.is_live_track:
            return 0.0
        vc = queue.voice_client
        return queue.get_playback_time_exact(
            is_playing=bool(vc and vc.is_playing()),
            is_paused=bool(vc and vc.is_paused()),
        )

    def _build_pages(self, jump_to_live: bool = False):
        self.pages.clear()
        self._chunk_ranges.clear()
        synced = bool(self.lyrics_data.get("synced") and self.lyrics_data.get("lines"))
        lines = self.lyrics_data.get("lines") or []
        plain_lines = self.lyrics_data.get("plain_lines") or []

        active_idx = -1
        pos = 0.0
        if synced and self.is_live_track:
            pos = self._get_live_position()
            for idx, ln in enumerate(lines):
                if ln["time"] <= pos + 0.35:
                    active_idx = idx
                else:
                    break

        formatted_rows: list[str] = []
        if synced:
            for idx, ln in enumerate(lines):
                text = ln.get("text", "").strip()
                if not text or text == "♪":
                    text = "♪  Instrumental"
                t_sec = int(ln["time"])
                ts_pill = f"`{t_sec // 60:02d}:{t_sec % 60:02d}`"
                if idx == active_idx:
                    formatted_rows.append(f"▸ {ts_pill} **{text}**")
                elif active_idx >= 0 and idx < active_idx:
                    formatted_rows.append(f"· {ts_pill} {text}")
                else:
                    formatted_rows.append(f"{ts_pill} {text}")
        else:
            formatted_rows = [ln for ln in plain_lines if ln.strip()]

        if not formatted_rows:
            formatted_rows = ["No lyric lines found for this track."]

        # Chunk rows into balanced embed pages (~15 lines / max 1300 chars each)
        chunks: list[tuple[int, int, list[str]]] = []
        cur_start = 0
        cur_rows: list[str] = []
        cur_len = 0
        for idx, row in enumerate(formatted_rows):
            add_len = len(row) + 1
            if cur_rows and (len(cur_rows) >= 15 or cur_len + add_len > 1250):
                chunks.append((cur_start, idx - 1, cur_rows))
                cur_start = idx
                cur_rows = [row]
                cur_len = len(row)
            else:
                cur_rows.append(row)
                cur_len += add_len
        if cur_rows:
            chunks.append((cur_start, len(formatted_rows) - 1, cur_rows))

        title = self.lyrics_data.get("track_title") or "Lyrics"
        artist = self.lyrics_data.get("artist_name") or "Artist"
        source = self.lyrics_data.get("source") or "LRCLIB"
        thumb = self.artwork_url if (self.artwork_url and self.artwork_url.startswith("http")) else MAIN_LOGO_URL
        status_badge = (
            f"{Emojis.PLAYING} Live Synchronized • `{format_duration(int(pos))}`"
            if (synced and self.is_live_track)
            else (f"{Emojis.SYNCINK_MUSIC} Synchronized Lyrics" if synced else f"{Emojis.SYNCINK_MUSIC} Full Lyrics")
        )

        total_pages = len(chunks)
        for p_idx, (start_i, end_i, chunk_rows) in enumerate(chunks, start=1):
            self._chunk_ranges.append((start_i, end_i))
            if jump_to_live and active_idx >= 0 and start_i <= active_idx <= end_i:
                self.current_page = p_idx - 1

            desc = f"{status_badge}\n**{artist}**\n───────────────────────────────\n" + "\n".join(chunk_rows)
            embed = discord.Embed(
                title=title[:250],
                url=self.target_track_url or "https://syncink.site/dashboard/radio/",
                description=desc[:4000],
                color=BRAND_COLOR,
            )
            embed.set_thumbnail(url=thumb)
            embed.set_footer(
                text=f"SyncInk Radio • Source: {source} • Page {p_idx}/{total_pages}",
                icon_url=BRAND_LOGO_URL,
            )
            self.pages.append(embed)

        if self.current_page >= len(self.pages):
            self.current_page = max(0, len(self.pages) - 1)

    def _build_buttons(self):
        self.clear_items()
        prev_btn = discord.ui.Button(
            label="◀ Prev",
            style=discord.ButtonStyle.secondary,
            disabled=(self.current_page <= 0),
            custom_id="lyrics_prev",
            row=0,
        )
        prev_btn.callback = self.on_prev

        page_btn = discord.ui.Button(
            label=f"Page {self.current_page + 1}/{max(1, len(self.pages))}",
            style=discord.ButtonStyle.primary,
            disabled=True,
            custom_id="lyrics_indicator",
            row=0,
        )

        next_btn = discord.ui.Button(
            label="Next ▶",
            style=discord.ButtonStyle.secondary,
            disabled=(self.current_page >= len(self.pages) - 1),
            custom_id="lyrics_next",
            row=0,
        )
        next_btn.callback = self.on_next

        self.add_item(prev_btn)
        self.add_item(page_btn)
        self.add_item(next_btn)

        if self.is_live_track and self.lyrics_data.get("synced"):
            sync_btn = discord.ui.Button(
                label="Sync Live",
                emoji=EmojiPartials.REFRESH,
                style=discord.ButtonStyle.success,
                custom_id="lyrics_resync",
                row=0,
            )
            sync_btn.callback = self.on_resync
            self.add_item(sync_btn)

        web_btn = discord.ui.Button(
            label="Live Glow UI",
            style=discord.ButtonStyle.link,
            url="https://syncink.site/dashboard/radio/#overview",
            row=0,
        )
        self.add_item(web_btn)

    async def on_prev(self, interaction: discord.Interaction):
        if self.current_page > 0:
            self.current_page -= 1
        if self.is_live_track and self.lyrics_data.get("synced"):
            self._build_pages(jump_to_live=False)
        self._build_buttons()
        await interaction.response.edit_message(embed=self.pages[self.current_page], view=self)

    async def on_next(self, interaction: discord.Interaction):
        if self.current_page < len(self.pages) - 1:
            self.current_page += 1
        if self.is_live_track and self.lyrics_data.get("synced"):
            self._build_pages(jump_to_live=False)
        self._build_buttons()
        await interaction.response.edit_message(embed=self.pages[self.current_page], view=self)

    async def on_resync(self, interaction: discord.Interaction):
        self._build_pages(jump_to_live=True)
        self._build_buttons()
        await interaction.response.edit_message(embed=self.pages[self.current_page], view=self)


class CountrySearchModal(discord.ui.Modal, title="Search Radio Countries"):
    query_input = discord.ui.TextInput(
        label="Country Name or ISO Code",
        placeholder="e.g. India, Japan, US, Germany, Brazil...",
        required=True,
        min_length=1,
        max_length=60
    )

    def __init__(self, parent_view: 'CountryRadioSelectView'):
        super().__init__()
        self.parent_view = parent_view

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer()
        search_query = self.query_input.value.strip()
        matched = await asyncio.to_thread(RadioService.get_instance().search_countries, search_query, 50)
        if not matched:
            embed = discord.Embed(
                description=f"### {Emojis.WARNING} No countries found matching **{search_query}**.\n{Emojis.S_ARROW} *Please try another country name or ISO 2-letter code.*",
                color=0xFEE75C
            )
            await interaction.followup.send(embed=embed, ephemeral=True)
            return

        self.parent_view.countries = matched
        self.parent_view.current_page = 0
        self.parent_view.is_filtered = True
        self.parent_view.filter_label = search_query
        self.parent_view.build_components()

        embed = discord.Embed(
            description=f"### {Emojis.RADIO} Worldwide Country Radio\nFound **{len(matched)}** countries matching **{search_query}**.\nSelect a country below (Pg 1/{self.parent_view.total_pages}) or click 🔍 to search again:",
            color=BRAND_COLOR
        )
        try:
            await interaction.edit_original_response(embed=embed, view=self.parent_view)
            orig = await interaction.original_response()
            if orig:
                q = self.parent_view.music_cog.service.get_queue(interaction.guild_id)
                q.radio_menu_url = orig.jump_url
                q.radio_menu_message = orig
        except Exception:
            try:
                msg = await interaction.followup.send(embed=embed, view=self.parent_view)
                if msg:
                    q = self.parent_view.music_cog.service.get_queue(interaction.guild_id)
                    q.radio_menu_url = msg.jump_url
                    q.radio_menu_message = msg
            except Exception:
                pass


class CountryRadioSelectView(discord.ui.View):
    """
    Paginated dropdown selector for ALL countries worldwide.
    Supports Next / Prev navigation, search modal, and reset button.
    """
    def __init__(
        self,
        music_cog: 'Music',
        user: Union[discord.Member, discord.User],
        countries: Optional[list] = None,
        page: int = 0,
        is_filtered: bool = False,
        filter_label: Optional[str] = None
    ):
        super().__init__(timeout=180.0)
        self.music_cog = music_cog
        self.user = user
        self.current_page = page
        self.is_filtered = is_filtered
        self.filter_label = filter_label

        if countries is not None:
            self.countries = countries
        else:
            self.countries = RadioService.get_instance().get_countries()

        self.build_components()

    @property
    def total_pages(self) -> int:
        return max(1, math.ceil(len(self.countries) / 25))

    def build_components(self):
        self.clear_items()
        total_p = self.total_pages
        if self.current_page >= total_p:
            self.current_page = total_p - 1
        if self.current_page < 0:
            self.current_page = 0

        start_idx = self.current_page * 25
        end_idx = start_idx + 25
        page_countries = self.countries[start_idx:end_idx]

        options = []
        for c in page_countries:
            name = c.get("name", "Unknown")
            code = c.get("iso_3166_1", "")
            flag = get_country_flag(code or name)
            count = c.get("stationcount", 0)
            desc = f"{count} live radio stations" if count else f"Live radio from {name}"
            options.append(
                discord.SelectOption(
                    label=f"{flag} {name}"[:100],
                    value=name[:100],
                    description=desc[:100],
                    emoji=EmojiPartials.RADIO
                )
            )

        if not options:
            options.append(
                discord.SelectOption(
                    label="No countries available",
                    value="none",
                    emoji=EmojiPartials.RADIO
                )
            )

        filter_text = f" [{self.filter_label}]" if self.is_filtered and self.filter_label else ""
        placeholder_text = f"🌍 Select a country{filter_text} (Pg {self.current_page + 1}/{total_p})..."[:100]

        select = discord.ui.Select(
            placeholder=placeholder_text,
            options=options,
            custom_id="country_radio_select",
            row=0
        )
        select.callback = self.select_callback
        self.add_item(select)

        # Row 1 controls: Prev, Next, Search, Reset
        btn_prev = discord.ui.Button(
            label="◀ Prev",
            style=discord.ButtonStyle.secondary,
            disabled=(self.current_page == 0),
            custom_id="country_page_prev",
            row=1
        )
        btn_prev.callback = self.prev_callback
        self.add_item(btn_prev)

        btn_next = discord.ui.Button(
            label="Next ▶",
            style=discord.ButtonStyle.secondary,
            disabled=(self.current_page >= total_p - 1),
            custom_id="country_page_next",
            row=1
        )
        btn_next.callback = self.next_callback
        self.add_item(btn_next)

        btn_search = discord.ui.Button(
            label="🔍 Search",
            style=discord.ButtonStyle.primary,
            custom_id="country_search_modal_btn",
            row=1
        )
        btn_search.callback = self.search_callback
        self.add_item(btn_search)

        if self.is_filtered:
            btn_reset = discord.ui.Button(
                label="↺ All Countries",
                style=discord.ButtonStyle.danger,
                custom_id="country_reset_filter_btn",
                row=1
            )
            btn_reset.callback = self.reset_callback
            self.add_item(btn_reset)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user.id:
            embed = discord.Embed(
                description=f"### {Emojis.WARNING} Only the requester can choose or search countries.",
                color=0xED4245
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return False
        return True

    async def select_callback(self, interaction: discord.Interaction):
        val = interaction.data["values"][0]
        if val == "none":
            return

        if interaction.message:
            q = self.music_cog.service.get_queue(interaction.guild_id)
            q.radio_menu_url = interaction.message.jump_url
            q.radio_menu_message = interaction.message

        await interaction.response.defer()
        await self.music_cog.start_country_radio_flow(interaction, val, is_select_callback=True)

    async def prev_callback(self, interaction: discord.Interaction):
        if interaction.message:
            q = self.music_cog.service.get_queue(interaction.guild_id)
            q.radio_menu_url = interaction.message.jump_url
            q.radio_menu_message = interaction.message
        if self.current_page > 0:
            self.current_page -= 1
            self.build_components()
            filter_info = f" for **{self.filter_label}**" if self.is_filtered and self.filter_label else ""
            embed = discord.Embed(
                description=f"### {Emojis.RADIO} Worldwide Country Radio\nSelect a country below (Pg {self.current_page + 1}/{self.total_pages}){filter_info} or click 🔍 to search:",
                color=BRAND_COLOR
            )
            await interaction.response.edit_message(embed=embed, view=self)
        else:
            await interaction.response.defer()

    async def next_callback(self, interaction: discord.Interaction):
        if interaction.message:
            q = self.music_cog.service.get_queue(interaction.guild_id)
            q.radio_menu_url = interaction.message.jump_url
            q.radio_menu_message = interaction.message
        if self.current_page < self.total_pages - 1:
            self.current_page += 1
            self.build_components()
            filter_info = f" for **{self.filter_label}**" if self.is_filtered and self.filter_label else ""
            embed = discord.Embed(
                description=f"### {Emojis.RADIO} Worldwide Country Radio\nSelect a country below (Pg {self.current_page + 1}/{self.total_pages}){filter_info} or click 🔍 to search:",
                color=BRAND_COLOR
            )
            await interaction.response.edit_message(embed=embed, view=self)
        else:
            await interaction.response.defer()

    async def search_callback(self, interaction: discord.Interaction):
        await interaction.response.send_modal(CountrySearchModal(self))

    async def reset_callback(self, interaction: discord.Interaction):
        if interaction.message:
            q = self.music_cog.service.get_queue(interaction.guild_id)
            q.radio_menu_url = interaction.message.jump_url
            q.radio_menu_message = interaction.message
        await interaction.response.defer()
        self.countries = await asyncio.to_thread(RadioService.get_instance().get_countries)
        self.current_page = 0
        self.is_filtered = False
        self.filter_label = None
        self.build_components()
        embed = discord.Embed(
            description=f"### {Emojis.RADIO} Worldwide Country Radio\nSelect a country below (Pg 1/{self.total_pages}) or click 🔍 to search:",
            color=BRAND_COLOR
        )
        try:
            await interaction.edit_original_response(embed=embed, view=self)
        except Exception:
            pass


class RadioStationSearchModal(discord.ui.Modal, title="Search Radio Stations"):
    query_input = discord.ui.TextInput(
        label="Station Name or Keyword",
        placeholder="e.g. Jazz, Rock, BBC, NPR, Mirchi, Hits...",
        required=True,
        min_length=1,
        max_length=60
    )

    def __init__(self, parent_view: 'RadioStationSelectView'):
        super().__init__()
        self.parent_view = parent_view

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer()
        search_query = self.query_input.value.strip()
        matched = await asyncio.to_thread(RadioService.get_instance().search_stations, self.parent_view.country_name, search_query, 100)
        if not matched:
            embed = discord.Embed(
                description=f"### {Emojis.WARNING} No radio stations found matching **{search_query}** in {self.parent_view.flag} {self.parent_view.country_name}.",
                color=0xFEE75C
            )
            await interaction.followup.send(embed=embed, ephemeral=True)
            return

        self.parent_view.stations = matched
        self.parent_view.current_page = 0
        self.parent_view.is_filtered = True
        self.parent_view.filter_label = search_query
        self.parent_view.build_components()

        info_embed = discord.Embed(
            description=format_discord_emojis(f"### {Emojis.RADIO} Found **{len(matched)}** station(s) for **{search_query}** in {self.parent_view.flag} **{self.parent_view.country_name}**\n{Emojis.S_ARROW} *Select a station from the dropdown below:*"),
            color=BRAND_COLOR
        )
        try:
            await interaction.edit_original_response(embed=info_embed, view=self.parent_view)
            orig = await interaction.original_response()
            if orig:
                q = self.parent_view.music_cog.service.get_queue(interaction.guild_id)
                q.radio_menu_url = orig.jump_url
                q.radio_menu_message = orig
        except Exception:
            try:
                msg = await interaction.followup.send(embed=info_embed, view=self.parent_view, ephemeral=True)
                if msg:
                    q = self.parent_view.music_cog.service.get_queue(interaction.guild_id)
                    q.radio_menu_url = msg.jump_url
                    q.radio_menu_message = msg
            except Exception:
                pass


class RadioStationSelectView(discord.ui.View):
    """
    Paginated dropdown selector to pick from ALL live stations in a country.
    Supports Next / Prev navigation, search modal, and reset button.
    """
    def __init__(
        self,
        music_cog: 'Music',
        user: Union[discord.Member, discord.User],
        country_name: str,
        stations: list[dict],
        page: int = 0,
        is_filtered: bool = False,
        filter_label: Optional[str] = None
    ):
        super().__init__(timeout=180.0)
        self.music_cog = music_cog
        self.user = user
        self.country_name = country_name
        self.stations = stations
        self.current_page = page
        self.is_filtered = is_filtered
        self.filter_label = filter_label
        self.flag = get_country_flag(country_name)
        self.build_components()

    @property
    def total_pages(self) -> int:
        return max(1, math.ceil(len(self.stations) / 25))

    def build_components(self):
        self.clear_items()
        total_p = self.total_pages
        if self.current_page >= total_p:
            self.current_page = total_p - 1
        if self.current_page < 0:
            self.current_page = 0

        start_idx = self.current_page * 25
        end_idx = start_idx + 25
        page_stations = self.stations[start_idx:end_idx]

        options = []
        for i, s in enumerate(page_stations):
            label = s.get("name", "Unknown Station")[:100]
            desc = f"{s.get('codec', 'MP3')} • {s.get('bitrate', 128)}k"[:100]
            options.append(
                discord.SelectOption(
                    label=label,
                    value=str(start_idx + i),
                    description=desc,
                    emoji=EmojiPartials.RADIO
                )
            )

        if not options:
            options.append(
                discord.SelectOption(
                    label="No stations available",
                    value="none",
                    emoji=EmojiPartials.RADIO
                )
            )

        filter_text = f" [{self.filter_label}]" if self.is_filtered and self.filter_label else ""
        placeholder_text = f"{self.flag} {self.country_name}{filter_text} (Pg {self.current_page + 1}/{total_p})..."[:100]

        select = discord.ui.Select(
            placeholder=placeholder_text,
            options=options,
            custom_id="radio_station_switch",
            row=0
        )
        select.callback = self.select_callback
        self.add_item(select)

        # Row 1 controls: Prev, Next, Search, Reset
        btn_prev = discord.ui.Button(
            label="◀ Prev",
            style=discord.ButtonStyle.secondary,
            disabled=(self.current_page == 0),
            custom_id="radio_page_prev",
            row=1
        )
        btn_prev.callback = self.prev_callback
        self.add_item(btn_prev)

        btn_next = discord.ui.Button(
            label="Next ▶",
            style=discord.ButtonStyle.secondary,
            disabled=(self.current_page >= total_p - 1),
            custom_id="radio_page_next",
            row=1
        )
        btn_next.callback = self.next_callback
        self.add_item(btn_next)

        btn_search = discord.ui.Button(
            label="🔍 Search",
            style=discord.ButtonStyle.primary,
            custom_id="radio_search_modal_btn",
            row=1
        )
        btn_search.callback = self.search_callback
        self.add_item(btn_search)

        if self.is_filtered:
            btn_reset = discord.ui.Button(
                label="↺ All Stations",
                style=discord.ButtonStyle.danger,
                custom_id="radio_reset_filter_btn",
                row=1
            )
            btn_reset.callback = self.reset_callback
            self.add_item(btn_reset)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user.id:
            embed = discord.Embed(
                description=f"### {Emojis.WARNING} Only the requester can navigate or switch radio stations.",
                color=0xED4245
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return False
        return True

    async def select_callback(self, interaction: discord.Interaction):
        val = interaction.data["values"][0]
        if val == "none":
            return
        idx = int(val)
        if idx >= len(self.stations):
            return
        chosen = self.stations[idx]
        if interaction.message:
            q = self.music_cog.service.get_queue(interaction.guild_id)
            q.radio_menu_url = interaction.message.jump_url
            q.radio_menu_message = interaction.message
        await interaction.response.defer()
        await self.music_cog.tune_into_station(
            interaction, chosen, self.country_name, stations=self.stations, is_switch_callback=True
        )

    async def prev_callback(self, interaction: discord.Interaction):
        if interaction.message:
            q = self.music_cog.service.get_queue(interaction.guild_id)
            q.radio_menu_url = interaction.message.jump_url
            q.radio_menu_message = interaction.message
        if self.current_page > 0:
            self.current_page -= 1
            self.build_components()
            await interaction.response.edit_message(view=self)
        else:
            await interaction.response.defer()

    async def next_callback(self, interaction: discord.Interaction):
        if interaction.message:
            q = self.music_cog.service.get_queue(interaction.guild_id)
            q.radio_menu_url = interaction.message.jump_url
            q.radio_menu_message = interaction.message
        if self.current_page < self.total_pages - 1:
            self.current_page += 1
            self.build_components()
            await interaction.response.edit_message(view=self)
        else:
            await interaction.response.defer()

    async def search_callback(self, interaction: discord.Interaction):
        await interaction.response.send_modal(RadioStationSearchModal(self))

    async def reset_callback(self, interaction: discord.Interaction):
        if interaction.message:
            q = self.music_cog.service.get_queue(interaction.guild_id)
            q.radio_menu_url = interaction.message.jump_url
            q.radio_menu_message = interaction.message
        await interaction.response.defer()
        all_stations = await asyncio.to_thread(RadioService.get_instance().get_country_stations, self.country_name, 150)
        self.stations = all_stations or self.stations
        self.current_page = 0
        self.is_filtered = False
        self.filter_label = None
        self.build_components()
        flag = get_country_flag(self.country_name)
        embed = discord.Embed(
            description=format_discord_emojis(f"### {Emojis.RADIO} {flag} {self.country_name} Radio Stations ({len(self.stations)} available)\n{Emojis.S_ARROW} *Select a station below or use 🔍 Search to find any station:*"),
            color=BRAND_COLOR
        )
        try:
            await interaction.edit_original_response(embed=embed, view=self)
            orig = await interaction.original_response()
            if orig:
                q = self.music_cog.service.get_queue(interaction.guild_id)
                q.radio_menu_url = orig.jump_url
                q.radio_menu_message = orig
        except Exception:
            pass


RadioSelectView = CountryRadioSelectView


class SearchPickerLayoutView(discord.ui.LayoutView):
    """
    Discord Components V2 Search Results Picker matching Chip bot layout:
    - Container with brand accent color
    - Top header: '### There are X results'
    - Up to 10 Sections, each containing track title and duration/author, with right accessory button (✔)
    - Bottom ActionRow with Cancel button (❌ Cancel)
    """
    def __init__(self, music_cog: 'Music', user: Union[discord.Member, discord.User], tracks: list[Track]):
        super().__init__(timeout=60.0)
        self.music_cog = music_cog
        self.user = user
        self.tracks = tracks
        self.build_components()

    def build_components(self):
        self.clear_items()
        items = []
        count = len(self.tracks)
        items.append(discord.ui.TextDisplay(f"### There are {count} results"))

        for i, t in enumerate(self.tracks[:10]):
            btn = discord.ui.Button(
                emoji="✔",
                style=discord.ButtonStyle.primary,
                custom_id=f"spick_{i}"
            )
            btn.callback = self.make_callback(i)
            sec = discord.ui.Section(
                discord.ui.TextDisplay(f"**{t.clean_title}**\nDuration: {t.formatted_duration} • Author: {t.author}"),
                accessory=btn
            )
            items.append(sec)

        cancel_btn = discord.ui.Button(
            label="Cancel",
            emoji="❌",
            style=discord.ButtonStyle.danger,
            custom_id="scancel"
        )
        cancel_btn.callback = self.cancel_callback
        row = discord.ui.ActionRow(cancel_btn)
        items.append(row)

        cnt = discord.ui.Container(*items, accent_color=BRAND_COLOR)
        self.add_item(cnt)

    def make_callback(self, index: int):
        async def _callback(interaction: discord.Interaction):
            if interaction.user.id != self.user.id:
                embed = discord.Embed(
                    description=f"### {Emojis.WARNING} Only the search requester can select tracks.",
                    color=0xED4245
                )
                await interaction.response.send_message(embed=embed, ephemeral=True)
                return
            selected = self.tracks[index]
            self.stop()
            await interaction.response.defer()
            try:
                await interaction.message.delete()
            except Exception:
                pass
            await self.music_cog.enqueue_and_play(interaction, [selected])
        return _callback

    async def cancel_callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.user.id:
            embed = discord.Embed(
                description=f"### {Emojis.WARNING} Only the search requester can cancel this search.",
                color=0xED4245
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return
        self.stop()
        try:
            await interaction.message.delete()
        except Exception:
            pass


SearchPickerView = SearchPickerLayoutView


class AutoPlayBlockArtistModal(discord.ui.Modal, title="Block or Unblock Artist"):
    artist_input = discord.ui.TextInput(
        label="Artist Name",
        placeholder="e.g. Drake, Taylor Swift, Badshah...",
        required=True,
        min_length=2,
        max_length=60
    )

    def __init__(self, music_cog: 'Music', user_id: int):
        super().__init__()
        self.music_cog = music_cog
        self.user_id = user_id

    async def on_submit(self, interaction: discord.Interaction):
        artist_name = self.artist_input.value.strip()
        ap = AutoPlayService.get_instance()
        prof = ap.get_user_profile(self.user_id)
        a_low = artist_name.lower()
        existing_low = {str(a).strip().lower() for a in prof.blocked_artists}
        if a_low in existing_low:
            _, _, _ = ap.unblock_artist(self.user_id, artist_name)
            msg = f"{Emojis.CHECK_YES} Unblocked **{artist_name}**. AutoPlay may recommend them again."
        else:
            _, _, _ = ap.block_artist(self.user_id, artist_name)
            msg = f"{Emojis.REFUSED} Blocked **{artist_name}**. AutoPlay will never recommend songs by this artist."
        embed = discord.Embed(description=format_discord_emojis(f"### {msg}"), color=BRAND_COLOR)
        await interaction.response.send_message(embed=embed, ephemeral=True)


class AutoPlayUnblockModal(discord.ui.Modal, title="Unblock Artist"):
    artist_input = discord.ui.TextInput(
        label="Artist Name to Unblock",
        placeholder="Enter the exact or partial artist name...",
        required=True,
        min_length=1,
        max_length=60
    )

    def __init__(self, user_id: int):
        super().__init__()
        self.user_id = user_id

    async def on_submit(self, interaction: discord.Interaction):
        artist_name = self.artist_input.value.strip()
        ok, msg, remaining = AutoPlayService.get_instance().unblock_artist(self.user_id, artist_name)
        icon = Emojis.CHECK_YES if ok else Emojis.WARNING
        embed = discord.Embed(
            description=format_discord_emojis(f"### {icon} {msg}\nRemaining blocked artists: `{len(remaining)}`"),
            color=BRAND_COLOR
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)


class AutoPlayUnblockView(discord.ui.View):
    """Interactive selector allowing one-click unblocking of previously blocked artists."""

    def __init__(self, user_id: int):
        super().__init__(timeout=120.0)
        self.user_id = user_id
        self.build_components()

    def build_components(self):
        self.clear_items()
        prof = AutoPlayService.get_instance().get_user_profile(self.user_id)
        blocked = [str(b).strip() for b in prof.blocked_artists if str(b).strip()]

        if blocked:
            options = [
                discord.SelectOption(
                    label=b[:95],
                    value=b[:95],
                    description="Click to unblock this artist from AutoPlay"
                )
                for b in blocked[:25]
            ]
            select = discord.ui.Select(
                placeholder="Choose an artist to unblock...",
                options=options,
                custom_id="ap_select_unblock",
                row=0
            )
            select.callback = self.on_select_unblock
            self.add_item(select)

        btn_manual = discord.ui.Button(
            label="Type Artist Name",
            style=discord.ButtonStyle.secondary,
            custom_id="ap_unblock_manual",
            row=1
        )
        btn_manual.callback = self.on_manual_modal
        self.add_item(btn_manual)

    def build_embed(self) -> discord.Embed:
        prof = AutoPlayService.get_instance().get_user_profile(self.user_id)
        blocked = [str(b).strip() for b in prof.blocked_artists if str(b).strip()]
        if blocked:
            listed = "\n".join(f"• **{b}**" for b in blocked[:25])
            extra = f"\n*...and {len(blocked) - 25} more*" if len(blocked) > 25 else ""
            desc = (
                f"### Blocked Artists ({len(blocked)})\n"
                f"Select any artist below to remove them from your blocklist immediately:\n\n{listed}{extra}"
            )
        else:
            desc = format_discord_emojis(f"### {Emojis.CHECK_YES} No Blocked Artists\nAll previously blocked artists have been unblocked.")
        return discord.Embed(description=desc, color=BRAND_COLOR)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                embed=discord.Embed(description=format_discord_emojis(f"### {Emojis.WARNING} Only the requester can manage these blocked artists."), color=0xED4245),
                ephemeral=True
            )
            return False
        return True

    async def on_select_unblock(self, interaction: discord.Interaction):
        val = interaction.data["values"][0]
        ok, msg, _ = AutoPlayService.get_instance().unblock_artist(self.user_id, val)
        self.build_components()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)
        icon = Emojis.CHECK_YES if ok else Emojis.WARNING
        await interaction.followup.send(
            embed=discord.Embed(description=format_discord_emojis(f"### {icon} {msg}"), color=BRAND_COLOR),
            ephemeral=True
        )

    async def on_manual_modal(self, interaction: discord.Interaction):
        await interaction.response.send_modal(AutoPlayUnblockModal(self.user_id))


class AutoPlayFeedbackView(discord.ui.View):
    """
    Real-time interactive feedback row attached to AutoPlay recommendations:
    [👍 Like] [👎 Dislike] [🎶 More Like This] [✨ Discover] [⚙️ Tune Audia]
    """
    def __init__(self, music_cog: 'Music', queue: GuildMusicQueue, track: Track):
        super().__init__(timeout=300.0)
        self.music_cog = music_cog
        self.queue = queue
        self.track = track

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not self.music_cog._is_booster_or_admin(interaction.user, interaction.guild):
            embed = discord.Embed(
                description=f"### {Emojis.WARNING} Music commands and controls are exclusive to Boosters and Admins!",
                color=0xED4245
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Like", emoji=EmojiPartials.LIKE, style=discord.ButtonStyle.secondary, custom_id="ap_btn_like")
    async def on_like(self, interaction: discord.Interaction, button: discord.ui.Button):
        ok, msg = AutoPlayService.get_instance().record_explicit_feedback(
            interaction.user.id, self.track, "like"
        )
        button.style = discord.ButtonStyle.success
        button.disabled = True
        embed = discord.Embed(description=f"### {Emojis.APPROVED} {msg}", color=BRAND_COLOR)
        try:
            await interaction.response.edit_message(view=self)
            await interaction.followup.send(embed=embed, ephemeral=True)
        except Exception:
            await interaction.response.send_message(embed=embed, ephemeral=True)

    @discord.ui.button(label="Dislike", emoji=EmojiPartials.DISLIKE, style=discord.ButtonStyle.secondary, custom_id="ap_btn_dislike")
    async def on_dislike(self, interaction: discord.Interaction, button: discord.ui.Button):
        ok, msg = AutoPlayService.get_instance().record_explicit_feedback(
            interaction.user.id, self.track, "dislike"
        )
        button.style = discord.ButtonStyle.danger
        button.disabled = True
        # Invalidate current prefetch so next song avoids this style and delivers better recommendations
        self.queue.prefetched_autoplay_track = None
        self.queue.prefetched_autoplay_meta = None
        AutoPlayService.get_instance().trigger_prefetch(self.queue, self.music_cog.service)
        embed = discord.Embed(
            description=f"### {Emojis.REFUSED} {msg}\nCurrent playback will continue smoothly, and next selections will be refined.",
            color=BRAND_COLOR
        )
        try:
            await interaction.response.edit_message(view=self)
            await interaction.followup.send(embed=embed, ephemeral=True)
        except Exception:
            await interaction.response.send_message(embed=embed, ephemeral=True)

    @discord.ui.button(label="More Like This", emoji=EmojiPartials.SYNCINK_MUSIC, style=discord.ButtonStyle.secondary, custom_id="ap_btn_more")
    async def on_more(self, interaction: discord.Interaction, button: discord.ui.Button):
        ok, msg = AutoPlayService.get_instance().record_explicit_feedback(
            interaction.user.id, self.track, "more_like_this"
        )
        button.style = discord.ButtonStyle.primary
        button.disabled = True
        # Invalidate current prefetch so next song honors the new focus immediately
        self.queue.prefetched_autoplay_track = None
        self.queue.prefetched_autoplay_meta = None
        AutoPlayService.get_instance().trigger_prefetch(self.queue, self.music_cog.service)
        embed = discord.Embed(description=f"### {Emojis.AUDIA_AI} {msg}", color=BRAND_COLOR)
        try:
            await interaction.response.edit_message(view=self)
            await interaction.followup.send(embed=embed, ephemeral=True)
        except Exception:
            await interaction.response.send_message(embed=embed, ephemeral=True)

    @discord.ui.button(label="Discover", emoji="✨", style=discord.ButtonStyle.secondary, custom_id="ap_btn_discover")
    async def on_discover(self, interaction: discord.Interaction, button: discord.ui.Button):
        prof = AutoPlayService.get_instance().get_user_profile(interaction.user.id)
        if prof.discovery_mode == "balanced":
            prof.discovery_mode = "explore"
            mode_desc = "Fresh Discoveries & New Artists ✨"
        elif prof.discovery_mode == "explore":
            prof.discovery_mode = "familiar"
            mode_desc = "Familiar Favorites & Beloved Artists 🎵"
        else:
            prof.discovery_mode = "balanced"
            mode_desc = "Balanced (Favorites + Discoveries) ⚖️"
        AutoPlayService.get_instance().save_profiles()
        self.queue.prefetched_autoplay_track = None
        self.queue.prefetched_autoplay_meta = None
        AutoPlayService.get_instance().trigger_prefetch(self.queue, self.music_cog.service)
        embed = discord.Embed(
            description=f"### {Emojis.AUDIA_AI} Audia AI Discovery mode switched to **{mode_desc}**.",
            color=BRAND_COLOR
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @discord.ui.button(label="Tune Audia", emoji=EmojiPartials.SETTINGS, style=discord.ButtonStyle.secondary, custom_id="ap_btn_tune")
    async def on_tune(self, interaction: discord.Interaction, button: discord.ui.Button):
        view = AutoPlayControlCenterView(self.music_cog, interaction.user, self.queue)
        embed = view.build_embed()
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)


class AutoPlayControlCenterView(discord.ui.View):
    """
    Standard Discord UI View Interactive Control Center for AI AutoPlay:
    Uses branded Discord Embed for clear, reliable presentation across all clients and servers,
    with interactive dropdown select menus and controls for mood, language, and discovery style.
    """
    def __init__(self, music_cog: 'Music', user: Union[discord.Member, discord.User], queue: GuildMusicQueue):
        super().__init__(timeout=180.0)
        self.music_cog = music_cog
        self.user = user
        self.queue = queue
        self.build_components()

    def build_embed(self) -> discord.Embed:
        prof = AutoPlayService.get_instance().get_user_profile(self.user.id)
        status_str = f"**ENABLED** {Emojis.CHECK_YES}" if self.queue.autoplay else f"**DISABLED** {Emojis.REFUSED}"

        ctx = AutoPlayService.get_instance().build_recommendation_context(self.queue, fallback_user=self.user)
        mode_str = ctx.get("mode", "Personal")

        clean_artists = [a for a, _ in sorted(prof.artist_affinity.items(), key=lambda x: x[1], reverse=True) if a and not any(l in a.lower() for l in ["t-series", "sony music", "zee music", "tips", "yrf", "saregama"])]
        fav_artists = [f"`{a}`" for a in clean_artists[:3]]
        fav_str = ", ".join(fav_artists) if fav_artists else "*None yet (plays will auto-learn)*"

        disc_map = {
            "balanced": f"Balanced {Emojis.SCALE}",
            "familiar": f"Familiar {Emojis.SYNCINK_MUSIC}",
            "explore": f"Fresh Discoveries {Emojis.REFRESH}"
        }
        disc_str = disc_map.get(prof.discovery_mode, "Balanced")

        mood_genre_str = f"Genre: `{prof.manual_genre or 'Auto-Detect'}` • Mood: `{prof.manual_mood or 'Dynamic'}`"
        lang_str = f"`{prof.manual_language or 'All Languages / Dynamic'}`"

        desc = (
            f"### {Emojis.AUDIA_AI} Audia AI • Auto Play Control Center\n"
            f"Your personal intelligent music companion powered by **Audia AI by SyncInk** continuously learns your musical preferences and keeps high-fidelity audio playing seamlessly when the queue ends.\n\n"
            f"{Emojis.S_ARROW} **Status:** {status_str}\n"
            f"{Emojis.S_ARROW} **Listening Mode:** `{mode_str}`\n"
            f"{Emojis.S_ARROW} **Discovery Style:** {disc_str}\n"
            f"{Emojis.S_ARROW} **Style Focus:** {mood_genre_str}\n"
            f"{Emojis.S_ARROW} **Language Focus:** {lang_str}\n"
            f"{Emojis.S_ARROW} **Top Learned Artists:** {fav_str}\n\n"
            f"**Curation Styles & Moods:**\n"
            f"• {Emojis.ROMANTIC_SOULFUL} Romantic & Soulful\n"
            f"• {Emojis.LOFI_COFFEE} Lo-Fi & Chill\n"
            f"• {Emojis.KPOP} K-Pop & J-Pop\n"
            f"• {Emojis.INDIE_ACOUSTIC} Indie & Acoustic\n"
            f"• {Emojis.HIP_HOP} Hip-Hop & Rap\n"
            f"• {Emojis.ENERGETIC_HIGH_BPM} Energetic & High BPM\n"
            f"• {Emojis.EDM} EDM & Electronic Club\n"
            f"• {Emojis.PUNJABI_POP} Punjabi Pop & Urban\n"
            f"• {Emojis.REFRESH} Fresh Discoveries\n\n"
            f"-# Tune your personalized listening experience using the interactive controls below:"
        )

        embed = discord.Embed(description=format_discord_emojis(desc), color=BRAND_COLOR)
        return embed

    def build_components(self, use_unicode: bool = False):
        self.clear_items()
        prof = AutoPlayService.get_instance().get_user_profile(self.user.id)

        # 1. Select Menu: Mood & Genre
        mood_options = [
            discord.SelectOption(
                label="Romantic & Soulful",
                value="Romantic|Bollywood Romantic",
                description="Acoustic melodies, heartfelt love songs",
                emoji="💖" if use_unicode else EmojiPartials.ROMANTIC_SOULFUL
            ),
            discord.SelectOption(
                label="Lo-Fi & Chill",
                value="Relaxing|Lo-Fi Beats & Chillhop",
                description="Relaxing beats, study & chillhop vibes",
                emoji="☕" if use_unicode else EmojiPartials.LOFI_COFFEE
            ),
            discord.SelectOption(
                label="Energetic & High BPM",
                value="Energetic|Pop & R&B Hits",
                description="Uplifting pop hits, dance grooves",
                emoji="⚡" if use_unicode else EmojiPartials.ENERGETIC_HIGH_BPM
            ),
            discord.SelectOption(
                label="Punjabi Pop & Urban",
                value="Energetic|Punjabi Pop & Urban",
                description="Punjabi folk, urban pop & bass",
                emoji="🔥" if use_unicode else EmojiPartials.PUNJABI_POP
            ),
            discord.SelectOption(
                label="Hip-Hop & Rap",
                value="Energetic|Hip-Hop & Rap",
                description="Modern hip-hop, trap & rap rhythms",
                emoji="🎤" if use_unicode else EmojiPartials.HIP_HOP
            ),
            discord.SelectOption(
                label="Indie & Acoustic",
                value="Chill|Hindi Indie & Acoustic",
                description="Coffeehouse acoustic & indie vibes",
                emoji="🎸" if use_unicode else EmojiPartials.INDIE_ACOUSTIC
            ),
            discord.SelectOption(
                label="EDM & Electronic Club",
                value="Energetic|EDM & Electronic Club",
                description="Festival electronic club, melodic EDM",
                emoji="🎧" if use_unicode else EmojiPartials.EDM
            ),
            discord.SelectOption(
                label="K-Pop & J-Pop",
                value="Energetic|K-Pop",
                description="Korean pop & Japanese anime hits",
                emoji="✨" if use_unicode else EmojiPartials.KPOP
            ),
            discord.SelectOption(
                label="↺ Reset Genre & Mood",
                value="reset",
                description="Clear focus; let AI dynamically adapt",
                emoji="🔄" if use_unicode else EmojiPartials.REFRESH
            ),
        ]
        mood_select = discord.ui.Select(
            placeholder="🎭 Select Preferred Mood & Genre...",
            options=mood_options,
            custom_id="ap_select_mood",
            row=0
        )
        mood_select.callback = self.on_mood_select
        self.add_item(mood_select)

        # 2. Select Menu: Language
        lang_options = [
            discord.SelectOption(label="Hindi + English (Bilingual)", value="Hindi + English", description="Seamless blend of Bollywood, Hindi Indie & English Pop", emoji="🇮🇳"),
            discord.SelectOption(label="Hindi / Bollywood", value="Hindi", description="Bollywood hits, Hindi indie & romantic tracks", emoji="🇮🇳"),
            discord.SelectOption(label="English / International", value="English", description="Global pop, billboard hits & English rock", emoji="🌐"),
            discord.SelectOption(label="Punjabi", value="Punjabi", description="Punjabi pop, urban beats & bhangra", emoji="🔥" if use_unicode else EmojiPartials.PUNJABI_POP),
            discord.SelectOption(label="Korean / K-Pop", value="Korean", description="K-Pop idols, OSTs & Korean R&B", emoji="✨" if use_unicode else EmojiPartials.KPOP),
            discord.SelectOption(label="Japanese / Anime", value="Japanese", description="J-Pop, J-Rock & anime OSTs", emoji="🇯🇵"),
            discord.SelectOption(label="Spanish / Latin", value="Spanish", description="Reggaeton, latin pop & urban latino", emoji="🇪🇸"),
            discord.SelectOption(label="↺ Any Language (Auto)", value="reset", description="Dynamic language adaptation based on session", emoji="🔄" if use_unicode else EmojiPartials.REFRESH),
        ]
        lang_select = discord.ui.Select(
            placeholder="🌐 Select Preferred Language...",
            options=lang_options,
            custom_id="ap_select_lang",
            row=1
        )
        lang_select.callback = self.on_lang_select
        self.add_item(lang_select)

        # 3. Select Menu: Discovery Mode
        disc_options = [
            discord.SelectOption(
                label="Balanced (Recommended)",
                value="balanced",
                description="Harmonious blend of favorites & new discoveries",
                emoji="⚖️" if use_unicode else EmojiPartials.SCALE,
                default=(prof.discovery_mode == "balanced")
            ),
            discord.SelectOption(
                label="Familiar Favorites",
                value="familiar",
                description="Stick primarily to songs & artists you love",
                emoji="🎵" if use_unicode else EmojiPartials.SYNCINK_MUSIC,
                default=(prof.discovery_mode == "familiar")
            ),
            discord.SelectOption(
                label="Fresh Discoveries",
                value="explore",
                description="Surfaces exciting new tracks & emerging artists",
                emoji="🔄" if use_unicode else EmojiPartials.REFRESH,
                default=(prof.discovery_mode == "explore")
            ),
        ]
        disc_select = discord.ui.Select(
            placeholder="✨ Choose Discovery Style...",
            options=disc_options,
            custom_id="ap_select_disc",
            row=2
        )
        disc_select.callback = self.on_disc_select
        self.add_item(disc_select)

        # 4. Bottom Row: Toggle ON/OFF, Block Artist, View Taste Profile
        toggle_label = "Turn OFF AutoPlay" if self.queue.autoplay else "Turn ON AutoPlay"
        toggle_style = discord.ButtonStyle.danger if self.queue.autoplay else discord.ButtonStyle.success
        btn_toggle = discord.ui.Button(
            label=toggle_label,
            style=toggle_style,
            custom_id="ap_btn_toggle",
            row=3
        )
        btn_toggle.callback = self.on_toggle

        btn_block = discord.ui.Button(
            label="Block Artist",
            emoji="🚫",
            style=discord.ButtonStyle.secondary,
            custom_id="ap_btn_block",
            row=3
        )
        btn_block.callback = self.on_block_artist

        btn_unblock = discord.ui.Button(
            label="Unblock Artist",
            emoji="🔓",
            style=discord.ButtonStyle.secondary,
            custom_id="ap_btn_unblock",
            row=3
        )
        btn_unblock.callback = self.on_unblock_artist

        btn_profile = discord.ui.Button(
            label="My Taste Profile",
            emoji="📊",
            style=discord.ButtonStyle.secondary,
            custom_id="ap_btn_profile",
            row=3
        )
        btn_profile.callback = self.on_view_profile

        self.add_item(btn_toggle)
        self.add_item(btn_block)
        self.add_item(btn_unblock)
        self.add_item(btn_profile)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user.id:
            embed = discord.Embed(
                description=f"### {Emojis.WARNING} Only the requester can configure this AutoPlay control panel.",
                color=0xED4245
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return False
        return True

    async def on_mood_select(self, interaction: discord.Interaction):
        val = interaction.data["values"][0]
        prof = AutoPlayService.get_instance().get_user_profile(self.user.id)
        if val == "reset":
            prof.manual_mood = None
            prof.manual_genre = None
            msg = "Reset Mood & Genre. Audia AI will dynamically adapt."
        else:
            mood, genre = val.split("|", 1)
            prof.manual_mood = mood
            prof.manual_genre = genre
            msg = f"Set Mood to **{mood}** and Genre to **{genre}**."
        AutoPlayService.get_instance().save_profiles()
        self.queue.prefetched_autoplay_track = None
        self.queue.prefetched_autoplay_meta = None
        AutoPlayService.get_instance().trigger_prefetch(self.queue, self.music_cog.service)
        self.build_components()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)
        embed_msg = discord.Embed(description=format_discord_emojis(f"### {Emojis.APPROVED} {msg}"), color=BRAND_COLOR)
        await interaction.followup.send(embed=embed_msg, ephemeral=True)

    async def on_lang_select(self, interaction: discord.Interaction):
        val = interaction.data["values"][0]
        prof = AutoPlayService.get_instance().get_user_profile(self.user.id)
        if val == "reset":
            prof.manual_language = None
            msg = "Language set to Auto-Detect across all languages."
        elif val == "Hindi + English":
            prof.manual_language = val
            msg = "Set preferred language focus to **Hindi + English (Bilingual)**."
        else:
            prof.manual_language = val
            msg = f"Set preferred language focus to **{val}**."
        AutoPlayService.get_instance().save_profiles()
        self.queue.prefetched_autoplay_track = None
        self.queue.prefetched_autoplay_meta = None
        AutoPlayService.get_instance().trigger_prefetch(self.queue, self.music_cog.service)
        self.build_components()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)
        embed_msg = discord.Embed(description=format_discord_emojis(f"### {Emojis.APPROVED} {msg}"), color=BRAND_COLOR)
        await interaction.followup.send(embed=embed_msg, ephemeral=True)

    async def on_disc_select(self, interaction: discord.Interaction):
        val = interaction.data["values"][0]
        prof = AutoPlayService.get_instance().get_user_profile(self.user.id)
        prof.discovery_mode = val
        AutoPlayService.get_instance().save_profiles()
        self.queue.prefetched_autoplay_track = None
        self.queue.prefetched_autoplay_meta = None
        AutoPlayService.get_instance().trigger_prefetch(self.queue, self.music_cog.service)
        self.build_components()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)
        embed_msg = discord.Embed(description=format_discord_emojis(f"### {Emojis.APPROVED} Discovery mode updated to **{val.title()}**."), color=BRAND_COLOR)
        await interaction.followup.send(embed=embed_msg, ephemeral=True)

    async def on_toggle(self, interaction: discord.Interaction):
        self.queue.autoplay = not self.queue.autoplay
        status = "ENABLED" if self.queue.autoplay else "DISABLED"
        if self.queue.autoplay:
            AutoPlayService.get_instance().trigger_prefetch(self.queue, self.music_cog.service)
        else:
            self.queue.prefetched_autoplay_track = None
            self.queue.prefetched_autoplay_meta = None
        if self.queue.now_playing_message and self.queue.current_track:
            try:
                await self.queue.now_playing_message.edit(view=MusicPlayerLayoutView(self.music_cog, self.queue))
            except Exception:
                pass
        self.build_components()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)
        embed_msg = discord.Embed(description=format_discord_emojis(f"### {Emojis.AUDIA_AI} Audia AI AutoPlay is now **{status}**."), color=BRAND_COLOR)
        await interaction.followup.send(embed=embed_msg, ephemeral=True)

    async def on_block_artist(self, interaction: discord.Interaction):
        await interaction.response.send_modal(AutoPlayBlockArtistModal(self.music_cog, self.user.id))

    async def on_unblock_artist(self, interaction: discord.Interaction):
        prof = AutoPlayService.get_instance().get_user_profile(self.user.id)
        blocked = [str(b).strip() for b in prof.blocked_artists if str(b).strip()]
        if not blocked:
            embed = discord.Embed(
                description=format_discord_emojis(f"### {Emojis.WARNING} No Blocked Artists\nYou have not blocked any artists yet. Click **Block Artist** to exclude an artist."),
                color=BRAND_COLOR
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return
        unblock_view = AutoPlayUnblockView(self.user.id)
        await interaction.response.send_message(embed=unblock_view.build_embed(), view=unblock_view, ephemeral=True)

    async def on_view_profile(self, interaction: discord.Interaction):
        prof = AutoPlayService.get_instance().get_user_profile(self.user.id)
        blocked_set = {str(b).strip().lower() for b in prof.blocked_artists if str(b).strip()}
        clean_artists = [
            a for a, score in sorted(prof.artist_affinity.items(), key=lambda x: x[1], reverse=True)
            if a and score > 0 and str(a).strip().lower() not in blocked_set
            and not any(l in a.lower() for l in ["t-series", "sony music", "zee music", "tips", "yrf", "saregama"])
        ]
        top_art = [f"• **{a}** (score: {prof.artist_affinity[a]:.1f})" for a in clean_artists[:5]]
        top_gen = [f"• **{g}** (score: {s:.1f})" for g, s in sorted(prof.genre_affinity.items(), key=lambda x: x[1], reverse=True)[:5]]
        blocked = [f"`{b}`" for b in prof.blocked_artists[:10]]

        art_text = "\n".join(top_art) if top_art else "*No artist history yet.*"
        gen_text = "\n".join(top_gen) if top_gen else "*No genre history yet.*"
        block_text = ", ".join(blocked) if blocked else "*None.*"

        memorized_count = len(prof.memorized_tracks)
        top_memorized = [
            f"• **{item['title']}** — *{item['artist']}* (`{item.get('play_count', 1)}` plays)"
            for item in sorted(prof.memorized_tracks, key=lambda x: x.get("play_count", 1), reverse=True)[:4]
        ]
        mem_text = "\n".join(top_memorized) if top_memorized else "*Songs will automatically be memorized as you play.*"

        hours = round(prof.total_listen_seconds / 3600.0, 1)

        p_embed = discord.Embed(
            description=(
                f"### {Emojis.AUDIA_AI} Audia AI • Personal Music Intelligence Profile\n"
                f"**Total Songs Listened:** `{prof.total_listened}`  •  **Full Listens:** `{prof.completed_listens}` (`{hours}h` total)\n"
                f"**Memorized Tracks:** `{memorized_count}`  •  **Liked:** `{len(prof.liked_tracks)}`  •  **Disliked:** `{len(prof.disliked_tracks)}`\n"
                f"**Skips Tracked:** `{len(prof.skipped_tracks)}`  •  **Queue Deletions:** `{len(prof.deleted_tracks)}`\n\n"
                f"**Top Memorized Songs:**\n{mem_text}\n\n"
                f"**Top Learned Artists:**\n{art_text}\n\n"
                f"**Top Learned Genres:**\n{gen_text}\n\n"
                f"**Blocked Artists:**\n{block_text}\n\n"
                f"-# Every member has their own independent Audia AI profile, completely private to you."
            ),
            color=BRAND_COLOR
        )
        await interaction.response.send_message(embed=p_embed, ephemeral=True)

class FilterStatusLayoutView(discord.ui.LayoutView):
    """Discord Components V2 status card shown when an audio filter preset is applied or disabled."""

    def __init__(
        self,
        music_cog: 'Music',
        guild_id: int,
        res: Dict[str, Any],
        preset_label: Optional[str] = None,
    ):
        super().__init__(timeout=180.0)
        fid = (res.get("filter_id") or "off").strip().lower()
        preset = FILTER_PRESETS.get(fid)
        if fid == "off":
            title_line = "### Audio Filter: Off (Clean Default)"
            desc_line = "Natural 48 kHz streaming with post-gain clipping protection."
        elif fid == "custom":
            disp_name = preset_label or res.get("name") or "Custom Mix"
            title_line = f"### Audio Filter Active: {disp_name}"
            desc_line = "Personalized EQ and spatial mix with post-gain limiter protection."
        else:
            disp_name = preset_label or (preset.name if preset else res.get("name", fid))
            title_line = f"### Audio Filter Active: {disp_name}"
            desc_line = preset.description if preset else "Studio audio effect active."

        sec = discord.ui.Section(
            discord.ui.TextDisplay(f"{title_line}\n{desc_line}"),
            accessory=discord.ui.Thumbnail(get_filter_thumbnail_url(fid)),
        )
        sep = discord.ui.Separator(visible=True, spacing=discord.enums.SeparatorSpacing.small)

        spd = float(res.get("speed", 1.0) or 1.0)
        footer_lines = []
        if fid == "off":
            if res.get("switched_live"):
                pos_s = float(res.get("position") or 0.0)
                if pos_s > 0:
                    footer_lines.append(f"-# Speed: 1.00x • Seamlessly switched at {format_duration(int(pos_s))}")
                else:
                    footer_lines.append("-# Speed: 1.00x • Applied smoothly to live playback")
            else:
                footer_lines.append("-# Speed: 1.00x • Natural transparent audio")
        else:
            if res.get("switched_live"):
                pos_s = float(res.get("position") or 0.0)
                if pos_s > 0:
                    footer_lines.append(f"-# Speed: {spd:.2f}x • Seamlessly switched at {format_duration(int(pos_s))}")
                else:
                    footer_lines.append(f"-# Speed: {spd:.2f}x • Applied smoothly to live playback")
            else:
                footer_lines.append(f"-# Speed: {spd:.2f}x • Ready for playback")
            if res.get("headphones_recommended"):
                footer_lines.append("-# Best with headphones")
            if res.get("speed_disabled_for_live"):
                footer_lines.append("-# Live radio stream: speed and pitch locked at 1.00x")

        footer = discord.ui.TextDisplay("\n".join(footer_lines))
        self.add_item(discord.ui.Container(sec, sep, footer, accent_color=BRAND_COLOR))


class CustomPresetSaveModal(discord.ui.Modal, title="Save Custom Filter Preset"):
    """Name-only modal so users never need to type raw numbers."""

    preset_name = discord.ui.TextInput(
        label="Preset Name",
        placeholder="e.g. Warm Night Drive",
        max_length=32,
        required=True,
    )

    def __init__(self, custom_view: 'CustomFilterView'):
        super().__init__()
        self.custom_view = custom_view

    async def on_submit(self, interaction: discord.Interaction):
        raw_name = str(self.preset_name.value or "").strip()
        ok, info, norm = await FilterService.save_user_preset(interaction.user.id, raw_name, self.custom_view.params)
        if not ok:
            await interaction.response.send_message(
                embed=make_error_embed(description=info, is_warning=True),
                ephemeral=True,
            )
            return

        self.custom_view.saved_presets = await FilterService.list_user_presets(self.custom_view.user_id)
        self.custom_view.selected_saved_name = info
        self.custom_view.build_components()
        if self.custom_view.message:
            try:
                await self.custom_view.message.edit(view=self.custom_view)
            except Exception:
                pass

        res_saved = {
            "filter_id": "custom",
            "name": info,
            "speed": norm.get("speed", 1.0),
            "headphones_recommended": bool(norm.get("rotation", 0.0) > 0.05 or norm.get("width", 0.0) > 0.25),
        }
        await interaction.response.send_message(
            view=FilterStatusLayoutView(
                self.custom_view.music_cog,
                self.custom_view.guild_id,
                res_saved,
                preset_label=f"Saved: {info}",
            ),
            ephemeral=True,
        )


class CustomFilterView(discord.ui.LayoutView):
    """Components V2 Custom Studio with - / + buttons, Reset, Save, Load/Delete, and Back."""

    def __init__(
        self,
        music_cog: 'Music',
        guild_id: int,
        user_id: int,
        params: Optional[Dict[str, Any]] = None,
        selected_param: str = "bass",
        saved_presets: Optional[list] = None,
        selected_saved_name: Optional[str] = None,
        last_result: Optional[Dict[str, Any]] = None,
        message: Optional[discord.Message] = None,
    ):
        super().__init__(timeout=180.0)
        self.music_cog = music_cog
        self.guild_id = guild_id
        self.user_id = user_id
        self.params = normalize_custom_params(params)
        self.selected_param = selected_param if selected_param in CUSTOM_FILTER_LIMITS else "bass"
        self.saved_presets = saved_presets or []
        self.selected_saved_name = selected_saved_name
        self.last_result = last_result
        self.message = message
        self.build_components()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        queue = self.music_cog.service.get_queue(interaction.guild_id) if interaction.guild_id else None
        allowed = await self.music_cog._has_panel_access(interaction.guild, interaction.user, self.user_id, queue)
        if not allowed:
            await interaction.response.send_message(
                embed=make_error_embed(
                    description="Only the person who opened this filter panel or a DJ can control it.",
                    is_warning=True,
                ),
                ephemeral=True,
            )
            return False
        return True

    def build_components(self):
        self.clear_items()
        c_partial = get_filter_partial_emoji("custom")
        _, sel_lbl, _, _ = CUSTOM_FILTER_STEPS[self.selected_param]
        lo, hi, _ = CUSTOM_FILTER_LIMITS[self.selected_param]
        cur_val = self.params[self.selected_param]
        cur_val_str = format_custom_param_value(self.selected_param, cur_val)

        header_text = (
            f"### Custom Audio Filter\n"
            f"Selected: **{sel_lbl}** ({cur_val_str}, limits {lo:g} to {hi:g})"
        )
        sec = discord.ui.Section(
            discord.ui.TextDisplay(header_text),
            accessory=discord.ui.Thumbnail(get_filter_thumbnail_url("custom")),
        )

        param_options = []
        for key in CUSTOM_FILTER_LIMITS:
            _, lbl, _, short_desc = CUSTOM_FILTER_STEPS[key]
            val_s = format_custom_param_value(key, self.params[key])
            param_options.append(
                discord.SelectOption(
                    label=f"{lbl} ({val_s})"[:100],
                    value=key,
                    description=short_desc[:100],
                    emoji=c_partial,
                    default=(key == self.selected_param),
                )
            )

        self.param_select = discord.ui.Select(
            placeholder="Choose setting to adjust...",
            min_values=1,
            max_values=1,
            options=param_options,
        )
        self.param_select.callback = self.on_param_select

        self.btn_minus = discord.ui.Button(
            label="-",
            style=discord.ButtonStyle.secondary,
            disabled=(cur_val <= lo + 1e-6),
        )
        self.btn_minus.callback = self.on_minus

        self.btn_plus = discord.ui.Button(
            label="+",
            style=discord.ButtonStyle.primary,
            disabled=(cur_val >= hi - 1e-6),
        )
        self.btn_plus.callback = self.on_plus

        self.btn_reset = discord.ui.Button(
            label="Reset",
            style=discord.ButtonStyle.danger,
            emoji=get_filter_partial_emoji("off"),
        )
        self.btn_reset.callback = self.on_reset

        self.btn_save = discord.ui.Button(
            label="Save",
            style=discord.ButtonStyle.success,
            emoji=EmojiPartials.APPROVED,
        )
        self.btn_save.callback = self.on_save

        self.btn_back = discord.ui.Button(
            label="Back",
            style=discord.ButtonStyle.secondary,
            emoji=EmojiPartials.PREVIOUS,
        )
        self.btn_back.callback = self.on_back

        items: list = [
            sec,
            discord.ui.ActionRow(self.param_select),
            discord.ui.ActionRow(self.btn_minus, self.btn_plus, self.btn_reset, self.btn_save, self.btn_back),
        ]

        if self.saved_presets:
            saved_options = []
            for p in self.saved_presets[:25]:
                pname = p["preset_name"]
                saved_options.append(
                    discord.SelectOption(
                        label=pname[:100],
                        value=pname[:100],
                        description=get_preset_display_name("custom", p["params"])[:100],
                        emoji=c_partial,
                        default=(pname == self.selected_saved_name),
                    )
                )
            self.saved_select = discord.ui.Select(
                placeholder="Load saved preset...",
                min_values=1,
                max_values=1,
                options=saved_options,
            )
            self.saved_select.callback = self.on_load_saved
            items.append(discord.ui.ActionRow(self.saved_select))

            if self.selected_saved_name and any(p["preset_name"] == self.selected_saved_name for p in self.saved_presets):
                self.btn_delete_saved = discord.ui.Button(
                    label=f"Delete '{self.selected_saved_name}'"[:80],
                    style=discord.ButtonStyle.danger,
                    emoji=EmojiPartials.DELETE,
                )
                self.btn_delete_saved.callback = self.on_delete_saved
                items.append(discord.ui.ActionRow(self.btn_delete_saved))

        def _fv(k: str) -> str:
            return format_custom_param_value(k, self.params[k])

        footer_lines = [
            f"-# Bass: {_fv('bass')} • Mid: {_fv('mid')} • Treble: {_fv('treble')} • Width: {_fv('width')}",
            f"-# Speed: {_fv('speed')} • Pitch: {_fv('pitch')} • 8D Rotation: {_fv('rotation')} • Reverb: {_fv('reverb')}",
        ]
        if self.params.get("rotation", 0.0) > 0.05 or self.params.get("width", 0.0) > 0.25:
            footer_lines.append("-# Best with headphones")
        elif self.last_result and self.last_result.get("speed_disabled_for_live"):
            footer_lines.append("-# Live radio stream: speed and pitch locked at 1.00x")
        elif self.last_result and self.last_result.get("switched_live"):
            pos_s = float(self.last_result.get("position") or 0.0)
            if pos_s > 0:
                footer_lines.append(f"-# Switched at {format_duration(int(pos_s))}")

        items.append(discord.ui.Separator(visible=True, spacing=discord.enums.SeparatorSpacing.small))
        items.append(discord.ui.TextDisplay("\n".join(footer_lines)))
        self.add_item(discord.ui.Container(*items, accent_color=BRAND_COLOR))

    async def on_param_select(self, interaction: discord.Interaction):
        self.selected_param = self.param_select.values[0]
        self.build_components()
        await interaction.response.edit_message(view=self)

    async def _step_and_apply(self, interaction: discord.Interaction, direction: int):
        await interaction.response.defer()
        self.params = step_custom_param(self.params, self.selected_param, direction)
        is_neutral = all(abs(self.params[k] - dft) <= 1e-3 for k, (_, _, dft) in CUSTOM_FILTER_LIMITS.items())
        fid = "off" if is_neutral else "custom"
        self.last_result = await self.music_cog.apply_filter_for_guild(
            interaction.guild_id, fid, self.params if fid == "custom" else None
        )
        self.build_components()
        await interaction.edit_original_response(view=self)

    async def on_minus(self, interaction: discord.Interaction):
        await self._step_and_apply(interaction, -1)

    async def on_plus(self, interaction: discord.Interaction):
        await self._step_and_apply(interaction, +1)

    async def on_reset(self, interaction: discord.Interaction):
        await interaction.response.defer()
        self.params = normalize_custom_params({})
        self.selected_saved_name = None
        self.last_result = await self.music_cog.apply_filter_for_guild(interaction.guild_id, "off", None)
        self.build_components()
        await interaction.edit_original_response(view=self)

    async def on_save(self, interaction: discord.Interaction):
        self.message = interaction.message or self.message
        await interaction.response.send_modal(CustomPresetSaveModal(self))

    async def on_load_saved(self, interaction: discord.Interaction):
        await interaction.response.defer()
        pname = self.saved_select.values[0]
        saved = await FilterService.get_user_preset(self.user_id, pname)
        if not saved:
            await interaction.followup.send(
                embed=make_error_embed(description=f"Preset `{pname}` no longer exists.", is_warning=True),
                ephemeral=True,
            )
            return
        self.params = normalize_custom_params(saved["params"])
        self.selected_saved_name = saved["preset_name"]
        self.last_result = await self.music_cog.apply_filter_for_guild(interaction.guild_id, "custom", self.params)
        self.build_components()
        await interaction.edit_original_response(view=self)

    async def on_delete_saved(self, interaction: discord.Interaction):
        if not self.selected_saved_name:
            return
        await interaction.response.defer()
        ok, info = await FilterService.delete_user_preset(self.user_id, self.selected_saved_name)
        if ok:
            self.saved_presets = await FilterService.list_user_presets(self.user_id)
            self.selected_saved_name = None
            self.build_components()
            await interaction.edit_original_response(view=self)
        else:
            await interaction.followup.send(embed=make_error_embed(description=info, is_warning=True), ephemeral=True)

    async def on_back(self, interaction: discord.Interaction):
        queue = self.music_cog.service.get_queue(interaction.guild_id)
        saved = await FilterService.list_user_presets(self.user_id)
        panel_view = FilterMenuView(
            self.music_cog,
            self.guild_id,
            self.user_id,
            queue.active_filter_id,
            saved,
            last_result=self.last_result,
            message=interaction.message or self.message,
        )
        await interaction.response.edit_message(view=panel_view)


class FilterMenuView(discord.ui.LayoutView):
    """Components V2 unified filter panel with preset dropdown, saved presets, Turn Off, and Custom."""

    def __init__(
        self,
        music_cog: 'Music',
        guild_id: int,
        user_id: int,
        active_filter_id: str = "off",
        saved_presets: Optional[list] = None,
        last_result: Optional[Dict[str, Any]] = None,
        preset_label: Optional[str] = None,
        message: Optional[discord.Message] = None,
    ):
        super().__init__(timeout=180.0)
        self.music_cog = music_cog
        self.guild_id = guild_id
        self.user_id = user_id
        self.active_filter_id = active_filter_id or "off"
        self.saved_presets = saved_presets or []
        self.last_result = last_result
        self.preset_label = preset_label
        self.message = message
        self.build_components()

    def build_components(self):
        self.clear_items()
        queue = self.music_cog.service.get_queue(self.guild_id)
        fid = self.active_filter_id or getattr(queue, "active_filter_id", "off") or "off"
        fparams = getattr(queue, "active_filter_params", None)
        preset = FILTER_PRESETS.get(fid)
        active_name = self.preset_label or get_preset_display_name(fid, fparams, include_headphone_tag=False)

        if fid == "off":
            title_line = "### Audio Filter Studio"
            desc_line = "Active filter: Off (Clean Default)."
        else:
            title_line = f"### Audio Filter Studio — {active_name}"
            desc_line = (
                preset.description
                if preset
                else "Custom EQ and spatial mix active."
            )

        sec = discord.ui.Section(
            discord.ui.TextDisplay(f"{title_line}\n{desc_line}"),
            accessory=discord.ui.Thumbnail(get_filter_thumbnail_url(fid)),
        )

        preset_options = []
        for pid, p in list(FILTER_PRESETS.items())[:25]:
            hp_badge = " (Best with headphones)" if p.headphones_recommended else ""
            label = f"{p.name}{hp_badge}"[:100]
            preset_options.append(
                discord.SelectOption(
                    label=label,
                    value=pid,
                    description=p.description[:100],
                    emoji=get_filter_partial_emoji(pid),
                    default=(pid == fid),
                )
            )
        self.preset_select = discord.ui.Select(
            placeholder="Choose an audio filter preset...",
            min_values=1,
            max_values=1,
            options=preset_options,
        )
        self.preset_select.callback = self.on_preset_select

        items: list = [sec, discord.ui.ActionRow(self.preset_select)]

        if self.saved_presets:
            c_partial = get_filter_partial_emoji("custom")
            custom_options = []
            for sp in self.saved_presets[:25]:
                pname = sp["preset_name"]
                custom_options.append(
                    discord.SelectOption(
                        label=pname[:100],
                        value=pname[:100],
                        description=get_preset_display_name("custom", sp["params"])[:100],
                        emoji=c_partial,
                    )
                )
            self.custom_select = discord.ui.Select(
                placeholder="Or load a saved custom preset...",
                min_values=1,
                max_values=1,
                options=custom_options,
            )
            self.custom_select.callback = self.on_custom_select
            items.append(discord.ui.ActionRow(self.custom_select))

        self.btn_off = discord.ui.Button(
            label="Turn Off",
            style=discord.ButtonStyle.secondary,
            emoji=get_filter_partial_emoji("off"),
        )
        self.btn_off.callback = self.btn_off_callback

        self.btn_custom = discord.ui.Button(
            label="Custom",
            style=discord.ButtonStyle.primary,
            emoji=get_filter_partial_emoji("custom"),
        )
        self.btn_custom.callback = self.btn_custom_callback
        items.append(discord.ui.ActionRow(self.btn_off, self.btn_custom))

        spd = float((self.last_result or {}).get("speed") or getattr(queue, "active_speed", 1.0) or 1.0)
        hp_rec = bool((self.last_result or {}).get("headphones_recommended")) or bool(
            preset.headphones_recommended if preset else (
                fid == "custom" and isinstance(fparams, dict) and (fparams.get("rotation", 0.0) > 0.05 or fparams.get("width", 0.0) > 0.25)
            )
        )
        status_line = f"-# Active: {active_name} • Speed: {spd:.2f}x"
        if self.last_result and self.last_result.get("switched_live"):
            pos_s = float(self.last_result.get("position") or 0.0)
            if pos_s > 0:
                status_line += f" • Switched at {format_duration(int(pos_s))}"

        footer_lines = [status_line]
        if hp_rec and fid == "custom":
            footer_lines.append("-# Best with headphones")
        if self.last_result and self.last_result.get("speed_disabled_for_live"):
            footer_lines.append("-# Live radio stream: speed and pitch locked at 1.00x")

        items.append(discord.ui.Separator(visible=True, spacing=discord.enums.SeparatorSpacing.small))
        items.append(discord.ui.TextDisplay("\n".join(footer_lines)))
        self.add_item(discord.ui.Container(*items, accent_color=BRAND_COLOR))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        queue = self.music_cog.service.get_queue(interaction.guild_id) if interaction.guild_id else None
        allowed = await self.music_cog._has_panel_access(interaction.guild, interaction.user, self.user_id, queue)
        if not allowed:
            await interaction.response.send_message(
                embed=make_error_embed(
                    description="Only the person who opened this filter panel or a DJ can control it.",
                    is_warning=True,
                ),
                ephemeral=True,
            )
            return False
        return True

    async def on_preset_select(self, interaction: discord.Interaction):
        await interaction.response.defer()
        fid = self.preset_select.values[0]
        self.active_filter_id = fid
        self.preset_label = None
        self.last_result = await self.music_cog.apply_filter_for_guild(interaction.guild_id, fid, None)
        self.build_components()
        try:
            await interaction.edit_original_response(view=self)
        except Exception:
            await interaction.followup.send(
                view=self.music_cog._build_filter_status_view(interaction.guild_id, self.last_result),
                ephemeral=True,
            )

    async def on_custom_select(self, interaction: discord.Interaction):
        await interaction.response.defer()
        pname = self.custom_select.values[0]
        saved = await FilterService.get_user_preset(self.user_id, pname)
        if not saved:
            saved = await FilterService.get_user_preset(interaction.user.id, pname)
        if not saved:
            await interaction.followup.send(
                embed=make_error_embed(description=f"Preset `{pname}` no longer exists.", is_warning=True),
                ephemeral=True,
            )
            return
        self.active_filter_id = "custom"
        self.preset_label = saved["preset_name"]
        self.last_result = await self.music_cog.apply_filter_for_guild(interaction.guild_id, "custom", saved["params"])
        self.build_components()
        try:
            await interaction.edit_original_response(view=self)
        except Exception:
            await interaction.followup.send(
                view=self.music_cog._build_filter_status_view(interaction.guild_id, self.last_result, preset_label=saved["preset_name"]),
                ephemeral=True,
            )

    async def btn_off_callback(self, interaction: discord.Interaction):
        await interaction.response.defer()
        self.active_filter_id = "off"
        self.preset_label = None
        self.last_result = await self.music_cog.apply_filter_for_guild(interaction.guild_id, "off", None)
        self.build_components()
        try:
            await interaction.edit_original_response(view=self)
        except Exception:
            await interaction.followup.send(
                view=self.music_cog._build_filter_status_view(interaction.guild_id, self.last_result),
                ephemeral=True,
            )

    async def btn_custom_callback(self, interaction: discord.Interaction):
        queue = self.music_cog.service.get_queue(interaction.guild_id)
        cur_params = queue.active_filter_params if queue.active_filter_id == "custom" else {}
        saved = await FilterService.list_user_presets(self.user_id)
        cview = CustomFilterView(
            self.music_cog,
            self.guild_id,
            self.user_id,
            params=cur_params,
            saved_presets=saved,
            message=interaction.message or self.message,
        )
        await interaction.response.edit_message(view=cview)


class Music(commands.Cog):
    """High-fidelity Discord Radio & Music Playback System."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.service = MusicService.get_instance()
        self._saved_session_audio: Dict[int, Dict[str, Any]] = {}

    def notify_dashboard(self, guild_id: int):
        """Dispatches immediate real-time playback update to connected web dashboard clients."""
        try:
            from services.web.websocket import notify_guild_playback_changed
            notify_guild_playback_changed(guild_id, self.bot)
        except Exception:
            pass

    async def get_dedicated_text_channel(self, guild: Optional[discord.Guild]) -> Optional[discord.TextChannel]:
        """Resolves the configured dedicated music text channel for a guild."""
        if not guild:
            return None
        try:
            from services.settings_service import SettingsService
            settings = await SettingsService.get_guild_settings(guild.id)
            cid = settings.get("music_channel_id")
            if cid:
                ch = guild.get_channel(int(cid))
                if not ch:
                    try:
                        ch = await self.bot.fetch_channel(int(cid))
                    except Exception:
                        ch = None
                if ch and isinstance(ch, discord.TextChannel) and ch.permissions_for(guild.me).send_messages:
                    return ch
        except Exception as e:
            log.warning(f"[Music] Error resolving dedicated music channel for guild {guild.id}: {e}")
        return None

    def _music_allowed_guild_id(self) -> Optional[int]:
        """Keep music commands in configured guild if specified; otherwise open across servers."""
        raw_guild_id = os.getenv("MUSIC_ALLOWED_GUILD_ID")
        if raw_guild_id and raw_guild_id.strip() and raw_guild_id.strip() != "0":
            try:
                return int(raw_guild_id.strip())
            except (TypeError, ValueError):
                pass
        return None

    def _is_booster_or_admin(self, user: Union[discord.Member, discord.User], guild: Optional[discord.Guild]) -> bool:
        if not guild or not hasattr(user, "roles"):
            return False
        role_id = get_music_booster_role_id()
        if not role_id:
            return True
        # If the configured booster role is not in this guild, do not restrict members on this guild
        if not guild.get_role(role_id):
            return True
        has_booster = any(r.id == role_id for r in user.roles)
        is_admin_or_owner = user.id == guild.owner_id or getattr(user.guild_permissions, "administrator", False)
        return has_booster or is_admin_or_owner

    def _is_allowed_channel(self, channel_id: int, guild: Optional[discord.Guild] = None) -> bool:
        chan_id = get_music_command_channel_id()
        if not chan_id:
            return True
        # If the channel is configured for a specific server and not present in this guild, allow it
        if guild and not guild.get_channel(chan_id):
            return True
        return channel_id == chan_id

    async def cog_check(self, ctx: commands.Context) -> bool:
        # 1. Guild check (if configured)
        allowed_guild = self._music_allowed_guild_id()
        if allowed_guild and (not ctx.guild or ctx.guild.id != allowed_guild):
            return False

        # 2. Channel check (if configured and exists on this server)
        if not self._is_allowed_channel(ctx.channel.id, ctx.guild):
            chan_id = get_music_command_channel_id()
            embed = discord.Embed(
                description=format_discord_emojis(f"### {Emojis.WARNING} Music commands can only be used in <#{chan_id}>!"),
                color=0xED4245
            )
            await ctx.send(embed=embed, delete_after=10)
            if ctx.message:
                asyncio.create_task(_delayed_delete_msg(ctx.message, 10))
            return False

        # 3. Booster role restriction (if configured and exists on this server)
        if not self._is_booster_or_admin(ctx.author, ctx.guild):
            role_id = get_music_booster_role_id()
            embed = discord.Embed(
                description=format_discord_emojis(f"### {Emojis.WARNING} Music & Radio commands are exclusive for <@&{role_id}>!"),
                color=0xED4245
            )
            await ctx.send(embed=embed, delete_after=10)
            if ctx.message:
                asyncio.create_task(_delayed_delete_msg(ctx.message, 10))
            return False

        return True

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        # 0. Require guild context
        if not interaction.guild:
            if not interaction.response.is_done():
                embed = discord.Embed(description=format_discord_emojis(f"### {Emojis.WARNING} Music commands can only be used in a Discord server."), color=0xED4245)
                await interaction.response.send_message(embed=embed, ephemeral=True)
            return False

        # 1. Guild check (only if explicitly configured)
        allowed_guild = self._music_allowed_guild_id()
        if allowed_guild and interaction.guild_id != allowed_guild:
            if not interaction.response.is_done():
                embed = discord.Embed(description=format_discord_emojis(f"### {Emojis.WARNING} Music commands are disabled on this server."), color=0xED4245)
                await interaction.response.send_message(embed=embed, ephemeral=True)
            return False

        # 2. Channel check (only if explicitly configured and exists on this server)
        if not self._is_allowed_channel(interaction.channel_id, interaction.guild):
            chan_id = get_music_command_channel_id()
            embed = discord.Embed(
                description=format_discord_emojis(f"### {Emojis.WARNING} Music commands can only be used in <#{chan_id}>!"),
                color=0xED4245
            )
            if not interaction.response.is_done():
                await interaction.response.send_message(embed=embed, ephemeral=True)
            else:
                await interaction.followup.send(embed=embed, ephemeral=True)
            return False

        # 3. Booster role restriction (only if explicitly configured and exists on this server)
        if not self._is_booster_or_admin(interaction.user, interaction.guild):
            role_id = get_music_booster_role_id()
            embed = discord.Embed(
                description=format_discord_emojis(f"### {Emojis.WARNING} Music & Radio commands are exclusive for <@&{role_id}>!"),
                color=0xED4245
            )
            if not interaction.response.is_done():
                await interaction.response.send_message(embed=embed, ephemeral=True)
            else:
                await interaction.followup.send(embed=embed, ephemeral=True)
            return False

        return True

    async def _ensure_voice_dependencies(self):
        """Require the real DAVE implementation; a no-op compatibility shim cannot join voice."""
        try:
            import discord.voice_client
            import davey
            if discord.version_info < (2, 7, 0):
                raise RuntimeError("discord.py 2.7 or newer is required for Discord DAVE voice support.")
            if not getattr(discord.voice_client, "has_dave", False):
                raise RuntimeError("discord.py loaded without native DAVE support; restart after installing voice dependencies.")
            if not hasattr(davey, "DaveSession"):
                raise RuntimeError("The installed davey package is incomplete.")
        except ImportError as exc:
            raise RuntimeError(
                "Native Discord DAVE voice support is missing. Install requirements.txt and restart the bot."
            ) from exc

    @staticmethod
    def _voice_error_details(error: Exception) -> tuple[str, str]:
        """Return a useful diagnosis even for exceptions whose str() is empty."""
        message = str(error).strip()
        error_name = type(error).__name__
        display = f"{error_name}: {message}" if message else error_name
        if isinstance(error, (asyncio.TimeoutError, TimeoutError)):
            details = (
                "Discord did not finish the voice handshake in time. Confirm the bot has View Channel, "
                "Connect, and Speak permissions, then check that the host allows outbound UDP and restart the bot."
            )
        elif "dave" in message.lower():
            details = "Install the updated voice dependencies with `pip install -r requirements.txt`, then restart the bot."
        elif isinstance(error, discord.Forbidden):
            details = "The bot lacks permission to view or connect to that voice channel."
        elif isinstance(error, OSError):
            details = "The host could not reach Discord voice. Check outbound UDP/firewall rules and the voice region."
        else:
            details = "Check the bot log for the full voice handshake traceback."
        return display, details

    async def send_error_embed(
        self,
        target: Union[discord.Interaction, commands.Context, discord.abc.Messageable],
        description: str,
        details: Optional[str] = None,
        delay: Optional[int] = None,
        is_warning: bool = False,
    ) -> Optional[discord.Message]:
        """
        Sends a standardized error embed.
        Core software/bot system errors (is_warning=False) auto-delete after 30 seconds.
        Normal user warnings/notices (is_warning=True) are preserved in chat unless delay is explicitly set.
        """
        if delay is None and not is_warning:
            delay = 30

        embed = make_error_embed(description, details=details, is_warning=is_warning)
        sent_msg = None

        try:
            if isinstance(target, discord.Interaction):
                if target.response.is_done():
                    sent_msg = await target.followup.send(embed=embed, ephemeral=False)
                else:
                    await target.response.send_message(embed=embed, ephemeral=False)
                    try:
                        sent_msg = await target.original_response()
                    except Exception:
                        pass
                if sent_msg and delay:
                    asyncio.create_task(_delayed_delete_msg(sent_msg, delay))
            elif isinstance(target, commands.Context):
                if delay:
                    sent_msg = await target.send(embed=embed, delete_after=delay)
                    if target.message:
                        asyncio.create_task(_delayed_delete_msg(target.message, delay))
                else:
                    sent_msg = await target.send(embed=embed)
            elif hasattr(target, "send"):
                if delay:
                    sent_msg = await target.send(embed=embed, delete_after=delay)
                else:
                    sent_msg = await target.send(embed=embed)
        except Exception as e:
            log.error(f"[send_error_embed Error] {e}")

        return sent_msg

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        allowed_guild = self._music_allowed_guild_id()
        if allowed_guild and interaction.guild_id and interaction.guild_id != allowed_guild:
            return
        orig = getattr(error, "original", error)
        if isinstance(error, app_commands.CheckFailure) or isinstance(orig, app_commands.CheckFailure):
            return

        log.error(f"[Music AppCommand Error] {type(orig).__name__}: {orig}")
        import traceback
        traceback.print_exception(type(orig), orig, orig.__traceback__)

        if isinstance(orig, discord.errors.NotFound) and getattr(orig, "code", None) == 10062:
            log.warning("[Music] Ignored expired interaction 10062.")
            return

        detail_msg = str(orig) or type(orig).__name__
        resolution = None
        if "davey" in detail_msg:
            detail_msg = "Discord voice DAVE audio encryption initialized."
            resolution = "Please run the command again."
        elif "PyNaCl" in detail_msg:
            detail_msg = "PyNaCl audio encryption library is missing."
            resolution = "Please type `?fixmusic` in chat or run `pkg install python-pynacl` in Termux."
        elif "ffmpeg was not found" in detail_msg or "ffmpeg" in detail_msg.lower():
            detail_msg = "FFmpeg audio binary is missing."
            resolution = "Please run `pkg install -y ffmpeg` on Termux."

        await self.send_error_embed(
            interaction,
            description=f"Command Error: `{detail_msg}`",
            details=resolution,
            delay=30
        )

    async def cog_command_error(self, ctx: commands.Context, error: commands.CommandError):
        orig = getattr(error, "original", error)
        if isinstance(error, commands.CheckFailure) or isinstance(orig, commands.CheckFailure):
            return

        log.error(f"[Music Command Error] {type(orig).__name__}: {orig}")
        detail_msg = str(orig) or type(orig).__name__
        resolution = None
        if "davey" in detail_msg:
            detail_msg = "Discord voice DAVE audio encryption initialized."
            resolution = "Please run the command again."
        elif "PyNaCl" in detail_msg:
            detail_msg = "PyNaCl audio encryption library is missing."
            resolution = "Please type `?fixmusic` in chat or run `pkg install python-pynacl` in Termux."

        await self.send_error_embed(
            ctx,
            description=f"Command Error: `{detail_msg}`",
            details=resolution,
            delay=30
        )

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
        if member.bot:
            if member.id == self.bot.user.id:
                if before.channel and not after.channel:
                    queue = self.service.get_queue(member.guild.id)
                    self._saved_session_audio[member.guild.id] = {
                        "volume": queue.volume,
                        "filter_id": queue.active_filter_id,
                        "filter_params": dict(queue.active_filter_params or {}),
                    }
                    queue.cancel_inactivity()
                    self.service.remove_queue(member.guild.id)
                elif after.channel and before.channel != after.channel:
                    human_members = [m for m in after.channel.members if not m.bot]
                    if len(human_members) == 0:
                        queue = self.service.get_queue(member.guild.id)
                        if not queue.is_247:
                            self.start_inactivity_countdown(queue, delay=30, reason="alone")
            return

        bot_vc = member.guild.voice_client
        if not bot_vc or not bot_vc.channel:
            return

        # Member left or moved away from the bot's channel
        if before.channel == bot_vc.channel and after.channel != bot_vc.channel:
            human_members = [
                m for m in bot_vc.channel.members
                if not m.bot and m.id != member.id and (not m.voice or m.voice.channel == bot_vc.channel)
            ]
            if len(human_members) == 0:
                queue = self.service.get_queue(member.guild.id)
                if not queue.is_247:
                    self.start_inactivity_countdown(queue, delay=30, reason="alone")

        # Member joined or moved back into the bot's channel
        elif after.channel == bot_vc.channel and before.channel != bot_vc.channel:
            queue = self.service.get_queue(member.guild.id)
            if queue.current_track is not None or bool(queue.tracks):
                queue.cancel_inactivity()
            else:
                self.start_inactivity_countdown(queue, delay=30, reason="empty_queue")

        self.notify_dashboard(member.guild.id)

    async def ensure_voice(
        self,
        interaction: discord.Interaction,
        timing: Optional[Dict[str, Any]] = None,
    ) -> Optional[discord.VoiceClient]:
        t_vc_start = time.perf_counter()
        timing = timing if timing is not None else {}
        member = interaction.user
        if not isinstance(member, discord.Member):
            member = interaction.guild.get_member(interaction.user.id) or interaction.user

        if not hasattr(member, "voice") or not member.voice or not member.voice.channel:
            timing["cancel_progress"] = True
            await self.send_error_embed(
                interaction,
                description="You must be in a voice channel first! Please join a voice channel and try again.",
                is_warning=True
            )
            return None

        channel = member.voice.channel
        permissions = channel.permissions_for(interaction.guild.me)
        if not permissions.view_channel or not permissions.connect or not permissions.speak:
            timing["cancel_progress"] = True
            await self.send_error_embed(
                interaction,
                description=f"I need View Channel, Connect, and Speak permissions in {channel.mention}.",
                is_warning=True
            )
            return None

        vc = interaction.guild.voice_client
        vc_mode = "reused"
        deps_ms = 0.0
        connect_ms = 0.0
        try:
            t_dep = time.perf_counter()
            await self._ensure_voice_dependencies()
            deps_ms = (time.perf_counter() - t_dep) * 1000.0
            t_conn = time.perf_counter()
            if not vc or not vc.is_connected():
                if vc:
                    try:
                        await vc.disconnect(force=True)
                    except Exception:
                        pass
                vc_mode = "fresh_connect"
                vc = await channel.connect(self_deaf=True, timeout=15.0, reconnect=True)
            elif vc.channel.id != channel.id:
                listeners = [m for m in vc.channel.members if not m.bot]
                is_active = vc.is_playing() or vc.is_paused()
                if len(listeners) > 0 or is_active:
                    timing["cancel_progress"] = True
                    await self.send_error_embed(
                        interaction,
                        description=(
                            f"### {Emojis.WARNING} Already Active in Another Channel\n\n"
                            f"I am currently playing music in **{vc.channel.name}** ({vc.channel.mention}) for other listeners.\n\n"
                            f"Please join {vc.channel.mention} to listen together or add songs to the queue!"
                        ),
                        is_warning=True,
                        delay=15
                    )
                    return None
                vc_mode = "moved"
                await vc.move_to(channel)
            connect_ms = (time.perf_counter() - t_conn) * 1000.0
        except Exception as e:
            timing["cancel_progress"] = True
            log.exception("[Voice Connect Error] %s: %r", type(e).__name__, sanitize_log_text(str(e)))
            display_error, details = self._voice_error_details(e)

            await self.send_error_embed(
                interaction,
                description=f"Voice connection failed: `{display_error}`",
                details=details,
                delay=30
            )
            return None

        total_vc_ms = (time.perf_counter() - t_vc_start) * 1000.0
        ch_bitrate_kbps = int(getattr(channel, "bitrate", 64000) or 64000) // 1000
        rtc_region = getattr(channel, "rtc_region", None) or "auto"
        timing["voice_connect_ms"] = round(total_vc_ms, 1)
        timing["voice_connect_mode"] = vc_mode
        timing["voice_deps_ms"] = round(deps_ms, 1)
        timing["channel_bitrate_kbps"] = ch_bitrate_kbps
        log.info(
            f"[PlayTiming] [gid={interaction.guild_id}] step=voice_connect mode={vc_mode} "
            f"deps={deps_ms:.1f}ms connect={connect_ms:.1f}ms total={total_vc_ms:.1f}ms "
            f"channel_bitrate={ch_bitrate_kbps}kbps region={rtc_region}"
        )

        queue = self.service.get_queue(interaction.guild_id)
        if vc_mode == "fresh_connect" and interaction.guild_id in self._saved_session_audio:
            saved_audio = self._saved_session_audio.pop(interaction.guild_id, None) or {}
            if queue.current_track is None and saved_audio:
                queue.volume = int(saved_audio.get("volume", queue.volume))
                queue.active_filter_id = saved_audio.get("filter_id", queue.active_filter_id)
                queue.active_filter_params = dict(saved_audio.get("filter_params") or {})
                queue.filter_loaded = True
        queue.voice_client = vc
        if not queue.text_channel and interaction.channel:
            queue.text_channel = interaction.channel
        human_count = len([m for m in channel.members if not m.bot])
        if human_count == 0:
            self.start_inactivity_countdown(queue, delay=30, reason="alone")
        elif not queue.tracks and queue.current_track is None and not (vc.is_playing() or vc.is_paused()):
            self.start_inactivity_countdown(queue, delay=60, reason="empty_queue")

        return vc

    def build_queue_embed(self, queue: GuildMusicQueue) -> discord.Embed:
        embed = discord.Embed(color=BRAND_COLOR)

        current = queue.current_track
        lines = []
        if current:
            lines.append(f"### {Emojis.SYNCINK_MUSIC} Current Track")
            lines.append(f"* [{current.clean_title}]({current.url})")
            lines.append(f"  └ {Emojis.TIME} `{current.formatted_duration}`  •  *{current.author}*\n")
        else:
            lines.append(f"### {Emojis.WARNING} Queue is currently empty.\n")

        if queue.tracks:
            lines.append(f"### {Emojis.QUEUE} Up Next ({queue.size} total)")
            for i, t in enumerate(queue.tracks[:10]):
                lines.append(f"* **{i + 1}.** [{t.clean_title}]({t.url})\n  └ {Emojis.TIME} `{t.formatted_duration}`  •  *{t.author}*\n")
            if queue.size > 10:
                lines.append(f"*...and {queue.size - 10} more track(s)*")
        else:
            lines.append(f"* {Emojis.QUEUE} No upcoming tracks in queue.")

        # Display upcoming track from Audia AI when AutoPlay is enabled
        if queue.autoplay:
            lines.append("")
            lines.append(f"### {Emojis.AUDIA_AI} Audia AI • Up Next (AutoPlay)")
            prefetched = getattr(queue, "prefetched_autoplay_track", None)
            meta = getattr(queue, "prefetched_autoplay_meta", None) or {}

            if prefetched:
                p_artist = prefetched.author if prefetched.author and prefetched.author not in ("Unknown Artist", "Various Artists") else (meta.get("artist") or "Various Artists")
                p_title = prefetched.clean_title or meta.get("title") or "Upcoming Track"
                lines.append(f"* [{p_title}]({prefetched.url})")
                lines.append(f"  └ {Emojis.TIME} `{prefetched.formatted_duration}`  •  *{p_artist}*")
                genre = meta.get("genre") or "Curated Style"
                mood = meta.get("mood") or "Dynamic"
                reason = meta.get("reason") or "Matched to listener taste profile."
                lines.append(f"  └ ✨ **Category:** `{genre}` ({mood})")
                lines.append(f"  └ 💡 **Curation:** *{reason}*\n")
            elif meta and meta.get("title"):
                title = meta.get("title")
                artist = meta.get("artist") or "Various Artists"
                genre = meta.get("genre") or "Curated Style"
                mood = meta.get("mood") or "Dynamic"
                reason = meta.get("reason") or "Matched to listener taste profile."
                lines.append(f"* **{title}** — *{artist}*")
                lines.append(f"  └ ✨ **Category:** `{genre}` ({mood})")
                lines.append(f"  └ 💡 **Curation:** *{reason}*\n")
            else:
                req = current.requested_by if current and getattr(current, "requested_by", None) else None
                prof = AutoPlayService.get_instance().get_user_profile(req.id if req else 0)
                focus_genre = prof.manual_genre or "Smart Auto-Detect"
                focus_lang = prof.manual_language or "Adaptive"
                lines.append(f"* 🎧 *Audia AI is actively curating the next selection based on your taste profile...*")
                lines.append(f"  └ ✨ **Focus:** `{focus_genre}` • `{focus_lang}`\n")

        # Set official cover thumbnail (prefer upcoming queued track or active track)
        chosen_thumb = None
        try:
            from services.artwork_service import is_fallback_artwork, is_unofficial_video_artwork
            candidates = []
            if queue.tracks:
                candidates.extend(queue.tracks[:5])
            if current:
                candidates.append(current)
            pref_ap = getattr(queue, "prefetched_autoplay_track", None)
            if pref_ap:
                candidates.append(pref_ap)
            for cand in candidates:
                cth = getattr(cand, "thumbnail", None)
                if cth and str(cth).startswith("http") and not is_fallback_artwork(cth) and not is_unofficial_video_artwork(cth):
                    chosen_thumb = cth
                    break
        except Exception:
            chosen_thumb = None

        if chosen_thumb:
            embed.set_thumbnail(url=chosen_thumb)
        elif current or queue.tracks:
            embed.set_thumbnail(url=MAIN_LOGO_URL)

        embed.description = "\n".join(lines).strip()
        return embed

    async def enqueue_and_play(self, interaction: discord.Interaction, tracks: list[Track]):
        t_enq = time.perf_counter()
        queue = self.service.get_queue(interaction.guild_id)
        timing = getattr(queue, "_play_timing", None)
        dedicated = await self.get_dedicated_text_channel(interaction.guild)
        target_channel = dedicated if dedicated else interaction.channel
        queue.text_channel = target_channel
        queue.cancel_inactivity()

        allow_in_place = bool(isinstance(timing, dict) and timing.get("allow_in_place_edit"))
        progress_task = timing.get("progress_task") if isinstance(timing, dict) else None
        if progress_task:
            if not progress_task.done() and not (isinstance(timing, dict) and timing.get("progress_in_flight")):
                progress_task.cancel()
            try:
                await progress_task
            except (asyncio.CancelledError, Exception):
                pass
        progress_shown = bool(isinstance(timing, dict) and timing.get("progress_shown"))

        is_first = queue.current_track is None and not (queue.voice_client and queue.voice_client.is_playing())
        taste_ms = 0.0

        if is_first:
            first_track = tracks.pop(0)
            queue.tracks.extend(tracks)
            await self.play_track(queue, first_track)
            if queue.tracks:
                self.service.schedule_pre_resolve(queue, delay=0.8)
                asyncio.create_task(self._resolve_and_update_queued_tracks(queue, tracks))

            # Record extra queued tracks cleanly after audio has started (first_track is already recorded in play_track)
            t_taste = time.perf_counter()
            for t in tracks:
                try:
                    AutoPlayService.get_instance().record_track_play(interaction.user.id, t, manual=True)
                except Exception as e:
                    log.debug(f"[AutoPlay Taste Learning] {e}")
            taste_ms = (time.perf_counter() - t_taste) * 1000.0

            t_reply_start = time.perf_counter()
            rendered_token = queue.playback_token
            queue._card_send_in_flight = True
            try:
                if queue.now_playing_message:
                    try:
                        await queue.now_playing_message.delete()
                    except Exception:
                        pass
                    queue.now_playing_message = None

                view = MusicPlayerLayoutView(self, queue)

                # If dedicated channel configured and interaction occurred elsewhere, route card to dedicated channel
                if dedicated and interaction.channel_id != dedicated.id:
                    msg = await dedicated.send(view=view)
                    await self._finalize_now_playing_message(queue, first_track, rendered_token, msg, view.rendered_thumb)

                    confirm_desc = (
                        f"### {Emojis.PLAYING} Now Playing\n"
                        f"[{first_track.clean_title}]({first_track.url}) by **{first_track.author}**\n\n"
                        f"{Emojis.S_ARROW} *Player controls active in {dedicated.mention}*"
                    )
                    conf_embed = make_success_embed(confirm_desc)
                    if progress_shown:
                        try:
                            await interaction.delete_original_response()
                        except Exception:
                            pass
                    if interaction.response.is_done():
                        await interaction.followup.send(embed=conf_embed, ephemeral=True)
                    else:
                        await interaction.response.send_message(embed=conf_embed, ephemeral=True)
                else:
                    msg = None
                    if allow_in_place and interaction.response.is_done():
                        try:
                            msg = await interaction.edit_original_response(view=view)
                        except Exception:
                            msg = None
                    if msg is None:
                        if interaction.response.is_done():
                            msg = await interaction.followup.send(view=view)
                        else:
                            msg = await interaction.response.send_message(view=view)
                    await self._finalize_now_playing_message(queue, first_track, rendered_token, msg, view.rendered_thumb)
            finally:
                queue._card_send_in_flight = False

            reply_ms = (time.perf_counter() - t_reply_start) * 1000.0
            if isinstance(timing, dict):
                t0 = timing.get("t0", t_enq)
                timing["taste_record_ms"] = round(taste_ms, 1)
                timing["discord_reply_ms"] = round(reply_ms, 1)
                timing["total_to_reply_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
                log.info(
                    f"[PlayTiming] [gid={interaction.guild_id}] step=reply_sent "
                    f"taste_record={taste_ms:.1f}ms reply_send={reply_ms:.1f}ms "
                    f"total_from_interaction={timing['total_to_reply_ms']}ms"
                )
        else:
            queue._play_timing = None
            total_added = len(tracks)
            queue.tracks.extend(tracks)
            added_track = tracks[0]
            enq_position = queue.size
            self.service.schedule_pre_resolve(queue, delay=0.2)
            if isinstance(timing, dict):
                t0 = timing.get("t0", t_enq)
                log.info(
                    f"[PlayTiming] [gid={interaction.guild_id}] step=enqueued count={total_added} "
                    f"from_interaction={(time.perf_counter() - t0) * 1000.0:.1f}ms"
                )

            enq_msg = None
            multi_embed = None
            if dedicated and interaction.channel_id != dedicated.id:
                if total_added > 1:
                    multi_embed = discord.Embed(
                        description=format_discord_emojis(
                            f"### {Emojis.SPOTIFY if added_track.platform == 'spotify' else Emojis.QUEUE} Enqueued **{total_added}** tracks\n"
                            f"{Emojis.S_ARROW} **First:** `{added_track.clean_title}`\n"
                            f"{Emojis.S_ARROW} **Position in Queue:** `#{queue.size - total_added + 1}` to `#{queue.size}`"
                        ),
                        color=BRAND_COLOR
                    )
                    if added_track.thumbnail:
                        multi_embed.set_thumbnail(url=added_track.thumbnail)
                    enq_msg = await dedicated.send(embed=multi_embed)
                else:
                    view = TrackEnqueuedLayoutView(added_track, position=enq_position)
                    enq_msg = await dedicated.send(view=view)

                conf_desc = (
                    f"### {Emojis.QUEUE} Added **{total_added}** track(s) to queue\n"
                    f"{Emojis.S_ARROW} *View queue and player in {dedicated.mention}*"
                )
                if progress_shown:
                    try:
                        await interaction.delete_original_response()
                    except Exception:
                        pass
                if interaction.response.is_done():
                    await interaction.followup.send(embed=make_success_embed(conf_desc), ephemeral=True)
                else:
                    await interaction.response.send_message(embed=make_success_embed(conf_desc), ephemeral=True)
            else:
                if total_added > 1:
                    multi_embed = discord.Embed(
                        description=format_discord_emojis(
                            f"### {Emojis.SPOTIFY if added_track.platform == 'spotify' else Emojis.QUEUE} Enqueued **{total_added}** tracks\n"
                            f"{Emojis.S_ARROW} **First:** `{added_track.clean_title}`\n"
                            f"{Emojis.S_ARROW} **Position in Queue:** `#{queue.size - total_added + 1}` to `#{queue.size}`"
                        ),
                        color=BRAND_COLOR
                    )
                    if added_track.thumbnail:
                        multi_embed.set_thumbnail(url=added_track.thumbnail)
                    if progress_shown:
                        try:
                            await interaction.delete_original_response()
                        except Exception:
                            pass
                    if interaction.response.is_done():
                        enq_msg = await interaction.followup.send(embed=multi_embed, wait=True)
                    else:
                        await interaction.response.send_message(embed=multi_embed)
                        try:
                            enq_msg = await interaction.original_response()
                        except Exception:
                            enq_msg = None
                else:
                    view = TrackEnqueuedLayoutView(added_track, position=enq_position)
                    edited = False
                    if allow_in_place and interaction.response.is_done():
                        try:
                            enq_msg = await interaction.edit_original_response(view=view)
                            if enq_msg is None:
                                enq_msg = await interaction.original_response()
                            edited = True
                        except Exception:
                            edited = False
                            enq_msg = None
                    if not edited:
                        if interaction.response.is_done():
                            enq_msg = await interaction.followup.send(view=view, wait=True)
                        else:
                            await interaction.response.send_message(view=view)
                            try:
                                enq_msg = await interaction.original_response()
                            except Exception:
                                enq_msg = None

            asyncio.create_task(
                self._resolve_and_update_queued_tracks(
                    queue,
                    tracks,
                    card_msg=enq_msg,
                    added_track=added_track,
                    position=enq_position,
                    is_multi=(total_added > 1),
                    multi_embed=multi_embed,
                )
            )

            for t in tracks:
                try:
                    AutoPlayService.get_instance().record_track_play(interaction.user.id, t, manual=True)
                except Exception as e:
                    log.debug(f"[AutoPlay Taste Learning] {e}")

    async def _retry_track_fresh_url(
        self,
        queue: GuildMusicQueue,
        track: Track,
        expected_token: int,
        start_position: float = 0.0,
    ):
        """Retries a failed/403 track once with a freshly extracted stream URL without dropping queue state."""
        async with queue.advance_lock:
            if queue.playback_token != expected_token or queue.manual_skip:
                return
            queue.playback_token += 1
        if queue.voice_client and hasattr(queue.voice_client, "is_connected") and not queue.voice_client.is_connected():
            prev_ch = getattr(queue.voice_client, "channel", None)
            if prev_ch and hasattr(prev_ch, "connect"):
                try:
                    queue.voice_client = await prev_ch.connect(self_deaf=True, timeout=15.0, reconnect=True)
                except Exception as rec_err:
                    log.debug(f"[Retry Reconnect] {sanitize_log_text(str(rec_err))}")
        self.service.invalidate_stream_cache(track)
        ok = await self.play_track(
            queue,
            track,
            start_position=start_position,
            retry_count=1,
            skip_history_log=(start_position > 0.0),
        )
        if ok and queue.now_playing_message:
            try:
                await queue.now_playing_message.edit(view=MusicPlayerLayoutView(self, queue))
            except Exception:
                pass

    async def _resolve_track_official_artwork(self, track: Optional[Track]) -> Optional[str]:
        """Resolves official square artwork for any track and populates caches without delaying playback."""
        if not track or getattr(track, "is_radio", False) or getattr(track, "is_live", False) or getattr(track, "platform", "") == "radio":
            return getattr(track, "thumbnail", None) if track else None
        from services.artwork_service import ArtworkService, is_fallback_artwork, is_unofficial_video_artwork

        cur_thumb = getattr(track, "thumbnail", None)
        if cur_thumb and not is_fallback_artwork(cur_thumb) and not is_unofficial_video_artwork(cur_thumb):
            return cur_thumb

        hit, cached_art = ArtworkService.get_cached(track.clean_title or track.title or "", track.author or "")
        if hit and cached_art and not is_fallback_artwork(cached_art) and not is_unofficial_video_artwork(cached_art):
            self.service.update_cached_track_artwork(track, cached_art)
            return cached_art

        official = await ArtworkService.resolve_official_artwork(
            track.clean_title or track.title or "",
            track.author or "",
            track.url or "",
            existing_thumb=None,
            platform=track.platform or "youtube",
        )
        if official and not is_fallback_artwork(official) and not is_unofficial_video_artwork(official):
            self.service.update_cached_track_artwork(track, official)
            return official
        return None

    async def _resolve_and_update_queued_tracks(
        self,
        queue: GuildMusicQueue,
        tracks: list[Track],
        card_msg: Optional[discord.Message] = None,
        added_track: Optional[Track] = None,
        position: int = 0,
        is_multi: bool = False,
        multi_embed: Optional[discord.Embed] = None,
    ) -> None:
        """Resolves official artwork for queued tracks in background and refreshes Discord queued cards + Web Queue."""
        try:
            any_updated = False
            primary = added_track or (tracks[0] if tracks else None)
            if primary is not None:
                prev_thumb = getattr(primary, "thumbnail", None)
                official = await self._resolve_track_official_artwork(primary)
                if official and official != prev_thumb:
                    any_updated = True
                    if card_msg is not None:
                        try:
                            if is_multi and multi_embed is not None:
                                multi_embed.set_thumbnail(url=official)
                                await card_msg.edit(embed=multi_embed)
                            else:
                                await card_msg.edit(view=TrackEnqueuedLayoutView(primary, position=position or 1))
                        except Exception as ed_err:
                            log.debug(f"[Queued Card Edit] {ed_err}")
                    self.notify_dashboard(queue.guild_id)

            for trk in tracks[:15]:
                if trk is primary:
                    continue
                prev_t = getattr(trk, "thumbnail", None)
                res_t = await self._resolve_track_official_artwork(trk)
                if res_t and res_t != prev_t:
                    any_updated = True

            if any_updated:
                self.notify_dashboard(queue.guild_id)
        except Exception as err:
            log.debug(f"[Queued Artwork Task] {err}")

    async def _send_or_refresh_queue_view(
        self,
        target: Any,
        queue: GuildMusicQueue,
        user_id: int,
        *,
        is_interaction: bool = False,
        ephemeral: bool = True,
        delete_after: Optional[float] = None,
    ) -> None:
        """Sends Queue embed cleanly and upgrades thumbnail/list with official artwork if any item was deferred."""
        embed = self.build_queue_embed(queue)
        view = QueueLayoutView(self, queue, user_id)
        sent_msg = None
        if is_interaction:
            if target.response.is_done():
                sent_msg = await target.followup.send(embed=embed, view=view, ephemeral=ephemeral, wait=True)
            else:
                await target.response.send_message(embed=embed, view=view, ephemeral=ephemeral)
                try:
                    sent_msg = await target.original_response()
                except Exception:
                    sent_msg = None
        else:
            sent_msg = await target.send(embed=embed, view=view, delete_after=delete_after)

        missing = []
        try:
            from services.artwork_service import is_fallback_artwork, is_unofficial_video_artwork
            to_check = list(queue.tracks[:10]) + ([queue.current_track] if queue.current_track else [])
            for t in to_check:
                if t and not getattr(t, "is_radio", False) and not getattr(t, "is_live", False):
                    th = getattr(t, "thumbnail", None)
                    if is_fallback_artwork(th) or is_unofficial_video_artwork(th):
                        missing.append(t)
        except Exception:
            missing = []

        if missing:
            async def _refresh_q():
                try:
                    updated = False
                    for t in missing:
                        if await self._resolve_track_official_artwork(t):
                            updated = True
                    if updated:
                        self.notify_dashboard(queue.guild_id)
                        if sent_msg is not None:
                            try:
                                await sent_msg.edit(embed=self.build_queue_embed(queue), view=view)
                            except Exception:
                                pass
                except Exception:
                    pass
            asyncio.create_task(_refresh_q())

    async def _resolve_and_update_artwork(
        self,
        queue: GuildMusicQueue,
        track: Track,
        playback_token: int,
    ) -> Optional[str]:
        """Resolves official square artwork without delaying playback and refreshes active Discord/Web cards safely."""
        try:
            official = await self._resolve_track_official_artwork(track)
            if not official:
                return None

            # Stale-track guard: never touch Discord card or dashboard if song changed/stopped
            if queue.playback_token != playback_token or queue.current_track is not track:
                return official

            self.notify_dashboard(queue.guild_id)
            msg = getattr(queue, "now_playing_message", None)
            if msg is not None and not getattr(queue, "_card_send_in_flight", False):
                try:
                    await msg.edit(view=MusicPlayerLayoutView(self, queue))
                    queue._card_rendered_thumb = official
                    queue._card_rendered_token = playback_token
                except Exception as edit_err:
                    log.debug(f"[Artwork Card Edit] Could not refresh card: {edit_err}")
            return official
        except Exception as err:
            log.debug(f"[Artwork Resolve Task] {err}")
            return None

    async def _finalize_now_playing_message(
        self,
        queue: GuildMusicQueue,
        track: Optional[Track],
        playback_token: int,
        msg: Optional[discord.Message],
        rendered_thumb: Optional[str],
    ) -> None:
        """Records the posted Now Playing card and edits it immediately if artwork arrived while sending."""
        queue._card_send_in_flight = False
        if track is None or queue.playback_token != playback_token or queue.current_track is not track:
            return
        queue.now_playing_message = msg
        queue._card_rendered_token = playback_token
        queue._card_rendered_thumb = rendered_thumb
        if msg is None:
            return

        from services.artwork_service import is_fallback_artwork, is_unofficial_video_artwork
        latest_thumb = getattr(track, "thumbnail", None)
        if (
            latest_thumb
            and latest_thumb != rendered_thumb
            and not is_fallback_artwork(latest_thumb)
            and not is_unofficial_video_artwork(latest_thumb)
        ):
            try:
                await msg.edit(view=MusicPlayerLayoutView(self, queue))
                queue._card_rendered_thumb = latest_thumb
            except Exception as edit_err:
                log.debug(f"[Artwork Post-Send Edit] Could not refresh card: {edit_err}")

    async def play_track(
        self,
        queue: GuildMusicQueue,
        track: Track,
        start_position: float = 0.0,
        retry_count: int = 0,
        skip_history_log: bool = False,
    ) -> bool:
        t_play_start = time.perf_counter()
        timing = getattr(queue, "_play_timing", None)
        if not isinstance(timing, dict):
            timing = {"t0": t_play_start, "guild_id": queue.guild_id, "query": track.clean_title}
        else:
            queue._play_timing = None

        queue.playback_token += 1
        playback_token = queue.playback_token
        queue.current_track = track
        queue.start_time = 0.0
        queue.paused_at = None
        queue.total_paused_duration = 0.0
        queue.seek_offset = 0.0 if (track.is_radio or track.is_live) else max(0.0, float(start_position or 0.0))
        queue.active_audio_source = None

        # Ensure per-guild filter state is restored once on new queue instances (Condition 2 persistence)
        if not getattr(queue, "filter_loaded", False):
            try:
                saved_fid, saved_params = await FilterService.get_guild_filter(queue.guild_id)
                if getattr(queue, "active_filter_id", "off") == "off" and saved_fid != "off":
                    queue.active_filter_id = saved_fid
                    queue.active_filter_params = saved_params
            except Exception:
                pass
            queue.filter_loaded = True

        active_fid = getattr(queue, "active_filter_id", "off") or "off"
        active_fparams = getattr(queue, "active_filter_params", None)
        _, eff_speed, _ = build_filter_graph(
            active_fid,
            active_fparams,
            is_live_radio=bool(track.is_radio or track.is_live),
        )
        queue.active_speed = eff_speed

        if not track.is_radio:
            queue.active_radio_station = None
            queue.active_radio_station_info = None

        # Kick off deferred square artwork resolution immediately in parallel with stream extraction/FFmpeg startup
        artwork_task: Optional[asyncio.Task] = None
        if not track.is_radio and not track.is_live:
            artwork_task = asyncio.create_task(self._resolve_and_update_artwork(queue, track, playback_token))

        def _on_first_buffered():
            if queue.playback_token != playback_token:
                return
            src = queue.active_audio_source
            buf_ms = getattr(src, "first_buffer_ms", None)
            if buf_ms is None:
                buf_ms = timing.get("buffering_first_pcm_ms")
            t0 = timing.get("t0", t_play_start)
            total_ms = (time.perf_counter() - t0) * 1000.0
            timing["buffering_first_pcm_ms"] = round(float(buf_ms or 0.0), 1)
            timing["total_to_first_buffer_ms"] = round(total_ms, 1)
            log.info(
                f"[PlayTiming] [gid={queue.guild_id}] step=buffering "
                f"ffmpeg_first_pcm={timing['buffering_first_pcm_ms']}ms "
                f"from_interaction={timing['total_to_first_buffer_ms']}ms "
                f"track={track.clean_title!r}"
            )

        def _on_first_frame():
            if queue.playback_token != playback_token:
                return
            if queue.start_time == 0.0:
                queue.start_time = time.time()
            src = queue.active_audio_source
            first_audio_ms = getattr(src, "first_audio_ms", None)
            underruns = getattr(src, "underruns_before_start", 0)
            t0 = timing.get("t0", t_play_start)
            total_first_audio_ms = (time.perf_counter() - t0) * 1000.0
            from_play_ms = (time.perf_counter() - t_play_start) * 1000.0
            timing["first_audio_from_source_ms"] = round(float(first_audio_ms or 0.0), 1)
            timing["first_audio_from_play_ms"] = round(from_play_ms, 1)
            timing["underrun_silence_frames"] = int(underruns or 0)
            timing["total_to_first_audio_ms"] = round(total_first_audio_ms, 1)
            log.info(
                f"[PlayTiming] [gid={queue.guild_id}] step=first_audio "
                f"from_source={timing['first_audio_from_source_ms']}ms "
                f"from_play_track={timing['first_audio_from_play_ms']}ms "
                f"underrun_silence={timing['underrun_silence_frames']}frames "
                f"total_from_interaction={timing['total_to_first_audio_ms']}ms "
                f"breakdown={{defer={timing.get('defer_ack_ms')}, vc={timing.get('voice_connect_ms')}, "
                f"search={timing.get('search_total_ms')}, meta={timing.get('metadata_total_ms')}, "
                f"art={timing.get('artwork_lookup_ms')}, stream={timing.get('stream_url_ms')}, "
                f"ffmpeg_buf={timing.get('buffering_first_pcm_ms')}, reply={timing.get('total_to_reply_ms')}}}ms"
            )
            try:
                if self.bot and hasattr(self.bot, "loop") and self.bot.loop and not self.bot.loop.is_closed():
                    self.bot.loop.call_soon_threadsafe(self.notify_dashboard, queue.guild_id)
            except Exception:
                pass

        try:
            # Resolve stream URL with expiry-aware cache; force fresh URL on retry
            await self.service.refresh_stream_url(track, force_refresh=(retry_count > 0), timing=timing)
            audio_source = await self.service.create_verified_audio_source(
                track,
                volume=queue.volume,
                seek_seconds=queue.seek_offset,
                on_first_frame=_on_first_frame,
                on_first_buffered=_on_first_buffered,
                timing=timing,
                max_retries=2 if not track.is_radio else 0,
                filter_id=active_fid,
                custom_filter_params=active_fparams,
            )
            queue.active_audio_source = audio_source
        except Exception as src_err:
            safe_err = sanitize_log_text(str(src_err))
            log.error(f"[Audio Source Error] {safe_err}")
            queue.active_audio_source = None
            if queue.voice_client and (queue.voice_client.is_playing() or queue.voice_client.is_paused()):
                try:
                    queue.voice_client.stop()
                except Exception:
                    pass
            if track.is_radio:
                queue.active_radio_station = None
                queue.active_radio_station_info = None
                queue.current_track = None
                self.start_inactivity_countdown(queue, delay=60)
                return False
            if queue.text_channel:
                await self.send_error_embed(
                    queue.text_channel,
                    description=f"Audio Decoder Error: `{safe_err}`",
                    details="The audio stream could not be loaded or decoded.",
                    delay=30
                )
            await self.advance_queue(queue, expected_token=playback_token)
            return False

        def _after_playback(error):
            src_ref = audio_source
            src_speed = float(getattr(src_ref, "effective_speed", queue.get_effective_speed()) or 1.0)
            src_elapsed = float(getattr(src_ref, "elapsed_audio_seconds", 0.0) or 0.0)
            resume_pos = 0.0 if (track.is_radio or track.is_live) else max(
                0.0, float(queue.seek_offset or 0.0) + src_elapsed * src_speed
            )
            if queue.playback_token == playback_token:
                queue.active_audio_source = None
            if error:
                log.error(f"[Audio Playback Error] {sanitize_log_text(str(error))}")

            early_403 = bool(
                getattr(src_ref, "is_http_403", False)
                or (getattr(src_ref, "failed_early", False) and getattr(src_ref, "real_frames_read", 0) < 15)
            )
            if (
                early_403
                and retry_count == 0
                and not queue.manual_skip
                and not track.is_radio
                and queue.playback_token == playback_token
                and not self.bot.loop.is_closed()
            ):
                log.warning(
                    f"[Audio Recovery] Stream aborted early (http_403={getattr(src_ref, 'is_http_403', False)}, "
                    f"frames={getattr(src_ref, 'real_frames_read', 0)}); retrying once with fresh URL for {track.clean_title!r}"
                )
                asyncio.run_coroutine_threadsafe(
                    self._retry_track_fresh_url(queue, track, playback_token, start_position=resume_pos),
                    self.bot.loop,
                )
                return

            if not self.bot.loop.is_closed():
                asyncio.run_coroutine_threadsafe(
                    self.advance_queue(queue, expected_token=playback_token), self.bot.loop
                )

        if queue.voice_client:
            try:
                if queue.voice_client.is_playing() or queue.voice_client.is_paused():
                    queue.voice_client.stop()
                    for _ in range(25):
                        if not queue.voice_client.is_playing() and not queue.voice_client.is_paused():
                            break
                        await asyncio.sleep(0.01)

                # Configure highest Opus bitrate allowed by the Discord voice channel (up to 384 kbps)
                ch_kbps = 128
                try:
                    ch_obj = getattr(queue.voice_client, "channel", None)
                    raw_br = int(getattr(ch_obj, "bitrate", 0) or 0)
                    if raw_br > 0:
                        ch_kbps = max(64, min(384, raw_br // 1000))
                except Exception:
                    ch_kbps = 128
                try:
                    queue.voice_client.play(
                        audio_source,
                        after=_after_playback,
                        application="audio",
                        bitrate=ch_kbps,
                        fec=True,
                        expected_packet_loss=0.05,
                        bandwidth="full",
                        signal_type="music",
                    )
                except TypeError:
                    queue.voice_client.play(audio_source, after=_after_playback)
                if not hasattr(audio_source, "real_frames_read") and queue.start_time == 0.0:
                    queue.start_time = time.time()
                queue.cancel_inactivity()

                # Broadcast to real-time Web Dashboard
                try:
                    from services.web.websocket import DashboardWebSocketManager
                    asyncio.create_task(DashboardWebSocketManager.get_instance().broadcast_playback_update(queue.guild_id, self.bot))
                except Exception:
                    pass

                # Log play to dashboard analytics & history (skip duplicate entries when seeking or switching filters)
                if queue.seek_offset <= 0.0 and not skip_history_log:
                    try:
                        user_id = track.requested_by.id if track.requested_by and hasattr(track.requested_by, "id") else 0
                        if user_id == 0 and queue.voice_client and queue.voice_client.channel:
                            human_members = [m for m in queue.voice_client.channel.members if not m.bot]
                            if human_members:
                                user_id = human_members[0].id

                        async def _record_history_log(gid, uid, title, author, url, dur, plat, thumb, trk_obj=None, art_fut=None, started_at=0.0):
                            try:
                                from database import db
                                from services.artwork_service import ArtworkService, is_fallback_artwork, is_unofficial_video_artwork
                                autoplay = AutoPlayService.get_instance()
                                if uid and autoplay.is_user_deleted_since(uid, started_at):
                                    return
                                # Verify user preference for private listening if user id is known
                                if uid:
                                    pref = await db.fetchrow("SELECT private_listening FROM user_preferences WHERE discord_user_id = $1", uid)
                                    if pref and pref.get("private_listening"):
                                        return

                                # Reuse in-flight artwork resolution (or resolve official square poster once)
                                cur_trk_thumb = getattr(trk_obj, "thumbnail", None) if trk_obj is not None else thumb
                                resolved_thumb = (
                                    cur_trk_thumb
                                    if (cur_trk_thumb and not is_fallback_artwork(cur_trk_thumb) and not is_unofficial_video_artwork(cur_trk_thumb))
                                    else ""
                                )
                                if not resolved_thumb and art_fut is not None:
                                    try:
                                        resolved_art = await art_fut
                                        if resolved_art and not is_fallback_artwork(resolved_art) and not is_unofficial_video_artwork(resolved_art):
                                            resolved_thumb = resolved_art
                                    except Exception:
                                        pass
                                if not resolved_thumb and (plat or "").lower() != "radio":
                                    official = await ArtworkService.resolve_official_artwork(
                                        title, author, url, existing_thumb=None, platform=plat
                                    )
                                    if official and not is_fallback_artwork(official) and not is_unofficial_video_artwork(official):
                                        resolved_thumb = official
                                        if trk_obj is not None and (is_fallback_artwork(cur_trk_thumb) or is_unofficial_video_artwork(cur_trk_thumb)):
                                            self.service.update_cached_track_artwork(trk_obj, official)
                                            if queue.playback_token == playback_token and queue.current_track is trk_obj:
                                                self.notify_dashboard(gid)
                                                if queue.now_playing_message and not getattr(queue, "_card_send_in_flight", False):
                                                    try:
                                                        await queue.now_playing_message.edit(view=MusicPlayerLayoutView(self, queue))
                                                    except Exception:
                                                        pass

                                if uid and autoplay.is_user_deleted_since(uid, started_at):
                                    return

                                q = """
                                    INSERT INTO listening_history (guild_id, discord_user_id, track_title, track_author, track_url, duration, platform, thumbnail_url)
                                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                                """
                                await db.execute(q, gid, uid or 0, title, author, url, int(dur or 0), plat or "audio", resolved_thumb)
                                log.info(f"[Listening History] Successfully recorded '{title}' for user {uid} in guild {gid}")
                            except Exception as h_err:
                                log.warning(f"[Listening History] Could not record playback: {h_err}")

                        asyncio.create_task(_record_history_log(
                            queue.guild_id,
                            user_id,
                            track.clean_title or track.title or "Unknown Track",
                            track.author or "Unknown Artist",
                            track.url or "",
                            int(track.duration or 0),
                            track.platform or "youtube",
                            track.thumbnail or "",
                            track,
                            artwork_task,
                            time.time(),
                        ))
                    except Exception as log_err:
                        log.warning(f"[Listening History Task Init] {log_err}")

                    if not track.is_radio:
                        norm_key = normalize_title(track.clean_title)
                        queue.session_played_history.append(norm_key)
                        queue.session_played_history = queue.session_played_history[-50:]
                        queue.session_artists.append(track.author)
                        queue.session_artists = queue.session_artists[-20:]
                        if track.requested_by and hasattr(track.requested_by, "id"):
                            AutoPlayService.get_instance().record_track_play(
                                track.requested_by.id, track, manual=not getattr(track, "is_autoplay", False)
                            )
                        if queue.autoplay:
                            AutoPlayService.get_instance().trigger_prefetch(queue, self.service, bot=self.bot)
                if queue.tracks:
                    self.service.schedule_pre_resolve(queue, delay=0.8)
                return True
            except Exception as play_err:
                log.error(f"[Playback Play Error] {play_err}")
                if track.is_radio:
                    queue.active_radio_station = None
                    queue.active_radio_station_info = None
                    queue.current_track = None
                    self.start_inactivity_countdown(queue, delay=60)
                    return False
                if queue.text_channel:
                    await self.send_error_embed(
                        queue.text_channel,
                        description=f"Playback Start Error: `{play_err}`",
                        details="Could not stream audio to voice channel.",
                        delay=30
                    )
                return False
        return False

    async def advance_queue(self, queue: GuildMusicQueue, expected_token: Optional[int] = None):
        async with queue.advance_lock:
            if expected_token is not None and expected_token != queue.playback_token:
                return
            # Invalidate this playback's callback before any awaits, so repeated
            # after() notifications cannot start duplicate tracks.
            queue.playback_token += 1
        await self._advance_queue_locked(queue)

    async def _advance_queue_locked(self, queue: GuildMusicQueue):
        # Refresh dedicated channel routing
        guild = (queue.voice_client.guild if (queue.voice_client and queue.voice_client.guild) else None) or (self.bot.get_guild(queue.guild_id) if queue.guild_id else None)
        if guild:
            dedicated = await self.get_dedicated_text_channel(guild)
            if dedicated:
                queue.text_channel = dedicated

        was_manual_skip = getattr(queue, "manual_skip", False)
        queue.manual_skip = False

        last_track = queue.current_track
        was_radio = bool(last_track and (last_track.is_radio or getattr(last_track, "platform", "") == "radio"))
        last_radio_title = (
            (last_track.clean_title if last_track else None)
            or (queue.active_radio_station_info.get("name") if queue.active_radio_station_info else None)
            or (queue.active_radio_station if queue.active_radio_station else "Live Radio")
        )
        stream_duration = max(
            queue.get_playback_time_exact(),
            (time.time() - queue.start_time) if queue.start_time > 0 else 0.0,
        )

        # Record track completion in Audia AI memory if listened through naturally without manual skip
        if last_track and not was_radio and not was_manual_skip and stream_duration >= 25.0:
            req_id = getattr(getattr(last_track, "requested_by", None), "id", None)
            if req_id:
                try:
                    AutoPlayService.get_instance().record_track_completion(req_id, last_track, stream_duration)
                except Exception as e:
                    log.debug(f"[Audia AI Completion Tracking] {e}")

        if queue.repeat_mode == "track" and queue.current_track and not was_radio and not was_manual_skip:
            next_track = queue.current_track
        elif queue.repeat_mode == "queue" and queue.current_track and not was_radio:
            queue.history.append(queue.current_track)
            queue.tracks.append(queue.current_track)
            next_track = queue.tracks.pop(0) if queue.tracks else None
        else:
            if queue.current_track and not was_radio:
                queue.history.append(queue.current_track)
            next_track = queue.tracks.pop(0) if queue.tracks else None

        if next_track:
            await self.play_track(queue, next_track)
            if queue.text_channel:
                rendered_token = queue.playback_token
                queue._card_send_in_flight = True
                try:
                    if queue.now_playing_message:
                        try:
                            await queue.now_playing_message.delete()
                        except Exception:
                            pass
                        queue.now_playing_message = None
                    view = MusicPlayerLayoutView(self, queue)
                    try:
                        sent = await queue.text_channel.send(view=view)
                        await self._finalize_now_playing_message(queue, next_track, rendered_token, sent, view.rendered_thumb)
                    except Exception as e:
                        log.warning(f"Failed to send Now Playing view: {e}")
                finally:
                    queue._card_send_in_flight = False
            return

        # Queue is empty - Handle Radio vs Normal Autoplay
        if was_radio:
            requester = last_track.requested_by if last_track else None
            switched = await self.skip_to_next_radio_station(queue, user=requester)
            if switched:
                return

            queue.active_radio_station = None
            queue.active_radio_station_info = None
            queue.active_country_stations = None
            queue.current_track = None
            if queue.now_playing_message:
                try:
                    await queue.now_playing_message.delete()
                except Exception:
                    pass
                queue.now_playing_message = None
            if queue.text_channel:
                embed_finished = discord.Embed(
                    description=format_discord_emojis(f"### {Emojis.TIME} Reached the end of the queue. Please queue some track(s) again!"),
                    color=BRAND_COLOR
                )
                await queue.text_channel.send(embed=embed_finished)
            self.start_inactivity_countdown(queue, delay=30, reason="empty_queue")
            return

            # Check 24/7 predefined radio presets (lofi, synthwave, etc.)
            if queue.active_radio_station and queue.active_radio_station in RADIO_STATIONS:
                station = RADIO_STATIONS[queue.active_radio_station]
                requester = last_track.requested_by if last_track else None
                if requester:
                    queries = list(station.get("queries", []))
                    random.shuffle(queries)
                    chosen = None
                    for query in queries[:3]:
                        try:
                            tracks = await self.service.search_and_extract(query, requester, platform="radio", limit=5)
                        except Exception as radio_err:
                            log.warning(f"[Radio] Could not resolve station track for '{query}': {radio_err}")
                            continue
                        chosen = next((track for track in tracks if track.url not in queue.radio_recent_urls), None)
                        if chosen or tracks:
                            chosen = chosen or tracks[0]
                            break

                    if chosen:
                        chosen.is_radio = True
                        chosen.radio_station_id = queue.active_radio_station
                        chosen.platform = "radio"
                        queue.radio_recent_urls.append(chosen.url)
                        queue.radio_recent_urls = queue.radio_recent_urls[-50:]
                        await self.play_track(queue, chosen)
                        if queue.text_channel:
                            if queue.now_playing_message:
                                try:
                                    await queue.now_playing_message.delete()
                                except Exception:
                                    pass
                                queue.now_playing_message = None
                            view = MusicPlayerLayoutView(self, queue)
                            queue.now_playing_message = await queue.text_channel.send(view=view)
                        return
                    log.warning(f"[Radio] No playable tracks resolved for preset station {queue.active_radio_station}; ending radio session.")

            # Live Country Radio stream ended or failed unexpectedly
            queue.active_radio_station = None
            queue.active_radio_station_info = None
            queue.active_country_stations = None
            queue.current_track = None

            if queue.now_playing_message:
                try:
                    await queue.now_playing_message.delete()
                except Exception:
                    pass
                queue.now_playing_message = None

            if queue.text_channel:
                menu_link = f"[radio menu]({queue.radio_menu_url})" if getattr(queue, "radio_menu_url", None) else "radio menu"
                if stream_duration < 5.0:
                    warn_desc = f"### {Emojis.WARNING} Station **{last_radio_title}** is currently offline or unreachable.\nPlease choose another station from the {menu_link}."
                else:
                    warn_desc = f"### {Emojis.WARNING} Live radio stream for **{last_radio_title}** was disconnected or interrupted.\nPlease choose another station from the {menu_link}."

                warn_embed = discord.Embed(
                    description=format_discord_emojis(warn_desc),
                    color=0xED4245
                )
                try:
                    await queue.text_channel.send(embed=warn_embed)
                except Exception:
                    pass

            self.start_inactivity_countdown(queue, delay=30, reason="empty_queue")
            return

        # Normal music playback - Check AI-Powered AutoPlay
        if queue.autoplay:
            requester = None
            if last_track and getattr(last_track, "requested_by", None):
                requester = last_track.requested_by
            elif queue.history and getattr(queue.history[-1], "requested_by", None):
                requester = queue.history[-1].requested_by
            if not requester:
                listeners = AutoPlayService.get_instance().get_vc_listeners(queue)
                requester = listeners[0] if listeners else None

            if requester:
                rec_track, rec_meta = await AutoPlayService.get_instance().resolve_next_track(
                    queue, requester, self.service
                )
                if rec_track:
                    queue.last_autoplay_meta = rec_meta
                    played = await self.play_track(queue, rec_track)
                    if played:
                        if queue.text_channel:
                            rendered_token = queue.playback_token
                            queue._card_send_in_flight = True
                            try:
                                if queue.now_playing_message:
                                    try:
                                        await queue.now_playing_message.delete()
                                    except Exception:
                                        pass
                                    queue.now_playing_message = None
                                view = MusicPlayerLayoutView(self, queue)
                                try:
                                    sent = await queue.text_channel.send(view=view)
                                    await self._finalize_now_playing_message(queue, rec_track, rendered_token, sent, view.rendered_thumb)
                                except Exception as e:
                                    log.warning(f"Failed to send Now Playing view: {e}")
                            finally:
                                queue._card_send_in_flight = False

                        # Gapless prefetch: queue the next song in background so transitions are 0s delay
                        AutoPlayService.get_instance().trigger_prefetch(queue, self.service)
                        return
                    else:
                        # play_track already initiated next advance; do not fall through to send end of queue!
                        return

        # Double check: if queue has tracks, DO NOT declare end of queue!
        if queue.tracks:
            return

        # Explicitly stop voice client so discord.py voice thread is idle
        if queue.voice_client and (queue.voice_client.is_playing() or queue.voice_client.is_paused()):
            queue.voice_client.stop()

        # End of queue reached for normal music
        queue.current_track = None
        if queue.now_playing_message:
            try:
                await queue.now_playing_message.delete()
            except Exception:
                pass
            queue.now_playing_message = None

        if queue.text_channel:
            embed_finished = discord.Embed(
                description=format_discord_emojis(f"### {Emojis.TIME} Reached the end of the queue. Please queue some track(s) again!"),
                color=BRAND_COLOR
            )
            await queue.text_channel.send(embed=embed_finished)

        self.start_inactivity_countdown(queue, delay=30, reason="empty_queue")

    def start_inactivity_countdown(self, queue: GuildMusicQueue, delay: int = 30, reason: str = "empty_queue"):
        if queue.is_247:
            return
        queue.cancel_inactivity()
        # Keep voice alive between consecutive tracks when listeners remain; shorter cleanup when alone or /stop
        if reason == "empty_queue":
            try:
                idle_keepalive = max(60, int(os.getenv("VOICE_IDLE_TIMEOUT", "180")))
            except ValueError:
                idle_keepalive = 180
            effective_delay = max(delay, idle_keepalive)
        elif reason == "alone":
            effective_delay = max(delay, 45)
        else:
            effective_delay = delay
        queue.inactivity_task = asyncio.create_task(self._inactivity_countdown(queue.guild_id, delay=effective_delay, reason=reason))

    async def _inactivity_countdown(self, guild_id: int, delay: int = 30, reason: str = "empty_queue"):
        try:
            await asyncio.sleep(delay)
            queue = self.service.get_queue(guild_id)
            if queue.is_247:
                return

            guild = self.bot.get_guild(guild_id)
            vc = (guild.voice_client if guild else None) or queue.voice_client
            if not vc or not vc.is_connected():
                self.service.remove_queue(guild_id)
                return

            # Check if active playback or upcoming tracks exist
            has_tracks = bool(queue.tracks)
            is_playing_music = (queue.current_track is not None)
            is_active = is_playing_music or has_tracks

            # Check if alone in VC (only bots)
            human_members = [
                m for m in vc.channel.members
                if not m.bot and (not m.voice or m.voice.channel == vc.channel)
            ] if vc.channel else []
            alone = len(human_members) == 0

            if not is_active or alone:
                dedicated = await self.get_dedicated_text_channel(guild) if guild else None
                text_chan = dedicated or queue.text_channel
                if not text_chan and guild:
                    text_chan = guild.get_channel(MUSIC_COMMAND_CHANNEL_ID) or guild.system_channel

                if text_chan:
                    try:
                        if alone or reason == "alone":
                            leave_desc = f"### {Emojis.WARNING} Left the voice channel as no one was in the voice channel."
                        else:
                            leave_desc = f"### {Emojis.WARNING} Left the voice channel due to empty queue"

                        embed_leave = discord.Embed(
                            description=format_discord_emojis(leave_desc),
                            color=0xED4245
                        )
                        await text_chan.send(embed=embed_leave)
                    except Exception as e:
                        log.warning(f"Could not send leave embed: {e}")

                if queue.now_playing_message:
                    try:
                        await queue.now_playing_message.delete()
                    except Exception:
                        pass
                    queue.now_playing_message = None

                try:
                    await vc.disconnect(force=True)
                except Exception as e:
                    log.warning(f"Error disconnecting from voice: {e}")

                self.service.remove_queue(guild_id)
        except asyncio.CancelledError:
            pass
        except Exception as err:
            log.exception(f"Error in inactivity countdown: {err}")

    async def skip_to_next_radio_station(self, queue: GuildMusicQueue, user: Optional[discord.Member] = None) -> bool:
        """Cycles to the next live radio station in the current country list or preset."""
        country_name = queue.active_radio_station
        current_info = queue.active_radio_station_info or {}
        requester = user or (queue.current_track.requested_by if queue.current_track else None)

        # 1. Preset stations (lofi, synthwave, bollywood, etc.)
        if country_name and country_name in RADIO_STATIONS:
            preset_keys = list(RADIO_STATIONS.keys())
            try:
                curr_idx = preset_keys.index(country_name)
                next_key = preset_keys[(curr_idx + 1) % len(preset_keys)]
            except ValueError:
                next_key = "lofi"

            queue.active_radio_station = next_key
            station = RADIO_STATIONS[next_key]
            queue.active_radio_station_info = station
            queries = list(station.get("queries", []))
            random.shuffle(queries)
            for query in queries[:3]:
                try:
                    tracks = await self.service.search_and_extract(query, requester, platform="radio", limit=5)
                except Exception:
                    continue
                chosen = next((t for t in tracks if t.url not in queue.radio_recent_urls), None) or (tracks[0] if tracks else None)
                if chosen:
                    chosen.is_radio = True
                    chosen.radio_station_id = next_key
                    chosen.platform = "radio"
                    queue.radio_recent_urls.append(chosen.url)
                    queue.radio_recent_urls = queue.radio_recent_urls[-50:]
                    return await self.play_track(queue, chosen)
            return False

        # 2. Country radio stations
        if not country_name:
            country_name = "India"

        stations = getattr(queue, "active_country_stations", None)
        if not stations:
            stations = await asyncio.to_thread(RadioService.get_instance().get_country_stations, country_name, 150)
            queue.active_country_stations = stations

        if not stations:
            return False

        # Find current station index
        curr_idx = -1
        for idx, s in enumerate(stations):
            if current_info.get("stationuuid") and s.get("stationuuid") == current_info.get("stationuuid"):
                curr_idx = idx
                break
            if current_info.get("url") and s.get("url") == current_info.get("url"):
                curr_idx = idx
                break
            if current_info.get("name") and s.get("name") == current_info.get("name"):
                curr_idx = idx
                break

        # Cycle to next station
        next_idx = (curr_idx + 1) % len(stations)
        # Try up to 5 consecutive stations if one is unreachable
        for offset in range(min(5, len(stations))):
            target_idx = (next_idx + offset) % len(stations)
            next_station = stations[target_idx]
            target_channel = queue.text_channel
            if not target_channel and queue.voice_client and queue.voice_client.guild:
                target_channel = queue.voice_client.guild.system_channel

            flag = get_country_flag(country_name)
            track = make_radio_track(next_station, country_name, requester, flag=flag)
            queue.active_radio_station = country_name
            queue.active_radio_station_info = next_station
            queue.active_country_stations = stations
            queue.tracks.clear()
            try:
                stream_started = await self.play_track(queue, track)
                if stream_started:
                    # Update now playing view
                    view = MusicPlayerLayoutView(self, queue)
                    if queue.now_playing_message:
                        try:
                            await queue.now_playing_message.edit(view=view)
                        except Exception:
                            pass
                    # Send station tuned embed if text channel is accessible
                    if target_channel:
                        info_embed = discord.Embed(
                            description=format_discord_emojis(f"### {Emojis.RADIO} Tuned into {next_station['name']} ({flag} {country_name})\n{Emojis.S_ARROW} *Use dropdown below or Next button to switch station anytime:*"),
                            color=BRAND_COLOR
                        )
                        switch_view = RadioStationSelectView(self, requester, country_name, stations)
                        try:
                            msg = await target_channel.send(embed=info_embed, view=switch_view)
                            if msg:
                                queue.radio_menu_url = msg.jump_url
                                queue.radio_menu_message = msg
                        except Exception:
                            pass
                    return True
            except Exception as e:
                log.warning(f"[Radio Next Error] Failed to tune station {next_station.get('name')}: {e}")
                continue

        return False

    async def start_radio_for_interaction(self, interaction: discord.Interaction, station_id: str):
        if not interaction.response.is_done():
            await interaction.response.defer()

        vc = await self.ensure_voice(interaction)
        if not vc:
            return
        queue = self.service.get_queue(interaction.guild_id)
        if vc_mode == "fresh_connect" and interaction.guild_id in self._saved_session_audio:
            saved_audio = self._saved_session_audio.pop(interaction.guild_id, None) or {}
            if queue.current_track is None and saved_audio:
                queue.volume = int(saved_audio.get("volume", queue.volume))
                queue.active_filter_id = saved_audio.get("filter_id", queue.active_filter_id)
                queue.active_filter_params = dict(saved_audio.get("filter_params") or {})
                queue.filter_loaded = True
        queue.voice_client = vc
        dedicated = await self.get_dedicated_text_channel(interaction.guild)
        queue.text_channel = dedicated or interaction.channel
        queue.cancel_inactivity()

        try:
            track = await self.service.start_radio_station(vc.channel, interaction.channel, interaction.user, station_id)
            await self.play_track(queue, track)
        except Exception as e:
            log.error(f"[Radio Start Error] {e}")
            await self.send_error_embed(
                interaction,
                description=f"Could not load radio station: `{e}`",
                delay=30
            )
            return

        if queue.now_playing_message:
            try:
                await queue.now_playing_message.delete()
            except Exception:
                pass
            queue.now_playing_message = None

        view = MusicPlayerLayoutView(self, queue)
        msg = await interaction.followup.send(view=view)
        queue.now_playing_message = msg

    async def start_country_radio_flow(
        self,
        target: Union[discord.Interaction, commands.Context],
        country_name: str,
        is_select_callback: bool = False
    ):
        is_interaction = isinstance(target, discord.Interaction)
        user = target.user if is_interaction else target.author
        guild = target.guild

        if is_interaction:
            vc = await self.ensure_voice(target)
        else:
            vc = await self.ensure_voice_ctx(target)

        if not vc:
            return

        queue = self.service.get_queue(guild.id)
        queue.voice_client = vc
        dedicated = await self.get_dedicated_text_channel(guild)
        queue.text_channel = dedicated or target.channel
        queue.cancel_inactivity()

        stations = await asyncio.to_thread(RadioService.get_instance().get_country_stations, country_name, 150)
        if not stations:
            self.start_inactivity_countdown(queue, delay=60)
            await self.send_error_embed(
                target,
                description=f"No active radio stations found for **{country_name}**.",
                details="Please try another country name or ISO code.",
                is_warning=True
            )
            return

        chosen = stations[0]
        await self.tune_into_station(
            target, chosen, country_name, stations=stations, is_switch_callback=is_select_callback
        )

    async def tune_into_station(
        self,
        target: Union[discord.Interaction, commands.Context],
        station: dict,
        country_name: str,
        stations: Optional[list] = None,
        is_switch_callback: bool = False
    ):
        is_interaction = isinstance(target, discord.Interaction)
        user = target.user if is_interaction else target.author
        guild = target.guild

        if is_interaction:
            vc = await self.ensure_voice(target)
        else:
            vc = await self.ensure_voice_ctx(target)

        if not vc:
            return

        queue = self.service.get_queue(guild.id)
        queue.voice_client = vc
        dedicated = await self.get_dedicated_text_channel(guild)
        queue.text_channel = dedicated or target.channel
        queue.cancel_inactivity()

        if is_interaction and hasattr(target, "message") and target.message:
            queue.radio_menu_url = target.message.jump_url
            queue.radio_menu_message = target.message

        flag = get_country_flag(country_name)
        track = make_radio_track(station, country_name, user, flag=flag)
        queue.active_radio_station = country_name
        queue.active_radio_station_info = station
        queue.tracks.clear()

        if stations is None:
            stations = await asyncio.to_thread(RadioService.get_instance().get_country_stations, country_name, 150)

        stream_started = False
        try:
            stream_started = await self.play_track(queue, track)
        except Exception as play_err:
            log.warning(f"[Radio Play Error] {play_err}")
            stream_started = False

        if not stream_started or not queue.current_track:
            queue.active_radio_station = None
            queue.active_radio_station_info = None
            queue.current_track = None
            if queue.now_playing_message:
                try:
                    await queue.now_playing_message.delete()
                except Exception:
                    pass
                queue.now_playing_message = None
            self.start_inactivity_countdown(queue, delay=60, reason="empty_queue")

            menu_link = f"[radio menu]({queue.radio_menu_url})" if getattr(queue, "radio_menu_url", None) else "the radio menu"
            switch_view = RadioStationSelectView(self, user, country_name, stations or [])
            warn_embed = discord.Embed(
                description=format_discord_emojis(f"### {Emojis.WARNING} Station **{station.get('name', 'Live Radio')}** is currently offline or unreachable.\n{Emojis.S_ARROW} *Please choose another station from {menu_link} or use 🔍 Search:*"),
                color=0xED4245
            )
            if is_switch_callback and is_interaction:
                try:
                    await target.edit_original_response(embed=warn_embed, view=switch_view)
                    orig = await target.original_response()
                    if orig:
                        queue.radio_menu_url = orig.jump_url
                        queue.radio_menu_message = orig
                    return
                except Exception:
                    pass
            elif is_interaction:
                try:
                    if target.response.is_done():
                        await target.edit_original_response(embed=warn_embed, view=switch_view)
                    else:
                        await target.response.send_message(embed=warn_embed, view=switch_view)
                    orig = await target.original_response()
                    if orig:
                        queue.radio_menu_url = orig.jump_url
                        queue.radio_menu_message = orig
                    return
                except Exception:
                    try:
                        msg = await target.followup.send(embed=warn_embed, view=switch_view)
                        if msg:
                            queue.radio_menu_url = msg.jump_url
                            queue.radio_menu_message = msg
                        return
                    except Exception:
                        pass
            else:
                msg = await target.send(embed=warn_embed, view=switch_view)
                if msg:
                    queue.radio_menu_url = msg.jump_url
                    queue.radio_menu_message = msg
                return

        # Update or send player card in place without chat spam
        if queue.current_track:
            view = MusicPlayerLayoutView(self, queue)
            if queue.now_playing_message:
                try:
                    await queue.now_playing_message.edit(view=view)
                except Exception:
                    if queue.text_channel:
                        queue.now_playing_message = await queue.text_channel.send(view=view)
            elif queue.text_channel:
                queue.now_playing_message = await queue.text_channel.send(view=view)

        if stations:
            switch_view = RadioStationSelectView(self, user, country_name, stations)
            info_embed = discord.Embed(
                description=format_discord_emojis(f"### {Emojis.RADIO} Tuned into {station['name']} ({flag} {country_name})\n{Emojis.S_ARROW} *Use dropdown below to switch station anytime (🔍 Search available):*"),
                color=BRAND_COLOR
            )
            if is_switch_callback and is_interaction:
                try:
                    await target.edit_original_response(embed=info_embed, view=switch_view)
                    orig = await target.original_response()
                    if orig:
                        queue.radio_menu_url = orig.jump_url
                        queue.radio_menu_message = orig
                except Exception:
                    try:
                        msg = await target.followup.send(embed=info_embed, view=switch_view)
                        if msg:
                            queue.radio_menu_url = msg.jump_url
                            queue.radio_menu_message = msg
                    except Exception:
                        pass
            elif is_interaction:
                try:
                    if target.response.is_done():
                        await target.edit_original_response(embed=info_embed, view=switch_view)
                    else:
                        await target.response.send_message(embed=info_embed, view=switch_view)
                    orig = await target.original_response()
                    if orig:
                        queue.radio_menu_url = orig.jump_url
                        queue.radio_menu_message = orig
                except Exception:
                    try:
                        msg = await target.followup.send(embed=info_embed, view=switch_view)
                        if msg:
                            queue.radio_menu_url = msg.jump_url
                            queue.radio_menu_message = msg
                    except Exception:
                        pass
            else:
                msg = await target.send(embed=info_embed, view=switch_view)
                if msg:
                    queue.radio_menu_url = msg.jump_url
                    queue.radio_menu_message = msg

    async def ensure_voice_ctx(self, ctx: commands.Context) -> Optional[discord.VoiceClient]:
        if not ctx.author.voice or not ctx.author.voice.channel:
            await self.send_error_embed(
                ctx,
                description="Please join a voice channel first, then try again.",
                is_warning=True
            )
            return None

        channel = ctx.author.voice.channel
        permissions = channel.permissions_for(ctx.guild.me)
        if not permissions.view_channel or not permissions.connect or not permissions.speak:
            await self.send_error_embed(
                ctx,
                description=f"I need View Channel, Connect, and Speak permissions in {channel.mention}.",
                is_warning=True
            )
            return None

        vc = ctx.guild.voice_client
        try:
            await self._ensure_voice_dependencies()
            if not vc or not vc.is_connected():
                if vc:
                    try:
                        await vc.disconnect(force=True)
                    except Exception:
                        pass
                vc = await channel.connect(self_deaf=True, timeout=15.0, reconnect=True)
            elif vc.channel.id != channel.id:
                listeners = [m for m in vc.channel.members if not m.bot]
                is_active = vc.is_playing() or vc.is_paused()
                if len(listeners) > 0 or is_active:
                    timing["cancel_progress"] = True
                    await self.send_error_embed(
                        ctx,
                        description=(
                            f"### {Emojis.WARNING} Already Active in Another Channel\n\n"
                            f"I am currently playing music in **{vc.channel.name}** ({vc.channel.mention}) for other listeners.\n\n"
                            f"Please join {vc.channel.mention} to listen together or add songs to the queue!"
                        ),
                        is_warning=True,
                        delay=15
                    )
                    return None
                await vc.move_to(channel)
        except Exception as e:
            log.exception("[Voice Connect Error] %s: %r", type(e).__name__, str(e))
            display_error, details = self._voice_error_details(e)

            await self.send_error_embed(
                ctx,
                description=f"Voice connection failed: `{display_error}`",
                details=details,
                delay=30
            )
            return None

        queue = self.service.get_queue(ctx.guild.id)
        queue.voice_client = vc
        if not queue.text_channel and ctx.channel:
            queue.text_channel = ctx.channel
        human_count = len([m for m in channel.members if not m.bot])
        if human_count == 0:
            self.start_inactivity_countdown(queue, delay=30, reason="alone")
        elif not queue.tracks and queue.current_track is None and not (vc.is_playing() or vc.is_paused()):
            self.start_inactivity_countdown(queue, delay=60, reason="empty_queue")

        return vc

    async def enqueue_and_play_ctx(self, ctx: commands.Context, tracks: list[Track]):
        queue = self.service.get_queue(ctx.guild.id)
        dedicated = await self.get_dedicated_text_channel(ctx.guild)
        target_channel = dedicated if dedicated else ctx.channel
        queue.text_channel = target_channel
        queue.cancel_inactivity()

        # Actively learn member music taste from manual ?play commands
        for t in tracks:
            try:
                AutoPlayService.get_instance().record_track_play(ctx.author.id, t, manual=True)
            except Exception as e:
                log.debug(f"[AutoPlay Taste Learning] {e}")

        is_first = queue.current_track is None and not (queue.voice_client and queue.voice_client.is_playing())

        if is_first:
            first_track = tracks.pop(0)
            queue.tracks.extend(tracks)
            await self.play_track(queue, first_track)
            if queue.tracks:
                self.service.schedule_pre_resolve(queue, delay=0.8)
                asyncio.create_task(self._resolve_and_update_queued_tracks(queue, tracks))

            rendered_token = queue.playback_token
            queue._card_send_in_flight = True
            try:
                if queue.now_playing_message:
                    try:
                        await queue.now_playing_message.delete()
                    except Exception:
                        pass
                    queue.now_playing_message = None

                view = MusicPlayerLayoutView(self, queue)

                if dedicated and ctx.channel.id != dedicated.id:
                    msg = await dedicated.send(view=view)
                    await self._finalize_now_playing_message(queue, first_track, rendered_token, msg, view.rendered_thumb)

                    confirm_desc = (
                        f"### {Emojis.PLAYING} Now Playing\n"
                        f"[{first_track.clean_title}]({first_track.url}) by **{first_track.author}**\n\n"
                        f"{Emojis.S_ARROW} *Player controls active in {dedicated.mention}*"
                    )
                    await ctx.send(embed=make_success_embed(confirm_desc))
                else:
                    msg = await ctx.send(view=view)
                    await self._finalize_now_playing_message(queue, first_track, rendered_token, msg, view.rendered_thumb)
            finally:
                queue._card_send_in_flight = False
        else:
            queue._play_timing = None
            total_added = len(tracks)
            queue.tracks.extend(tracks)
            added_track = tracks[0]
            enq_position = queue.size
            enq_msg = None
            multi_embed = None

            if dedicated and ctx.channel.id != dedicated.id:
                if total_added > 1:
                    multi_embed = discord.Embed(
                        description=format_discord_emojis(
                            f"### {Emojis.SPOTIFY if added_track.platform == 'spotify' else Emojis.QUEUE} Enqueued **{total_added}** tracks\n"
                            f"{Emojis.S_ARROW} **First:** `{added_track.clean_title}`\n"
                            f"{Emojis.S_ARROW} **Position in Queue:** `#{queue.size - total_added + 1}` to `#{queue.size}`"
                        ),
                        color=BRAND_COLOR
                    )
                    if added_track.thumbnail:
                        multi_embed.set_thumbnail(url=added_track.thumbnail)
                    enq_msg = await dedicated.send(embed=multi_embed)
                else:
                    view = TrackEnqueuedLayoutView(added_track, position=enq_position)
                    enq_msg = await dedicated.send(view=view)

                conf_desc = (
                    f"### {Emojis.QUEUE} Added **{total_added}** track(s) to queue\n"
                    f"{Emojis.S_ARROW} *View queue and player in {dedicated.mention}*"
                )
                await ctx.send(embed=make_success_embed(conf_desc))
            else:
                if total_added > 1:
                    multi_embed = discord.Embed(
                        description=format_discord_emojis(
                            f"### {Emojis.SPOTIFY if added_track.platform == 'spotify' else Emojis.QUEUE} Enqueued **{total_added}** tracks\n"
                            f"{Emojis.S_ARROW} **First:** `{added_track.clean_title}`\n"
                            f"{Emojis.S_ARROW} **Position in Queue:** `#{queue.size - total_added + 1}` to `#{queue.size}`"
                        ),
                        color=BRAND_COLOR
                    )
                    if added_track.thumbnail:
                        multi_embed.set_thumbnail(url=added_track.thumbnail)
                    enq_msg = await ctx.send(embed=multi_embed)
                else:
                    view = TrackEnqueuedLayoutView(added_track, position=enq_position)
                    enq_msg = await ctx.send(view=view)

            self.service.schedule_pre_resolve(queue, delay=0.2)
            asyncio.create_task(
                self._resolve_and_update_queued_tracks(
                    queue,
                    tracks,
                    card_msg=enq_msg,
                    added_track=added_track,
                    position=enq_position,
                    is_multi=(total_added > 1),
                    multi_embed=multi_embed,
                )
            )

    async def start_radio_for_ctx(self, ctx: commands.Context, station_id: str):
        vc = await self.ensure_voice_ctx(ctx)
        if not vc:
            return
        queue = self.service.get_queue(ctx.guild.id)
        queue.voice_client = vc
        dedicated = await self.get_dedicated_text_channel(ctx.guild)
        queue.text_channel = dedicated or ctx.channel
        queue.cancel_inactivity()

        try:
            track = await self.service.start_radio_station(vc.channel, ctx.channel, ctx.author, station_id)
        except Exception as e:
            await self.send_error_embed(ctx, description=f"Failed to start radio station: `{e}`", delay=30)
            return

        await self.play_track(queue, track)
        if queue.now_playing_message:
            try:
                await queue.now_playing_message.delete()
            except Exception:
                pass
            queue.now_playing_message = None

        view = MusicPlayerLayoutView(self, queue)
        msg = await ctx.send(view=view)
        queue.now_playing_message = msg

    # ==========================================
    # SLASH & HYBRID COMMANDS
    # ==========================================

    @app_commands.command(name="play", description="Search & stream high-fidelity audio from YouTube, Spotify, etc.")
    @app_commands.describe(query="Song title, artist, or music URL", platform="Preferred streaming platform")
    async def slash_play(self, interaction: discord.Interaction, query: str, platform: Literal["auto", "youtube", "spotify", "soundcloud", "applemusic", "deezer", "tidal"] = "auto"):
        t_recv = time.perf_counter()
        gateway_lag_ms = 0.0
        if getattr(interaction, "created_at", None):
            try:
                gateway_lag_ms = max(0.0, (discord.utils.utcnow() - interaction.created_at).total_seconds() * 1000.0)
            except Exception:
                pass

        # 1. Defer immediately to avoid Discord 3-second interaction timeout
        await interaction.response.defer()
        defer_ack_ms = (time.perf_counter() - t_recv) * 1000.0
        timing: Dict[str, Any] = {
            "t0": t_recv,
            "guild_id": interaction.guild_id,
            "query": query,
            "platform": platform,
            "gateway_lag_ms": round(gateway_lag_ms, 1),
            "defer_ack_ms": round(defer_ack_ms, 1),
            "allow_in_place_edit": True,
            "progress_shown": False,
            "progress_in_flight": False,
            "cancel_progress": False,
        }
        log.info(
            f"[PlayTiming] [gid={interaction.guild_id}] step=interaction_received "
            f"gateway_lag={timing['gateway_lag_ms']}ms defer_ack={timing['defer_ack_ms']}ms "
            f"platform={platform} query={query!r}"
        )

        member = interaction.user
        if not isinstance(member, discord.Member) and interaction.guild:
            member = interaction.guild.get_member(interaction.user.id) or interaction.user

        # Fast-fail if user is not in a voice channel before touching yt-dlp/Spotify
        if not hasattr(member, "voice") or not member.voice or not member.voice.channel:
            await self.send_error_embed(
                interaction,
                description="You must be in a voice channel first! Please join a voice channel and try again.",
                is_warning=True,
            )
            return

        # 2. Connect voice, resolve dedicated channel, search/extract, and emit <1s progress update concurrently!
        voice_task = asyncio.create_task(self.ensure_voice(interaction, timing=timing))
        dedicated_task = asyncio.create_task(self.get_dedicated_text_channel(interaction.guild))
        search_task = asyncio.create_task(
            self.service.search_and_extract(
                query,
                interaction.user,
                platform=platform,
                limit=1,
                defer_artwork=True,
                timing=timing,
            )
        )

        async def _send_progress_update():
            try:
                await asyncio.sleep(0.08)
                if timing.get("cancel_progress") or (search_task.done() and voice_task.done()):
                    return
                timing["progress_in_flight"] = True
                await interaction.edit_original_response(view=PlayProgressLayoutView(query))
                timing["progress_shown"] = True
                prog_ms = round((time.perf_counter() - t_recv) * 1000.0, 1)
                timing["progress_reply_ms"] = prog_ms
                log.info(f"[PlayTiming] [gid={interaction.guild_id}] step=progress_reply elapsed={prog_ms}ms")
            except (asyncio.CancelledError, Exception):
                pass
            finally:
                timing["progress_in_flight"] = False

        progress_task = asyncio.create_task(_send_progress_update())
        timing["progress_task"] = progress_task

        async def _clear_progress_before_error():
            timing["cancel_progress"] = True
            if not progress_task.done() and not timing.get("progress_in_flight"):
                progress_task.cancel()
            try:
                await progress_task
            except (asyncio.CancelledError, Exception):
                pass
            if timing.get("progress_shown"):
                try:
                    await interaction.delete_original_response()
                except Exception:
                    pass
                timing["progress_shown"] = False

        vc = await voice_task
        if not vc:
            await _clear_progress_before_error()
            for t in (search_task, dedicated_task):
                if not t.done():
                    t.cancel()
            return

        dedicated = await dedicated_task
        queue = self.service.get_queue(interaction.guild_id)
        queue.voice_client = vc
        queue.text_channel = dedicated or interaction.channel

        try:
            tracks = await search_task
        except Exception as e:
            await _clear_progress_before_error()
            safe_err = sanitize_log_text(str(e))
            log.error(f"[Music Search Error] {safe_err}")
            await self.send_error_embed(interaction, description=f"Track lookup failed: `{safe_err}`", delay=30)
            return

        if not tracks:
            await _clear_progress_before_error()
            await self.send_error_embed(interaction, description=f"No tracks found for: **{query}**", is_warning=True)
            return

        # 3. Play immediately (attach step timing context for enqueue + play_track + first_audio)
        queue._play_timing = timing
        try:
            await self.enqueue_and_play(interaction, tracks)
        except Exception as e:
            queue._play_timing = None
            await _clear_progress_before_error()
            safe_err = sanitize_log_text(str(e))
            log.error(f"[Enqueue Error] {safe_err}")
            await self.send_error_embed(interaction, description=f"Could not start playback: `{safe_err}`", delay=30)

    @slash_play.autocomplete("query")
    async def play_query_autocomplete(
        self,
        interaction: discord.Interaction,
        current: str,
    ) -> list[app_commands.Choice[str]]:
        try:
            pairs = await self.service.autocomplete_queries(current)
            return [
                app_commands.Choice(name=label[:100], value=val[:100])
                for label, val in pairs[:25]
            ]
        except Exception:
            return []

    @app_commands.command(name="radio", description="Tune into endless live radio stations from any country worldwide.")
    @app_commands.describe(country="Country name or ISO code (e.g. India, United States, Japan, etc.)")
    async def slash_radio(self, interaction: discord.Interaction, country: Optional[str] = None):
        if not country:
            countries = await asyncio.to_thread(RadioService.get_instance().get_countries)
            view = CountryRadioSelectView(self, interaction.user, countries=countries)
            embed = discord.Embed(
                description=f"### {Emojis.RADIO} Worldwide Country Radio\nSelect a country below (Pg 1/{view.total_pages}) or click 🔍 to search worldwide:",
                color=BRAND_COLOR
            )
            await interaction.response.send_message(embed=embed, view=view)
            try:
                orig = await interaction.original_response()
                if orig:
                    queue = self.service.get_queue(interaction.guild_id)
                    queue.radio_menu_url = orig.jump_url
                    queue.radio_menu_message = orig
            except Exception:
                pass
            return

        await interaction.response.defer()
        await self.start_country_radio_flow(interaction, country)

    @slash_radio.autocomplete('country')
    async def radio_country_autocomplete(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        radio_svc = RadioService.get_instance()
        countries = radio_svc.search_countries(current, limit=25)
        choices = []
        for c in countries:
            name = c.get("name", "")
            code = c.get("iso_3166_1", "")
            flag = get_country_flag(code or name)
            count = c.get("stationcount", 0)
            label = f"{flag} {name} ({count} stations)"[:100]
            choices.append(app_commands.Choice(name=label, value=name[:100]))
        return choices

    @app_commands.command(name="lofi", description="Stream 24/7 relaxing lofi study and chill beats.")
    async def slash_lofi(self, interaction: discord.Interaction):
        await interaction.response.defer()
        await self.start_radio_for_interaction(interaction, "lofi")

    @app_commands.command(name="search", description="Interactive 5-result music picker.")
    @app_commands.describe(query="Search query", platform="Streaming provider")
    async def slash_search(self, interaction: discord.Interaction, query: str, platform: Literal["auto", "youtube", "spotify", "soundcloud"] = "auto"):
        # 1. Defer immediately
        await interaction.response.defer()

        vc = await self.ensure_voice(interaction)
        if not vc:
            return

        queue = self.service.get_queue(interaction.guild_id)
        if vc_mode == "fresh_connect" and interaction.guild_id in self._saved_session_audio:
            saved_audio = self._saved_session_audio.pop(interaction.guild_id, None) or {}
            if queue.current_track is None and saved_audio:
                queue.volume = int(saved_audio.get("volume", queue.volume))
                queue.active_filter_id = saved_audio.get("filter_id", queue.active_filter_id)
                queue.active_filter_params = dict(saved_audio.get("filter_params") or {})
                queue.filter_loaded = True
        queue.voice_client = vc
        dedicated = await self.get_dedicated_text_channel(interaction.guild)
        queue.text_channel = dedicated or interaction.channel

        try:
            tracks = await self.service.search_and_extract(query, interaction.user, platform=platform, limit=10)
        except Exception as e:
            log.error(f"[Music Search Error] {e}")
            await self.send_error_embed(interaction, description=f"Search failed: `{e}`", delay=30)
            return

        if not tracks:
            await self.send_error_embed(interaction, description=f"No results found for **{query}**.", is_warning=True)
            return

        view = SearchPickerLayoutView(self, interaction.user, tracks)
        await interaction.followup.send(view=view)

    @app_commands.command(name="pause", description="Pause active music playback.")
    async def slash_pause(self, interaction: discord.Interaction):
        queue = self.service.get_queue(interaction.guild_id)
        if not queue.voice_client or not queue.voice_client.is_playing():
            await self.send_error_embed(interaction, description="Nothing is currently playing.", is_warning=True)
            return
        queue.voice_client.pause()
        if queue.paused_at is None:
            queue.paused_at = time.time()
        self.notify_dashboard(interaction.guild_id)
        embed = make_success_embed(f"### {Emojis.PAUSE_BUTTON} Playback paused.\nResume anytime with `/resume`.")
        await interaction.response.send_message(embed=embed, ephemeral=True)
        if queue.now_playing_message:
            try:
                view = MusicPlayerLayoutView(self, queue)
                await queue.now_playing_message.edit(view=view)
            except Exception:
                pass

    @app_commands.command(name="resume", description="Resume paused music playback.")
    async def slash_resume(self, interaction: discord.Interaction):
        queue = self.service.get_queue(interaction.guild_id)
        if not queue.voice_client or not queue.voice_client.is_paused():
            await self.send_error_embed(interaction, description="Playback is not paused.", is_warning=True)
            return
        queue.voice_client.resume()
        if queue.paused_at is not None:
            queue.total_paused_duration += (time.time() - queue.paused_at)
            queue.paused_at = None
        self.notify_dashboard(interaction.guild_id)
        embed = make_success_embed(f"### {Emojis.PLAY_BUTTON} Playback resumed.")
        await interaction.response.send_message(embed=embed, ephemeral=True)
        if queue.now_playing_message:
            try:
                view = MusicPlayerLayoutView(self, queue)
                await queue.now_playing_message.edit(view=view)
            except Exception:
                pass

    @app_commands.command(name="skip", description="Skip current track forward.")
    @app_commands.describe(count="Number of tracks to skip")
    async def slash_skip(self, interaction: discord.Interaction, count: int = 1):
        queue = self.service.get_queue(interaction.guild_id)
        if not queue.voice_client or not queue.current_track:
            await self.send_error_embed(interaction, description="Nothing is currently playing to skip.", is_warning=True)
            return

        is_radio = (
            queue.current_track.is_radio
            or getattr(queue.current_track, "platform", "") == "radio"
            or bool(queue.active_radio_station)
        )
        if is_radio:
            await interaction.response.defer(ephemeral=True)
            success = await self.skip_to_next_radio_station(queue, user=interaction.user)
            self.notify_dashboard(interaction.guild_id)
            st_name = (
                queue.active_radio_station_info.get("name", "Next Station")
                if queue.active_radio_station_info else "Next Station"
            )
            embed = make_success_embed(f"### {Emojis.NEXT} Tuned into next radio station: **{st_name}**")
            await interaction.followup.send(embed=embed, ephemeral=True)
            return

        to_drop = max(0, count - 1)
        for _ in range(min(to_drop, len(queue.tracks))):
            queue.tracks.pop(0)
        played_sec = queue.get_playback_time()
        dur = queue.current_track.duration if queue.current_track else None
        AutoPlayService.get_instance().record_track_skip(interaction.user.id, queue.current_track, played_sec, dur)
        skipped = queue.current_track.clean_title
        queue.manual_skip = True
        queue.voice_client.stop()
        self.notify_dashboard(interaction.guild_id)
        embed = make_success_embed(f"### {Emojis.NEXT} Skipped: **{skipped}**")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="previous", description="Replay the previous track in history.")
    async def slash_previous(self, interaction: discord.Interaction):
        queue = self.service.get_queue(interaction.guild_id)
        if not queue.history:
            await self.send_error_embed(interaction, description="No history available.", is_warning=True)
            return
        prev = queue.history.pop()
        if queue.current_track:
            queue.tracks.insert(0, queue.current_track)
        queue.tracks.insert(0, prev)
        if queue.voice_client:
            queue.voice_client.stop()
        self.notify_dashboard(interaction.guild_id)
        embed = make_success_embed(f"### {Emojis.PREVIOUS} Replaying previous track: **{prev.clean_title}**")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="stop", description="Stop music and clear the queue.")
    async def slash_stop(self, interaction: discord.Interaction):
        queue = self.service.get_queue(interaction.guild_id)
        queue.tracks.clear()
        queue.active_radio_station = None
        queue.active_radio_station_info = None
        queue.active_country_stations = None
        queue.manual_skip = True
        queue.autoplay = False
        if queue.voice_client:
            queue.voice_client.stop()
        queue.current_track = None
        if queue.now_playing_message:
            try:
                await queue.now_playing_message.delete()
            except Exception:
                pass
            queue.now_playing_message = None
        self.start_inactivity_countdown(queue, delay=30, reason="stopped")
        self.notify_dashboard(interaction.guild_id)
        embed = make_success_embed(f"### {Emojis.DELETE} Stopped playback and cleared the session.")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="leave", description="Disconnect from voice channel.")
    async def slash_leave(self, interaction: discord.Interaction):
        queue = self.service.get_queue(interaction.guild_id)
        if queue.voice_client and queue.voice_client.is_connected():
            if queue.now_playing_message:
                try:
                    await queue.now_playing_message.delete()
                except Exception:
                    pass
                queue.now_playing_message = None
            await queue.voice_client.disconnect(force=True)
            self.service.remove_queue(interaction.guild_id)
            self.notify_dashboard(interaction.guild_id)
            embed = make_success_embed(f"### {Emojis.DELETE} Left the voice channel and cleared active session.")
            await interaction.response.send_message(embed=embed, ephemeral=True)
        else:
            await self.send_error_embed(interaction, description="Not currently connected to voice.", is_warning=True)

    @app_commands.command(name="queue", description="Manage or display the music queue.")
    @app_commands.describe(action="View or clear the upcoming queue")
    async def slash_queue(self, interaction: discord.Interaction, action: Literal["list", "clear"] = "list"):
        queue = self.service.get_queue(interaction.guild_id)
        if action == "clear":
            count = len(queue.tracks)
            for t in queue.tracks:
                try:
                    AutoPlayService.get_instance().record_track_delete(interaction.user.id, t, reason="queue_clear")
                except Exception:
                    pass
            queue.tracks.clear()
            self.notify_dashboard(interaction.guild_id)
            embed = make_success_embed(f"### {Emojis.APPROVED} Cleared **{count}** track(s) from the upcoming queue.")
            await interaction.response.send_message(embed=embed, ephemeral=True)
        else:
            if queue.autoplay and not getattr(queue, "prefetched_autoplay_track", None):
                AutoPlayService.get_instance().trigger_prefetch(queue, self.service)
            await self._send_or_refresh_queue_view(
                interaction, queue, interaction.user.id, is_interaction=True, ephemeral=True
            )

    @app_commands.command(name="remove", description="Remove a specific song from the upcoming queue.")
    @app_commands.describe(position="The position number of the song to remove (from /queue)")
    async def slash_remove(self, interaction: discord.Interaction, position: int):
        queue = self.service.get_queue(interaction.guild_id)
        if not queue.tracks:
            await self.send_error_embed(interaction, description="The upcoming queue is currently empty.", is_warning=True)
            return

        if position < 1 or position > len(queue.tracks):
            await self.send_error_embed(
                interaction,
                description=f"Invalid position **#{position}**. Please provide a number between 1 and {len(queue.tracks)}.",
                is_warning=True
            )
            return

        removed = queue.tracks.pop(position - 1)
        try:
            AutoPlayService.get_instance().record_track_delete(interaction.user.id, removed, reason="manual_remove")
        except Exception as e:
            log.debug(f"[Audia AI Delete Tracking] {e}")

        self.notify_dashboard(interaction.guild_id)
        embed = make_success_embed(
            f"### {Emojis.DELETE} Removed **[{removed.clean_title}]({removed.url})** from queue.\n"
            f"-# Audia AI has noted your preference and adjusted future recommendations."
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="np", description="Display the interactive now playing music card.")
    async def slash_np(self, interaction: discord.Interaction):
        queue = self.service.get_queue(interaction.guild_id)
        if not queue.current_track:
            await self.send_error_embed(interaction, description="Nothing is currently playing.", is_warning=True)
            return
        view = NowPlayingLayoutView(queue)
        await interaction.response.send_message(view=view, delete_after=30)

    @app_commands.command(name="shuffle", description="Randomize upcoming tracks in queue.")
    async def slash_shuffle(self, interaction: discord.Interaction):
        queue = self.service.get_queue(interaction.guild_id)
        if len(queue.tracks) < 2:
            await self.send_error_embed(interaction, description="Need at least 2 tracks in queue to shuffle.", is_warning=True)
            return
        random.shuffle(queue.tracks)
        self.notify_dashboard(interaction.guild_id)
        embed = make_success_embed(f"### {Emojis.SHUFFLE} Randomized **{len(queue.tracks)}** upcoming tracks!")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="loop", description="Toggle loop mode.")
    @app_commands.describe(mode="Repeat mode")
    async def slash_loop(self, interaction: discord.Interaction, mode: Literal["off", "track", "queue"]):
        queue = self.service.get_queue(interaction.guild_id)
        queue.repeat_mode = mode
        self.notify_dashboard(interaction.guild_id)
        embed = make_success_embed(f"### {Emojis.REPEAT} Repeat mode set to: **{mode.upper()}**")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="volume", description="View or set audio gain volume (1% to 200%).")
    @app_commands.describe(percent="Volume percentage (omit to check current volume)")
    async def slash_volume(self, interaction: discord.Interaction, percent: Optional[int] = None):
        queue = self.service.get_queue(interaction.guild_id)
        if percent is None:
            embed = make_success_embed(f"### {Emojis.VOLUME} Current playback volume is **{queue.volume}%**.")
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return

        val = max(1, min(200, percent))
        queue.volume = val
        vc = interaction.guild.voice_client or queue.voice_client
        if vc:
            queue.voice_client = vc
            curr = vc.source
            while curr:
                if hasattr(curr, "volume"):
                    try:
                        curr.volume = val / 100.0
                    except Exception:
                        pass
                curr = getattr(curr, "original", None) or getattr(curr, "_source", None) or getattr(curr, "source", None)
        self.notify_dashboard(interaction.guild_id)
        self.notify_dashboard(ctx.guild.id)
        embed = make_success_embed(f"### {Emojis.VOLUME} Volume adjusted to **{val}%**.")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    async def _handle_autoplay_interaction(self, interaction: discord.Interaction, mode: Optional[Literal["on", "off"]] = None):
        """Shared handler for /audia and /autoplay slash commands."""
        try:
            queue = self.service.get_queue(interaction.guild_id)
            if mode == "on":
                queue.autoplay = True
                AutoPlayService.get_instance().trigger_prefetch(queue, self.service)
                self.notify_dashboard(interaction.guild_id)
                if queue.now_playing_message and queue.current_track:
                    try:
                        await queue.now_playing_message.edit(view=MusicPlayerLayoutView(self, queue))
                    except Exception:
                        pass
                embed = make_success_embed(
                    f"### {Emojis.AUDIA_AI} Audia AI AutoPlay is now **ENABLED**.\nAudia AI by SyncInk will seamlessly recommend matching tracks as your queue finishes."
                )
                if interaction.response.is_done():
                    await interaction.followup.send(embed=embed, ephemeral=True)
                else:
                    await interaction.response.send_message(embed=embed, ephemeral=True)
            elif mode == "off":
                queue.autoplay = False
                queue.prefetched_autoplay_track = None
                queue.prefetched_autoplay_meta = None
                self.notify_dashboard(interaction.guild_id)
                if queue.now_playing_message and queue.current_track:
                    try:
                        await queue.now_playing_message.edit(view=MusicPlayerLayoutView(self, queue))
                    except Exception:
                        pass
                embed = make_error_embed(
                    description="Audia AI AutoPlay is now **DISABLED**.",
                    is_warning=False
                )
                if interaction.response.is_done():
                    await interaction.followup.send(embed=embed, ephemeral=True)
                else:
                    await interaction.response.send_message(embed=embed, ephemeral=True)
            else:
                view = AutoPlayControlCenterView(self, interaction.user, queue)
                embed = view.build_embed()
                try:
                    if interaction.response.is_done():
                        await interaction.followup.send(embed=embed, view=view, ephemeral=True)
                    else:
                        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
                except discord.HTTPException as http_err:
                    log.warning(f"[Audia AI Control Center] HTTPException sending with custom emojis: {http_err}; retrying with unicode options")
                    view.build_components(use_unicode=True)
                    if interaction.response.is_done():
                        await interaction.followup.send(embed=embed, view=view, ephemeral=True)
                    else:
                        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
        except Exception as e:
            log.error(f"[Audia AI Command Error] {e}", exc_info=True)
            embed_err = discord.Embed(
                description=format_discord_emojis(f"### {Emojis.WARNING} Error launching Audia AI: `{e}`"),
                color=0xED4245
            )
            if interaction.response.is_done():
                await interaction.followup.send(embed=embed_err, ephemeral=True)
            else:
                await interaction.response.send_message(embed=embed_err, ephemeral=True)

    @app_commands.command(name="audia", description="Audia AI — Intelligent music assistant & continuous AutoPlay.")
    @app_commands.describe(mode="Directly toggle ON or OFF (or omit to open interactive Audia AI settings)")
    async def slash_audia(self, interaction: discord.Interaction, mode: Optional[Literal["on", "off"]] = None):
        """Audia AI intelligent music assistant."""
        return await self._handle_autoplay_interaction(interaction, mode)

    @app_commands.command(name="autoplay", description="Audia AI — Continuous song recommendation and AutoPlay.")
    @app_commands.describe(mode="Directly toggle ON or OFF (or omit to open interactive Audia AI settings)")
    async def slash_autoplay(self, interaction: discord.Interaction, mode: Optional[Literal["on", "off"]] = None):
        return await self._handle_autoplay_interaction(interaction, mode)

    @app_commands.command(name="247", description="Keep bot in voice channel 24/7.")
    @app_commands.describe(mode="Enable or disable 24/7 mode")
    async def slash_247(self, interaction: discord.Interaction, mode: Literal["on", "off"]):
        queue = self.service.get_queue(interaction.guild_id)
        queue.is_247 = (mode == "on")
        if queue.is_247:
            queue.cancel_inactivity()
        self.notify_dashboard(interaction.guild_id)
        status = "ENABLED" if queue.is_247 else "DISABLED"
        embed = make_success_embed(f"### {Emojis.SYNCINK_MUSIC} 24/7 Voice Channel Mode is now **{status}**.")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="replay", description="Replay current track from the beginning.")
    async def slash_replay(self, interaction: discord.Interaction):
        queue = self.service.get_queue(interaction.guild_id)
        if not queue.current_track or not queue.voice_client:
            await self.send_error_embed(interaction, description="Nothing is currently playing.", is_warning=True)
            return
        curr = queue.current_track
        queue.tracks.insert(0, curr)
        queue.manual_skip = True
        queue.voice_client.stop()
        self.notify_dashboard(interaction.guild_id)
        embed = make_success_embed(f"### {Emojis.PREVIOUS} Replaying: **{curr.clean_title}**")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="invite", description="Get the official bot invite link to add SyncInk Radio to your server.")
    async def slash_invite(self, interaction: discord.Interaction):
        from services.release_config import BOT_INVITE_PERMISSION_NAMES, get_bot_invite_url

        client_id = self.bot.user.id if self.bot.user else 1500567606648897819
        invite_url = get_bot_invite_url(client_id)
        perms_summary = ", ".join(BOT_INVITE_PERMISSION_NAMES)
        embed = discord.Embed(
            title=f"{Emojis.SYNCINK_MUSIC} Invite SyncInk Radio",
            description=(
                "Bring high-fidelity 24/7 radio, YouTube, Spotify, and AI AutoPlay to your server!\n\n"
                f"{Emojis.APPROVED} **Permissions Included:** {perms_summary}\n"
                f"{Emojis.CHECK_YES} **Installation Scope:** Guild Server Bot + Slash Commands\n\n"
                f"[**Click here to invite SyncInk Radio**]({invite_url})"
            ),
            color=BRAND_COLOR
        )
        view = discord.ui.View()
        btn = discord.ui.Button(
            label="Add to Discord Server",
            style=discord.ButtonStyle.link,
            url=invite_url,
            emoji=EmojiPartials.SYNCINK_MUSIC
        )
        view.add_item(btn)
        await interaction.response.send_message(embed=embed, view=view)

    async def _build_lyrics_payload_for_command(
        self,
        guild_id: int,
        author_id: int,
        query: Optional[str] = None,
    ) -> tuple[Optional[discord.Embed], Optional[LyricsPaginationView], Optional[discord.Embed]]:
        """Resolves synced/plain lyrics for the currently playing track or explicit search query."""
        from services.lyrics_service import LyricsService

        queue = self.service.get_queue(guild_id)
        is_live_track = False
        artwork_url = MAIN_LOGO_URL
        track_url = None
        title = ""
        author = ""
        duration = 0

        if query and query.strip():
            title = query.strip()
        else:
            cur = queue.current_track
            if not cur:
                return None, None, make_error_embed(
                    description="Nothing is currently playing.",
                    details="Play a song with `/play` or pass a song title: `/lyrics <song name>`.",
                    is_warning=True,
                )
            if cur.is_radio or cur.platform == "radio" or queue.active_radio_station:
                return None, None, make_error_embed(
                    description="Synchronized lyrics are not available for live 24/7 radio broadcasts.",
                    details="You can still look up any song directly with `/lyrics <song name>`.",
                    is_warning=True,
                )
            title = cur.clean_title or cur.title or ""
            author = cur.author or ""
            duration = int(cur.duration or 0)
            is_live_track = True
            artwork_url = cur.thumbnail if (cur.thumbnail and cur.thumbnail.startswith("http")) else MAIN_LOGO_URL
            track_url = cur.url

        data = await LyricsService.get_instance().get_lyrics(title, author, duration)
        if not data.get("found"):
            if data.get("instrumental"):
                return None, None, make_error_embed(
                    description=f"**{data.get('track_title') or title}** appears to be an instrumental track without vocal lyrics.",
                    is_warning=True,
                )
            return None, None, make_error_embed(
                description=f"No lyrics found for **{title}**.",
                details="Try searching with artist + title: `/lyrics Arijit Singh Kesariya`.",
                is_warning=True,
            )

        view = LyricsPaginationView(
            self,
            guild_id=guild_id,
            author_id=author_id,
            lyrics_data=data,
            artwork_url=artwork_url,
            is_live_track=is_live_track,
            target_track_url=track_url,
        )
        return view.pages[view.current_page], view, None

    @app_commands.command(name="lyrics", description="Show live synchronized lyrics for the current track or search a song.")
    @app_commands.describe(query="Optional song name or 'artist - title' (defaults to currently playing track)")
    async def slash_lyrics(self, interaction: discord.Interaction, query: Optional[str] = None):
        await interaction.response.defer()
        embed, view, err_embed = await self._build_lyrics_payload_for_command(
            guild_id=interaction.guild_id,
            author_id=interaction.user.id,
            query=query,
        )
        if err_embed is not None:
            await interaction.followup.send(embed=err_embed, ephemeral=True)
            return
        await interaction.followup.send(embed=embed, view=view)

    # ==========================================
    # PREFIX COMMANDS (?)
    # ==========================================

    @commands.command(name="play", aliases=["p"], description="Search & stream high-fidelity audio from YouTube, Spotify, etc.")
    async def cmd_play(self, ctx: commands.Context, *, query: Optional[str] = None):
        queue = self.service.get_queue(ctx.guild.id)
        if not query:
            if queue.voice_client and queue.voice_client.is_paused():
                queue.voice_client.resume()
                if queue.paused_at is not None:
                    queue.total_paused_duration += (time.time() - queue.paused_at)
                    queue.paused_at = None
                self.notify_dashboard(ctx.guild.id)
                embed = discord.Embed(description=f"### {Emojis.PLAY_BUTTON} Playback resumed.", color=BRAND_COLOR)
                await ctx.send(embed=embed, delete_after=5)
                return
            await self.send_error_embed(
                ctx,
                description="Usage: `?play <song title, artist, or music URL>`",
                details="*Example:* `?play lofi hip hop` or `?play https://...`",
                is_warning=True
            )
            return

        if not ctx.author.voice or not ctx.author.voice.channel:
            await self.send_error_embed(
                ctx,
                description="Please join a voice channel first, then try again.",
                is_warning=True
            )
            return

        # Run voice join, dedicated channel lookup, and track extraction concurrently!
        voice_task = asyncio.create_task(self.ensure_voice_ctx(ctx))
        dedicated_task = asyncio.create_task(self.get_dedicated_text_channel(ctx.guild))
        search_task = asyncio.create_task(self.service.search_and_extract(query, ctx.author, platform="auto", limit=1, defer_artwork=True))

        vc = await voice_task
        if not vc:
            for t in (search_task, dedicated_task):
                if not t.done():
                    t.cancel()
            return

        queue.voice_client = vc
        dedicated = await dedicated_task
        queue.text_channel = dedicated or ctx.channel

        try:
            tracks = await search_task
        except Exception as e:
            await self.send_error_embed(ctx, description=f"Track lookup failed: `{e}`", delay=30)
            return

        if not tracks:
            await self.send_error_embed(ctx, description=f"No tracks found for: **{query}**", is_warning=True)
            return

        try:
            await self.enqueue_and_play_ctx(ctx, tracks)
        except Exception as e:
            await self.send_error_embed(ctx, description=f"Could not begin playback: `{e}`", delay=30)

    @commands.command(name="radio", description="Tune into endless live radio stations from any country worldwide.")
    async def cmd_radio(self, ctx: commands.Context, *, country: Optional[str] = None):
        if not country:
            countries = await asyncio.to_thread(RadioService.get_instance().get_countries)
            view = CountryRadioSelectView(self, ctx.author, countries=countries)
            embed = discord.Embed(
                description=f"### {Emojis.RADIO} Worldwide Country Radio\nSelect a country below (Pg 1/{view.total_pages}) or click 🔍 to search worldwide:",
                color=BRAND_COLOR
            )
            msg = await ctx.send(embed=embed, view=view)
            if msg:
                queue = self.service.get_queue(ctx.guild.id)
                queue.radio_menu_url = msg.jump_url
                queue.radio_menu_message = msg
            return

        await self.start_country_radio_flow(ctx, country)

    @commands.command(name="lofi", description="Stream 24/7 relaxing lofi study and chill beats.")
    async def cmd_lofi(self, ctx: commands.Context):
        await self.start_radio_for_ctx(ctx, "lofi")

    @commands.command(name="search", description="Interactive 5-result music picker.")
    async def cmd_search(self, ctx: commands.Context, *, query: str):
        vc = await self.ensure_voice_ctx(ctx)
        if not vc:
            return

        queue = self.service.get_queue(ctx.guild.id)
        queue.voice_client = vc
        dedicated = await self.get_dedicated_text_channel(ctx.guild)
        queue.text_channel = dedicated or ctx.channel

        msg = await ctx.send(embed=discord.Embed(description=f"{Emojis.LOOKING} Searching results for **{query}**...", color=BRAND_COLOR))
        try:
            tracks = await self.service.search_and_extract(query, ctx.author, platform="auto", limit=10)
        except Exception as e:
            try:
                await msg.delete()
            except Exception:
                pass
            await self.send_error_embed(ctx, description=f"Search failed: `{e}`", delay=30)
            return

        try:
            await msg.delete()
        except Exception:
            pass

        if not tracks:
            await self.send_error_embed(ctx, description=f"No results found for **{query}**.", is_warning=True)
            return

        view = SearchPickerLayoutView(self, ctx.author, tracks)
        await ctx.send(view=view)

    @commands.command(name="pause", description="Pause active music playback.")
    async def cmd_pause(self, ctx: commands.Context):
        queue = self.service.get_queue(ctx.guild.id)
        if not queue.voice_client or not queue.voice_client.is_playing():
            await self.send_error_embed(ctx, description="Nothing is currently playing.", is_warning=True)
            return
        queue.voice_client.pause()
        if queue.paused_at is None:
            queue.paused_at = time.time()
        self.notify_dashboard(ctx.guild.id)
        embed = make_success_embed(f"### {Emojis.PAUSE_BUTTON} Playback paused.")
        await ctx.send(embed=embed, delete_after=5)
        if ctx.message:
            asyncio.create_task(_delayed_delete_msg(ctx.message, 5))
        if queue.now_playing_message:
            try:
                view = MusicPlayerLayoutView(self, queue)
                await queue.now_playing_message.edit(view=view)
            except Exception:
                pass

    @commands.command(name="resume", description="Resume paused music playback.")
    async def cmd_resume(self, ctx: commands.Context):
        queue = self.service.get_queue(ctx.guild.id)
        if not queue.voice_client or not queue.voice_client.is_paused():
            await self.send_error_embed(ctx, description="Playback is not paused.", is_warning=True)
            return
        queue.voice_client.resume()
        if queue.paused_at is not None:
            queue.total_paused_duration += (time.time() - queue.paused_at)
            queue.paused_at = None
        self.notify_dashboard(ctx.guild.id)
        embed = make_success_embed(f"### {Emojis.PLAY_BUTTON} Playback resumed.")
        await ctx.send(embed=embed, delete_after=5)
        if ctx.message:
            asyncio.create_task(_delayed_delete_msg(ctx.message, 5))
        if queue.now_playing_message:
            try:
                view = MusicPlayerLayoutView(self, queue)
                await queue.now_playing_message.edit(view=view)
            except Exception:
                pass

    @commands.command(name="skip", aliases=["s", "next"], description="Skip current track forward.")
    async def cmd_skip(self, ctx: commands.Context, count: int = 1):
        queue = self.service.get_queue(ctx.guild.id)
        if not queue.voice_client or not queue.current_track:
            await self.send_error_embed(ctx, description="Nothing is currently playing to skip.", is_warning=True)
            return

        is_radio = (
            queue.current_track.is_radio
            or getattr(queue.current_track, "platform", "") == "radio"
            or bool(queue.active_radio_station)
        )
        if is_radio:
            success = await self.skip_to_next_radio_station(queue, user=ctx.author)
            st_name = (
                queue.active_radio_station_info.get("name", "Next Station")
                if queue.active_radio_station_info else "Next Station"
            )
            embed = make_success_embed(f"### {Emojis.NEXT} Tuned into next radio station: **{st_name}**")
            await ctx.send(embed=embed, delete_after=5)
            if ctx.message:
                asyncio.create_task(_delayed_delete_msg(ctx.message, 5))
            return

        to_drop = max(0, count - 1)
        for _ in range(min(to_drop, len(queue.tracks))):
            queue.tracks.pop(0)
        played_sec = queue.get_playback_time()
        dur = queue.current_track.duration if queue.current_track else None
        AutoPlayService.get_instance().record_track_skip(ctx.author.id, queue.current_track, played_sec, dur)
        skipped = queue.current_track.clean_title
        queue.manual_skip = True
        queue.voice_client.stop()
        embed = make_success_embed(f"### {Emojis.NEXT} Skipped: **{skipped}**")
        await ctx.send(embed=embed, delete_after=5)
        if ctx.message:
            asyncio.create_task(_delayed_delete_msg(ctx.message, 5))

    @commands.command(name="previous", aliases=["prev"], description="Replay previous track in history.")
    async def cmd_previous(self, ctx: commands.Context):
        queue = self.service.get_queue(ctx.guild.id)
        if not queue.history:
            await self.send_error_embed(ctx, description="No history available.", is_warning=True)
            return
        prev = queue.history.pop()
        if queue.current_track:
            queue.tracks.insert(0, queue.current_track)
        queue.tracks.insert(0, prev)
        if queue.voice_client:
            queue.voice_client.stop()
        embed = make_success_embed(f"### {Emojis.PREVIOUS} Replaying previous track: **{prev.clean_title}**")
        await ctx.send(embed=embed, delete_after=5)
        if ctx.message:
            asyncio.create_task(_delayed_delete_msg(ctx.message, 5))

    @commands.command(name="stop", description="Stop music and clear the queue.")
    async def cmd_stop(self, ctx: commands.Context):
        queue = self.service.get_queue(ctx.guild.id)
        queue.tracks.clear()
        queue.active_radio_station = None
        queue.active_radio_station_info = None
        queue.active_country_stations = None
        queue.manual_skip = True
        queue.autoplay = False
        if queue.voice_client:
            queue.voice_client.stop()
        queue.current_track = None
        if queue.now_playing_message:
            try:
                await queue.now_playing_message.delete()
            except Exception:
                pass
            queue.now_playing_message = None
        self.start_inactivity_countdown(queue, delay=30, reason="stopped")
        embed = make_success_embed(f"### {Emojis.DELETE} Stopped playback and cleared the session.")
        await ctx.send(embed=embed, delete_after=10)
        if ctx.message:
            asyncio.create_task(_delayed_delete_msg(ctx.message, 10))

    @commands.command(name="leave", aliases=["dc", "disconnect"], description="Disconnect from voice channel.")
    async def cmd_leave(self, ctx: commands.Context):
        queue = self.service.get_queue(ctx.guild.id)
        if queue.voice_client and queue.voice_client.is_connected():
            if queue.now_playing_message:
                try:
                    await queue.now_playing_message.delete()
                except Exception:
                    pass
                queue.now_playing_message = None
            await queue.voice_client.disconnect(force=True)
            self.service.remove_queue(ctx.guild.id)
            embed = make_success_embed(f"### {Emojis.DELETE} Left the voice channel and cleared active session.")
            await ctx.send(embed=embed, delete_after=10)
            if ctx.message:
                asyncio.create_task(_delayed_delete_msg(ctx.message, 10))
        else:
            await self.send_error_embed(ctx, description="Not currently connected to voice.", is_warning=True)

    @commands.command(name="queue", aliases=["q"], description="Manage or display the music queue.")
    async def cmd_queue(self, ctx: commands.Context, action: str = "list"):
        queue = self.service.get_queue(ctx.guild.id)
        if action.lower() == "clear":
            count = len(queue.tracks)
            for t in queue.tracks:
                try:
                    AutoPlayService.get_instance().record_track_delete(ctx.author.id, t, reason="queue_clear")
                except Exception:
                    pass
            queue.tracks.clear()
            embed = make_success_embed(f"### {Emojis.APPROVED} Cleared **{count}** track(s) from the upcoming queue.")
            await ctx.send(embed=embed, delete_after=10)
            if ctx.message:
                asyncio.create_task(_delayed_delete_msg(ctx.message, 10))
        else:
            if queue.autoplay and not getattr(queue, "prefetched_autoplay_track", None):
                AutoPlayService.get_instance().trigger_prefetch(queue, self.service)
            await self._send_or_refresh_queue_view(
                ctx, queue, ctx.author.id, is_interaction=False, delete_after=30
            )
            if ctx.message:
                asyncio.create_task(_delayed_delete_msg(ctx.message, 30))

    @commands.command(name="remove", aliases=["rm"], description="Remove a specific track from queue by position.")
    async def cmd_remove(self, ctx: commands.Context, position: int):
        queue = self.service.get_queue(ctx.guild.id)
        if not queue.tracks:
            await ctx.send(f"### {Emojis.WARNING} The upcoming queue is currently empty.", delete_after=5)
            return
        if position < 1 or position > len(queue.tracks):
            await ctx.send(f"### {Emojis.WARNING} Invalid position. Choose a number between 1 and {len(queue.tracks)}.", delete_after=5)
            return
        removed = queue.tracks.pop(position - 1)
        try:
            AutoPlayService.get_instance().record_track_delete(ctx.author.id, removed, reason="manual_remove")
        except Exception:
            pass
        self.notify_dashboard(ctx.guild.id)
        await ctx.send(f"### {Emojis.DELETE} Removed **{removed.clean_title}** from upcoming queue.", delete_after=10)

    @commands.command(name="np", aliases=["nowplaying"], description="Display interactive now playing music card.")
    async def cmd_np(self, ctx: commands.Context):
        queue = self.service.get_queue(ctx.guild.id)
        if not queue.current_track:
            await self.send_error_embed(ctx, description="Nothing is currently playing.", is_warning=True)
            return
        view = NowPlayingLayoutView(queue)
        await ctx.send(view=view, delete_after=30)
        if ctx.message:
            asyncio.create_task(_delayed_delete_msg(ctx.message, 30))

    @commands.command(name="shuffle", description="Randomize upcoming tracks in queue.")
    async def cmd_shuffle(self, ctx: commands.Context):
        queue = self.service.get_queue(ctx.guild.id)
        if len(queue.tracks) < 2:
            await self.send_error_embed(ctx, description="Need at least 2 tracks in queue to shuffle.", is_warning=True)
            return
        random.shuffle(queue.tracks)
        self.notify_dashboard(ctx.guild.id)
        embed = make_success_embed(f"### {Emojis.SHUFFLE} Randomized **{len(queue.tracks)}** upcoming tracks!")
        await ctx.send(embed=embed, delete_after=5)
        if ctx.message:
            asyncio.create_task(_delayed_delete_msg(ctx.message, 5))

    @commands.command(name="loop", aliases=["repeat"], description="Toggle loop mode (off/track/queue).")
    async def cmd_loop(self, ctx: commands.Context, mode: Optional[str] = None):
        queue = self.service.get_queue(ctx.guild.id)
        if not mode:
            if queue.repeat_mode == "off":
                queue.repeat_mode = "track"
            elif queue.repeat_mode == "track":
                queue.repeat_mode = "queue"
            else:
                queue.repeat_mode = "off"
        else:
            m = mode.lower().strip()
            queue.repeat_mode = m if m in ("off", "track", "queue") else "track"
        self.notify_dashboard(ctx.guild.id)
        embed = make_success_embed(f"### {Emojis.REPEAT} Repeat mode set to: **{queue.repeat_mode.upper()}**")
        await ctx.send(embed=embed, delete_after=5)
        if ctx.message:
            asyncio.create_task(_delayed_delete_msg(ctx.message, 5))

    @commands.command(name="volume", aliases=["vol"], description="View or set audio gain volume (1% to 200%).")
    async def cmd_volume(self, ctx: commands.Context, percent: Optional[int] = None):
        queue = self.service.get_queue(ctx.guild.id)
        if percent is None:
            embed = make_success_embed(f"### {Emojis.VOLUME} Current playback volume: **{queue.volume}%**")
            await ctx.send(embed=embed, delete_after=10)
            if ctx.message:
                asyncio.create_task(_delayed_delete_msg(ctx.message, 10))
            return
        val = max(1, min(200, percent))
        queue.volume = val
        vc = ctx.guild.voice_client or queue.voice_client
        if vc:
            queue.voice_client = vc
            curr = vc.source
            while curr:
                if hasattr(curr, "volume"):
                    try:
                        curr.volume = val / 100.0
                    except Exception:
                        pass
                curr = getattr(curr, "original", None) or getattr(curr, "_source", None) or getattr(curr, "source", None)
        self.notify_dashboard(ctx.guild.id)
        embed = make_success_embed(f"### {Emojis.VOLUME} Volume adjusted to **{val}%**.")
        await ctx.send(embed=embed, delete_after=10)
        if ctx.message:
            asyncio.create_task(_delayed_delete_msg(ctx.message, 10))

    @commands.command(name="audia", aliases=["autoplay"], description="Audia AI — Intelligent music assistant & continuous AutoPlay.")
    async def cmd_autoplay(self, ctx: commands.Context, mode: Optional[str] = None):
        queue = self.service.get_queue(ctx.guild.id)
        if mode:
            m = mode.lower().strip()
            if m in ("on", "true", "enable", "1"):
                queue.autoplay = True
                AutoPlayService.get_instance().trigger_prefetch(queue, self.service)
                embed = make_success_embed(f"### {Emojis.AUDIA_AI} Audia AI AutoPlay is now **ENABLED**.")
                await ctx.send(embed=embed, delete_after=5)
            elif m in ("off", "false", "disable", "0"):
                queue.autoplay = False
                queue.prefetched_autoplay_track = None
                queue.prefetched_autoplay_meta = None
                embed = make_error_embed(description="Audia AI AutoPlay is now **DISABLED**.", is_warning=False)
                await ctx.send(embed=embed, delete_after=5)
            else:
                queue.autoplay = not queue.autoplay
                if queue.autoplay:
                    AutoPlayService.get_instance().trigger_prefetch(queue, self.service)
                else:
                    queue.prefetched_autoplay_track = None
                    queue.prefetched_autoplay_meta = None
                status = "ENABLED" if queue.autoplay else "DISABLED"
                embed = make_success_embed(f"### {Emojis.AUDIA_AI} Audia AI AutoPlay is now **{status}**.")
                await ctx.send(embed=embed, delete_after=5)
            if ctx.message:
                asyncio.create_task(_delayed_delete_msg(ctx.message, 5))
        else:
            view = AutoPlayControlCenterView(self, ctx.author, queue)
            embed = view.build_embed()
            await ctx.send(embed=embed, view=view)

    @commands.command(name="247", aliases=["alwayson"], description="Keep bot in voice channel 24/7.")
    async def cmd_247(self, ctx: commands.Context, mode: Optional[str] = None):
        queue = self.service.get_queue(ctx.guild.id)
        if mode:
            m = mode.lower().strip()
            queue.is_247 = (m in ("on", "true", "enable", "1"))
        else:
            queue.is_247 = not queue.is_247
        if queue.is_247:
            queue.cancel_inactivity()
        status = "ENABLED" if queue.is_247 else "DISABLED"
        embed = make_success_embed(f"### {Emojis.SYNCINK_MUSIC} 24/7 Voice Channel Mode is now **{status}**.")
        await ctx.send(embed=embed, delete_after=5)
        if ctx.message:
            asyncio.create_task(_delayed_delete_msg(ctx.message, 5))

    @commands.command(name="replay", description="Replay current track from the beginning.")
    async def cmd_replay(self, ctx: commands.Context):
        queue = self.service.get_queue(ctx.guild.id)
        if not queue.current_track or not queue.voice_client:
            await self.send_error_embed(ctx, description="Nothing is currently playing.", is_warning=True)
            return
        curr = queue.current_track
        queue.tracks.insert(0, curr)
        queue.manual_skip = True
        queue.voice_client.stop()
        self.notify_dashboard(ctx.guild.id)
        embed = make_success_embed(f"### {Emojis.PREVIOUS} Replaying: **{curr.clean_title}**")
        await ctx.send(embed=embed, delete_after=5)
        if ctx.message:
            asyncio.create_task(_delayed_delete_msg(ctx.message, 5))

    @commands.command(name="invite", description="Get the official bot invite link to add SyncInk Radio to any server.")
    async def cmd_invite(self, ctx: commands.Context):
        from services.release_config import BOT_INVITE_PERMISSION_NAMES, get_bot_invite_url

        client_id = self.bot.user.id if self.bot.user else 1500567606648897819
        invite_url = get_bot_invite_url(client_id)
        perms_summary = ", ".join(BOT_INVITE_PERMISSION_NAMES)
        embed = discord.Embed(
            title=f"{Emojis.SYNCINK_MUSIC} Invite SyncInk Radio",
            description=(
                "Bring high-fidelity 24/7 radio, YouTube, Spotify, and AI AutoPlay to your server!\n\n"
                f"{Emojis.APPROVED} **Permissions Included:** {perms_summary}\n"
                f"[**Click here to invite SyncInk Radio**]({invite_url})"
            ),
            color=BRAND_COLOR
        )
        view = discord.ui.View()
        btn = discord.ui.Button(
            label="Add to Discord Server",
            style=discord.ButtonStyle.link,
            url=invite_url,
            emoji=EmojiPartials.SYNCINK_MUSIC
        )
        view.add_item(btn)
        await ctx.send(embed=embed, view=view)

    async def _has_dj_permission(
        self,
        guild: Optional[discord.Guild],
        member: Any,
        queue: Optional[GuildMusicQueue] = None,
    ) -> tuple[bool, Optional[int]]:
        """Enforces configured server DJ role for audio filters if one exists."""
        if not guild:
            return True, None
        try:
            from services.settings_service import SettingsService
            settings = await SettingsService.get_guild_settings(guild.id)
            dj_role_id = settings.get("dj_role_id")
        except Exception:
            dj_role_id = None

        if not dj_role_id:
            return True, None
        try:
            dj_role_id = int(dj_role_id)
        except (TypeError, ValueError):
            return True, None

        if not guild.get_role(dj_role_id):
            return True, None

        if member and getattr(member, "id", None) == getattr(guild, "owner_id", None):
            return True, None

        perms = getattr(member, "guild_permissions", None)
        if perms and (getattr(perms, "administrator", False) or getattr(perms, "manage_guild", False)):
            return True, None

        roles = getattr(member, "roles", None) or []
        if any(getattr(r, "id", None) == dj_role_id for r in roles):
            return True, None

        # Allow lone listener in VC to tweak their own playback freely
        vc = getattr(queue, "voice_client", None) if queue else getattr(guild, "voice_client", None)
        ch = getattr(vc, "channel", None) if vc else None
        if ch and hasattr(ch, "members"):
            humans = [m for m in ch.members if not getattr(m, "bot", False)]
            if len(humans) == 1 and getattr(humans[0], "id", None) == getattr(member, "id", None):
                return True, None

        return False, dj_role_id

    async def _has_panel_access(
        self,
        guild: Optional[discord.Guild],
        member: Any,
        opener_id: int,
        queue: Optional[GuildMusicQueue] = None,
    ) -> bool:
        """Allows only the member who opened the filter panel, or a guild DJ / admin / owner."""
        if member and getattr(member, "id", None) == opener_id:
            return True
        if not guild or not member:
            return False
        if getattr(member, "id", None) == getattr(guild, "owner_id", None):
            return True
        perms = getattr(member, "guild_permissions", None)
        if perms and (getattr(perms, "administrator", False) or getattr(perms, "manage_guild", False)):
            return True
        try:
            from services.settings_service import SettingsService
            settings = await SettingsService.get_guild_settings(guild.id)
            dj_role_id = settings.get("dj_role_id")
            if dj_role_id:
                dj_id_int = int(dj_role_id)
                roles = getattr(member, "roles", None) or []
                if any(getattr(r, "id", None) == dj_id_int for r in roles):
                    return True
        except Exception:
            pass
        return False

    async def apply_filter_for_guild(
        self,
        guild_id: int,
        filter_id: str,
        custom_params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Applies an audio filter preset (or clean 'off' / 'custom') for a server,
        preserving queue and speed-scaled song position across switches with minimal gap.
        """
        queue = self.service.get_queue(guild_id)
        current = queue.current_track
        is_live = bool(current and (getattr(current, "is_radio", False) or getattr(current, "is_live", False)))

        # Capture exact song timeline position BEFORE updating active_speed (Condition 3)
        song_pos = 0.0
        if current and not is_live:
            song_pos = max(0.0, float(queue.get_playback_time_exact()))
            if getattr(current, "duration", None) and current.duration > 2:
                song_pos = min(float(current.duration) - 1.0, song_pos)

        fid, norm_params = await FilterService.set_guild_filter(guild_id, filter_id, custom_params)
        queue.active_filter_id = fid
        queue.active_filter_params = norm_params
        queue.filter_loaded = True

        _, eff_speed, meta = build_filter_graph(fid, norm_params, is_live_radio=is_live)
        queue.active_speed = eff_speed

        vc = queue.voice_client
        switched_live = False
        if current and vc and vc.is_connected() and (vc.is_playing() or vc.is_paused()):
            was_paused = vc.is_paused()
            switched_live = await self.play_track(
                queue,
                current,
                start_position=0.0 if is_live else song_pos,
                skip_history_log=True,
            )
            if switched_live and was_paused and queue.voice_client and queue.voice_client.is_playing():
                try:
                    queue.voice_client.pause()
                    queue.paused_at = time.time()
                except Exception:
                    pass
            if switched_live and queue.now_playing_message:
                try:
                    await queue.now_playing_message.edit(view=MusicPlayerLayoutView(self, queue))
                except Exception:
                    pass

        self.notify_dashboard(guild_id)
        return {
            "filter_id": fid,
            "name": meta["name"],
            "speed": eff_speed,
            "position": song_pos,
            "switched_live": switched_live,
            "headphones_recommended": bool(meta.get("headphones_recommended")),
            "speed_disabled_for_live": bool(meta.get("speed_disabled_for_live")),
        }

    def _build_filter_status_view(
        self,
        guild_id: int,
        res: Dict[str, Any],
        preset_label: Optional[str] = None,
    ) -> FilterStatusLayoutView:
        return FilterStatusLayoutView(self, guild_id, res, preset_label=preset_label)

    @app_commands.command(name="filter", description="Open the interactive audio filter control panel, or pick a preset/off/custom.")
    @app_commands.describe(preset="Optional preset, Off, Custom, or saved preset (leave empty for panel)")
    async def slash_filter(self, interaction: discord.Interaction, preset: Optional[str] = None):
        queue = self.service.get_queue(interaction.guild_id)
        allowed, dj_role_id = await self._has_dj_permission(interaction.guild, interaction.user, queue)
        if not allowed:
            await interaction.response.send_message(
                embed=make_error_embed(
                    description=f"This server requires the <@&{dj_role_id}> DJ role (or Server Manager permissions / solo listener) to change filters.",
                    is_warning=True,
                ),
                ephemeral=True,
            )
            return

        if not getattr(queue, "filter_loaded", False):
            fid_db, fparams_db = await FilterService.get_guild_filter(interaction.guild_id)
            queue.active_filter_id = fid_db
            queue.active_filter_params = fparams_db
            queue.filter_loaded = True

        saved = await FilterService.list_user_presets(interaction.user.id)
        if not preset:
            view = FilterMenuView(self, interaction.guild_id, interaction.user.id, queue.active_filter_id, saved)
            await interaction.response.send_message(view=view)
            try:
                view.message = await interaction.original_response()
            except Exception:
                pass
            return

        raw_p = preset.strip()
        if raw_p.lower() == "custom":
            cur_params = queue.active_filter_params if queue.active_filter_id == "custom" else {}
            cview = CustomFilterView(self, interaction.guild_id, interaction.user.id, params=cur_params, saved_presets=saved)
            await interaction.response.send_message(view=cview)
            try:
                cview.message = await interaction.original_response()
            except Exception:
                pass
            return

        await interaction.response.defer(ephemeral=True)
        if raw_p.lower().startswith("user:"):
            uname = raw_p[5:].strip()
            usaved = await FilterService.get_user_preset(interaction.user.id, uname)
            if not usaved:
                await interaction.followup.send(
                    embed=make_error_embed(description=f"Saved preset `{uname}` not found.", is_warning=True),
                    ephemeral=True,
                )
                return
            res = await self.apply_filter_for_guild(interaction.guild_id, "custom", usaved["params"])
            await interaction.followup.send(
                view=self._build_filter_status_view(interaction.guild_id, res, preset_label=usaved["preset_name"]),
                ephemeral=True,
            )
            return

        resolved_id = resolve_preset_id(raw_p)
        if not resolved_id or resolved_id == "custom":
            usaved = await FilterService.get_user_preset(interaction.user.id, raw_p)
            if usaved:
                res = await self.apply_filter_for_guild(interaction.guild_id, "custom", usaved["params"])
                await interaction.followup.send(
                    view=self._build_filter_status_view(interaction.guild_id, res, preset_label=usaved["preset_name"]),
                    ephemeral=True,
                )
                return
            await interaction.followup.send(
                embed=make_error_embed(
                    description=f"Unknown filter `{preset}`.",
                    details="Run `/filter` with no options to open the control panel.",
                    is_warning=True,
                ),
                ephemeral=True,
            )
            return

        res = await self.apply_filter_for_guild(interaction.guild_id, resolved_id, None)
        await interaction.followup.send(view=self._build_filter_status_view(interaction.guild_id, res), ephemeral=True)

    @slash_filter.autocomplete("preset")
    async def filter_preset_autocomplete(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        q = (current or "").strip().lower()
        choices: list[app_commands.Choice[str]] = []
        for fid, p in FILTER_PRESETS.items():
            label = get_preset_display_name(fid, include_headphone_tag=True)
            if not q or q in label.lower() or q in fid or any(q in a for a in p.aliases):
                choices.append(app_commands.Choice(name=label[:100], value=fid))
        if not q or "custom" in q or "eq" in q:
            choices.append(app_commands.Choice(name="Custom Studio (- / + interactive controls)", value="custom"))
        try:
            saved = await FilterService.list_user_presets(interaction.user.id)
            for sp in saved:
                pname = sp["preset_name"]
                if not q or q in pname.lower():
                    choices.append(app_commands.Choice(name=f"[Saved] {pname}"[:100], value=f"user:{pname}"[:100]))
        except Exception:
            pass
        return choices[:25]

    @commands.command(name="filter", aliases=["filters", "eq"], description="Open audio filter control panel or apply preset/off/custom.")
    async def cmd_filter(self, ctx: commands.Context, *, arg: Optional[str] = None):
        queue = self.service.get_queue(ctx.guild.id)
        allowed, dj_role_id = await self._has_dj_permission(ctx.guild, ctx.author, queue)
        if not allowed:
            await ctx.send(
                embed=make_error_embed(description=f"DJ role <@&{dj_role_id}> required to change audio filters.", is_warning=True),
                delete_after=15,
            )
            return

        if not getattr(queue, "filter_loaded", False):
            fid_db, fparams_db = await FilterService.get_guild_filter(ctx.guild.id)
            queue.active_filter_id = fid_db
            queue.active_filter_params = fparams_db
            queue.filter_loaded = True

        saved = await FilterService.list_user_presets(ctx.author.id)
        if not arg or not arg.strip():
            view = FilterMenuView(self, ctx.guild.id, ctx.author.id, queue.active_filter_id, saved)
            view.message = await ctx.send(view=view)
            return

        raw = arg.strip()
        if raw.lower() == "custom":
            cur_params = queue.active_filter_params if queue.active_filter_id == "custom" else {}
            cview = CustomFilterView(self, ctx.guild.id, ctx.author.id, params=cur_params, saved_presets=saved)
            cview.message = await ctx.send(view=cview)
            return

        if raw.lower().startswith("custom "):
            rest = raw[7:].strip()
            parsed = {}
            for tok in rest.split():
                if "=" in tok:
                    k, v = tok.split("=", 1)
                    k_low = k.strip().lower()
                    if k_low in CUSTOM_FILTER_LIMITS:
                        try:
                            parsed[k_low] = float(v.strip())
                        except ValueError:
                            pass
            if not parsed:
                cview = CustomFilterView(
                    self,
                    ctx.guild.id,
                    ctx.author.id,
                    params=queue.active_filter_params if queue.active_filter_id == "custom" else {},
                    saved_presets=saved,
                )
                cview.message = await ctx.send(view=cview)
                return
            res = await self.apply_filter_for_guild(ctx.guild.id, "custom", normalize_custom_params(parsed))
            await ctx.send(view=self._build_filter_status_view(ctx.guild.id, res), delete_after=20)
            return

        resolved_id = resolve_preset_id(raw)
        if resolved_id and resolved_id != "custom":
            res = await self.apply_filter_for_guild(ctx.guild.id, resolved_id, None)
            await ctx.send(view=self._build_filter_status_view(ctx.guild.id, res), delete_after=20)
            return

        usaved = await FilterService.get_user_preset(ctx.author.id, raw)
        if usaved:
            res = await self.apply_filter_for_guild(ctx.guild.id, "custom", usaved["params"])
            await ctx.send(view=self._build_filter_status_view(ctx.guild.id, res, preset_label=usaved["preset_name"]), delete_after=20)
            return

        await ctx.send(
            embed=make_error_embed(description=f"Unknown filter `{raw}`. Run `?filter` to open the control panel.", is_warning=True),
            delete_after=15,
        )

    @commands.command(name="lyrics", aliases=["ly", "lyric"], description="Show synchronized or full lyrics for the active track or a query.")
    async def cmd_lyrics(self, ctx: commands.Context, *, query: Optional[str] = None):
        embed, view, err_embed = await self._build_lyrics_payload_for_command(
            guild_id=ctx.guild.id,
            author_id=ctx.author.id,
            query=query,
        )
        if err_embed is not None:
            await ctx.send(embed=err_embed, delete_after=15)
            return
        await ctx.send(embed=embed, view=view)

async def setup(bot: commands.Bot):
    await bot.add_cog(Music(bot))
    log.info("[SyncInk Support] Music & Radio Cog successfully loaded.")
