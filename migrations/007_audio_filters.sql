-- 007_audio_filters.sql
-- SyncInk Radio: Persistent Guild Audio Filters & User Custom Presets

ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS active_filter TEXT DEFAULT 'off';
ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS active_filter_params TEXT;

CREATE TABLE IF NOT EXISTS user_filter_presets (
    id SERIAL PRIMARY KEY,
    discord_user_id BIGINT NOT NULL,
    preset_name TEXT NOT NULL,
    params_json TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(discord_user_id, preset_name)
);

CREATE INDEX IF NOT EXISTS idx_filter_presets_user ON user_filter_presets(discord_user_id);
