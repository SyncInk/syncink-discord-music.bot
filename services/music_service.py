import array
import asyncio
import concurrent.futures
import os
import re
import shutil
import tempfile
import time
import urllib.parse
from collections import deque
from dataclasses import dataclass
from typing import Tuple, Any, Callable, Dict, List, Optional
import queue
import threading
import aiohttp
import discord
from utils.logger import log
from utils.emojis import Emojis, EmojiPartials
import discord.opus

try:
    import yt_dlp
except ImportError:
    yt_dlp = None
    log.warning("[Music Service] yt-dlp is not installed. Run ?fixmusic to auto-install dependencies.")


_SENSITIVE_QUERY_RE = re.compile(r"([?&](?:sig|lsig|sparams|token|key|auth|signature|Authorization|Cookie)=)[^&\s]+", re.IGNORECASE)
_URL_QUERY_RE = re.compile(r"(https?://[^\s/]+/[^\s?]*)\?[^\s\"']+")
_SENSITIVE_HDR_LINE_RE = re.compile(r"(?im)^.*(?:cookie|authorization|set-cookie|x-goog-visitor-id).*$")


def sanitize_log_text(text: str) -> str:
    """Scrubs URL signatures, cookies, and authorization headers before logging (Condition 7)."""
    if not text:
        return ""
    cleaned = _SENSITIVE_HDR_LINE_RE.sub("[REDACTED_HEADER]", str(text))
    cleaned = _SENSITIVE_QUERY_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _URL_QUERY_RE.sub(r"\1?[REDACTED_PARAMS]", cleaned)
    return cleaned


def extract_url_expiry(stream_url: str, max_ttl: float = 1800.0, safety_margin: float = 300.0) -> float:
    """
    Parses the CDN signature expiry timestamp (`expire=` query or `/expire/<ts>/` path)
    and returns an internal cache deadline at least `safety_margin` seconds before expiry.
    """
    now = time.time()
    default_deadline = now + min(900.0, max_ttl)
    if not stream_url or not isinstance(stream_url, str):
        return default_deadline
    try:
        parsed = urllib.parse.urlparse(stream_url)
        qs = urllib.parse.parse_qs(parsed.query)
        exp_val = None
        if "expire" in qs and qs["expire"]:
            exp_val = float(qs["expire"][0])
        else:
            m = re.search(r"/expire/(\d{9,12})(?:/|$)", parsed.path or "")
            if m:
                exp_val = float(m.group(1))
        if exp_val and exp_val > now + 60.0:
            # Never hold stale URLs past (expire - 5 min), and cap cache lifetime to 30 min
            return min(exp_val - safety_margin, now + max_ttl)
    except Exception:
        pass
    return default_deadline


def sanitize_user_agent(headers: Optional[Dict[str, Any]]) -> Optional[str]:
    """Extracts a safe single-line User-Agent for FFmpeg without ever copying cookies or auth headers."""
    if not headers or not isinstance(headers, dict):
        return None
    for k, v in headers.items():
        if str(k).lower() == "user-agent" and isinstance(v, str):
            ua = re.sub(r"[\r\n]+", " ", v).strip()
            if ua and "cookie" not in ua.lower() and "authorization" not in ua.lower():
                return ua[:300]
    return None

def ensure_opus_loaded() -> bool:
    """Ensures native libopus C library is loaded for smooth, stutter-free Discord voice encoding."""
    if discord.opus.is_loaded():
        return True
    try:
        discord.opus._load_default()
        if discord.opus.is_loaded():
            log.info("[Audio Engine] Native libopus library successfully loaded via default loader.")
            return True
    except Exception as e:
        log.debug(f"[Audio Engine] _load_default: {e}")

    candidates = [
        "libopus-0.x64.dll",
        "libopus.so.0",
        "libopus.so",
        "/data/data/com.termux/files/usr/lib/libopus.so",
        "/usr/lib/x86_64-linux-gnu/libopus.so.0",
        "/usr/lib/aarch64-linux-gnu/libopus.so.0",
        "/usr/local/lib/libopus.so",
        "libopus.dylib",
    ]
    for candidate in candidates:
        try:
            discord.opus.load_opus(candidate)
            if discord.opus.is_loaded():
                log.info(f"[Audio Engine] Native libopus loaded from {candidate}")
                return True
        except Exception:
            continue

    log.warning("[Audio Engine] Could not load native libopus library; software fallback will be used.")
    return False

# Initialize Opus engine immediately on module import
ensure_opus_loaded()

def get_ffmpeg_path() -> str:
    """Finds the best ffmpeg executable available across Termux, Linux, and Windows."""
    env_path = os.getenv("FFMPEG_PATH")
    if env_path and (os.path.exists(env_path) or shutil.which(env_path)):
        return env_path
    candidates = [
        "/data/data/com.termux/files/usr/bin/ffmpeg",
        "/usr/bin/ffmpeg",
        "/usr/local/bin/ffmpeg",
        os.path.join(os.path.dirname(os.path.dirname(__file__)), "ffmpeg.exe"),
        os.path.join(os.path.dirname(os.path.dirname(__file__)), "ffmpeg"),
    ]
    for c in candidates:
        if c and os.path.exists(c):
            return c
    sys_path = shutil.which("ffmpeg")
    if sys_path:
        return sys_path
    return "ffmpeg"

from services.track_cleaner import clean_track_metadata, clean_title


def format_duration(seconds: Optional[int]) -> str:
    if seconds is None or seconds < 0:
        return "LIVE"
    minutes, secs = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"

def parse_time_to_seconds(time_str: str) -> Optional[int]:
    if not time_str:
        return None
    time_str = time_str.strip()
    if time_str.isdigit():
        return int(time_str)
    parts = time_str.split(":")
    try:
        if len(parts) == 2:
            return int(parts[0]) * 60 + int(parts[1])
        elif len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
    except ValueError:
        return None
    return None

RADIO_STATIONS = {
    'lofi': {
        'name': '24/7 Lofi & Chill Beats',
        'genre': 'Lofi Chill / Instrumental',
        'queries': [
            'lofi instrumental song',
            'chillhop instrumental track',
            'jazzy lofi beat song',
            'relaxing lofi song no vocals'
        ],
    },
    'synthwave': {
        'name': '80s Synthwave / Retro Chill',
        'genre': 'Synthwave / Retro 80s',
        'queries': [
            'synthwave instrumental song',
            'retrowave outrun track',
            'chill synthwave song',
            '80s retro electronic track'
        ],
    },
    'coffee': {
        'name': 'Smooth Coffee Shop Jazz',
        'genre': 'Jazz & Acoustic Lounge',
        'queries': [
            'coffee shop jazz song instrumental',
            'smooth jazz track',
            'acoustic cafe instrumental song',
            'relaxing jazz piano track'
        ],
    },
    'sleep': {
        'name': 'Deep Sleep Ambient Music',
        'genre': 'Ambient / Sleep Waves',
        'queries': [
            'deep sleep ambient song',
            'calm ambient track no vocals',
            'soft piano sleep track',
            'peaceful soundscape instrumental song'
        ],
    },
    'gaming': {
        'name': 'NCS EDM Gaming Radio',
        'genre': 'Electronic & Gaming EDM',
        'queries': [
            'gaming edm track',
            'melodic electronic gaming song',
            'drum and bass gaming track',
            'copyright free edm song'
        ],
    },
}

PLATFORM_EMOJIS_MAP = {
    'youtube': Emojis.YOUTUBEMUSIC,
    'youtubemusic': Emojis.YOUTUBEMUSIC,
    'spotify': Emojis.SPOTIFY,
    'applemusic': Emojis.APPLEMUSIC,
    'apple_music': Emojis.APPLEMUSIC,
    'deezer': Emojis.DEEZER,
    'tidal': Emojis.TIDAL,
    'soundcloud': Emojis.SOUNDCLOUD,
    'radio': Emojis.RADIO,
    'arbitrary': Emojis.SYNCINK_MUSIC,
}

@dataclass
class Track:
    title: str
    clean_title: str
    author: str
    duration: Optional[int]
    url: str
    stream_url: str
    thumbnail: Optional[str]
    platform: str
    requested_by: discord.Member
    is_live: bool = False
    is_radio: bool = False
    radio_station_id: Optional[str] = None
    is_autoplay: bool = False
    _stream_resolved_at: float = 0.0
    _stream_expires_at: float = 0.0
    stream_user_agent: Optional[str] = None
    stream_codec: Optional[str] = None

    @property
    def formatted_duration(self) -> str:
        return "LIVE" if self.is_live else format_duration(self.duration)

    @property
    def platform_emoji(self) -> str:
        return PLATFORM_EMOJIS_MAP.get(self.platform.lower(), Emojis.SYNCINK_MUSIC)

