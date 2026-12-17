import os
import secrets
import aiohttp
from datetime import datetime, timedelta, timezone
from typing import Optional, Dict, Any, List
from database import db
from utils.logger import log

DISCORD_API_BASE = "https://discord.com/api/v10"

class DashboardAuthManager:
    _instance: Optional['DashboardAuthManager'] = None

    def __init__(self):
        self.client_id = os.getenv("DISCORD_CLIENT_ID") or os.getenv("CLIENT_ID") or "1500567606648897819"
        self.client_secret = os.getenv("DISCORD_CLIENT_SECRET") or os.getenv("CLIENT_SECRET") or ""
        self.redirect_uri = os.getenv("DISCORD_REDIRECT_URI") or "https://syncink.site/dashboard/radio/api/auth/discord/callback"

    @classmethod
    def get_instance(cls) -> 'DashboardAuthManager':
        if cls._instance is None:
            cls._instance = DashboardAuthManager()
        return cls._instance

    def get_login_url(self, state: Optional[str] = None, redirect_uri: Optional[str] = None) -> str:
        if not state:
            state = secrets.token_urlsafe(24)
        scopes = "identify guilds"
        r_uri = redirect_uri or self.redirect_uri
        return (
            f"https://discord.com/oauth2/authorize?client_id={self.client_id}"
            f"&response_type=code&redirect_uri={aiohttp.helpers.quote(r_uri, safe='')}"
            f"&scope={aiohttp.helpers.quote(scopes, safe='')}&state={state}&prompt=consent"
        )

    async def exchange_code(self, code: str, redirect_uri: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Exchanges authorization code for access and refresh tokens."""
        data = {
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri or self.redirect_uri,
        }
        headers = {"Content-Type": "application/x-www-form-urlencoded"}

        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(f"{DISCORD_API_BASE}/oauth2/token", data=data, headers=headers) as resp:
                    if resp.status == 200:
                        return await resp.json()
                    err = await resp.text()
                    log.warning(f"[Dashboard Auth] Token exchange failed: {resp.status} - {err[:120]}")
                    return None
        except Exception as e:
            log.error(f"[Dashboard Auth] Token exchange exception: {e}")
            return None

    async def fetch_user(self, access_token: str) -> Optional[Dict[str, Any]]:
        """Fetches the Discord @me user profile."""
        headers = {"Authorization": f"Bearer {access_token}"}
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(f"{DISCORD_API_BASE}/users/@me", headers=headers) as resp:
                    if resp.status == 200:
                        return await resp.json()
                    return None
        except Exception as e:
            log.error(f"[Dashboard Auth] Fetch user error: {e}")
            return None

    async def fetch_user_guilds(self, access_token: str) -> List[Dict[str, Any]]:
        """Fetches all guilds the user is a member of."""
        headers = {"Authorization": f"Bearer {access_token}"}
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(f"{DISCORD_API_BASE}/users/@me/guilds", headers=headers) as resp:
                    if resp.status == 200:
                        return await resp.json()
                    return []
        except Exception as e:
            log.error(f"[Dashboard Auth] Fetch guilds error: {e}")
            return []

    async def create_session(self, user_data: Dict[str, Any], token_data: Dict[str, Any]) -> str:
        """Stores a new authenticated session in database."""
        session_id = secrets.token_hex(32)
        user_id = int(user_data["id"])
        username = user_data.get("username", "Listener")
        discriminator = user_data.get("discriminator", "0")
        avatar = user_data.get("avatar")
        access_token = token_data.get("access_token", "")
        refresh_token = token_data.get("refresh_token", "")
        try:
            expires_in = min(int(token_data.get("expires_in", 604800) or 604800), 7 * 86400)
        except (TypeError, ValueError):
            expires_in = 7 * 86400
        expires_in = max(60, expires_in)
        expires_at = datetime.utcnow() + timedelta(seconds=expires_in)

        query = """
            INSERT INTO user_sessions (session_id, discord_user_id, username, discriminator, avatar, access_token, refresh_token, expires_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
        """
        try:
            await db.execute(query, session_id, user_id, username, discriminator, avatar, access_token, refresh_token, expires_at)
        except Exception as e:
            log.error(f"[Dashboard Auth] Error saving user session: {e}")

        return session_id

    async def get_session(self, session_id: str) -> Optional[Dict[str, Any]]:
        """Retrieves and validates an active user session."""
        if not session_id:
            return None
        query = "SELECT * FROM user_sessions WHERE session_id = $1"
        row = await db.fetchrow(query, session_id)
        if not row:
            return None

        # Check expiration
        expires_at = row.get("expires_at")
        if isinstance(expires_at, str):
            try:
                expires_at = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
            except Exception:
                expires_at = None

        if expires_at is not None and getattr(expires_at, "tzinfo", None) is not None:
            expires_at = expires_at.astimezone(timezone.utc).replace(tzinfo=None)

        if expires_at and expires_at < datetime.utcnow():
            await self.destroy_session(session_id)
            return None

        return dict(row)

    async def cleanup_expired_sessions(self) -> int:
        """Deletes expired sessions from storage."""
        try:
            res = await db.execute("DELETE FROM user_sessions WHERE expires_at < CURRENT_TIMESTAMP")
            return int(res.split()[-1]) if isinstance(res, str) and res.split() and res.split()[-1].isdigit() else 0
        except Exception:
            return 0

    async def destroy_session(self, session_id: str):
        """Removes a session from database."""
        if session_id:
            await db.execute("DELETE FROM user_sessions WHERE session_id = $1", session_id)

    @staticmethod
    def is_system_admin(user_id: int, bot: Any = None) -> bool:
        """Determines if a user has global SyncInk System Administrator permissions."""
        if not user_id or user_id == 999888777:
            return False
        owner_id_env = os.getenv("BOT_OWNER_ID")
        if owner_id_env:
            try:
                for oid in owner_id_env.split(","):
                    if oid.strip() and int(oid.strip()) == user_id:
                        return True
            except ValueError:
                pass

        admin_ids_env = os.getenv("ADMIN_USER_IDS")
        if admin_ids_env:
            try:
                for aid in admin_ids_env.split(","):
                    if aid.strip() and int(aid.strip()) == user_id:
                        return True
            except ValueError:
                pass

        if bot and hasattr(bot, "owner_id") and bot.owner_id == user_id:
            return True
        if bot and hasattr(bot, "owner_ids") and bot.owner_ids and user_id in bot.owner_ids:
            return True
        return False

    @staticmethod
    def can_manage_guild(user_id: int, guild: Any) -> bool:
        """Server-side check verifying if user has management permissions on a guild."""
        if not user_id or user_id == 999888777:
            return False
        if not guild:
            return False
        if guild.owner_id == user_id:
            return True
        member = guild.get_member(user_id)
        if member:
            if member.guild_permissions.administrator:
                return True
            if member.guild_permissions.manage_guild:
                return True
        return False
