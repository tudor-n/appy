"""The taste maintenance loop: the library index, the artist tags and the music note are
kept fresh in the background, and a bad boot (Spotify, the model or the Mac down) heals."""
import contextlib
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path

from spotify import SpotifyError, SpotifyRateLimited
from taste.library import Library
from taste.maintenance import MAX_AGE_S, NOTE_EVERY_S, RETRY_S, Maintenance
from taste.note import NoteReader
from tests.test_taste_note import TEXT, FakeMemory


class FakeSpotify:
    """What Library.build reads; `down` makes every call fail."""

    def __init__(self, down=False):
        self.down, self.calls = down, 0
        self.limited = None  # a SpotifyRateLimited every call raises
        self.liked = [{"uri": "spotify:track:1", "title": "Enter Sandman", "artists": ["Metallica"],
                       "album": "Metallica", "album_uri": "spotify:album:m"}]

    def _call(self):
        self.calls += 1
        if self.limited is not None:
            raise self.limited
        if self.down:
            raise SpotifyError("I can't reach Spotify right now.")

    def user_id(self):
        self._call()
        return "tudor"

    def saved_tracks_full(self):
        self._call()
        return list(self.liked)

    def my_playlists_full(self):
        self._call()
        return []

    def playlist_tracks(self, pid):
        self._call()
        return []


class FakeMatcher:
    def __init__(self):
        self.refreshed = 0

    def refresh(self):
        self.refreshed += 1


class FakeTags:
    def __init__(self, works=True):
        self.works, self.tagged, self.asked = works, set(), []

    def missing(self, artists):
        return [a for a in artists if a not in self.tagged]

    def tag_missing(self, artists):
        self.asked.append(list(artists))
        if not self.works:
            return 0
        todo = self.missing(artists)
        self.tagged.update(todo)
        return len(todo)