class GuildMusicQueue:
    def __init__(self, guild_id: int):
        self.guild_id = guild_id
        self.voice_client: Optional[discord.VoiceClient] = None
        self.text_channel: Optional[discord.abc.Messageable] = None
        self.tracks: List[Track] = []
        self.current_track: Optional[Track] = None
        self.history: List[Track] = []
        self.volume: int = 100
        self.repeat_mode: str = "off"  # 'off', 'track', 'queue'
        self.autoplay: bool = False
        self.is_247: bool = False
        self.now_playing_message: Optional[discord.Message] = None
        self.start_time: float = 0.0
        self.paused_at: Optional[float] = None
        self.total_paused_duration: float = 0.0
        self.seek_offset: float = 0.0
        self.active_audio_source: Optional["BufferedAudioSource"] = None
        self.inactivity_task: Optional[asyncio.Task] = None
        self.active_radio_station: Optional[str] = None
        self.active_radio_station_info: Optional[Dict[str, Any]] = None
        self.radio_recent_urls: List[str] = []
        self.radio_menu_url: Optional[str] = None
        self.radio_menu_message: Optional[discord.Message] = None
        self.manual_skip: bool = False
        self.playback_token: int = 0
        self.advance_lock = asyncio.Lock()
        # AI AutoPlay state
        self.prefetched_autoplay_track: Optional[Track] = None
        self.prefetched_autoplay_meta: Optional[Dict[str, Any]] = None
        self.prefetch_task: Optional[asyncio.Task] = None
        self.last_autoplay_meta: Optional[Dict[str, Any]] = None
        self.session_played_history: List[str] = []
        self.session_artists: List[str] = []
        self.preresolve_task: Optional[asyncio.Task] = None
        self._play_timing: Optional[Dict[str, Any]] = None
        # Audio Filter Engine state (Condition 2 & Condition 3)
        self.active_filter_id: str = "off"
        self.active_filter_params: Dict[str, Any] = {}
        self.active_speed: float = 1.0
        self.filter_loaded: bool = False

    @property
    def size(self) -> int:
        return len(self.tracks)

    def get_effective_speed(self) -> float:
        cur = self.current_track
        if cur and (getattr(cur, "is_radio", False) or getattr(cur, "is_live", False)):
            return 1.0
        return max(0.5, min(2.0, float(getattr(self, "active_speed", 1.0) or 1.0)))

    def get_playback_time_exact(self, is_playing: Optional[bool] = None, is_paused: Optional[bool] = None) -> float:
        """Returns sub-second track timeline position scaled by active filter playback speed."""
        if not self.current_track:
            return 0.0
        speed = self.get_effective_speed()
        active_src = getattr(self, "active_audio_source", None)
        if active_src is not None and hasattr(active_src, "elapsed_audio_seconds"):
            if not getattr(active_src, "audio_started", False) and self.seek_offset <= 0.0:
                return 0.0
            src_speed = getattr(active_src, "effective_speed", None)
            if src_speed is not None and not (getattr(self.current_track, "is_radio", False) or getattr(self.current_track, "is_live", False)):
                speed = max(0.5, min(2.0, float(src_speed)))
            pos = float(self.seek_offset or 0.0) + (float(active_src.elapsed_audio_seconds) * speed)
            return max(0.0, pos)
        if self.start_time == 0.0:
            return max(0.0, float(self.seek_offset or 0.0))
        paused = (self.paused_at is not None) if is_paused is None else (bool(is_paused) and self.paused_at is not None)
        if paused:
            active = self.paused_at - self.start_time - self.total_paused_duration
        else:
            active = time.time() - self.start_time - self.total_paused_duration
        return max(0.0, float(self.seek_offset or 0.0) + (float(active) * speed))

    def get_playback_time(self) -> int:
        return max(0, int(self.get_playback_time_exact()))

    def get_progress_bar(self, width: int = 16) -> str:
        current_sec = self.get_playback_time()
        total_sec = self.current_track.duration if self.current_track else 0
        if not total_sec or self.current_track.is_live:
            return f"{format_duration(current_sec)} ━━━━━━━━🔘━━━━━━━━ LIVE"
        progress = min(1.0, max(0.0, current_sec / total_sec))
        knob_pos = int(progress * width)
        line = ""
        for i in range(width):
            if i == knob_pos:
                line += "🔘"
            else:
                line += "━"
        return f"{format_duration(current_sec)} {line} {format_duration(total_sec)}"

    def cancel_inactivity(self):
        if self.inactivity_task and not self.inactivity_task.done():
            self.inactivity_task.cancel()
        self.inactivity_task = None


class SafePCMLimiterTransformer(discord.AudioSource):
    """
    Post-gain volume + lookahead-envelope & soft-knee peak limiter (Condition 2).
    Runs strictly AFTER FFmpeg filters and volume gain (up to 200%) so high volume
    never hard-clips at +-32767, while keeping 100% Clean Default bit-transparent
    when volume == 1.0 and peaks are within safe headroom.
    """
    SOFT_KNEE = 28500.0
    CEILING = 32120.0
    KNEE_SPAN = CEILING - SOFT_KNEE  # 3620.0

    def __init__(self, original: discord.AudioSource, volume: float = 1.0):
        self.original = original
        self._volume = max(0.0, min(2.0, float(volume)))
        self._env_gain: float = 1.0
        self.peak_input_sample: int = 0
        self.peak_output_sample: int = 0
        self.hard_clipped_samples: int = 0
        self.limited_frames: int = 0

    @property
    def volume(self) -> float:
        return self._volume

    @volume.setter
    def volume(self, val: float) -> None:
        self._volume = max(0.0, min(2.0, float(val)))

    def is_opus(self) -> bool:
        return False

    def cleanup(self) -> None:
        orig = getattr(self, "original", None)
        if orig is not None:
            try:
                orig.cleanup()
            except Exception:
                pass

    def read(self) -> bytes:
        data = self.original.read()
        if not data:
            return b""
        vol = self._volume
        samples = array.array("h")
        samples.frombytes(data)
        if not samples:
            return data

        hi_raw = max(samples)
        lo_raw = min(samples)
        peak_raw = max(abs(hi_raw), abs(lo_raw))
        if peak_raw > self.peak_input_sample:
            self.peak_input_sample = peak_raw

        # Bit-exact transparent fast path for Clean Default (100% volume & clean headroom)
        if abs(vol - 1.0) < 1e-4 and self._env_gain >= 0.9999 and peak_raw <= int(self.SOFT_KNEE):
            if peak_raw > self.peak_output_sample:
                self.peak_output_sample = peak_raw
            return data

        # Smooth attack/release envelope targeting safe peak ceiling BEFORE sample soft-clip
        raw_scaled_peak = peak_raw * vol
        if raw_scaled_peak > self.CEILING:
            target_env = self.CEILING / raw_scaled_peak
            self._env_gain = min(self._env_gain, target_env)
            self.limited_frames += 1
        else:
            self._env_gain = min(1.0, self._env_gain + 0.14 * (1.0 - self._env_gain))

        scale = vol * self._env_gain
        knee = self.SOFT_KNEE
        span = self.KNEE_SPAN
        ceil = self.CEILING

        if peak_raw * scale <= knee:
            # Linear region below soft-knee: exact sample scaling without saturation curve
            out = array.array("h", (int(round(s * scale)) for s in samples))
        else:
            # Soft-knee asymptotic compression strictly below CEILING (<32120) -> 0 hard-clipped samples
            scaled_list = []
            for s in samples:
                x = s * scale
                ax = abs(x)
                if ax > knee:
                    over = ax - knee
                    ax_limited = knee + span * (over / (over + span))
                    if ax_limited >= ceil:
                        ax_limited = ceil - 1.0
                    x = ax_limited if x >= 0 else -ax_limited
                scaled_list.append(int(round(x)))
            out = array.array("h", scaled_list)

        out_hi = max(abs(min(out)), abs(max(out)))
        if out_hi > self.peak_output_sample:
            self.peak_output_sample = out_hi
        if out_hi >= 32767:
            self.hard_clipped_samples += sum(1 for v in out if abs(v) >= 32767)
        return out.tobytes()


