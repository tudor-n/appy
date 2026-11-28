"""The picker and the vibe words: choosing Tudor's songs for a vibe or a seed song."""
import random
import threading
import time
import unittest
from pathlib import Path

from taste.library import Library, Track
from taste.llm import JsonLLM, LLMError
from taste.note import MusicNote
from taste.picker import Picker, TasteNotReady
from taste.tags import ArtistTags
from taste.vibes import map_words
from tests.test_taste_match import fixture_library

TAGS = Path(__file__).parent / "fixtures" / "tags_small.json"
NOW = 1_800_000_000.0


class Clock:
    def __init__(self, now=NOW):
        self.now = now

    def __call__(self):
        return self.now


def make(note=None, seed=1, clock=None):
    lib = fixture_library()
    tags = ArtistTags(TAGS, library=lib)
    assert tags.ready
    return Picker(lib, tags, note=note, rng=random.Random(seed), clock=clock or Clock()), lib, tags


def by_title(lib, title, artist=None):
    return next(t for t in lib.tracks() if t.title.startswith(title) and (artist is None or t.artist == artist))


class PickerTests(unittest.TestCase):
    def test_picks_match_the_vibe(self):
        picker, lib, tags = make()
        got = picker.pick({"heavy"}, 8)
        self.assertEqual(len(got), 8)
        self.assertEqual(len({t.uri for t in got}), 8)
        for t in got:
            self.assertTrue(any("heavy" in tags.vibes(a) for a in t.artists), t.label)

    def test_playlist_names_count_as_a_vibe_word(self):
        picker, lib, _ = make()
        got = picker.pick({"cruising"}, 3)
        self.assertEqual({t.artist for t in got}, {"The Cars", "Simple Minds", "Player", "Barrett Strong"} & {t.artist for t in got})
        self.assertTrue(all(any("cruising" in p for p in t.playlists) for t in got))

    def test_note_artists_weighted_up(self):
        def share(note):
            picker, *_ = make(note=note, seed=7)
            hits = 0
            for _ in range(500):
                hits += picker.pick({"heavy"}, 1)[0].artist == "AC/DC"
            return hits
        plain = share(None)
        noted = share(MusicNote(vibe_artists={"heavy": {"ac dc"}}))
        self.assertGreater(noted, plain * 2)

    def test_note_can_be_a_live_reader(self):
        picker, *_ = make(note=lambda: MusicNote(dislike_artists={"metallica"}))
        for _ in range(30):
            self.assertNotIn("Metallica", {t.artist for t in picker.pick({"heavy"}, 6)})

    def test_no_repeat_within_two_hours(self):
        clock = Clock()
        picker, lib, _ = make(clock=clock)
        recent, old = by_title(lib, "Enter Sandman"), by_title(lib, "Nightrain")
        picker.played(recent.uri, NOW - 3600)
        picker.played(old.uri, NOW - 7300)
        seen = set()
        for _ in range(60):
            seen |= {t.uri for t in picker.pick({"heavy"}, 6)}
        self.assertNotIn(recent.uri, seen)
        self.assertIn(old.uri, seen)
        clock.now = NOW + 7200  # two hours on, the recent one is fair game again
        seen = set()
        for _ in range(60):
            seen |= {t.uri for t in picker.pick({"heavy"}, 6)}
        self.assertIn(recent.uri, seen)

    def test_exclude_is_respected(self):
        picker, lib, _ = make()
        ex = {t.uri for t in lib.tracks() if t.artist == "Metallica"}
        for _ in range(30):
            self.assertFalse(ex & {t.uri for t in picker.pick({"heavy"}, 6, exclude=ex)})

    def test_no_more_than_two_in_a_row_by_one_artist(self):
        for seed in range(30):
            picker, lib, _ = make(seed=seed)
            got = [t.artist for t in picker.pick({"heavy"}, 12)]
            for i in range(2, len(got)):
                self.assertFalse(got[i] == got[i - 1] == got[i - 2], got)

    def test_variety_holds_across_calls(self):
        for seed in range(30):
            picker, lib, _ = make(seed=seed)
            for i, t in enumerate([by_title(lib, "Enter Sandman"), by_title(lib, "One")]):
                picker.played(t.uri, NOW - 100 + i)
            first = picker.pick({"heavy"}, 1)
            self.assertNotEqual(first[0].artist, "Metallica")

    def test_dislikes_never_picked(self):
        note = MusicNote(dislike_songs={("enter sandman", "metallica")},
                         dislike_artists={"ozzy osbourne"})
        picker, *_ = make(note=note)
        for _ in range(100):
            for t in picker.pick({"heavy"}, 10):
                self.assertNotEqual(t.title, "Enter Sandman")
                self.assertNotEqual(t.artist, "Ozzy Osbourne")
        # also never through the widening and liked-songs fallbacks
        picker, *_ = make(note=MusicNote(dislike_artists={"Guns N Roses"}))
        for _ in range(20):
            self.assertNotIn("Guns N' Roses", {t.artist for t in picker.pick({"zzz"}, 40)})

    def test_seed_vibe_drives_continuation(self):
        picker, lib, tags = make()
        seed = by_title(lib, "Smooth Operator")  # Sade: smooth, romantic
        for _ in range(20):
            got = picker.pick(set(), 4, seed=seed)
            self.assertNotIn(seed.uri, {t.uri for t in got})
            self.assertEqual(len(got), 4)
            for t in got:
                self.assertTrue({"smooth", "romantic"} & set().union(*(tags.vibes(a) for a in t.artists)), t.label)

    def test_widens_for_rare_vibe(self):
        picker, lib, tags = make()
        romantic = {t.uri for t in lib.tracks()
                    if "romantic" in set().union(*(tags.vibes(a) for a in t.artists))}
        self.assertLess(len(romantic), 12)
        got = picker.pick({"romantic"}, 12)
        self.assertEqual(len(got), 12)
        self.assertTrue(romantic <= {t.uri for t in got})

    def test_unknown_word_falls_back_to_liked_songs(self):
        picker, *_ = make()
        got = picker.pick({"winter"}, 5)
        self.assertEqual(len(got), 5)
        self.assertTrue(all(t.liked for t in got))

    def test_returns_fewer_only_when_the_library_runs_out(self):
        picker, lib, _ = make()
        got = picker.pick({"heavy"}, 500)
        self.assertEqual(len({t.uri for t in got}), len(got))
        self.assertGreater(len(got), 20)

    def test_not_ready_says_so(self):
        lib = Library(Path("/nonexistent/library.json"))
        tags = ArtistTags(Path("/nonexistent/tags.json"), library=lib)
        with self.assertRaises(TasteNotReady) as cm:
            Picker(lib, tags).pick({"chill"}, 3)
        self.assertEqual(str(cm.exception), "I'm still learning your library, give me a minute.")
        lib2 = fixture_library()  # library fine, tags empty
        with self.assertRaises(TasteNotReady):
            Picker(lib2, ArtistTags(Path("/nonexistent/tags.json"), library=lib2)).pick({"chill"}, 3)

    def test_same_seed_same_picks(self):
        a = [t.uri for t in make(seed=3)[0].pick({"chill"}, 6)]
        b = [t.uri for t in make(seed=3)[0].pick({"chill"}, 6)]
        self.assertEqual(a, b)

    def test_follows_a_changed_library_or_tags(self):
        picker, lib, tags = make()
        picker.pick({"heavy"}, 3)
        tags._tags["radiohead"] = {"vibes": ["heavy"], "genres": []}
        seen = set()
        for _ in range(80):
            seen |= {t.artist for t in picker.pick({"heavy"}, 8)}
        self.assertIn("Radiohead", seen)

    def test_fast_on_a_big_library(self):
        lib = Library(Path("/nonexistent/x.json"))
        tracks = [Track(f"spotify:track:{i}", f"Song {i}", (f"Artist {i % 150}",), "A", "al", i % 3 == 0,
                        (f"list {i % 7}",)) for i in range(800)]
        lib._swap(1.0, tracks, [])
        tags = ArtistTags(Path("/nonexistent/t.json"), library=lib)
        tags._tags = {f"artist {i}": {"vibes": [["chill", "heavy", "focus"][i % 3]], "genres": []} for i in range(150)}
        picker = Picker(lib, tags, rng=random.Random(1), clock=Clock())
        picker.pick({"chill"}, 20)  # builds the index
        start = time.perf_counter()
        for _ in range(20):
            picker.pick({"chill"}, 20)
        self.assertLess((time.perf_counter() - start) / 20, 0.020)

    def test_played_is_thread_safe(self):
        picker, lib, _ = make()
        uris = [t.uri for t in lib.tracks()]
        errors = []

        def work():
            try:
                for i in range(200):
                    picker.played(uris[i % len(uris)], NOW - i)
                    picker.pick({"chill"}, 3)
            except Exception as e:  # pragma: no cover
                errors.append(e)
        threads = [threading.Thread(target=work) for _ in range(4)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(errors, [])


class FakeLLM:
    def __init__(self, answer=None, error=None, block=None):
        self.calls, self.answer, self.error, self.block = [], answer, error, block

    def complete_json(self, prompt, schema, timeout=None):
        self.calls.append((prompt, timeout))
        if self.block:
            self.block.wait(10)
        if self.error:
            raise self.error
        return self.answer


class VibeWordTests(unittest.TestCase):
    def test_keyword_shortcut(self):
        llm = FakeLLM(error=AssertionError("must not be asked"))
        self.assertEqual(map_words("something relaxing", llm), {"chill"})
        self.assertEqual(map_words("heavy workout music", llm), {"heavy", "energetic"})
        self.assertEqual(map_words("music for coding", llm), {"focus"})
        self.assertEqual(map_words("Sad and happy", llm), {"sad", "upbeat"})
        self.assertEqual(llm.calls, [])

    def test_playlist_words_kept(self):
        llm = FakeLLM(error=AssertionError("must not be asked"))
        self.assertEqual(map_words("some winter songs", llm, playlist_words={"winter", "cruising"}),
                         {"winter"})
        self.assertEqual(map_words("heavy cruising", llm, playlist_words={"cruising"}),
                         {"heavy", "cruising"})

    def test_llm_only_when_nothing_matched(self):
        llm = FakeLLM(answer={"vibes": ["focus", "chill", "bogus"]})
        self.assertEqual(map_words("music for soldering at 2 am", llm), {"focus", "chill"})
        self.assertEqual(len(llm.calls), 1)
        self.assertEqual(llm.calls[0][1], 3.0)

    def test_llm_failure_falls_back_to_chill(self):
        self.assertEqual(map_words("whatever", FakeLLM(error=LLMError("down"))), {"chill"})
        self.assertEqual(map_words("whatever", FakeLLM(answer={"vibes": []})), {"chill"})
        self.assertEqual(map_words("whatever", FakeLLM(answer={"nope": 1})), {"chill"})
        self.assertEqual(map_words("whatever", None), {"chill"})

    def test_llm_timeout_falls_back(self):
        gate = threading.Event()
        llm = FakeLLM(answer={"vibes": ["heavy"]}, block=gate)
        start = time.monotonic()
        try:
            self.assertEqual(map_words("whatever", llm, timeout=0.2), {"chill"})
        finally:
            gate.set()
        self.assertLess(time.monotonic() - start, 1.5)

    def test_jsonllm_passes_the_timeout_on(self):
        seen = {}

        class Client:
            class chat:
                class completions:
                    @staticmethod
                    def create(**kw):
                        seen.update(kw)
                        raise TimeoutError("slow")
        with self.assertRaises(LLMError):
            JsonLLM(Client, "m").complete_json("p", {}, timeout=2.5)
        self.assertEqual(seen["timeout"], 2.5)
        seen.clear()
        with self.assertRaises(LLMError):
            JsonLLM(Client, "m").complete_json("p", {})
        self.assertNotIn("timeout", seen)


if __name__ == "__main__":
    unittest.main()
