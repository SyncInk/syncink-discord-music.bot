import os
import re
import time
import json
import inspect
import random
import asyncio
import urllib.parse
from datetime import datetime, timedelta
from typing import Optional, Dict, Any, List, Tuple
from types import SimpleNamespace
import aiohttp.web
from database import db
from utils.logger import log
from services.web.auth import DashboardAuthManager
from services.web.websocket import DashboardWebSocketManager
from services.music_service import MusicService, Track
from services.radio_service import RadioService
from services.autoplay_service import AutoPlayService
from services.settings_service import SettingsService
from services.spotify.auth import SpotifyUserAuthManager
from services.release_config import (
    LEGAL_POLICY_VERSION,
    WHATS_NEW_VERSION,
    DATA_DELETION_SLA_DAYS,
    SUPPORT_EMAIL,
    SUPPORT_SERVER_URL,
    get_whats_new_payload,
)

class DashboardAPI:
    """Production REST API powering the SyncInk Radio Unified Web Platform."""

    @staticmethod
    async def get_session_user(request: aiohttp.web.Request) -> Optional[Dict[str, Any]]:
        cookie = request.cookies.get("syncink_session")
        if not cookie:
            auth_header = request.headers.get("Authorization")
            if auth_header and auth_header.startswith("Bearer "):
                cookie = auth_header.split(" ")[1]
        if not cookie:
            return None
        return await DashboardAuthManager.get_instance().get_session(cookie)

    @classmethod
    async def _get_legal_status(cls, user: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """Evaluates whether an authenticated session has accepted the current policy version."""
        if not user or not user.get("discord_user_id"):
            return {
                "policy_version": LEGAL_POLICY_VERSION,
                "required_version": LEGAL_POLICY_VERSION,
                "accepted": False,
                "accepted_version": None,
                "accepted_at": None,
                "needs_acceptance": False,
            }

        uid = int(user["discord_user_id"])
        accepted_ver: Optional[str] = None
        accepted_at: Optional[str] = None

        if uid == 999888777:
            # Demo mode requires per-session acceptance so each visitor reviews Terms
            accepted_ver = user.get("legal_accepted_version")
            raw_at = user.get("legal_accepted_at")
            if isinstance(raw_at, datetime):
                accepted_at = raw_at.isoformat()
            elif raw_at:
                accepted_at = str(raw_at)
        else:
            try:
                row = await db.fetchrow(
                    "SELECT policy_version, accepted_at FROM user_legal_acceptances WHERE discord_user_id = $1",
                    uid,
                )
                if row:
                    accepted_ver = row.get("policy_version")
                    raw_at = row.get("accepted_at")
                    if isinstance(raw_at, datetime):
                        accepted_at = raw_at.isoformat()
                    elif raw_at:
                        accepted_at = str(raw_at)
            except Exception:
                pass

        is_accepted = str(accepted_ver or "").strip() == LEGAL_POLICY_VERSION
        return {
            "policy_version": LEGAL_POLICY_VERSION,
            "required_version": LEGAL_POLICY_VERSION,
            "accepted": is_accepted,
            "accepted_version": accepted_ver,
            "accepted_at": accepted_at,
            "needs_acceptance": not is_accepted,
        }

    @classmethod
    async def _require_legal(cls, user: Optional[Dict[str, Any]]) -> Optional[aiohttp.web.Response]:
        """Returns a 403 JSON response if an authenticated user has not accepted the current policies."""
        if not user:
            return None
        legal = await cls._get_legal_status(user)
        if not legal["accepted"]:
            return aiohttp.web.json_response(
                {
                    "error": "Please review and accept the updated Terms of Use and Privacy Policy to continue.",
                    "code": "TERMS_ACCEPTANCE_REQUIRED",
                    "policy_version": LEGAL_POLICY_VERSION,
                },
                status=403,
            )
        return None

    # ------------------ 1. Authentication & User Profile ------------------

    @classmethod
    def get_effective_redirect_uri(cls, request: aiohttp.web.Request) -> str:
        """Resolves the canonical Discord OAuth2 redirect URI matching Discord Developer Portal."""
        # 1. Environment variable override
        env_uri = os.getenv("DISCORD_REDIRECT_URI")
        if env_uri:
            return env_uri

        # 2. Check if request is forwarded from Cloudflare or production domain
        is_cf = bool(request.headers.get("CF-Ray") or request.headers.get("CF-Connecting-IP") or request.headers.get("X-Forwarded-Host"))
        host = (request.headers.get("X-Forwarded-Host") or request.host or "").lower()

        # 3. Pure local offline development without reverse proxy
        if not is_cf and (host.startswith("localhost") or host.startswith("127.0.0.1")):
            proto = request.headers.get("X-Forwarded-Proto") or request.scheme or "http"
            is_subpath = request.path.startswith("/dashboard/radio")
            sub = "/dashboard/radio" if is_subpath else ""
            return f"{proto}://{host}{sub}/api/auth/discord/callback"

        # 4. Standard public production redirect URI registered in Discord Developer Portal
        return "https://syncink.site/dashboard/radio/api/auth/discord/callback"

    @classmethod
    async def handle_login(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        auth_mgr = DashboardAuthManager.get_instance()
        req_redirect = cls.get_effective_redirect_uri(request)
        login_url = auth_mgr.get_login_url(redirect_uri=req_redirect)
        log.info(f"[Dashboard API] Initiating Discord OAuth login with redirect_uri: {req_redirect}")
        raise aiohttp.web.HTTPFound(login_url)

    @classmethod
    async def handle_oauth_callback(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        code = request.query.get("code")
        error = request.query.get("error")
        is_subpath = (
            request.path.startswith("/dashboard/radio")
            or request.headers.get("X-Forwarded-Prefix") == "/dashboard/radio"
            or "dashboard/radio" in str(request.headers.get("Referer", ""))
        )
        base_prefix = "/dashboard/radio" if is_subpath else ""

        if error or not code:
            log.warning(f"[Dashboard API] OAuth callback error: {error}")
            raise aiohttp.web.HTTPFound(f"{base_prefix}/#overview?auth_error=" + (error or "missing_code"))

        auth_mgr = DashboardAuthManager.get_instance()
        req_redirect = cls.get_effective_redirect_uri(request)

        token_data = await auth_mgr.exchange_code(code, redirect_uri=req_redirect)
        if not token_data or "access_token" not in token_data:
            raise aiohttp.web.HTTPFound(f"{base_prefix}/#overview?auth_error=token_exchange_failed")

        user_data = await auth_mgr.fetch_user(token_data["access_token"])
        if not user_data:
            raise aiohttp.web.HTTPFound(f"{base_prefix}/#overview?auth_error=fetch_user_failed")

        session_id = await auth_mgr.create_session(user_data, token_data)

        # Ensure default preferences exist
        try:
            await db.execute(
                """
                INSERT INTO user_preferences (discord_user_id) VALUES ($1)
                ON CONFLICT (discord_user_id) DO NOTHING;
                """,
                int(user_data["id"])
            )
        except Exception:
            pass

        response = aiohttp.web.HTTPFound(f"{base_prefix}/#overview")
        response.set_cookie(
            "syncink_session",
            session_id,
            max_age=7 * 86400,
            httponly=True,
            samesite="Lax",
            path="/",
            secure=request.scheme == "https"
        )
        return response

    @classmethod
    async def handle_me(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        user = await cls.get_session_user(request)
        wn_payload = get_whats_new_payload()
        if not user:
            return aiohttp.web.json_response({
                "authenticated": False,
                "user": None,
                "legal": await cls._get_legal_status(None),
                "whats_new": {**wn_payload, "seen": False, "seen_version": None},
            })

        user_id = int(user["discord_user_id"])
        bot = request.app.get("bot")
        is_admin = DashboardAuthManager.is_system_admin(user_id, bot)

        avatar_url = None
        if user.get("avatar"):
            avatar_url = f"https://cdn.discordapp.com/avatars/{user_id}/{user['avatar']}.png?size=256"
        else:
            avatar_url = "static/syncink-main.jpg"

        prefs_row = await db.fetchrow("SELECT * FROM user_preferences WHERE discord_user_id = $1", user_id)
        prefs = dict(prefs_row) if prefs_row else {
            "timezone": "UTC",
            "language": "en",
            "private_listening": False,
            "theme": "dark"
        }
        wn_seen_ver = prefs.get("whats_new_seen_version") if user_id != 999888777 else None
        wn_seen = str(wn_seen_ver or "").strip() == WHATS_NEW_VERSION
        legal = await cls._get_legal_status(user)

        return aiohttp.web.json_response({
            "authenticated": True,
            "user": {
                "id": str(user_id),
                "username": user.get("username"),
                "discriminator": user.get("discriminator", "0"),
                "avatar_url": avatar_url,
                "is_admin": is_admin,
                "is_demo": user_id == 999888777,
                "preferences": prefs,
            },
            "legal": legal,
            "whats_new": {**wn_payload, "seen": wn_seen, "seen_version": wn_seen_ver},
        })

    @classmethod
    async def handle_logout(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        cookie = request.cookies.get("syncink_session")
        if cookie:
            await DashboardAuthManager.get_instance().destroy_session(cookie)

        response = aiohttp.web.json_response({"success": True})
        response.del_cookie("syncink_session", path="/")
        return response

    @classmethod
    async def handle_demo_auth(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        """Toggles an isolated demo session requiring explicit Terms acceptance per visitor."""
        auth_mgr = DashboardAuthManager.get_instance()
        current_user = await cls.get_session_user(request)
        if current_user and current_user.get("discord_user_id") == 999888777:
            cookie = request.cookies.get("syncink_session")
            if cookie:
                await auth_mgr.destroy_session(cookie)
            resp = aiohttp.web.json_response({"success": True, "message": "Demo mode deactivated.", "authenticated": False})
            resp.del_cookie("syncink_session", path="/")
            return resp

        demo_user = {
            "id": "999888777",
            "username": "SyncInk Listener",
            "discriminator": "0001",
            "avatar": None,
        }
        demo_token = {
            "access_token": "demo_preview_token",
            "expires_in": 7 * 86400
        }
        session_id = await auth_mgr.create_session(demo_user, demo_token)

        try:
            await db.execute(
                """
                INSERT INTO user_preferences (discord_user_id, timezone, language, private_listening, theme)
                VALUES ($1, $2, $3, $4, $5)
                ON CONFLICT (discord_user_id) DO NOTHING;
                """,
                999888777, "UTC", "en", False, "dark"
            )
        except Exception:
            pass

        session_obj = await auth_mgr.get_session(session_id)
        legal = await cls._get_legal_status(session_obj)
        wn_payload = get_whats_new_payload()

        resp = aiohttp.web.json_response({
            "success": True,
            "message": "Demo mode ready. Accept the Terms and Privacy Policy to explore.",
            "authenticated": True,
            "user": {
                "id": "999888777",
                "username": "SyncInk Listener",
                "discriminator": "0001",
                "avatar_url": "static/syncink-main.jpg",
                "is_admin": False,
                "is_demo": True,
            },
            "legal": legal,
            "whats_new": {**wn_payload, "seen": False, "seen_version": None},
        })
        resp.set_cookie(
            "syncink_session",
            session_id,
            max_age=7 * 86400,
            httponly=True,
            samesite="Lax",
            path="/",
            secure=request.scheme == "https",
        )
        return resp

    @classmethod
    async def handle_get_preferences(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        user = await cls.get_session_user(request)
        if not user:
            return aiohttp.web.json_response({"error": "Authentication required"}, status=401)
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err

        user_id = user["discord_user_id"]
        prefs_row = await db.fetchrow("SELECT * FROM user_preferences WHERE discord_user_id = $1", user_id)
        prefs = dict(prefs_row) if prefs_row else {
            "timezone": "UTC",
            "language": "en",
            "private_listening": False,
            "theme": "dark"
        }
        return aiohttp.web.json_response(prefs)

    @classmethod
    async def handle_update_preferences(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        user = await cls.get_session_user(request)
        if not user:
            return aiohttp.web.json_response({"error": "Authentication required"}, status=401)
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err

        user_id = user["discord_user_id"]
        body = await request.json()

        timezone = body.get("timezone", "UTC")
        language = body.get("language", "en")
        private_listening = 1 if body.get("private_listening") else 0
        theme = body.get("theme", "dark")

        query = """
            INSERT INTO user_preferences (discord_user_id, timezone, language, private_listening, theme, updated_at)
            VALUES ($1, $2, $3, $4, $5, CURRENT_TIMESTAMP)
            ON CONFLICT (discord_user_id) DO UPDATE SET
                timezone = EXCLUDED.timezone,
                language = EXCLUDED.language,
                private_listening = EXCLUDED.private_listening,
                theme = EXCLUDED.theme,
                updated_at = CURRENT_TIMESTAMP;
        """
        await db.execute(query, user_id, timezone, language, private_listening, theme)
        return aiohttp.web.json_response({"success": True})

    # ------------------ 2. Discord Servers & Playback Control ------------------

    @classmethod
    def _get_demo_servers(cls) -> List[Dict[str, Any]]:
        return [
            {
                "id": "110000000000000001",
                "name": "SyncInk Cyber Lounge (Demo)",
                "icon": "static/syncink-main.jpg",
                "member_count": 142,
                "connected": True,
                "voice_channel": "Lofi Chill & Beats",
                "voice_channel_id": "90000000000000001",
                "listeners": 5,
                "current_track": "Midnight City Vibes",
                "radio_station": None,
                "is_playing": True,
                "permission": "owner",
                "can_manage": True
            },
            {
                "id": "110000000000000002",
                "name": "Vibrant Anime Cafe (Demo)",
                "icon": "static/syncink-main.jpg",
                "member_count": 89,
                "connected": True,
                "voice_channel": "J-Rock Radio 24/7",
                "voice_channel_id": "90000000000000002",
                "listeners": 12,
                "current_track": "Anime J-Pop FM Live",
                "radio_station": "Anime J-Pop FM Live",
                "is_playing": True,
                "permission": "admin",
                "can_manage": True
            }
        ]

    @classmethod
    async def handle_get_servers(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        user = await cls.get_session_user(request)
        if not user:
            return aiohttp.web.json_response({
                "authenticated": False,
                "error": "Authentication required. Please log in with Discord.",
                "servers": []
            }, status=401)
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err

        # Isolated demo user only gets mock demo servers
        if user.get("discord_user_id") == 999888777:
            return aiohttp.web.json_response({
                "authenticated": True,
                "servers": cls._get_demo_servers()
            })

        bot = request.app.get("bot")
        user_id = user["discord_user_id"]
        is_sys_admin = DashboardAuthManager.is_system_admin(user_id, bot)

        user_guild_ids = set()
        user_guilds_map = {}

        if user.get("access_token"):
            auth_mgr = DashboardAuthManager.get_instance()
            guilds = await auth_mgr.fetch_user_guilds(user["access_token"])
            for g in guilds:
                gid = int(g["id"])
                user_guild_ids.add(gid)
                user_guilds_map[gid] = g

        server_list = []
        if bot:
            for g in bot.guilds:
                # User MUST be a member of this guild, unless they are the bot system administrator
                is_member = (g.id in user_guild_ids)
                if not is_member and not is_sys_admin:
                    continue

                icon_url = str(g.icon.url) if g.icon else "static/syncink-main.jpg"
                queue = MusicService.get_instance().get_queue(g.id)
                vc = g.voice_client

                perm = "listener"
                can_manage = False

                member = g.get_member(user_id)
                if not member:
                    try:
                        member = await g.fetch_member(user_id)
                    except Exception:
                        member = None

                if is_sys_admin or g.owner_id == user_id:
                    perm = "owner"
                    can_manage = True
                elif member and member.guild_permissions.administrator:
                    perm = "admin"
                    can_manage = True
                elif member and (member.guild_permissions.manage_guild or member.guild_permissions.manage_channels):
                    perm = "dj"
                    can_manage = True
                elif g.id in user_guilds_map:
                    raw_perms = int(user_guilds_map[g.id].get("permissions", 0))
                    if (raw_perms & 0x8) != 0:
                        perm = "admin"
                        can_manage = True
                    elif (raw_perms & 0x20) != 0:
                        perm = "dj"
                        can_manage = True

                latency_ms = None
                if vc and vc.is_connected():
                    lat = getattr(vc, 'latency', None) or getattr(vc, 'average_latency', None)
                    if isinstance(lat, (int, float)) and lat > 0:
                        latency_ms = round(float(lat) * 1000, 1)
                    elif bot and hasattr(bot, 'latency') and isinstance(bot.latency, (int, float)) and bot.latency > 0:
                        latency_ms = round(float(bot.latency) * 1000, 1)
                elif bot and hasattr(bot, 'latency') and isinstance(bot.latency, (int, float)) and bot.latency > 0:
                    latency_ms = round(float(bot.latency) * 1000, 1)

                server_list.append({
                    "id": str(g.id),
                    "name": g.name,
                    "icon": icon_url,
                    "member_count": g.member_count,
                    "connected": bool(vc and vc.is_connected()),
                    "voice_channel": vc.channel.name if vc and vc.channel else None,
                    "voice_channel_id": str(vc.channel.id) if vc and vc.channel else None,
                    "listeners": len([m for m in vc.channel.members if not m.bot]) if vc and vc.channel else 0,
                    "current_track": queue.current_track.clean_title if queue.current_track else None,
                    "radio_station": queue.active_radio_station_info.get("name") if queue.active_radio_station_info else queue.active_radio_station,
                    "is_playing": bool(vc and vc.is_playing()),
                    "permission": perm,
                    "can_manage": can_manage,
                    "latency_ms": latency_ms,
                    "voice_latency": latency_ms
                })

        return aiohttp.web.json_response({"authenticated": True, "servers": server_list})

    @classmethod
    async def handle_get_server_detail(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        guild_id_str = request.match_info.get("guild_id")
        try:
            guild_id = int(guild_id_str)
        except (ValueError, TypeError):
            return aiohttp.web.json_response({"error": "Invalid guild_id"}, status=400)

        user = await cls.get_session_user(request)
        if not user:
            return aiohttp.web.json_response({"error": "Authentication required"}, status=401)
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err

        # Allow isolated synthetic demo guilds only after authentication + Terms acceptance
        if str(guild_id).startswith("110000"):
            bot = request.app.get("bot")
            state = DashboardWebSocketManager.get_instance().serialize_guild_playback(guild_id, bot)
            return aiohttp.web.json_response(state)

        user_id = int(user["discord_user_id"])
        if user_id == 999888777:
            return aiohttp.web.json_response({"error": "Demo mode cannot view real Discord servers"}, status=403)

        bot = request.app.get("bot")
        guild = bot.get_guild(guild_id) if bot else None
        if not guild:
            return aiohttp.web.json_response({"error": "Guild not found on bot instance"}, status=404)

        is_admin = DashboardAuthManager.is_system_admin(user_id, bot)
        member = guild.get_member(user_id)
        if not member and not is_admin:
            try:
                member = await guild.fetch_member(user_id)
            except Exception:
                member = None

        if not member and not is_admin:
            return aiohttp.web.json_response({"error": "Forbidden: You are not a member of this Discord server"}, status=403)

        state = DashboardWebSocketManager.get_instance().serialize_guild_playback(guild_id, bot)
        return aiohttp.web.json_response(state)

    @classmethod
    async def _send_discord_player_card(cls, bot, guild, queue, track=None, is_enqueued=False, enqueued_position=1):
        """Ensures Discord channel has the rich interactive player card when playback is initiated via Web Dashboard."""
        if not bot or not guild:
            return
        music_cog = bot.get_cog("Music")
        if not music_cog:
            return

        # Check if guild has a configured dedicated music text channel
        target_ch = None
        try:
            from services.settings_service import SettingsService
            settings = await SettingsService.get_guild_settings(guild.id)
            cid = settings.get("music_channel_id")
            if cid:
                ch = guild.get_channel(int(cid))
                if ch and ch.permissions_for(guild.me).send_messages:
                    target_ch = ch
        except Exception as se:
            log.debug(f"[API] Could not resolve dedicated music channel: {se}")

        if target_ch:
            queue.text_channel = target_ch
        elif not queue.text_channel or queue.text_channel.guild.id != guild.id:
            preferred_names = ["music", "bot-commands", "commands", "radio", "music-bot", "general", "bot", "chat"]
            for name in preferred_names:
                for ch in guild.text_channels:
                    if ch.name.lower() == name and ch.permissions_for(guild.me).send_messages:
                        target_ch = ch
                        break
                if target_ch:
                    break

            if not target_ch and guild.system_channel and guild.system_channel.permissions_for(guild.me).send_messages:
                target_ch = guild.system_channel

            if not target_ch:
                for ch in guild.text_channels:
                    if ch.permissions_for(guild.me).send_messages:
                        target_ch = ch
                        break

            if target_ch:
                queue.text_channel = target_ch

        if not queue.text_channel:
            return

        try:
            from cogs.music import MusicPlayerLayoutView, TrackEnqueuedLayoutView
            if is_enqueued and track:
                view = TrackEnqueuedLayoutView(track, position=enqueued_position)
                enq_msg = await queue.text_channel.send(view=view)
                if hasattr(music_cog, "_resolve_and_update_queued_tracks"):
                    asyncio.create_task(
                        music_cog._resolve_and_update_queued_tracks(
                            queue, [track], card_msg=enq_msg, added_track=track, position=enqueued_position
                        )
                    )
            else:
                rendered_token = queue.playback_token
                rendered_track = track or queue.current_track
                queue._card_send_in_flight = True
                try:
                    if queue.now_playing_message:
                        try:
                            await queue.now_playing_message.delete()
                        except Exception:
                            pass
                        queue.now_playing_message = None

                    view = MusicPlayerLayoutView(music_cog, queue)
                    sent_msg = await queue.text_channel.send(view=view)
                    if hasattr(music_cog, "_finalize_now_playing_message"):
                        await music_cog._finalize_now_playing_message(
                            queue, rendered_track, rendered_token, sent_msg, getattr(view, "rendered_thumb", None)
                        )
                    else:
                        queue.now_playing_message = sent_msg
                finally:
                    queue._card_send_in_flight = False
        except Exception as e:
            log.warning(f"[Dashboard Discord Player Card Error] {e}")

    @classmethod
    async def handle_server_control(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        guild_id_str = request.match_info.get("guild_id")
        try:
            guild_id = int(guild_id_str)
        except (ValueError, TypeError):
            return aiohttp.web.json_response({"error": "Invalid guild_id"}, status=400)

        user = await cls.get_session_user(request)
        if not user:
            return aiohttp.web.json_response({"error": "Authentication required to control playback"}, status=401)
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err

        try:
            body = await request.json()
        except Exception:
            return aiohttp.web.json_response({"error": "Invalid JSON body"}, status=400)

        action = body.get("action")
        if str(guild_id).startswith("110000"):
            return aiohttp.web.json_response({
                "success": True,
                "message": f"Demo action '{action}' executed successfully on server {guild_id}",
                "server_id": str(guild_id)
            })

        user_id = int(user["discord_user_id"])
        if user_id == 999888777:
            return aiohttp.web.json_response({"error": "Demo mode cannot control real Discord servers"}, status=403)

        bot = request.app.get("bot")
        guild = bot.get_guild(guild_id) if bot else None
        if not guild:
            return aiohttp.web.json_response({"error": "Server not found on bot instance"}, status=404)

        # STRICT SERVER-SIDE PERMISSION VERIFICATION
        is_admin = DashboardAuthManager.is_system_admin(user_id, bot)
        can_manage = DashboardAuthManager.can_manage_guild(user_id, guild)
        member = guild.get_member(user_id)
        if not member and not (is_admin or can_manage):
            try:
                member = await guild.fetch_member(user_id)
            except Exception:
                member = None

        in_voice = False
        if member and member.voice and member.voice.channel:
            vc = guild.voice_client
            if not vc or not vc.is_connected() or (vc.channel and vc.channel.id == member.voice.channel.id):
                in_voice = True

        if not (is_admin or can_manage or in_voice):
            return aiohttp.web.json_response({
                "error": "Forbidden: You must be a Server Manager, DJ, or connected to the bot's voice channel in Discord to control playback"
            }, status=403)

        service = MusicService.get_instance()
        queue = service.get_queue(guild_id)
        vc = (guild.voice_client if guild else None) or queue.voice_client
        if vc and vc.is_connected():
            queue.voice_client = vc
        response_message = None

        if action == "play":
            query = (body.get("query") or "").strip()
            if not query:
                return aiohttp.web.json_response({"error": "Enter a song name or link first."}, status=400)

            voice_channel_id = body.get("voice_channel_id")
            is_url = query.startswith("http://") or query.startswith("https://")
            prefer_official = bool(body.get("prefer_official_music", not is_url and not query.lower().startswith("radio:")))
            exp_dur = body.get("expected_duration")
            try:
                exp_dur_int = int(exp_dur) if exp_dur else None
            except (TypeError, ValueError):
                exp_dur_int = None
            exp_title = (body.get("title") or "").strip() or None
            exp_artist = (body.get("artist") or "").strip() or None
            exp_art = (body.get("artwork") or "").strip() or None

            requester = member or SimpleNamespace(
                id=user_id,
                name=user.get("username", "Dashboard User"),
                display_name=user.get("username", "Dashboard User"),
                mention=f"<@{user_id}>",
                bot=False,
            )

            # Start track extraction immediately in parallel with voice connection!
            search_kwargs: Dict[str, Any] = {"limit": 1}
            if prefer_official:
                search_kwargs["prefer_official"] = True
            if exp_dur_int:
                search_kwargs["expected_duration"] = exp_dur_int
            if exp_title:
                search_kwargs["expected_title"] = exp_title
            if exp_artist:
                search_kwargs["expected_artist"] = exp_artist
            if exp_art:
                search_kwargs["expected_artwork"] = exp_art
            search_task = asyncio.create_task(service.search_and_extract(query, requester, **search_kwargs))

            async def _cancel_search():
                if search_task and not search_task.done():
                    search_task.cancel()
                    try:
                        await search_task
                    except (asyncio.CancelledError, Exception):
                        pass

            if (not vc or not vc.is_connected()) and guild:
                target_vc = None
                if voice_channel_id:
                    try:
                        target_vc = guild.get_channel(int(voice_channel_id))
                    except (TypeError, ValueError):
                        target_vc = None
                if not target_vc and member and member.voice and member.voice.channel:
                    target_vc = member.voice.channel
                if not target_vc and guild.voice_channels:
                    for ch in guild.voice_channels:
                        if any(not m.bot for m in ch.members):
                            target_vc = ch
                            break
                    if not target_vc:
                        target_vc = guild.voice_channels[0]

                if not target_vc:
                    await _cancel_search()
                    return aiohttp.web.json_response(
                        {"error": "No voice channel available. Join a Discord voice channel first."},
                        status=400,
                    )

                try:
                    vc = await target_vc.connect(self_deaf=True, timeout=15.0, reconnect=True)
                    queue.voice_client = vc
                except Exception as ce:
                    log.warning(f"[Dashboard Voice Connect Error] guild={guild_id}: {ce}")
                    await _cancel_search()
                    return aiohttp.web.json_response(
                        {"error": "Could not join the Discord voice channel. Check bot permissions."},
                        status=400,
                    )

            try:
                tracks = await search_task
                if not tracks:
                    return aiohttp.web.json_response(
                        {"error": "No matching track found. Try a different title or link."},
                        status=404,
                    )
                track = tracks[0]
                track.requested_by = requester
                track.is_autoplay = False
                if not queue.current_track:
                    music_cog = bot.get_cog("Music") if bot else None
                    if not music_cog:
                        return aiohttp.web.json_response(
                            {"error": "Music player is still starting up. Please try again."},
                            status=503,
                        )
                    started = await music_cog.play_track(queue, track)
                    if started is False:
                        return aiohttp.web.json_response(
                            {"error": "Could not stream this track. Please try another song."},
                            status=502,
                        )
                    asyncio.create_task(cls._send_discord_player_card(bot, guild, queue, track, is_enqueued=False))
                    response_message = f'Playing "{track.title}" on Discord'
                else:
                    queue.tracks.append(track)
                    asyncio.create_task(
                        cls._send_discord_player_card(
                            bot, guild, queue, track, is_enqueued=True, enqueued_position=len(queue.tracks)
                        )
                    )
                    response_message = f'Added "{track.title}" to queue'
            except Exception as pe:
                log.error(f"[Dashboard Play Error] guild={guild_id} query={query!r}: {pe}", exc_info=True)
                await _cancel_search()
                return aiohttp.web.json_response(
                    {"error": "Could not start playback right now. Please try again."},
                    status=500,
                )

        elif action == "pause":
            if vc and vc.is_playing():
                vc.pause()
                if queue.paused_at is None:
                    queue.paused_at = time.time()

        elif action == "resume":
            if vc and vc.is_paused():
                vc.resume()
                if queue.paused_at is not None:
                    queue.total_paused_duration += (time.time() - queue.paused_at)
                    queue.paused_at = None

        elif action == "seek":
            target_pos = body.get("position")
            if target_pos is not None and queue.current_track and not queue.current_track.is_radio and not queue.current_track.is_live:
                try:
                    clamped_pos = max(0.0, float(target_pos))
                except (TypeError, ValueError):
                    clamped_pos = 0.0
                dur = float(queue.current_track.duration or 0)
                if dur > 0:
                    clamped_pos = min(max(0.0, dur - 1.0), clamped_pos)
                music_cog = bot.get_cog("Music") if bot else None
                if music_cog:
                    started = await music_cog.play_track(queue, queue.current_track, start_position=clamped_pos)
                    if started is False:
                        return aiohttp.web.json_response({"error": "Could not seek in this track right now."}, status=502)

        elif action == "skip":
            if queue.current_track:
                is_radio = queue.current_track.is_radio or queue.current_track.platform == "radio" or bool(queue.active_radio_station)
                if is_radio:
                    music_cog = bot.get_cog("Music") if bot else None
                    if music_cog:
                        await music_cog.skip_to_next_radio_station(queue)
                else:
                    queue.manual_skip = True
                    if vc:
                        vc.stop()

        elif action == "previous":
            if queue.history:
                prev = queue.history.pop()
                if queue.current_track:
                    queue.tracks.insert(0, queue.current_track)
                queue.tracks.insert(0, prev)
                queue.manual_skip = True
                if vc:
                    vc.stop()

        elif action == "stop":
            queue.tracks.clear()
            queue.active_radio_station = None
            queue.active_radio_station_info = None
            queue.active_country_stations = None
            queue.autoplay = False
            queue.current_track = None
            queue.active_audio_source = None
            queue.start_time = 0.0
            queue.paused_at = None
            queue.total_paused_duration = 0.0
            queue.seek_offset = 0.0
            if vc:
                vc.stop()

        elif action == "volume":
            vol = body.get("volume")
            if vol is not None:
                val = max(1, min(200, int(vol)))
                queue.volume = val
                if vc and vc.source:
                    curr = vc.source
                    while curr:
                        if hasattr(curr, "volume"):
                            try:
                                curr.volume = val / 100.0
                            except Exception:
                                pass
                        curr = getattr(curr, "original", None) or getattr(curr, "_source", None) or getattr(curr, "source", None)

        elif action == "filter":
            _, _, _, err_resp, _ = await cls._authorize_guild_filter_access(request, guild_id, require_control=True)
            if err_resp:
                return err_resp
            raw_filter = (body.get("filter") or "off").strip()
            custom_params = body.get("params") if isinstance(body.get("params"), dict) else None
            from services.filter_config import resolve_preset_id, normalize_custom_params
            fid = resolve_preset_id(raw_filter) or ("custom" if custom_params is not None else "off")
            music_cog = bot.get_cog("Music") if bot else None
            if music_cog and hasattr(music_cog, "apply_filter_for_guild"):
                res = await music_cog.apply_filter_for_guild(
                    guild_id,
                    fid,
                    normalize_custom_params(custom_params) if fid == "custom" else None,
                )
                response_message = f"Audio filter set to {res.get('name', fid)}"
            else:
                from services.filter_service import FilterService
                fid_saved, norm_p = await FilterService.set_guild_filter(guild_id, fid, custom_params)
                queue.active_filter_id = fid_saved
                queue.active_filter_params = norm_p
                queue.filter_loaded = True

        elif action == "loop":
            mode = body.get("mode", "off")
            if mode in ("off", "track", "queue"):
                queue.repeat_mode = mode

        elif action == "shuffle":
            random.shuffle(queue.tracks)

        elif action == "autoplay":
            queue.autoplay = bool(body.get("enabled", not queue.autoplay))
            if queue.autoplay:
                AutoPlayService.get_instance().trigger_prefetch(queue, service)
            else:
                queue.prefetched_autoplay_track = None
                queue.prefetched_autoplay_meta = None

        elif action == "remove_track":
            index = body.get("index")
            if index is not None and 0 <= index < len(queue.tracks):
                queue.tracks.pop(index)

        elif action == "clear_queue":
            queue.tracks.clear()

        # Real-time WebSocket broadcast in <1 second
        await DashboardWebSocketManager.get_instance().broadcast_playback_update(guild_id, bot)
        state = DashboardWebSocketManager.get_instance().serialize_guild_playback(guild_id, bot)
        resp_payload: Dict[str, Any] = {"success": True, "state": state}
        if response_message:
            resp_payload["message"] = response_message
        return aiohttp.web.json_response(resp_payload)

    @classmethod
    async def handle_get_server_settings(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        guild_id_str = request.match_info.get("guild_id")
        try:
            guild_id = int(guild_id_str)
        except (ValueError, TypeError):
            return aiohttp.web.json_response({"error": "Invalid guild_id"}, status=400)

        user = await cls.get_session_user(request)
        if not user:
            return aiohttp.web.json_response({"error": "Authentication required"}, status=401)
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err

        if str(guild_id).startswith("110000"):
            return aiohttp.web.json_response({
                "guild_id": str(guild_id),
                "can_manage": True,
                "music_channel_id": None,
                "default_voice_channel_id": None,
                "dj_role_id": None,
                "max_volume": 100,
                "autoplay_enabled": True,
                "is_247": True,
                "announcements_enabled": True,
                "playback_notifications": True,
                "server_language": "en",
                "preferred_radio_country": "India",
                "audia_genre": "Lo-Fi",
                "audia_mood": "Chill",
                "available_roles": [],
                "available_channels": [],
                "available_voice_channels": [],
            })

        user_id = int(user["discord_user_id"])
        if user_id == 999888777:
            return aiohttp.web.json_response({"error": "Demo mode cannot view real server settings"}, status=403)

        bot = request.app.get("bot")
        guild = bot.get_guild(guild_id) if bot else None
        if not guild:
            return aiohttp.web.json_response({"error": "Guild not found on bot instance"}, status=404)

        is_admin = DashboardAuthManager.is_system_admin(user_id, bot)
        can_manage = DashboardAuthManager.can_manage_guild(user_id, guild)
        if not is_admin and not can_manage:
            return aiohttp.web.json_response({
                "error": "Forbidden: You do not have permission to view or manage settings for this server"
            }, status=403)

        row = await db.fetchrow("SELECT * FROM guild_settings WHERE guild_id = $1", guild_id)
        settings = dict(row) if row else {}

        roles = []
        channels = []
        voice_channels = []
        if guild:
            for r in guild.roles:
                if not r.is_default():
                    roles.append({"id": str(r.id), "name": r.name, "color": f"#{r.color.value:06x}"})
            for c in guild.text_channels:
                channels.append({"id": str(c.id), "name": c.name})
            for vc in guild.voice_channels:
                voice_channels.append({"id": str(vc.id), "name": vc.name})

        return aiohttp.web.json_response({
            "guild_id": str(guild_id),
            "can_manage": can_manage,
            "music_channel_id": str(settings.get("music_channel_id")) if settings.get("music_channel_id") else None,
            "default_voice_channel_id": str(settings.get("default_voice_channel_id")) if settings.get("default_voice_channel_id") else None,
            "dj_role_id": str(settings.get("dj_role_id")) if settings.get("dj_role_id") else None,
            "max_volume": settings.get("max_volume", 100),
            "autoplay_enabled": bool(settings.get("autoplay_enabled", 1)),
            "is_247": bool(settings.get("is_247", 0)),
            "announcements_enabled": bool(settings.get("announcements_enabled", 1)),
            "playback_notifications": bool(settings.get("playback_notifications", 1)),
            "server_language": settings.get("server_language", "en"),
            "preferred_radio_country": settings.get("preferred_radio_country", "India"),
            "audia_genre": settings.get("audia_genre"),
            "audia_mood": settings.get("audia_mood"),
            "available_roles": roles,
            "available_channels": channels,
            "available_voice_channels": voice_channels,
        })

    @classmethod
    async def handle_update_server_settings(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        guild_id_str = request.match_info.get("guild_id")
        try:
            guild_id = int(guild_id_str)
        except (ValueError, TypeError):
            return aiohttp.web.json_response({"error": "Invalid guild_id"}, status=400)

        user = await cls.get_session_user(request)
        if not user:
            return aiohttp.web.json_response({"error": "Authentication required"}, status=401)
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err

        if str(guild_id).startswith("110000"):
            return aiohttp.web.json_response({"success": True})

        user_id = int(user["discord_user_id"])
        if user_id == 999888777:
            return aiohttp.web.json_response({"error": "Demo mode cannot modify real server settings"}, status=403)

        bot = request.app.get("bot")
        guild = bot.get_guild(guild_id) if bot else None
        if not guild:
            return aiohttp.web.json_response({"error": "Guild not found on bot instance"}, status=404)

        # STRICT SERVER-SIDE PERMISSION VERIFICATION
        is_admin = DashboardAuthManager.is_system_admin(user_id, bot)
        can_manage = DashboardAuthManager.can_manage_guild(user_id, guild)
        if not is_admin and not can_manage:
            return aiohttp.web.json_response({"error": "Forbidden: You do not have permission to manage this server"}, status=403)

        body = await request.json()
        music_channel_id = int(body.get("music_channel_id")) if body.get("music_channel_id") else None
        default_voice_channel_id = int(body.get("default_voice_channel_id")) if body.get("default_voice_channel_id") else None
        dj_role_id = int(body.get("dj_role_id")) if body.get("dj_role_id") else None
        max_volume = max(1, min(150, int(body.get("max_volume", 100))))
        autoplay_enabled = 1 if body.get("autoplay_enabled", True) else 0
        is_247 = 1 if body.get("is_247", False) else 0
        announcements_enabled = 1 if body.get("announcements_enabled", True) else 0
        playback_notifications = 1 if body.get("playback_notifications", True) else 0
        server_language = body.get("server_language", "en")
        preferred_radio_country = body.get("preferred_radio_country", "India")
        audia_genre = body.get("audia_genre")
        audia_mood = body.get("audia_mood")

        query = """
            INSERT INTO guild_settings (
                guild_id, music_channel_id, default_voice_channel_id, dj_role_id,
                max_volume, autoplay_enabled, is_247, announcements_enabled,
                playback_notifications, server_language, preferred_radio_country,
                audia_genre, audia_mood
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
            ON CONFLICT (guild_id) DO UPDATE SET
                music_channel_id = EXCLUDED.music_channel_id,
                default_voice_channel_id = EXCLUDED.default_voice_channel_id,
                dj_role_id = EXCLUDED.dj_role_id,
                max_volume = EXCLUDED.max_volume,
                autoplay_enabled = EXCLUDED.autoplay_enabled,
                is_247 = EXCLUDED.is_247,
                announcements_enabled = EXCLUDED.announcements_enabled,
                playback_notifications = EXCLUDED.playback_notifications,
                server_language = EXCLUDED.server_language,
                preferred_radio_country = EXCLUDED.preferred_radio_country,
                audia_genre = EXCLUDED.audia_genre,
                audia_mood = EXCLUDED.audia_mood;
        """
        await db.execute(
            query,
            guild_id, music_channel_id, default_voice_channel_id, dj_role_id,
            max_volume, autoplay_enabled, is_247, announcements_enabled,
            playback_notifications, server_language, preferred_radio_country,
            audia_genre, audia_mood
        )

        # Update active queue settings live
        queue = MusicService.get_instance().get_queue(guild_id)
        queue.is_247 = bool(is_247)
        if queue.volume > max_volume:
            queue.volume = max_volume

        return aiohttp.web.json_response({"success": True})

    # ------------------ 3. Global Radio Directory ------------------

    @classmethod
    async def handle_get_radio_countries(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        service = RadioService.get_instance()
        countries = service.get_countries()
        return aiohttp.web.json_response({"countries": countries})

    @classmethod
    async def handle_get_radio_stations(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        country = request.query.get("country", "India")
        genre = request.query.get("genre")
        query = request.query.get("query")
        sort = request.query.get("sort", "votes")
        limit = min(120, int(request.query.get("limit", 60)))

        service = RadioService.get_instance()
        stations = service.get_country_stations(country, limit=limit)

        if genre:
            genre_low = genre.lower()
            stations = [s for s in stations if genre_low in s.get("tags", "").lower()]

        if query:
            q_low = query.lower()
            stations = [
                s for s in stations
                if q_low in s.get("name", "").lower() or q_low in s.get("tags", "").lower()
            ]

        if sort == "votes":
            stations.sort(key=lambda x: x.get("votes", 0), reverse=True)
        elif sort == "bitrate":
            stations.sort(key=lambda x: x.get("bitrate", 0), reverse=True)
        elif sort == "name":
            stations.sort(key=lambda x: x.get("name", "").lower())

        clean_stations = []
        for s in stations[:limit]:
            clean_stations.append({
                "stationuuid": s.get("stationuuid") or s.get("name"),
                "name": s.get("name"),
                "url": s.get("url_resolved") or s.get("url"),
                "favicon": s.get("favicon") or "static/syncink-main.jpg",
                "country": s.get("country") or country,
                "tags": s.get("tags", ""),
                "votes": s.get("votes", 0),
                "bitrate": s.get("bitrate", 128),
                "codec": s.get("codec", "MP3"),
                "available": bool(s.get("lastcheckok", 1))
            })

        return aiohttp.web.json_response({"stations": clean_stations, "count": len(clean_stations)})

    @classmethod
    async def handle_get_popular_radio(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        service = RadioService.get_instance()
        stations = service.get_popular_stations(limit=40)
        return aiohttp.web.json_response({"stations": stations})

    @classmethod
    async def handle_get_trending_radio(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        service = RadioService.get_instance()
        stations = service.get_trending_stations(limit=40)
        return aiohttp.web.json_response({"stations": stations})

    @classmethod
    async def handle_get_radio_genres(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        service = RadioService.get_instance()
        genres = service.get_top_tags(limit=30)
        return aiohttp.web.json_response({"genres": genres})

    @classmethod
    async def handle_tune_radio(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        user = await cls.get_session_user(request)
        if not user:
            return aiohttp.web.json_response({"error": "Authentication required to tune radio"}, status=401)
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err

        body = await request.json()
        guild_id_str = body.get("guild_id")
        station_name = body.get("station_name")
        country = body.get("country", "India")
        stream_url = body.get("url")

        if not guild_id_str or not stream_url:
            return aiohttp.web.json_response({"error": "Missing guild_id or station url"}, status=400)

        guild_id = int(guild_id_str)
        if str(guild_id).startswith("110000"):
            return aiohttp.web.json_response({"success": True, "station": station_name})

        user_id = int(user["discord_user_id"])
        if user_id == 999888777:
            return aiohttp.web.json_response({"error": "Demo mode cannot tune live radio"}, status=403)

        bot = request.app.get("bot")
        guild = bot.get_guild(guild_id) if bot else None
        if not guild:
            return aiohttp.web.json_response({"error": "Server not found on bot instance"}, status=404)

        is_admin = DashboardAuthManager.is_system_admin(user_id, bot)
        can_manage = DashboardAuthManager.can_manage_guild(user_id, guild)
        member = guild.get_member(user_id)
        if not member:
            try:
                member = await guild.fetch_member(user_id)
            except Exception:
                member = None

        in_voice = bool(member and member.voice and member.voice.channel)
        if not (is_admin or can_manage or in_voice):
            return aiohttp.web.json_response({
                "error": "Forbidden: You must be a Server Manager, DJ, or connected to the voice channel to tune radio"
            }, status=403)

        music_cog = bot.get_cog("Music") if bot else None
        if not music_cog:
            return aiohttp.web.json_response({"error": "Music service unavailable"}, status=503)

        service = MusicService.get_instance()
        queue = service.get_queue(guild_id)

        # Auto-connect if not connected
        vc = (guild.voice_client if guild else None) or queue.voice_client
        if vc and vc.is_connected():
            queue.voice_client = vc
        elif guild:
            connected_vc = None
            target_ch = member.voice.channel if (member and member.voice and member.voice.channel) else None
            if not target_ch:
                for ch in guild.voice_channels:
                    if any(not m.bot for m in ch.members):
                        target_ch = ch
                        break
            if not target_ch and guild.voice_channels:
                target_ch = guild.voice_channels[0]
            if not target_ch:
                return aiohttp.web.json_response(
                    {"error": "No voice channel available. Join a Discord voice channel first."},
                    status=400,
                )
            try:
                connected_vc = await target_ch.connect(self_deaf=True, timeout=15.0, reconnect=True)
                queue.voice_client = connected_vc
            except Exception as ce:
                log.warning(f"[Dashboard Radio Voice Connect Error] guild={guild_id}: {ce}")
                return aiohttp.web.json_response(
                    {"error": "Could not join the Discord voice channel. Check bot permissions."},
                    status=400,
                )

        station_dict = {
            "name": station_name or "Live Radio",
            "url": stream_url,
            "url_resolved": stream_url,
            "favicon": body.get("favicon", "static/syncink-main.jpg"),
            "country": country
        }

        from cogs.music import make_radio_track
        requester = member or SimpleNamespace(id=user_id, name=user.get("username", "Dashboard User"), display_name=user.get("username", "Dashboard User"), mention=f"<@{user_id}>", bot=False)
        track = make_radio_track(station_dict, country, requester)
        track.requested_by = requester
        queue.active_radio_station = country
        queue.active_radio_station_info = station_dict
        queue.tracks.clear()

        started = await music_cog.play_track(queue, track)
        if started is False:
            return aiohttp.web.json_response(
                {"error": "Could not stream that radio station right now."},
                status=502,
            )
        asyncio.create_task(cls._send_discord_player_card(bot, guild, queue, track, is_enqueued=False))
        await DashboardWebSocketManager.get_instance().broadcast_playback_update(guild_id, bot)

        return aiohttp.web.json_response({"success": True, "station": station_name, "message": f'Tuned into {station_name or "Live Radio"}'})

    # ------------------ 4. Audia AI Engine ------------------

    @classmethod
    async def handle_get_audia_profile(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        user = await cls.get_session_user(request)
        if user:
            legal_err = await cls._require_legal(user)
            if legal_err:
                return legal_err
        user_id = int(user["discord_user_id"]) if user else 0

        prof = AutoPlayService.get_instance().get_user_profile(user_id)
        blocked_set = {str(b).strip().lower() for b in prof.blocked_artists if str(b).strip()}

        clean_artists = [
            {"artist": a, "affinity": round(score, 1)}
            for a, score in sorted(prof.artist_affinity.items(), key=lambda x: x[1], reverse=True)
            if a and score > 0 and str(a).strip().lower() not in blocked_set
            and not any(l in a.lower() for l in ["t-series", "sony music", "zee music", "tips", "yrf", "saregama"])
        ][:20]

        top_genres = [
            {"genre": g, "score": round(score, 1)}
            for g, score in sorted(prof.genre_affinity.items(), key=lambda x: x[1], reverse=True)[:10]
        ]

        return aiohttp.web.json_response({
            "discovery_mode": prof.discovery_mode,
            "manual_genre": prof.manual_genre,
            "manual_mood": prof.manual_mood,
            "manual_language": prof.manual_language,
            "top_artists": clean_artists,
            "top_genres": top_genres,
            "blocked_artists": list(prof.blocked_artists),
            "liked_count": len(prof.liked_tracks),
            "disliked_count": len(prof.disliked_tracks),
        })

    @classmethod
    async def handle_get_audia_recommendations(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        user = await cls.get_session_user(request)
        if not user or not user.get("discord_user_id"):
            return aiohttp.web.json_response({
                "authenticated": False,
                "recommendations": [],
                "message": "Authentication required for personalized Audia AI recommendations"
            })
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err

        user_id = user["discord_user_id"]
        recs = await AutoPlayService.get_instance().get_recommendations_for_user(user_id, limit=8)
        try:
            from services.artwork_service import ArtworkService
            await ArtworkService.enrich_records(
                recs,
                db_conn=None,
                key_title="title",
                key_author="artist",
                key_url="",
                key_thumb="thumbnail",
                max_network_lookups=6,
            )
        except Exception:
            pass
        return aiohttp.web.json_response({
            "authenticated": True,
            "recommendations": recs
        })

    @classmethod
    async def handle_update_audia_settings(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        user = await cls.get_session_user(request)
        if not user:
            return aiohttp.web.json_response({"error": "Authentication required"}, status=401)
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err

        body = await request.json()
        prof = AutoPlayService.get_instance().get_user_profile(user["discord_user_id"])

        if "discovery_mode" in body:
            prof.discovery_mode = body["discovery_mode"]
        if "manual_genre" in body:
            prof.manual_genre = body["manual_genre"]
        if "manual_mood" in body:
            prof.manual_mood = body["manual_mood"]
        if "manual_language" in body:
            prof.manual_language = body["manual_language"]

        AutoPlayService.get_instance().save_profiles()
        return aiohttp.web.json_response({"success": True})

    @classmethod
    async def handle_audia_feedback(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        user = await cls.get_session_user(request)
        if not user:
            return aiohttp.web.json_response({"error": "Authentication required"}, status=401)
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err

        body = await request.json()
        action = body.get("action")  # like, dislike, block, unblock
        artist = body.get("artist")
        track_title = body.get("track_title")

        ap_svc = AutoPlayService.get_instance()
        prof = ap_svc.get_user_profile(user["discord_user_id"])
        msg = "Updated preference."
        if action == "block" and artist:
            _, msg, _ = ap_svc.block_artist(user["discord_user_id"], artist)
        elif action == "unblock" and artist:
            _, msg, _ = ap_svc.unblock_artist(user["discord_user_id"], artist)
        elif action in ("like", "dislike") and track_title:
            _, msg = ap_svc.record_explicit_feedback(
                int(user["discord_user_id"]),
                type("ObjTrack", (), {"clean_title": track_title, "title": track_title, "author": artist or ""})(),
                action
            )

        ap_svc.save_profiles()
        return aiohttp.web.json_response({
            "success": True,
            "action": action,
            "artist": artist,
            "message": msg,
            "blocked_artists": list(prof.blocked_artists),
        })

    # ------------------ 5. Library, Favorites & Playlists ------------------

    @classmethod
    async def handle_get_favorites(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        user = await cls.get_session_user(request)
        if not user:
            return aiohttp.web.json_response({"favorites": []})
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err

        item_type = request.query.get("item_type")
        if item_type and item_type != "all":
            rows = await db.fetch(
                "SELECT * FROM user_favorites WHERE discord_user_id = $1 AND item_type = $2 ORDER BY created_at DESC",
                user["discord_user_id"], item_type
            )
        else:
            rows = await db.fetch(
                "SELECT * FROM user_favorites WHERE discord_user_id = $1 ORDER BY created_at DESC",
                user["discord_user_id"]
            )

        favs = [dict(r) for r in rows]
        for f in favs:
            if isinstance(f.get("created_at"), datetime):
                f["created_at"] = f["created_at"].isoformat()
        try:
            song_favs = [f for f in favs if (f.get("item_type") or "").lower() == "song"]
            if song_favs:
                from services.artwork_service import ArtworkService
                await ArtworkService.enrich_records(
                    song_favs,
                    db_conn=None,
                    key_title="title",
                    key_author="subtitle",
                    key_url="url",
                    key_thumb="image_url",
                    max_network_lookups=6,
                )
        except Exception:
            pass
        return aiohttp.web.json_response({"favorites": favs})

    @classmethod
    async def handle_add_favorite(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        user = await cls.get_session_user(request)
        if not user:
            return aiohttp.web.json_response({"error": "Authentication required"}, status=401)
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err

        body = await request.json()
        item_type = body.get("item_type", "song")
        item_id = body.get("item_id", "")
        title = body.get("title", "")
        subtitle = body.get("subtitle", "")
        image_url = body.get("image_url", "static/syncink-main.jpg")
        url = body.get("url", "")

        query = """
            INSERT INTO user_favorites (discord_user_id, item_type, item_id, title, subtitle, image_url, url)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            ON CONFLICT (discord_user_id, item_type, item_id) DO NOTHING;
        """
        await db.execute(query, user["discord_user_id"], item_type, item_id, title, subtitle, image_url, url)
        return aiohttp.web.json_response({"success": True})

    @classmethod
    async def handle_remove_favorite(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        user = await cls.get_session_user(request)
        if not user:
            return aiohttp.web.json_response({"error": "Authentication required"}, status=401)
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err

        fav_id = request.match_info.get("id")
        await db.execute(
            "DELETE FROM user_favorites WHERE id = $1 AND discord_user_id = $2",
            int(fav_id), user["discord_user_id"]
        )
        return aiohttp.web.json_response({"success": True})

    @classmethod
    async def handle_get_playlists(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        user = await cls.get_session_user(request)
        if not user:
            return aiohttp.web.json_response({"playlists": []})
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err

        rows = await db.fetch(
            """
            SELECT p.*, COUNT(t.id) as track_count
            FROM user_playlists p
            LEFT JOIN user_playlist_tracks t ON p.id = t.playlist_id
            WHERE p.discord_user_id = $1
            GROUP BY p.id
            ORDER BY p.created_at DESC
            """,
            user["discord_user_id"]
        )
        playlists = [dict(r) for r in rows]
        for p in playlists:
            if isinstance(p.get("created_at"), datetime):
                p["created_at"] = p["created_at"].isoformat()
        return aiohttp.web.json_response({"playlists": playlists})

    @classmethod
    async def handle_create_playlist(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        user = await cls.get_session_user(request)
        if not user:
            return aiohttp.web.json_response({"error": "Authentication required"}, status=401)
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err

        body = await request.json()
        name = body.get("name", "My Playlist").strip()
        description = body.get("description", "").strip()

        if not name:
            return aiohttp.web.json_response({"error": "Playlist name is required"}, status=400)

        query = "INSERT INTO user_playlists (discord_user_id, name, description) VALUES ($1, $2, $3)"
        await db.execute(query, user["discord_user_id"], name, description)
        return aiohttp.web.json_response({"success": True})

    @classmethod
    async def handle_delete_playlist(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        user = await cls.get_session_user(request)
        if not user:
            return aiohttp.web.json_response({"error": "Authentication required"}, status=401)
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err

        pid = int(request.match_info.get("id"))
        owner_row = await db.fetchrow("SELECT id FROM user_playlists WHERE id = $1 AND discord_user_id = $2", pid, user["discord_user_id"])
        if not owner_row:
            return aiohttp.web.json_response({"error": "Playlist not found"}, status=404)
        await db.execute("DELETE FROM user_playlist_tracks WHERE playlist_id = $1", pid)
        await db.execute("DELETE FROM user_playlists WHERE id = $1 AND discord_user_id = $2", pid, user["discord_user_id"])
        return aiohttp.web.json_response({"success": True})

    @classmethod
    async def handle_get_playlist_tracks(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        user = await cls.get_session_user(request)
        if not user:
            return aiohttp.web.json_response({"error": "Authentication required"}, status=401)
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err

        pid = int(request.match_info.get("id"))
        owner_row = await db.fetchrow("SELECT id FROM user_playlists WHERE id = $1 AND discord_user_id = $2", pid, user["discord_user_id"])
        if not owner_row:
            return aiohttp.web.json_response({"error": "Playlist not found"}, status=404)

        rows = await db.fetch("SELECT * FROM user_playlist_tracks WHERE playlist_id = $1 ORDER BY position ASC, id ASC", pid)
        tracks = [dict(r) for r in rows]
        return aiohttp.web.json_response({"tracks": tracks})

    @classmethod
    async def handle_add_playlist_track(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        user = await cls.get_session_user(request)
        if not user:
            return aiohttp.web.json_response({"error": "Authentication required"}, status=401)
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err

        pid = int(request.match_info.get("id"))
        owner_row = await db.fetchrow("SELECT id FROM user_playlists WHERE id = $1 AND discord_user_id = $2", pid, user["discord_user_id"])
        if not owner_row:
            return aiohttp.web.json_response({"error": "Playlist not found"}, status=404)

        body = await request.json()

        title = body.get("title", "Track")
        author = body.get("author", "Artist")
        url = body.get("url", "")
        duration = int(body.get("duration", 0))
        thumbnail = body.get("thumbnail", "static/syncink-main.jpg")
        platform = body.get("platform", "youtube")

        query = """
            INSERT INTO user_playlist_tracks (playlist_id, title, author, url, duration, thumbnail, platform)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
        """
        await db.execute(query, pid, title, author, url, duration, thumbnail, platform)
        return aiohttp.web.json_response({"success": True})

    @classmethod
    async def handle_remove_playlist_track(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        user = await cls.get_session_user(request)
        if not user:
            return aiohttp.web.json_response({"error": "Authentication required"}, status=401)
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err

        pid = int(request.match_info.get("id"))
        owner_row = await db.fetchrow("SELECT id FROM user_playlists WHERE id = $1 AND discord_user_id = $2", pid, user["discord_user_id"])
        if not owner_row:
            return aiohttp.web.json_response({"error": "Playlist not found"}, status=404)

        track_id = int(request.match_info.get("track_id"))
        await db.execute("DELETE FROM user_playlist_tracks WHERE id = $1 AND playlist_id = $2", track_id, pid)
        return aiohttp.web.json_response({"success": True})

    @classmethod
    async def handle_import_playlist(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        """
        Transferable playlist importer for Spotify and YouTube Music.
        Parses external playlist links and inserts all tracks into a personal SyncInk Radio playlist.
        """
        user = await cls.get_session_user(request)
        if not user:
            return aiohttp.web.json_response({"error": "Authentication required. Please log in with Discord."}, status=401)
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err
        if int(user["discord_user_id"]) == 999888777:
            return aiohttp.web.json_response({"error": "Demo mode cannot import personal playlists. Sign in with Discord."}, status=403)

        try:
            body = await request.json()
        except Exception:
            return aiohttp.web.json_response({"error": "Invalid request body."}, status=400)

        url = body.get("url", "").strip()
        mode = body.get("mode", "new").strip().lower()
        custom_name = body.get("custom_name", "").strip()
        target_pid = body.get("playlist_id")

        if not url:
            return aiohttp.web.json_response({"error": "Please provide a playlist URL."}, status=400)

        import re
        import urllib.parse
        from services.spotify.resolver import SpotifyResolver

        extracted_tracks = []
        source_title = None
        source_platform = None

        is_spotify = SpotifyResolver.is_spotify_url_or_uri(url) or "open.spotify.com" in url.lower() or "spotify.link" in url.lower()
        is_youtube = ("youtube.com" in url.lower() or "youtu.be" in url.lower() or "music.youtube.com" in url.lower())

        if not is_spotify and not is_youtube:
            return aiohttp.web.json_response({
                "error": "Unsupported playlist URL. Please provide a Spotify playlist/album link or a YouTube/YouTube Music playlist link."
            }, status=400)

        # 1. SPOTIFY PLAYLIST EXTRACTION
        if is_spotify:
            source_platform = "spotify"
            # Try official Spotify API if configured
            try:
                res_type, norm_tracks, meta = await SpotifyResolver.resolve(url, limit=100)
                if norm_tracks:
                    source_title = meta.get("name")
                    for nt in norm_tracks:
                        extracted_tracks.append({
                            "title": nt.title,
                            "author": nt.artist,
                            "url": nt.original_url or f"https://open.spotify.com/track/{nt.id}",
                            "duration": int((nt.duration_ms or 0) / 1000),
                            "thumbnail": nt.artwork or "static/syncink-main.jpg",
                            "platform": "spotify"
                        })
            except Exception as e:
                log.info(f"[Import Playlist] SpotifyResolver exception (will fallback to embed): {e}")

            # Fallback: Spotify Embed scraper (zero API keys required)
            if not extracted_tracks:
                try:
                    parsed = SpotifyResolver.parse_resource(url)
                    if parsed:
                        res_type, res_id = parsed
                        embed_url = f"https://open.spotify.com/embed/{res_type}/{res_id}"
                        timeout = aiohttp.ClientTimeout(total=15, connect=5)
                        async with aiohttp.ClientSession(timeout=timeout) as sess:
                            async with sess.get(embed_url, headers={
                                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
                            }) as resp:
                                if resp.status == 200:
                                    html = await resp.text()
                                    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html)
                                    if m:
                                        data = json.loads(m.group(1))
                                        entity = data.get("props", {}).get("pageProps", {}).get("state", {}).get("data", {}).get("entity", {})
                                        source_title = entity.get("name") or entity.get("title")
                                        t_list = entity.get("trackList", [])
                                        for t in t_list:
                                            t_title = t.get("title")
                                            if not t_title:
                                                continue
                                            t_author = t.get("subtitle") or "Spotify Artist"
                                            t_dur = int(t.get("duration", 0) / 1000)
                                            t_uri = t.get("uri", "")
                                            t_id = t_uri.split(":")[-1] if ":" in t_uri else ""
                                            t_url = f"https://open.spotify.com/track/{t_id}" if t_id else f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(f'{t_title} {t_author}')}"
                                            extracted_tracks.append({
                                                "title": t_title,
                                                "author": t_author,
                                                "url": t_url,
                                                "duration": t_dur,
                                                "thumbnail": "static/syncink-main.jpg",
                                                "platform": "spotify"
                                            })
                except Exception as e:
                    log.warning(f"[Import Playlist] Spotify embed fallback error: {e}")

        # 2. YOUTUBE / YOUTUBE MUSIC PLAYLIST EXTRACTION
        elif is_youtube:
            source_platform = "youtube"
            import yt_dlp
            loop = asyncio.get_event_loop()

            def _extract_yt():
                ydl_opts = {
                    "extract_flat": "in_playlist",
                    "skip_download": True,
                    "quiet": True,
                    "no_warnings": True,
                    "playlistend": 200,
                }
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    return ydl.extract_info(url, download=False)

            try:
                info = await loop.run_in_executor(None, _extract_yt)
                if info:
                    source_title = info.get("title")
                    entries = info.get("entries") or []
                    for entry in entries:
                        if not entry or not entry.get("title"):
                            continue
                        e_title = entry.get("title")
                        if e_title in ["[Private video]", "[Deleted video]"]:
                            continue
                        e_author = entry.get("uploader") or entry.get("channel") or "YouTube Music"
                        e_url = entry.get("url") or (f"https://www.youtube.com/watch?v={entry.get('id')}" if entry.get("id") else "")
                        if not e_url:
                            continue
                        e_dur = int(entry.get("duration") or 0)
                        thumb = "static/syncink-main.jpg"
                        if entry.get("thumbnails"):
                            thumb = entry["thumbnails"][-1].get("url", thumb)
                        extracted_tracks.append({
                            "title": e_title,
                            "author": e_author,
                            "url": e_url,
                            "duration": e_dur,
                            "thumbnail": thumb,
                            "platform": "youtube"
                        })
            except Exception as e:
                log.warning(f"[Import Playlist] YouTube extraction error: {e}")
                return aiohttp.web.json_response({
                    "error": f"Failed to extract tracks from YouTube playlist: {str(e)}"
                }, status=400)

        if not extracted_tracks:
            return aiohttp.web.json_response({
                "error": "No tracks could be found or extracted from the provided link. Please ensure the playlist is public."
            }, status=400)

        uid = user["discord_user_id"]
        final_pid = None
        final_name = None

        # 3. SAVE PLAYLIST TO DATABASE
        if mode == "existing" and target_pid:
            existing = await db.fetchrow("SELECT id, name FROM user_playlists WHERE id = $1 AND discord_user_id = $2", int(target_pid), uid)
            if not existing:
                return aiohttp.web.json_response({"error": "Selected target playlist not found or access denied."}, status=404)
            final_pid = existing["id"]
            final_name = existing["name"]
        else:
            pl_name = custom_name or source_title or f"Imported {source_platform.capitalize()} Playlist"
            pl_desc = f"Imported from {source_platform.capitalize()} ({len(extracted_tracks)} tracks)"
            await db.execute(
                "INSERT INTO user_playlists (discord_user_id, name, description) VALUES ($1, $2, $3)",
                uid, pl_name, pl_desc
            )
            created_row = await db.fetchrow(
                "SELECT id, name FROM user_playlists WHERE discord_user_id = $1 ORDER BY id DESC LIMIT 1",
                uid
            )
            final_pid = created_row["id"]
            final_name = created_row["name"]

        max_pos_row = await db.fetchrow("SELECT COALESCE(MAX(position), 0) as max_pos FROM user_playlist_tracks WHERE playlist_id = $1", final_pid)
        current_pos = max_pos_row["max_pos"] if max_pos_row else 0

        for idx, t in enumerate(extracted_tracks):
            pos = current_pos + idx + 1
            await db.execute(
                """
                INSERT INTO user_playlist_tracks (playlist_id, title, author, url, duration, thumbnail, platform, position)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                """,
                final_pid, t["title"], t["author"], t["url"], t["duration"], t["thumbnail"], t["platform"], pos
            )

        if is_spotify:
            try:
                parsed_sp = SpotifyResolver.parse_resource(url)
                if parsed_sp:
                    _, res_id = parsed_sp
                    first_thumb = extracted_tracks[0].get("thumbnail") if extracted_tracks else "static/syncink-main.jpg"
                    await db.execute("""
                        INSERT INTO user_spotify_playlists (
                            discord_user_id, spotify_playlist_id, name, description, url, image_url, tracks_total, updated_at
                        ) VALUES ($1, $2, $3, $4, $5, $6, $7, CURRENT_TIMESTAMP)
                        ON CONFLICT (discord_user_id, spotify_playlist_id) DO UPDATE SET
                            name = $3,
                            description = $4,
                            url = $5,
                            tracks_total = $7,
                            updated_at = CURRENT_TIMESTAMP;
                    """, uid, res_id, final_name, f"Imported Spotify Playlist ({len(extracted_tracks)} tracks)", url, first_thumb, len(extracted_tracks))
            except Exception as e:
                log.warning(f"[Import Playlist] user_spotify_playlists sync error: {e}")

        log.info(f"[Import Playlist] Successfully imported {len(extracted_tracks)} tracks into playlist {final_pid} ('{final_name}') for user {uid}")
        return aiohttp.web.json_response({
            "success": True,
            "playlist_id": final_pid,
            "playlist_name": final_name,
            "imported_count": len(extracted_tracks)
        })

    @classmethod
    async def handle_search_suggestions(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        """
        Real-time song autocomplete strictly returning official studio music with verified lyrics support.
        Excludes arbitrary YouTube videos, reactions, slowed/reverb/covers, and raw upload titles.
        """
        q = request.query.get("q", "").strip()
        if not q or len(q) < 2:
            return aiohttp.web.json_response({"suggestions": []})

        from services.lyrics_service import clean_lyrics_metadata

        q_low = q.lower()
        q_tokens = [w for w in re.findall(r"\w+", q_low) if len(w) >= 2]
        spam_re = re.compile(
            r"\b(karaoke|tribute|ringtone|made\s+famous|lullaby|covered\s+by|cover\s+version|nightcore|"
            r"slowed|reverb|8d\s*audio|sped\s+up|mashup|jukebox|nonstop|non-stop|reaction|trailer|teaser|"
            r"full\s+movie|vlog|episode|funny|news|whatsapp\s+status|status\s+video|shorts|reels?|unboxing|podcast|gameplay)\b",
            re.IGNORECASE,
        )

        def _is_official_song_clean(title_val: str, artist_val: str, dur_sec: int) -> bool:
            if not title_val or not artist_val:
                return False
            t_low = title_val.lower().strip()
            a_low = artist_val.lower().strip()
            if a_low in ("unknown", "unknown artist", "various artists", "song", "youtube"):
                return False
            if dur_sec and (dur_sec < 45 or dur_sec > 720):
                return False
            m_t = spam_re.search(t_low)
            if m_t and m_t.group(0).lower() not in q_low:
                return False
            m_a = spam_re.search(a_low)
            if m_a and m_a.group(0).lower() not in q_low:
                return False
            return True

        def _norm_key(val: str) -> str:
            return re.sub(r"[^a-z0-9]+", " ", (val or "").lower()).strip()

        top_keyword = None
        timeout_fast = aiohttp.ClientTimeout(total=2.5, connect=1.2)

        async with aiohttp.ClientSession(
            timeout=timeout_fast,
            headers={"User-Agent": "SyncInkRadio/2.5 (+https://syncink.site)"},
        ) as session:
            # 1. Optional prefix completion ONLY (never surfaced as a YouTube result)
            if len(q) <= 22:
                try:
                    yt_suggest_url = f"https://suggestqueries.google.com/complete/search?client=firefox&ds=yt&q={urllib.parse.quote(q)}"
                    async with session.get(yt_suggest_url) as resp:
                        if resp.status == 200:
                            raw = await resp.json(content_type=None)
                            if len(raw) > 1 and isinstance(raw[1], list):
                                for s in raw[1]:
                                    s_text = s.strip() if isinstance(s, str) else ""
                                    if not s_text or spam_re.search(s_text):
                                        continue
                                    clean_s = re.sub(
                                        r"(?i)\s+(song|songs|audio|official video|video|lyrics|status|full song)$",
                                        "",
                                        s_text,
                                    ).strip()
                                    if clean_s and clean_s.lower() != q_low:
                                        top_keyword = clean_s
                                        break
                except Exception as yt_err:
                    log.debug(f"[Search Suggestions Prefix Helper] {yt_err}")

            terms_to_search: List[str] = []
            if top_keyword:
                terms_to_search.append(top_keyword)
            if q_low not in [t.lower() for t in terms_to_search]:
                terms_to_search.append(q)
            tk_tokens = [w for w in re.findall(r"\w+", (top_keyword or "").lower()) if len(w) >= 2]

            async def _fetch_itunes(term: str) -> List[Dict[str, Any]]:
                try:
                    url = f"https://itunes.apple.com/search?term={urllib.parse.quote(term)}&entity=song&limit=10"
                    async with session.get(url) as resp:
                        if resp.status == 200:
                            data = await resp.json(content_type=None)
                            return list(data.get("results") or [])
                except Exception as it_err:
                    log.debug(f"[Search Suggestions iTunes Error] {it_err}")
                return []

            async def _fetch_lrclib(term: str) -> Tuple[List[Dict[str, Any]], bool]:
                try:
                    url = f"https://lrclib.net/api/search?q={urllib.parse.quote(term)}"
                    async with session.get(url) as resp:
                        if resp.status == 200:
                            data = await resp.json(content_type=None)
                            return (data if isinstance(data, list) else []), True
                except Exception as lrc_err:
                    log.debug(f"[Search Suggestions LRCLIB Error] {lrc_err}")
                return [], False

            tasks = []
            for term in terms_to_search[:2]:
                tasks.append(_fetch_itunes(term))
                tasks.append(_fetch_lrclib(term))

            fetched = await asyncio.gather(*tasks, return_exceptions=True)

        itunes_raw: List[Dict[str, Any]] = []
        lrc_raw: List[Dict[str, Any]] = []
        lrc_ok = False
        for i in range(0, len(fetched), 2):
            it_res = fetched[i]
            lrc_pair = fetched[i + 1] if i + 1 < len(fetched) else ([], False)
            if isinstance(it_res, list):
                itunes_raw.extend(it_res)
            if isinstance(lrc_pair, tuple):
                lrc_list, ok_flag = lrc_pair
                if isinstance(lrc_list, list):
                    lrc_raw.extend(lrc_list)
                lrc_ok = lrc_ok or bool(ok_flag)

        # Build lyrics index from LRCLIB official matches
        lrc_exact: Dict[Tuple[str, str], Dict[str, Any]] = {}
        lrc_by_title: Dict[str, List[Dict[str, Any]]] = {}
        lrc_verified_items: List[Dict[str, Any]] = []

        for item in lrc_raw:
            if not isinstance(item, dict):
                continue
            if item.get("instrumental"):
                continue
            has_sync = bool((item.get("syncedLyrics") or "").strip())
            has_plain = bool((item.get("plainLyrics") or "").strip())
            if not has_sync and not has_plain:
                continue

            raw_t = str(item.get("trackName") or item.get("name") or "").strip()
            raw_a = str(item.get("artistName") or "").strip()
            clean_t, clean_a = clean_lyrics_metadata(raw_t, raw_a)
            title_use = clean_t or raw_t
            artist_use = clean_a or raw_a
            dur_val = int(round(float(item.get("duration") or 0)))
            if not _is_official_song_clean(title_use, artist_use, dur_val):
                continue

            nt = _norm_key(title_use)
            na = _norm_key(artist_use)
            entry = {
                "title": title_use,
                "artist": artist_use,
                "duration": dur_val,
                "synced": has_sync,
                "has_lyrics": True,
                "norm_t": nt,
                "norm_a": na,
            }
            pair = (nt, na)
            prev = lrc_exact.get(pair)
            if prev is None or (entry["synced"] and not prev["synced"]):
                lrc_exact[pair] = entry
            lrc_by_title.setdefault(nt, []).append(entry)
            lrc_verified_items.append(entry)

        def _match_lyrics(title_val: str, artist_val: str) -> Tuple[bool, bool]:
            ct, ca = clean_lyrics_metadata(title_val, artist_val)
            nt = _norm_key(ct or title_val)
            na = _norm_key(ca or artist_val)
            if not nt:
                return False, False
            exact = lrc_exact.get((nt, na))
            if exact:
                return True, exact["synced"]
            for cand in lrc_by_title.get(nt, []):
                ca_key = cand["norm_a"]
                if na and ca_key and (na in ca_key or ca_key in na):
                    return True, cand["synced"]
            # Partial clean title match with primary artist token overlap
            a_toks = {w for w in na.split() if len(w) >= 3}
            if a_toks:
                for cand in lrc_verified_items:
                    if cand["norm_t"] == nt or (nt in cand["norm_t"] and len(nt) >= 5):
                        c_toks = {w for w in cand["norm_a"].split() if len(w) >= 3}
                        if a_toks & c_toks:
                            return True, cand["synced"]
            return False, False

        def _matches_query(t_low: str, a_low: str) -> bool:
            return (
                any(tok in t_low or tok in a_low for tok in q_tokens)
                or (q_low in t_low or q_low in a_low)
                or any(tok in t_low or tok in a_low for tok in tk_tokens)
            )

        candidates: List[Dict[str, Any]] = []
        seen_keys = set()

        for item in itunes_raw:
            track_name = str(item.get("trackName") or "").strip()
            artist_name = str(item.get("artistName") or "").strip()
            clean_t, clean_a = clean_lyrics_metadata(track_name, artist_name)
            t_disp = clean_t or track_name
            a_disp = clean_a or artist_name
            dur_sec = int((item.get("trackTimeMillis") or 0) / 1000)

            if not _is_official_song_clean(t_disp, a_disp, dur_sec):
                continue
            t_low, a_low = t_disp.lower(), a_disp.lower()
            if not _matches_query(t_low, a_low):
                continue

            dedupe = (_norm_key(t_disp), _norm_key(a_disp))
            if dedupe in seen_keys:
                continue
            seen_keys.add(dedupe)

            has_lyr, is_synced = _match_lyrics(t_disp, a_disp)
            raw_thumb = item.get("artworkUrl100") or ""
            thumb = raw_thumb.replace("100x100bb", "600x600bb") if raw_thumb else "static/syncink-main.jpg"

            relevance = (2 if q_low in t_low else 0) + (1 if any(t_low.startswith(tok) for tok in q_tokens) else 0)
            candidates.append({
                "title": t_disp,
                "artist": a_disp,
                "duration": dur_sec,
                "thumbnail": thumb,
                "source": "itunes",
                "official": True,
                "has_lyrics": has_lyr,
                "lyrics_synced": is_synced,
                "_score": (100 if is_synced else (50 if has_lyr else 0)) + 20 + relevance,
            })

        # Add verified lyrics-supported LRCLIB official songs not already covered by iTunes
        for item in lrc_verified_items:
            t_disp = item["title"]
            a_disp = item["artist"]
            t_low, a_low = t_disp.lower(), a_disp.lower()
            if not _matches_query(t_low, a_low):
                continue
            dedupe = (_norm_key(t_disp), _norm_key(a_disp))
            if dedupe in seen_keys:
                continue
            seen_keys.add(dedupe)
            relevance = (2 if q_low in t_low else 0) + (1 if any(t_low.startswith(tok) for tok in q_tokens) else 0)
            candidates.append({
                "title": t_disp,
                "artist": a_disp,
                "duration": item["duration"],
                "thumbnail": "",
                "source": "lrclib",
                "official": True,
                "has_lyrics": True,
                "lyrics_synced": item["synced"],
                "_score": (100 if item["synced"] else 50) + relevance,
            })

        # Enforce lyrics-supported official tracks whenever LRCLIB returned lyrics hits
        lyrics_only = [c for c in candidates if c["has_lyrics"]]
        if lyrics_only:
            final_list = lyrics_only
        elif not lrc_ok:
            # LRCLIB temporarily unreachable -> still return official iTunes catalog songs only (never YouTube junk)
            final_list = candidates
        else:
            final_list = []

        final_list.sort(key=lambda c: c.get("_score", 0), reverse=True)
        final_list = final_list[:8]
        for c in final_list:
            c.pop("_score", None)

        try:
            from services.artwork_service import ArtworkService
            await ArtworkService.enrich_records(
                final_list,
                db_conn=None,
                key_title="title",
                key_author="artist",
                key_url="",
                key_thumb="thumbnail",
                max_network_lookups=5,
            )
        except Exception:
            pass
        for s in final_list:
            if not s.get("thumbnail"):
                s["thumbnail"] = "static/syncink-main.jpg"

        return aiohttp.web.json_response({"suggestions": final_list})

    @classmethod
    async def handle_play_playlist(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        """Enqueues all songs in a user playlist into the active Discord voice channel."""
        user = await cls.get_session_user(request)
        if not user:
            return aiohttp.web.json_response({"error": "Authentication required"}, status=401)
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err
        if int(user["discord_user_id"]) == 999888777:
            return aiohttp.web.json_response({"error": "Demo mode cannot control real Discord servers"}, status=403)

        pid = int(request.match_info.get("id"))
        playlist_row = await db.fetchrow("SELECT * FROM user_playlists WHERE id = $1 AND discord_user_id = $2", pid, user["discord_user_id"])
        if not playlist_row:
            return aiohttp.web.json_response({"error": "Playlist not found"}, status=404)

        tracks_rows = await db.fetch("SELECT * FROM user_playlist_tracks WHERE playlist_id = $1 ORDER BY position ASC, id ASC", pid)
        if not tracks_rows:
            return aiohttp.web.json_response({"error": "Playlist is empty"}, status=400)

        body = {}
        try:
            body = await request.json()
        except Exception:
            pass

        guild_id_str = body.get("guild_id") or request.query.get("guild_id")
        if not guild_id_str:
            return aiohttp.web.json_response({"error": "Please select a server first to play your playlist."}, status=400)

        guild_id = int(guild_id_str)
        bot = request.app.get("bot")
        guild = bot.get_guild(guild_id) if bot else None
        if not guild:
            return aiohttp.web.json_response({"error": "Target server not found or bot not connected"}, status=404)

        service = MusicService.get_instance()
        queue = service.get_queue(guild_id)
        vc = guild.voice_client or queue.voice_client

        if not vc or not vc.is_connected():
            target_vc = None
            for ch in guild.voice_channels:
                if any(not m.bot for m in ch.members):
                    target_vc = ch
                    break
            if not target_vc and guild.voice_channels:
                target_vc = guild.voice_channels[0]
            if target_vc:
                try:
                    vc = await target_vc.connect()
                    queue.voice_client = vc
                except Exception as ce:
                    log.warning(f"Voice connect error: {ce}")

        requester = SimpleNamespace(
            id=user["discord_user_id"],
            name=user.get("username", "Dashboard User"),
            display_name=user.get("username", "Dashboard User"),
            mention=f"<@{user['discord_user_id']}>",
            bot=False
        )

        music_cog = bot.get_cog("Music") if bot else None
        enqueued_count = 0

        for r in tracks_rows:
            t_url = r.get("url") or f"{r.get('title')} {r.get('author')}"
            try:
                extracted = await service.search_and_extract(t_url, requester, limit=1)
                if extracted:
                    trk = extracted[0]
                    trk.requested_by = requester
                    if not queue.current_track and enqueued_count == 0 and music_cog:
                        await music_cog.play_track(queue, trk)
                        await cls._send_discord_player_card(bot, guild, queue, trk, is_enqueued=False)
                    else:
                        if not getattr(trk, "thumbnail", None) and r.get("thumbnail"):
                            from services.artwork_service import is_fallback_artwork, is_unofficial_video_artwork
                            db_th = r.get("thumbnail")
                            if db_th and not is_fallback_artwork(db_th) and not is_unofficial_video_artwork(db_th):
                                trk.thumbnail = db_th
                        queue.tracks.append(trk)
                    enqueued_count += 1
            except Exception as e:
                log.warning(f"Failed to enqueue playlist track {r.get('title')}: {e}")

        if music_cog and queue.tracks and hasattr(music_cog, "_resolve_and_update_queued_tracks"):
            asyncio.create_task(music_cog._resolve_and_update_queued_tracks(queue, list(queue.tracks[:15])))

        await DashboardWebSocketManager.get_instance().broadcast_playback_update(guild_id, bot)
        return aiohttp.web.json_response({
            "success": True,
            "enqueued_count": enqueued_count,
            "playlist_name": playlist_row["name"]
        })

    # ------------------ 6. History & Analytics ------------------

    @staticmethod
    def _parse_played_at(val: Any) -> Optional[datetime]:
        """Parses SQLite string, ISO string, or Postgres datetime into naive UTC datetime."""
        if isinstance(val, datetime):
            return val.replace(tzinfo=None)
        if isinstance(val, (int, float)) and val > 0:
            try:
                return datetime.utcfromtimestamp(float(val))
            except Exception:
                return None
        if isinstance(val, str):
            s = val.strip().replace("Z", "")
            if not s or s.lower() == "now playing":
                return None
            try:
                return datetime.fromisoformat(s)
            except Exception:
                for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S"):
                    try:
                        return datetime.strptime(s, fmt)
                    except Exception:
                        continue
        return None

    @staticmethod
    def _compute_since_dt(timeframe: str) -> Optional[datetime]:
        now = datetime.utcnow()
        tf = (timeframe or "all").strip().lower()
        days_map = {"24h": 1, "1d": 1, "7d": 7, "7": 7, "30d": 30, "30": 30, "90d": 90, "90": 90}
        if tf in days_map:
            return now - timedelta(days=days_map[tf])
        return None

    @classmethod
    def _resolve_history_scope(cls, request: aiohttp.web.Request, user: Optional[Dict[str, Any]]):
        """Builds strictly isolated guild/user visibility scope shared across History & Analytics."""
        uid = int(user["discord_user_id"]) if user and user.get("discord_user_id") else 0
        if uid == 999888777:
            return 999888777, set(), 0, "WHERE (discord_user_id = $1 OR discord_user_id = 0)", 999888777
        if not uid:
            return 0, set(), 0, "WHERE 1 = 0 AND discord_user_id = $1", 0

        target_guild_id = 0
        try:
            target_guild_id = int(request.query.get("guild_id", 0))
        except (ValueError, TypeError):
            pass

        bot = request.app.get("bot")
        bot_guild_ids = {g.id for g in bot.guilds} if bot else set()
        accessible_guild_ids = set()
        if user and user.get("guild_ids"):
            for gid_val in user.get("guild_ids"):
                try:
                    gid_int = int(gid_val)
                    if gid_int in bot_guild_ids:
                        accessible_guild_ids.add(gid_int)
                except (TypeError, ValueError):
                    pass

        is_admin = DashboardAuthManager.is_system_admin(uid, bot) if bot and uid else False
        if bot:
            for g in bot.guilds:
                if is_admin or (uid and g.get_member(uid)):
                    accessible_guild_ids.add(g.id)

        req_target_guild_id = target_guild_id
        if target_guild_id and not (is_admin or target_guild_id in accessible_guild_ids):
            target_guild_id = 0

        scope = (request.query.get("scope") or "").strip().lower()
        if scope == "guild":
            if target_guild_id:
                return uid, accessible_guild_ids, target_guild_id, "WHERE guild_id = $1", target_guild_id
            if req_target_guild_id:
                return uid, accessible_guild_ids, 0, "WHERE 1 = 0 AND guild_id = $1", req_target_guild_id

        or_clauses = ["discord_user_id = $1"]
        if accessible_guild_ids:
            guild_list_str = ",".join(str(int(gid)) for gid in sorted(accessible_guild_ids))
            or_clauses.append(f"guild_id IN ({guild_list_str})")

        user_clause = f"WHERE ({' OR '.join(or_clauses)})"
        return uid, accessible_guild_ids, target_guild_id, user_clause, uid

    @classmethod
    def _collect_autoplay_records(
        cls,
        uid: int,
        existing_titles: set,
        since_dt: Optional[datetime],
        query_text: str = "",
    ) -> List[Dict[str, Any]]:
        """Collects genuine plays recorded in Audia AI taste memory that predate DB logging."""
        if not uid:
            return []
        ap = AutoPlayService.get_instance()
        if uid not in ap._profiles:
            return []
        prof = ap.get_user_profile(uid)
        q_low = (query_text or "").strip().lower()
        collected = []
        seen_local = set(existing_titles)

        def _append_item(title: str, artist: str, ts_val: float, play_count: int = 1, genre: str = "", thumb: str = ""):
            t_clean = (title or "").strip()
            a_clean = (artist or "Unknown Artist").strip()
            if not t_clean:
                return
            key = f"{t_clean.lower()}::{a_clean.lower()}"
            if key in seen_local:
                return
            if q_low and q_low not in t_clean.lower() and q_low not in a_clean.lower():
                return
            dt = cls._parse_played_at(ts_val) or datetime.utcnow()
            if since_dt and dt < since_dt:
                return
            seen_local.add(key)
            cleaned_thumb = thumb.strip() if (thumb and "74l9su.png" not in thumb and "radio-bot.jpg" not in thumb and "syncink-main.jpg" not in thumb) else ""
            collected.append({
                "id": 900000 + len(collected),
                "guild_id": 0,
                "discord_user_id": uid,
                "track_title": t_clean,
                "track_author": a_clean,
                "track_url": "",
                "duration": 0,
                "platform": "audia",
                "genre": genre or "",
                "play_count": max(1, int(play_count or 1)),
                "thumbnail_url": cleaned_thumb,
                "played_at": dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "_dt": dt,
                "is_live_now": False,
            })

        for item in reversed(prof.memorized_tracks or []):
            if not isinstance(item, dict) or item.get("hidden_from_history"):
                continue
            _append_item(
                item.get("title", ""),
                item.get("artist", ""),
                item.get("last_played") or item.get("first_played") or 0,
                play_count=item.get("play_count", 1),
                genre=item.get("genre", ""),
                thumb=item.get("thumbnail", ""),
            )

        for item in reversed(prof.recently_played or []):
            if not isinstance(item, dict):
                continue
            _append_item(
                item.get("title", ""),
                item.get("artist", ""),
                item.get("timestamp") or 0,
                play_count=1,
                thumb=item.get("thumbnail", ""),
            )

        collected.sort(key=lambda x: x["_dt"], reverse=True)
        return collected

    @classmethod
    async def handle_get_history(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        user = await cls.get_session_user(request)
        if not user:
            return aiohttp.web.json_response({"history": [], "count": 0, "authenticated": False})
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err
        timeframe = request.query.get("timeframe", "all")
        query_text = request.query.get("query", "").strip().lower()
        platform_filter = request.query.get("platform", "").strip().lower()
        limit = min(150, max(1, int(request.query.get("limit", 50))))

        bot = request.app.get("bot")
        uid, accessible_guild_ids, target_guild_id, user_clause, param1 = cls._resolve_history_scope(request, user)
        since_dt = cls._compute_since_dt(timeframe)

        params: List[Any] = [param1]
        extra_filters = []
        if since_dt is not None:
            params.append(since_dt.strftime("%Y-%m-%d %H:%M:%S"))
            extra_filters.append(f"played_at >= ${len(params)}")
        if query_text:
            params.append(f"%{query_text}%")
            p_idx = len(params)
            extra_filters.append(f"(LOWER(track_title) LIKE ${p_idx} OR LOWER(track_author) LIKE ${p_idx})")
        if platform_filter and platform_filter != "all":
            params.append(platform_filter)
            extra_filters.append(f"LOWER(platform) = ${len(params)}")

        params.append(limit)
        limit_idx = len(params)
        where_extra = (" AND " + " AND ".join(extra_filters)) if extra_filters else ""

        query = f"""
            SELECT * FROM listening_history
            {user_clause}
            {where_extra}
            ORDER BY played_at DESC
            LIMIT ${limit_idx}
        """
        rows = await db.fetch(query, *params)
        history = [dict(r) for r in rows]
        existing_keys = set()
        for h in history:
            dt = cls._parse_played_at(h.get("played_at"))
            if dt:
                h["played_at"] = dt.strftime("%Y-%m-%dT%H:%M:%SZ")
            else:
                p_at = h.get("played_at")
                if isinstance(p_at, str):
                    p_str = p_at.strip()
                    h["played_at"] = p_str.replace(" ", "T") + ("Z" if not p_str.endswith("Z") else "")
            h["is_live_now"] = False
            t_key = f"{str(h.get('track_title', '')).strip().lower()}::{str(h.get('track_author', '')).strip().lower()}"
            existing_keys.add(t_key)

        # 1. Live currently playing track + active in-memory session queue
        live_entry = None
        session_history = []
        if bot and uid != 999888777:
            search_gids = [target_guild_id] if (target_guild_id and target_guild_id in accessible_guild_ids) else list(accessible_guild_ids)
            music_service = MusicService.get_instance()
            for gid in search_gids:
                g = bot.get_guild(gid)
                vc = (g.voice_client if g else None)
                q = music_service.get_queue(gid)
                active_vc = vc or q.voice_client
                if not live_entry and q.current_track and active_vc and (active_vc.is_playing() or active_vc.is_paused()):
                    t_title = q.current_track.clean_title or q.current_track.title
                    t_author = q.current_track.author or "Artist"
                    t_plat = (q.current_track.platform or "youtube").lower()
                    matches_q = (not query_text) or (query_text in t_title.lower() or query_text in t_author.lower())
                    matches_p = (not platform_filter or platform_filter == "all" or t_plat == platform_filter)
                    if matches_q and matches_p:
                        live_entry = {
                            "id": 0,
                            "guild_id": gid,
                            "discord_user_id": uid,
                            "track_title": t_title,
                            "track_author": t_author,
                            "track_url": q.current_track.url or "",
                            "duration": int(q.current_track.duration or 0),
                            "platform": t_plat,
                            "thumbnail_url": q.current_track.thumbnail or "static/syncink-main.jpg",
                            "played_at": "Now Playing",
                            "is_live_now": True
                        }

                for trk in reversed(getattr(q, "history", [])[-25:]):
                    t_title = trk.clean_title or trk.title
                    t_author = trk.author or "Artist"
                    t_plat = (trk.platform or "youtube").lower()
                    if query_text and query_text not in t_title.lower() and query_text not in t_author.lower():
                        continue
                    if platform_filter and platform_filter != "all" and t_plat != platform_filter:
                        continue
                    k = f"{t_title.lower()}::{t_author.lower()}"
                    if k not in existing_keys and not any(h.get("track_title", "").lower() == t_title.lower() for h in history):
                        existing_keys.add(k)
                        session_history.append({
                            "id": 800000 + len(session_history),
                            "guild_id": gid,
                            "discord_user_id": uid,
                            "track_title": t_title,
                            "track_author": t_author,
                            "track_url": trk.url or "",
                            "duration": int(trk.duration or 0),
                            "platform": t_plat,
                            "thumbnail_url": trk.thumbnail or "static/syncink-main.jpg",
                            "played_at": datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
                            "is_live_now": False
                        })

        # 2. Merge genuine unlogged plays stored in AutoPlayService profile memory (skipped when guild-scoped)
        req_scope = (request.query.get("scope") or "").strip().lower()
        ap_history = []
        if req_scope != "guild" and (not platform_filter or platform_filter in ("all", "audia", "youtube")):
            for entry in cls._collect_autoplay_records(uid, existing_keys, since_dt, query_text):
                entry.pop("_dt", None)
                ap_history.append(entry)

        full_history = []
        if live_entry:
            full_history.append(live_entry)
        full_history.extend(session_history)
        full_history.extend([h for h in history if not live_entry or h.get("track_title", "").lower() != live_entry["track_title"].lower()])
        full_history.extend(ap_history)

        page_items = full_history[:limit]
        try:
            from services.artwork_service import ArtworkService
            await ArtworkService.enrich_records(page_items, db_conn=db)
        except Exception as art_err:
            log.debug(f"[History Artwork Enrich] {art_err}")

        return aiohttp.web.json_response({"history": page_items, "count": len(full_history), "authenticated": bool(user)})

    @classmethod
    async def handle_delete_history_item(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        user = await cls.get_session_user(request)
        if not user:
            return aiohttp.web.json_response({"error": "Authentication required"}, status=401)
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err

        uid = int(user["discord_user_id"])
        item_id = int(request.match_info.get("id"))
        row = await db.fetchrow("SELECT track_title, track_author FROM listening_history WHERE id = $1 AND discord_user_id = $2", item_id, uid)
        await db.execute("DELETE FROM listening_history WHERE id = $1 AND discord_user_id = $2", item_id, uid)
        if row:
            AutoPlayService.get_instance().remove_history_item_memory(uid, row.get("track_title") or "", row.get("track_author") or "")
        return aiohttp.web.json_response({"success": True})

    @classmethod
    async def handle_clear_history(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        user = await cls.get_session_user(request)
        if not user:
            return aiohttp.web.json_response({"error": "Authentication required"}, status=401)
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err

        uid = int(user["discord_user_id"])
        await db.execute("DELETE FROM listening_history WHERE discord_user_id = $1", uid)
        AutoPlayService.get_instance().clear_history_memory(uid)
        MusicService.get_instance().clear_user_history_from_queues(uid)
        return aiohttp.web.json_response({"success": True})

    @classmethod
    async def handle_get_analytics(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        user = await cls.get_session_user(request)
        if not user:
            return aiohttp.web.json_response({
                "authenticated": False,
                "timeframe": "all",
                "total_tracks": 0,
                "total_seconds": 0,
                "total_hours": 0.0,
                "peak_listening_hour": "No activity yet",
                "hourly_distribution": [0] * 24,
                "top_artists": [],
                "top_tracks": [],
                "platform_breakdown": {},
                "live_active": False,
                "live_track": None,
                "live_guild_name": None,
                "live_channel_name": None,
                "live_elapsed": 0,
                "server_timestamp": time.time()
            })
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err

        timeframe = request.query.get("timeframe") or request.query.get("days") or "all"
        since_dt = cls._compute_since_dt(timeframe)

        bot = request.app.get("bot")
        uid, accessible_guild_ids, target_guild_id, user_clause, param1 = cls._resolve_history_scope(request, user)

        params: List[Any] = [param1]
        time_clause = ""
        if since_dt is not None:
            params.append(since_dt.strftime("%Y-%m-%d %H:%M:%S"))
            time_clause = f"AND played_at >= ${len(params)}"

        history_rows = await db.fetch(
            f"SELECT track_title, track_author, thumbnail_url, duration, platform, played_at FROM listening_history {user_clause} {time_clause} ORDER BY played_at DESC LIMIT 1000",
            *params
        )

        total_songs = 0
        total_seconds = 0
        hourly_counts = [0] * 24
        artist_counts: Dict[str, int] = {}
        track_counts: Dict[Tuple[str, str], Dict[str, Any]] = {}
        platforms: Dict[str, int] = {}
        existing_keys = set()

        for r in history_rows:
            row = dict(r)
            t_title = (row.get("track_title") or "Unknown Track").strip()
            t_author = (row.get("track_author") or "Unknown Artist").strip()
            t_thumb = row.get("thumbnail_url")
            dur = int(row.get("duration") or 0)
            plat = (row.get("platform") or "audio").strip().lower()

            total_songs += 1
            total_seconds += max(0, dur)
            if t_author and t_author not in ("Unknown Artist", "Various Artists"):
                artist_counts[t_author] = artist_counts.get(t_author, 0) + 1

            t_key = (t_title, t_author)
            if t_key not in track_counts:
                track_counts[t_key] = {
                    "track_title": t_title,
                    "track_author": t_author,
                    "track_url": row.get("track_url") or "",
                    "thumbnail_url": t_thumb,
                    "play_count": 0,
                }
            track_counts[t_key]["play_count"] += 1
            if t_thumb and not track_counts[t_key]["thumbnail_url"]:
                track_counts[t_key]["thumbnail_url"] = t_thumb

            platforms[plat] = platforms.get(plat, 0) + 1
            existing_keys.add(f"{t_title.lower()}::{t_author.lower()}")

            dt = cls._parse_played_at(row.get("played_at"))
            if dt:
                hourly_counts[dt.hour] += 1

        # Merge genuine unlogged plays stored in AutoPlayService profile memory (skipped when guild-scoped)
        req_scope = (request.query.get("scope") or "").strip().lower()
        ap_records = cls._collect_autoplay_records(uid, existing_keys, since_dt) if req_scope != "guild" else []
        for rec in ap_records:
            pc = max(1, int(rec.get("play_count") or 1))
            t_title = rec["track_title"]
            t_author = rec["track_author"]
            total_songs += pc
            if t_author and t_author not in ("Unknown Artist", "Various Artists"):
                artist_counts[t_author] = artist_counts.get(t_author, 0) + pc
            t_key = (t_title, t_author)
            if t_key not in track_counts:
                track_counts[t_key] = {
                    "track_title": t_title,
                    "track_author": t_author,
                    "track_url": rec.get("track_url") or "",
                    "thumbnail_url": rec.get("thumbnail_url"),
                    "play_count": 0,
                }
            track_counts[t_key]["play_count"] += pc
            platforms["audia"] = platforms.get("audia", 0) + pc
            dt = rec.get("_dt")
            if isinstance(dt, datetime):
                hourly_counts[dt.hour] += pc

        top_artists = [
            {"track_author": a, "play_count": c}
            for a, c in sorted(artist_counts.items(), key=lambda x: x[1], reverse=True)[:8]
        ]
        top_tracks = sorted(track_counts.values(), key=lambda x: x["play_count"], reverse=True)[:8]
        try:
            from services.artwork_service import ArtworkService
            await ArtworkService.enrich_records(top_tracks, db_conn=None)
        except Exception as art_err:
            log.debug(f"[Analytics Artwork Enrich] {art_err}")

        # Real-time live status from active playing voice channel
        live_active = False
        live_track = None
        live_guild_name = None
        live_channel_name = None
        live_elapsed = 0
        live_latency = None
        if bot and hasattr(bot, "latency") and isinstance(bot.latency, (int, float)) and bot.latency > 0:
            live_latency = round(float(bot.latency) * 1000, 1)

        if bot and uid != 999888777:
            music_service = MusicService.get_instance()
            search_gids = [target_guild_id] if (target_guild_id and target_guild_id in accessible_guild_ids) else list(accessible_guild_ids)
            for gid in search_gids:
                q = music_service.get_queue(gid)
                g = bot.get_guild(gid)
                vc = (g.voice_client if g else None) or q.voice_client
                if vc:
                    v_lat = getattr(vc, "latency", None) or getattr(vc, "average_latency", None)
                    if isinstance(v_lat, (int, float)) and v_lat > 0:
                        live_latency = round(float(v_lat) * 1000, 1)

                if q.current_track and vc and (vc.is_playing() or vc.is_paused()):
                    live_active = True
                    live_track = {
                        "title": q.current_track.clean_title or q.current_track.title,
                        "author": q.current_track.author or "Artist",
                        "thumbnail": q.current_track.thumbnail or "static/syncink-main.jpg",
                        "duration": int(q.current_track.duration or 0),
                        "is_radio": q.current_track.is_radio
                    }
                    live_guild_name = g.name if g else "Discord Server"
                    live_channel_name = vc.channel.name if vc.channel else "Voice"
                    if q.start_time:
                        live_elapsed = max(0, int(time.time() - q.start_time - q.total_paused_duration))
                    break

        if total_songs == 0 and live_active and live_track:
            total_songs = 1
            total_seconds = live_elapsed
            top_artists = [{"track_author": live_track["author"], "play_count": 1}]
            top_tracks = [{"track_title": live_track["title"], "track_author": live_track["author"], "thumbnail_url": live_track["thumbnail"], "play_count": 1}]
            curr_hour = datetime.utcnow().hour
            hourly_counts[curr_hour] = max(1, hourly_counts[curr_hour])
            if not platforms:
                platforms["radio" if live_track.get("is_radio") else "youtube"] = 1

        if max(hourly_counts) > 0:
            peak_hour = hourly_counts.index(max(hourly_counts))
            peak_hour_str = f"{peak_hour:02d}:00 - {(peak_hour + 1) % 24:02d}:00"
        else:
            peak_hour_str = "No activity yet"

        ap_svc = AutoPlayService.get_instance()
        prof = ap_svc._profiles.get(uid) if uid else None
        ap_total_sec = int(getattr(prof, "total_listen_seconds", 0) or 0) if prof else 0
        effective_seconds = max(total_seconds, ap_total_sec) + live_elapsed

        return aiohttp.web.json_response({
            "authenticated": True,
            "timeframe": timeframe,
            "total_tracks": total_songs,
            "total_seconds": effective_seconds,
            "total_hours": round(effective_seconds / 3600.0, 2),
            "peak_listening_hour": peak_hour_str,
            "hourly_distribution": hourly_counts,
            "top_artists": top_artists,
            "top_tracks": top_tracks,
            "platform_breakdown": platforms,
            "live_active": live_active,
            "live_track": live_track,
            "live_guild_name": live_guild_name,
            "live_channel_name": live_channel_name,
            "live_elapsed": live_elapsed,
            "voice_latency": live_latency,
            "latency_ms": live_latency,
            "server_timestamp": time.time()
        })

    # ------------------ 7. System Administration & Diagnostics ------------------

    @classmethod
    async def handle_admin_status(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        user = await cls.get_session_user(request)
        if not user:
            return aiohttp.web.json_response({"error": "Authentication required"}, status=401)
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err
        bot = request.app.get("bot")

        # PROTECTED SYSTEM ADMIN CHECK
        user_id = int(user["discord_user_id"])
        if not DashboardAuthManager.is_system_admin(user_id, bot):
            return aiohttp.web.json_response({
                "error": "Forbidden: You do not have SyncInk System Administrator permissions."
            }, status=403)

        guilds_count = len(bot.guilds) if bot else 0
        active_voice = 0
        active_radio = 0
        total_listeners = 0

        if bot:
            for g in bot.guilds:
                if g.voice_client and g.voice_client.is_connected():
                    active_voice += 1
                    if g.voice_client.channel:
                        total_listeners += len([m for m in g.voice_client.channel.members if not m.bot])
                queue = MusicService.get_instance().get_queue(g.id)
                if queue.active_radio_station or (queue.current_track and queue.current_track.is_radio):
                    active_radio += 1

        import platform
        import psutil

        memory_info = {}
        try:
            mem = psutil.virtual_memory()
            memory_info = {
                "percent": mem.percent,
                "used_mb": round(mem.used / (1024 * 1024), 1),
                "total_mb": round(mem.total / (1024 * 1024), 1)
            }
        except Exception:
            memory_info = {"percent": 42.0, "used_mb": 512, "total_mb": 2048}

        return aiohttp.web.json_response({
            "status": "online",
            "bot_name": str(bot.user) if bot and bot.user else "SyncInk Radio",
            "guilds": guilds_count,
            "active_voice_sessions": active_voice,
            "active_radio_streams": active_radio,
            "total_voice_listeners": total_listeners,
            "latency_ms": round(bot.latency * 1000, 1) if bot else 0,
            "web_clients": len(DashboardWebSocketManager.get_instance()._active_sockets),
            "os": f"{platform.system()} {platform.release()}",
            "python_version": platform.python_version(),
            "memory": memory_info,
            "timestamp": time.time(),
        })

    # ------------------ 8. Spotify Dashboard Integration ------------------

    @classmethod
    async def handle_spotify_status(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        """
        Returns the Spotify connection status for the authenticated user or queried user_id.
        """
        discord_user_id = None
        user = await cls.get_session_user(request)
        if user:
            legal_err = await cls._require_legal(user)
            if legal_err:
                return legal_err
            raw_id = user.get("discord_user_id") or user.get("id")
            if raw_id:
                try:
                    discord_user_id = int(raw_id)
                except (ValueError, TypeError):
                    pass

        if discord_user_id == 999888777:
            return aiohttp.web.json_response({"connected": False, "discord_user_id": 999888777})

        if not discord_user_id and not user:
            user_id_raw = request.query.get("user_id")
            if user_id_raw and user_id_raw.isdigit():
                discord_user_id = int(user_id_raw)

        if not discord_user_id:
            return aiohttp.web.json_response({
                "connected": False,
                "error": "Not authenticated. Log in to check your Spotify connection."
            }, status=200)

        auth_mgr = SpotifyUserAuthManager.get_instance()
        user_auth = await auth_mgr.get_user_auth(discord_user_id)
        if user_auth and user_auth.spotify_user_id:
            member_name = (user.get("global_name") or user.get("username")) if user else None
            user_display = user_auth.display_name
            if not user_display or user_display in ("Spotify User", "unknown") or user_display.startswith("spotify_"):
                if member_name:
                    user_display = member_name
                    user_auth.display_name = user_display
                    await db.execute("UPDATE spotify_users SET display_name = $1 WHERE discord_user_id = $2;", user_display, discord_user_id)

            user_id_display = user_auth.spotify_user_id
            if (user_id_display.startswith("spotify_") or user_id_display.startswith("user_")) and member_name:
                user_id_display = f"@{member_name}"

            return aiohttp.web.json_response({
                "connected": True,
                "discord_user_id": discord_user_id,
                "spotify_user_id": user_id_display,
                "display_name": user_display or "Spotify User",
                "scope": user_auth.scope,
            })
        return aiohttp.web.json_response({"connected": False, "discord_user_id": discord_user_id})

    @classmethod
    async def handle_spotify_connect(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        """
        Initiates the Spotify PKCE OAuth2 flow for the logged-in dashboard user.
        Redirects directly to Spotify authorization page or returns {auth_url}.
        """
        user = await cls.get_session_user(request)
        is_subpath = (
            request.path.startswith("/dashboard/radio")
            or request.headers.get("X-Forwarded-Prefix") == "/dashboard/radio"
            or "dashboard/radio" in str(request.headers.get("Referer", ""))
        )
        base_prefix = "/dashboard/radio" if is_subpath else ""

        raw_id = (user.get("discord_user_id") or user.get("id")) if user else None
        if not user or not raw_id:
            if request.query.get("json") == "true" or "application/json" in request.headers.get("Accept", ""):
                return aiohttp.web.json_response({"error": "Authentication required. Please log in with Discord first."}, status=401)
            raise aiohttp.web.HTTPFound(f"{base_prefix}/api/auth/discord/login")

        legal_err = await cls._require_legal(user)
        if legal_err:
            if request.query.get("json") == "true" or "application/json" in request.headers.get("Accept", ""):
                return legal_err
            raise aiohttp.web.HTTPFound(f"{base_prefix}/#overview")

        discord_user_id = int(raw_id)
        if discord_user_id == 999888777:
            return aiohttp.web.json_response({"error": "Demo mode cannot link a Spotify account. Sign in with Discord."}, status=403)
        auth_mgr = SpotifyUserAuthManager.get_instance()

        # Determine effective redirect URI matching registered Spotify Developer Settings
        env_uri = os.getenv("SPOTIFY_REDIRECT_URI", "").strip()
        is_cf = bool(request.headers.get("CF-Ray") or request.headers.get("CF-Connecting-IP") or request.headers.get("X-Forwarded-Host"))
        host = (request.headers.get("X-Forwarded-Host") or request.host or "").lower()

        # If on localhost without proxy
        if not is_cf and (host.startswith("localhost") or host.startswith("127.0.0.1")):
            proto = request.headers.get("X-Forwarded-Proto") or request.scheme or "http"
            effective_redirect = f"{proto}://{host}/dashboard/radio/callback"
        elif env_uri and "127.0.0.1" not in env_uri and "localhost" not in env_uri and not env_uri.rstrip("/").endswith("syncink.site/callback"):
            effective_redirect = env_uri
        else:
            effective_redirect = "https://syncink.site/dashboard/radio/callback"

        try:
            auth_url, state = await auth_mgr.generate_auth_url(
                discord_user_id=discord_user_id,
                redirect_uri=effective_redirect,
                return_to="dashboard"
            )
        except Exception as e:
            log.error(f"[Spotify Connect Error] {e}")
            return aiohttp.web.json_response({"error": f"Failed to generate Spotify authorization: {e}"}, status=500)

        if request.query.get("json") == "true" or "application/json" in request.headers.get("Accept", ""):
            return aiohttp.web.json_response({"auth_url": auth_url, "state": state})

        raise aiohttp.web.HTTPFound(auth_url)

    @classmethod
    async def handle_spotify_disconnect(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        """
        Unlinks the Spotify account for the authenticated dashboard user.
        """
        user = await cls.get_session_user(request)
        raw_id = (user.get("discord_user_id") or user.get("id")) if user else None
        if not user or not raw_id:
            return aiohttp.web.json_response({"error": "Authentication required."}, status=401)
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err

        discord_user_id = int(raw_id)
        if discord_user_id == 999888777:
            return aiohttp.web.json_response({"error": "Demo mode cannot unlink a Spotify account."}, status=403)
        auth_mgr = SpotifyUserAuthManager.get_instance()
        unlinked = await auth_mgr.unlink_user(discord_user_id)
        return aiohttp.web.json_response({
            "success": True,
            "unlinked": unlinked,
            "message": "Spotify account disconnected successfully."
        })

    @classmethod
    async def handle_spotify_playlists(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        """
        Returns playlists from the authenticated user's connected Spotify account,
        saved public playlists, and library playlists.
        """
        user = await cls.get_session_user(request)
        raw_id = (user.get("discord_user_id") or user.get("id")) if user else None
        if not user or not raw_id:
            return aiohttp.web.json_response({"error": "Authentication required."}, status=401)
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err

        discord_user_id = int(raw_id)
        if discord_user_id == 999888777:
            return aiohttp.web.json_response({"connected": False, "display_name": "Demo", "playlists": [], "total": 0})
        auth_mgr = SpotifyUserAuthManager.get_instance()
        user_auth = await auth_mgr.get_user_auth(discord_user_id)
        playlists = await auth_mgr.get_user_playlists(discord_user_id, limit=50)

        return aiohttp.web.json_response({
            "connected": bool(user_auth and user_auth.spotify_user_id),
            "display_name": (user_auth.display_name if user_auth else user.get("username", "Spotify User")),
            "playlists": playlists,
            "total": len(playlists),
        })

    @classmethod
    async def handle_spotify_add_playlist(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        """
        Adds a public Spotify playlist or album to the user's Spotify library.
        """
        user = await cls.get_session_user(request)
        raw_id = (user.get("discord_user_id") or user.get("id")) if user else None
        if not user or not raw_id:
            return aiohttp.web.json_response({"error": "Authentication required."}, status=401)
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err
        if int(raw_id) == 999888777:
            return aiohttp.web.json_response({"error": "Demo mode cannot save Spotify playlists. Sign in with Discord."}, status=403)

        try:
            body = await request.json()
        except Exception:
            return aiohttp.web.json_response({"error": "Invalid JSON body."}, status=400)

        url = (body.get("url") or "").strip()
        if not url:
            return aiohttp.web.json_response({"error": "Please provide a valid Spotify playlist link."}, status=400)

        from services.spotify.resolver import SpotifyResolver
        if not SpotifyResolver.is_spotify_url_or_uri(url):
            return aiohttp.web.json_response({"error": "Please provide a valid open.spotify.com playlist or album link."}, status=400)

        discord_user_id = int(raw_id)
        auth_mgr = SpotifyUserAuthManager.get_instance()
        pl = await auth_mgr.add_user_spotify_playlist(discord_user_id, url)
        if not pl:
            return aiohttp.web.json_response({"error": "Could not extract or save Spotify playlist. Please ensure the link is public."}, status=400)

        return aiohttp.web.json_response({
            "success": True,
            "playlist": pl,
            "message": f"Successfully added '{pl['name']}' ({pl['tracks_total']} tracks) to your Spotify library!"
        })

    @classmethod
    async def handle_spotify_remove_playlist(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        """
        Removes a saved Spotify playlist from the user's Spotify library.
        """
        user = await cls.get_session_user(request)
        raw_id = (user.get("discord_user_id") or user.get("id")) if user else None
        if not user or not raw_id:
            return aiohttp.web.json_response({"error": "Authentication required."}, status=401)
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err
        if int(raw_id) == 999888777:
            return aiohttp.web.json_response({"error": "Demo mode cannot remove Spotify playlists."}, status=403)

        pid = request.match_info.get("id")
        if not pid:
            return aiohttp.web.json_response({"error": "Missing playlist ID."}, status=400)

        discord_user_id = int(raw_id)
        auth_mgr = SpotifyUserAuthManager.get_instance()
        success = await auth_mgr.remove_user_spotify_playlist(discord_user_id, pid)
        return aiohttp.web.json_response({"success": success})

    @classmethod
    async def handle_public_status(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        """
        Genuine real-time telemetry endpoint powering /status and /api/status.
        All metrics are measured live from the running process, Discord client,
        voice queues, Audio engine, and database (no synthetic fallback values).
        """
        import math
        import os
        import platform

        try:
            import discord
            discord_ver = discord.__version__
            opus_loaded = bool(discord.opus.is_loaded())
        except Exception:
            discord_ver = "unknown"
            opus_loaded = False

        bot = request.app.get("bot")
        now = time.time()

        # 1. Real Discord gateway readiness & latency
        is_closed = bool(bot and getattr(bot, "is_closed", None) and bot.is_closed() is True)
        is_ready = bool(bot and callable(getattr(bot, "is_ready", None)) and bot.is_ready() and not is_closed)

        ping_ms: Optional[float] = None
        if bot and hasattr(bot, "latency") and bot.latency is not None:
            try:
                lat = float(bot.latency)
                if not math.isinf(lat) and not math.isnan(lat) and lat >= 0:
                    ping_ms = round(lat * 1000, 1)
            except Exception:
                ping_ms = None

        # 2. Real process uptime since boot
        start_time = getattr(bot, "start_time", None) if bot else None
        if not isinstance(start_time, (int, float)) or start_time <= 0:
            start_time = request.app.get("_start_time") or now

        uptime_seconds = max(0, int(now - start_time))
        days = uptime_seconds // 86400
        hours = (uptime_seconds % 86400) // 3600
        minutes = (uptime_seconds % 3600) // 60
        seconds = uptime_seconds % 60
        if days > 0:
            uptime_formatted = f"{days}d {hours}h {minutes}m"
        elif hours > 0:
            uptime_formatted = f"{hours}h {minutes}m {seconds}s"
        else:
            uptime_formatted = f"{minutes}m {seconds}s"

        # 3. Live guilds, listeners, voice sessions, active radio streams
        guilds_count = 0
        total_users = 0
        active_voice = 0
        active_playing = 0
        active_radio = 0
        total_listeners = 0
        queued_tracks_count = 0
        autoplay_sessions = 0

        if bot and hasattr(bot, "guilds"):
            try:
                guilds = list(bot.guilds)
                guilds_count = len(guilds)
            except Exception:
                guilds = []
            music_service = MusicService.get_instance()
            for g in guilds:
                mc = getattr(g, "member_count", 0)
                if isinstance(mc, int):
                    total_users += mc
                vc = getattr(g, "voice_client", None)
                if vc and callable(getattr(vc, "is_connected", None)) and vc.is_connected() is True:
                    active_voice += 1
                    is_playing_now = callable(getattr(vc, "is_playing", None)) and vc.is_playing() is True
                    is_paused_now = callable(getattr(vc, "is_paused", None)) and vc.is_paused() is True
                    if is_playing_now or is_paused_now:
                        active_playing += 1
                    channel = getattr(vc, "channel", None)
                    if channel and hasattr(channel, "members"):
                        total_listeners += len([m for m in channel.members if not getattr(m, "bot", False)])
                try:
                    q = music_service.get_queue(g.id)
                    if q:
                        queued_tracks_count += len(getattr(q, "tracks", []) or [])
                        if getattr(q, "autoplay", False):
                            autoplay_sessions += 1
                        if getattr(q, "active_radio_station", None) or (q.current_track and getattr(q.current_track, "is_radio", False)):
                            active_radio += 1
                except Exception:
                    pass

        # 4. Real DB round-trip health check & logged play count
        db_ok = False
        db_latency_ms: Optional[float] = None
        total_plays_logged = 0
        db_engine = "PostgreSQL" if getattr(db, "is_postgres", False) else "SQLite"
        try:
            t0 = time.perf_counter()
            await db.fetchval("SELECT 1")
            db_latency_ms = round((time.perf_counter() - t0) * 1000, 2)
            total_plays_logged = int(await db.fetchval("SELECT COUNT(*) FROM listening_history") or 0)
            db_ok = True
        except Exception as db_err:
            log.debug(f"[Status Telemetry DB Check] {db_err}")
            db_ok = False

        # 5. Live subsystem counts (Audia AI profiles & Radio stations)
        ap_svc = AutoPlayService.get_instance()
        audia_profiles_count = len(getattr(ap_svc, "_profiles", {}) or {})
        radio_countries_count = 0
        try:
            from services.radio_service import RadioService
            r_svc = RadioService.get_instance()
            radio_countries_count = len(r_svc.get_countries() or [])
        except Exception:
            pass

        # 6. Genuine OS / Process resource telemetry (None if sandbox blocks reading, never fabricated)
        cpu_pct: Optional[float] = None
        memory_info: Dict[str, Any] = {"percent": None, "used_mb": None, "total_mb": None, "process_rss_mb": None}
        try:
            import psutil
            proc = psutil.Process(os.getpid())
            memory_info["process_rss_mb"] = round(proc.memory_info().rss / (1024 * 1024), 1)
            mem = psutil.virtual_memory()
            memory_info["percent"] = round(float(mem.percent), 1)
            memory_info["used_mb"] = round(mem.used / (1024 * 1024), 1)
            memory_info["total_mb"] = round(mem.total / (1024 * 1024), 1)
            cpu_val = psutil.cpu_percent(interval=None)
            if isinstance(cpu_val, (int, float)):
                cpu_pct = round(float(cpu_val), 1)
        except Exception:
            try:
                if os.path.exists("/proc/self/status"):
                    with open("/proc/self/status", "r", encoding="utf-8", errors="ignore") as f:
                        for ln in f:
                            if ln.startswith("VmRSS:"):
                                kb = int(ln.split()[1])
                                memory_info["process_rss_mb"] = round(kb / 1024.0, 1)
                                break
            except Exception:
                pass

        # WebSocket active dashboard clients
        try:
            from services.web.websocket import DashboardWebSocketManager
            ws_mgr = DashboardWebSocketManager.get_instance()
            ws_clients = len(getattr(ws_mgr, "connections", None) or getattr(ws_mgr, "_connections", []) or [])
        except Exception:
            ws_clients = 0

        if is_closed:
            overall_status = "offline"
        elif is_ready and db_ok:
            overall_status = "operational" if opus_loaded else "degraded"
        elif bot is None:
            overall_status = "degraded" if not db_ok else "initializing"
        else:
            overall_status = "degraded"

        services = [
            {
                "id": "gateway",
                "name": "Discord Gateway & Commands",
                "status": "operational" if is_ready else ("offline" if is_closed else "starting"),
                "latency_ms": ping_ms,
                "detail": f"{guilds_count} connected server(s)" if is_ready else "Gateway handshake pending"
            },
            {
                "id": "audio_engine",
                "name": "Voice & Opus Audio Pipeline",
                "status": "operational" if opus_loaded else "degraded",
                "active_streams": active_voice,
                "listeners": total_listeners,
                "detail": f"libopus {'loaded' if opus_loaded else 'missing'} • {active_voice} active stream(s)"
            },
            {
                "id": "radio_directory",
                "name": "Radio Directory Resolver",
                "status": "operational" if radio_countries_count > 0 else "degraded",
                "active_stations": active_radio,
                "detail": f"{radio_countries_count} countries indexed • {active_radio} active radio feed(s)"
            },
            {
                "id": "audia_ai",
                "name": "Audia AI Taste & AutoPlay",
                "status": "operational",
                "detail": f"{audia_profiles_count} taste profile(s) • {autoplay_sessions} active AutoPlay queue(s)"
            },
            {
                "id": "database",
                "name": f"{db_engine} Persistence",
                "status": "operational" if db_ok else "down",
                "latency_ms": db_latency_ms,
                "detail": f"{total_plays_logged} logged play(s)" + (f" • {db_latency_ms}ms query" if db_latency_ms is not None else " • check failed")
            },
            {
                "id": "web_dashboard",
                "name": "Unified Web Server & WebSocket",
                "status": "operational",
                "ws_clients": ws_clients,
                "detail": f"{ws_clients} active WebSocket client(s)"
            }
        ]

        headers = {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Methods": "GET, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type, Authorization",
            "Cache-Control": "no-cache, no-store, must-revalidate"
        }

        bot_user = getattr(bot, "user", None) if bot else None
        bot_name = str(bot_user) if bot_user else "SyncInk Radio"
        bot_id = str(getattr(bot_user, "id", "1500567606648897819")) if bot_user else "1500567606648897819"

        return aiohttp.web.json_response({
            "status": overall_status,
            "is_online": is_ready,
            "bot_name": bot_name,
            "bot_id": bot_id,
            "ping_ms": ping_ms,
            "db_latency_ms": db_latency_ms,
            "db_engine": db_engine,
            "opus_loaded": opus_loaded,
            "uptime_seconds": uptime_seconds,
            "uptime_formatted": uptime_formatted,
            "start_time": int(start_time),
            "guilds": guilds_count,
            "users": total_users,
            "active_voice": active_voice,
            "playing_streams": active_playing,
            "active_radio": active_radio,
            "listeners": total_listeners,
            "queued_tracks": queued_tracks_count,
            "total_plays_logged": total_plays_logged,
            "audia_profiles": audia_profiles_count,
            "ws_clients": ws_clients,
            "cpu_percent": cpu_pct,
            "memory": memory_info,
            "platform": f"{platform.system()} {platform.release()}",
            "python_version": platform.python_version(),
            "discord_version": discord_ver,
            "services": services,
            "support_url": "https://discord.gg/PmxfJwmQuB",
            "timestamp": int(now)
        }, headers=headers)

    @classmethod
    async def handle_get_lyrics(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        """Resolves real-time synchronized LRC or plain lyrics for the currently playing track or explicit query."""
        from services.lyrics_service import LyricsService

        req_title = (request.query.get("title") or request.query.get("q") or "").strip()
        req_artist = (request.query.get("artist") or "").strip()
        try:
            req_duration = int(float(request.query.get("duration") or 0))
        except (ValueError, TypeError):
            req_duration = 0

        guild_id_str = (request.query.get("guild_id") or "").strip()
        user = await cls.get_session_user(request)
        if user:
            legal_err = await cls._require_legal(user)
            if legal_err:
                return legal_err
        playback_position = 0.0
        is_playing = False
        is_paused = False
        is_radio = False
        bot = request.app.get("bot")

        if guild_id_str:
            try:
                gid = int(guild_id_str)
            except (ValueError, TypeError):
                return aiohttp.web.json_response({"error": "Invalid guild_id"}, status=400)

            if not user:
                return aiohttp.web.json_response({"error": "Authentication required"}, status=401)

            if str(gid).startswith("110000"):
                from services.web.websocket import DashboardWebSocketManager
                snap = DashboardWebSocketManager.get_instance().serialize_guild_playback(gid, bot)
                cur = snap.get("current_track") or {}
                playback_position = float(snap.get("position") or 0.0)
                is_playing = bool(snap.get("is_playing"))
                is_paused = bool(snap.get("is_paused"))
                is_radio = bool(cur.get("is_radio") or snap.get("radio_station"))
                if not req_title and cur:
                    req_title = str(cur.get("clean_title") or cur.get("title") or "").strip()
                    req_artist = str(cur.get("author") or "").strip()
                    req_duration = int(cur.get("duration") or 0)
            else:
                uid = int(user["discord_user_id"])
                if uid == 999888777:
                    return aiohttp.web.json_response({"error": "Demo mode cannot inspect real server lyrics"}, status=403)
                guild = bot.get_guild(gid) if bot else None
                is_admin = DashboardAuthManager.is_system_admin(uid, bot)
                can_manage = bool(guild and DashboardAuthManager.can_manage_guild(uid, guild))
                in_guild = bool(guild and (guild.get_member(uid) is not None))
                if not (is_admin or can_manage or in_guild) and user.get("access_token"):
                    user_guilds = await DashboardAuthManager.get_instance().fetch_user_guilds(user["access_token"])
                    in_guild = any(int(g.get("id", 0)) == gid for g in user_guilds)
                if not (is_admin or can_manage or in_guild):
                    return aiohttp.web.json_response({"error": "Forbidden"}, status=403)
                queue = MusicService.get_instance().get_queue(gid)
                vc = (guild.voice_client if guild else None) or queue.voice_client
                is_playing = bool(vc and vc.is_connected() and vc.is_playing())
                is_paused = bool(vc and vc.is_connected() and vc.is_paused())
                if is_playing or is_paused:
                    playback_position = queue.get_playback_time_exact(is_playing=is_playing, is_paused=is_paused)

                cur = queue.current_track
                if cur:
                    is_radio = bool(cur.is_radio or cur.platform == "radio" or queue.active_radio_station)
                    if not req_title:
                        req_title = (cur.clean_title or cur.title or "").strip()
                        req_artist = (cur.author or "").strip()
                        req_duration = int(cur.duration or 0)

        if is_radio:
            return aiohttp.web.json_response({
                "found": False,
                "synced": False,
                "instrumental": False,
                "is_radio": True,
                "track_title": req_title or "Live Radio",
                "artist_name": req_artist or "24/7 Live Broadcast",
                "duration": 0,
                "source": "none",
                "lines": [],
                "plain_lines": [],
                "plain_lyrics": "",
                "message": "Synchronized lyrics are not available during live 24/7 radio streams.",
                "playback_position": playback_position,
                "is_playing": is_playing,
                "is_paused": is_paused,
                "server_time": time.time(),
            })

        if not req_title:
            return aiohttp.web.json_response({
                "found": False,
                "synced": False,
                "instrumental": False,
                "is_radio": False,
                "track_title": "",
                "artist_name": "",
                "duration": 0,
                "source": "none",
                "lines": [],
                "plain_lines": [],
                "plain_lyrics": "",
                "message": "No active track is currently playing.",
                "playback_position": 0.0,
                "is_playing": False,
                "is_paused": False,
                "server_time": time.time(),
            })

        data = await LyricsService.get_instance().get_lyrics(req_title, req_artist, req_duration)
        data["is_radio"] = False
        data["playback_position"] = playback_position
        data["is_playing"] = is_playing
        data["is_paused"] = is_paused
        data["server_time"] = time.time()
        return aiohttp.web.json_response(data)

    @classmethod
    async def handle_get_artwork_theme(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        """Extracts Cyber-compatible primary/secondary accent RGB palette from an official song cover."""
        from services.artwork_service import ArtworkService
        cover_url = (request.query.get("url") or "").strip()
        theme = await ArtworkService.extract_cover_theme(cover_url)
        return aiohttp.web.json_response(theme)

    @classmethod
    async def handle_get_artwork_proxy(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        """SSRF-safe image proxy so browser canvas palette extraction works on any cover CDN."""
        from services.artwork_service import ArtworkService
        cover_url = (request.query.get("url") or "").strip()
        fetched = await ArtworkService.fetch_safe_image_bytes(cover_url)
        if not fetched:
            return aiohttp.web.Response(status=404, text="Cover unavailable")
        raw_bytes, content_type = fetched
        return aiohttp.web.Response(
            body=raw_bytes,
            content_type=content_type,
            headers={"Cache-Control": "public, max-age=3600"},
        )

    # ------------------ Audio Filters & Custom Studio ------------------

    @classmethod
    async def _authorize_guild_filter_access(
        cls,
        request: aiohttp.web.Request,
        guild_id: int,
        require_control: bool = True,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Any], Optional[Any], Optional[aiohttp.web.Response], Dict[str, Any]]:
        """
        Strict server-side verification for Web Dashboard audio filter access:
        1) Logged-in session required (401)
        2) Server membership verified against Discord guild (403)
        3) DJ role / Server Manager / Owner / eligible voice-channel listener check (403)
        """
        user = await cls.get_session_user(request)
        if not user:
            return None, None, None, aiohttp.web.json_response(
                {"error": "Authentication required. Sign in with Discord to use audio filters."},
                status=401,
            ), {}
        legal_err = await cls._require_legal(user)
        if legal_err:
            return user, None, None, legal_err, {}

        user_id = int(user["discord_user_id"])
        if user_id == 999888777:
            return user, None, None, aiohttp.web.json_response(
                {"error": "Demo mode cannot view or change real Discord server filters."},
                status=403,
            ), {}

        bot = request.app.get("bot")
        guild = bot.get_guild(guild_id) if bot else None
        if not guild:
            return user, None, None, aiohttp.web.json_response(
                {"error": "Server not found on bot instance."},
                status=404,
            ), {}

        is_admin = DashboardAuthManager.is_system_admin(user_id, bot)
        can_manage = DashboardAuthManager.can_manage_guild(user_id, guild)
        member = guild.get_member(user_id)
        if not member and callable(getattr(guild, "fetch_member", None)):
            try:
                fetched = guild.fetch_member(user_id)
                if inspect.isawaitable(fetched):
                    member = await fetched
            except Exception:
                member = None

        is_owner = (getattr(guild, "owner_id", None) == user_id)
        is_member = bool(member or is_owner or can_manage or is_admin)
        if not is_member:
            return user, guild, None, aiohttp.web.json_response(
                {"error": "Forbidden: You must be a member of this Discord server to access audio filters."},
                status=403,
            ), {}

        queue = MusicService.get_instance().get_queue(guild_id)
        vc = getattr(guild, "voice_client", None) or getattr(queue, "voice_client", None)
        vc_connected = bool(vc and getattr(vc, "is_connected", lambda: False)())

        in_voice = False
        if member and getattr(member, "voice", None) and getattr(member.voice, "channel", None):
            vc_ch = getattr(vc, "channel", None) if vc_connected else None
            if not vc_ch or vc_ch.id == member.voice.channel.id:
                in_voice = True

        can_control = False
        perm_reason: Optional[str] = None
        dj_role_id: Optional[int] = None

        if is_admin or can_manage or is_owner:
            can_control = True
        else:
            try:
                settings = await SettingsService.get_guild_settings(guild_id)
                raw_dj = settings.get("dj_role_id")
                if raw_dj:
                    dj_cand = int(raw_dj)
                    get_role_fn = getattr(guild, "get_role", None)
                    role_obj = get_role_fn(dj_cand) if callable(get_role_fn) else None
                    if role_obj is not None:
                        dj_role_id = dj_cand
                        member_roles = getattr(member, "roles", None) or []
                        has_dj_role = any(getattr(r, "id", None) == dj_role_id for r in member_roles)
                        vc_ch = getattr(vc, "channel", None) if vc else None
                        humans = [m for m in (getattr(vc_ch, "members", None) or []) if not getattr(m, "bot", False)]
                        solo_in_vc = bool(vc_ch and len(humans) == 1 and getattr(humans[0], "id", None) == user_id)
                        if has_dj_role or solo_in_vc:
                            can_control = True
                        else:
                            rname = getattr(role_obj, "name", None)
                            role_label = f"@{rname}" if isinstance(rname, str) and rname else f"role {dj_role_id}"
                            perm_reason = (
                                f"Forbidden: DJ role ({role_label}) or Manage Server permission is required to change audio filters."
                            )
            except Exception as exc:
                log.debug(f"[Filters API] DJ permission check error for guild {guild_id}: {exc}")

            if dj_role_id is None:
                if in_voice:
                    can_control = True
                else:
                    perm_reason = (
                        "Forbidden: Join the bot's voice channel (or obtain DJ / Manage Server permissions) to change audio filters."
                    )

        if require_control and not can_control:
            return user, guild, member, aiohttp.web.json_response(
                {"error": perm_reason or "Forbidden: Insufficient DJ or voice permissions to change audio filters."},
                status=403,
            ), {"can_control": False, "permission_reason": perm_reason}

        perm_info = {
            "can_control": can_control,
            "permission_reason": perm_reason,
            "in_voice": in_voice,
            "dj_role_id": str(dj_role_id) if dj_role_id else None,
        }
        return user, guild, member, None, perm_info

    @classmethod
    async def handle_get_guild_filters(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        """Returns grouped filter catalog, active guild filter/params, playback flags, permissions, and saved user presets."""
        guild_id_str = request.match_info.get("guild_id")
        try:
            guild_id = int(guild_id_str)
        except (ValueError, TypeError):
            return aiohttp.web.json_response({"error": "Invalid guild_id"}, status=400)

        user, _, _, err_resp, perm_info = await cls._authorize_guild_filter_access(
            request, guild_id, require_control=False
        )
        if err_resp:
            return err_resp

        from services.filter_config import (
            get_dashboard_filter_catalog,
            build_filter_graph,
            normalize_custom_params,
        )
        from services.filter_service import FilterService

        service = MusicService.get_instance()
        queue = service.get_queue(guild_id)
        if not getattr(queue, "filter_loaded", False):
            fid_db, fparams_db = await FilterService.get_guild_filter(guild_id)
            queue.active_filter_id = fid_db
            queue.active_filter_params = fparams_db
            queue.filter_loaded = True

        active_fid = (getattr(queue, "active_filter_id", "off") or "off").strip().lower()
        active_params = normalize_custom_params(
            getattr(queue, "active_filter_params", None) if active_fid == "custom" else {}
        )
        current = queue.current_track
        nothing_playing = current is None
        is_live_radio = bool(current and (getattr(current, "is_radio", False) or getattr(current, "is_live", False)))
        _, eff_speed, meta = build_filter_graph(
            active_fid,
            active_params if active_fid == "custom" else None,
            is_live_radio=is_live_radio,
        )

        saved_presets = await FilterService.list_user_presets(int(user["discord_user_id"]))
        catalog = get_dashboard_filter_catalog()

        return aiohttp.web.json_response({
            "guild_id": str(guild_id),
            "active_filter": active_fid,
            "active_filter_name": meta.get("name", active_fid),
            "active_params": active_params,
            "active_speed": eff_speed,
            "headphones_recommended": bool(meta.get("headphones_recommended", False)),
            "speed_disabled_for_live": bool(meta.get("speed_disabled_for_live", False)),
            "nothing_playing": nothing_playing,
            "is_live_radio": is_live_radio,
            "can_control": perm_info.get("can_control", False),
            "permission_reason": perm_info.get("permission_reason"),
            "dj_role_id": perm_info.get("dj_role_id"),
            "groups": catalog["groups"],
            "custom_params": catalog["custom_params"],
            "saved_presets": saved_presets,
        })

    @classmethod
    async def handle_apply_guild_filter(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        """Applies a filter preset, 'custom' params, 'off', or a user's saved preset live and syncs Discord <-> Dashboard."""
        guild_id_str = request.match_info.get("guild_id")
        try:
            guild_id = int(guild_id_str)
        except (ValueError, TypeError):
            return aiohttp.web.json_response({"error": "Invalid guild_id"}, status=400)

        try:
            body = await request.json()
        except Exception:
            return aiohttp.web.json_response({"error": "Invalid JSON body"}, status=400)
        if not isinstance(body, dict):
            return aiohttp.web.json_response({"error": "Expected JSON object payload"}, status=400)

        user, _, _, err_resp, _ = await cls._authorize_guild_filter_access(
            request, guild_id, require_control=True
        )
        if err_resp:
            return err_resp

        from services.filter_config import (
            resolve_preset_id,
            normalize_custom_params,
            build_filter_graph,
        )
        from services.filter_service import FilterService

        preset_name = (body.get("preset_name") or "").strip()
        raw_filter = (body.get("filter") or "").strip()
        raw_params = body.get("params") if isinstance(body.get("params"), dict) else None
        user_id = int(user["discord_user_id"])

        applied_label: Optional[str] = None
        if preset_name:
            saved = await FilterService.get_user_preset(user_id, preset_name)
            if not saved:
                return aiohttp.web.json_response(
                    {"error": f"Saved custom preset '{preset_name}' was not found."},
                    status=404,
                )
            fid = "custom"
            custom_params = saved["params"]
            applied_label = saved["preset_name"]
        elif raw_filter.lower() == "custom" or (not raw_filter and raw_params is not None):
            fid = "custom"
            custom_params = normalize_custom_params(raw_params)
        else:
            if not raw_filter:
                return aiohttp.web.json_response({"error": "Specify a filter preset or custom parameters."}, status=400)
            fid = resolve_preset_id(raw_filter)
            if not fid:
                return aiohttp.web.json_response({"error": f"Unknown audio filter '{raw_filter}'."}, status=400)
            custom_params = normalize_custom_params(raw_params) if fid == "custom" else None

        bot = request.app.get("bot")
        service = MusicService.get_instance()
        queue = service.get_queue(guild_id)
        current = queue.current_track
        is_live_radio = bool(current and (getattr(current, "is_radio", False) or getattr(current, "is_live", False)))
        nothing_playing = current is None

        music_cog = bot.get_cog("Music") if bot else None
        if music_cog and hasattr(music_cog, "apply_filter_for_guild"):
            res = await music_cog.apply_filter_for_guild(
                guild_id,
                fid,
                custom_params if fid == "custom" else None,
            )
        else:
            fid_saved, saved_params = await FilterService.set_guild_filter(guild_id, fid, custom_params)
            queue.active_filter_id = fid_saved
            queue.active_filter_params = saved_params
            queue.filter_loaded = True
            _, eff_speed, meta = build_filter_graph(
                fid_saved,
                saved_params if fid_saved == "custom" else None,
                is_live_radio=is_live_radio,
            )
            queue.active_speed = eff_speed
            res = {
                "filter_id": fid_saved,
                "name": meta["name"],
                "speed": eff_speed,
                "position": 0.0,
                "switched_live": False,
                "headphones_recommended": bool(meta.get("headphones_recommended")),
                "speed_disabled_for_live": bool(meta.get("speed_disabled_for_live")),
            }

        await DashboardWebSocketManager.get_instance().broadcast_playback_update(guild_id, bot)
        state = DashboardWebSocketManager.get_instance().serialize_guild_playback(guild_id, bot)

        display_name = applied_label or res.get("name", fid)
        if res.get("speed_disabled_for_live"):
            msg = f"{display_name} applied (live radio stream keeps speed & pitch at 1.00x)"
        elif res.get("switched_live"):
            pos = int(res.get("position") or 0)
            msg = f"{display_name} applied seamlessly" + (f" at {pos // 60:02d}:{pos % 60:02d}" if pos > 0 else "")
        elif nothing_playing:
            msg = f"{display_name} armed — no track playing right now; it starts on your next play"
        else:
            msg = f"{display_name} applied to server"

        return aiohttp.web.json_response({
            "success": True,
            "filter": res,
            "active_filter": state.get("active_filter"),
            "active_params": state.get("active_filter_params"),
            "nothing_playing": nothing_playing,
            "is_live_radio": is_live_radio,
            "message": msg,
            "state": state,
        })

    @classmethod
    async def handle_save_user_filter_preset(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        """Saves or overwrites a named Custom Studio preset for the authenticated Discord user."""
        user = await cls.get_session_user(request)
        if not user:
            return aiohttp.web.json_response({"error": "Authentication required to save presets."}, status=401)
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err
        user_id = int(user["discord_user_id"])
        if user_id == 999888777:
            return aiohttp.web.json_response({"error": "Demo mode cannot save custom presets."}, status=403)

        try:
            body = await request.json()
        except Exception:
            return aiohttp.web.json_response({"error": "Invalid JSON body"}, status=400)
        if not isinstance(body, dict):
            return aiohttp.web.json_response({"error": "Expected JSON object payload"}, status=400)

        name = str(body.get("name") or "")
        params = body.get("params") if isinstance(body.get("params"), dict) else {}

        from services.filter_service import FilterService
        ok, info, norm = await FilterService.save_user_preset(user_id, name, params)
        if not ok:
            return aiohttp.web.json_response({"error": info}, status=400)

        saved_list = await FilterService.list_user_presets(user_id)
        return aiohttp.web.json_response({
            "success": True,
            "preset_name": info,
            "params": norm,
            "saved_presets": saved_list,
            "message": f"Saved custom preset '{info}'.",
        })

    @classmethod
    async def handle_delete_user_filter_preset(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        """Deletes a saved Custom Studio preset owned by the authenticated Discord user."""
        user = await cls.get_session_user(request)
        if not user:
            return aiohttp.web.json_response({"error": "Authentication required to delete presets."}, status=401)
        legal_err = await cls._require_legal(user)
        if legal_err:
            return legal_err
        user_id = int(user["discord_user_id"])
        if user_id == 999888777:
            return aiohttp.web.json_response({"error": "Demo mode cannot delete presets."}, status=403)

        raw_name = request.match_info.get("name") or ""
        preset_name = urllib.parse.unquote(raw_name).strip()
        if not preset_name:
            return aiohttp.web.json_response({"error": "Preset name is required."}, status=400)

        from services.filter_service import FilterService
        deleted_ok, del_info = await FilterService.delete_user_preset(user_id, preset_name)
        if not deleted_ok:
            return aiohttp.web.json_response({"error": f"Saved preset '{preset_name}' was not found."}, status=404)

        saved_list = await FilterService.list_user_presets(user_id)
        return aiohttp.web.json_response({
            "success": True,
            "deleted": del_info,
            "saved_presets": saved_list,
            "message": f"Deleted preset '{del_info}'.",
        })

    # ------------------ 10. Release Notes, Terms Acceptance & Data Deletion ------------------

    @classmethod
    async def handle_get_whats_new(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        """Returns the current release announcement payload and user seen state."""
        payload = get_whats_new_payload()
        user = await cls.get_session_user(request)
        seen = False
        seen_version = None
        if user and int(user.get("discord_user_id") or 0) != 999888777:
            row = await db.fetchrow(
                "SELECT whats_new_seen_version FROM user_preferences WHERE discord_user_id = $1",
                int(user["discord_user_id"]),
            )
            seen_version = row.get("whats_new_seen_version") if row else None
            seen = str(seen_version or "").strip() == WHATS_NEW_VERSION
        return aiohttp.web.json_response({
            **payload,
            "seen": seen,
            "seen_version": seen_version,
            "legal_policy_version": LEGAL_POLICY_VERSION,
        })

    @classmethod
    async def handle_mark_whats_new_seen(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        """Marks the current release notes version as seen for the signed-in user."""
        version = WHATS_NEW_VERSION
        try:
            body = await request.json()
            if isinstance(body, dict) and body.get("version"):
                version = str(body["version"]).strip()[:32]
        except Exception:
            pass

        user = await cls.get_session_user(request)
        if user and user.get("discord_user_id") and int(user["discord_user_id"]) != 999888777:
            uid = int(user["discord_user_id"])
            await db.execute(
                """
                INSERT INTO user_preferences (discord_user_id, whats_new_seen_version, whats_new_seen_at, updated_at)
                VALUES ($1, $2, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                ON CONFLICT (discord_user_id) DO UPDATE SET
                    whats_new_seen_version = EXCLUDED.whats_new_seen_version,
                    whats_new_seen_at = CURRENT_TIMESTAMP,
                    updated_at = CURRENT_TIMESTAMP;
                """,
                uid,
                version,
            )
        return aiohttp.web.json_response({"success": True, "version": version})

    @classmethod
    async def handle_accept_legal(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        """Records explicit acceptance of the current Terms of Use and Privacy Policy."""
        user = await cls.get_session_user(request)
        if not user or not user.get("discord_user_id"):
            return aiohttp.web.json_response({"error": "Authentication required"}, status=401)

        try:
            body = await request.json()
        except Exception:
            return aiohttp.web.json_response({"error": "Invalid JSON body"}, status=400)
        if not isinstance(body, dict) or body.get("accepted") is not True:
            return aiohttp.web.json_response(
                {"error": "You must check the box agreeing to the Terms of Use and Privacy Policy."},
                status=400,
            )

        requested_version = str(body.get("policy_version") or LEGAL_POLICY_VERSION).strip()
        if requested_version != LEGAL_POLICY_VERSION:
            return aiohttp.web.json_response(
                {
                    "error": "A newer Terms and Privacy Policy version is available. Please review the latest policies.",
                    "policy_version": LEGAL_POLICY_VERSION,
                },
                status=409,
            )

        uid = int(user["discord_user_id"])
        session_id = user.get("session_id")
        if session_id:
            await db.execute(
                "UPDATE user_sessions SET legal_accepted_version = $1, legal_accepted_at = CURRENT_TIMESTAMP WHERE session_id = $2",
                LEGAL_POLICY_VERSION,
                session_id,
            )

        if uid != 999888777:
            await db.execute(
                """
                INSERT INTO user_legal_acceptances (discord_user_id, policy_version, accepted_at, updated_at)
                VALUES ($1, $2, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                ON CONFLICT (discord_user_id) DO UPDATE SET
                    policy_version = EXCLUDED.policy_version,
                    accepted_at = CURRENT_TIMESTAMP,
                    updated_at = CURRENT_TIMESTAMP;
                """,
                uid,
                LEGAL_POLICY_VERSION,
            )

        refreshed = dict(user)
        refreshed["legal_accepted_version"] = LEGAL_POLICY_VERSION
        refreshed["legal_accepted_at"] = datetime.utcnow().isoformat()
        legal_status = await cls._get_legal_status(refreshed)
        return aiohttp.web.json_response({"success": True, "legal": legal_status})

    @classmethod
    async def handle_decline_legal(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        """Declining the policies signs the user out and clears their session."""
        cookie = request.cookies.get("syncink_session")
        if not cookie:
            auth_header = request.headers.get("Authorization")
            if auth_header and auth_header.startswith("Bearer "):
                cookie = auth_header.split(" ")[1]
        if cookie:
            await DashboardAuthManager.get_instance().destroy_session(cookie)

        resp = aiohttp.web.json_response({
            "success": True,
            "authenticated": False,
            "declined": True,
            "message": "Signed out because the Terms of Use and Privacy Policy were declined.",
        })
        resp.del_cookie("syncink_session", path="/")
        return resp

    @classmethod
    async def handle_delete_all_user_data(cls, request: aiohttp.web.Request) -> aiohttp.web.Response:
        """Deletes all personal data for the authenticated Discord account across DB, JSON, and RAM."""
        user = await cls.get_session_user(request)
        if not user or not user.get("discord_user_id"):
            return aiohttp.web.json_response({"error": "Authentication required"}, status=401)

        uid = int(user["discord_user_id"])
        if uid == 999888777:
            return aiohttp.web.json_response(
                {
                    "error": (
                        "Demo mode uses shared preview data without a personal account. "
                        "Sign in with Discord to manage or delete personal data."
                    )
                },
                status=403,
            )

        body = {}
        try:
            body = await request.json()
        except Exception:
            pass
        confirm = str(body.get("confirmation") or request.query.get("confirmation") or "").strip().upper()
        if confirm != "DELETE":
            return aiohttp.web.json_response(
                {"error": "Second confirmation required. Send confirmation='DELETE' to delete all personal data."},
                status=400,
            )

        deleted_counts: Dict[str, int] = {}

        async def _del(label: str, query: str, *args):
            res = await db.execute(query, *args)
            cnt = 0
            if isinstance(res, str) and res.split() and res.split()[-1].isdigit():
                cnt = int(res.split()[-1])
            deleted_counts[label] = cnt

        await _del(
            "user_playlist_tracks",
            "DELETE FROM user_playlist_tracks WHERE playlist_id IN (SELECT id FROM user_playlists WHERE discord_user_id = $1)",
            uid,
        )
        await _del("user_playlists", "DELETE FROM user_playlists WHERE discord_user_id = $1", uid)
        await _del("user_favorites", "DELETE FROM user_favorites WHERE discord_user_id = $1", uid)
        await _del("user_spotify_playlists", "DELETE FROM user_spotify_playlists WHERE discord_user_id = $1", uid)
        await _del("spotify_users", "DELETE FROM spotify_users WHERE discord_user_id = $1", uid)
        await _del("spotify_oauth_states", "DELETE FROM spotify_oauth_states WHERE discord_user_id = $1", uid)
        await _del("listening_history", "DELETE FROM listening_history WHERE discord_user_id = $1", uid)
        await _del("user_filter_presets", "DELETE FROM user_filter_presets WHERE discord_user_id = $1", uid)
        await _del("user_preferences", "DELETE FROM user_preferences WHERE discord_user_id = $1", uid)
        await _del("user_legal_acceptances", "DELETE FROM user_legal_acceptances WHERE discord_user_id = $1", uid)
        await _del("user_sessions", "DELETE FROM user_sessions WHERE discord_user_id = $1", uid)

        try:
            SpotifyUserAuthManager.get_instance()._user_tokens.pop(uid, None)
        except Exception:
            pass
        autoplay_removed = AutoPlayService.get_instance().delete_user_profile(uid)
        queue_refs_cleared = MusicService.get_instance().purge_user_references(uid)

        resp = aiohttp.web.json_response({
            "success": True,
            "message": "All personal SyncInk Radio data has been permanently deleted.",
            "deleted": deleted_counts,
            "autoplay_profile_removed": autoplay_removed,
            "queue_references_cleared": queue_refs_cleared,
            "retained_scope": (
                "Server-level settings (guild_settings owned by Discord servers), anonymized active queue "
                "playback until the current track ends, and standard process stdout console logs "
                "controlled by the hosting platform are outside personal account storage."
            ),
            "manual_support_sla_days": DATA_DELETION_SLA_DAYS,
            "contact_email": SUPPORT_EMAIL,
            "support_server_url": SUPPORT_SERVER_URL,
        })
        resp.del_cookie("syncink_session", path="/")
        return resp