class BufferedAudioSource(discord.AudioSource):
    """
    Buffers audio frames in a dedicated background worker thread.
    Absorbs CPU spikes (such as yt-dlp querying metadata for next songs)
    and network jitter, permanently eliminating audio stutter and distortion.
    Also tracks exact 20ms real PCM frames delivered to Discord so timers & lyrics stay frame-locked.
    """
    def __init__(
        self,
        source: discord.AudioSource,
        buffer_size: int = 150,
        on_first_frame: Optional[Callable[[], None]] = None,
        on_first_buffered: Optional[Callable[[], None]] = None,
        stderr_file: Optional[Any] = None,
    ):
        # 150 frames * 20ms = 3.0 seconds of audio pre-buffering
        self.original = source
        self._buffer: queue.Queue = queue.Queue(maxsize=buffer_size)
        self._stopped = threading.Event()
        self._first_data_event = threading.Event()
        self._finished = False
        self._on_first_frame = on_first_frame
        self._on_first_buffered = on_first_buffered
        self._stderr_file = stderr_file
        self._timing: Optional[Dict[str, Any]] = None
        self.effective_speed: float = 1.0
        self.filter_id: str = "off"
        self._created_at: float = time.perf_counter()
        self._first_read_logged: bool = False
        self.first_buffer_ms: Optional[float] = None
        self.first_audio_ms: Optional[float] = None
        self.underruns_before_start: int = 0
        self.frames_decoded: int = 0
        self.real_frames_read: int = 0
        self.audio_started: bool = False
        self.is_http_403: bool = False
        self.failed_early: bool = False
        self.stderr_summary: str = ""
        self._current_error: Optional[Exception] = None

        self._thread = threading.Thread(target=self._fill_buffer, daemon=True)
        self._thread.start()
        self._underrun_count = 0

    def _inspect_stderr_on_early_exit(self):
        """Safely reads sanitized FFmpeg stderr tail if stream ended before meaningful audio."""
        if self._stopped.is_set():
            return
        if self.frames_decoded < 15:
            err_txt = ""
            if self._stderr_file is not None:
                # Give FFmpeg up to 80ms to flush stderr and exit cleanly
                for _ in range(4):
                    try:
                        self._stderr_file.flush()
                        self._stderr_file.seek(0)
                        raw = self._stderr_file.read(4096)
                        if isinstance(raw, bytes):
                            err_txt = raw.decode("utf-8", errors="ignore")
                        elif isinstance(raw, str):
                            err_txt = raw
                        if err_txt.strip():
                            break
                    except Exception:
                        break
                    time.sleep(0.02)
            orig_err = getattr(self.original, "_current_error", None)
            if not orig_err and hasattr(self.original, "original"):
                orig_err = getattr(self.original.original, "_current_error", None)
            if orig_err:
                err_txt = f"{err_txt}\n{orig_err}".strip()

            clean_err = sanitize_log_text(err_txt)
            self.stderr_summary = clean_err[:500]
            low = clean_err.lower()
            if (
                "403 forbidden" in low
                or "http error 403" in low
                or "returned 403" in low
                or "410 gone" in low
                or "http error 410" in low
            ):
                self.is_http_403 = True
                self.failed_early = True
            elif self.frames_decoded == 0 or "error opening input" in low or "server returned 4" in low:
                self.failed_early = True

    @property
    def elapsed_audio_seconds(self) -> float:
        return self.real_frames_read * 0.02

    @property
    def volume(self) -> float:
        return getattr(self.original, "volume", 1.0)

    @volume.setter
    def volume(self, val: float):
        if hasattr(self.original, "volume"):
            self.original.volume = val

    def wait_until_ready(self, timeout: float = 0.45) -> bool:
        """Waits briefly for the first decoded PCM frame or early FFmpeg exit (e.g. HTTP 403)."""
        self._first_data_event.wait(timeout=max(0.0, float(timeout)))
        if self._stopped.is_set():
            return False
        if self.is_http_403 or self.failed_early:
            return False
        if self._finished and self.frames_decoded == 0:
            return False
        return True

    def _fill_buffer(self):
        try:
            while not self._stopped.is_set():
                try:
                    data = self.original.read()
                    if not data:
                        self._inspect_stderr_on_early_exit()
                        break
                    self.frames_decoded += 1
                    first_frame_ready = False
                    if not self._first_read_logged:
                        self._first_read_logged = True
                        first_frame_ready = True
                        self.first_buffer_ms = (time.perf_counter() - self._created_at) * 1000.0
                        if self._timing is not None:
                            self._timing["buffering_first_pcm_ms"] = round(self.first_buffer_ms, 1)
                        if self._on_first_buffered:
                            cb_buf = self._on_first_buffered
                            self._on_first_buffered = None
                            try:
                                cb_buf()
                            except Exception:
                                pass
                    while not self._stopped.is_set():
                        try:
                            self._buffer.put(data, timeout=0.1)
                            if first_frame_ready:
                                self._first_data_event.set()
                            break
                        except queue.Full:
                            continue
                except Exception as e:
                    log.debug(f"[BufferedAudioSource] Reader exit: {sanitize_log_text(str(e))}")
                    self._inspect_stderr_on_early_exit()
                    break
        finally:
            self._finished = True
            self._first_data_event.set()

    def read(self) -> bytes:
        if self._stopped.is_set():
            return b""
        try:
            data = self._buffer.get_nowait()
            self._underrun_count = 0
            self.real_frames_read += 1
            if not self.audio_started:
                self.audio_started = True
                self.first_audio_ms = (time.perf_counter() - self._created_at) * 1000.0
                if self._on_first_frame:
                    cb = self._on_first_frame
                    self._on_first_frame = None
                    try:
                        cb()
                    except Exception:
                        pass
            return data
        except queue.Empty:
            if self._finished:
                return b""
            self._underrun_count += 1
            if not self.audio_started:
                self.underruns_before_start += 1
            # If thread has finished or 50 frames (1s) of silence while thread exited, return EOF
            if self._underrun_count > 50 and not self._thread.is_alive():
                self._finished = True
                return b""
            # Buffer underrun safeguard: output 20ms of silence (3840 bytes) without advancing audio clock
            return b"\x00" * 3840

    def cleanup(self):
        stopped = getattr(self, "_stopped", None)
        if stopped is not None:
            stopped.set()
        self._finished = True
        fde = getattr(self, "_first_data_event", None)
        if fde is not None:
            fde.set()
        orig = getattr(self, "original", None)
        if orig is not None:
            try:
                orig.cleanup()
            except Exception:
                pass
        stderr_f = getattr(self, "_stderr_file", None)
        if stderr_f is not None:
            try:
                stderr_f.close()
            except Exception:
                pass
            self._stderr_file = None
        buf = getattr(self, "_buffer", None)
        while buf is not None and not buf.empty():
            try:
                buf.get_nowait()
            except queue.Empty:
                break


