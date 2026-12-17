"""
Central audio filter preset definitions and FFmpeg filter-graph builder for SyncInk Radio.
All built-in presets, safe custom parameter limits, and Mobile Clarity configuration live here
so new presets can be added in one place without touching player or command logic.
"""
from dataclasses import dataclass, field
import re
from typing import Any, Dict, List, Optional, Tuple
import discord


DEFAULT_FILTER_ID = "off"

CUSTOM_FILTER_LIMITS: Dict[str, Tuple[float, float, float]] = {
    # param_name: (min_val, max_val, default_val)
    "bass": (-12.0, 12.0, 0.0),       # dB low-shelf around 100 Hz
    "mid": (-12.0, 12.0, 0.0),        # dB peaking EQ around 1 kHz
    "treble": (-12.0, 12.0, 0.0),     # dB high-shelf around 4.5 kHz
    "speed": (0.75, 1.40, 1.0),       # playback tempo multiplier
    "pitch": (0.75, 1.35, 1.0),       # pitch shift multiplier
    "rotation": (0.0, 1.0, 0.0),      # stereo 8D pan depth/rate intensity
    "reverb": (0.0, 1.0, 0.0),        # genuine multi-tap room decay mix
    "width": (-1.0, 1.0, 0.0),        # -1.0 = narrow/mono, 0.0 = natural, +1.0 = wide
}

CUSTOM_FILTER_STEPS: Dict[str, Tuple[float, str, str, str]] = {
    # param_name: (step, label, unit, short_desc)
    "bass": (2.0, "Bass", "dB", "Deep low-end warmth & sub punch (-12 to +12 dB)"),
    "mid": (2.0, "Mid", "dB", "Vocal clarity & body (-12 to +12 dB)"),
    "treble": (2.0, "Treble", "dB", "Sparkle & crisp highs (-12 to +12 dB)"),
    "speed": (0.05, "Speed", "x", "Playback tempo (0.75x to 1.40x)"),
    "pitch": (0.05, "Pitch", "x", "Key & voice pitch (0.75x to 1.35x)"),
    "rotation": (0.20, "8D Rotation", "", "360-degree stereo swirl (0.0 to 1.0)"),
    "reverb": (0.20, "Reverb", "", "Natural room echo depth (0.0 to 1.0)"),
    "width": (0.25, "Stereo Width", "", "Narrow mono (-1) to wide (+1)"),
}

FILTER_EMOJI_NAMES: Dict[str, str] = {
    "off": "filter_off",
    "mobile_clarity": "filter_mobile",
    "spatial_8d": "filter_spatial8d",
    "concert_hall": "filter_concert_hall",
    "live_arena": "filter_live_arena",
    "studio_master": "filter_studio_master",
    "deep_bass": "filter_deep_bass",
    "crystal_vocals": "filter_crystal_vocals",
    "vocal_reduction": "filter_vocal_reduction",
    "lofi_lounge": "filter_lofi_lounge",
    "nightfall": "filter_nightfall",
    "slowed_reverie": "filter_slowed_reverie",
    "vintage_vinyl": "filter_vintage_vinyl",
    "cinematic": "filter_cinematic",
    "underwater": "filter_underwater",
    "custom": "filter_custom",
}

_FALLBACK_FILTER_CTRL_ID = 1582883352556609636
_FALLBACK_SYNCINK_MUSIC_ID = 1558918836303044688


@dataclass(frozen=True)
class FilterPreset:
    id: str
    name: str
    description: str
    category: str = "Signature"
    emoji: str = "<:filter_ctrl:1582883352556609636>"
    headphones_recommended: bool = False
    uses_speed: bool = False
    speed: float = 1.0
    is_mono_safe: bool = False
    aliases: Tuple[str, ...] = field(default_factory=tuple)
    # List of standard FFmpeg libavfilter stages (applied before Python post-gain limiter)
    static_filters: Tuple[str, ...] = field(default_factory=tuple)
    # Stages that depend on playback pitch/speed (automatically skipped on live radio streams)
    speed_pitch: Tuple[float, float] = (1.0, 1.0)  # (speed, pitch)


