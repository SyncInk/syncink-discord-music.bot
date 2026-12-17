import asyncio
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, r"d:\SyncInkRadio")

import discord
import cogs.music as music_mod
from services.artwork_service import ArtworkService
from services.music_service import MusicService, Track
MAIN_LOGO_URL = music_mod.MAIN_LOGO_URL
from services.track_cleaner import clean_track_metadata


def _extract_thumbnail_urls(layout_view: discord.ui.LayoutView) -> list[str]:
    urls: list[str] = []
    payload = layout_view.to_components()

    def _walk(nodes):
        if isinstance(nodes, list):
            for n in nodes:
                _walk(n)
        elif isinstance(nodes, dict):
            # Component type 11 = Thumbnail, nested under Section (type 9) accessory
            if nodes.get("type") == 11 and isinstance(nodes.get("media"), dict):
                urls.append(nodes["media"].get("url", ""))
            for k in ("accessory", "components"):
                if k in nodes:
                    _walk(nodes[k])

    _walk(payload)
    return urls


class TestNowPlayingArtworkCardSync(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = MagicMock()
        self.bot.user = MagicMock()
        self.bot.user.id = 1500567606648897819
        self.cog = music_mod.Music(self.bot)
        self.svc = self.cog.service
        self.svc._search_cache.clear()
        self.svc._stream_cache.clear()
        ArtworkService._cache.clear()

    async def asyncSetUp(self):
        self.bot.loop = asyncio.get_running_loop()
        from database import db
        self._db_fetch_patch = patch.object(db, "fetchrow", new=AsyncMock(return_value=None))
        self._db_exec_patch = patch.object(db, "execute", new=AsyncMock(return_value=None))
        self._db_fetch_patch.start()
        self._db_exec_patch.start()

    async def asyncTearDown(self):
        self._db_fetch_patch.stop()
        self._db_exec_patch.stop()

    def _make_member(self, uid: int = 101):
        vc_ch = MagicMock(spec=discord.VoiceChannel)
        vc_ch.id = 9001
        vc_ch.name = "Music VC"
        m = MagicMock(spec=discord.Member)
        m.id = uid
        m.name = "Listener"
        m.display_name = "Listener"
        m.mention = f"<@{uid}>"
        m.bot = False
        m.voice = SimpleNamespace(channel=vc_ch)
        return m

    def _make_fake_vc(self, members=None):
        vc = MagicMock()
        vc.is_connected.return_value = True
        vc.is_playing.return_value = False
        vc.is_paused.return_value = False
        vc.play = MagicMock()
        vc.stop = MagicMock()
        vc.channel = SimpleNamespace(id=9001, name="Music VC", members=members or [])
        return vc

    def test_sooraj_dooba_hain_clean_title(self):
        title, artist = clean_track_metadata(
            "'Sooraj Dooba Hain' FULL AUDIO Song | Roy | Arijit singh|Ranbir Kapoor | Arjun Rampal | T-Series",
            "T-Series",
        )
        self.assertEqual(title, "Sooraj Dooba Hain")
        self.assertEqual(artist, "Arijit singh")

    async def test_first_play_updates_card_when_deferred_artwork_arrives_late(self):
        """
        Deferred artwork resolving AFTER the Discord Now Playing card is sent
        must edit that card in-place without blocking /play.
        """
        gid = 610001
        q = self.svc.get_queue(gid)
        try:
            q.voice_client = self._make_fake_vc()
            member = self._make_member()
            official_cover = "https://is1-ssl.mzstatic.com/image/thumb/sooraj_dooba_600x600bb.jpg"

            art_gate = asyncio.Event()

            async def _slow_artwork(*args, **kwargs):
                await art_gate.wait()
                return official_cover

            trk = Track(
                title="'Sooraj Dooba Hain' FULL AUDIO Song",
                clean_title="Sooraj Dooba Hain",
                author="Arijit Singh",
                duration=264,
                url="https://www.youtube.com/watch?v=atPc4PDEp24",
                stream_url="https://cdn.example/opus251",
                thumbnail=None,  # deferred during /play search
                platform="youtube",
                requested_by=member,
                _stream_resolved_at=1e12,
                _stream_expires_at=9e12,
            )

            posted_msg = MagicMock()
            posted_msg.edit = AsyncMock()
            sent_views = []

            async def _edit_orig(**kwargs):
                if kwargs.get("view") is not None:
                    sent_views.append(kwargs["view"])
                return posted_msg

            ch = MagicMock(spec=discord.TextChannel)
            ch.id = 7001
            ch.mention = "<#7001>"

            inter = MagicMock(spec=discord.Interaction)
            inter.guild = MagicMock(spec=discord.Guild, id=gid)
            inter.guild_id = gid
            inter.user = member
            inter.channel = ch
            inter.channel_id = ch.id
            inter.created_at = discord.utils.utcnow()
            inter.response = MagicMock()
            inter.response.defer = AsyncMock()
            inter.response.is_done = MagicMock(return_value=True)
            inter.edit_original_response = AsyncMock(side_effect=_edit_orig)
            inter.followup = MagicMock(send=AsyncMock())

            src_mock = MagicMock(is_http_403=False, failed_early=False, real_frames_read=0)
            src_mock.wait_until_ready.return_value = True

            with patch.object(self.cog, "ensure_voice", new=AsyncMock(return_value=q.voice_client)), \
                 patch.object(self.cog, "get_dedicated_text_channel", new=AsyncMock(return_value=None)), \
                 patch.object(self.svc, "search_and_extract", new=AsyncMock(return_value=[trk])), \
                 patch.object(self.svc, "refresh_stream_url", new=AsyncMock(return_value=trk.stream_url)), \
                 patch.object(self.svc, "create_verified_audio_source", new=AsyncMock(return_value=src_mock)), \
                 patch.object(ArtworkService, "resolve_official_artwork", side_effect=_slow_artwork):
                # /play completes promptly while artwork is still waiting on art_gate!
                await self.cog.slash_play.callback(self.cog, inter, query="Sooraj Dooba Hain", platform="auto")
                self.assertGreaterEqual(len(sent_views), 1)
                initial_thumbs = _extract_thumbnail_urls(sent_views[-1])
                self.assertEqual(initial_thumbs, [MAIN_LOGO_URL])
                self.assertIs(q.now_playing_message, posted_msg)

                # Now release deferred artwork and let background task update the Discord card
                art_gate.set()
                await asyncio.sleep(0.05)

            self.assertEqual(posted_msg.edit.await_count, 1)
            edited_view = posted_msg.edit.call_args.kwargs["view"]
            self.assertEqual(_extract_thumbnail_urls(edited_view), [official_cover])
            self.assertEqual(trk.thumbnail, official_cover)
        finally:
            self.svc.remove_queue(gid)

    async def test_artwork_resolving_during_inflight_send_edits_post_send(self):
        """
        Even if artwork resolves WHILE Discord REST send() is still in-flight (before now_playing_message
        is assigned), _finalize_now_playing_message must detect the upgrade and edit the message immediately.
        """
        gid = 610002
        q = self.svc.get_queue(gid)
        try:
            q.voice_client = self._make_fake_vc()
            member = self._make_member()
            official_cover = "https://is1-ssl.mzstatic.com/image/thumb/inflight_600x600bb.jpg"

            trk = Track(
                title="Sooraj Dooba Hain",
                clean_title="Sooraj Dooba Hain",
                author="Arijit Singh",
                duration=264,
                url="https://www.youtube.com/watch?v=inflight_case",
                stream_url="https://cdn.example/opus",
                thumbnail=None,
                platform="youtube",
                requested_by=member,
                _stream_resolved_at=1e12,
                _stream_expires_at=9e12,
            )

            art_ready = asyncio.Event()
            send_started = asyncio.Event()

            async def _art_during_send(*args, **kwargs):
                await send_started.wait()
                return official_cover

            sent_msg = MagicMock()
            sent_msg.edit = AsyncMock()

            async def _slow_send(view=None, **kwargs):
                # View initially rendered SyncInk logo
                self.assertEqual(_extract_thumbnail_urls(view), [MAIN_LOGO_URL])
                send_started.set()
                # Yield so artwork task completes while send() is still awaiting REST!
                await asyncio.sleep(0.03)
                art_ready.set()
                return sent_msg

            ch = MagicMock(spec=discord.TextChannel)
            ch.id = 7002
            ch.guild = SimpleNamespace(id=gid)
            ch.send = AsyncMock(side_effect=_slow_send)
            q.text_channel = ch
            q.tracks = [trk]

            src_mock = MagicMock(is_http_403=False, failed_early=False, real_frames_read=0)
            src_mock.wait_until_ready.return_value = True

            with patch.object(self.svc, "refresh_stream_url", new=AsyncMock(return_value=trk.stream_url)), \
                 patch.object(self.svc, "create_verified_audio_source", new=AsyncMock(return_value=src_mock)), \
                 patch.object(ArtworkService, "resolve_official_artwork", side_effect=_art_during_send):
                await self.cog.advance_queue(q)
                await art_ready.wait()
                await asyncio.sleep(0.02)

            self.assertEqual(sent_msg.edit.await_count, 1)
            edited_view = sent_msg.edit.call_args.kwargs["view"]
            self.assertEqual(_extract_thumbnail_urls(edited_view), [official_cover])
        finally:
            self.svc.remove_queue(gid)

    async def test_late_cover_for_skipped_song_never_overwrites_newer_song(self):
        """
        Skipping Song A while its artwork request is still running must never overwrite
        Song B's card or thumbnail when Song A's late cover returns.
        """
        gid = 610003
        q = self.svc.get_queue(gid)
        try:
            q.voice_client = self._make_fake_vc()
            member = self._make_member()

            cover_a = "https://is1-ssl.mzstatic.com/image/thumb/wrong_song_a_600.jpg"
            cover_b = "https://is1-ssl.mzstatic.com/image/thumb/correct_song_b_600.jpg"
            release_a = asyncio.Event()

            async def _art_router(title, artist, url, **kwargs):
                if "song_a" in url:
                    await release_a.wait()
                    return cover_a
                return cover_b

            trk_a = Track(
                title="Song A",
                clean_title="Song A",
                author="Artist A",
                duration=200,
                url="https://www.youtube.com/watch?v=song_a",
                stream_url="https://cdn.example/a",
                thumbnail=None,
                platform="youtube",
                requested_by=member,
                _stream_resolved_at=1e12,
                _stream_expires_at=9e12,
            )
            trk_b = Track(
                title="Song B",
                clean_title="Song B",
                author="Artist B",
                duration=210,
                url="https://www.youtube.com/watch?v=song_b",
                stream_url="https://cdn.example/b",
                thumbnail=None,
                platform="youtube",
                requested_by=member,
                _stream_resolved_at=1e12,
                _stream_expires_at=9e12,
            )

            msg_a = MagicMock(delete=AsyncMock(), edit=AsyncMock())
            msg_b = MagicMock(delete=AsyncMock(), edit=AsyncMock())
            ch = MagicMock(spec=discord.TextChannel)
            ch.guild = SimpleNamespace(id=gid)
            ch.send = AsyncMock(side_effect=[msg_a, msg_b])
            q.text_channel = ch
            q.tracks = [trk_a, trk_b]

            src_mock = MagicMock(is_http_403=False, failed_early=False, real_frames_read=0)
            src_mock.wait_until_ready.return_value = True

            with patch.object(self.svc, "refresh_stream_url", new=AsyncMock(return_value="https://cdn.example/ok")), \
                 patch.object(self.svc, "create_verified_audio_source", new=AsyncMock(return_value=src_mock)), \
                 patch.object(ArtworkService, "resolve_official_artwork", side_effect=_art_router):
                # Start Song A (cover_a stays suspended)
                await self.cog.advance_queue(q)
                self.assertIs(q.current_track, trk_a)
                self.assertIs(q.now_playing_message, msg_a)

                # User skips immediately to Song B
                q.manual_skip = True
                await self.cog.advance_queue(q)
                await asyncio.sleep(0.02)
                self.assertIs(q.current_track, trk_b)
                self.assertIs(q.now_playing_message, msg_b)
                self.assertEqual(trk_b.thumbnail, cover_b)

                # Now Song A's late response finally arrives
                edits_before = msg_b.edit.await_count
                release_a.set()
                await asyncio.sleep(0.05)

                # Song B's card and thumbnail MUST NOT be overwritten by Song A!
                self.assertEqual(trk_b.thumbnail, cover_b)
                self.assertEqual(msg_b.edit.await_count, edits_before)
                # Verify msg_b did not get edited with cover_a
                for call in msg_b.edit.await_args_list:
                    urls = _extract_thumbnail_urls(call.kwargs["view"])
                    self.assertNotIn(cover_a, urls)
        finally:
            self.svc.remove_queue(gid)

    async def test_cached_repeat_autoplay_and_logo_fallback_when_none(self):
        """
        1) Cached search hits reuse official cover immediately (0ms).
        2) AutoPlay advances update card when official artwork arrives.
        3) SyncInk MAIN_LOGO_URL is kept cleanly when no official cover exists.
        """
        gid = 610004
        q = self.svc.get_queue(gid)
        try:
            member = self._make_member()
            q.voice_client = self._make_fake_vc(members=[member])
            official_sooraj = "https://is1-ssl.mzstatic.com/image/thumb/sooraj_cached_600.jpg"

            # 1) Populate _search_cache with thumbnail=None (simulating first deferred play),
            #    then resolve & update cache via update_cached_track_artwork.
            trk1 = Track(
                title="Sooraj Dooba Hain",
                clean_title="Sooraj Dooba Hain",
                author="Arijit Singh",
                duration=264,
                url="https://www.youtube.com/watch?v=repeat_sooraj",
                stream_url="",
                thumbnail=None,
                platform="youtube",
                requested_by=member,
            )
            self.svc._search_cache["sooraj dooba hain::auto::1::True::0"] = (
                1e12,
                [{
                    "title": trk1.title,
                    "clean_title": trk1.clean_title,
                    "author": trk1.author,
                    "duration": trk1.duration,
                    "url": trk1.url,
                    "thumbnail": None,
                    "platform": "youtube",
                    "is_live": False,
                    "is_radio": False,
                }],
            )
            self.svc.update_cached_track_artwork(trk1, official_sooraj)

            repeat_tracks = await self.svc.search_and_extract("Sooraj Dooba Hain", member, limit=1, defer_artwork=True)
            self.assertEqual(len(repeat_tracks), 1)
            self.assertEqual(repeat_tracks[0].thumbnail, official_sooraj)

            # 2) AutoPlay track whose thumbnail resolves asynchronously must update card
            auto_cover = "https://is1-ssl.mzstatic.com/image/thumb/autoplay_cover_600.jpg"
            auto_trk = Track(
                title="Ilahi",
                clean_title="Ilahi",
                author="Arijit Singh",
                duration=228,
                url="https://www.youtube.com/watch?v=autoplay_ilahi",
                stream_url="https://cdn.example/auto",
                thumbnail=None,
                platform="youtube",
                requested_by=member,
                is_autoplay=True,
                _stream_resolved_at=1e12,
                _stream_expires_at=9e12,
            )
            auto_gate = asyncio.Event()

            async def _auto_art(*args, **kwargs):
                await auto_gate.wait()
                return auto_cover

            msg_auto = MagicMock(edit=AsyncMock(), delete=AsyncMock())
            ch = MagicMock(spec=discord.TextChannel)
            ch.guild = SimpleNamespace(id=gid)
            ch.send = AsyncMock(return_value=msg_auto)
            q.text_channel = ch
            q.autoplay = True
            q.tracks.clear()
            q.current_track = None

            src_mock = MagicMock(is_http_403=False, failed_early=False, real_frames_read=0)
            src_mock.wait_until_ready.return_value = True

            import services.autoplay_service as ap_mod
            with patch.object(ap_mod.AutoPlayService, "resolve_next_track", new=AsyncMock(return_value=(auto_trk, {"genre": "Bollywood"}))), \
                 patch.object(ap_mod.AutoPlayService, "trigger_prefetch", return_value=None), \
                 patch.object(self.svc, "refresh_stream_url", new=AsyncMock(return_value=auto_trk.stream_url)), \
                 patch.object(self.svc, "create_verified_audio_source", new=AsyncMock(return_value=src_mock)), \
                 patch.object(ArtworkService, "resolve_official_artwork", side_effect=_auto_art):
                await self.cog.advance_queue(q)
                auto_gate.set()
                await asyncio.sleep(0.05)

            self.assertEqual(msg_auto.edit.await_count, 1)
            self.assertEqual(_extract_thumbnail_urls(msg_auto.edit.call_args.kwargs["view"]), [auto_cover])

            # 3) When no cover exists (resolve_official_artwork -> None), card uses SyncInk MAIN_LOGO_URL cleanly
            no_art_trk = Track(
                title="Unknown Underground Track",
                clean_title="Unknown Underground Track",
                author="Indie Artist",
                duration=180,
                url="https://www.youtube.com/watch?v=no_cover_xyz",
                stream_url="https://cdn.example/none",
                thumbnail=None,
                platform="youtube",
                requested_by=member,
                _stream_resolved_at=1e12,
                _stream_expires_at=9e12,
            )
            msg_none = MagicMock(edit=AsyncMock(), delete=AsyncMock())
            ch.send = AsyncMock(return_value=msg_none)
            sent_fallback_views = []
            async def _capture_send(view=None, **kw):
                sent_fallback_views.append(view)
                return msg_none
            ch.send = AsyncMock(side_effect=_capture_send)
            q.tracks = [no_art_trk]
            q.manual_skip = True

            with patch.object(self.svc, "refresh_stream_url", new=AsyncMock(return_value=no_art_trk.stream_url)), \
                 patch.object(self.svc, "create_verified_audio_source", new=AsyncMock(return_value=src_mock)), \
                 patch.object(ArtworkService, "resolve_official_artwork", new=AsyncMock(return_value=None)):
                await self.cog.advance_queue(q)
                await asyncio.sleep(0.05)

            self.assertEqual(_extract_thumbnail_urls(sent_fallback_views[0]), [MAIN_LOGO_URL])
            self.assertEqual(msg_none.edit.await_count, 0)
        finally:
            self.svc.remove_queue(gid)

    async def test_queued_card_and_queue_view_resolve_official_cover(self):
        """
        1) Adding a track to an already-playing queue via /play resolves deferred official artwork
           and edits the 'Queued at position #1' TrackEnqueuedLayoutView card from logo to cover.
        2) Opening /queue sets official artwork thumbnail & refreshes if initially missing.
        3) schedule_pre_resolve still resolves official cover even if stream URL is already cached.
        """
        gid = 610005
        q = self.svc.get_queue(gid)
        try:
            q.voice_client = self._make_fake_vc()
            q.voice_client.is_playing.return_value = True
            member = self._make_member()

            # Currently playing track (with deferred artwork not yet cached)
            cur_trk = Track(
                title="Active Track",
                clean_title="Active Track",
                author="Artist A",
                duration=210,
                url="https://www.youtube.com/watch?v=active_1",
                stream_url="https://cdn.example/active",
                thumbnail=None,
                platform="youtube",
                requested_by=member,
            )
            q.current_track = cur_trk

            queued_cover = "https://is1-ssl.mzstatic.com/image/thumb/queued_600x600bb.jpg"
            queued_trk = Track(
                title="Queued Song",
                clean_title="Queued Song",
                author="Artist B",
                duration=240,
                url="https://www.youtube.com/watch?v=queued_2",
                stream_url="https://cdn.example/queued",
                thumbnail=None,  # deferred by /play
                platform="youtube",
                requested_by=member,
                _stream_resolved_at=1e12,
                _stream_expires_at=9e12,
            )

            art_gate = asyncio.Event()

            async def _slow_q_art(title, *args, **kwargs):
                await art_gate.wait()
                return queued_cover

            enq_msg = MagicMock(edit=AsyncMock(), delete=AsyncMock())
            sent_enq_views = []

            async def _followup_send(embed=None, view=None, wait=False, **kw):
                if view is not None:
                    sent_enq_views.append(view)
                return enq_msg

            async def _capture_edit_orig(view=None, **kw):
                if view is not None:
                    sent_enq_views.append(view)
                return enq_msg

            inter = MagicMock(spec=discord.Interaction)
            inter.guild = SimpleNamespace(id=gid, voice_client=q.voice_client)
            inter.guild_id = gid
            inter.user = member
            inter.channel_id = 7005
            inter.channel = MagicMock(spec=discord.TextChannel, id=7005)
            inter.response = MagicMock(
                is_done=MagicMock(return_value=True),
                defer=AsyncMock(),
                send_message=AsyncMock(),
            )
            inter.followup = MagicMock(send=AsyncMock(side_effect=_followup_send))
            inter.edit_original_response = AsyncMock(side_effect=_capture_edit_orig)
            inter.original_response = AsyncMock(return_value=enq_msg)
            inter.delete_original_response = AsyncMock()

            with patch.object(self.cog, "ensure_voice", new=AsyncMock(return_value=q.voice_client)), \
                 patch.object(self.cog, "get_dedicated_text_channel", new=AsyncMock(return_value=None)), \
                 patch.object(self.svc, "search_and_extract", new=AsyncMock(return_value=[queued_trk])), \
                 patch.object(ArtworkService, "resolve_official_artwork", side_effect=_slow_q_art):
                await self.cog.slash_play.callback(self.cog, inter, query="Queued Song", platform="auto")
                self.assertEqual(len(q.tracks), 1)
                self.assertEqual(len(sent_enq_views), 1)
                self.assertEqual(_extract_thumbnail_urls(sent_enq_views[0]), [MAIN_LOGO_URL])

                # Release deferred artwork -> edits TrackEnqueuedLayoutView message with official cover
                art_gate.set()
                await asyncio.sleep(0.05)

            self.assertEqual(queued_trk.thumbnail, queued_cover)
            self.assertGreaterEqual(enq_msg.edit.await_count, 1)
            edited_enq = enq_msg.edit.call_args.kwargs["view"]
            self.assertEqual(_extract_thumbnail_urls(edited_enq), [queued_cover])

            # /queue embed picks official cover thumbnail for upcoming queued song
            q_emb = self.cog.build_queue_embed(q)
            self.assertEqual(q_emb.thumbnail.url, queued_cover)

            # _send_or_refresh_queue_view upgrades deferred Queue embed thumbnail once resolved
            q_msg = MagicMock(edit=AsyncMock())
            q_inter = MagicMock(spec=discord.Interaction)
            q_inter.user = member
            q_inter.response = MagicMock(is_done=MagicMock(return_value=False), send_message=AsyncMock())
            q_inter.original_response = AsyncMock(return_value=q_msg)
            q_inter.followup = MagicMock(send=AsyncMock(return_value=q_msg))
            deferred_q_trk = Track(
                title="Queue Lazy Art",
                clean_title="Queue Lazy Art",
                author="Artist D",
                duration=220,
                url="https://www.youtube.com/watch?v=lazy_q",
                stream_url="https://cdn.example/lazy",
                thumbnail=None,
                platform="youtube",
                requested_by=member,
            )
            q.current_track.thumbnail = None
            q.tracks = [deferred_q_trk]
            q_lazy_art = "https://is1-ssl.mzstatic.com/image/thumb/q_lazy_600x600bb.jpg"
            with patch.object(ArtworkService, "resolve_official_artwork", new=AsyncMock(return_value=q_lazy_art)):
                await self.cog._send_or_refresh_queue_view(q_inter, q, member.id, is_interaction=True, ephemeral=True)
                await asyncio.sleep(0.05)
            self.assertEqual(q_msg.edit.await_count, 1)
            self.assertEqual(q_msg.edit.call_args.kwargs["embed"].thumbnail.url, q_lazy_art)

            # schedule_pre_resolve must still resolve artwork when stream URL is already cached
            q2_trk = Track(
                title="StreamCachedNoArt",
                clean_title="StreamCachedNoArt",
                author="Artist C",
                duration=200,
                url="https://www.youtube.com/watch?v=stream_cached_3",
                stream_url="https://cdn.example/cached",
                thumbnail=None,
                platform="youtube",
                requested_by=member,
                _stream_resolved_at=1e12,
                _stream_expires_at=9e12,
            )
            q.tracks = [q2_trk]
            q.preresolve_task = None
            pre_cover = "https://is1-ssl.mzstatic.com/image/thumb/pre_600x600bb.jpg"
            with patch.object(ArtworkService, "resolve_official_artwork", new=AsyncMock(return_value=pre_cover)):
                self.svc.schedule_pre_resolve(q, delay=0.0)
                if q.preresolve_task:
                    await q.preresolve_task
            self.assertEqual(q2_trk.thumbnail, pre_cover)
        finally:
            self.svc.remove_queue(gid)


if __name__ == "__main__":
    unittest.main()