class Clock:
    def __init__(self, t=10_000.0):
        self.t = t

    def __call__(self):
        return self.t


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "library.json"
        self.wall = Clock(1_000_000.0)  # the library's built_at
        self.clock = Clock()  # the loop's schedule
        self.sp = FakeSpotify()
        self.library = Library(self.path, spotify=self.sp, clock=self.wall)
        self.matcher, self.tags = FakeMatcher(), FakeTags()
        self.memory = FakeMemory(TEXT)
        self.reader = NoteReader(self.memory, self.library)
        self.log = io.StringIO()
        quiet = contextlib.redirect_stdout(self.log)
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def loop(self, **kw):
        return Maintenance(self.library, self.matcher, self.tags, self.reader,
                           clock=self.clock, **kw)

    def later(self, seconds):
        self.clock.t += seconds
        self.wall.t += seconds

    def test_a_good_boot_builds_tags_and_reads_the_note(self):
        m = self.loop()
        m.step()
        self.assertTrue(self.library.ready)
        self.assertEqual(self.matcher.refreshed, 1)
        self.assertEqual(self.tags.tagged, {"Metallica"})
        self.assertIsNotNone(self.reader.read_at)
        self.assertIn("[music] library: 1 tracks, 1 artists", self.log.getvalue())

    def test_the_library_is_built_after_a_failed_boot_attempt(self):
        self.sp.down = True
        m = self.loop()
        m.step()
        self.assertFalse(self.library.ready)
        self.assertIn("couldn't index the library", self.log.getvalue())
        self.sp.down = False
        calls = self.sp.calls
        self.later(RETRY_S / 2)
        m.step()  # backing off: Spotify isn't asked again yet
        self.assertEqual(self.sp.calls, calls)
        self.later(RETRY_S)
        m.step()
        self.assertTrue(self.library.ready)
        self.assertEqual((self.matcher.refreshed, self.tags.tagged), (1, {"Metallica"}))

    def test_backoff_grows_while_spotify_stays_down(self):
        self.sp.down = True
        m = self.loop()
        attempts = []
        for _ in range(40):  # 40 minutes
            before = self.sp.calls
            m.step()
            attempts.append(self.sp.calls > before)
            self.later(60)
        self.assertLess(sum(attempts), 8)
        self.assertGreater(sum(attempts), 2)
        self.assertEqual(self.log.getvalue().count("couldn't index the library"), 1)  # said once
        self.assertEqual(self.log.getvalue().count("note read"), 1)  # the note was fine all along

    def test_a_loaded_cache_is_used_when_the_rebuild_fails(self):
        Library(self.path, spotify=FakeSpotify(), clock=lambda: self.wall.t - 2 * MAX_AGE_S).build()
        self.sp.down = True
        m = self.loop()
        m.step()
        self.assertTrue(self.library.ready)  # the old cache serves
        self.assertEqual(self.matcher.refreshed, 1)
        self.assertEqual(self.tags.asked, [["Metallica"]])
        self.assertIn("couldn't index the library", self.log.getvalue())

    def test_a_rate_limited_build_waits_until_the_block_ends(self):
        # Finding: Spotify asked for ~15.8 h; the loop's 2-30 min backoff kept calling
        Library(self.path, spotify=FakeSpotify(), clock=lambda: self.wall.t - 2 * MAX_AGE_S).build()
        block = 56743.0
        self.sp.limited = SpotifyRateLimited(self.wall.t + block, "playlists", now=self.wall.t)
        m = self.loop()
        m.step()
        self.assertTrue(self.library.ready)  # the old index serves meanwhile
        calls = self.sp.calls
        for _ in range(10):
            self.later(block / 10 - 1)
            m.step()
        self.assertEqual(self.sp.calls, calls)  # not asked again before the block ends
        self.sp.limited = None
        self.later(10)
        m.step()
        self.assertGreater(self.sp.calls, calls)
        self.assertEqual(self.log.getvalue().count("couldn't index the library"), 1)
        self.assertIn("slow down on playlists", self.log.getvalue())

    def test_a_short_rate_limit_keeps_the_normal_backoff(self):
        self.sp.limited = SpotifyRateLimited(self.wall.t + 5, "playlists", now=self.wall.t)
        m = self.loop()
        m.step()
        calls = self.sp.calls
        self.sp.limited = None
        self.later(RETRY_S - 1)
        m.step()
        self.assertEqual(self.sp.calls, calls)
        self.later(1)
        m.step()
        self.assertTrue(self.library.ready)

    def test_a_stale_mark_triggers_a_rebuild(self):
        m = self.loop()
        m.step()
        calls = self.sp.calls
        self.later(60)
        m.step()
        self.assertEqual(self.sp.calls, calls)  # fresh: nothing to do
        self.library.mark_stale()  # Appy edited a playlist
        self.later(60)
        m.step()
        self.assertGreater(self.sp.calls, calls)
        self.assertEqual(self.matcher.refreshed, 2)

    def test_an_old_index_is_rebuilt(self):
        m = self.loop()
        m.step()
        calls = self.sp.calls
        self.later(MAX_AGE_S + 1)
        m.step()
        self.assertGreater(self.sp.calls, calls)

    def test_tags_retry_when_the_model_was_down(self):
        self.tags.works = False
        m = self.loop()
        m.step()
        self.assertEqual(self.tags.tagged, set())
        self.tags.works = True
        self.later(RETRY_S + 1)
        m.step()
        self.assertEqual(self.tags.tagged, {"Metallica"})

    def test_the_note_is_read_after_a_failed_first_read(self):
        self.memory.fail = True
        m = self.loop()
        m.step()
        self.assertIsNone(self.reader.read_at)
        self.memory.fail = False
        self.later(RETRY_S + 1)
        m.step()
        self.assertIsNotNone(self.reader.read_at)
        self.assertIn("heavy", self.reader.note.vibe_artists)

    def test_the_note_is_read_again_every_few_minutes(self):
        m = self.loop()
        m.step()
        first = self.reader.read_at
        self.memory.text = TEXT + "\n- Dislike: Nickelback.\n"
        self.later(60)
        m.step()
        self.assertEqual(self.reader.read_at, first)  # not yet
        self.later(NOTE_EVERY_S)
        m.step()
        self.assertGreater(self.reader.read_at, first)
        self.assertIn("Nickelback", self.reader.note.dislike_artists)

    def test_the_note_is_made_when_missing(self):
        self.memory.text = None
        m = self.loop()
        m.step()
        self.assertEqual(len(self.memory.remembered), 1)
        self.assertIsNotNone(self.reader.read_at)

    def test_quiet_when_nothing_changes(self):
        m = self.loop()
        m.step()
        self.log.truncate(0)
        self.log.seek(0)
        for _ in range(12):  # an hour and a half: two note reads, nothing new
            self.later(450)
            m.step()
        self.assertEqual(self.log.getvalue(), "")

    def test_never_raises(self):
        def boom(*a, **kw):
            raise RuntimeError("bug")
        self.matcher.refresh = boom
        self.tags.tag_missing = boom
        self.reader.refresh = boom
        m = self.loop()
        m.step()  # each job fails on its own
        self.library.build = boom
        self.library.mark_stale()
        self.later(RETRY_S + 1)
        m.step()

    def test_the_loop_runs_until_stopped(self):
        m = self.loop(tick=0.01)
        t = threading.Thread(target=m.run, daemon=True)
        t.start()
        m.wake()
        for _ in range(200):
            if self.library.ready:
                break
            threading.Event().wait(0.01)
        m.stop()
        t.join(2)
        self.assertFalse(t.is_alive())
        self.assertTrue(self.library.ready)


if __name__ == "__main__":
    unittest.main()