def _clamp(val: Any, lo: float, hi: float, default: float) -> float:
    try:
        f = float(val)
    except (TypeError, ValueError):
        return default
    if f != f:  # NaN guard
        return default
    return max(lo, min(hi, f))


def _build_atempo_stages(tempo_ratio: float) -> List[str]:
    """Builds exact FFmpeg atempo stages strictly inside [0.5, 2.0] per filter."""
    stages: List[str] = []
    r = float(tempo_ratio)
    while r > 2.0 + 1e-6:
        stages.append("atempo=2.0")
        r /= 2.0
    while r < 0.5 - 1e-6:
        stages.append("atempo=0.5")
        r /= 0.5
    if abs(r - 1.0) > 1e-4:
        stages.append(f"atempo={r:.4f}")
    return stages


def _build_speed_pitch_stages(speed: float, pitch: float) -> List[str]:
    """Generates FFmpeg pitch/speed stages preserving 48 kHz output sample rate cleanly."""
    stages: List[str] = []
    if abs(pitch - 1.0) > 1e-3:
        stages.append(f"asetrate=48000*{pitch:.4f}")
        stages.append("aresample=48000")
        tempo_after_pitch = speed / pitch
        stages.extend(_build_atempo_stages(tempo_after_pitch))
    elif abs(speed - 1.0) > 1e-3:
        stages.extend(_build_atempo_stages(speed))
    return stages


def normalize_custom_params(raw: Optional[Dict[str, Any]]) -> Dict[str, float]:
    """Clamps all 8 custom audio parameters cleanly within safe limits."""
    src = raw or {}
    out: Dict[str, float] = {}
    for key, (lo, hi, default) in CUSTOM_FILTER_LIMITS.items():
        out[key] = round(_clamp(src.get(key, default), lo, hi, default), 3)
    return out


def step_custom_param(raw: Optional[Dict[str, Any]], param: str, direction: int) -> Dict[str, float]:
    """Steps one custom filter parameter up (+1) or down (-1) cleanly within safe limits."""
    out = normalize_custom_params(raw)
    if param not in CUSTOM_FILTER_LIMITS:
        return out
    lo, hi, _ = CUSTOM_FILTER_LIMITS[param]
    step = CUSTOM_FILTER_STEPS.get(param, (1.0, param, "", ""))[0]
    sign = 1.0 if direction >= 0 else -1.0
    nxt = out[param] + sign * step
    out[param] = round(max(lo, min(hi, nxt)), 2)
    return out


def format_custom_param_value(param: str, val: float) -> str:
    """Formats a single custom parameter value for readable button/embed display."""
    _, _, unit, _ = CUSTOM_FILTER_STEPS.get(param, (1.0, param, "", ""))
    v = round(float(val), 2)
    if param in ("bass", "mid", "treble"):
        sign = "+" if v > 0 else ""
        return f"{sign}{v:g} {unit}".strip()
    if unit == "x":
        return f"{v:.2f}x"
    if param == "width" and v > 0:
        return f"+{v:g}"
    return f"{v:g}"


def _resolve_live_filter_emoji(filter_id: str) -> Tuple[str, int]:
    """
    Returns `(emoji_name, emoji_id)` for a filter from the synced Application Emoji registry,
    cleanly falling back to verified `syncinkmusic` / `filter_ctrl` IDs before upload.
    """
    fid = (filter_id or "off").strip().lower()
    want_name = FILTER_EMOJI_NAMES.get(fid, "filter_ctrl")
    try:
        from utils.emojis import VERIFIED_BOT_EMOJIS_BY_NAME, VERIFIED_BOT_EMOJI_IDS
        tag = VERIFIED_BOT_EMOJIS_BY_NAME.get(want_name.lower())
        if tag:
            m = re.match(r'^<a?:([a-zA-Z0-9_~-]+):(\d+)>$', tag)
            if m:
                eid = int(m.group(2))
                if eid in VERIFIED_BOT_EMOJI_IDS:
                    return m.group(1), eid
    except Exception:
        pass
    if fid == "off":
        return "syncinkmusic", _FALLBACK_SYNCINK_MUSIC_ID
    return "filter_ctrl", _FALLBACK_FILTER_CTRL_ID


