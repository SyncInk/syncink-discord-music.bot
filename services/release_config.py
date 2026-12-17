"""Central release metadata, legal versioning, and invite configuration for SyncInk Radio."""

from __future__ import annotations

LEGAL_POLICY_VERSION = "2026-12-17"
LEGAL_LAST_UPDATED = "December 17, 2026"
DATA_DELETION_SLA_DAYS = 30

SUPPORT_EMAIL = "support@syncink.site"
SUPPORT_SERVER_URL = "https://discord.gg/PmxfJwmQuB"

DEFAULT_BOT_CLIENT_ID = "1500567606648897819"
BOT_INVITE_PERMISSIONS = 37055488
BOT_INVITE_PERMISSION_NAMES = (
    "View Channels",
    "Send Messages",
    "Manage Messages",
    "Embed Links",
    "Read Message History",
    "Use External Emojis",
    "Connect",
    "Speak",
    "Use Voice Activity",
)


def get_bot_invite_url(client_id: str | int | None = None) -> str:
    """Return the canonical Discord bot invite URL using scoped permissions."""
    cid = str(client_id or DEFAULT_BOT_CLIENT_ID).strip() or DEFAULT_BOT_CLIENT_ID
    return (
        f"https://discord.com/oauth2/authorize?client_id={cid}"
        f"&permissions={BOT_INVITE_PERMISSIONS}&scope=bot%20applications.commands"
    )


WHATS_NEW_VERSION = "2.6.0"
WHATS_NEW_TITLE = "What's New in SyncInk Radio"
WHATS_NEW_SUBTITLE = (
    "Control sound filters from Discord or the dashboard, save custom presets, "
    "and manage your privacy in one place."
)
WHATS_NEW_ITEMS = [
    {
        "id": "filters",
        "title": "Audio Filters in Discord & Web",
        "description": (
            "Use /filter in Discord or open the Filters view to switch between "
            "14 audio filters including Spatial 8D, Deep Bass, and Mobile Clarity."
        ),
    },
    {
        "id": "custom_studio",
        "title": "Custom Audio Studio",
        "description": (
            "Tune bass, mid, treble, speed, pitch, rotation, reverb, and width with "
            "custom sliders and save your own presets per account."
        ),
    },
    {
        "id": "phone_clarity",
        "title": "Cleaner Phone Speaker Sound",
        "description": (
            "Default playback protects against harsh clipping at higher volumes, and "
            "Mobile Clarity lifts vocals for small phone speakers."
        ),
    },
    {
        "id": "privacy_controls",
        "title": "Updated Policies & Account Deletion",
        "description": (
            "Clearer Terms and Privacy Policy pages, safer bot permissions, and a "
            "Delete All My Data option inside Preferences."
        ),
    },
]


def get_whats_new_payload() -> dict:
    """Return a JSON-serializable payload for the What's New dialog."""
    return {
        "version": WHATS_NEW_VERSION,
        "title": WHATS_NEW_TITLE,
        "subtitle": WHATS_NEW_SUBTITLE,
        "items": [dict(item) for item in WHATS_NEW_ITEMS],
        "cta_label": "Try filters",
        "cta_view": "filters",
    }
