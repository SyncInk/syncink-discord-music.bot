import json
import os
import time
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp.test_utils import AioHTTPTestCase

from database import db
from services.autoplay_service import PROFILES_FILE, AutoPlayService
from services.music_service import MusicService, Track
from services.release_config import (
    BOT_INVITE_PERMISSIONS,
    LEGAL_POLICY_VERSION,
    WHATS_NEW_VERSION,
    get_bot_invite_url,
    get_whats_new_payload,
)
from services.spotify.auth import SpotifyUserAuthManager
from services.web import api as web_api_mod
from services.web.auth import DashboardAuthManager
from services.web.server import UnifiedWebServer


class TestLegalWhatsNewAndDeletion(AioHTTPTestCase):
    TEST_UID = 777000111222333444
    OTHER_UID = 777000111222333999

    async def setUpAsync(self):
        await super().setUpAsync()
        await db.connect()
        await self._wipe_test_uid(self.TEST_UID)
        await self._wipe_test_uid(self.OTHER_UID)

    async def tearDownAsync(self):
        await self._wipe_test_uid(self.TEST_UID)
        await self._wipe_test_uid(self.OTHER_UID)
        MusicService.get_instance().queues.pop(999111222, None)
        await db.close()
        await super().tearDownAsync()

    async def _wipe_test_uid(self, uid: int):
        for q in (
            "DELETE FROM user_playlist_tracks WHERE playlist_id IN (SELECT id FROM user_playlists WHERE discord_user_id = $1)",
            "DELETE FROM user_playlists WHERE discord_user_id = $1",
            "DELETE FROM user_favorites WHERE discord_user_id = $1",
            "DELETE FROM user_spotify_playlists WHERE discord_user_id = $1",
            "DELETE FROM spotify_users WHERE discord_user_id = $1",
            "DELETE FROM spotify_oauth_states WHERE discord_user_id = $1",
            "DELETE FROM listening_history WHERE discord_user_id = $1",
            "DELETE FROM user_filter_presets WHERE discord_user_id = $1",
            "DELETE FROM user_preferences WHERE discord_user_id = $1",
            "DELETE FROM user_legal_acceptances WHERE discord_user_id = $1",
            "DELETE FROM user_sessions WHERE discord_user_id = $1",
        ):
            await db.execute(q, uid)
        AutoPlayService.get_instance()._profiles.pop(uid, None)
        AutoPlayService.get_instance().save_profiles()
        SpotifyUserAuthManager.get_instance()._user_tokens.pop(uid, None)

    async def get_application(self):
        mock_bot = MagicMock()
        mock_bot.user = MagicMock()
        mock_bot.user.id = 1500567606648897819
        mock_bot.user.name = "SyncInk Radio"

        mock_guild = MagicMock()
        mock_guild.id = 999111222
        mock_guild.name = "Real Discord Guild"
        mock_guild.icon = None
        mock_guild.owner_id = self.TEST_UID
        mock_guild.member_count = 42
        mock_guild.voice_client = None
        mock_guild.get_member = lambda uid: (
            SimpleNamespace(id=uid, guild_permissions=SimpleNamespace(administrator=False, manage_guild=True), roles=[], voice=None)
            if uid == self.TEST_UID
            else None
        )

        mock_bot.guilds = [mock_guild]
        mock_bot.get_guild = lambda gid: mock_guild if gid == 999111222 else None
        server = UnifiedWebServer(port=8080, host="127.0.0.1", bot=mock_bot)
        return server.app

    async def test_01_release_config_permissions_and_policy_pages(self):
        self.assertEqual(BOT_INVITE_PERMISSIONS, 37055488)
        self.assertIn("permissions=37055488", get_bot_invite_url())
        self.assertNotIn("permissions=8", get_bot_invite_url())

        wn = get_whats_new_payload()
        self.assertEqual(wn["version"], WHATS_NEW_VERSION)
        self.assertLessEqual(len(wn["items"]), 4)
        blob = json.dumps(wn).lower()
        self.assertNotIn("least-privilege", blob)
        self.assertNotIn("faders", blob)
        self.assertNotIn("2.6", wn["title"])
        self.assertIn("14 audio filters", blob)
        self.assertNotIn("15 presets", blob)

        priv = await (await self.client.request("GET", "/privacy")).text()
        self.assertIn("December 17, 2026", priv)
        self.assertIn("support@syncink.site", priv)
        self.assertIn("30 days", priv)
        self.assertIn("Delete All My Data", priv)
        self.assertIn("user_legal_acceptances", priv)
        self.assertIn("user_filter_presets", priv)
        self.assertIn("syncink_session", priv)
        self.assertIn("7 days", priv)

        terms = await (await self.client.request("GET", "/terms")).text()
        self.assertIn("December 17, 2026", terms)
        self.assertIn("13 years old", terms)
        self.assertIn("support@syncink.site", terms)
        self.assertIn("does not keep audio files", terms)
        self.assertNotIn("redistribute", terms.lower())

        guide = await (await self.client.request("GET", "/guide")).text()
        self.assertIn("permissions=37055488", guide)
        self.assertNotIn("permissions=8", guide)
        self.assertIn("/filter", guide)
        self.assertIn("Mobile Clarity", guide)
        self.assertIn("Best with headphones", guide)
        self.assertIn("14 audio filters", guide)
        self.assertNotIn("15 presets", guide)
        self.assertNotIn("15 sound presets", guide)
        self.assertIn("/spotify mytop", guide)
        self.assertIn("/spotify playlists", guide)
        self.assertIn("?lyric", guide)
        self.assertNotIn("?fixmusic", guide)

        faq = await (await self.client.request("GET", "/faq")).text()
        self.assertIn("14 audio filters", faq)
        self.assertNotIn("15 built-in presets", faq)
        for expected_filter in (
            "/filter",
            "Mobile Clarity",
            "Spatial 8D",
            "Concert Hall",
            "Live Arena",
            "Studio Master",
            "Deep Bass",
            "Crystal Vocals",
            "Vocal Reduction",
            "Lo-Fi Lounge",
            "Nightfall",
            "Slowed Reverie",
            "Vintage Vinyl",
            "Cinematic",
            "Underwater",
            "Custom Studio",
        ):
            self.assertIn(expected_filter, faq)

    async def test_02_new_user_terms_gate_decline_and_api_enforcement(self):
        auth_mgr = DashboardAuthManager.get_instance()
        sid = await auth_mgr.create_session(
            {"id": str(self.TEST_UID), "username": "NewTester", "discriminator": "0", "avatar": None},
            {"access_token": "tok_new", "expires_in": 604800},
        )
        hdrs = {"Cookie": f"syncink_session={sid}"}

        # /api/auth/me shows unaccepted Terms state
        me_res = await self.client.request("GET", "/api/auth/me", headers=hdrs)
        self.assertEqual(me_res.status, 200)
        me = await me_res.json()
        self.assertTrue(me["authenticated"])
        self.assertFalse(me["legal"]["accepted"])
        self.assertTrue(me["legal"]["needs_acceptance"])
        self.assertEqual(me["legal"]["policy_version"], LEGAL_POLICY_VERSION)

        # Policy/guide/faq/status pages stay readable without accepting Terms
        for public_path in ("/privacy", "/terms", "/guide", "/faq", "/status"):
            p_res = await self.client.request("GET", public_path, headers=hdrs)
            self.assertEqual(p_res.status, 200)

        # Protected REST endpoints reject direct API calls with 403 TERMS_ACCEPTANCE_REQUIRED
        for method, path, body in (
            ("GET", "/api/servers", None),
            ("GET", "/api/user/preferences", None),
            ("GET", "/api/history", None),
            ("GET", "/api/analytics", None),
            ("GET", "/api/spotify/playlists", None),
            ("GET", "/api/servers/999111222/filters", None),
            ("GET", "/api/library/favorites", None),
            ("GET", "/api/playlists", None),
            ("GET", "/api/lyrics?guild_id=999111222", None),
        ):
            r = await self.client.request(method, path, headers=hdrs, json=body)
            self.assertEqual(r.status, 403, f"Expected 403 for {method} {path}, got {r.status}")
            payload = await r.json()
            self.assertEqual(payload.get("code"), "TERMS_ACCEPTANCE_REQUIRED")

        # WebSocket subscribe also enforces Terms acceptance
        ws = await self.client.ws_connect("/ws", headers=hdrs)
        await ws.receive_json()  # connected
        await ws.send_json({"type": "subscribe", "guild_id": 999111222})
        ws_err = await ws.receive_json()
        self.assertEqual(ws_err.get("event"), "error")
        self.assertEqual(ws_err.get("code"), "TERMS_ACCEPTANCE_REQUIRED")
        await ws.close()

        # Declining Terms signs user out and removes session from DB
        dec = await self.client.request("POST", "/api/legal/decline", headers=hdrs)
        self.assertEqual(dec.status, 200)
        dec_json = await dec.json()
        self.assertFalse(dec_json["authenticated"])
        self.assertIsNone(await auth_mgr.get_session(sid))

        # Re-login and test checkbox validation + acceptance persistence
        sid2 = await auth_mgr.create_session(
            {"id": str(self.TEST_UID), "username": "NewTester", "discriminator": "0", "avatar": None},
            {"access_token": "tok_new2", "expires_in": 604800},
        )
        hdrs2 = {"Cookie": f"syncink_session={sid2}"}
        bad_acc = await self.client.request("POST", "/api/legal/accept", headers=hdrs2, json={"accepted": False})
        self.assertEqual(bad_acc.status, 400)

        acc = await self.client.request(
            "POST",
            "/api/legal/accept",
            headers=hdrs2,
            json={"accepted": True, "policy_version": LEGAL_POLICY_VERSION},
        )
        self.assertEqual(acc.status, 200)
        acc_json = await acc.json()
        self.assertTrue(acc_json["success"])
        self.assertTrue(acc_json["legal"]["accepted"])

        row = await db.fetchrow("SELECT discord_user_id, policy_version, accepted_at FROM user_legal_acceptances WHERE discord_user_id = $1", self.TEST_UID)
        self.assertIsNotNone(row)
        self.assertEqual(row["policy_version"], LEGAL_POLICY_VERSION)
        self.assertIsNotNone(row["accepted_at"])

        # Returning user with a brand-new session does NOT need to re-accept for the same version
        sid3 = await auth_mgr.create_session(
            {"id": str(self.TEST_UID), "username": "NewTester", "discriminator": "0", "avatar": None},
            {"access_token": "tok_new3", "expires_in": 604800},
        )
        me3 = await (await self.client.request("GET", "/api/auth/me", headers={"Cookie": f"syncink_session={sid3}"})).json()
        self.assertTrue(me3["legal"]["accepted"])
        self.assertFalse(me3["legal"]["needs_acceptance"])

        # Version bump triggers re-acceptance across /api/auth/me and API endpoints
        with patch.object(web_api_mod, "LEGAL_POLICY_VERSION", "2027-01-15"):
            me_bumped = await (await self.client.request("GET", "/api/auth/me", headers={"Cookie": f"syncink_session={sid3}"})).json()
            self.assertFalse(me_bumped["legal"]["accepted"])
            self.assertTrue(me_bumped["legal"]["needs_acceptance"])
            srv_blocked = await self.client.request("GET", "/api/servers", headers={"Cookie": f"syncink_session={sid3}"})
            self.assertEqual(srv_blocked.status, 403)

    async def test_03_whats_new_and_expired_sessions(self):
        auth_mgr = DashboardAuthManager.get_instance()
        sid = await auth_mgr.create_session(
            {"id": str(self.TEST_UID), "username": "WnTester", "discriminator": "0", "avatar": None},
            {"access_token": "tok_wn", "expires_in": 99999999},  # capped to 7 days
        )
        sess = await auth_mgr.get_session(sid)
        self.assertIsNotNone(sess)
        hdrs = {"Cookie": f"syncink_session={sid}"}

        me1 = await (await self.client.request("GET", "/api/auth/me", headers=hdrs)).json()
        self.assertFalse(me1["whats_new"]["seen"])

        seen_res = await self.client.request("POST", "/api/whats-new/seen", headers=hdrs, json={"version": WHATS_NEW_VERSION})
        self.assertEqual(seen_res.status, 200)

        me2 = await (await self.client.request("GET", "/api/auth/me", headers=hdrs)).json()
        self.assertTrue(me2["whats_new"]["seen"])
        self.assertEqual(me2["whats_new"]["seen_version"], WHATS_NEW_VERSION)

        with patch.object(web_api_mod, "WHATS_NEW_VERSION", "2.7.0"):
            me_next = await (await self.client.request("GET", "/api/auth/me", headers=hdrs)).json()
            self.assertFalse(me_next["whats_new"]["seen"])

        # Expired session is rejected & cleaned up
        past_ts = (datetime.utcnow() - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
        await db.execute("UPDATE user_sessions SET expires_at = $1 WHERE session_id = $2", past_ts, sid)
        me_exp = await (await self.client.request("GET", "/api/auth/me", headers=hdrs)).json()
        self.assertFalse(me_exp["authenticated"])
        self.assertIsNone(await auth_mgr.get_session(sid))

    async def test_04_demo_mode_isolation_and_terms_gate(self):
        # 1. Start demo session -> must NOT be admin, must require Terms acceptance
        demo_res = await self.client.request("POST", "/api/auth/demo")
        self.assertEqual(demo_res.status, 200)
        demo_cookie = demo_res.cookies.get("syncink_session")
        self.assertIsNotNone(demo_cookie)
        self.assertEqual(int(demo_cookie["max-age"]), 7 * 86400)
        demo_data = await demo_res.json()
        self.assertFalse(demo_data["user"]["is_admin"])
        self.assertNotIn("email", demo_data["user"])
        self.assertFalse(demo_data["legal"]["accepted"])

        hdrs = {"Cookie": f"syncink_session={demo_cookie.value}"}

        # Before Terms acceptance, Demo Mode cannot even inspect synthetic 110000* guild or real guilds
        self.assertEqual((await self.client.request("GET", "/api/servers/110000000000000001", headers=hdrs)).status, 403)
        self.assertEqual((await self.client.request("GET", "/api/servers/999111222", headers=hdrs)).status, 403)

        # Accept Terms as Demo session
        acc = await self.client.request("POST", "/api/legal/accept", headers=hdrs, json={"accepted": True})
        self.assertEqual(acc.status, 200)

        # Synthetic demo server now works, real guild endpoints remain strictly 403
        self.assertEqual((await self.client.request("GET", "/api/servers/110000000000000001", headers=hdrs)).status, 200)
        srv_res = await self.client.request("GET", "/api/servers", headers=hdrs)
        self.assertEqual(srv_res.status, 200)
        srv_ids = {s["id"] for s in (await srv_res.json())["servers"]}
        self.assertNotIn("999111222", srv_ids)

        for real_method, real_path, real_json in (
            ("GET", "/api/servers/999111222", None),
            ("POST", "/api/servers/999111222/control", {"action": "pause"}),
            ("GET", "/api/servers/999111222/settings", None),
            ("POST", "/api/servers/999111222/settings", {"max_volume": 50}),
            ("GET", "/api/servers/999111222/filters", None),
            ("GET", "/api/lyrics?guild_id=999111222", None),
            ("POST", "/api/radio/tune", {"guild_id": "999111222", "url": "https://stream.example/a.mp3", "station_name": "X"}),
        ):
            r = await self.client.request(real_method, real_path, headers=hdrs, json=real_json)
            self.assertEqual(r.status, 403, f"Demo escaped to {real_method} {real_path} ({r.status})")

        # Demo history/analytics never read real guild history
        await db.execute(
            "INSERT INTO listening_history (guild_id, discord_user_id, track_title, track_author, track_url, duration, platform) VALUES ($1, $2, $3, $4, $5, $6, $7)",
            999111222, self.OTHER_UID, "PrivateRealGuildSecretSong", "SecretArtist", "https://example.com/s", 180, "youtube",
        )
        h_demo = await (await self.client.request("GET", "/api/history?guild_id=999111222", headers=hdrs)).json()
        titles = {item["track_title"] for item in h_demo.get("history", [])}
        self.assertNotIn("PrivateRealGuildSecretSong", titles)

        # Second brand-new demo visitor in new session must still accept Terms again
        await self.client.request("POST", "/api/auth/logout", headers=hdrs)
        demo2 = await (await self.client.request("POST", "/api/auth/demo")).json()
        self.assertFalse(demo2["legal"]["accepted"])

    async def test_05_clear_history_spotify_disconnect_and_playlist_ownership(self):
        auth_mgr = DashboardAuthManager.get_instance()
        sid = await auth_mgr.create_session(
            {"id": str(self.TEST_UID), "username": "PrivacyTester", "discriminator": "0", "avatar": None},
            {"access_token": "tok_priv", "expires_in": 3600},
        )
        hdrs = {"Cookie": f"syncink_session={sid}"}
        await self.client.request("POST", "/api/legal/accept", headers=hdrs, json={"accepted": True})

        # 1. Seed SQL listening_history + Audia AI listening stats + explicit block & focus + active queue history
        await db.execute(
            "INSERT INTO listening_history (guild_id, discord_user_id, track_title, track_author, track_url, duration, platform) VALUES ($1, $2, $3, $4, $5, $6, $7)",
            999111222, self.TEST_UID, "Cleared Song", "Test Singer", "https://example.com/1", 200, "youtube",
        )
        ap = AutoPlayService.get_instance()
        prof = ap.get_user_profile(self.TEST_UID)
        prof.recently_played.append({"title": "Cleared Song", "artist": "Test Singer", "timestamp": time.time()})
        prof.memorized_tracks.append({"title": "Cleared Song", "artist": "Test Singer", "play_count": 3})
        prof.track_play_counts["cleared song::test singer"] = 3
        prof.artist_play_counts["Test Singer"] = 3
        prof.total_listened = 3
        prof.completed_listens = 2
        prof.total_listen_seconds = 400.0
        prof.artist_affinity["Test Singer"] = 6.0
        prof.genre_affinity["Bollywood Romantic"] = 4.0
        prof.blocked_artists = ["blockedband"]
        prof.artist_affinity["blockedband"] = -10.0
        prof.manual_genre = "Lo-Fi"
        ap.save_profiles()

        q = MusicService.get_instance().get_queue(999111222)
        q.history.append(Track(
            title="Cleared Song", clean_title="Cleared Song", author="Test Singer", duration=200,
            url="u", stream_url="s", thumbnail="", platform="youtube", requested_by=SimpleNamespace(id=self.TEST_UID),
        ))

        clr = await self.client.request("POST", "/api/history/clear", headers=hdrs)
        self.assertEqual(clr.status, 200)

        sql_cnt = await db.fetchval("SELECT COUNT(*) FROM listening_history WHERE discord_user_id = $1", self.TEST_UID)
        self.assertEqual(sql_cnt, 0)
        self.assertEqual(prof.recently_played, [])
        self.assertEqual(prof.memorized_tracks, [])
        self.assertEqual(prof.track_play_counts, {})
        self.assertEqual(prof.total_listened, 0)
        self.assertEqual(prof.completed_listens, 0)
        self.assertEqual(prof.genre_affinity, {})
        self.assertNotIn("Test Singer", prof.artist_affinity)
        self.assertEqual(prof.blocked_artists, ["blockedband"])
        self.assertEqual(prof.artist_affinity.get("blockedband"), -10.0)
        self.assertEqual(prof.manual_genre, "Lo-Fi")
        self.assertEqual(len(q.history), 0)

        # 2. Spotify disconnect purges spotify_users + user_spotify_playlists + spotify_oauth_states, and no user-read-email scope
        self.assertNotIn("user-read-email", SpotifyUserAuthManager.DEFAULT_SCOPES)
        await db.execute(
            "INSERT INTO spotify_users (discord_user_id, spotify_user_id, display_name, email, encrypted_refresh_token, scope) VALUES ($1, $2, $3, NULL, $4, $5)",
            self.TEST_UID, "sp_test", "PrivacyTester", "enc_tok", "user-read-private",
        )
        await db.execute(
            "INSERT INTO user_spotify_playlists (discord_user_id, spotify_playlist_id, name, url) VALUES ($1, $2, $3, $4)",
            self.TEST_UID, "sp_pl_1", "Saved Mix", "https://open.spotify.com/playlist/sp_pl_1",
        )
        await db.execute(
            "INSERT INTO spotify_oauth_states (state, discord_user_id, code_verifier) VALUES ($1, $2, $3)",
            "state_test_123", self.TEST_UID, "verif_123",
        )
        disc = await self.client.request("POST", "/api/spotify/disconnect", headers=hdrs)
        self.assertEqual(disc.status, 200)
        self.assertEqual(await db.fetchval("SELECT COUNT(*) FROM spotify_users WHERE discord_user_id = $1", self.TEST_UID), 0)
        self.assertEqual(await db.fetchval("SELECT COUNT(*) FROM user_spotify_playlists WHERE discord_user_id = $1", self.TEST_UID), 0)
        self.assertEqual(await db.fetchval("SELECT COUNT(*) FROM spotify_oauth_states WHERE discord_user_id = $1", self.TEST_UID), 0)

        # 3. Playlist ownership check prevents reading/modifying another user's playlist
        await db.execute("INSERT INTO user_playlists (discord_user_id, name) VALUES ($1, $2)", self.OTHER_UID, "OtherUserPrivatePlaylist")
        other_pl = await db.fetchrow("SELECT id FROM user_playlists WHERE discord_user_id = $1", self.OTHER_UID)
        pid = other_pl["id"]
        self.assertEqual((await self.client.request("GET", f"/api/playlists/{pid}/tracks", headers=hdrs)).status, 404)
        self.assertEqual((await self.client.request("POST", f"/api/playlists/{pid}/tracks", headers=hdrs, json={"title": "Injected"})).status, 404)

    async def test_06_full_account_data_deletion_with_test_account(self):
        auth_mgr = DashboardAuthManager.get_instance()
        sid = await auth_mgr.create_session(
            {"id": str(self.TEST_UID), "username": "DeleteMeTester", "discriminator": "0", "avatar": None},
            {"access_token": "tok_del", "expires_in": 3600},
        )
        hdrs = {"Cookie": f"syncink_session={sid}"}
        await self.client.request("POST", "/api/legal/accept", headers=hdrs, json={"accepted": True})

        # Populate all remaining user tables + JSON + RAM caches
        await db.execute("INSERT INTO user_playlists (discord_user_id, name) VALUES ($1, $2)", self.TEST_UID, "My Mix")
        pl = await db.fetchrow("SELECT id FROM user_playlists WHERE discord_user_id = $1", self.TEST_UID)
        await db.execute(
            "INSERT INTO user_playlist_tracks (playlist_id, title, author, url, duration, thumbnail, platform) VALUES ($1, $2, $3, $4, $5, $6, $7)",
            pl["id"], "DelTrack", "DelArtist", "https://example.com/t", 120, "", "youtube",
        )
        await db.execute(
            "INSERT INTO user_favorites (discord_user_id, item_type, item_id, title) VALUES ($1, $2, $3, $4)",
            self.TEST_UID, "song", "fav_1", "Fav Song",
        )
        await db.execute(
            "INSERT INTO user_spotify_playlists (discord_user_id, spotify_playlist_id, name, url) VALUES ($1, $2, $3, $4)",
            self.TEST_UID, "sp_del", "SP Mix", "https://open.spotify.com/playlist/sp_del",
        )
        await db.execute(
            "INSERT INTO spotify_users (discord_user_id, spotify_user_id, display_name, email, encrypted_refresh_token, scope) VALUES ($1, $2, $3, NULL, $4, $5)",
            self.TEST_UID, "sp_del_u", "DeleteMeTester", "enc_rt", "user-read-private",
        )
        await db.execute(
            "INSERT INTO spotify_oauth_states (state, discord_user_id, code_verifier) VALUES ($1, $2, $3)",
            "del_state_999", self.TEST_UID, "verif",
        )
        await db.execute(
            "INSERT INTO listening_history (guild_id, discord_user_id, track_title, track_author, track_url, duration, platform) VALUES ($1, $2, $3, $4, $5, $6, $7)",
            999111222, self.TEST_UID, "DelHistory", "HistArtist", "https://example.com/h", 190, "youtube",
        )
        await db.execute(
            "INSERT INTO user_filter_presets (discord_user_id, preset_name, params_json) VALUES ($1, $2, $3)",
            self.TEST_UID, "Warm", '{"bass":4}',
        )
        await db.execute(
            "INSERT INTO user_preferences (discord_user_id, timezone, whats_new_seen_version) VALUES ($1, $2, $3)",
            self.TEST_UID, "Asia/Kolkata", WHATS_NEW_VERSION,
        )

        ap = AutoPlayService.get_instance()
        prof = ap.get_user_profile(self.TEST_UID)
        prof.blocked_artists.append("deleted_block")
        ap.save_profiles()

        req_member = SimpleNamespace(id=self.TEST_UID, display_name="DeleteMeTester")
        ms = MusicService.get_instance()
        q = ms.get_queue(999111222)
        q.current_track = Track(title="Playing", clean_title="Playing", author="Artist", duration=180, url="u", stream_url="s", thumbnail="", platform="youtube", requested_by=req_member)
        q.tracks.append(Track(title="Queued", clean_title="Queued", author="Artist", duration=180, url="u2", stream_url="s2", thumbnail="", platform="youtube", requested_by=req_member))
        q.history.append(Track(title="Past", clean_title="Past", author="Artist", duration=180, url="u3", stream_url="s3", thumbnail="", platform="youtube", requested_by=req_member))
        q.last_autoplay_meta = {"user_id": self.TEST_UID, "reason": "test"}

        # Missing confirmation -> 400
        bad_del = await self.client.request("DELETE", "/api/user/data", headers=hdrs, json={"confirmation": "nope"})
        self.assertEqual(bad_del.status, 400)

        # Confirmed deletion -> wipes every SQL table, JSON file, RAM caches, and session
        task_started_before_delete = time.time() - 0.5
        del_res = await self.client.request("DELETE", "/api/user/data", headers=hdrs, json={"confirmation": "DELETE"})
        self.assertEqual(del_res.status, 200)
        del_json = await del_res.json()
        self.assertTrue(del_json["success"])

        # All 11 tables must have 0 records for TEST_UID
        self.assertEqual(await db.fetchval("SELECT COUNT(*) FROM user_playlist_tracks WHERE playlist_id = $1", pl["id"]), 0)
        for tbl in (
            "user_playlists",
            "user_favorites",
            "user_spotify_playlists",
            "spotify_users",
            "spotify_oauth_states",
            "listening_history",
            "user_filter_presets",
            "user_preferences",
            "user_legal_acceptances",
            "user_sessions",
        ):
            cnt = await db.fetchval(f"SELECT COUNT(*) FROM {tbl} WHERE discord_user_id = $1", self.TEST_UID)
            self.assertEqual(cnt, 0, f"Table {tbl} still contains rows for deleted user!")

        # JSON profile file no longer contains TEST_UID
        self.assertNotIn(self.TEST_UID, ap._profiles)
        with open(PROFILES_FILE, "r", encoding="utf-8") as f:
            on_disk = json.load(f)
        self.assertNotIn(str(self.TEST_UID), on_disk)

        # Active queue requester refs were stripped so cached/playing tracks cannot recreate user rows
        self.assertIsNone(q.current_track.requested_by)
        self.assertIsNone(q.tracks[0].requested_by)
        self.assertEqual(len(q.history), 0)
        self.assertIsNone(q.last_autoplay_meta)
        self.assertTrue(ap.is_user_deleted_since(self.TEST_UID, task_started_before_delete))
        self.assertIsNone(await auth_mgr.get_session(sid))


if __name__ == "__main__":
    unittest.main()
