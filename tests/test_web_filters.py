import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock

from aiohttp.test_utils import AioHTTPTestCase
from database import db
from services.filter_config import get_dashboard_filter_catalog, build_filter_graph, normalize_custom_params
from services.filter_service import FilterService
from services.music_service import MusicService, Track
from services.settings_service import SettingsService
from services.web.auth import DashboardAuthManager
from services.web.server import UnifiedWebServer
from services.web.websocket import DashboardWebSocketManager


class TestWebDashboardFilters(AioHTTPTestCase):
    GUILD_ID = 888444111

    async def setUpAsync(self):
        await super().setUpAsync()
        await db.connect()
        MusicService.get_instance().queues.clear()

    async def tearDownAsync(self):
        MusicService.get_instance().queues.pop(self.GUILD_ID, None)
        await db.execute("DELETE FROM guild_settings WHERE guild_id = $1", self.GUILD_ID)
        await db.execute("DELETE FROM user_filter_presets WHERE discord_user_id IN (101, 202, 303, 404, 505)")
        await db.close()
        await super().tearDownAsync()

    async def get_application(self):
        self.dj_role = SimpleNamespace(id=9001, name="DJ")
        self.vc_channel = SimpleNamespace(id=7001, name="Music VC", members=[])

        self.members_by_id = {}
        self.guild = MagicMock()
        self.guild.id = self.GUILD_ID
        self.guild.name = "Filter Test Guild"
        self.guild.icon = None
        self.guild.owner_id = 101
        self.guild.member_count = 20
        self.guild.voice_client = None
        self.guild.get_member = lambda uid: self.members_by_id.get(uid)
        self.guild.get_role = lambda rid: self.dj_role if rid == 9001 else None

        async def _fetch_member(uid):
            return self.members_by_id.get(uid)

        self.guild.fetch_member = _fetch_member

        self.bot = MagicMock()
        self.bot.user = SimpleNamespace(id=1500567606648897819, name="SyncInk Radio")
        self.bot.guilds = [self.guild]
        self.bot.get_guild = lambda gid: self.guild if gid == self.GUILD_ID else None

        async def _fake_apply_filter(guild_id, filter_id, custom_params=None):
            q = MusicService.get_instance().get_queue(guild_id)
            cur = q.current_track
            is_live = bool(cur and (getattr(cur, "is_radio", False) or getattr(cur, "is_live", False)))
            fid_saved, norm_p = await FilterService.set_guild_filter(guild_id, filter_id, custom_params)
            q.active_filter_id = fid_saved
            q.active_filter_params = norm_p
            q.filter_loaded = True
            _, eff_speed, meta = build_filter_graph(fid_saved, norm_p if fid_saved == "custom" else None, is_live_radio=is_live)
            q.active_speed = eff_speed
            return {
                "filter_id": fid_saved,
                "name": meta["name"],
                "speed": eff_speed,
                "position": 42.0 if cur and not is_live else 0.0,
                "switched_live": bool(cur and q.voice_client),
                "headphones_recommended": bool(meta.get("headphones_recommended")),
                "speed_disabled_for_live": bool(meta.get("speed_disabled_for_live")),
            }

        self.music_cog = MagicMock()
        self.music_cog.apply_filter_for_guild = _fake_apply_filter
        self.bot.get_cog = lambda name: self.music_cog if name == "Music" else None

        server = UnifiedWebServer(port=8080, host="127.0.0.1", bot=self.bot)
        return server.app

    async def _create_auth_headers(self, uid: int, username: str) -> tuple[str, dict]:
        sid = await DashboardAuthManager.get_instance().create_session(
            {"id": str(uid), "username": username},
            {"access_token": f"tok_{uid}", "expires_in": 3600},
        )
        from services.release_config import LEGAL_POLICY_VERSION
        await db.execute(
            "INSERT INTO user_legal_acceptances (discord_user_id, policy_version) VALUES ($1, $2) ON CONFLICT (discord_user_id) DO UPDATE SET policy_version = $2;",
            int(uid), LEGAL_POLICY_VERSION,
        )
        return sid, {"Cookie": f"syncink_session={sid}"}

    async def test_catalog_grouping_routes_and_svg_assets(self):
        catalog = get_dashboard_filter_catalog()
        groups = {g["title"]: [f["id"] for f in g["filters"]] for g in catalog["groups"]}
        self.assertEqual(
            groups,
            {
                "Spatial & Live": ["spatial_8d", "concert_hall", "live_arena", "cinematic"],
                "Enhance": ["studio_master", "deep_bass", "crystal_vocals", "mobile_clarity"],
                "Mood": ["lofi_lounge", "nightfall", "slowed_reverie", "vintage_vinyl", "underwater"],
                "Tools": ["vocal_reduction", "custom", "off"],
            },
        )
        self.assertEqual(len(catalog["custom_params"]), 8)

        for route in ("/filters", "/dashboard/radio/filters"):
            resp = await self.client.request("GET", route)
            self.assertEqual(resp.status, 200)
            html = await resp.text()
            self.assertIn('id="view-filters"', html)
            self.assertIn('data-view="filters"', html)
            self.assertIn("static/filter-icons/filter_custom.svg", html)
            self.assertIn("app-viewport", html)
            self.assertNotIn("flex h-screen", html)
            self.assertIn('id="filters-eq-curve-svg"', html)
            self.assertIn('id="filters-studio-action-bar"', html)

        # Every single one of the 16 filter SVGs is served at both root and subpath
        for grp in catalog["groups"]:
            for item in grp["filters"]:
                for prefix in ("", "/dashboard/radio"):
                    svg_resp = await self.client.request("GET", f"{prefix}/{item['svg_url']}")
                    self.assertEqual(svg_resp.status, 200, f"Missing asset: {prefix}/{item['svg_url']}")
                    body = await svg_resp.text()
                    self.assertIn("<svg", body)

        # CSS mobile touch-action & dynamic viewport guarantees in style.css
        css_resp = await self.client.request("GET", "/static/style.css")
        self.assertEqual(css_resp.status, 200)
        css_text = await css_resp.text()
        self.assertIn("touch-action: pan-y", css_text)
        self.assertIn("height: 100dvh", css_text)
        self.assertIn(".studio-bay", css_text)

        # Frontend slider release, horizontal-drag protection, EQ curve, & keyboard guarantees in app.js
        js_resp = await self.client.request("GET", "/static/app.js")
        self.assertEqual(js_resp.status, 200)
        js_text = await js_resp.text()
        self.assertIn("loadFiltersView", js_text)
        self.assertIn("commitCustomFilterSliders", js_text)
        self.assertIn("syncFiltersStateFromPlayback", js_text)
        self.assertIn("STUDIO_CONSOLE_BAYS", js_text)
        self.assertIn("updateFilterEqCurveSVG", js_text)
        self.assertIn("resetSingleFilterParam", js_text)
        self.assertIn("slider.addEventListener('change'", js_text)

    async def test_strict_server_side_auth_membership_and_dj_enforcement(self):
        auth_mgr = DashboardAuthManager.get_instance()

        # 1. Unauthenticated -> 401 on all filter & preset endpoints
        self.assertEqual((await self.client.request("GET", f"/api/servers/{self.GUILD_ID}/filters")).status, 401)
        self.assertEqual(
            (await self.client.request("POST", f"/api/servers/{self.GUILD_ID}/filters", json={"filter": "off"})).status,
            401,
        )
        self.assertEqual(
            (await self.client.request("POST", "/api/filters/presets", json={"name": "Test", "params": {}})).status,
            401,
        )
        self.assertEqual((await self.client.request("DELETE", "/api/filters/presets/Test")).status, 401)

        # 2. Demo session -> 403
        demo_sid, demo_hdr = await self._create_auth_headers(999888777, "DemoUser")
        self.assertEqual((await self.client.request("GET", f"/api/servers/{self.GUILD_ID}/filters", headers=demo_hdr)).status, 403)
        self.assertEqual(
            (await self.client.request("POST", f"/api/servers/{self.GUILD_ID}/filters", headers=demo_hdr, json={"filter": "off"})).status,
            403,
        )
        await auth_mgr.destroy_session(demo_sid)

        # 3. Authenticated outsider (NOT in guild) -> 403 on GET & POST
        out_sid, out_hdr = await self._create_auth_headers(202, "Outsider")
        self.assertEqual((await self.client.request("GET", f"/api/servers/{self.GUILD_ID}/filters", headers=out_hdr)).status, 403)
        self.assertEqual(
            (await self.client.request("POST", f"/api/servers/{self.GUILD_ID}/filters", headers=out_hdr, json={"filter": "deep_bass"})).status,
            403,
        )
        await auth_mgr.destroy_session(out_sid)

        # 4. Member WITH DJ role vs Member WITHOUT DJ role while 2 listeners in VC
        await SettingsService.update_setting(self.GUILD_ID, "dj_role_id", "9001")
        other_member = SimpleNamespace(
            id=505,
            bot=False,
            roles=[],
            guild_permissions=SimpleNamespace(administrator=False, manage_guild=False),
            voice=SimpleNamespace(channel=self.vc_channel),
        )
        non_dj = SimpleNamespace(
            id=303,
            bot=False,
            roles=[],
            guild_permissions=SimpleNamespace(administrator=False, manage_guild=False),
            voice=SimpleNamespace(channel=self.vc_channel),
        )
        dj_member = SimpleNamespace(
            id=404,
            bot=False,
            roles=[self.dj_role],
            guild_permissions=SimpleNamespace(administrator=False, manage_guild=False),
            voice=SimpleNamespace(channel=None),
        )
        self.vc_channel.members = [non_dj, other_member]
        fake_vc = MagicMock()
        fake_vc.is_connected.return_value = True
        fake_vc.channel = self.vc_channel
        self.guild.voice_client = fake_vc

        self.members_by_id[303] = non_dj
        self.members_by_id[404] = dj_member

        ndj_sid, ndj_hdr = await self._create_auth_headers(303, "RegularListener")
        dj_sid, dj_hdr = await self._create_auth_headers(404, "DJUser")

        # Non-DJ sees catalog as read-only (can_control=False) and is blocked (403) on BOTH filter & control endpoints
        resp_get_ndj = await self.client.request("GET", f"/api/servers/{self.GUILD_ID}/filters", headers=ndj_hdr)
        self.assertEqual(resp_get_ndj.status, 200)
        ndj_data = await resp_get_ndj.json()
        self.assertFalse(ndj_data["can_control"])
        self.assertIn("DJ role", ndj_data["permission_reason"])

        resp_post_ndj = await self.client.request(
            "POST", f"/api/servers/{self.GUILD_ID}/filters", headers=ndj_hdr, json={"filter": "deep_bass"}
        )
        self.assertEqual(resp_post_ndj.status, 403)

        resp_ctrl_ndj = await self.client.request(
            "POST",
            f"/api/servers/{self.GUILD_ID}/control",
            headers=ndj_hdr,
            json={"action": "filter", "filter": "deep_bass"},
        )
        self.assertEqual(resp_ctrl_ndj.status, 403)

        # DJ role holder succeeds (200)
        resp_get_dj = await self.client.request("GET", f"/api/servers/{self.GUILD_ID}/filters", headers=dj_hdr)
        self.assertEqual(resp_get_dj.status, 200)
        self.assertTrue((await resp_get_dj.json())["can_control"])

        resp_post_dj = await self.client.request(
            "POST", f"/api/servers/{self.GUILD_ID}/filters", headers=dj_hdr, json={"filter": "deep_bass"}
        )
        self.assertEqual(resp_post_dj.status, 200)
        dj_res = await resp_post_dj.json()
        self.assertEqual(dj_res["active_filter"], "deep_bass")

        await auth_mgr.destroy_session(ndj_sid)
        await auth_mgr.destroy_session(dj_sid)

    async def test_edge_cases_custom_presets_and_two_way_websocket_sync(self):
        self.members_by_id[101] = SimpleNamespace(
            id=101,
            bot=False,
            roles=[],
            guild_permissions=SimpleNamespace(administrator=True, manage_guild=True),
            voice=None,
        )
        auth_mgr = DashboardAuthManager.get_instance()
        owner_sid, owner_hdr = await self._create_auth_headers(101, "GuildOwner")

        # Subscribe authenticated WebSocket client to receive live filter state changes
        ws = await self.client.ws_connect("/ws", headers=owner_hdr)
        welcome = await ws.receive_json()
        self.assertEqual(welcome["event"], "connected")
        await ws.send_json({"type": "subscribe", "guild_id": str(self.GUILD_ID)})
        sub_ack = await ws.receive_json()
        self.assertEqual(sub_ack["event"], "playback_update")
        self.assertEqual(sub_ack["data"]["active_filter"], "off")

        # 1. Nothing playing -> arms filter clearly without failing
        resp_arm = await self.client.request(
            "POST",
            f"/api/servers/{self.GUILD_ID}/filters",
            headers=owner_hdr,
            json={"filter": "spatial_8d"},
        )
        self.assertEqual(resp_arm.status, 200)
        arm_json = await resp_arm.json()
        self.assertTrue(arm_json["nothing_playing"])
        self.assertEqual(arm_json["active_filter"], "spatial_8d")
        self.assertIn("armed", arm_json["message"].lower())

        ws_msg1 = await ws.receive_json()
        self.assertEqual(ws_msg1["event"], "playback_update")
        self.assertEqual(ws_msg1["data"]["active_filter"], "spatial_8d")
        self.assertTrue(ws_msg1["data"]["active_filter_headphones"])

        # 2. Live Radio active -> Nightfall / Custom keeps speed & pitch locked at 1.00x
        q = MusicService.get_instance().get_queue(self.GUILD_ID)
        q.current_track = Track(
            title="Live Station FM",
            clean_title="Live Station FM",
            author="Radio Net",
            duration=0,
            url="https://radio.example.com/live.mp3",
            stream_url="https://radio.example.com/live.mp3",
            thumbnail=None,
            platform="radio",
            requested_by=SimpleNamespace(id=101, display_name="GuildOwner"),
            is_radio=True,
            is_live=True,
        )
        resp_live = await self.client.request(
            "POST",
            f"/api/servers/{self.GUILD_ID}/filters",
            headers=owner_hdr,
            json={"filter": "nightfall"},
        )
        self.assertEqual(resp_live.status, 200)
        live_json = await resp_live.json()
        self.assertTrue(live_json["is_live_radio"])
        self.assertTrue(live_json["filter"]["speed_disabled_for_live"])
        self.assertEqual(live_json["state"]["active_speed"], 1.0)
        self.assertIn("1.00x", live_json["message"])
        ws_live = await ws.receive_json()
        self.assertTrue(ws_live["data"]["active_filter_speed_locked"])

        # 3. Custom preset Save -> Load onto guild -> Delete
        resp_bad = await self.client.request(
            "POST", "/api/filters/presets", headers=owner_hdr, json={"name": "a", "params": {"bass": 6}}
        )
        self.assertEqual(resp_bad.status, 400)

        resp_save = await self.client.request(
            "POST",
            "/api/filters/presets",
            headers=owner_hdr,
            json={"name": "Warm Night Drive", "params": {"bass": 8, "reverb": 0.4, "width": 0.5}},
        )
        self.assertEqual(resp_save.status, 200)
        save_json = await resp_save.json()
        self.assertEqual(save_json["preset_name"], "Warm Night Drive")

        q.current_track = None
        resp_load = await self.client.request(
            "POST",
            f"/api/servers/{self.GUILD_ID}/filters",
            headers=owner_hdr,
            json={"preset_name": "Warm Night Drive"},
        )
        self.assertEqual(resp_load.status, 200)
        load_json = await resp_load.json()
        self.assertEqual(load_json["active_filter"], "custom")
        self.assertEqual(load_json["active_params"]["bass"], 8.0)
        ws_custom = await ws.receive_json()
        self.assertEqual(ws_custom["data"]["active_filter"], "custom")
        self.assertEqual(ws_custom["data"]["active_filter_params"]["bass"], 8.0)

        resp_del = await self.client.request(
            "DELETE", "/api/filters/presets/Warm%20Night%20Drive", headers=owner_hdr
        )
        self.assertEqual(resp_del.status, 200)
        self.assertEqual((await self.client.request("DELETE", "/api/filters/presets/Warm%20Night%20Drive", headers=owner_hdr)).status, 404)

        # 4. Reverse direction (Discord -> Web Dashboard WS sync + GET refresh)
        await self.music_cog.apply_filter_for_guild(
            self.GUILD_ID, "custom", normalize_custom_params({"reverb": 0.6, "treble": 4.0})
        )
        await DashboardWebSocketManager.get_instance().broadcast_playback_update(self.GUILD_ID, self.bot)
        ws_discord = await ws.receive_json()
        self.assertEqual(ws_discord["data"]["active_filter"], "custom")
        self.assertEqual(ws_discord["data"]["active_filter_params"]["reverb"], 0.6)
        self.assertEqual(ws_discord["data"]["active_filter_params"]["treble"], 4.0)

        get_after = await self.client.request("GET", f"/api/servers/{self.GUILD_ID}/filters", headers=owner_hdr)
        self.assertEqual(get_after.status, 200)
        after_data = await get_after.json()
        self.assertEqual(after_data["active_filter"], "custom")
        self.assertEqual(after_data["active_params"]["reverb"], 0.6)

        await ws.close()
        await auth_mgr.destroy_session(owner_sid)