def get_filter_emoji_tag(filter_id: str, prefer_syncink_for_off: bool = False) -> str:
    """Returns verified Discord `<:name:id>` markup for a filter or custom mode."""
    if prefer_syncink_for_off and (filter_id or "off").strip().lower() == "off":
        return f"<:syncinkmusic:{_FALLBACK_SYNCINK_MUSIC_ID}>"
    ename, eid = _resolve_live_filter_emoji(filter_id)
    return f"<:{ename}:{eid}>"


def get_filter_partial_emoji(filter_id: str) -> discord.PartialEmoji:
    """Returns `discord.PartialEmoji` using the verified Application Emoji ID."""
    ename, eid = _resolve_live_filter_emoji(filter_id)
    return discord.PartialEmoji(name=ename, id=eid, animated=False)


def get_filter_thumbnail_url(filter_id: str) -> str:
    """Returns the 128px PNG artwork URL (>= 80px) for a filter's Discord embed thumbnail."""
    _, eid = _resolve_live_filter_emoji(filter_id)
    return f"https://cdn.discordapp.com/emojis/{eid}.png?size=128"


# Central registry: Clean Default ("off"), Mobile Clarity, and all 13 signature presets.
# Order here controls menu and autocomplete presentation cleanly.
FILTER_PRESETS: Dict[str, FilterPreset] = {
    "off": FilterPreset(
        id="off",
        name="Off (Clean Default)",
        description="Natural 48 kHz sound with no audio effects.",
        category="Default",
        emoji="<:filter_off:1582891358841208923>",
        headphones_recommended=False,
        is_mono_safe=True,
        aliases=("none", "reset", "clear", "default", "natural", "clean"),
        static_filters=(),
    ),
    "mobile_clarity": FilterPreset(
        id="mobile_clarity",
        name="Mobile Clarity",
        description="Clearer vocals and trimmed deep bass for phone speakers.",
        category="Device Tuning",
        emoji="<:filter_mobile:1582891361139560480>",
        headphones_recommended=False,
        is_mono_safe=True,
        aliases=("mobile", "phone", "speaker", "phone speaker", "clarity"),
        static_filters=(
            "highpass=f=130:poles=2",
            "equalizer=f=240:t=q:w=1.1:g=2.0",
            "equalizer=f=2600:t=q:w=1.2:g=3.0",
            "equalizer=f=6800:t=q:w=1.0:g=-1.5",
            "acompressor=threshold=0.14:ratio=2.6:attack=12:release=140:makeup=1.6:knee=3.0",
            "alimiter=level_in=1:level_out=0.96:limit=0.89:attack=3:release=50:level=false",
        ),
    ),
    "spatial_8d": FilterPreset(
        id="spatial_8d",
        name="Spatial 8D",
        description="Smooth 360-degree stereo movement.",
        category="Spatial & Venue",
        emoji="<:filter_spatial8d:1582891367376494743>",
        headphones_recommended=True,
        aliases=("8d", "spatial", "rotation"),
        static_filters=(
            "apulsator=mode=sine:hz=0.125:amount=0.85:offset_l=0:offset_r=0.5",
            "aecho=0.88:0.78:42|76:0.20|0.12",
            "alimiter=limit=0.92:attack=5:release=50:level=false",
        ),
    ),
    "concert_hall": FilterPreset(
        id="concert_hall",
        name="Concert Hall",
        description="Warm hall reverb and light stereo width.",
        category="Spatial & Venue",
        emoji="<:filter_concert_hall:1582891369662386256>",
        headphones_recommended=True,
        aliases=("hall", "concert", "reverb"),
        static_filters=(
            "stereotools=slev=1.18:mlev=0.96",
            "aecho=0.82:0.72:58|115|185:0.30|0.20|0.12",
            "alimiter=limit=0.92:attack=5:release=50:level=false",
        ),
    ),
    "live_arena": FilterPreset(
        id="live_arena",
        name="Live Arena",
        description="Big stadium echo and room reverb.",
        category="Spatial & Venue",
        emoji="<:filter_live_arena:1582891375828144158>",
        headphones_recommended=True,
        aliases=("arena", "stadium", "live", "echo"),
        static_filters=(
            "stereotools=slev=1.22:mlev=0.92",
            "aecho=0.80:0.70:95|190|310:0.34|0.24|0.14",
            "equalizer=f=120:t=q:w=1.0:g=1.5",
            "alimiter=limit=0.92:attack=5:release=50:level=false",
        ),
    ),
    "studio_master": FilterPreset(
        id="studio_master",
        name="Studio Master",
        description="Balanced mastering EQ and smooth loudness control.",
        category="EQ & Mastering",
        emoji="<:filter_studio_master:1582891379493965855>",
        headphones_recommended=False,
        is_mono_safe=True,
        aliases=("master", "studio", "balanced"),
        static_filters=(
            "bass=g=1.5:f=85:w=0.6",
            "equalizer=f=320:t=q:w=1.2:g=-1.0",
            "equalizer=f=3200:t=q:w=1.2:g=1.5",
            "treble=g=1.5:f=9500:w=0.7",
            "acompressor=threshold=0.18:ratio=2.0:attack=15:release=180:makeup=1.25:knee=2.8",
            "alimiter=limit=0.92:attack=5:release=50:level=false",
        ),
    ),
    "deep_bass": FilterPreset(
        id="deep_bass",
        name="Deep Bass",
        description="Stronger sub-bass punch without distortion or clipping.",
        category="EQ & Mastering",
        emoji="<:filter_deep_bass:1582891383558250699>",
        headphones_recommended=False,
        is_mono_safe=True,
        aliases=("bass", "bassboost", "bass boost", "sub"),
        static_filters=(
            "bass=g=6.5:f=75:w=0.75",
            "equalizer=f=220:t=q:w=1.1:g=-2.0",
            "volume=0.82",
            "alimiter=limit=0.90:attack=3:release=60:level=false",
        ),
    ),
    "crystal_vocals": FilterPreset(
        id="crystal_vocals",
        name="Crystal Vocals",
        description="Brings singing voices and lyrics clearly forward.",
        category="EQ & Mastering",
        emoji="<:filter_crystal_vocals:1582891385936289802>",
        headphones_recommended=False,
        is_mono_safe=True,
        aliases=("vocals", "crystal", "vocal", "voice"),
        static_filters=(
            "highpass=f=65:poles=1",
            "equalizer=f=280:t=q:w=1.1:g=-1.5",
            "equalizer=f=1800:t=q:w=1.1:g=3.0",
            "equalizer=f=4200:t=q:w=1.2:g=2.5",
            "alimiter=limit=0.92:attack=5:release=50:level=false",
        ),
    ),
    "vocal_reduction": FilterPreset(
        id="vocal_reduction",
        name="Vocal Reduction",
        description="Softens center lead vocals for karaoke playback.",
        category="Creative",
        emoji="<:filter_vocal_reduction:1582891388180242563>",
        headphones_recommended=False,
        aliases=("karaoke", "instrumental", "novocals", "vocal cut"),
        static_filters=(
            "stereotools=mlev=0.05:slev=1.15:level_in=0.95",
            "bass=g=3.0:f=100:w=0.7",
            "alimiter=limit=0.92:attack=5:release=50:level=false",
        ),
    ),
    "lofi_lounge": FilterPreset(
        id="lofi_lounge",
        name="Lo-Fi Lounge",
        description="Warm mellow analog highs and a relaxed 0.92x pace.",
        category="Mood & Tempo",
        emoji="<:filter_lofi_lounge:1582891390629584916>",
        headphones_recommended=False,
        uses_speed=True,
        speed=0.92,
        speed_pitch=(0.92, 0.95),
        aliases=("lofi", "lo-fi", "chill", "lounge"),
        static_filters=(
            "lowpass=f=4200:poles=2",
            "bass=g=2.5:f=110:w=0.7",
            "stereotools=slev=0.88",
            "alimiter=limit=0.92:attack=5:release=50:level=false",
        ),
    ),
    "nightfall": FilterPreset(
        id="nightfall",
        name="Nightfall",
        description="Higher pitch and brisk, upbeat 1.22x tempo.",
        category="Mood & Tempo",
        emoji="<:filter_nightfall:1582891393179852880>",
        headphones_recommended=False,
        uses_speed=True,
        speed=1.22,
        speed_pitch=(1.22, 1.16),
        aliases=("nightcore", "sped up", "speedup", "fast"),
        static_filters=(
            "treble=g=1.5:f=7500:w=0.7",
            "alimiter=limit=0.92:attack=5:release=50:level=false",
        ),
    ),
    "slowed_reverie": FilterPreset(
        id="slowed_reverie",
        name="Slowed Reverie",
        description="Slow dreamy 0.85x pace with reverb.",
        category="Mood & Tempo",
        emoji="<:filter_slowed_reverie:1582891395738243134>",
        headphones_recommended=True,
        uses_speed=True,
        speed=0.85,
        speed_pitch=(0.85, 0.88),
        aliases=("slowed", "slowed reverb", "reverie", "vaporwave"),
        static_filters=(
            "aecho=0.82:0.72:70|140|220:0.32|0.22|0.12",
            "lowpass=f=9500:poles=1",
            "alimiter=limit=0.92:attack=5:release=50:level=false",
        ),
    ),
    "vintage_vinyl": FilterPreset(
        id="vintage_vinyl",
        name="Vintage Vinyl",
        description="Warm retro record tone with subtle turntable wobble.",
        category="Creative",
        emoji="<:filter_vintage_vinyl:1582891400595509358>",
        headphones_recommended=False,
        aliases=("vinyl", "vintage", "retro", "warm"),
        static_filters=(
            "stereotools=slev=0.45:mlev=1.0",
            "highpass=f=95:poles=1",
            "lowpass=f=5200:poles=2",
            "equalizer=f=420:t=q:w=1.0:g=2.5",
            "vibrato=f=0.75:d=0.12",
            "alimiter=limit=0.92:attack=5:release=50:level=false",
        ),
    ),
    "cinematic": FilterPreset(
        id="cinematic",
        name="Cinematic",
        description="Wide theater soundstage and deep bass.",
        category="Spatial & Venue",
        emoji="<:filter_cinematic:1582891403472805888>",
        headphones_recommended=True,
        aliases=("wide", "theater", "theatre", "epic"),
        static_filters=(
            "stereotools=slev=1.35:mlev=0.92",
            "bass=g=4.5:f=68:w=0.65",
            "treble=g=2.0:f=8500:w=0.7",
            "aecho=0.86:0.76:48|98:0.22|0.12",
            "acompressor=threshold=0.20:ratio=2.2:attack=20:release=220:makeup=1.18",
            "alimiter=limit=0.90:attack=4:release=55:level=false",
        ),
    ),
    "underwater": FilterPreset(
        id="underwater",
        name="Underwater",
        description="Deep muffled submerged low-pass sound.",
        category="Creative",
        emoji="<:filter_underwater:1582891406081392721>",
        headphones_recommended=False,
        is_mono_safe=True,
        aliases=("submerged", "muffled", "deepwater"),
        static_filters=(
            "lowpass=f=520:poles=2",
            "bass=g=3.0:f=95:w=0.8",
            "alimiter=limit=0.92:attack=5:release=50:level=false",
        ),
    ),
}


