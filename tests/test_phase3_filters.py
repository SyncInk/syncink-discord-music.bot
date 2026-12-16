import array
import asyncio
import math
import os
import subprocess
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, r"d:\SyncInkRadio")

import discord
import cogs.music as music_mod
from database import db
from services.filter_config import (
    FILTER_PRESETS,
    build_filter_graph,
    get_preset_display_name,
    normalize_custom_params,
    resolve_preset_id,
)
from services.filter_service import FilterService
from services.music_service import (
    MusicService,
    SafePCMLimiterTransformer,
    Track,
    get_ffmpeg_path,
)


def _synth_wav_file(path: str, duration_s: float = 2.0, sr: int = 48000):
    """Synthesizes a 48kHz stereo WAV with deep bass (50Hz) + vocal presence (1.8kHz) at high crest."""
    import wave
    n = int(sr * duration_s)
    buf = array.array("h")
    for i in range(n):
        t = i / sr
        val = 14000.0 * math.sin(2.0 * math.pi * 55.0 * t) + 12000.0 * math.sin(2.0 * math.pi * 1800.0 * t)
        s = max(-32767, min(32767, int(val)))
        buf.append(s)
        buf.append(s)
    with wave.open(path, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(buf.tobytes())


class _RawFrameSource(discord.AudioSource):
    def __init__(self, frames: list[bytes]):
        self._frames = list(frames)
        self._idx = 0

    def is_opus(self) -> bool:
        return False

    def read(self) -> bytes:
        if self._idx >= len(self._frames):
            return b""
        d = self._frames[self._idx]
        self._idx += 1
        return d

    def cleanup(self) -> None:
        pass


class TestPhase3AudioFilters(unittest.IsolatedAsyncioTestCase):
    def test_central_filter_registry_completeness_and_labels(self):
        expected = {
            "off",
            "mobile_clarity",
            "spatial_8d",
            "concert_hall",
            "live_arena",
            "studio_master",
            "deep_bass",
            "crystal_vocals",
            "vocal_reduction",
            "lofi_lounge",
            "nightfall",
            "slowed_reverie",
            "vintage_vinyl",
            "cinematic",
            "underwater",
        }
        self.assertEqual(set(FILTER_PRESETS.keys()), expected)

        # Clean default must emit NO FFmpeg filter chain (zero overhead)
        af_off, spd_off, _ = build_filter_graph("off")
        self.assertIsNone(af_off)
        self.assertEqual(spd_off, 1.0)

        # Spatial 8D & wide effects marked "Best with headphones"
        for hp_id in ("spatial_8d", "concert_hall", "live_arena", "slowed_reverie", "cinematic"):
            self.assertTrue(FILTER_PRESETS[hp_id].headphones_recommended)
            self.assertIn("Best with headphones", get_preset_display_name(hp_id, include_headphone_tag=True))

        # Mobile Clarity must cut sub-bass (>100Hz highpass), lift vocal clarity, compress/limit, and be mono-safe
        af_mob, spd_mob, _ = build_filter_graph("mobile_clarity")
        self.assertEqual(spd_mob, 1.0)
        self.assertTrue(FILTER_PRESETS["mobile_clarity"].is_mono_safe)
        self.assertIn("highpass=f=130", af_mob)
        self.assertIn("acompressor=", af_mob)
        self.assertIn("alimiter=", af_mob)
        self.assertNotIn("stereotools", af_mob)
        self.assertNotIn("apulsator", af_mob)

        # Real reverb filters use genuine aecho multi-tap chains, never fake EQ
        for rev_id in ("concert_hall", "live_arena", "slowed_reverie"):
            af_rev, _, _ = build_filter_graph(rev_id)
            self.assertIn("aecho=", af_rev)

        # Alias/display resolution
        self.assertEqual(resolve_preset_id("Spatial 8D"), "spatial_8d")
        self.assertEqual(resolve_preset_id("Mobile Clarity"), "mobile_clarity")
        self.assertEqual(resolve_preset_id("Lo-Fi Lounge"), "lofi_lounge")

    def test_live_radio_disables_speed_and_seeking(self):
        af_norm, spd_norm, meta_norm = build_filter_graph("slowed_reverie", is_live_radio=False)
        self.assertAlmostEqual(spd_norm, 0.85)
        self.assertIn("asetrate=", af_norm)
        self.assertIn("aecho=", af_norm)
        self.assertFalse(meta_norm["speed_disabled_for_live"])

        # Same preset on live radio keeps real reverb/EQ while locking speed/pitch to 1.0x
        af_live, spd_live, meta_live = build_filter_graph("slowed_reverie", is_live_radio=True)
        self.assertEqual(spd_live, 1.0)
        self.assertTrue(meta_live["speed_disabled_for_live"])
        self.assertNotIn("asetrate=", af_live)
        self.assertNotIn("atempo=", af_live)
        self.assertIn("aecho=", af_live)

        # Custom speed/pitch also locked cleanly on live radio
        af_clive, spd_clive, meta_clive = build_filter_graph(
            "custom",
            {"bass": 4.0, "speed": 1.30, "pitch": 1.15},
            is_live_radio=True,
        )
        self.assertEqual(spd_clive, 1.0)
        self.assertTrue(meta_clive["speed_disabled_for_live"])
        self.assertNotIn("asetrate=", af_clive)
        self.assertIn("bass=g=4.00", af_clive)

    def test_post_gain_limiter_at_100_150_200_percent(self):
        # Generate 50 frames (1s) of hot 48kHz stereo PCM peaking around ~26000
        frame_samples = array.array("h")
        for i in range(960):
            s = int(26000.0 * math.sin(2.0 * math.pi * 440.0 * i / 48000.0))
            frame_samples.append(s)
            frame_samples.append(s)
        frame_bytes = frame_samples.tobytes()

        # Verify bit-exact Clean Default at 100%
        clean_lim = SafePCMLimiterTransformer(_RawFrameSource([frame_bytes] * 10), volume=1.0)
        out_clean = clean_lim.read()
        self.assertEqual(out_clean, frame_bytes)
        self.assertEqual(clean_lim.hard_clipped_samples, 0)

        # Compare naive PCMVolumeTransformer (clips badly at 150% & 200%) vs SafePCMLimiterTransformer
        for pct in (100, 150, 200):
            vol = pct / 100.0
            lim = SafePCMLimiterTransformer(_RawFrameSource([frame_bytes] * 25), volume=vol)
            peaks = []
            clipped = 0
            while True:
                b = lim.read()
                if not b:
                    break
                arr = array.array("h")
                arr.frombytes(b)
                for v in arr:
                    av = abs(v)
                    if av >= 32767:
                        clipped += 1
                    peaks.append(av)
            self.assertEqual(clipped, 0, f"Limiter must never hard-clip at {pct}%")
            self.assertEqual(lim.hard_clipped_samples, 0)
            self.assertLessEqual(max(peaks), int(SafePCMLimiterTransformer.CEILING))
            self.assertGreater(max(peaks), 20000)

    def test_all_ffmpeg_filters_decode_valid_48khz_pcm(self):
        ff = get_ffmpeg_path()
        tmp_dir = tempfile.mkdtemp(prefix="syncink_flt_")
        src_wav = os.path.join(tmp_dir, "src.wav")
        try:
            _synth_wav_file(src_wav, duration_s=1.2)
            cases = list(FILTER_PRESETS.keys()) + ["custom"]
            custom_sample = {
                "bass": 4.0,
                "mid": 2.0,
                "treble": -1.5,
                "speed": 1.12,
                "pitch": 0.94,
                "rotation": 0.5,
                "reverb": 0.4,
                "width": 0.35,
            }
            for fid in cases:
                af_str, eff_spd, _ = build_filter_graph(fid, custom_sample if fid == "custom" else None)
                cmd = [ff, "-hide_banner", "-loglevel", "error", "-i", src_wav, "-vn", "-ar", "48000", "-ac", "2"]
                if af_str:
                    cmd += ["-af", af_str]
                cmd += ["-f", "s16le", "-"]
                proc = subprocess.run(cmd, capture_output=True, timeout=15)
                self.assertEqual(proc.returncode, 0, f"FFmpeg failed on filter '{fid}': {proc.stderr.decode('utf-8', 'ignore')}")
                self.assertGreater(len(proc.stdout), 3840 * 25, f"Filter '{fid}' output too small")
        finally:
            try:
                if os.path.exists(src_wav):
                    os.remove(src_wav)
                os.rmdir(tmp_dir)
            except Exception:
                pass

    async def test_speed_scaled_position_across_multiple_switches_and_retry(self):
        bot = MagicMock()
        bot.user = MagicMock(id=1500567606648897819)
        bot.loop = asyncio.get_running_loop()
        cog = music_mod.Music(bot)
        gid = 720001
        q = cog.service.get_queue(gid)

        class _MockAudioSrc:
            def __init__(self, frames: int, speed: float):
                self.real_frames_read = frames
                self.audio_started = True
                self.effective_speed = speed
                self.is_http_403 = False
                self.failed_early = False

            @property
            def elapsed_audio_seconds(self) -> float:
                return self.real_frames_read * 0.02

        created_calls = []

        async def _fake_create_verified(track, **kwargs):
            fid = kwargs.get("filter_id", "off")
            _, spd, _ = build_filter_graph(fid, kwargs.get("custom_filter_params"), is_live_radio=track.is_radio)
            created_calls.append((fid, kwargs.get("seek_seconds", 0.0), kwargs.get("volume"), spd))
            return _MockAudioSrc(0, spd)

        try:
            member = SimpleNamespace(id=55, name="DJ", display_name="DJ", mention="<@55>", guild_permissions=SimpleNamespace(administrator=True, manage_guild=True), roles=[])
            vc = MagicMock()
            vc.is_connected.return_value = True
            vc.is_playing.return_value = True
            vc.is_paused.return_value = False
            vc.channel = SimpleNamespace(id=1, bitrate=256000, members=[member])
            q.voice_client = vc
            q.volume = 135
            q.filter_loaded = True

            trk = Track(
                title="Tum Mile",
                clean_title="Tum Mile",
                author="Pritam",
                duration=300,
                url="https://youtube.com/watch?v=tm_switch_test",
                stream_url="https://cdn.example/opus",
                thumbnail="https://is1-ssl.mzstatic.com/art.jpg",
                platform="youtube",
                requested_by=member,
                _stream_resolved_at=time.time(),
                _stream_expires_at=time.time() + 900,
            )

            with patch.object(cog.service, "refresh_stream_url", new=AsyncMock(return_value=trk.stream_url)), \
                 patch.object(cog.service, "create_verified_audio_source", side_effect=_fake_create_verified), \
                 patch.object(FilterService, "set_guild_filter", new=AsyncMock(side_effect=lambda g, f, p=None: (f, normalize_custom_params(p) if f == "custom" else {}))), \
                 patch.object(db, "fetchrow", new=AsyncMock(return_value=None)), \
                 patch.object(db, "execute", new=AsyncMock(return_value=None)):

                # 1. Start playing at Off (1.0x) with channel bitrate=256kbps
                await cog.play_track(q, trk, start_position=0.0)
                self.assertEqual(vc.play.call_args.kwargs.get("bitrate"), 256)
                self.assertEqual(q.get_effective_speed(), 1.0)

                # Simulate 500 frames (10.0s) in Off
                q.active_audio_source.real_frames_read = 500
                self.assertAlmostEqual(q.get_playback_time_exact(), 10.0, places=2)

                # 2. Switch to Slowed Reverie (0.85x) -> seek must start at 10.0s
                r1 = await cog.apply_filter_for_guild(gid, "slowed_reverie")
                self.assertAlmostEqual(r1["position"], 10.0, places=2)
                self.assertAlmostEqual(q.seek_offset, 10.0, places=2)
                self.assertAlmostEqual(q.get_effective_speed(), 0.85, places=2)

                # Simulate 1000 output frames (20.0s output * 0.85 = +17.0s song time -> 27.0s)
                q.active_audio_source.real_frames_read = 1000
                self.assertAlmostEqual(q.get_playback_time_exact(), 27.0, places=2)

                # 3. Switch to Nightfall (1.22x) -> seek must start at 27.0s!
                r2 = await cog.apply_filter_for_guild(gid, "nightfall")
                self.assertAlmostEqual(r2["position"], 27.0, places=2)
                self.assertAlmostEqual(q.seek_offset, 27.0, places=2)
                self.assertAlmostEqual(q.get_effective_speed(), 1.22, places=2)

                # Simulate 500 output frames (10.0s output * 1.22 = +12.2s song time -> 39.2s)
                q.active_audio_source.real_frames_read = 500
                self.assertAlmostEqual(q.get_playback_time_exact(), 39.2, places=2)

                # 4. Mid-song early retry / 403 preserves active filter, volume=135%, and speed-scaled position 39.2s
                q.active_audio_source.is_http_403 = True
                q.active_audio_source.real_frames_read = 500  # force simulation check
                after_cb = vc.play.call_args.kwargs["after"]
                with patch.object(cog, "_retry_track_fresh_url", new=AsyncMock()) as mock_retry:
                    # Simulate frame count < 15 edge vs direct resume_pos calculation
                    q.active_audio_source.real_frames_read = 5
                    after_cb(None)
                    await asyncio.sleep(0.02)
                    self.assertEqual(mock_retry.await_count, 1)
                    # Seek offset 27.0 + 5*0.02*1.22 = 27.122
                    self.assertAlmostEqual(mock_retry.call_args.kwargs["start_position"], 27.122, places=2)

                # 5. Switch back to Off -> preserves volume 135 and exact position
                r3 = await cog.apply_filter_for_guild(gid, "off")
                self.assertEqual(q.volume, 135)
                self.assertEqual(created_calls[-1][0], "off")
                self.assertEqual(created_calls[-1][2], 135)

                # 6. Pre-resolved queue track inherits active filter (Mobile Clarity) and volume
                await cog.apply_filter_for_guild(gid, "mobile_clarity")
                next_trk = Track(
                    title="Kesariya",
                    clean_title="Kesariya",
                    author="Arijit Singh",
                    duration=270,
                    url="https://youtube.com/watch?v=next_flt",
                    stream_url="https://cdn.example/next",
                    thumbnail="https://is1-ssl.mzstatic.com/art2.jpg",
                    platform="youtube",
                    requested_by=member,
                    _stream_resolved_at=time.time(),
                    _stream_expires_at=time.time() + 900,
                )
                await cog.play_track(q, next_trk, start_position=0.0)
                self.assertEqual(created_calls[-1][0], "mobile_clarity")
                self.assertEqual(created_calls[-1][2], 135)
        finally:
            cog.service.remove_queue(gid)

    async def test_dj_role_permissions_and_custom_preset_persistence(self):
        bot = MagicMock()
        bot.user = MagicMock(id=1500567606648897819)
        bot.loop = asyncio.get_running_loop()
        cog = music_mod.Music(bot)

        # DJ Role check with 2 humans in VC
        dj_role = SimpleNamespace(id=4444)
        guild = MagicMock(spec=discord.Guild)
        guild.id = 88001
        guild.owner_id = 1
        guild.get_role.side_effect = lambda rid: dj_role if rid == 4444 else None

        vc_ch = SimpleNamespace(members=[
            SimpleNamespace(id=10, bot=False),
            SimpleNamespace(id=20, bot=False),
        ])
        q = cog.service.get_queue(guild.id)
        q.voice_client = SimpleNamespace(channel=vc_ch)

        non_dj = SimpleNamespace(id=10, roles=[], guild_permissions=SimpleNamespace(administrator=False, manage_guild=False))
        dj_member = SimpleNamespace(id=20, roles=[dj_role], guild_permissions=SimpleNamespace(administrator=False, manage_guild=False))

        with patch("services.settings_service.SettingsService.get_guild_settings", new=AsyncMock(return_value={"dj_role_id": 4444})):
            ok_no, req_id = await cog._has_dj_permission(guild, non_dj, q)
            self.assertFalse(ok_no)
            self.assertEqual(req_id, 4444)

            ok_yes, _ = await cog._has_dj_permission(guild, dj_member, q)
            self.assertTrue(ok_yes)

            # Single listener in VC is allowed even without DJ role
            vc_ch.members = [SimpleNamespace(id=10, bot=False)]
            ok_solo, _ = await cog._has_dj_permission(guild, non_dj, q)
            self.assertTrue(ok_solo)
        cog.service.remove_queue(guild.id)

        # Real SQLite save / list / load / delete preset round-trip + safe limit clamping
        await db.connect()
        try:
            uid = 999123456
            await FilterService.delete_user_preset(uid, "Warm Night Drive")
            ok_s, s_name, norm = await FilterService.save_user_preset(
                uid,
                "Warm Night Drive",
                {"bass": 25.0, "mid": -2.0, "treble": 3.0, "speed": 2.5, "pitch": 0.95, "rotation": 0.4, "reverb": 0.3, "width": 0.5},
            )
            self.assertTrue(ok_s)
            self.assertEqual(s_name, "Warm Night Drive")
            # Clamped safely to limits (bass max 12.0, speed max 1.40)
            self.assertEqual(norm["bass"], 12.0)
            self.assertEqual(norm["speed"], 1.40)

            loaded = await FilterService.get_user_preset(uid, "warm night drive")
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded["params"]["bass"], 12.0)

            presets = await FilterService.list_user_presets(uid)
            self.assertTrue(any(p["preset_name"] == "Warm Night Drive" for p in presets))

            ok_del, _ = await FilterService.delete_user_preset(uid, "Warm Night Drive")
            self.assertTrue(ok_del)
            self.assertIsNone(await FilterService.get_user_preset(uid, "Warm Night Drive"))
        finally:
            await db.close()

    async def test_filter_menu_view_and_reconnect_retention(self):
        bot = MagicMock()
        bot.user = MagicMock(id=1500567606648897819)
        bot.loop = asyncio.get_running_loop()
        cog = music_mod.Music(bot)

        view = music_mod.FilterMenuView(
            cog,
            guild_id=123,
            user_id=456,
            active_filter_id="spatial_8d",
            saved_presets=[{"preset_name": "MyWarmEQ", "params": {"bass": 3.0}}],
        )
        labels = [opt.label for opt in view.preset_select.options]
        self.assertTrue(any("Spatial 8D (Best with headphones)" in lbl for lbl in labels))
        self.assertTrue(any("Concert Hall (Best with headphones)" in lbl for lbl in labels))
        self.assertTrue(any("Mobile Clarity" in lbl for lbl in labels))
        self.assertEqual(len(view.custom_select.options), 1)

        # Disconnect via on_voice_state_update -> reconnect via ensure_voice keeps filter & volume!
        gid = 720099
        q = cog.service.get_queue(gid)
        q.volume = 145
        q.active_filter_id = "concert_hall"
        q.active_filter_params = {}
        guild = MagicMock(spec=discord.Guild)
        guild.id = gid
        bot_member = SimpleNamespace(id=bot.user.id, bot=True, guild=guild)
        await cog.on_voice_state_update(bot_member, SimpleNamespace(channel=MagicMock()), SimpleNamespace(channel=None))
        self.assertNotIn(gid, cog.service.queues)

        vc_ch = MagicMock(spec=discord.VoiceChannel, id=501, bitrate=384000, rtc_region="india", members=[])
        vc_ch.permissions_for.return_value = SimpleNamespace(view_channel=True, connect=True, speak=True)
        fresh_vc = MagicMock()
        fresh_vc.is_connected.return_value = True
        fresh_vc.is_playing.return_value = False
        fresh_vc.is_paused.return_value = False
        fresh_vc.channel = vc_ch
        vc_ch.connect = AsyncMock(return_value=fresh_vc)

        member = MagicMock(spec=discord.Member)
        member.id = 999
        member.bot = False
        member.voice = SimpleNamespace(channel=vc_ch)
        guild.voice_client = None
        guild.get_member.return_value = member

        inter = MagicMock(spec=discord.Interaction)
        inter.guild = guild
        inter.guild_id = gid
        inter.user = member
        inter.channel = MagicMock(spec=discord.TextChannel)
        with patch.object(cog, "_ensure_voice_dependencies", new=AsyncMock()):
            vc_out = await cog.ensure_voice(inter, timing={})
        self.assertIs(vc_out, fresh_vc)
        q2 = cog.service.get_queue(gid)
        self.assertEqual(q2.volume, 145)
        self.assertEqual(q2.active_filter_id, "concert_hall")
        cog.service.remove_queue(gid)


if __name__ == "__main__":
    unittest.main()
