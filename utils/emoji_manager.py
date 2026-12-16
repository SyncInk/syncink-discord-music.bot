import os
import aiohttp
import base64
import discord
from typing import Dict, List, Optional
from utils.logger import log
from utils.emojis import (
    Emojis,
    EmojiPartials,
    EMOJI_NAME_MAP,
    UNICODE_FALLBACKS,
    VERIFIED_BOT_EMOJI_IDS,
    VERIFIED_BOT_EMOJIS_BY_NAME,
)

class EmojiManager:
    """
    Dynamically discovers, synchronizes, and auto-uploads Application Emojis
    directly to the SyncInk Radio application profile via Discord API v10 REST.
    Guarantees cross-server compatibility and completely eliminates raw broken :name: text.
    """

    # User-verified custom emojis (guaranteed application emojis)
    DEFAULT_KNOWN_EMOJIS = {
        "playing": {
            "id": 1559661648011075664,
            "name": "playing",
            "animated": True,
            "tag": "<a:playing:1559661648011075664>",
        },
        "syncwarning": {
            "id": 1520914584012328961,
            "name": "syncwarning",
            "animated": True,
            "tag": "<a:syncwarning:1520914584012328961>",
        },
        "sync_alert": {
            "id": 1520914584012328961,
            "name": "syncwarning",
            "animated": True,
            "tag": "<a:syncwarning:1520914584012328961>",
        },
        "syncalert": {
            "id": 1520914584012328961,
            "name": "syncwarning",
            "animated": True,
            "tag": "<a:syncwarning:1520914584012328961>",
        },
        "warning": {
            "id": 1520914584012328961,
            "name": "syncwarning",
            "animated": True,
            "tag": "<a:syncwarning:1520914584012328961>",
        },
        "alert": {
            "id": 1520914584012328961,
            "name": "syncwarning",
            "animated": True,
            "tag": "<a:syncwarning:1520914584012328961>",
        },
        "member": {
            "id": 1559185207033077901,
            "name": "member",
            "animated": False,
            "tag": "<:member:1559185207033077901>",
        },
        "members": {
            "id": 1559185207033077901,
            "name": "member",
            "animated": False,
            "tag": "<:member:1559185207033077901>",
        },
        "radio": {
            "id": 1558918719881740490,
            "name": "Radio",
            "animated": False,
            "tag": "<:Radio:1558918719881740490>",
        },
        "syncinkradio": {
            "id": 1558918719881740490,
            "name": "Radio",
            "animated": False,
            "tag": "<:Radio:1558918719881740490>",
        },
        "syncinkmusic": {
            "id": 1558918836303044688,
            "name": "syncinkmusic",
            "animated": False,
            "tag": "<:syncinkmusic:1558918836303044688>",
        },
        "syncink_music": {
            "id": 1558918836303044688,
            "name": "syncinkmusic",
            "animated": False,
            "tag": "<:syncinkmusic:1558918836303044688>",
        },
        "audia_ai": {
            "id": 1571879222908031078,
            "name": "Audia_AI",
            "animated": False,
            "tag": "<:Audia_AI:1571879222908031078>",
        },
        "audia": {
            "id": 1571879222908031078,
            "name": "Audia_AI",
            "animated": False,
            "tag": "<:Audia_AI:1571879222908031078>",
        },
        "audiaai": {
            "id": 1571879222908031078,
            "name": "Audia_AI",
            "animated": False,
            "tag": "<:Audia_AI:1571879222908031078>",
        },
        "approved": {
            "id": 1558019502019575918,
            "name": "approved",
            "animated": True,
            "tag": "<a:approved:1558019502019575918>",
        },
        "check_yes": {
            "id": 1558019502019575918,
            "name": "approved",
            "animated": True,
            "tag": "<a:approved:1558019502019575918>",
        },
        "refused": {
            "id": 1558019488408932423,
            "name": "refused",
            "animated": True,
            "tag": "<a:refused:1558019488408932423>",
        },
        "cancelled": {
            "id": 1558019488408932423,
            "name": "refused",
            "animated": True,
            "tag": "<a:refused:1558019488408932423>",
        },
        "like": {
            "id": 1559660676853797005,
            "name": "like",
            "animated": False,
            "tag": "<:like:1559660676853797005>",
        },
        "dislike": {
            "id": 1559660727373930657,
            "name": "dislike",
            "animated": False,
            "tag": "<:dislike:1559660727373930657>",
        },
        "nexttrack": {
            "id": 1558917288621777016,
            "name": "NextTrack",
            "animated": False,
            "tag": "<:NextTrack:1558917288621777016>",
        },
        "next": {
            "id": 1558917288621777016,
            "name": "NextTrack",
            "animated": False,
            "tag": "<:NextTrack:1558917288621777016>",
        },
        "playbutton": {
            "id": 1558913195119222814,
            "name": "PlayButton",
            "animated": False,
            "tag": "<:PlayButton:1558913195119222814>",
        },
        "play": {
            "id": 1558913195119222814,
            "name": "PlayButton",
            "animated": False,
            "tag": "<:PlayButton:1558913195119222814>",
        },
        "previous": {
            "id": 1558917154294997062,
            "name": "Previous",
            "animated": False,
            "tag": "<:Previous:1558917154294997062>",
        },
        "pause": {
            "id": 1558913299221979289,
            "name": "pause",
            "animated": False,
            "tag": "<:pause:1558913299221979289>",
        },
        "pausebutton": {
            "id": 1558913299221979289,
            "name": "pause",
            "animated": False,
            "tag": "<:pause:1558913299221979289>",
        },
        "queue": {
            "id": 1558916019089575936,
            "name": "queue",
            "animated": False,
            "tag": "<:queue:1558916019089575936>",
        },
        "queue_add": {
            "id": 1558915041896562860,
            "name": "queue_add",
            "animated": False,
            "tag": "<:queue_add:1558915041896562860>",
        },
        "queueadd": {
            "id": 1558915041896562860,
            "name": "queue_add",
            "animated": False,
            "tag": "<:queue_add:1558915041896562860>",
        },
        "repeat": {
            "id": 1558916635866308719,
            "name": "repeat",
            "animated": False,
            "tag": "<:repeat:1558916635866308719>",
        },
        "shuffle": {
            "id": 1558914298544136192,
            "name": "shuffle",
            "animated": False,
            "tag": "<:shuffle:1558914298544136192>",
        },
        "scale": {
            "id": 1568355166913167430,
            "name": "scale",
            "animated": False,
            "tag": "<:scale:1568355166913167430>",
        },
        "delete": {
            "id": 1558918533214380243,
            "name": "delete",
            "animated": False,
            "tag": "<:delete:1558918533214380243>",
        },
        "punjabipop": {
            "id": 1568327108533551144,
            "name": "PunjabiPop",
            "animated": False,
            "tag": "<:PunjabiPop:1568327108533551144>",
        },
        "punjabi_pop": {
            "id": 1568327108533551144,
            "name": "PunjabiPop",
            "animated": False,
            "tag": "<:PunjabiPop:1568327108533551144>",
        },
        "loficoffee": {
            "id": 1568327227983007864,
            "name": "LofiCoffee",
            "animated": False,
            "tag": "<:LofiCoffee:1568327227983007864>",
        },
        "lofi_coffee": {
            "id": 1568327227983007864,
            "name": "LofiCoffee",
            "animated": False,
            "tag": "<:LofiCoffee:1568327227983007864>",
        },
        "kpop": {
            "id": 1568327830981583039,
            "name": "Kpop",
            "animated": False,
            "tag": "<:Kpop:1568327830981583039>",
        },
        "indieacoustic": {
            "id": 1568327695639650464,
            "name": "Indieacoustic",
            "animated": False,
            "tag": "<:Indieacoustic:1568327695639650464>",
        },
        "indie_acoustic": {
            "id": 1568327695639650464,
            "name": "Indieacoustic",
            "animated": False,
            "tag": "<:Indieacoustic:1568327695639650464>",
        },
        "hiphop": {
            "id": 1568327544279662663,
            "name": "HipHop",
            "animated": False,
            "tag": "<:HipHop:1568327544279662663>",
        },
        "hip_hop": {
            "id": 1568327544279662663,
            "name": "HipHop",
            "animated": False,
            "tag": "<:HipHop:1568327544279662663>",
        },
        "energetichighbpm": {
            "id": 1568327456434430093,
            "name": "EnergetichighBPM",
            "animated": False,
            "tag": "<:EnergetichighBPM:1568327456434430093>",
        },
        "energetic_high_bpm": {
            "id": 1568327456434430093,
            "name": "EnergetichighBPM",
            "animated": False,
            "tag": "<:EnergetichighBPM:1568327456434430093>",
        },
        "edm": {
            "id": 1568327771501895762,
            "name": "EDM",
            "animated": False,
            "tag": "<:EDM:1568327771501895762>",
        },
        "romanticsoulful": {
            "id": 1568327378504130600,
            "name": "Romanticsoulful",
            "animated": False,
            "tag": "<:Romanticsoulful:1568327378504130600>",
        },
        "romantic_soulful": {
            "id": 1568327378504130600,
            "name": "Romanticsoulful",
            "animated": False,
            "tag": "<:Romanticsoulful:1568327378504130600>",
        },
        "refresh": {
            "id": 1568357873224781835,
            "name": "refresh",
            "animated": False,
            "tag": "<:refresh:1568357873224781835>",
        },
        "s_arrow": {
            "id": 1573698297728860231,
            "name": "s_arrow",
            "animated": False,
            "tag": "<:s_arrow:1573698297728860231>",
        },
        "sarrow": {
            "id": 1573698297728860231,
            "name": "s_arrow",
            "animated": False,
            "tag": "<:s_arrow:1573698297728860231>",
        },
        "filter_ctrl": {
            "id": 1582883352556609636,
            "name": "filter_ctrl",
            "animated": False,
            "tag": "<:filter_ctrl:1582883352556609636>",
        },
        "filterctrl": {
            "id": 1582883352556609636,
            "name": "filter_ctrl",
            "animated": False,
            "tag": "<:filter_ctrl:1582883352556609636>",
        },
        "filter_off": {
            "id": 1582891358841208923,
            "name": "filter_off",
            "animated": False,
            "tag": "<:filter_off:1582891358841208923>",
        },
        "filter_mobile": {
            "id": 1582891361139560480,
            "name": "filter_mobile",
            "animated": False,
            "tag": "<:filter_mobile:1582891361139560480>",
        },
        "filter_spatial8d": {
            "id": 1582891367376494743,
            "name": "filter_spatial8d",
            "animated": False,
            "tag": "<:filter_spatial8d:1582891367376494743>",
        },
        "filter_concert_hall": {
            "id": 1582891369662386256,
            "name": "filter_concert_hall",
            "animated": False,
            "tag": "<:filter_concert_hall:1582891369662386256>",
        },
        "filter_live_arena": {
            "id": 1582891375828144158,
            "name": "filter_live_arena",
            "animated": False,
            "tag": "<:filter_live_arena:1582891375828144158>",
        },
        "filter_studio_master": {
            "id": 1582891379493965855,
            "name": "filter_studio_master",
            "animated": False,
            "tag": "<:filter_studio_master:1582891379493965855>",
        },
        "filter_deep_bass": {
            "id": 1582891383558250699,
            "name": "filter_deep_bass",
            "animated": False,
            "tag": "<:filter_deep_bass:1582891383558250699>",
        },
        "filter_crystal_vocals": {
            "id": 1582891385936289802,
            "name": "filter_crystal_vocals",
            "animated": False,
            "tag": "<:filter_crystal_vocals:1582891385936289802>",
        },
        "filter_vocal_reduction": {
            "id": 1582891388180242563,
            "name": "filter_vocal_reduction",
            "animated": False,
            "tag": "<:filter_vocal_reduction:1582891388180242563>",
        },
        "filter_lofi_lounge": {
            "id": 1582891390629584916,
            "name": "filter_lofi_lounge",
            "animated": False,
            "tag": "<:filter_lofi_lounge:1582891390629584916>",
        },
        "filter_nightfall": {
            "id": 1582891393179852880,
            "name": "filter_nightfall",
            "animated": False,
            "tag": "<:filter_nightfall:1582891393179852880>",
        },
        "filter_slowed_reverie": {
            "id": 1582891395738243134,
            "name": "filter_slowed_reverie",
            "animated": False,
            "tag": "<:filter_slowed_reverie:1582891395738243134>",
        },
        "filter_vintage_vinyl": {
            "id": 1582891400595509358,
            "name": "filter_vintage_vinyl",
            "animated": False,
            "tag": "<:filter_vintage_vinyl:1582891400595509358>",
        },
        "filter_cinematic": {
            "id": 1582891403472805888,
            "name": "filter_cinematic",
            "animated": False,
            "tag": "<:filter_cinematic:1582891403472805888>",
        },
        "filter_underwater": {
            "id": 1582891406081392721,
            "name": "filter_underwater",
            "animated": False,
            "tag": "<:filter_underwater:1582891406081392721>",
        },
        "filter_custom": {
            "id": 1582891408665354381,
            "name": "filter_custom",
            "animated": False,
            "tag": "<:filter_custom:1582891408665354381>",
        },
    }

    # Essential application emojis and their candidate filenames in assets/emojis
    EMOJI_ASSET_FILES = {
        "sync_alert": ["sync-alert.gif", "syncink_voice_alert.gif", "sync-warning.gif"],
        "sync_check_yes": ["28943-check-yes2.gif"],
        "refused": ["7047-refused.gif"],
        "approved": ["2122-approved-check-box.gif"],
        "SyncInkAI": ["SyncInkAI.png", "SyncInk-AI.png"],
        "s_arrow": ["s_arrow.png"],
        "arrow": ["arrow.gif"],
        "playbutton": ["playbutton.png", "Play Button.png"],
        "pausebutton": ["pausebutton.png", "pause.png"],
        "previous": ["previous.png", "Previous Track.png"],
        "next": ["next.png", "Next Track.png"],
        "radio": ["radio.png", "Radio.png"],
        "queue": ["queue.png", "Queue.png"],
        "repeat": ["repeat.png"],
        "shuffle": ["shuffle.png"],
        "delete": ["delete.png"],
        "time": ["time.png"],
        "like": ["like.png"],
        "dislike": ["dislike.png"],
        "spotify": ["spotify.png"],
        "youtubemusic": ["youtubemusic.png"],
        "soundcloud": ["soundcloud.png"],
        "applemusic": ["applemusic.png", "apple-music.png"],
        "deezer": ["deezer.png"],
        "tidal": ["tidal.png"],
        "syncinkmusic": ["syncinkmusic.png", "syncink-music.png"],
        "settings": ["settings.gif"],
        "syncrobot": ["syncink_main_logo.png", "SyncInk_Logo.png", "connectionping.gif"],
        "connectionping": ["connectionping.gif"],
        "CPU": ["CPU.png"],
        "developer": ["developer.png"],
        "owner": ["owner.png"],
        "partnered": ["partnered.png"],
        "verified": ["verified.png"],
        "filter_off": ["filter_off.png"],
        "filter_mobile": ["filter_mobile.png"],
        "filter_spatial8d": ["filter_spatial8d.png"],
        "filter_concert_hall": ["filter_concert_hall.png"],
        "filter_live_arena": ["filter_live_arena.png"],
        "filter_studio_master": ["filter_studio_master.png"],
        "filter_deep_bass": ["filter_deep_bass.png"],
        "filter_crystal_vocals": ["filter_crystal_vocals.png"],
        "filter_vocal_reduction": ["filter_vocal_reduction.png"],
        "filter_lofi_lounge": ["filter_lofi_lounge.png"],
        "filter_nightfall": ["filter_nightfall.png"],
        "filter_slowed_reverie": ["filter_slowed_reverie.png"],
        "filter_vintage_vinyl": ["filter_vintage_vinyl.png"],
        "filter_cinematic": ["filter_cinematic.png"],
        "filter_underwater": ["filter_underwater.png"],
        "filter_custom": ["filter_custom.png"],
    }

    # Normalized emoji name -> (Emojis attribute, EmojiPartials attribute)
    MAPPINGS = {
        "playbutton": ("PLAY_BUTTON", "PLAY_BUTTON"),
        "pausebutton": ("PAUSE_BUTTON", "PAUSE_BUTTON"),
        "previous": ("PREVIOUS", "PREVIOUS"),
        "next": ("NEXT", "NEXT"),
        "queue": ("QUEUE", "QUEUE"),
        "queueadd": ("QUEUE_ADD", "QUEUE_ADD"),
        "queue_add": ("QUEUE_ADD", "QUEUE_ADD"),
        "repeat": ("REPEAT", "REPEAT"),
        "shuffle": ("SHUFFLE", "SHUFFLE"),
        "radio": ("RADIO", "RADIO"),
        "time": ("TIME", "TIME"),
        "syncinkmusic": ("SYNCINK_MUSIC", "SYNCINK_MUSIC"),
        "syncink_music": ("SYNCINK_MUSIC", "SYNCINK_MUSIC"),
        "youtubemusic": ("YOUTUBEMUSIC", "YOUTUBEMUSIC"),
        "spotify": ("SPOTIFY", "SPOTIFY"),
        "applemusic": ("APPLEMUSIC", "APPLEMUSIC"),
        "deezer": ("DEEZER", "DEEZER"),
        "delete": ("DELETE", "DELETE"),
        "tidal": ("TIDAL", "TIDAL"),
        "looking": ("LOOKING", "LOOKING"),
        "soundcloud": ("SOUNDCLOUD", "SOUNDCLOUD"),
        "like": ("LIKE", "LIKE"),
        "dislike": ("DISLIKE", "DISLIKE"),
        "playing": ("PLAYING", "PLAYING"),
        "sync_alert": ("WARNING", "WARNING"),
        "syncalert": ("ALERT", "ALERT"),
        "syncwarning": ("WARNING", "WARNING"),
        "sync_warning": ("WARNING", "WARNING"),
        "refused": ("REFUSED", "REFUSED"),
        "approved": ("APPROVED", "APPROVED"),
        "sync_check_yes": ("CHECK_YES", "CHECK_YES"),
        "synccheckyes": ("CHECK_YES", "CHECK_YES"),
        "check_yes": ("CHECK_YES", "CHECK_YES"),
        "checkyes": ("CHECK_YES", "CHECK_YES"),
        "loading": ("LOADING", "LOADING"),
        "connectionping": ("CONNECTION_PING", "CONNECTION_PING"),
        "syncrobot": ("SYNCBOT", "SYNCBOT"),
        "syncbot": ("SYNCBOT", "SYNCBOT"),
        "sync_bot": ("SYNCBOT", "SYNCBOT"),
        "syncinkai": ("AI", "AI"),
        "syncink_ai": ("AI", "AI"),
        "ai": ("AI", "AI"),
        "s_arrow": ("S_ARROW", "S_ARROW"),
        "sarrow": ("S_ARROW", "S_ARROW"),
        "arrow": ("ARROW", "ARROW"),
        "punjabipop": ("PUNJABI_POP", "PUNJABI_POP"),
        "loficoffee": ("LOFI_COFFEE", "LOFI_COFFEE"),
        "kpop": ("KPOP", "KPOP"),
        "indieacoustic": ("INDIE_ACOUSTIC", "INDIE_ACOUSTIC"),
        "hiphop": ("HIP_HOP", "HIP_HOP"),
        "energetichighbpm": ("ENERGETIC_HIGH_BPM", "ENERGETIC_HIGH_BPM"),
        "edm": ("EDM", "EDM"),
        "romanticsoulful": ("ROMANTIC_SOULFUL", "ROMANTIC_SOULFUL"),
        "refresh": ("REFRESH", "REFRESH"),
        "scale": ("SCALE", "SCALE"),
        "member": ("MEMBER", "MEMBER"),
        "members": ("MEMBERS", "MEMBERS"),
        "audia_ai": ("AUDIA_AI", "AUDIA_AI"),
        "audia": ("AUDIA_AI", "AUDIA_AI"),
        "audiaai": ("AUDIA_AI", "AUDIA_AI"),
        "nexttrack": ("NEXT", "NEXT"),
        "pause": ("PAUSE_BUTTON", "PAUSE_BUTTON"),
        "play": ("PLAY_BUTTON", "PLAY_BUTTON"),
        "filter_ctrl": ("FILTER_CTRL", "FILTER_CTRL"),
        "filterctrl": ("FILTER_CTRL", "FILTER_CTRL"),
        "filter_off": ("FILTER_OFF", "FILTER_OFF"),
        "filter_mobile": ("FILTER_MOBILE", "FILTER_MOBILE"),
        "filter_spatial8d": ("FILTER_SPATIAL8D", "FILTER_SPATIAL8D"),
        "filter_concert_hall": ("FILTER_CONCERT_HALL", "FILTER_CONCERT_HALL"),
        "filter_live_arena": ("FILTER_LIVE_ARENA", "FILTER_LIVE_ARENA"),
        "filter_studio_master": ("FILTER_STUDIO_MASTER", "FILTER_STUDIO_MASTER"),
        "filter_deep_bass": ("FILTER_DEEP_BASS", "FILTER_DEEP_BASS"),
        "filter_crystal_vocals": ("FILTER_CRYSTAL_VOCALS", "FILTER_CRYSTAL_VOCALS"),
        "filter_vocal_reduction": ("FILTER_VOCAL_REDUCTION", "FILTER_VOCAL_REDUCTION"),
        "filter_lofi_lounge": ("FILTER_LOFI_LOUNGE", "FILTER_LOFI_LOUNGE"),
        "filter_nightfall": ("FILTER_NIGHTFALL", "FILTER_NIGHTFALL"),
        "filter_slowed_reverie": ("FILTER_SLOWED_REVERIE", "FILTER_SLOWED_REVERIE"),
        "filter_vintage_vinyl": ("FILTER_VINTAGE_VINYL", "FILTER_VINTAGE_VINYL"),
        "filter_cinematic": ("FILTER_CINEMATIC", "FILTER_CINEMATIC"),
        "filter_underwater": ("FILTER_UNDERWATER", "FILTER_UNDERWATER"),
        "filter_custom": ("FILTER_CUSTOM", "FILTER_CUSTOM"),
    }

    @classmethod
    async def sync_application_emojis(cls, bot: discord.Client):
        log.info("[EmojiManager] Synchronizing Application and Bot Profile Emojis...")

        # 1. Resolve Application ID and Token
        app_id = None
        try:
            if hasattr(bot, "application_id") and bot.application_id:
                app_id = bot.application_id
        except Exception:
            pass

        if not app_id and hasattr(bot, "application") and bot.application:
            app_id = bot.application.id

        if not app_id:
            try:
                app_info = await bot.application_info()
                app_id = app_info.id
            except Exception:
                pass

        if not app_id and getattr(bot, "user", None):
            app_id = bot.user.id

        # Internal connection cache
        if app_id and hasattr(bot, "_connection"):
            try:
                bot._connection.application_id = app_id
            except Exception:
                pass

        token = getattr(bot.http, "token", None) or os.getenv("DISCORD_BOT_TOKEN") or os.getenv("DISCORD_TOKEN") or os.getenv("TOKEN")

        # Map of normalized name -> emoji dict {id, name, animated, tag}
        app_emoji_dict: Dict[str, dict] = {}
        rest_fetch_ok = False

        # 2. Fetch via Discord API v10 REST
        if app_id and token:
            headers = {
                "Authorization": f"Bot {token}",
                "Content-Type": "application/json"
            }
            url = f"https://discord.com/api/v10/applications/{app_id}/emojis"
            try:
                timeout = aiohttp.ClientTimeout(total=15)
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    async with session.get(url, headers=headers) as resp:
                        if resp.status == 200:
                            rest_fetch_ok = True
                            data = await resp.json()
                            items = data.get("items", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
                            log.info(f"[EmojiManager] REST: Found {len(items)} existing application emojis for App ID {app_id}.")
                            for it in items:
                                eid = int(it["id"])
                                ename = it["name"]
                                eanim = bool(it.get("animated", False))
                                etag = f"<a:{ename}:{eid}>" if eanim else f"<:{ename}:{eid}>"
                                norm = ename.lower().replace("-", "_").replace(" ", "")
                                app_emoji_dict[norm] = {
                                    "id": eid,
                                    "name": ename,
                                    "animated": eanim,
                                    "tag": etag
                                }
                        else:
                            log.warning(f"[EmojiManager] REST fetch emojis returned HTTP {resp.status}")
            except Exception as fe:
                log.warning(f"[EmojiManager] REST fetch emojis failed: {fe}")

        # Fallback to bot.fetch_application_emojis if REST was empty and library supports it
        if not app_emoji_dict and hasattr(bot, "fetch_application_emojis"):
            try:
                lib_emojis = await bot.fetch_application_emojis()
                rest_fetch_ok = True
                for em in lib_emojis:
                    norm = em.name.lower().replace("-", "_").replace(" ", "")
                    app_emoji_dict[norm] = {
                        "id": em.id,
                        "name": em.name,
                        "animated": em.animated,
                        "tag": str(em)
                    }
                log.info(f"[EmojiManager] Library fetch found {len(lib_emojis)} application emojis.")
            except Exception as le:
                log.debug(f"[EmojiManager] Library fetch application emojis error: {le}")

        # 3. Auto-Upload ONLY missing emojis (and ONLY when existing list fetch succeeded to avoid duplicates on restart)
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        candidate_dirs = [
            os.path.join(base_dir, "assets", "emojis"),
            os.path.join(base_dir, "assets"),
        ]

        if app_id and token and rest_fetch_ok:
            headers = {
                "Authorization": f"Bot {token}",
                "Content-Type": "application/json"
            }
            url = f"https://discord.com/api/v10/applications/{app_id}/emojis"
            timeout = aiohttp.ClientTimeout(total=20)
            try:
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    for target_name, file_candidates in cls.EMOJI_ASSET_FILES.items():
                        norm_key = target_name.lower().replace("-", "_").replace(" ", "")
                        if norm_key in app_emoji_dict:
                            continue

                        # Locate image asset file
                        found_path = None
                        for c_dir in candidate_dirs:
                            if not os.path.isdir(c_dir):
                                continue
                            for f_name in file_candidates:
                                p = os.path.join(c_dir, f_name)
                                if os.path.isfile(p):
                                    found_path = p
                                    break
                            if found_path:
                                break

                        if not found_path:
                            continue

                        file_size = os.path.getsize(found_path)
                        if file_size > 256 * 1024:
                            log.debug(f"[EmojiManager] Skipping '{target_name}': {found_path} exceeds 256KB")
                            continue

                        try:
                            with open(found_path, "rb") as f:
                                img_bytes = f.read()

                            b64_img = base64.b64encode(img_bytes).decode("utf-8")
                            ext = os.path.splitext(found_path)[1].lower().strip(".")
                            mime = "image/gif" if ext == "gif" else "image/png"
                            data_uri = f"data:{mime};base64,{b64_img}"

                            payload = {
                                "name": target_name,
                                "image": data_uri
                            }
                            async with session.post(url, headers=headers, json=payload) as post_resp:
                                if post_resp.status in (200, 201):
                                    created = await post_resp.json()
                                    eid = int(created["id"])
                                    ename = created["name"]
                                    eanim = bool(created.get("animated", False))
                                    etag = f"<a:{ename}:{eid}>" if eanim else f"<:{ename}:{eid}>"
                                    app_emoji_dict[norm_key] = {
                                        "id": eid,
                                        "name": ename,
                                        "animated": eanim,
                                        "tag": etag
                                    }
                                    log.info(f"[EmojiManager] Auto-uploaded Application Emoji '{target_name}' (ID: {eid}) directly to SyncInk Radio profile!")
                                else:
                                    resp_text = await post_resp.text()
                                    log.warning(f"[EmojiManager] Failed upload '{target_name}': HTTP {post_resp.status} - {resp_text[:120]}")
                        except Exception as up_err:
                            log.warning(f"[EmojiManager] Error uploading '{target_name}': {up_err}")
            except Exception as sess_err:
                log.warning(f"[EmojiManager] Upload session error: {sess_err}")

        # 4. Integrate guild emojis ONLY if this application has NO application emojis at all,
        # otherwise do NOT poll guild emojis because Discord strips unowned guild emojis to :name: text across servers.
        # True Application Emojis uploaded above work globally across all servers.
        pass

        # 5. Seed pre-configured known application emojis only if not already returned by live REST
        for norm, d in cls.DEFAULT_KNOWN_EMOJIS.items():
            if norm not in app_emoji_dict:
                app_emoji_dict[norm] = d

        # 6. Update global verified registries
        VERIFIED_BOT_EMOJI_IDS.clear()
        VERIFIED_BOT_EMOJIS_BY_NAME.clear()

        # Always protect user-verified application emojis
        VERIFIED_BOT_EMOJI_IDS.add(1559661648011075664)  # playing (animated)
        VERIFIED_BOT_EMOJI_IDS.add(1520914584012328961)  # syncwarning (animated)
        VERIFIED_BOT_EMOJI_IDS.add(1573698297728860231)  # s_arrow
        VERIFIED_BOT_EMOJI_IDS.add(1582883352556609636)  # filter_ctrl
        VERIFIED_BOT_EMOJI_IDS.add(1582891358841208923)  # filter_off
        VERIFIED_BOT_EMOJI_IDS.add(1582891361139560480)  # filter_mobile
        VERIFIED_BOT_EMOJI_IDS.add(1582891367376494743)  # filter_spatial8d
        VERIFIED_BOT_EMOJI_IDS.add(1582891369662386256)  # filter_concert_hall
        VERIFIED_BOT_EMOJI_IDS.add(1582891375828144158)  # filter_live_arena
        VERIFIED_BOT_EMOJI_IDS.add(1582891379493965855)  # filter_studio_master
        VERIFIED_BOT_EMOJI_IDS.add(1582891383558250699)  # filter_deep_bass
        VERIFIED_BOT_EMOJI_IDS.add(1582891385936289802)  # filter_crystal_vocals
        VERIFIED_BOT_EMOJI_IDS.add(1582891388180242563)  # filter_vocal_reduction
        VERIFIED_BOT_EMOJI_IDS.add(1582891390629584916)  # filter_lofi_lounge
        VERIFIED_BOT_EMOJI_IDS.add(1582891393179852880)  # filter_nightfall
        VERIFIED_BOT_EMOJI_IDS.add(1582891395738243134)  # filter_slowed_reverie
        VERIFIED_BOT_EMOJI_IDS.add(1582891400595509358)  # filter_vintage_vinyl
        VERIFIED_BOT_EMOJI_IDS.add(1582891403472805888)  # filter_cinematic
        VERIFIED_BOT_EMOJI_IDS.add(1582891406081392721)  # filter_underwater
        VERIFIED_BOT_EMOJI_IDS.add(1582891408665354381)  # filter_custom

        for norm, d in app_emoji_dict.items():
            VERIFIED_BOT_EMOJI_IDS.add(d["id"])
            VERIFIED_BOT_EMOJIS_BY_NAME[norm] = d["tag"]
            EMOJI_NAME_MAP[norm] = d["tag"]

        # Setup standard aliases
        alias_pairs = [
            ("sync_alert", "syncwarning"),
            ("syncalert", "syncwarning"),
            ("sync_warning", "syncwarning"),
            ("warning", "syncwarning"),
            ("alert", "syncwarning"),
            ("check_yes", "sync_check_yes"),
            ("synccheckyes", "sync_check_yes"),
            ("checkyes", "sync_check_yes"),
            ("sarrow", "s_arrow"),
            ("syncbot", "syncrobot"),
            ("sync_bot", "syncrobot"),
            ("bot", "syncrobot"),
            ("ai", "syncinkai"),
            ("syncink_ai", "syncinkai"),
            ("chatgpt", "syncinkai"),
        ]
        for alias, target in alias_pairs:
            if target in VERIFIED_BOT_EMOJIS_BY_NAME:
                tag = VERIFIED_BOT_EMOJIS_BY_NAME[target]
                VERIFIED_BOT_EMOJIS_BY_NAME[alias] = tag
                EMOJI_NAME_MAP[alias] = tag
                if target in app_emoji_dict and alias not in app_emoji_dict:
                    app_emoji_dict[alias] = app_emoji_dict[target]

        # 7. Dynamically bind into Emojis and EmojiPartials
        synced_count = 0
        for name_key, (emoji_attr, partial_attr) in cls.MAPPINGS.items():
            if name_key in app_emoji_dict:
                d = app_emoji_dict[name_key]
                setattr(Emojis, emoji_attr, d["tag"])
                setattr(EmojiPartials, partial_attr, discord.PartialEmoji(
                    name=d["name"],
                    id=d["id"],
                    animated=d["animated"]
                ))
                synced_count += 1
            else:
                fallback = UNICODE_FALLBACKS.get(name_key, "⚠️")
                setattr(Emojis, emoji_attr, fallback)
                setattr(EmojiPartials, partial_attr, discord.PartialEmoji(name=fallback))

        # Core aliases
        if hasattr(Emojis, "WARNING"):
            setattr(Emojis, "ALERT", getattr(Emojis, "WARNING"))
            setattr(EmojiPartials, "ALERT", getattr(EmojiPartials, "WARNING"))
        if hasattr(Emojis, "SYNCBOT"):
            setattr(Emojis, "BOT", getattr(Emojis, "SYNCBOT"))
            setattr(EmojiPartials, "BOT", getattr(EmojiPartials, "SYNCBOT"))
        if hasattr(Emojis, "AI"):
            setattr(Emojis, "CHATGPT", getattr(Emojis, "AI"))
            setattr(EmojiPartials, "CHATGPT", getattr(EmojiPartials, "AI"))

        # Update PLATFORM_EMOJIS_MAP in music_service if loaded
        try:
            from services.music_service import PLATFORM_EMOJIS_MAP
            PLATFORM_EMOJIS_MAP['youtube'] = Emojis.YOUTUBEMUSIC
            PLATFORM_EMOJIS_MAP['youtubemusic'] = Emojis.YOUTUBEMUSIC
            PLATFORM_EMOJIS_MAP['spotify'] = Emojis.SPOTIFY
            PLATFORM_EMOJIS_MAP['applemusic'] = Emojis.APPLEMUSIC
            PLATFORM_EMOJIS_MAP['apple_music'] = Emojis.APPLEMUSIC
            PLATFORM_EMOJIS_MAP['deezer'] = Emojis.DEEZER
            PLATFORM_EMOJIS_MAP['tidal'] = Emojis.TIDAL
            PLATFORM_EMOJIS_MAP['soundcloud'] = Emojis.SOUNDCLOUD
            PLATFORM_EMOJIS_MAP['radio'] = Emojis.RADIO
            PLATFORM_EMOJIS_MAP['arbitrary'] = Emojis.SYNCINK_MUSIC
        except Exception:
            pass

        log.info(f"[EmojiManager] Synchronized {synced_count} application emojis into active bot system! ({len(VERIFIED_BOT_EMOJI_IDS)} verified IDs)")
