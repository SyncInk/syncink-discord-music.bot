-- Migration 008: Legal acceptance tracking, What's New seen state, and Spotify email removal

CREATE TABLE IF NOT EXISTS user_legal_acceptances (
    discord_user_id BIGINT PRIMARY KEY,
    policy_version TEXT NOT NULL,
    accepted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

ALTER TABLE user_sessions ADD COLUMN IF NOT EXISTS legal_accepted_version TEXT;
ALTER TABLE user_sessions ADD COLUMN IF NOT EXISTS legal_accepted_at TIMESTAMP;

ALTER TABLE user_preferences ADD COLUMN IF NOT EXISTS whats_new_seen_version TEXT;
ALTER TABLE user_preferences ADD COLUMN IF NOT EXISTS whats_new_seen_at TIMESTAMP;

UPDATE spotify_users SET email = NULL WHERE email IS NOT NULL;