class MusicService:
    _instance: Optional['MusicService'] = None

    SEARCH_CACHE_TTL = 900.0       # 15 minutes
    SPOTIFY_CACHE_TTL = 300.0      # 5 minutes
    AUTOCOMPLETE_CACHE_TTL = 300.0 # 5 minutes
    MAX_CACHE_ENTRIES = 250

    def __init__(self):
        self.queues: Dict[int, GuildMusicQueue] = {}
        self.ydl_opts = {
            'format': 'bestaudio[acodec=opus]/bestaudio/best/ba/b',
            'noplaylist': True,
            'quiet': True,
            'no_warnings': True,
            'default_search': 'ytsearch',
            'extract_flat': False,
            'source_address': '0.0.0.0',
            'skip_download': True,
            'socket_timeout': 5,
            'retries': 2,
            'extractor_retries': 1,
            'js_runtimes': {'node': {}},
        }
        self._stream_primary_opts = {
            'format': 'bestaudio[acodec=opus]/bestaudio/best',
            'noplaylist': True,
            'quiet': True,
            'no_warnings': True,
            'extract_flat': False,
            'source_address': '0.0.0.0',
            'skip_download': True,
            'socket_timeout': 5,
            'retries': 1,
            'extractor_retries': 1,
            'extractor_args': {'youtube': {'player_client': ['visionos']}},
            'js_runtimes': {'node': {}},
        }
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=4, thread_name_prefix="syncink_ytdlp"
        )
        self._thread_local = threading.local()
        self._search_cache: Dict[str, Tuple[float, List[Dict[str, Any]]]] = {}
        self._stream_cache: Dict[str, Dict[str, Any]] = {}
        self._spotify_cache: Dict[str, Tuple[float, Tuple[Optional[str], List[Any], Dict[str, Any]]]] = {}
        self._autocomplete_cache: Dict[str, Tuple[float, List[Tuple[str, str]]]] = {}
        self._http_session: Optional[aiohttp.ClientSession] = None
        self._http_session_loop: Optional[asyncio.AbstractEventLoop] = None

    def _get_ydl(self, profile_key: str, opts: Dict[str, Any]):
        """Returns a per-thread cached YoutubeDL instance to avoid repeated plugin/player init."""
        ydl_map = getattr(self._thread_local, "ydl_map", None)
        if ydl_map is None:
            ydl_map = {}
            self._thread_local.ydl_map = ydl_map
        inst = ydl_map.get(profile_key)
        if inst is None:
            inst = yt_dlp.YoutubeDL(dict(opts))
            ydl_map[profile_key] = inst
        return inst

    async def _get_http_session(self) -> aiohttp.ClientSession:
        loop = asyncio.get_running_loop()
        if (
            self._http_session is None
            or self._http_session.closed
            or self._http_session_loop is not loop
        ):
            self._http_session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=3.0, connect=1.2),
                headers={"User-Agent": "SyncInkRadio/3.5 (+https://syncink.site)"},
            )
            self._http_session_loop = loop
        return self._http_session

    @staticmethod
    def _trim_cache(cache_dict: Dict[Any, Any], max_items: int):
        if len(cache_dict) <= max_items:
            return
        # Drop oldest quarter based on cached timestamp
        def _ts(item):
            v = item[1]
            if isinstance(v, tuple):
                return float(v[0])
            if isinstance(v, dict):
                return float(v.get("resolved_at", 0.0))
            return 0.0
        oldest = sorted(cache_dict.items(), key=_ts)[: max(1, len(cache_dict) // 4)]
        for k, _ in oldest:
            cache_dict.pop(k, None)

    @staticmethod
    def _stream_cache_key(track: Track) -> str:
        if track.platform == "spotify" or "open.spotify.com" in (track.url or ""):
            if track.url and "open.spotify.com" in track.url:
                return f"sp::{track.url.strip()}"
            return f"sp::{track.title.strip().lower()}::{(track.author or '').strip().lower()}"
        return (track.url or track.title or "").strip()

    def invalidate_stream_cache(self, track: Track) -> None:
        key = self._stream_cache_key(track)
        self._stream_cache.pop(key, None)
        if track.url:
            self._stream_cache.pop(track.url.strip(), None)
        track.stream_url = ""
        track._stream_resolved_at = 0.0
        track._stream_expires_at = 0.0

    def clear_user_history_from_queues(self, user_id: int) -> int:
        """Removes queue.history entries requested by `user_id` across active guild queues."""
        if not user_id:
            return 0
        uid = int(user_id)
        removed = 0
        for q in list(self.queues.values()):
            if getattr(q, "history", None):
                before = len(q.history)
                q.history = [
                    t for t in q.history
                    if getattr(getattr(t, "requested_by", None), "id", None) != uid
                ]
                removed += max(0, before - len(q.history))
        return removed

    def purge_user_references(self, user_id: int) -> int:
        """Detaches all in-memory track/queue requester references for `user_id` without killing playback."""
        if not user_id:
            return 0
        uid = int(user_id)
        touched = 0
        for q in list(self.queues.values()):
            for trk in ([q.current_track] + list(getattr(q, "tracks", []) or []) + [getattr(q, "prefetched_autoplay_track", None)]):
                if trk is not None and getattr(getattr(trk, "requested_by", None), "id", None) == uid:
                    trk.requested_by = None
                    touched += 1
            if getattr(q, "history", None):
                before = len(q.history)
                q.history = [
                    t for t in q.history
                    if getattr(getattr(t, "requested_by", None), "id", None) != uid
                ]
                touched += max(0, before - len(q.history))
            for meta_attr in ("last_autoplay_meta", "prefetched_autoplay_meta"):
                meta = getattr(q, meta_attr, None)
                if isinstance(meta, dict):
                    if meta.get("user_id") == uid or meta.get("listener_id") == uid:
                        setattr(q, meta_attr, None)
                        touched += 1
        return touched

    def update_cached_track_artwork(self, track: Track, artwork_url: str) -> None:
        """Updates cached stream and search templates with a resolved official square cover URL."""
        if not artwork_url or not isinstance(artwork_url, str):
            return
        track.thumbnail = artwork_url
        key = self._stream_cache_key(track)
        if key in self._stream_cache:
            self._stream_cache[key]["thumbnail"] = artwork_url
        if track.url and track.url.strip() in self._stream_cache:
            self._stream_cache[track.url.strip()]["thumbnail"] = artwork_url
        # Heal cached search entries so repeat /play and queued items immediately show official artwork
        for _, entries in list(self._search_cache.values()):
            for tpl in entries:
                if tpl.get("url") == track.url:
                    tpl["thumbnail"] = artwork_url

    def _get_valid_cached_stream(self, track: Track) -> Optional[Dict[str, Any]]:
        now = time.time()
        key = self._stream_cache_key(track)
        entry = self._stream_cache.get(key)
        if not entry:
            return None
        if now >= float(entry.get("expires_at", 0.0)):
            self._stream_cache.pop(key, None)
            return None
        return entry

    def _store_cached_stream(self, track: Track, info: Dict[str, Any]) -> None:
        s_url = info.get("url")
        if not s_url or not str(s_url).startswith("http"):
            return
        now = time.time()
        expires_at = extract_url_expiry(s_url)
        ua = sanitize_user_agent(info.get("http_headers"))
        acodec = str(info.get("acodec") or "")
        track.stream_url = s_url
        track._stream_resolved_at = now
        track._stream_expires_at = expires_at
        track.stream_user_agent = ua
        track.stream_codec = acodec or None
        track.is_live = bool(info.get("is_live", track.is_live))

        if not track.is_radio and not track.is_live:
            key = self._stream_cache_key(track)
            self._stream_cache[key] = {
                "stream_url": s_url,
                "expires_at": expires_at,
                "resolved_at": now,
                "user_agent": ua,
                "format_id": info.get("format_id"),
                "acodec": acodec,
                "abr": info.get("abr"),
                "asr": info.get("asr"),
                "is_live": track.is_live,
                "thumbnail": track.thumbnail,
            }
            self._trim_cache(self._stream_cache, self.MAX_CACHE_ENTRIES)

    async def autocomplete_queries(self, current: str) -> List[Tuple[str, str]]:
        """Fast (<1s) autocomplete suggestions for /play with 5-minute TTL cache."""
        q = (current or "").strip()
        if not q:
            return [
                ("Kesariya — Arijit Singh", "Kesariya Arijit Singh"),
                ("Tum Mile — Neeraj Shridhar", "Tum Mile Neeraj Shridhar"),
                ("Blinding Lights — The Weeknd", "Blinding Lights The Weeknd"),
                ("Apna Bana Le — Arijit Singh", "Apna Bana Le Arijit Singh"),
                ("Starboy — The Weeknd", "Starboy The Weeknd"),
            ]

        if q.startswith(("http://", "https://", "spotify:")):
            lbl = f"Play link: {q}"[:100]
            return [(lbl, q[:100])]

        if len(q) < 2:
            # Check in-memory search cache prefixes cleanly without network delay
            q_low = q.lower()
            quick: List[Tuple[str, str]] = []
            for _, (_, items) in list(self._search_cache.items()):
                for it in items:
                    label = f"{it['clean_title']} — {it['author']}" if it.get("author") else it["clean_title"]
                    if q_low in label.lower():
                        val = f"{it['clean_title']} {it['author']}".strip()[:100]
                        if all(existing[1].lower() != val.lower() for existing in quick):
                            quick.append((label[:100], val))
                            if len(quick) >= 10:
                                return quick
            return quick

        cache_key = q.lower()
        cached = self._autocomplete_cache.get(cache_key)
        now = time.time()
        if cached and (now - cached[0]) < self.AUTOCOMPLETE_CACHE_TTL:
            return cached[1]

        results: List[Tuple[str, str]] = []
        seen_vals = set()
        try:
            session = await self._get_http_session()
            itunes_url = f"https://itunes.apple.com/search?term={urllib.parse.quote(q)}&entity=song&limit=10"
            async with session.get(itunes_url, timeout=aiohttp.ClientTimeout(total=1.1, connect=0.6)) as resp:
                if resp.status == 200:
                    data = await resp.json(content_type=None)
                    for item in data.get("results") or []:
                        t_name = str(item.get("trackName") or "").strip()
                        a_name = str(item.get("artistName") or "").strip()
                        if not t_name:
                            continue
                        val = f"{t_name} {a_name}".strip()[:100]
                        v_low = val.lower()
                        if v_low in seen_vals:
                            continue
                        seen_vals.add(v_low)
                        label = f"{t_name} — {a_name}"[:100] if a_name else t_name[:100]
                        results.append((label, val))
                        if len(results) >= 15:
                            break
        except Exception as err:
            log.debug(f"[/play Autocomplete] Lookup skipped: {type(err).__name__}")

        if results:
            self._autocomplete_cache[cache_key] = (now, results)
            self._trim_cache(self._autocomplete_cache, self.MAX_CACHE_ENTRIES)
        return results

    def schedule_pre_resolve(self, queue: GuildMusicQueue, delay: float = 0.8) -> None:
        """Asynchronously pre-resolves stream URL & official artwork for upcoming queued tracks."""
        if not queue or not queue.tracks:
            return
        next_track = queue.tracks[0]
        is_radio = bool(getattr(next_track, "is_radio", False) or getattr(next_track, "platform", "") == "radio")
        is_live = bool(getattr(next_track, "is_live", False))

        has_valid_stream = bool(
            self._get_valid_cached_stream(next_track)
            or (
                getattr(next_track, "stream_url", "").startswith("http")
                and time.time() < getattr(next_track, "_stream_expires_at", 0.0)
            )
        )
        needs_stream = (not is_radio) and (not has_valid_stream)

        needs_art = False
        if not is_radio and not is_live:
            try:
                from services.artwork_service import is_fallback_artwork, is_unofficial_video_artwork
                needs_art = is_fallback_artwork(next_track.thumbnail) or is_unofficial_video_artwork(next_track.thumbnail)
            except Exception:
                needs_art = not bool(getattr(next_track, "thumbnail", None))

        if not needs_stream and not needs_art:
            return

        existing = getattr(queue, "preresolve_task", None)
        if existing and not existing.done():
            return

        target_url = next_track.url

        async def _worker():
            try:
                if delay > 0:
                    await asyncio.sleep(delay)
                if not queue.tracks or queue.tracks[0].url != target_url:
                    return
                trk = queue.tracks[0]
                t_pre = time.perf_counter()
                if needs_stream:
                    await self.refresh_stream_url(trk)
                if not trk.is_live and not trk.is_radio:
                    try:
                        from services.artwork_service import ArtworkService, is_fallback_artwork, is_unofficial_video_artwork
                        if is_fallback_artwork(trk.thumbnail) or is_unofficial_video_artwork(trk.thumbnail):
                            official = await ArtworkService.resolve_official_artwork(
                                trk.clean_title or trk.title,
                                trk.author or "",
                                trk.url or "",
                                existing_thumb=None,
                                platform=trk.platform or "youtube",
                            )
                            if official and not is_fallback_artwork(official) and not is_unofficial_video_artwork(official):
                                self.update_cached_track_artwork(trk, official)
                    except Exception:
                        pass
                log.info(
                    f"[PreResolve] Next track warmed in {(time.perf_counter() - t_pre) * 1000.0:.1f}ms: "
                    f"{trk.clean_title!r}"
                )
            except asyncio.CancelledError:
                pass
            except Exception as pre_err:
                log.debug(f"[PreResolve] Skipped for next track: {sanitize_log_text(str(pre_err))}")

        try:
            loop = asyncio.get_running_loop()
            queue.preresolve_task = loop.create_task(_worker())
        except RuntimeError:
            pass

    @classmethod
    def get_instance(cls) -> 'MusicService':
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def get_queue(self, guild_id: int) -> GuildMusicQueue:
        if guild_id not in self.queues:
            self.queues[guild_id] = GuildMusicQueue(guild_id)
        return self.queues[guild_id]

    def remove_queue(self, guild_id: int):
        if guild_id in self.queues:
            q = self.queues[guild_id]
            q.cancel_inactivity()
            for task_attr in ("preresolve_task", "prefetch_task"):
                t = getattr(q, task_attr, None)
                if t and not t.done():
                    t.cancel()
            q.tracks.clear()
            q.current_track = None
            del self.queues[guild_id]

    async def resolve_spotify(self, url: str) -> Optional[dict]:
        """Resolves Spotify track title via public Spotify oEmbed API."""
        try:
            oembed_url = f"https://open.spotify.com/oembed?url={url}"
            session = await self._get_http_session()
            async with session.get(oembed_url, timeout=aiohttp.ClientTimeout(total=4)) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    title = data.get("title", "")
                    thumbnail = data.get("thumbnail_url")
                    return {"search_query": title, "thumbnail": thumbnail}
        except Exception as e:
            log.warning(f"Spotify oEmbed resolve error: {sanitize_log_text(str(e))}")
        return None

    @staticmethod
    def _score_official_candidate(
        entry: Dict[str, Any],
        query: str,
        expected_duration: Optional[int] = None,
    ) -> float:
        """Scores YouTube search candidates so official studio audio/Topic tracks beat trailers & compilations."""
        title = str(entry.get("title") or "").strip()
        channel = str(entry.get("channel") or entry.get("uploader") or "").strip()
        if not title:
            return -9999.0

        title_low = title.lower()
        channel_low = channel.lower()
        q_low = (query or "").lower()

        url_low = str(entry.get("webpage_url") or entry.get("url") or "").lower()
        if "/shorts/" in url_low:
            return -9999.0

        banned_terms = (
            "jukebox", "nonstop", "non-stop", "mashup", "slowed", "reverb",
            "nightcore", "8d audio", "bass boosted", "karaoke", "reaction",
            "whatsapp status", "status video", "full movie", "trailer", "teaser",
            "vlog", "episode", "podcast", "interview", "gameplay", "compilation",
            "1 hour", "8 hours", "#shorts", "shorts", "reels", "ringtone",
        )
        for bad in banned_terms:
            if bad in title_low and bad not in q_low:
                return -9999.0

        dur = entry.get("duration")
        if isinstance(dur, (int, float)) and dur > 0:
            if dur < 25:
                return -9999.0
            if dur > 900 and (not expected_duration or expected_duration < 600):
                return -9999.0

        score = 0.0
        if channel_low.endswith(" - topic") or channel_low == "topic":
            score += 75.0
        if any(lbl in channel_low for lbl in (
            "vevo", "sony music", "t-series", "zee music", "yrf", "tips",
            "universal music", "warner music", "atlantic records", "saregama", "official"
        )):
            score += 30.0
        if "official audio" in title_low:
            score += 30.0
        elif "audio" in title_low and "lyrical" not in title_low:
            score += 14.0
        if ("audio lyrical" in title_low or "lyric video" in title_low) and "lyrical" not in q_low and "lyric" not in q_low:
            score -= 6.0
        if ("official video" in title_low or "music video" in title_low or "4k video" in title_low) and "audio" not in title_low:
            score -= 8.0
        for soft_bad in ("cover", "remix", "unplugged", "lofi flip", "live performance"):
            if soft_bad in title_low and soft_bad not in q_low:
                score -= 45.0

        if expected_duration and expected_duration > 20 and isinstance(dur, (int, float)) and dur > 20:
            diff = abs(float(dur) - float(expected_duration))
            if diff <= 3.0:
                score += 80.0
            elif diff <= 7.0:
                score += 55.0
            elif diff <= 15.0:
                score += 20.0
            elif diff > 25.0:
                score -= 85.0

        q_tokens = [tok for tok in re.findall(r"\w+", q_low) if len(tok) >= 2]
        haystack = f"{title_low} {channel_low}"
        for tok in q_tokens:
            if tok in haystack:
                score += 6.0
        return score

    async def search_and_extract(
        self,
        query: str,
        requester: discord.Member,
        platform: str = "auto",
        limit: int = 1,
        prefer_official: Optional[bool] = None,
        expected_duration: Optional[int] = None,
        expected_title: Optional[str] = None,
        expected_artist: Optional[str] = None,
        expected_artwork: Optional[str] = None,
        defer_artwork: bool = False,
        timing: Optional[Dict[str, Any]] = None,
    ) -> List[Track]:
        """Extracts playable Tracks using cached yt-dlp/Spotify extraction, official scoring, and smart TTL caches."""
        from services.artwork_service import ArtworkService, is_fallback_artwork, is_unofficial_video_artwork

        t_search_start = time.perf_counter()
        timing = timing if timing is not None else {}

        query = query.strip()
        if "/shorts/" in query.lower():
            return []

        detected_platform = platform.lower()
        forced_thumbnail = (
            expected_artwork
            if (expected_artwork and not is_fallback_artwork(expected_artwork) and not is_unofficial_video_artwork(expected_artwork))
            else None
        )

        # Check query search cache before hitting external extractors (except playlists or explicit bypasses)
        is_text_or_url = not query.lower().startswith("radio:")
        is_url_q = query.startswith(("http://", "https://"))
        is_music_text_q = (not is_url_q) and is_text_or_url and detected_platform not in ("soundcloud", "radio")
        eff_prefer_official = prefer_official if prefer_official is not None else is_music_text_q
        search_cache_key = f"{query.lower()}::{detected_platform}::{limit}::{eff_prefer_official}::{expected_duration or 0}"

        if is_text_or_url:
            sc_hit = self._search_cache.get(search_cache_key)
            if sc_hit and (time.time() - sc_hit[0]) < self.SEARCH_CACHE_TTL:
                cached_tracks: List[Track] = []
                for tpl in sc_hit[1]:
                    t_obj = Track(
                        title=expected_title or tpl["title"],
                        clean_title=(clean_title(expected_title) or expected_title) if expected_title else tpl["clean_title"],
                        author=expected_artist or tpl["author"],
                        duration=tpl["duration"],
                        url=tpl["url"],
                        stream_url="",
                        thumbnail=forced_thumbnail or tpl["thumbnail"],
                        platform=tpl["platform"],
                        requested_by=requester,
                        is_live=tpl["is_live"],
                        is_radio=tpl["is_radio"],
                    )
                    # Attach still-valid unexpired CDN stream URL from _stream_cache if present
                    valid_st = self._get_valid_cached_stream(t_obj)
                    if valid_st:
                        t_obj.stream_url = valid_st["stream_url"]
                        t_obj._stream_resolved_at = valid_st["resolved_at"]
                        t_obj._stream_expires_at = valid_st["expires_at"]
                        t_obj.stream_user_agent = valid_st.get("user_agent")
                        t_obj.stream_codec = valid_st.get("acodec") or None
                        if is_fallback_artwork(t_obj.thumbnail) or is_unofficial_video_artwork(t_obj.thumbnail):
                            st_thumb = valid_st.get("thumbnail")
                            if st_thumb and not is_fallback_artwork(st_thumb) and not is_unofficial_video_artwork(st_thumb):
                                t_obj.thumbnail = st_thumb
                    if (is_fallback_artwork(t_obj.thumbnail) or is_unofficial_video_artwork(t_obj.thumbnail)) and not t_obj.is_live and not t_obj.is_radio:
                        hit_art, art_url = ArtworkService.get_cached(t_obj.clean_title or t_obj.title, t_obj.author or "")
                        if hit_art and art_url and not is_fallback_artwork(art_url) and not is_unofficial_video_artwork(art_url):
                            t_obj.thumbnail = art_url
                            tpl["thumbnail"] = art_url
                    cached_tracks.append(t_obj)

                if cached_tracks:
                    hit_ms = round((time.perf_counter() - t_search_start) * 1000.0, 2)
                    timing["search_total_ms"] = hit_ms
                    timing["search_cache_hit"] = True
                    timing["metadata_total_ms"] = 0.0
                    timing["artwork_lookup_ms"] = 0.0
                    timing["stream_resolved_in_search"] = bool(cached_tracks[0]._stream_expires_at > time.time())
                    log.info(
                        f"[PlayTiming] step=search cache=HIT query={query!r} elapsed={hit_ms}ms "
                        f"stream_cached={timing['stream_resolved_in_search']} tracks={len(cached_tracks)}"
                    )
                    return cached_tracks

        # Check for Spotify links / URIs
        from services.spotify import SpotifyResolver
        if SpotifyResolver.is_spotify_url_or_uri(query):
            detected_platform = "spotify"
            t_sp = time.perf_counter()
            sp_key = f"{query}::{100}"
            sp_hit = self._spotify_cache.get(sp_key)
            try:
                if sp_hit and (time.time() - sp_hit[0]) < self.SPOTIFY_CACHE_TTL:
                    res_type, normalized_tracks, container = sp_hit[1]
                    timing["spotify_cache_hit"] = True
                else:
                    res_type, normalized_tracks, container = await SpotifyResolver.resolve(query, limit=100)
                    if normalized_tracks:
                        self._spotify_cache[sp_key] = (time.time(), (res_type, normalized_tracks, container))
                        self._trim_cache(self._spotify_cache, self.MAX_CACHE_ENTRIES)
                timing["spotify_resolve_ms"] = round((time.perf_counter() - t_sp) * 1000.0, 1)
                if normalized_tracks:
                    tracks: List[Track] = []
                    for nt in normalized_tracks:
                        tracks.append(
                            Track(
                                title=nt.title,
                                clean_title=clean_title(nt.title),
                                author=nt.artist,
                                duration=nt.duration_sec,
                                url=nt.original_url,
                                stream_url="",
                                thumbnail=nt.artwork,
                                platform="spotify",
                                requested_by=requester,
                                is_live=False,
                            )
                        )
                    # If single track, resolve playable stream immediately in one step
                    if len(tracks) == 1:
                        try:
                            await self.refresh_stream_url(tracks[0], timing=timing)
                        except Exception as ex:
                            log.warning(f"[Spotify Extract] Immediate stream resolution for '{tracks[0].title}': {sanitize_log_text(str(ex))}")
                    self._search_cache[search_cache_key] = (
                        time.time(),
                        [
                            {
                                "title": tr.title,
                                "clean_title": tr.clean_title,
                                "author": tr.author,
                                "duration": tr.duration,
                                "url": tr.url,
                                "thumbnail": tr.thumbnail,
                                "platform": tr.platform,
                                "is_live": tr.is_live,
                                "is_radio": tr.is_radio,
                            }
                            for tr in tracks
                        ],
                    )
                    self._trim_cache(self._search_cache, self.MAX_CACHE_ENTRIES)
                    timing["search_total_ms"] = round((time.perf_counter() - t_search_start) * 1000.0, 1)
                    log.info(
                        f"[PlayTiming] step=search platform=spotify resolve={timing['spotify_resolve_ms']}ms "
                        f"stream_url={timing.get('stream_url_ms', 0.0)}ms total={timing['search_total_ms']}ms tracks={len(tracks)}"
                    )
                    return tracks
            except Exception as se:
                timing["spotify_resolve_ms"] = round((time.perf_counter() - t_sp) * 1000.0, 1)
                log.warning(f"[Spotify Extract] Spotify resolve error: {sanitize_log_text(str(se))}. Falling back to oEmbed...")

            # Fallback to public oEmbed if Spotify resolver encountered error
            meta = await self.resolve_spotify(query)
            if meta and meta.get("search_query"):
                query = meta["search_query"]
                forced_thumbnail = meta.get("thumbnail")
        elif "soundcloud.com" in query.lower():
            detected_platform = "soundcloud"
        elif "apple.com" in query.lower():
            detected_platform = "applemusic"
        elif "deezer.com" in query.lower():
            detected_platform = "deezer"
        elif "tidal.com" in query.lower():
            detected_platform = "tidal"
        elif "youtube.com" in query.lower() or "youtu.be" in query.lower():
            detected_platform = "youtube"

        search_query = query
        is_text_music_query = (
            not query.startswith("http://")
            and not query.startswith("https://")
            and not query.lower().startswith("radio:")
            and detected_platform not in ("soundcloud", "radio")
        )
        effective_prefer_official = prefer_official if prefer_official is not None else is_text_music_query
        use_official_scoring = effective_prefer_official and limit == 1 and is_text_music_query
        if not query.startswith("http://") and not query.startswith("https://"):
            if detected_platform == "soundcloud":
                search_query = f"scsearch{limit}:{query}"
            elif use_official_scoring:
                official_term = query if any(k in query.lower() for k in ("official", "audio", "topic")) else f"{query} official audio"
                search_query = f"ytsearch5:{official_term}"
            elif is_text_music_query and limit > 1:
                search_query = f"ytsearch{max(limit, 8)}:{query}"
            else:
                search_query = f"ytsearch{limit}:{query}"

        loop = asyncio.get_running_loop()
        q_low = query.lower()
        is_single_fast = (
            (limit <= 1)
            and (not use_official_scoring)
            and ("list=" not in q_low)
            and ("/playlist" not in q_low)
            and ("/sets/" not in q_low)
        )

        # Select primary ydl profile: direct single YouTube URLs use visionos client (~1.6s), flat searches use default flat
        if is_single_fast:
            primary_key = "stream_visionos" if detected_platform in ("youtube", "auto") else "stream_default"
            primary_opts = self._stream_primary_opts if primary_key == "stream_visionos" else self.ydl_opts
        else:
            primary_key = "search_flat"
            primary_opts = dict(self.ydl_opts)
            primary_opts["extract_flat"] = "in_playlist"

        def _extract(profile_key: str, opts_to_use: Dict[str, Any], target_q: str):
            if yt_dlp is None:
                raise RuntimeError("yt-dlp is not installed. An administrator can run `?fixmusic` or `pip install yt-dlp` to enable audio playback.")
            t_ydl_init = time.perf_counter()
            ydl = self._get_ydl(profile_key, opts_to_use)
            t_ydl_ext = time.perf_counter()
            res = ydl.extract_info(target_q, download=False)
            t_ydl_end = time.perf_counter()
            timing["search_ydl_init_ms"] = round((t_ydl_ext - t_ydl_init) * 1000.0, 1)
            timing["search_ydl_extract_ms"] = round((t_ydl_end - t_ydl_ext) * 1000.0, 1)
            return res

        t_ydl_call = time.perf_counter()
        info = None
        try:
            info = await loop.run_in_executor(self._executor, _extract, primary_key, primary_opts, search_query)
        except Exception as primary_err:
            log.warning(f"[Music Extract] Primary ({primary_key}) failed for '{search_query}': {sanitize_log_text(str(primary_err))}")
            # Fallback to default yt-dlp client without visionos args
            fb_key = "search_default_fb" if is_single_fast else "search_flat"
            fb_opts = dict(self.ydl_opts)
            fb_opts["extract_flat"] = False if is_single_fast else "in_playlist"
            try:
                info = await loop.run_in_executor(self._executor, _extract, fb_key, fb_opts, search_query)
            except Exception as fb_err:
                log.warning(f"[Music Extract] Default fallback failed: {sanitize_log_text(str(fb_err))}")
                if not query.startswith("http://") and not query.startswith("https://") and detected_platform != "soundcloud":
                    log.info(f"[Music Extract] Attempting SoundCloud fallback for: {query}")
                    sc_query = f"scsearch{limit}:{query}"
                    sc_opts = dict(self.ydl_opts)
                    sc_opts["extract_flat"] = "in_playlist"
                    try:
                        info = await loop.run_in_executor(self._executor, _extract, "search_sc_fb", sc_opts, sc_query)
                        detected_platform = "soundcloud"
                    except Exception as sc_err:
                        log.error(f"[Music Extract] SoundCloud fallback also failed: {sanitize_log_text(str(sc_err))}")
                        raise RuntimeError(f"Audio extraction failed: {sanitize_log_text(str(primary_err))}")
                else:
                    raise RuntimeError(f"Audio extraction failed: {sanitize_log_text(str(primary_err))}")

        if not info:
            return []

        timing["search_ydl_total_ms"] = round((time.perf_counter() - t_ydl_call) * 1000.0, 1)
        t_meta_start = time.perf_counter()
        artwork_total_ms = 0.0

        entries = [e for e in (info.get("entries") if "entries" in info else [info]) if e]
        raw_entry_count = len(entries)
        # Never surface YouTube Shorts anywhere in search or playback
        entries = [
            e for e in entries
            if "/shorts/" not in str(e.get("webpage_url") or e.get("url") or "").lower()
        ]
        if use_official_scoring and len(entries) > 1:
            entries.sort(
                key=lambda item: self._score_official_candidate(item, query, expected_duration=expected_duration),
                reverse=True,
            )
            entries = [entries[0]]
        elif is_text_music_query and limit > 1 and entries:
            clean_entries = [
                e for e in entries
                if self._score_official_candidate(e, query, expected_duration=expected_duration) > -1000.0
            ]
            if clean_entries:
                clean_entries.sort(
                    key=lambda item: self._score_official_candidate(item, query, expected_duration=expected_duration),
                    reverse=True,
                )
                entries = clean_entries[:limit]

        tracks: List[Track] = []
        cache_templates: List[Dict[str, Any]] = []

        for entry in entries:
            if not entry:
                continue
            raw_title = entry.get("title") or "Unknown Track"
            raw_uploader = entry.get("uploader") or entry.get("artist") or entry.get("channel") or ""
            c_title, c_artist = clean_track_metadata(raw_title, raw_uploader, entry)
            if expected_title:
                raw_title = expected_title
                c_title = clean_title(expected_title) or expected_title
            artist = expected_artist or c_artist
            duration = entry.get("duration") or expected_duration
            raw_url = entry.get("webpage_url") or entry.get("url") or query
            if entry.get("id") and (not isinstance(raw_url, str) or not raw_url.startswith("http")):
                raw_url = f"https://www.youtube.com/watch?v={entry['id']}"
            webpage_url = raw_url
            if "/shorts/" in str(webpage_url).lower():
                continue
            stream_url = entry.get("url") or webpage_url
            thumb = forced_thumbnail or entry.get("thumbnail")
            if not thumb and entry.get("thumbnails"):
                thumb = entry["thumbnails"][-1].get("url")
            is_live = bool(entry.get("is_live", False))

            if thumb and (is_fallback_artwork(thumb) or is_unofficial_video_artwork(thumb)):
                thumb = None
            if not thumb and not is_live and detected_platform != "radio":
                hit, cached_art = ArtworkService.get_cached(c_title or raw_title, artist)
                if hit:
                    if cached_art and not is_fallback_artwork(cached_art) and not is_unofficial_video_artwork(cached_art):
                        thumb = cached_art
                elif not defer_artwork:
                    t_art = time.perf_counter()
                    try:
                        official = await ArtworkService.resolve_official_artwork(
                            c_title or raw_title,
                            artist,
                            webpage_url,
                            existing_thumb=None,
                            platform=detected_platform,
                        )
                        if official and not is_fallback_artwork(official) and not is_unofficial_video_artwork(official):
                            thumb = official
                    except Exception:
                        pass
                    artwork_total_ms += (time.perf_counter() - t_art) * 1000.0

            if not webpage_url:
                continue

            is_direct_stream = (
                isinstance(stream_url, str)
                and stream_url.startswith("http")
                and stream_url != webpage_url
                and "youtube.com/watch" not in stream_url
                and "youtu.be/" not in stream_url
            )
            now = time.time()
            track = Track(
                title=raw_title,
                clean_title=c_title,
                author=artist,
                duration=duration,
                url=webpage_url,
                stream_url=stream_url,
                thumbnail=thumb,
                platform=detected_platform if detected_platform != "auto" else "youtube",
                requested_by=requester,
                is_live=is_live,
                _stream_resolved_at=now if is_direct_stream else 0.0,
                _stream_expires_at=extract_url_expiry(stream_url) if is_direct_stream else 0.0,
                stream_user_agent=sanitize_user_agent(entry.get("http_headers")) if is_direct_stream else None,
                stream_codec=str(entry.get("acodec") or "") or None if is_direct_stream else None,
            )
            if is_direct_stream:
                self._store_cached_stream(track, entry)
            elif not track.stream_url.startswith("http") or track.stream_url == webpage_url:
                valid_st = self._get_valid_cached_stream(track)
                if valid_st:
                    track.stream_url = valid_st["stream_url"]
                    track._stream_resolved_at = valid_st["resolved_at"]
                    track._stream_expires_at = valid_st["expires_at"]
                    track.stream_user_agent = valid_st.get("user_agent")
                    track.stream_codec = valid_st.get("acodec") or None
            tracks.append(track)
            cache_templates.append({
                "title": track.title,
                "clean_title": track.clean_title,
                "author": track.author,
                "duration": track.duration,
                "url": track.url,
                "thumbnail": track.thumbnail,
                "platform": track.platform,
                "is_live": track.is_live,
                "is_radio": track.is_radio,
            })

        if cache_templates and is_text_or_url:
            self._search_cache[search_cache_key] = (time.time(), cache_templates)
            self._trim_cache(self._search_cache, self.MAX_CACHE_ENTRIES)

        timing["metadata_total_ms"] = round((time.perf_counter() - t_meta_start) * 1000.0, 1)
        timing["artwork_lookup_ms"] = round(artwork_total_ms, 1)
        timing["metadata_clean_ms"] = round(max(0.0, timing["metadata_total_ms"] - artwork_total_ms), 1)
        timing["search_total_ms"] = round((time.perf_counter() - t_search_start) * 1000.0, 1)
        timing["extract_flat_mode"] = str(primary_opts.get("extract_flat"))
        timing["stream_resolved_in_search"] = bool(tracks and tracks[0]._stream_expires_at > time.time())
        log.info(
            f"[PlayTiming] step=search query={search_query!r} profile={primary_key} extract_flat={primary_opts.get('extract_flat')} "
            f"entries={raw_entry_count} ydl_init={timing.get('search_ydl_init_ms', 0.0)}ms "
            f"ydl_extract={timing.get('search_ydl_extract_ms', 0.0)}ms total={timing['search_ydl_total_ms']}ms"
        )
        log.info(
            f"[PlayTiming] step=metadata clean_score={timing['metadata_clean_ms']}ms "
            f"artwork={timing['artwork_lookup_ms']}ms deferred={defer_artwork} total={timing['metadata_total_ms']}ms "
            f"stream_resolved={timing['stream_resolved_in_search']}"
        )

        return tracks

    async def refresh_stream_url(
        self,
        track: Track,
        force_refresh: bool = False,
        timing: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Resolve a fresh media URL with pre-expiry checks (Condition 5) and clean header forwarding."""
        timing = timing if timing is not None else {}
        t_ref_start = time.perf_counter()

        if track.platform == "radio" or track.is_radio:
            timing["stream_url_ms"] = 0.0
            timing["stream_url_source"] = "radio_direct"
            return track.stream_url

        if force_refresh:
            self.invalidate_stream_cache(track)

        # 1. Check in-track cached stream URL with strict expiry boundary
        now = time.time()
        s_url = getattr(track, "stream_url", "") or ""
        if (
            not force_refresh
            and s_url.startswith("http")
            and s_url != track.url
            and "youtube.com/watch" not in s_url
            and "youtu.be/" not in s_url
        ):
            resolved_at = float(getattr(track, "_stream_resolved_at", 0.0) or 0.0)
            explicit_exp = float(getattr(track, "_stream_expires_at", 0.0) or 0.0)
            if explicit_exp > 0.0:
                effective_exp = explicit_exp
            elif resolved_at > 0.0:
                effective_exp = extract_url_expiry(s_url) if ("expire=" in s_url or "/expire/" in s_url) else (resolved_at + 120.0)
            else:
                effective_exp = 0.0

            if now < effective_exp:
                timing["stream_url_ms"] = round((time.perf_counter() - t_ref_start) * 1000.0, 2)
                timing["stream_url_source"] = "cached_in_track"
                log.info(f"[PlayTiming] step=stream_url elapsed={timing['stream_url_ms']}ms source=cached_in_track track={track.clean_title!r}")
                return s_url

        # 2. Check global _stream_cache before launching yt-dlp
        if not force_refresh:
            cached = self._get_valid_cached_stream(track)
            if cached:
                track.stream_url = cached["stream_url"]
                track._stream_resolved_at = cached["resolved_at"]
                track._stream_expires_at = cached["expires_at"]
                track.stream_user_agent = cached.get("user_agent")
                track.stream_codec = cached.get("acodec") or None
                timing["stream_url_ms"] = round((time.perf_counter() - t_ref_start) * 1000.0, 2)
                timing["stream_url_source"] = "stream_cache_hit"
                timing["stream_format_id"] = cached.get("format_id")
                timing["stream_acodec"] = cached.get("acodec")
                timing["stream_abr"] = cached.get("abr")
                log.info(
                    f"[PlayTiming] step=stream_url elapsed={timing['stream_url_ms']}ms "
                    f"source=stream_cache_hit fmt={cached.get('format_id')} track={track.clean_title!r}"
                )
                return track.stream_url

        if yt_dlp is None:
            raise RuntimeError("yt-dlp is not installed; run ?fixmusic to repair music dependencies.")

        loop = asyncio.get_running_loop()

        def _do_extract(profile_key: str, extract_opts: Dict[str, Any], target_url: str):
            t_i = time.perf_counter()
            ydl = self._get_ydl(profile_key, extract_opts)
            t_e = time.perf_counter()
            res = ydl.extract_info(target_url, download=False)
            timing["stream_ydl_init_ms"] = round((t_e - t_i) * 1000.0, 1)
            timing["stream_ydl_extract_ms"] = round((time.perf_counter() - t_e) * 1000.0, 1)
            if res and res.get("entries"):
                res = next((entry for entry in res["entries"] if entry), None)
            return res

        # Spotify tracks: fast ytsearch1 with visionos client (~2-3s) -> default fallback -> SC fallback
        if track.platform == "spotify" or "open.spotify.com" in track.url:
            match_query = f"ytsearch1:{track.title} {track.author or ''}".strip()
            info = None
            try:
                info = await loop.run_in_executor(
                    self._executor, _do_extract, "stream_visionos", self._stream_primary_opts, match_query
                )
            except Exception as e:
                log.warning(f"[Refresh Stream] Spotify visionos match failed for '{track.title}': {sanitize_log_text(str(e))}")
                try:
                    info = await loop.run_in_executor(
                        self._executor, _do_extract, "stream_default", self.ydl_opts, match_query
                    )
                except Exception:
                    try:
                        info = await loop.run_in_executor(
                            self._executor, _do_extract, "stream_default", self.ydl_opts, f"scsearch1:{track.title} {track.author or ''}".strip()
                        )
                    except Exception:
                        pass

            if not info or not info.get("url"):
                raise RuntimeError(f"No authorized playback source could be matched for: {track.title} by {track.author}")

            self._store_cached_stream(track, info)
            if not track.thumbnail:
                from services.artwork_service import is_fallback_artwork, is_unofficial_video_artwork
                cand_thumb = info.get("thumbnail")
                if cand_thumb and not is_fallback_artwork(cand_thumb) and not is_unofficial_video_artwork(cand_thumb):
                    track.thumbnail = cand_thumb
            timing["stream_url_ms"] = round((time.perf_counter() - t_ref_start) * 1000.0, 1)
            timing["stream_url_source"] = "spotify_ytsearch1"
            timing["stream_format_id"] = info.get("format_id")
            timing["stream_abr"] = info.get("abr")
            timing["stream_acodec"] = info.get("acodec")
            timing["stream_asr"] = info.get("asr")
            log.info(
                f"[PlayTiming] step=stream_url source=spotify_ytsearch1 ydl_init={timing.get('stream_ydl_init_ms', 0.0)}ms "
                f"ydl_extract={timing.get('stream_ydl_extract_ms', 0.0)}ms elapsed={timing['stream_url_ms']}ms "
                f"fmt={info.get('format_id')} codec={info.get('acodec')} abr={info.get('abr')}"
            )
            return track.stream_url

        # YouTube / Direct URL: try fast visionos client first (~1.6s), fallback to default yt-dlp
        info = None
        used_source = "visionos_ytdlp"
        try:
            info = await loop.run_in_executor(
                self._executor, _do_extract, "stream_visionos", self._stream_primary_opts, track.url
            )
        except Exception as primary_err:
            log.warning(f"[Refresh Stream] visionos client failed on '{track.title}': {sanitize_log_text(str(primary_err))}")
            used_source = "default_fallback_ytdlp"
            try:
                info = await loop.run_in_executor(
                    self._executor, _do_extract, "stream_default", self.ydl_opts, track.url
                )
            except Exception as fb_err:
                log.warning(f"[Refresh Stream] Default fallback failed for '{track.title}': {sanitize_log_text(str(fb_err))}")
                if track.title:
                    used_source = "title_search_fallback"
                    fallback_query = f"ytsearch1:{track.title} {track.author or ''}".strip()
                    try:
                        info = await loop.run_in_executor(
                            self._executor, _do_extract, "stream_default", self.ydl_opts, fallback_query
                        )
                    except Exception:
                        pass

        if not info or not info.get("url"):
            if not force_refresh and track.stream_url and track.stream_url.startswith("http"):
                log.warning(f"[Refresh Stream] Using last known stream_url fallback for {track.clean_title!r}")
                return track.stream_url
            raise RuntimeError("The source did not return a playable audio stream.")

        self._store_cached_stream(track, info)
        timing["stream_url_ms"] = round((time.perf_counter() - t_ref_start) * 1000.0, 1)
        timing["stream_url_source"] = used_source
        timing["stream_artwork_ms"] = 0.0
        timing["stream_format_id"] = info.get("format_id")
        timing["stream_abr"] = info.get("abr")
        timing["stream_acodec"] = info.get("acodec")
        timing["stream_asr"] = info.get("asr")
        log.info(
            f"[PlayTiming] step=stream_url source={used_source} ydl_init={timing.get('stream_ydl_init_ms', 0.0)}ms "
            f"ydl_extract={timing.get('stream_ydl_extract_ms', 0.0)}ms "
            f"elapsed={timing['stream_url_ms']}ms fmt={info.get('format_id')} codec={info.get('acodec')} "
            f"abr={info.get('abr')} asr={info.get('asr')}"
        )
        return track.stream_url

    def create_audio_source(
        self,
        track: Track,
        volume: int = 100,
        seek_seconds: float = 0.0,
        on_first_frame: Optional[Callable[[], None]] = None,
        on_first_buffered: Optional[Callable[[], None]] = None,
        timing: Optional[Dict[str, Any]] = None,
        filter_id: str = "off",
        custom_filter_params: Optional[Dict[str, Any]] = None,
    ) -> discord.AudioSource:
        """Constructs an FFmpeg-backed SafePCMLimiterTransformer with tuned probing, active filter, matched UA, and stderr capture."""
        t_create = time.perf_counter()
        ffmpeg_bin = get_ffmpeg_path()
        is_radio_or_live = bool(track.is_radio or track.is_live or track.platform == "radio")

        # Condition 6: Keep safer 1024k/2s probesize for live/radio (smaller probesize failed WALM 2 HD 320k MP3);
        # use fast 64k/250ms probing on known finite CDN audio streams!
        if is_radio_or_live:
            probesize = "1024k"
            analyzeduration = "2000000"
        else:
            probesize = "64k"
            analyzeduration = "250000"

        ua = getattr(track, "stream_user_agent", None) or (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        )
        # Sanitize User-Agent so no quotes/newlines/auth can inject into before_options
        safe_ua = ua.replace('"', "").replace("'", "").replace("\r", " ").replace("\n", " ").strip()

        before_options = (
            "-reconnect 1 "
            "-reconnect_streamed 1 "
            "-reconnect_at_eof 1 "
            "-reconnect_on_network_error 1 "
            "-reconnect_on_http_error 5xx,408,429 "
            "-reconnect_delay_max 5 "
            "-rw_timeout 15000000 "
            "-thread_queue_size 8192 "
            f"-probesize {probesize} "
            f"-analyzeduration {analyzeduration} "
            f'-user_agent "{safe_ua}" '
            "-nostdin"
        )
        if seek_seconds and seek_seconds > 0 and not track.is_radio and not track.is_live:
            before_options = f"-ss {float(seek_seconds):.2f} " + before_options

        from services.filter_config import build_filter_graph
        af_str, effective_speed, _filter_meta = build_filter_graph(
            filter_id=filter_id,
            custom_params=custom_filter_params,
            is_live_radio=is_radio_or_live,
        )
        options = "-vn -ar 48000 -ac 2 -nostats -loglevel error"
        if af_str:
            options += f' -af "{af_str}"'

        stderr_file = None
        try:
            stderr_file = tempfile.TemporaryFile(mode="w+b")
        except Exception:
            stderr_file = None

        t_ff = time.perf_counter()
        pcm = discord.FFmpegPCMAudio(
            track.stream_url,
            executable=ffmpeg_bin,
            before_options=before_options,
            options=options,
            stderr=stderr_file,
        )
        ffmpeg_spawn_ms = (time.perf_counter() - t_ff) * 1000.0
        vol_normalized = max(0.01, min(2.0, volume / 100.0))
        vol_transformed = SafePCMLimiterTransformer(pcm, volume=vol_normalized)
        buffered = BufferedAudioSource(
            vol_transformed,
            buffer_size=150,
            on_first_frame=on_first_frame,
            on_first_buffered=on_first_buffered,
            stderr_file=stderr_file,
        )
        buffered._timing = timing
        buffered.effective_speed = effective_speed
        buffered.filter_id = _filter_meta.get("id", "off")
        if timing is not None:
            timing["ffmpeg_spawn_ms"] = round(ffmpeg_spawn_ms, 1)
            timing["audio_source_created_at"] = t_create
            timing["probesize"] = probesize
            timing["analyzeduration"] = analyzeduration
            timing["filter_id"] = buffered.filter_id
            timing["filter_speed"] = effective_speed
        log.info(
            f"[PlayTiming] step=ffmpeg_spawn elapsed={ffmpeg_spawn_ms:.1f}ms "
            f"probesize={probesize} analyzeduration={analyzeduration} vol={volume}% "
            f"filter={buffered.filter_id} speed={effective_speed:.2f}x track={track.clean_title!r}"
        )
        return buffered

    async def create_verified_audio_source(
        self,
        track: Track,
        volume: int = 100,
        seek_seconds: float = 0.0,
        on_first_frame: Optional[Callable[[], None]] = None,
        on_first_buffered: Optional[Callable[[], None]] = None,
        timing: Optional[Dict[str, Any]] = None,
        max_retries: int = 2,
        filter_id: str = "off",
        custom_filter_params: Optional[Dict[str, Any]] = None,
    ) -> discord.AudioSource:
        """
        Creates a BufferedAudioSource and waits briefly for frame #1 or early FFmpeg HTTP 403/EOF.
        On transient YouTube googlevideo 403, invalidates cache, refreshes a fresh URL, and retries before vc.play().
        """
        is_radio_or_live = bool(track.is_radio or track.is_live or track.platform == "radio")
        effective_retries = 0 if is_radio_or_live else max(0, int(max_retries))
        ready_timeout = 0.25 if is_radio_or_live else 0.45

        for attempt in range(effective_retries + 1):
            src = self.create_audio_source(
                track,
                volume=volume,
                seek_seconds=seek_seconds,
                on_first_frame=on_first_frame,
                on_first_buffered=on_first_buffered,
                timing=timing,
                filter_id=filter_id,
                custom_filter_params=custom_filter_params,
            )
            ready = await asyncio.to_thread(src.wait_until_ready, ready_timeout)
            if ready:
                return src

            err_reason = src.stderr_summary[:140] if src.stderr_summary else (
                "HTTP 403/410 Forbidden" if src.is_http_403 else "early EOF before audio"
            )
            is_403 = bool(src.is_http_403)
            src.cleanup()

            if attempt < effective_retries:
                log.warning(
                    f"[AudioVerify] Pre-play failure ({'403' if is_403 else 'EOF'}) on '{track.clean_title}'; "
                    f"invalidating cache & retrying ({attempt + 1}/{effective_retries})"
                )
                self.invalidate_stream_cache(track)
                if timing is not None:
                    timing["preplay_403_retries"] = int(timing.get("preplay_403_retries", 0)) + 1
                await self.refresh_stream_url(track, force_refresh=True, timing=timing)
                continue

            if not is_radio_or_live:
                self.invalidate_stream_cache(track)
            raise RuntimeError(f"Audio stream could not open ({sanitize_log_text(err_reason)})")

        raise RuntimeError("Audio stream verification failed unexpectedly.")

    async def start_radio_station(
        self,
        voice_channel: discord.VoiceChannel,
        text_channel: discord.abc.Messageable,
        requester: discord.Member,
        station_id: str
    ) -> Track:
        """Starts 24/7 continuous radio streaming for a specific station."""
        station = RADIO_STATIONS.get(station_id, RADIO_STATIONS['lofi'])
        guild_id = voice_channel.guild.id
        queue = self.get_queue(guild_id)
        queue.text_channel = text_channel
        queue.active_radio_station = station_id

        # Pick a fresh query from station
        import random
        queries = station.get("queries", ["lofi beat instrumental"])
        query = random.choice(queries)

        tracks = await self.search_and_extract(query, requester, platform="radio", limit=5)
        if not tracks:
            raise RuntimeError(f"Could not load radio station {station['name']}.")

        # Pick one that wasn't recently played
        selected_track = tracks[0]
        for t in tracks:
            if t.url not in queue.radio_recent_urls:
                selected_track = t
                break

        selected_track.is_radio = True
        selected_track.radio_station_id = station_id
        selected_track.platform = "radio"
        queue.radio_recent_urls.append(selected_track.url)
        if len(queue.radio_recent_urls) > 50:
            queue.radio_recent_urls.pop(0)

        # Clear active upcoming tracks and play immediately
        queue.tracks.clear()
        queue.tracks.append(selected_track)
        return selected_track
