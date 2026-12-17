import asyncio
import os
import re
import sqlite3
from typing import Any, List, Optional, Dict
from utils.logger import log
from utils.exceptions import DatabaseError

try:
    import asyncpg
except ImportError:
    asyncpg = None

def _redact_sensitive(text: str) -> str:
    """Redacts credentials from database connection strings and logs."""
    if not text:
        return ""
    return re.sub(r'(postgres(?:ql)?://[^:]+:)([^@]+)(@)', r'\1***REDACTED***\3', str(text))

class SQLiteRecord(dict):
    """Dict subclass providing both dict item and attribute-like or index access to mimic asyncpg.Record."""
    def __getitem__(self, key):
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)

class DatabaseManager:
    def __init__(self):
        self.is_postgres = False
        self.pool: Optional[Any] = None
        self._sqlite_conn: Optional[sqlite3.Connection] = None
        self._lock: Optional[asyncio.Lock] = None
        self._sqlite_lock: Optional[asyncio.Lock] = None

    def is_connected(self) -> bool:
        if self.is_postgres:
            return (
                self.pool is not None and 
                not getattr(self.pool, '_closed', False) and 
                not getattr(self.pool, '_closing', False)
            )
        return self._sqlite_conn is not None

    async def ensure_connected(self):
        if self.is_connected():
            return
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            if not self.is_connected():
                await self.connect()

    async def connect(self):
        dsn = os.getenv("DATABASE_URL")
        
        # 1. PostgreSQL Backend (if DATABASE_URL is set to postgres)
        if dsn and (dsn.startswith("postgres://") or dsn.startswith("postgresql://")):
            if asyncpg is None:
                raise DatabaseError("asyncpg is required to connect to PostgreSQL. Please install asyncpg.")
            self.is_postgres = True
            
            ssl_ctx = "require"
            if "127.0.0.1" in dsn or "localhost" in dsn or "sslmode=disable" in dsn.lower():
                ssl_ctx = False
                
            try:
                if self.pool and not getattr(self.pool, '_closed', False):
                    try:
                        await self.pool.close()
                    except Exception:
                        pass
                pool_kwargs = {"dsn": dsn, "command_timeout": 60, "ssl": ssl_ctx}
                if "6543" in dsn or "pgbouncer" in dsn.lower():
                    pool_kwargs["statement_cache_size"] = 0
                self.pool = await asyncpg.create_pool(**pool_kwargs)
                log.info("Successfully connected to the PostgreSQL database.")
                
                from migrations import MigrationManager
                migration_manager = MigrationManager(self.pool)
                await migration_manager.run_migrations()

                # Defensive check for spotify_oauth_states columns on PostgreSQL
                try:
                    async with self.pool.acquire() as conn:
                        await conn.execute("ALTER TABLE spotify_oauth_states ADD COLUMN IF NOT EXISTS redirect_uri TEXT;")
                        await conn.execute("ALTER TABLE spotify_oauth_states ADD COLUMN IF NOT EXISTS return_to TEXT DEFAULT 'discord';")
                        await conn.execute("""
                            CREATE TABLE IF NOT EXISTS user_spotify_playlists (
                                id SERIAL PRIMARY KEY,
                                discord_user_id BIGINT NOT NULL,
                                spotify_playlist_id TEXT NOT NULL,
                                name TEXT NOT NULL,
                                description TEXT,
                                url TEXT NOT NULL,
                                image_url TEXT,
                                tracks_total INTEGER DEFAULT 0,
                                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                                UNIQUE(discord_user_id, spotify_playlist_id)
                            );
                        """)
                        await conn.execute("CREATE INDEX IF NOT EXISTS idx_spotify_playlists_user ON user_spotify_playlists(discord_user_id);")
                        await conn.execute("""
                            CREATE TABLE IF NOT EXISTS user_legal_acceptances (
                                discord_user_id BIGINT PRIMARY KEY,
                                policy_version TEXT NOT NULL,
                                accepted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                            );
                        """)
                        await conn.execute("ALTER TABLE user_sessions ADD COLUMN IF NOT EXISTS legal_accepted_version TEXT;")
                        await conn.execute("ALTER TABLE user_sessions ADD COLUMN IF NOT EXISTS legal_accepted_at TIMESTAMP;")
                        await conn.execute("ALTER TABLE user_preferences ADD COLUMN IF NOT EXISTS whats_new_seen_version TEXT;")
                        await conn.execute("ALTER TABLE user_preferences ADD COLUMN IF NOT EXISTS whats_new_seen_at TIMESTAMP;")
                        await conn.execute("UPDATE spotify_users SET email = NULL WHERE email IS NOT NULL;")
                        await conn.execute("DELETE FROM user_sessions WHERE expires_at < CURRENT_TIMESTAMP;")
                        await conn.execute("""
                            UPDATE spotify_users
                            SET display_name = COALESCE(user_sessions.global_name, user_sessions.username)
                            FROM user_sessions
                            WHERE spotify_users.discord_user_id = user_sessions.discord_user_id
                              AND (spotify_users.display_name IS NULL OR spotify_users.display_name = 'Spotify User' OR spotify_users.display_name LIKE 'spotify_%');
                        """)
                except Exception:
                    pass

                return
            except Exception as e:
                redacted_err = _redact_sensitive(str(e))
                log.error(f"PostgreSQL connection failed: {redacted_err}. Falling back to SQLite...")
                self.is_postgres = False

        # 2. SQLite Backend (Local standalone zero-config storage)
        self.is_postgres = False
        data_dir = os.path.join(os.path.dirname(__file__), "data")
        os.makedirs(data_dir, exist_ok=True)
        db_path = os.path.join(data_dir, "syncink_radio.db")
        
        def _init_sqlite():
            conn = sqlite3.connect(db_path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.execute("PRAGMA synchronous=NORMAL;")
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS guild_settings (
                    guild_id INTEGER PRIMARY KEY,
                    music_channel_id INTEGER,
                    dj_role_id INTEGER
                );
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS spotify_users (
                    discord_user_id INTEGER PRIMARY KEY,
                    spotify_user_id TEXT,
                    display_name TEXT,
                    email TEXT,
                    encrypted_refresh_token TEXT,
                    scope TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS spotify_oauth_states (
                    state TEXT PRIMARY KEY,
                    discord_user_id INTEGER NOT NULL,
                    code_verifier TEXT NOT NULL,
                    redirect_uri TEXT,
                    return_to TEXT DEFAULT 'discord',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS user_sessions (
                    session_id TEXT PRIMARY KEY,
                    discord_user_id INTEGER NOT NULL,
                    username TEXT,
                    discriminator TEXT,
                    avatar TEXT,
                    access_token TEXT,
                    refresh_token TEXT,
                    expires_at TIMESTAMP,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS user_favorites (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    discord_user_id INTEGER NOT NULL,
                    item_type TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    subtitle TEXT,
                    image_url TEXT,
                    url TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(discord_user_id, item_type, item_id)
                );
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS listening_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER,
                    discord_user_id INTEGER,
                    track_title TEXT NOT NULL,
                    track_author TEXT,
                    track_url TEXT,
                    duration INTEGER DEFAULT 0,
                    platform TEXT DEFAULT 'youtube',
                    thumbnail_url TEXT,
                    played_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS user_preferences (
                    discord_user_id INTEGER PRIMARY KEY,
                    timezone TEXT DEFAULT 'UTC',
                    language TEXT DEFAULT 'en',
                    private_listening INTEGER DEFAULT 0,
                    theme TEXT DEFAULT 'dark',
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS user_playlists (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    discord_user_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    description TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS user_playlist_tracks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    playlist_id INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    author TEXT,
                    url TEXT NOT NULL,
                    duration INTEGER DEFAULT 0,
                    thumbnail TEXT,
                    platform TEXT DEFAULT 'youtube',
                    position INTEGER DEFAULT 0,
                    added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY(playlist_id) REFERENCES user_playlists(id) ON DELETE CASCADE
                );
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS user_spotify_playlists (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    discord_user_id INTEGER NOT NULL,
                    spotify_playlist_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    description TEXT,
                    url TEXT NOT NULL,
                    image_url TEXT,
                    tracks_total INTEGER DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(discord_user_id, spotify_playlist_id)
                );
            """)
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_spotify_playlists_user ON user_spotify_playlists(discord_user_id);")

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS user_filter_presets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    discord_user_id INTEGER NOT NULL,
                    preset_name TEXT NOT NULL,
                    params_json TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(discord_user_id, preset_name)
                );
            """)
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_filter_presets_user ON user_filter_presets(discord_user_id);")

            # Ensure all columns exist on guild_settings
            cursor.execute("PRAGMA table_info(guild_settings);")
            existing_cols = {col[1] for col in cursor.fetchall()}
            desired_cols = {
                "default_voice_channel_id": "INTEGER",
                "max_volume": "INTEGER DEFAULT 100",
                "autoplay_enabled": "INTEGER DEFAULT 1",
                "is_247": "INTEGER DEFAULT 0",
                "announcements_enabled": "INTEGER DEFAULT 1",
                "playback_notifications": "INTEGER DEFAULT 1",
                "server_language": "TEXT DEFAULT 'en'",
                "preferred_radio_country": "TEXT DEFAULT 'India'",
                "audia_genre": "TEXT",
                "audia_mood": "TEXT",
                "active_filter": "TEXT DEFAULT 'off'",
                "active_filter_params": "TEXT",
            }
            for col_name, col_type in desired_cols.items():
                if col_name not in existing_cols:
                    try:
                        cursor.execute(f"ALTER TABLE guild_settings ADD COLUMN {col_name} {col_type};")
                    except Exception:
                        pass

            # Upgrade spotify_oauth_states if columns are missing
            cursor.execute("PRAGMA table_info(spotify_oauth_states);")
            oauth_cols = {col[1] for col in cursor.fetchall()}
            for col_name, col_type in [("redirect_uri", "TEXT"), ("return_to", "TEXT DEFAULT 'discord'")]:
                if col_name not in oauth_cols:
                    try:
                        cursor.execute(f"ALTER TABLE spotify_oauth_states ADD COLUMN {col_name} {col_type};")
                    except Exception:
                        pass

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS user_legal_acceptances (
                    discord_user_id INTEGER PRIMARY KEY,
                    policy_version TEXT NOT NULL,
                    accepted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)

            cursor.execute("PRAGMA table_info(user_sessions);")
            session_cols = {col[1] for col in cursor.fetchall()}
            for col_name, col_type in [("legal_accepted_version", "TEXT"), ("legal_accepted_at", "TIMESTAMP")]:
                if col_name not in session_cols:
                    try:
                        cursor.execute(f"ALTER TABLE user_sessions ADD COLUMN {col_name} {col_type};")
                    except Exception:
                        pass

            cursor.execute("PRAGMA table_info(user_preferences);")
            pref_cols = {col[1] for col in cursor.fetchall()}
            for col_name, col_type in [("whats_new_seen_version", "TEXT"), ("whats_new_seen_at", "TIMESTAMP")]:
                if col_name not in pref_cols:
                    try:
                        cursor.execute(f"ALTER TABLE user_preferences ADD COLUMN {col_name} {col_type};")
                    except Exception:
                        pass

            # Purge legacy stored Spotify emails and expired dashboard sessions
            try:
                cursor.execute("UPDATE spotify_users SET email = NULL WHERE email IS NOT NULL;")
            except Exception:
                pass
            try:
                cursor.execute("DELETE FROM user_sessions WHERE expires_at < CURRENT_TIMESTAMP;")
            except Exception:
                pass

            cursor.execute("CREATE INDEX IF NOT EXISTS idx_history_user ON listening_history(discord_user_id);")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_history_played_at ON listening_history(played_at);")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_history_guild ON listening_history(guild_id);")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_favorites_user ON user_favorites(discord_user_id);")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_playlists_user ON user_playlists(discord_user_id);")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_playlist_tracks ON user_playlist_tracks(playlist_id);")

            # Auto-heal display names from user_sessions if available
            try:
                cursor.execute("""
                    UPDATE spotify_users
                    SET display_name = (
                        SELECT COALESCE(global_name, username)
                        FROM user_sessions
                        WHERE user_sessions.discord_user_id = spotify_users.discord_user_id
                        LIMIT 1
                    )
                    WHERE (display_name IS NULL OR display_name = 'Spotify User' OR display_name LIKE 'spotify_%')
                      AND EXISTS (
                        SELECT 1 FROM user_sessions WHERE user_sessions.discord_user_id = spotify_users.discord_user_id
                      );
                """)
            except Exception:
                pass

            conn.commit()
            return conn

        self._sqlite_conn = await asyncio.to_thread(_init_sqlite)
        log.info(f"Initialized local SQLite database at {db_path}.")

    def _convert_query_to_sqlite(self, query: str) -> str:
        """Converts PostgreSQL $1, $2 parameter placeholders to SQLite ?1, ?2 placeholders."""
        return re.sub(r"\$(\d+)", lambda m: f"?{m.group(1)}", query)

    async def fetch(self, query: str, *args) -> List[Any]:
        await self.ensure_connected()
        if self.is_postgres:
            try:
                async with self.pool.acquire() as conn:
                    return await conn.fetch(query, *args)
            except Exception as e:
                redacted_err = _redact_sensitive(str(e))
                log.error(f"DB Fetch Error: {redacted_err}")
                raise DatabaseError(redacted_err)
        else:
            q = self._convert_query_to_sqlite(query)
            if self._sqlite_lock is None:
                self._sqlite_lock = asyncio.Lock()
            def _run():
                cur = self._sqlite_conn.cursor()
                cur.execute(q, args)
                rows = cur.fetchall()
                return [SQLiteRecord(dict(r)) for r in rows]
            async with self._sqlite_lock:
                return await asyncio.to_thread(_run)

    async def fetchrow(self, query: str, *args) -> Optional[Any]:
        await self.ensure_connected()
        if self.is_postgres:
            try:
                async with self.pool.acquire() as conn:
                    return await conn.fetchrow(query, *args)
            except Exception as e:
                redacted_err = _redact_sensitive(str(e))
                log.error(f"DB FetchRow Error: {redacted_err}")
                raise DatabaseError(redacted_err)
        else:
            q = self._convert_query_to_sqlite(query)
            if self._sqlite_lock is None:
                self._sqlite_lock = asyncio.Lock()
            def _run():
                cur = self._sqlite_conn.cursor()
                cur.execute(q, args)
                row = cur.fetchone()
                return SQLiteRecord(dict(row)) if row else None
            async with self._sqlite_lock:
                return await asyncio.to_thread(_run)

    async def fetchval(self, query: str, *args) -> Optional[Any]:
        await self.ensure_connected()
        if self.is_postgres:
            try:
                async with self.pool.acquire() as conn:
                    return await conn.fetchval(query, *args)
            except Exception as e:
                redacted_err = _redact_sensitive(str(e))
                log.error(f"DB FetchVal Error: {redacted_err}")
                raise DatabaseError(redacted_err)
        else:
            row = await self.fetchrow(query, *args)
            if row:
                vals = list(row.values())
                return vals[0] if vals else None
            return None

    async def execute(self, query: str, *args) -> str:
        await self.ensure_connected()
        if self.is_postgres:
            try:
                async with self.pool.acquire() as conn:
                    return await conn.execute(query, *args)
            except Exception as e:
                redacted_err = _redact_sensitive(str(e))
                log.error(f"DB Execute Error: {redacted_err}")
                raise DatabaseError(redacted_err)
        else:
            q = self._convert_query_to_sqlite(query)
            if self._sqlite_lock is None:
                self._sqlite_lock = asyncio.Lock()
            def _run():
                cur = self._sqlite_conn.cursor()
                cur.execute(q, args)
                self._sqlite_conn.commit()
                return "SUCCESS"
            async with self._sqlite_lock:
                return await asyncio.to_thread(_run)

    async def close(self):
        if self.is_postgres and self.pool:
            try:
                await self.pool.close()
            except Exception:
                pass
        if self._sqlite_conn:
            try:
                self._sqlite_conn.close()
            except Exception:
                pass
        log.info("Database connection closed cleanly.")

db = DatabaseManager()
