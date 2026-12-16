"""
Persistence & validation service for SyncInk Radio audio filters and user custom presets.
"""
import json
from typing import Any, Dict, List, Optional, Tuple

from database import db
from utils.logger import log
from services.settings_service import SettingsService
from services.filter_config import (
    DEFAULT_FILTER_ID,
    FILTER_PRESETS,
    normalize_custom_params,
)


MAX_USER_FILTER_PRESETS = 25


class FilterService:
    """Manages per-guild active audio filters and per-user saved custom presets."""

    @staticmethod
    def _clean_preset_name(name: str) -> str:
        cleaned = " ".join((name or "").strip().split())
        return cleaned[:32]

    @classmethod
    async def get_guild_filter(cls, guild_id: int) -> Tuple[str, Dict[str, float]]:
        try:
            settings = await SettingsService.get_guild_settings(guild_id)
            fid = (settings.get("active_filter") or DEFAULT_FILTER_ID).strip().lower()
            raw_params = settings.get("active_filter_params")
            params: Dict[str, float] = {}
            if raw_params:
                if isinstance(raw_params, str):
                    try:
                        params = normalize_custom_params(json.loads(raw_params))
                    except Exception:
                        params = {}
                elif isinstance(raw_params, dict):
                    params = normalize_custom_params(raw_params)
            if fid != "custom" and fid not in FILTER_PRESETS:
                fid = DEFAULT_FILTER_ID
            return fid, params
        except Exception as err:
            log.debug(f"[FilterService] Falling back to default filter for guild {guild_id}: {err}")
            return DEFAULT_FILTER_ID, {}

    @classmethod
    async def set_guild_filter(
        cls,
        guild_id: int,
        filter_id: str,
        custom_params: Optional[Dict[str, Any]] = None,
    ) -> Tuple[str, Dict[str, float]]:
        fid = (filter_id or DEFAULT_FILTER_ID).strip().lower()
        if fid != "custom" and fid not in FILTER_PRESETS:
            fid = DEFAULT_FILTER_ID
        norm_params: Dict[str, float] = normalize_custom_params(custom_params) if fid == "custom" else {}
        params_json = json.dumps(norm_params) if fid == "custom" else None
        try:
            await SettingsService.update_setting(guild_id, "active_filter", fid)
            await SettingsService.update_setting(guild_id, "active_filter_params", params_json)
        except Exception as err:
            log.debug(f"[FilterService] Failed persisting filter for guild {guild_id}: {err}")
        return fid, norm_params

    @classmethod
    async def save_user_preset(
        cls,
        user_id: int,
        preset_name: str,
        params: Dict[str, Any],
    ) -> Tuple[bool, str, Dict[str, float]]:
        clean_name = cls._clean_preset_name(preset_name)
        if not clean_name or len(clean_name) < 2:
            return False, "Preset name must be at least 2 characters.", {}
        if clean_name.lower() in FILTER_PRESETS or clean_name.lower() == "custom":
            return False, f"`{clean_name}` conflicts with a built-in filter name.", {}

        existing = await cls.list_user_presets(user_id)
        already = any(p["preset_name"].lower() == clean_name.lower() for p in existing)
        if not already and len(existing) >= MAX_USER_FILTER_PRESETS:
            return False, f"You already have the maximum {MAX_USER_FILTER_PRESETS} saved presets. Delete one first.", {}

        canonical_name = next((p["preset_name"] for p in existing if p["preset_name"].lower() == clean_name.lower()), clean_name)
        norm = normalize_custom_params(params)
        p_json = json.dumps(norm)
        await db.execute(
            """
            INSERT INTO user_filter_presets (discord_user_id, preset_name, params_json, updated_at)
            VALUES ($1, $2, $3, CURRENT_TIMESTAMP)
            ON CONFLICT (discord_user_id, preset_name)
            DO UPDATE SET params_json = $3, updated_at = CURRENT_TIMESTAMP;
            """,
            user_id,
            canonical_name,
            p_json,
        )
        return True, canonical_name, norm

    @classmethod
    async def list_user_presets(cls, user_id: int) -> List[Dict[str, Any]]:
        try:
            rows = await db.fetch(
                """
                SELECT preset_name, params_json, updated_at
                FROM user_filter_presets
                WHERE discord_user_id = $1
                ORDER BY updated_at DESC, preset_name ASC;
                """,
                user_id,
            )
            out: List[Dict[str, Any]] = []
            for r in rows or []:
                raw = r.get("params_json")
                try:
                    parsed = normalize_custom_params(json.loads(raw) if isinstance(raw, str) else raw)
                except Exception:
                    parsed = normalize_custom_params({})
                out.append({"preset_name": r["preset_name"], "params": parsed})
            return out
        except Exception as err:
            log.debug(f"[FilterService] Could not list presets for user {user_id}: {err}")
            return []

    @classmethod
    async def get_user_preset(cls, user_id: int, preset_name: str) -> Optional[Dict[str, Any]]:
        clean = cls._clean_preset_name(preset_name).lower()
        if not clean:
            return None
        presets = await cls.list_user_presets(user_id)
        for p in presets:
            if p["preset_name"].lower() == clean:
                return p
        return None

    @classmethod
    async def delete_user_preset(cls, user_id: int, preset_name: str) -> Tuple[bool, str]:
        match = await cls.get_user_preset(user_id, preset_name)
        if not match:
            return False, f"Preset `{preset_name}` was not found in your saved presets."
        await db.execute(
            "DELETE FROM user_filter_presets WHERE discord_user_id = $1 AND preset_name = $2;",
            user_id,
            match["preset_name"],
        )
        return True, match["preset_name"]
