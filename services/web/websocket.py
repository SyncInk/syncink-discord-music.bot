import asyncio
import json
import time
import aiohttp.web
from typing import Set, Dict, Optional, Any
from utils.logger import log
from services.music_service import MusicService

class DashboardWebSocketManager:
    _instance: Optional['DashboardWebSocketManager'] = None

    def __init__(self):
        self._active_sockets: Set[aiohttp.web.WebSocketResponse] = set()
        self._socket_guild_subscriptions: Dict[aiohttp.web.WebSocketResponse, Optional[int]] = {}
        self._sync_task: Optional[asyncio.Task] = None
        self._last_bot: Any = None

    @classmethod
    def get_instance(cls) -> 'DashboardWebSocketManager':
        if cls._instance is None:
            cls._instance = DashboardWebSocketManager()
        return cls._instance

    def _ensure_sync_loop(self):
        if self._sync_task is None or self._sync_task.done():
            try:
                loop = asyncio.get_running_loop()
                self._sync_task = loop.create_task(self._playback_sync_loop())
            except RuntimeError:
                pass

    async def _playback_sync_loop(self):
        """Pushes compact 1-second frame-exact playback_tick updates to active subscribed clients."""
        try:
            while self._active_sockets:
                await asyncio.sleep(1.0)
                if not self._active_sockets:
                    break
                bot = self._last_bot
                service = MusicService.get_instance()
                guild_sockets: Dict[int, list] = {}
                for ws in list(self._active_sockets):
                    gid = self._socket_guild_subscriptions.get(ws)
                    if gid and not str(gid).startswith("110000"):
                        guild_sockets.setdefault(gid, []).append(ws)
                if not guild_sockets:
                    continue

                now = time.time()
                for gid, sockets in guild_sockets.items():
                    queue = service.queues.get(gid)
                    if not queue or not queue.current_track:
                        continue
                    guild = bot.get_guild(gid) if bot else None
                    vc = (guild.voice_client if guild else None) or queue.voice_client
                    is_connected = bool(vc and vc.is_connected())
                    is_playing = bool(is_connected and vc and vc.is_playing())
                    is_paused = bool(is_connected and vc and vc.is_paused())
                    pos = queue.get_playback_time_exact(is_playing=is_playing, is_paused=is_paused)
                    active_src = getattr(queue, "active_audio_source", None)
                    audio_started = bool(getattr(active_src, "audio_started", True))
                    dur_val = float(queue.current_track.duration or 0)
                    if queue.autoplay and not queue.tracks and not getattr(queue, "prefetched_autoplay_track", None):
                        if dur_val > 15 and (dur_val - pos) <= 18.0:
                            try:
                                from services.autoplay_service import AutoPlayService
                                AutoPlayService.get_instance().trigger_prefetch(queue, service, bot=bot)
                            except Exception:
                                pass
                    pref = getattr(queue, "prefetched_autoplay_track", None)
                    pref_summary = None
                    if pref:
                        pref_meta = getattr(queue, "prefetched_autoplay_meta", None) or {}
                        pref_req = getattr(pref, "requested_by", None)
                        pref_req_name = (
                            pref_meta.get("requested_for")
                            or getattr(pref_req, "display_name", None)
                            or getattr(pref_req, "name", None)
                            or "Smart AutoPlay"
                        )
                        pref_summary = {
                            "title": pref.clean_title or pref.title,
                            "author": pref.author,
                            "thumbnail": pref.thumbnail,
                            "is_autoplay": True,
                            "requested_by_name": pref_req_name,
                            "reason": pref_meta.get("reason") or "Audia AI Smart AutoPlay",
                        }
                    payload = json.dumps({
                        "event": "playback_tick",
                        "guild_id": str(gid),
                        "data": {
                            "position": round(pos, 2),
                            "duration": queue.current_track.duration or 0,
                            "is_playing": is_playing,
                            "is_paused": is_paused,
                            "audio_started": audio_started,
                            "playback_token": getattr(queue, "playback_token", 0),
                            "repeat_mode": queue.repeat_mode,
                            "prefetched_track": pref_summary,
                            "server_time": now,
                        },
                    })
                    for ws in sockets:
                        try:
                            await ws.send_str(payload)
                        except Exception:
                            pass
        except asyncio.CancelledError:
            pass
        finally:
            self._sync_task = None

    async def handle_ws(self, request: aiohttp.web.Request) -> aiohttp.web.WebSocketResponse:
        ws = aiohttp.web.WebSocketResponse(heartbeat=25.0)
        await ws.prepare(request)

        self._active_sockets.add(ws)
        self._socket_guild_subscriptions[ws] = None
        bot = request.app.get("bot")
        if bot is not None:
            self._last_bot = bot
        self._ensure_sync_loop()
        log.debug(f"[Dashboard WS] Client connected. Total clients: {len(self._active_sockets)}")

        try:
            # Send initial system welcome
            await ws.send_json({
                "event": "connected",
                "message": "Connected to SyncInk Radio Live Gateway",
                "version": "2.5.0",
                "server_time": time.time()
            })

            async for msg in ws:
                if msg.type == aiohttp.WSMsgType.TEXT:
                    try:
                        data = json.loads(msg.data)
                        msg_type = data.get("type") or data.get("event")

                        if msg_type == "subscribe":
                            guild_id = data.get("guild_id")
                            if guild_id:
                                try:
                                    g_id = int(guild_id)
                                    from services.web.auth import DashboardAuthManager
                                    from services.web.api import DashboardAPI

                                    cookie = request.cookies.get("syncink_session")
                                    if not cookie:
                                        auth_header = request.headers.get("Authorization")
                                        if auth_header and auth_header.startswith("Bearer "):
                                            cookie = auth_header.split(" ")[1]
                                    user = await DashboardAuthManager.get_instance().get_session(cookie) if cookie else None
                                    if not user or not user.get("discord_user_id"):
                                        await ws.send_json({
                                            "event": "error",
                                            "code": "AUTH_REQUIRED",
                                            "message": "Authentication required to subscribe to server playback",
                                        })
                                        continue

                                    legal = await DashboardAPI._get_legal_status(user)
                                    if not legal.get("accepted"):
                                        await ws.send_json({
                                            "event": "error",
                                            "code": "TERMS_ACCEPTANCE_REQUIRED",
                                            "message": "Please accept the Terms of Use and Privacy Policy first.",
                                        })
                                        continue

                                    if str(g_id).startswith("110000"):
                                        self._socket_guild_subscriptions[ws] = g_id
                                        await self.send_guild_snapshot(ws, g_id, bot)
                                    elif int(user["discord_user_id"]) != 999888777:
                                        uid = int(user["discord_user_id"])
                                        guild = bot.get_guild(g_id) if bot else None
                                        is_admin = DashboardAuthManager.is_system_admin(uid, bot)
                                        is_member = (guild and guild.get_member(uid) is not None) if guild else False
                                        if not is_member and guild:
                                            try:
                                                member = await guild.fetch_member(uid)
                                                is_member = member is not None
                                            except Exception:
                                                is_member = False
                                        if is_admin or is_member:
                                            self._socket_guild_subscriptions[ws] = g_id
                                            await self.send_guild_snapshot(ws, g_id, bot)
                                        else:
                                            await ws.send_json({"event": "error", "message": "Unauthorized subscription to server"})
                                    else:
                                        await ws.send_json({"event": "error", "message": "Demo mode cannot subscribe to real Discord servers"})
                                except (ValueError, TypeError):
                                    pass

                        elif msg_type == "ping":
                            await ws.send_json({
                                "event": "pong",
                                "time": time.time(),
                                "client_perf": data.get("client_perf"),
                            })

                    except json.JSONDecodeError:
                        pass
                elif msg.type == aiohttp.WSMsgType.ERROR:
                    log.debug(f"[Dashboard WS] Socket error: {ws.exception()}")
        finally:
            self._active_sockets.discard(ws)
            self._socket_guild_subscriptions.pop(ws, None)
            if not self._active_sockets and self._sync_task and not self._sync_task.done():
                self._sync_task.cancel()
            log.debug(f"[Dashboard WS] Client disconnected. Total clients: {len(self._active_sockets)}")

        return ws

    def serialize_guild_playback(self, guild_id: int, bot: Any) -> Dict[str, Any]:
        """Serializes current guild playback state for web clients."""
        guild = bot.get_guild(guild_id) if bot else None

        # Demo Guild 1: SyncInk Cyber Lounge
        if str(guild_id) == "110000000000000001" and not guild:
            return {
                "guild_id": "110000000000000001",
                "server_name": "SyncInk Cyber Lounge",
                "server_icon": "static/syncink-main.jpg",
                "voice_channel": "Lofi Chill & Beats",
                "channel_id": "90000000000000001",
                "is_connected": True,
                "is_playing": True,
                "is_paused": False,
                "volume": 85,
                "repeat_mode": "off",
                "autoplay": True,
                "is_247": True,
                "position": 45.0,
                "duration": 210,
                "current_track": {
                    "title": "Midnight City Vibes",
                    "clean_title": "Midnight City Vibes",
                    "author": "Lofi Fruit & Chill",
                    "thumbnail": "https://images.unsplash.com/photo-1518609878373-06d740f60d8b?w=400",
                    "duration": 210,
                    "formatted_duration": "03:30",
                    "platform": "youtube",
                    "is_radio": False,
                    "is_live": False,
                    "requested_by": "SyncInk Listener"
                },
                "queue": [
                    {
                        "title": "Coffee Shop Rain",
                        "author": "Chillhop Music",
                        "duration": 185,
                        "formatted_duration": "03:05",
                        "platform": "youtube",
                        "thumbnail": "https://images.unsplash.com/photo-1501386761578-eac5c94b800a?w=400"
                    },
                    {
                        "title": "Sunset Horizon",
                        "author": "Synthwave Collective",
                        "duration": 240,
                        "formatted_duration": "04:00",
                        "platform": "youtube",
                        "thumbnail": "https://images.unsplash.com/photo-1514525253161-7a46d19cd819?w=400"
                    }
                ],
                "active_radio": None,
                "active_radio_info": None,
                "autoplay_meta": {
                    "reason": "Recommended because your recent history shows high affinity for Chillhop and Lo-Fi beats.",
                    "genre": "Lo-Fi Beats",
                    "confidence": 0.96
                },
                "prefetched_track": {
                    "title": "Coffee Shop Rain",
                    "author": "Chillhop Music",
                    "thumbnail": "https://images.unsplash.com/photo-1501386761578-eac5c94b800a?w=400"
                },
                "listeners": 5,
                "voice_latency": 18.5,
                "latency_ms": 18.5,
                "server_time": time.time()
            }

        # Demo Guild 2: Vibrant Anime Cafe
        if str(guild_id) == "110000000000000002" and not guild:
            return {
                "guild_id": "110000000000000002",
                "server_name": "Vibrant Anime Cafe",
                "server_icon": "static/syncink-main.jpg",
                "voice_channel": "J-Rock Radio 24/7",
                "channel_id": "90000000000000002",
                "is_connected": True,
                "is_playing": True,
                "is_paused": False,
                "volume": 75,
                "repeat_mode": "off",
                "autoplay": True,
                "is_247": True,
                "position": 0.0,
                "duration": 0,
                "current_track": {
                    "title": "Anime J-Pop FM Live",
                    "clean_title": "Anime J-Pop FM Live",
                    "author": "Tokyo Live Radio",
                    "thumbnail": "https://images.unsplash.com/photo-1578632767115-351597cf2477?w=400",
                    "duration": 0,
                    "formatted_duration": "LIVE",
                    "platform": "radio",
                    "is_radio": True,
                    "is_live": True,
                    "requested_by": "Audia AI"
                },
                "queue": [],
                "active_radio": "Anime J-Pop FM Live",
                "active_radio_info": {
                    "name": "Anime J-Pop FM Live",
                    "country": "Japan",
                    "tags": "j-pop, anime, rock",
                    "bitrate": 192
                },
                "autoplay_meta": None,
                "prefetched_track": None,
                "listeners": 12,
                "voice_latency": 22.1,
                "latency_ms": 22.1,
                "server_time": time.time()
            }

        service = MusicService.get_instance()
        queue = service.get_queue(guild_id)
        current = queue.current_track

        guild = bot.get_guild(guild_id) if bot else None
        vc = (guild.voice_client if guild else None) or queue.voice_client

        is_connected = bool(vc and vc.is_connected())
        is_playing = bool(is_connected and vc and vc.is_playing())
        is_paused = bool(is_connected and vc and vc.is_paused())

        current_data = None
        if current:
            c_req = getattr(current, "requested_by", None)
            c_req_name = getattr(c_req, "display_name", None) or getattr(c_req, "name", None) or (str(c_req) if c_req else None)
            current_data = {
                "title": current.clean_title,
                "author": current.author or "Unknown Artist",
                "url": current.url,
                "thumbnail": current.thumbnail,
                "duration": current.duration,
                "formatted_duration": current.formatted_duration,
                "platform": current.platform,
                "is_radio": current.is_radio,
                "is_live": current.is_live,
                "is_autoplay": bool(getattr(current, "is_autoplay", False)),
                "requested_by": str(c_req) if c_req else None,
                "requested_by_name": c_req_name,
            }

        if is_playing or is_paused:
            position = queue.get_playback_time_exact(is_playing=is_playing, is_paused=is_paused)
        else:
            position = 0.0

        upcoming = []
        for t in queue.tracks[:25]:
            t_req = getattr(t, "requested_by", None)
            t_req_name = getattr(t_req, "display_name", None) or getattr(t_req, "name", None) or (str(t_req) if t_req else None)
            upcoming.append({
                "title": t.clean_title,
                "author": t.author,
                "url": t.url,
                "thumbnail": t.thumbnail,
                "duration": t.duration,
                "formatted_duration": t.formatted_duration,
                "platform": t.platform,
                "is_radio": t.is_radio,
                "is_autoplay": bool(getattr(t, "is_autoplay", False)),
                "requested_by_name": t_req_name,
            })

        radio_name = None
        if queue.active_radio_station_info:
            radio_name = queue.active_radio_station_info.get("name")
        elif queue.active_radio_station:
            radio_name = queue.active_radio_station

        listeners_count = 0
        channel_name = None
        channel_id = None
        if vc and vc.channel:
            listeners_count = len([m for m in vc.channel.members if not m.bot])
            channel_name = vc.channel.name
            channel_id = str(vc.channel.id)

        server_name = guild.name if guild else f"Guild #{guild_id}"
        server_icon = str(guild.icon.url) if (guild and guild.icon) else "static/syncink-main.jpg"

        # AutoPlay / Audia AI Metadata
        autoplay_meta = getattr(queue, "last_autoplay_meta", None)
        prefetched = getattr(queue, "prefetched_autoplay_track", None)
        prefetched_data = None
        if prefetched:
            pref_meta = getattr(queue, "prefetched_autoplay_meta", None) or {}
            p_req = getattr(prefetched, "requested_by", None)
            p_req_name = (
                pref_meta.get("requested_for")
                or getattr(p_req, "display_name", None)
                or getattr(p_req, "name", None)
                or "Smart AutoPlay"
            )
            prefetched_data = {
                "title": prefetched.clean_title or prefetched.title,
                "author": prefetched.author,
                "thumbnail": prefetched.thumbnail,
                "is_autoplay": True,
                "requested_by_name": p_req_name,
                "reason": pref_meta.get("reason") or "Audia AI Smart AutoPlay",
            }

        latency_ms = None
        if vc and is_connected:
            lat = getattr(vc, 'latency', None) or getattr(vc, 'average_latency', None)
            if isinstance(lat, (int, float)) and lat > 0:
                latency_ms = round(float(lat) * 1000, 1)
            elif bot and hasattr(bot, 'latency') and isinstance(bot.latency, (int, float)) and bot.latency > 0:
                latency_ms = round(float(bot.latency) * 1000, 1)
        elif bot and hasattr(bot, 'latency') and isinstance(bot.latency, (int, float)) and bot.latency > 0:
            latency_ms = round(float(bot.latency) * 1000, 1)

        active_filter_id = (getattr(queue, "active_filter_id", "off") or "off").strip().lower()
        raw_fparams = getattr(queue, "active_filter_params", None) or {}
        is_live_radio = bool(current and (getattr(current, "is_radio", False) or getattr(current, "is_live", False)))
        from services.filter_config import build_filter_graph, normalize_custom_params
        norm_fparams = normalize_custom_params(raw_fparams if active_filter_id == "custom" else {})
        _, eff_filter_speed, fmeta = build_filter_graph(
            active_filter_id,
            norm_fparams if active_filter_id == "custom" else None,
            is_live_radio=is_live_radio,
        )

        return {
            "guild_id": str(guild_id),
            "server_name": server_name,
            "server_icon": server_icon,
            "connected": is_connected,
            "channel_name": channel_name,
            "channel_id": channel_id,
            "listeners": listeners_count,
            "is_playing": is_playing,
            "is_paused": is_paused,
            "current_track": current_data,
            "position": round(position, 2),
            "playback_token": getattr(queue, "playback_token", 0),
            "audio_started": bool(getattr(queue.active_audio_source, "audio_started", True)),
            "duration": current.duration if current else 0,
            "volume": queue.volume,
            "active_filter": active_filter_id,
            "active_filter_name": fmeta.get("name", active_filter_id),
            "active_filter_params": norm_fparams,
            "active_filter_headphones": bool(fmeta.get("headphones_recommended", False)),
            "active_filter_speed_locked": bool(fmeta.get("speed_disabled_for_live", False)),
            "is_live_radio": is_live_radio,
            "active_speed": eff_filter_speed if hasattr(queue, "get_effective_speed") else 1.0,
            "repeat_mode": queue.repeat_mode,
            "autoplay": queue.autoplay,
            "is_247": queue.is_247,
            "radio_station": radio_name,
            "active_radio_info": queue.active_radio_station_info,
            "queue": upcoming,
            "queue_size": len(queue.tracks),
            "autoplay_meta": autoplay_meta,
            "prefetched_track": prefetched_data,
            "voice_latency": latency_ms,
            "latency_ms": latency_ms,
            "server_time": time.time()
        }

    async def send_guild_snapshot(self, ws: aiohttp.web.WebSocketResponse, guild_id: int, bot: Any):
        if bot is not None:
            self._last_bot = bot
        state = self.serialize_guild_playback(guild_id, bot)
        try:
            await ws.send_json({
                "event": "playback_update",
                "guild_id": str(guild_id),
                "data": state
            })
        except Exception:
            pass

    async def broadcast_playback_update(self, guild_id: int, bot: Any):
        """Broadcasts playback state updates to all subscribed web clients in <1 second."""
        if bot is not None:
            self._last_bot = bot
        if not self._active_sockets:
            return

        state = self.serialize_guild_playback(guild_id, bot)
        payload = json.dumps({
            "event": "playback_update",
            "guild_id": str(guild_id),
            "data": state
        })

        tasks = []
        for ws in list(self._active_sockets):
            sub_id = self._socket_guild_subscriptions.get(ws)
            if sub_id is None or sub_id == guild_id:
                tasks.append(ws.send_str(payload))

        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

def notify_guild_playback_changed(guild_id: int, bot: Any = None):
    """Safe, non-blocking dispatcher to push live updates to the web dashboard."""
    try:
        mgr = DashboardWebSocketManager.get_instance()
        bot = bot or mgr._last_bot
        loop = None
        if bot and hasattr(bot, "loop") and bot.loop and bot.loop.is_running():
            loop = bot.loop
        else:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                pass
        if loop and loop.is_running():
            loop.create_task(mgr.broadcast_playback_update(guild_id, bot))
    except Exception as e:
        log.debug(f"[Dashboard WS Notify] {e}")

