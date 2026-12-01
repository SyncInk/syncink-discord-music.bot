import asyncio
import colorsys
import io
import ipaddress
import re
import socket
import time
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple
import aiohttp
try:
    from PIL import Image
except ImportError:
    Image = None
from utils.logger import log

DEFAULT_LOGO_URL = "static/syncink-main.jpg"

DEFAULT_COVER_THEME: Dict[str, Any] = {
    "primary": "#8055D9",
    "secondary": "#B9A2F2",
    "primary_rgb": "128, 85, 217",
    "secondary_rgb": "185, 162, 242",
    "is_default": True,
}

_GENERIC_AUTHORS = {
    "", "artist", "unknown artist", "various artists", "song", "radio", "unknown"
}
_YT_ID_RE = re.compile(
    r"(?:v=|youtu\.be/|youtube\.com/(?:embed|shorts|live)/)([A-Za-z0-9_-]{11})"
)
_CLEAN_NOISE_RE = re.compile(
    r"\s*[\(\[](?:official|lyrics?|lyrical|audio|video|4k|hd|hq|remastered|full\s*song|slowed|reverb)[^\)\]]*[\)\]]",
    re.IGNORECASE,
)


def is_fallback_artwork(url: Optional[str]) -> bool:
    """Returns True when thumbnail is empty, invalid, or a generic SyncInk fallback logo."""
    if not url or not isinstance(url, str):
        return True
    cleaned = url.strip()
    if not cleaned.startswith(("http://", "https://")):
        return True
    return ("74l9su.png" in cleaned) or ("radio-bot.jpg" in cleaned) or ("syncink-main.jpg" in cleaned)


def is_unofficial_video_artwork(url: Optional[str]) -> bool:
    """Returns True for YouTube landscape/vertical video or Shorts thumbnails that should upgrade to square album art."""
    if not url or not isinstance(url, str):
        return False
    low = url.strip().lower()
    return any(
        host in low
        for host in (
            "ytimg.com",
            "img.youtube.com",
            "yt3.ggpht.com",
            "youtube.com/",
            "youtu.be/",
        )
    )


def extract_youtube_poster(url: Optional[str]) -> Optional[str]:
    """Derives the deterministic YouTube high-quality video poster URL from a watch/short link."""
    if not url or not isinstance(url, str):
        return None
    m = _YT_ID_RE.search(url)
    if m:
        return f"https://i.ytimg.com/vi/{m.group(1)}/hqdefault.jpg"
    return None