def resolve_preset_id(query: Optional[str]) -> Optional[str]:
    """Resolves a filter slug, display name, or alias case-insensitively."""
    if not query:
        return None
    raw = str(query).strip().lower()
    if raw == "custom":
        return "custom"
    # Strip trailing headphone badge if pasted from autocomplete display
    cleaned = raw.replace("(best with headphones)", "").strip()
    slug = cleaned.replace("-", "_").replace(" ", "_")
    if slug in FILTER_PRESETS:
        return slug
    for fid, preset in FILTER_PRESETS.items():
        if cleaned == preset.name.lower() or cleaned in preset.aliases or slug == fid:
            return fid
    # Partial prefix / substring match as convenient fallback
    for fid, preset in FILTER_PRESETS.items():
        if cleaned in preset.name.lower() or slug in fid:
            return fid
    return None


def get_preset_display_name(
    filter_id: str,
    custom_params: Optional[Dict[str, Any]] = None,
    include_headphone_tag: bool = False,
) -> str:
    if filter_id == "custom":
        p = normalize_custom_params(custom_params)
        diffs = []
        for k, val in p.items():
            _, _, dft = CUSTOM_FILTER_LIMITS[k]
            if abs(val - dft) > 1e-3:
                diffs.append(f"{k}={val:g}")
        summary = ", ".join(diffs[:4]) if diffs else "neutral"
        if len(diffs) > 4:
            summary += f" +{len(diffs) - 4}"
        return f"Custom ({summary})"
    preset = FILTER_PRESETS.get(filter_id, FILTER_PRESETS["off"])
    if include_headphone_tag and preset.headphones_recommended:
        return f"{preset.name} (Best with headphones)"
    return preset.name


