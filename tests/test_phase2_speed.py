import asyncio
import os
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import discord
from services.music_service import (
    BufferedAudioSource,
    GuildMusicQueue,
    MusicService,
    Track,
    extract_url_expiry,
    sanitize_log_text,
    sanitize_user_agent,
)
from services.track_cleaner import clean_track_metadata


class TestPhase2SpeedAndResilience(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.svc = MusicService.get_instance()
        self.svc._search_cache.clear()
        self.svc._stream_cache.clear()
        self.svc._spotify_cache.clear()
        self.svc._autocomplete_cache.clear()

    def test_url_expiry_and_secret_redaction(self):
        now = time.time()
        exp_ts = int(now + 1200)
        url = f"https://rr1.googlevideo.com/videoplayback?expire={exp_ts}&sig=TOPSECRET_SIG&lsig=SECRET_LSIG"
        deadline = extract_url_expiry(url, max_ttl=1800.0, safety_margin=300.0)
        self.assertLessEqual(deadline, exp_ts - 300.0 + 1.0)
        self.assertGreater(deadline, exp_ts - 305.0)

        # Far-future expire capped to 1800s max TTL
        far_url = f"https://rr1.googlevideo.com/videoplayback?expire={int(now + 21600)}"
        capped = extract_url_expiry(far_url, max_ttl=1800.0, safety_margin=300.0)
        self.assertLessEqual(capped, now + 1801.0)

        # Condition 7: Never leak cookies, authorization headers, or query signatures
        dirty = (
            "Cookie: SID=abc123; HSID=xyz\n"
            "Authorization: Bearer super_secret_token_value\n"
            f"Error opening {url}\n"
        )
        scrubbed = sanitize_log_text(dirty)
        self.assertNotIn("SID=abc123", scrubbed)
        self.assertNotIn("super_secret_token_value", scrubbed)
        self.assertNotIn("TOPSECRET_SIG", scrubbed)
        self.assertIn("[REDACTED_HEADER]", scrubbed)

        ua = sanitize_user_agent({"Cookie": "evil=1", "Authorization": "Bearer X", "User-Agent": "TestUA/1.0\r\nX-Inject: 1"})
        self.assertEqual(ua, "TestUA/1.0 X-Inject: 1")
        self.assertIsNone(sanitize_user_agent({"User-Agent": "Bad Cookie: abc"}))

    async def test_stream_cache_expiry_and_invalidation(self):
        user = SimpleNamespace(id=1, name="U", display_name="U")
        trk = Track(
            title="Song",
            clean_title="Song",
            author="Artist",
            duration=200,
            url="https://www.youtube.com/watch?v=test_exp_1",
            stream_url="",
            thumbnail=None,
            platform="youtube",
            requested_by=user,
        )
        # Store expired URL -> cache must miss and refresh cleanly
        self.svc._stream_cache[trk.url] = {
            "stream_url": "https://cdn.example/old",
            "expires_at": time.time() - 5.0,
            "resolved_at": time.time() - 1000.0,
        }
        self.assertIsNone(self.svc._get_valid_cached_stream(trk))

        # Store valid URL -> cache hits without invoking yt-dlp
        self.svc._store_cached_stream(
            trk,
            {
                "url": f"https://rr1.googlevideo.com/videoplayback?expire={int(time.time() + 3600)}&itag=251",
                "http_headers": {"User-Agent": "VisionOSClient/1.0"},
                "format_id": "251",
                "acodec": "opus",
            },
        )
        trk2 = Track(
            title="Song",
            clean_title="Song",
            author="Artist",
            duration=200,
            url="https://www.youtube.com/watch?v=test_exp_1",
            stream_url="",
            thumbnail=None,
            platform="youtube",
            requested_by=user,
        )
        resolved = await self.svc.refresh_stream_url(trk2)
        self.assertIn("itag=251", resolved)
        self.assertEqual(trk2.stream_user_agent, "VisionOSClient/1.0")

        self.svc.invalidate_stream_cache(trk2)
        self.assertIsNone(self.svc._get_valid_cached_stream(trk2))

    def test_track_cleaner_artist_pipe_song_order(self):
        t, a = clean_track_metadata(
            "Arijit Singh | Kesariya - Full Audio | Brahmāstra | Ranbir Kapoor | Alia Bhatt | Pritam",
            "Sony Music India",
        )
        self.assertEqual(a, "Arijit Singh")
        self.assertEqual(t, "Kesariya")

    def test_probesize_radio_vs_cdn(self):
        user = SimpleNamespace(id=1, name="U", display_name="U")
        cdn_trk = Track(
            title="Song",
            clean_title="Song",
            author="Artist",
            duration=200,
            url="https://youtube.com/watch?v=abc",
            stream_url="https://rr1.googlevideo.com/videoplayback?id=1",
            thumbnail=None,
            platform="youtube",
            requested_by=user,
            is_live=False,
            is_radio=False,
            stream_user_agent="VisionUA/2.0",
        )
        radio_trk = Track(
            title="Radio",
            clean_title="Radio",
            author="FM",
            duration=0,
            url="https://radio.example/live",
            stream_url="https://radio.example/live.mp3",
            thumbnail=None,
            platform="radio",
            requested_by=user,
            is_live=True,
            is_radio=True,
        )
        def _noop_init(bs, src, **kw):
            bs._buffer = None
            sf = kw.get("stderr_file")
            if sf is not None:
                try:
                    sf.close()
                except Exception:
                    pass

        with patch("discord.FFmpegPCMAudio") as mock_ff, patch("discord.PCMVolumeTransformer", side_effect=lambda s, volume: s), patch.object(
            BufferedAudioSource, "__init__", _noop_init
        ):
            mock_ff.return_value = MagicMock()
            self.svc.create_audio_source(cdn_trk, volume=100)
            cdn_before = mock_ff.call_args.kwargs["before_options"]
            self.assertIn("-probesize 64k", cdn_before)
            self.assertIn("-analyzeduration 250000", cdn_before)
            self.assertIn('-user_agent "VisionUA/2.0"', cdn_before)

            self.svc.create_audio_source(radio_trk, volume=100)
            radio_before = mock_ff.call_args.kwargs["before_options"]
            self.assertIn("-probesize 1024k", radio_before)
            self.assertIn("-analyzeduration 2000000", radio_before)

    async def test_403_early_failure_detection_and_single_retry(self):
        import cogs.music as music_mod

        class _Err403PCM:
            def __init__(self, tf):
                self._tf = tf
                self._tf.write(b"[in#0] Error opening input: Server returned 403 Forbidden (access denied)\n")
                self._tf.flush()
                self._current_error = None
            def read(self):
                return b""
            def cleanup(self):
                pass

        tf = tempfile.TemporaryFile(mode="w+b")
        pcm = _Err403PCM(tf)
        src = BufferedAudioSource(pcm, buffer_size=5, stderr_file=tf)
        for _ in range(30):
            if src._finished:
                break
            await asyncio.sleep(0.01)
        self.assertTrue(src.is_http_403)
        self.assertTrue(src.failed_early)
        src.cleanup()

        # Verify Music.play_track calls _retry_track_fresh_url ONCE on early 403 and does not advance queue
        bot = MagicMock()
        bot.loop = asyncio.get_running_loop()
        cog = music_mod.Music(bot)
        q = cog.service.get_queue(444555666)
        try:
            q.voice_client = MagicMock()
            q.voice_client.is_playing.return_value = False
            q.voice_client.is_paused.return_value = False
            captured_after = {}

            def _fake_play(s, after=None):
                captured_after["fn"] = after

            q.voice_client.play = MagicMock(side_effect=_fake_play)
            user = SimpleNamespace(id=9, name="L", display_name="L")
            trk = Track(
                title="T403",
                clean_title="T403",
                author="A",
                duration=200,
                url="https://youtube.com/watch?v=403test",
                stream_url="https://cdn.example/bad_403",
                thumbnail=None,
                platform="youtube",
                requested_by=user,
                _stream_resolved_at=time.time(),
                _stream_expires_at=time.time() + 500,
            )
            fake_src = MagicMock()
            fake_src.is_http_403 = True
            fake_src.failed_early = True
            fake_src.real_frames_read = 0

            with patch.object(cog.service, "refresh_stream_url", new=AsyncMock(return_value="https://cdn.example/fresh")), \
                 patch.object(cog.service, "create_audio_source", return_value=fake_src), \
                 patch.object(cog, "_retry_track_fresh_url", new=AsyncMock()) as mock_retry, \
                 patch.object(cog, "advance_queue", new=AsyncMock()) as mock_adv:
                ok = await cog.play_track(q, trk, retry_count=0)
                self.assertTrue(ok)
                captured_after["fn"](None)
                await asyncio.sleep(0.05)
                self.assertEqual(mock_retry.await_count, 1)
                self.assertEqual(mock_adv.await_count, 0)

                # Second failure (retry_count=1) must NOT loop infinitely; advances queue cleanly
                mock_retry.reset_mock()
                await cog.play_track(q, trk, retry_count=1)
                captured_after["fn"](None)
                await asyncio.sleep(0.05)
                self.assertEqual(mock_retry.await_count, 0)
                self.assertEqual(mock_adv.await_count, 1)
        finally:
            cog.service.remove_queue(444555666)

    async def test_slash_play_parallel_progress_autocomplete_and_keepalive(self):
        import cogs.music as music_mod

        bot = MagicMock()
        bot.user = MagicMock()
        bot.user.id = 1500567606648897819
        bot.loop = asyncio.get_running_loop()
        cog = music_mod.Music(bot)

        # Autocomplete URL and cached results
        ac_url = await cog.play_query_autocomplete(MagicMock(), "https://open.spotify.com/track/xyz")
        self.assertEqual(len(ac_url), 1)
        self.assertIn("https://open.spotify.com/track/xyz", ac_url[0].value)

        # Idle keep-alive timeout checks (180s empty_queue vs 30s stopped)
        q = cog.service.get_queue(888777666)
        created_delays = []
        async def _cap_coro(gid, delay=30, reason="empty_queue"):
            created_delays.append((delay, reason))
        with patch.object(cog, "_inactivity_countdown", side_effect=_cap_coro):
            cog.start_inactivity_countdown(q, delay=30, reason="empty_queue")
            await asyncio.sleep(0)
            cog.start_inactivity_countdown(q, delay=30, reason="stopped")
            await asyncio.sleep(0)
            self.assertEqual(created_delays[0], (180, "empty_queue"))
            self.assertEqual(created_delays[1], (30, "stopped"))
            q.cancel_inactivity()

        # Pre-resolve next queued track
        nxt = Track(
            title="NextTrack",
            clean_title="NextTrack",
            author="Artist",
            duration=180,
            url="https://youtube.com/watch?v=next_pre_1",
            stream_url="",
            thumbnail=None,
            platform="youtube",
            requested_by=SimpleNamespace(id=1, name="U"),
        )
        q.tracks = [nxt]
        with patch.object(cog.service, "refresh_stream_url", new=AsyncMock(return_value="https://cdn.example/next")) as mock_ref:
            cog.service.schedule_pre_resolve(q, delay=0.01)
            await asyncio.sleep(0.08)
            self.assertEqual(mock_ref.await_count, 1)

        cog.service.remove_queue(888777666)

    async def test_create_verified_audio_source_preplay_403_retry_and_exhaustion(self):
        svc = MusicService()
        user = SimpleNamespace(id=1, name="V", display_name="V", mention="<@1>")
        t = Track(
            title="Pre403",
            clean_title="Pre403",
            author="Artist",
            duration=180,
            url="https://youtube.com/watch?v=pre403test",
            stream_url="https://cdn.example/bad1",
            thumbnail=None,
            platform="youtube",
            requested_by=user,
            _stream_resolved_at=time.time(),
            _stream_expires_at=time.time() + 600,
        )
        svc._stream_cache[svc._stream_cache_key(t)] = {
            "stream_url": t.stream_url,
            "expires_at": t._stream_expires_at,
            "resolved_at": t._stream_resolved_at,
        }

        bad_src = MagicMock()
        bad_src.wait_until_ready.return_value = False
        bad_src.is_http_403 = True
        bad_src.failed_early = True
        bad_src.stderr_summary = "HTTP error 403 Forbidden"

        good_src = MagicMock()
        good_src.wait_until_ready.return_value = True
        good_src.is_http_403 = False
        good_src.failed_early = False

        async def _fake_refresh(track_obj, force_refresh=False, timing=None):
            if force_refresh:
                track_obj.stream_url = "https://cdn.example/good2"
            return track_obj.stream_url

        timing = {}
        with patch.object(svc, "create_audio_source", side_effect=[bad_src, good_src]), \
             patch.object(svc, "refresh_stream_url", side_effect=_fake_refresh) as mock_ref:
            out = await svc.create_verified_audio_source(t, volume=100, timing=timing, max_retries=2)
            self.assertIs(out, good_src)
            self.assertEqual(bad_src.cleanup.call_count, 1)
            self.assertEqual(mock_ref.call_count, 1)
            self.assertTrue(mock_ref.call_args.kwargs.get("force_refresh"))
            self.assertEqual(timing.get("preplay_403_retries"), 1)
            self.assertEqual(t.stream_url, "https://cdn.example/good2")

        # Exhausted retries must raise RuntimeError cleanly and keep bad URL out of cache
        svc._stream_cache[svc._stream_cache_key(t)] = {
            "stream_url": "https://cdn.example/bad_exhaust",
            "expires_at": time.time() + 600,
            "resolved_at": time.time(),
        }
        bad1 = MagicMock(is_http_403=True, failed_early=True, stderr_summary="403 Forbidden")
        bad1.wait_until_ready.return_value = False
        bad2 = MagicMock(is_http_403=True, failed_early=True, stderr_summary="403 Forbidden")
        bad2.wait_until_ready.return_value = False
        with patch.object(svc, "create_audio_source", side_effect=[bad1, bad2]), \
             patch.object(svc, "refresh_stream_url", side_effect=_fake_refresh):
            with self.assertRaises(RuntimeError):
                await svc.create_verified_audio_source(t, volume=100, timing={}, max_retries=1)
        self.assertIsNone(svc._get_valid_cached_stream(t))

    async def test_slash_play_end_to_end_components_v2_and_progress(self):
        import discord
        import cogs.music as music_mod

        bot = MagicMock()
        bot.user = MagicMock()
        bot.user.id = 1500567606648897819
        bot.loop = asyncio.get_running_loop()
        cog = music_mod.Music(bot)

        async def _run_play_scenario(guild_id: int, search_delay: float, use_dedicated: bool):
            vc_channel = MagicMock(spec=discord.VoiceChannel)
            vc_channel.id = 1001
            vc_channel.name = "Music VC"

            member = MagicMock(spec=discord.Member)
            member.id = 777
            member.name = "Listener"
            member.display_name = "Listener"
            member.mention = "<@777>"
            member.bot = False
            member.voice = SimpleNamespace(channel=vc_channel)

            text_chan = MagicMock(spec=discord.TextChannel)
            text_chan.id = 2001
            text_chan.mention = "<#2001>"
            text_chan.send = AsyncMock(return_value=MagicMock(id=9901))

            dedicated_chan = MagicMock(spec=discord.TextChannel)
            dedicated_chan.id = 3001
            dedicated_chan.mention = "<#3001>"
            dedicated_chan.send = AsyncMock(return_value=MagicMock(id=9902))

            guild = MagicMock(spec=discord.Guild)
            guild.id = guild_id
            guild.get_member.return_value = member

            edited_views = []
            resp_done = {"val": False}

            async def _defer(**kwargs):
                resp_done["val"] = True

            async def _edit_orig(**kwargs):
                if "view" in kwargs and kwargs["view"] is not None:
                    edited_views.append(kwargs["view"])
                return MagicMock(id=9903)

            interaction = MagicMock(spec=discord.Interaction)
            interaction.guild = guild
            interaction.guild_id = guild_id
            interaction.user = member
            interaction.channel = text_chan
            interaction.channel_id = text_chan.id
            interaction.created_at = discord.utils.utcnow()
            interaction.response = MagicMock()
            interaction.response.defer = AsyncMock(side_effect=_defer)
            interaction.response.is_done = MagicMock(side_effect=lambda: resp_done["val"])
            interaction.response.send_message = AsyncMock()
            interaction.edit_original_response = AsyncMock(side_effect=_edit_orig)
            interaction.delete_original_response = AsyncMock()
            interaction.followup = MagicMock()
            interaction.followup.send = AsyncMock()

            fake_vc = MagicMock()
            fake_vc.is_connected.return_value = True
            fake_vc.is_playing.return_value = False
            fake_vc.is_paused.return_value = False
            fake_vc.play = MagicMock()

            trk = Track(
                title="Tum Mile",
                clean_title="Tum Mile",
                author="Pritam",
                duration=305,
                url="https://www.youtube.com/watch?v=cqFqF5aoQBY",
                stream_url="https://cdn.example/opus251",
                thumbnail="https://is1-ssl.mzstatic.com/image/thumb/art.jpg",
                platform="youtube",
                requested_by=member,
                _stream_resolved_at=time.time(),
                _stream_expires_at=time.time() + 900,
            )

            async def _fake_search(*args, **kwargs):
                if search_delay > 0:
                    await asyncio.sleep(search_delay)
                return [trk]

            good_src = MagicMock()
            good_src.wait_until_ready.return_value = True
            good_src.is_http_403 = False
            good_src.failed_early = False
            good_src.real_frames_read = 0

            with patch.object(cog, "ensure_voice", new=AsyncMock(return_value=fake_vc)), \
                 patch.object(cog, "get_dedicated_text_channel", new=AsyncMock(return_value=(dedicated_chan if use_dedicated else None))), \
                 patch.object(cog.service, "search_and_extract", side_effect=_fake_search), \
                 patch.object(cog.service, "refresh_stream_url", new=AsyncMock(return_value=trk.stream_url)), \
                 patch.object(cog.service, "create_verified_audio_source", new=AsyncMock(return_value=good_src)):
                await cog.slash_play.callback(cog, interaction, query="Tum Mile", platform="auto")
                await asyncio.sleep(0.05)

            return edited_views, dedicated_chan, interaction

        try:
            # 1. Slow cold search (>80ms) must emit PlayProgressLayoutView then edit in-place with MusicPlayerLayoutView
            views1, _, inter1 = await _run_play_scenario(guild_id=555001, search_delay=0.14, use_dedicated=False)
            self.assertEqual(inter1.response.defer.await_count, 1)
            self.assertGreaterEqual(len(views1), 2)
            self.assertIsInstance(views1[0], music_mod.PlayProgressLayoutView)
            self.assertIsInstance(views1[-1], music_mod.MusicPlayerLayoutView)
            for v in views1:
                payload = v.to_components()
                self.assertTrue(isinstance(payload, list) and len(payload) >= 1)

            # 2. Fast cache hit (<80ms) skips PlayProgressLayoutView and sends single clean card to dedicated channel
            views2, ded_chan2, inter2 = await _run_play_scenario(guild_id=555002, search_delay=0.0, use_dedicated=True)
            self.assertFalse(any(isinstance(v, music_mod.PlayProgressLayoutView) for v in views2))
            self.assertEqual(ded_chan2.send.await_count, 1)
            sent_view = ded_chan2.send.call_args.kwargs["view"]
            self.assertIsInstance(sent_view, music_mod.MusicPlayerLayoutView)
            self.assertTrue(isinstance(sent_view.to_components(), list) and len(sent_view.to_components()) >= 1)
            inter2.followup.send.assert_awaited_once()
        finally:
            cog.service.remove_queue(555001)
            cog.service.remove_queue(555002)


if __name__ == "__main__":
    unittest.main()