class ArtworkService:
    """
    Resolves and caches official album/track cover posters (iTunes -> Deezer -> YouTube)
    so Listening History, Top Tracks, and player embeds display real track artwork
    instead of falling back to the generic bot icon.
    """
    _cache: Dict[str, Tuple[float, Optional[str]]] = {}
    _theme_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
    _MAX_CACHE = 2000
    _MAX_THEME_CACHE = 500
    _POSITIVE_TTL = 43200.0  # 12 hours
    _NEGATIVE_TTL = 600.0    # 10 minutes
    _THEME_TTL = 86400.0     # 24 hours

    @classmethod
    def _clean_terms(cls, title: str, author: str) -> Tuple[str, str]:
        t = _CLEAN_NOISE_RE.sub("", (title or "").strip())
        t = re.sub(r"\s+", " ", t).strip()
        a = (author or "").strip()
        if a.lower() in _GENERIC_AUTHORS:
            a = ""
        return t, a

    @classmethod
    def _cache_key(cls, title: str, author: str) -> str:
        t, a = cls._clean_terms(title, author)
        return f"{t.lower()}::{a.lower()}"

    @classmethod
    def get_cached(cls, title: str, author: str) -> Tuple[bool, Optional[str]]:
        key = cls._cache_key(title, author)
        entry = cls._cache.get(key)
        if not entry:
            return False, None
        ts, val = entry
        ttl = cls._POSITIVE_TTL if val else cls._NEGATIVE_TTL
        if time.time() - ts > ttl:
            cls._cache.pop(key, None)
            return False, None
        return True, val

    @classmethod
    def set_cached(cls, title: str, author: str, url: Optional[str]) -> None:
        if len(cls._cache) >= cls._MAX_CACHE:
            # Evict oldest quarter cleanly
            oldest = sorted(cls._cache.items(), key=lambda kv: kv[1][0])[: cls._MAX_CACHE // 4]
            for k, _ in oldest:
                cls._cache.pop(k, None)
        cls._cache[cls._cache_key(title, author)] = (time.time(), url)

    @classmethod
    async def _fetch_itunes_poster(
        cls, session: aiohttp.ClientSession, title: str, author: str
    ) -> Optional[str]:
        t, a = cls._clean_terms(title, author)
        if not t:
            return None
        query = f"{a} {t}".strip() if a else t
        url = f"https://itunes.apple.com/search?term={urllib.parse.quote(query)}&entity=song&limit=5"
        try:
            async with session.get(url) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json(content_type=None)
                results = data.get("results") or []
                if not results:
                    return None

                t_tokens = {w for w in re.findall(r"[a-z0-9]+", t.lower()) if len(w) >= 2}
                a_low = a.lower()
                best_item = None
                best_score = -1

                for item in results:
                    it_title = str(item.get("trackName") or "").lower()
                    it_art = str(item.get("artistName") or "").lower()
                    art_url = item.get("artworkUrl100") or item.get("artworkUrl60")
                    if not art_url:
                        continue
                    score = 0
                    if t.lower() in it_title or it_title in t.lower():
                        score += 4
                    else:
                        overlap = sum(1 for tok in t_tokens if tok in it_title)
                        score += overlap
                    if a_low and (a_low in it_art or it_art in a_low):
                        score += 4
                    if score > best_score:
                        best_score = score
                        best_item = art_url

                if not best_item or best_score <= 0:
                    # Still allow top result if iTunes returned a single direct match and no artist conflict
                    if a_low and results:
                        first_art = str(results[0].get("artistName") or "").lower()
                        if a_low not in first_art and first_art not in a_low:
                            return None
                    best_item = results[0].get("artworkUrl100") or results[0].get("artworkUrl60")

                if best_item:
                    return re.sub(r"\d+x\d+bb", "600x600bb", best_item)
        except Exception as e:
            log.debug(f"[ArtworkService iTunes] {e}")
        return None

    @classmethod
    async def _fetch_deezer_poster(
        cls, session: aiohttp.ClientSession, title: str, author: str
    ) -> Optional[str]:
        t, a = cls._clean_terms(title, author)
        if not t:
            return None
        query = f"{a} {t}".strip() if a else t
        url = f"https://api.deezer.com/search?q={urllib.parse.quote(query)}&limit=3"
        try:
            async with session.get(url) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json(content_type=None)
                items = data.get("data") or []
                if not items:
                    return None
                album = items[0].get("album") or {}
                cover = album.get("cover_xl") or album.get("cover_big") or album.get("cover_medium")
                if cover and str(cover).startswith("http"):
                    return cover
        except Exception as e:
            log.debug(f"[ArtworkService Deezer] {e}")
        return None

    @classmethod
    async def resolve_official_artwork(
        cls,
        title: str,
        author: str = "",
        track_url: str = "",
        existing_thumb: Optional[str] = None,
        platform: str = "",
        session: Optional[aiohttp.ClientSession] = None,
    ) -> Optional[str]:
        """Resolves square official album/single artwork URL (iTunes/Deezer) and rejects YouTube video frames."""
        if existing_thumb and not is_fallback_artwork(existing_thumb) and not is_unofficial_video_artwork(existing_thumb):
            return existing_thumb

        # Check live radio stations against RadioService favicons first
        if (platform or "").lower() == "radio":
            try:
                from services.radio_service import RadioService
                r_svc = RadioService.get_instance()
                t_low = (title or "").strip().lower()
                for st in (getattr(r_svc, "stations", None) or []):
                    if isinstance(st, dict) and str(st.get("name", "")).strip().lower() == t_low:
                        fav = st.get("favicon")
                        if fav and not is_fallback_artwork(fav) and not is_unofficial_video_artwork(fav):
                            return fav
                        break
            except Exception:
                pass
            return None

        hit, cached = cls.get_cached(title, author)
        if hit:
            return cached

        async def _lookup(cli: aiohttp.ClientSession) -> Optional[str]:
            poster = await cls._fetch_itunes_poster(cli, title, author)
            if not poster:
                poster = await cls._fetch_deezer_poster(cli, title, author)
            return poster

        poster: Optional[str] = None
        if session is not None:
            poster = await _lookup(session)
        else:
            try:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=2.5)) as cli:
                    poster = await _lookup(cli)
            except Exception:
                poster = None

        cls.set_cached(title, author, poster)
        return poster

    @classmethod
    async def enrich_records(
        cls,
        records: List[Dict[str, Any]],
        db_conn: Any = None,
        key_title: str = "track_title",
        key_author: str = "track_author",
        key_url: str = "track_url",
        key_thumb: str = "thumbnail_url",
        max_network_lookups: int = 20,
    ) -> None:
        """
        Concurrently resolves official square posters for records whose thumbnail is empty,
        fallback logo, or an unofficial YouTube video thumbnail.
        Persists resolved official URLs back to listening_history rows cleanly.
        """
        if not records:
            return

        need_lookup: List[Tuple[str, str, str, str]] = []
        seen_pairs = set()

        for rec in records:
            if not isinstance(rec, dict):
                continue
            cur_thumb = rec.get(key_thumb)
            if not is_fallback_artwork(cur_thumb) and not is_unofficial_video_artwork(cur_thumb):
                continue

            title = str(rec.get(key_title) or "").strip()
            author = str(rec.get(key_author) or "").strip()
            t_url = str(rec.get(key_url) or "").strip()
            plat = str(rec.get("platform") or "").strip().lower()

            hit, cached = cls.get_cached(title, author)
            if hit:
                if cached and not is_fallback_artwork(cached) and not is_unofficial_video_artwork(cached):
                    rec[key_thumb] = cached
                elif is_unofficial_video_artwork(cur_thumb):
                    rec[key_thumb] = DEFAULT_LOGO_URL
                continue

            pair_key = cls._cache_key(title, author)
            if pair_key not in seen_pairs and len(need_lookup) < max_network_lookups:
                seen_pairs.add(pair_key)
                need_lookup.append((title, author, t_url, plat))

        if need_lookup:
            sem = asyncio.Semaphore(6)
            try:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=2.5)) as cli:
                    async def _worker(t: str, a: str, u: str, p: str):
                        async with sem:
                            await cls.resolve_official_artwork(t, a, u, None, p, session=cli)
                    await asyncio.gather(*[_worker(*args) for args in need_lookup], return_exceptions=True)
            except Exception as err:
                log.debug(f"[ArtworkService Enrich Batch] {err}")

        # Apply newly cached official square results & optionally heal DB rows cleanly
        db_updates: List[Tuple[int, str]] = []
        for rec in records:
            if not isinstance(rec, dict):
                continue
            cur_thumb = rec.get(key_thumb)
            if not is_fallback_artwork(cur_thumb) and not is_unofficial_video_artwork(cur_thumb):
                continue
            title = str(rec.get(key_title) or "").strip()
            author = str(rec.get(key_author) or "").strip()
            _, cached = cls.get_cached(title, author)
            resolved = cached
            if resolved and not is_fallback_artwork(resolved) and not is_unofficial_video_artwork(resolved):
                rec[key_thumb] = resolved
                row_id = rec.get("id")
                if isinstance(row_id, int) and 0 < row_id < 800000:
                    db_updates.append((row_id, resolved))
            elif is_unofficial_video_artwork(cur_thumb):
                rec[key_thumb] = DEFAULT_LOGO_URL

        if db_conn and db_updates:
            for rid, poster_url in db_updates:
                try:
                    await db_conn.execute(
                        "UPDATE listening_history SET thumbnail_url = $1 WHERE id = $2",
                        poster_url,
                        rid,
                    )
                except Exception:
                    pass

    @classmethod
    def _is_public_ip_address(cls, host: str) -> bool:
        try:
            ip_obj = ipaddress.ip_address(host)
            return not (ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved or ip_obj.is_multicast)
        except ValueError:
            pass
        try:
            infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
            if not infos:
                return False
            for info in infos:
                addr = info[4][0].split("%")[0]
                ip_obj = ipaddress.ip_address(addr)
                if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved or ip_obj.is_multicast:
                    return False
            return True
        except Exception:
            return True

    @classmethod
    def _is_safe_public_image_url(cls, image_url: str, resolve_dns: bool = False) -> bool:
        try:
            parsed = urllib.parse.urlsplit(image_url.strip())
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                return False
            host = parsed.hostname.lower().strip(".")
            if host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
                return False
            try:
                ip_obj = ipaddress.ip_address(host)
                if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved or ip_obj.is_multicast:
                    return False
            except ValueError:
                if resolve_dns and not cls._is_public_ip_address(host):
                    return False
            return True
        except Exception:
            return False

    @classmethod
    def extract_palette_from_bytes(cls, image_bytes: bytes) -> Dict[str, Any]:
        """Computes vibrant dark-UI compatible primary & highlight accents from cover image bytes."""
        if not image_bytes or Image is None:
            return dict(DEFAULT_COVER_THEME)
        try:
            with Image.open(io.BytesIO(image_bytes)) as im:
                rgb_im = im.convert("RGB").resize((36, 36))
                raw_pixels = (
                    rgb_im.get_flattened_data()
                    if hasattr(rgb_im, "get_flattened_data")
                    else rgb_im.getdata()
                )
                pixels = list(raw_pixels)
        except Exception:
            return dict(DEFAULT_COVER_THEME)

        # 24 hue bins weighted by chromatic vibrancy so fiery/warm posters (orange/red/gold/teal) match accurately
        bins: Dict[int, Dict[str, float]] = {}
        for r, g, b in pixels:
            h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
            if v < 0.14 or s < 0.20 or (s < 0.25 and v > 0.90):
                continue
            weight = (0.18 + (s ** 1.4) * 2.4) * (0.35 + min(v, 0.94))
            bucket = int(h * 24) % 24
            b_entry = bins.setdefault(bucket, {"w": 0.0, "h": 0.0, "s": 0.0, "v": 0.0})
            b_entry["w"] += weight
            b_entry["h"] += h * weight
            b_entry["s"] += s * weight
            b_entry["v"] += v * weight

        if not bins:
            return dict(DEFAULT_COVER_THEME)

        best = max(bins.values(), key=lambda d: d["w"])
        w = max(best["w"], 1e-6)
        hue = (best["h"] / w) % 1.0
        avg_s = best["s"] / w
        avg_v = best["v"] / w

        # Preserve dominant saturation & luminous highlight contrast against dark surfaces
        pri_s = max(0.56, min(0.90, avg_s))
        pri_v = max(0.64, min(0.86, avg_v))
        pr_f, pg_f, pb_f = colorsys.hsv_to_rgb(hue, pri_s, pri_v)
        pr, pg, pb = int(round(pr_f * 255)), int(round(pg_f * 255)), int(round(pb_f * 255))

        sec_s = max(0.32, pri_s * 0.65)
        sec_v = min(0.98, max(0.88, pri_v + 0.16))
        sr_f, sg_f, sb_f = colorsys.hsv_to_rgb(hue, sec_s, sec_v)
        sr, sg, sb = int(round(sr_f * 255)), int(round(sg_f * 255)), int(round(sb_f * 255))

        return {
            "primary": f"#{pr:02x}{pg:02x}{pb:02x}",
            "secondary": f"#{sr:02x}{sg:02x}{sb:02x}",
            "primary_rgb": f"{pr}, {pg}, {pb}",
            "secondary_rgb": f"{sr}, {sg}, {sb}",
            "is_default": False,
        }

    @classmethod
    async def fetch_safe_image_bytes(cls, image_url: Optional[str]) -> Optional[Tuple[bytes, str]]:
        """Safely downloads public cover image bytes (used for theme extraction and same-origin proxy)."""
        if not image_url or is_fallback_artwork(image_url) or is_unofficial_video_artwork(image_url):
            return None
        cleaned = image_url.strip()
        if not cls._is_safe_public_image_url(cleaned, resolve_dns=True):
            return None
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3.5)) as cli:
                async with cli.get(cleaned, headers={"User-Agent": "SyncInkRadio/2.6"}) as resp:
                    if resp.status != 200:
                        return None
                    ctype = (resp.headers.get("Content-Type") or "image/jpeg").split(";")[0].strip().lower()
                    if not ctype.startswith("image/"):
                        return None
                    raw = await resp.content.read(3 * 1024 * 1024)
                    if not raw:
                        return None
                    return raw, ctype
        except Exception as err:
            log.debug(f"[ArtworkService Fetch] {err}")
        return None

    @classmethod
    async def extract_cover_theme(cls, image_url: Optional[str]) -> Dict[str, Any]:
        """Fetches an official song cover URL safely (cached) and derives matching UI colors."""
        if not image_url or is_fallback_artwork(image_url) or is_unofficial_video_artwork(image_url):
            return dict(DEFAULT_COVER_THEME)

        cleaned = image_url.strip()
        cached_entry = cls._theme_cache.get(cleaned)
        if cached_entry and (time.time() - cached_entry[0]) <= cls._THEME_TTL:
            return dict(cached_entry[1])

        if not cls._is_safe_public_image_url(cleaned, resolve_dns=True):
            return dict(DEFAULT_COVER_THEME)

        theme = dict(DEFAULT_COVER_THEME)
        fetched = await cls.fetch_safe_image_bytes(cleaned)
        if fetched:
            theme = cls.extract_palette_from_bytes(fetched[0])

        if len(cls._theme_cache) >= cls._MAX_THEME_CACHE:
            oldest = sorted(cls._theme_cache.items(), key=lambda kv: kv[1][0])[: cls._MAX_THEME_CACHE // 4]
            for k, _ in oldest:
                cls._theme_cache.pop(k, None)
        cls._theme_cache[cleaned] = (time.time(), dict(theme))
        return theme