def build_filter_graph(
    filter_id: str = "off",
    custom_params: Optional[Dict[str, Any]] = None,
    is_live_radio: bool = False,
) -> Tuple[Optional[str], float, Dict[str, Any]]:
    """
    Constructs a validated FFmpeg `-af` filter chain string and effective playback speed ratio.
    Returns `(af_string_or_None, effective_speed, meta)`.
    - Returns `(None, 1.0, meta)` when filter is `"off"` or custom parameters are all neutral.
    - When `is_live_radio=True`, speed & pitch changes are locked to 1.0x to prevent live buffer underruns.
    """
    fid = (filter_id or DEFAULT_FILTER_ID).strip().lower()
    if fid == "off" or (fid != "custom" and fid not in FILTER_PRESETS):
        return None, 1.0, {
            "id": "off",
            "name": FILTER_PRESETS["off"].name,
            "headphones_recommended": False,
            "speed_disabled_for_live": False,
        }

    if fid == "custom":
        p = normalize_custom_params(custom_params)
        stages: List[str] = []

        speed_req = p["speed"]
        pitch_req = p["pitch"]
        speed_disabled = bool(is_live_radio and (abs(speed_req - 1.0) > 1e-3 or abs(pitch_req - 1.0) > 1e-3))
        eff_speed = 1.0 if is_live_radio else speed_req
        eff_pitch = 1.0 if is_live_radio else pitch_req

        stages.extend(_build_speed_pitch_stages(eff_speed, eff_pitch))

        if abs(p["bass"]) > 1e-3:
            stages.append(f"bass=g={p['bass']:.2f}:f=100:w=0.6")
        if abs(p["mid"]) > 1e-3:
            stages.append(f"equalizer=f=1000:t=q:w=1.0:g={p['mid']:.2f}")
        if abs(p["treble"]) > 1e-3:
            stages.append(f"treble=g={p['treble']:.2f}:f=4500:w=0.6")

        if p["width"] < -0.02:
            # Narrow / mono collapse (width=-1.0 -> side level 0.05)
            slev = max(0.05, 1.0 + p["width"] * 0.95)
            stages.append(f"stereotools=slev={slev:.3f}")
        elif p["width"] > 0.02:
            # Wide stereo expansion with slight mid attenuation to avoid harshness
            slev = 1.0 + p["width"] * 0.70
            mlev = max(0.80, 1.0 - p["width"] * 0.16)
            stages.append(f"stereotools=slev={slev:.3f}:mlev={mlev:.3f}")

        if p["rotation"] > 0.02:
            hz = 0.06 + p["rotation"] * 0.30
            amt = min(0.95, 0.30 + p["rotation"] * 0.65)
            stages.append(f"apulsator=mode=sine:hz={hz:.3f}:amount={amt:.3f}:offset_l=0:offset_r=0.5")

        if p["reverb"] > 0.02:
            rv = p["reverb"]
            in_g = max(0.68, 0.95 - rv * 0.22)
            out_g = max(0.58, 0.85 - rv * 0.20)
            d1 = min(0.55, 0.12 + rv * 0.30)
            d2 = min(0.45, 0.08 + rv * 0.22)
            d3 = min(0.35, 0.04 + rv * 0.14)
            stages.append(f"aecho={in_g:.2f}:{out_g:.2f}:55|125|210:{d1:.2f}|{d2:.2f}|{d3:.2f}")

        if not stages:
            return None, 1.0, {
                "id": "custom",
                "name": "Custom (Neutral)",
                "headphones_recommended": False,
                "speed_disabled_for_live": False,
            }

        stages.append("alimiter=limit=0.92:attack=4:release=50:level=false")
        return ",".join(stages), eff_speed, {
            "id": "custom",
            "name": get_preset_display_name("custom", p),
            "headphones_recommended": bool(p["rotation"] > 0.05 or p["width"] > 0.25),
            "speed_disabled_for_live": speed_disabled,
        }

    preset = FILTER_PRESETS[fid]
    sp_req, pt_req = preset.speed_pitch
    speed_disabled = bool(is_live_radio and preset.uses_speed)
    stages = []
    if not is_live_radio and (abs(sp_req - 1.0) > 1e-3 or abs(pt_req - 1.0) > 1e-3):
        stages.extend(_build_speed_pitch_stages(sp_req, pt_req))
        eff_speed = preset.speed
    else:
        eff_speed = 1.0
    stages.extend(preset.static_filters)
    af_str = ",".join(stages) if stages else None
    return af_str, eff_speed, {
        "id": preset.id,
        "name": preset.name,
        "headphones_recommended": preset.headphones_recommended,
        "speed_disabled_for_live": speed_disabled,
    }


DASHBOARD_FILTER_GROUPS: Tuple[Tuple[str, str, Tuple[str, ...]], ...] = (
    ("spatial_live", "Spatial & Live", ("spatial_8d", "concert_hall", "live_arena", "cinematic")),
    ("enhance", "Enhance", ("studio_master", "deep_bass", "crystal_vocals", "mobile_clarity")),
    ("mood", "Mood", ("lofi_lounge", "nightfall", "slowed_reverie", "vintage_vinyl", "underwater")),
    ("tools", "Tools", ("vocal_reduction", "custom", "off")),
)


def get_filter_svg_url(filter_id: str) -> str:
    """Returns the static dashboard SVG path for a filter preset or tool."""
    fid = (filter_id or "off").strip().lower()
    fname = FILTER_EMOJI_NAMES.get(fid, "filter_ctrl")
    return f"static/filter-icons/{fname}.svg"


def get_dashboard_filter_catalog() -> Dict[str, Any]:
    """
    Returns grouped filter metadata and custom slider specifications for the web dashboard,
    reusing the single canonical preset & limit definitions.
    """
    groups: List[Dict[str, Any]] = []
    for gid, gtitle, member_ids in DASHBOARD_FILTER_GROUPS:
        items: List[Dict[str, Any]] = []
        for fid in member_ids:
            if fid == "custom":
                items.append({
                    "id": "custom",
                    "name": "Custom",
                    "description": "Dial in 8-band EQ, speed, pitch, 8D rotation, reverb, and width.",
                    "svg_url": get_filter_svg_url("custom"),
                    "headphones_recommended": False,
                    "uses_speed": False,
                    "is_custom": True,
                    "is_off": False,
                })
                continue
            preset = FILTER_PRESETS[fid]
            items.append({
                "id": preset.id,
                "name": "Off" if preset.id == "off" else preset.name,
                "full_name": preset.name,
                "description": preset.description,
                "svg_url": get_filter_svg_url(preset.id),
                "headphones_recommended": bool(preset.headphones_recommended),
                "uses_speed": bool(preset.uses_speed),
                "is_custom": False,
                "is_off": bool(preset.id == "off"),
            })
        groups.append({"id": gid, "title": gtitle, "filters": items})

    custom_params: List[Dict[str, Any]] = []
    for key, (lo, hi, default) in CUSTOM_FILTER_LIMITS.items():
        step, label, unit, short_desc = CUSTOM_FILTER_STEPS[key]
        custom_params.append({
            "key": key,
            "label": label,
            "unit": unit,
            "description": short_desc,
            "min": lo,
            "max": hi,
            "default": default,
            "step": step,
        })

    return {"groups": groups, "custom_params": custom_params}
