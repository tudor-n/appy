"""The picker and the vibe words: choosing Tudor's songs for a vibe or a seed song."""
import json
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
from tests.fakes import capture_stdout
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


def more_heavy(lib, tags):
    """Three more heavy artists, two songs each: the fixture's 15 heavy songs are by 5 artists,
    and with no more than 2 by one artist in any 10, only 7 of them fit in a row."""
    names = ("Slayer", "Megadeth", "Iron Maiden")
    extra = [Track(f"spotify:track:heavy-{a.replace(' ', '')}{i}", f"{a} song {i}", (a,), "A", "al", False, ())
             for a in names for i in range(2)]
    lib._swap(lib.built_at + 1, lib.tracks() + extra, lib.playlists())
    tags._tags.update({a.lower(): {"vibes": ["heavy"], "genres": []} for a in names})


def by_title(lib, title, artist=None):
    return next(t for t in lib.tracks() if t.title.startswith(title) and (artist is None or t.artist == artist))


class PickerTests(unittest.TestCase):
    def test_picks_match_the_vibe(self):
        picker, lib, tags = make()
        more_heavy(lib, tags)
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

    def test_add_dislike_applies_at_once(self):
        picker, *_ = make()
        picker.add_dislike(("Enter Sandman", "Metallica"), None)
        picker.add_dislike(None, "Ozzy Osbourne")
        for _ in range(60):
            for t in picker.pick({"heavy"}, 10):
                self.assertNotEqual(t.title, "Enter Sandman")
                self.assertNotEqual(t.artist, "Ozzy Osbourne")
        picker.add_dislike(None, "Guns N' Roses")
        picker.add_dislike(None, None)  # nothing to add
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
        tags._version += 1  # what tag_missing does when it adds tags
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


def synthetic(rows, liked=False):
    """rows: (artist, title, vibes, playlists); a Picker over them with matching tags."""
    lib = Library(Path("/nonexistent/x.json"))
    tracks = [Track(f"spotify:track:{i}", title, (artist,), "A", "al", liked, tuple(pl))
              for i, (artist, title, _v, pl) in enumerate(rows)]
    lib._swap(1.0, tracks, [])
    tags = ArtistTags(Path("/nonexistent/t.json"), library=lib)
    tags._tags = {a.lower(): {"vibes": list(v), "genres": []} for a, _t, v, _p in rows}
    return Picker(lib, tags, rng=random.Random(1), clock=Clock()), lib, tags


class FixRoundTests(unittest.TestCase):
    def test_last_resort_tops_up_and_keeps_dislikes(self):
        picker, lib, _ = make(note=MusicNote(dislike_artists={"ozzy osbourne"}))
        # three Metallica songs no version of which was played (Whiplash - Remastered is the live one's)
        keep = {by_title(lib, t).uri for t in ("Nothing Else Matters", "One", "The Unforgiven III")}
        for t in lib.tracks():
            if t.uri not in keep:
                picker.played(t.uri, NOW - 60)
        got = picker.pick({"heavy"}, 10)
        self.assertEqual(len(got), 10)
        self.assertTrue(keep <= {t.uri for t in got})
        self.assertNotIn("Ozzy Osbourne", {t.artist for t in got})

    def test_last_resort_draws_from_the_widened_pool_only(self):
        picker, lib, _ = make()
        for t in lib.tracks():
            picker.played(t.uri, NOW - 60)
        got = picker.pick({"heavy"}, 100)
        self.assertGreater(len(got), 5)
        self.assertNotIn("Hello Euphoria", {t.title for t in got})  # not heavy-ish, not liked

    def test_nothing_pickable_returns_empty(self):
        picker, lib, _ = make()
        everything = {t.uri for t in lib.tracks()}
        self.assertEqual(picker.pick({"heavy"}, 5, exclude=everything), [])
        picker, *_ = make(note=MusicNote(dislike_artists={a for t in lib.tracks() for a in t.artists}))
        self.assertEqual(picker.pick({"heavy"}, 5), [])

    def test_one_artist_is_capped_when_others_exist(self):
        rows = [("Solo", f"S{i}", {"chill"}, []) for i in range(30)]
        rows += [(f"Other {i}", f"O{i}", {"chill"}, []) for i in range(6)]
        for seed in range(10):
            picker, *_ = synthetic(rows)
            picker._rng = random.Random(seed)
            got = picker.pick({"chill"}, 9)
            self.assertEqual(len(got), 9)
            self.assertLessEqual(sum(t.artist == "Solo" for t in got), 3)

    def test_cap_gives_way_when_the_pool_cannot_fill_otherwise(self):
        rows = [("Solo", f"S{i}", {"chill"}, []) for i in range(10)]
        rows += [("Other 1", "O1", {"chill"}, []), ("Other 2", "O2", {"chill"}, [])]
        picker, *_ = synthetic(rows)
        got = picker.pick({"chill"}, 6)  # cap is 2 per artist, which would give only 4
        self.assertEqual(len(got), 6)
        self.assertEqual(sum(t.artist == "Solo" for t in got), 4)

    def test_cap_gives_way_before_recent_songs_come_back(self):
        rows = [("Solo", f"S{i}", {"chill"}, []) for i in range(10)]
        rows += [("Other", "O1", {"chill"}, [])]
        rows += [("Recent 1", "R1", {"chill"}, []), ("Recent 2", "R2", {"chill"}, [])]
        for seed in range(10):
            picker, lib, _ = synthetic(rows)
            picker._rng = random.Random(seed)
            for t in lib.tracks():
                if t.artist.startswith("Recent"):
                    picker.played(t.uri, NOW - 60)
            got = picker.pick({"chill"}, 3)  # cap is 1 per artist: Solo + Other fill 2, the 3rd needs the cap lifted
            self.assertEqual(len(got), 3)
            self.assertFalse([t for t in got if t.artist.startswith("Recent")])

    def test_recent_song_returns_only_when_nothing_else_can_fill(self):
        rows = [("Solo", f"S{i}", {"chill"}, []) for i in range(5)] + [("Recent", "R1", {"chill"}, [])]
        picker, lib, _ = synthetic(rows)
        picker.played(by_title(lib, "R1").uri, NOW - 60)
        got = picker.pick({"chill"}, 3)  # two Solo in a row is the most; the third must be the recent one
        self.assertEqual(len(got), 3)
        self.assertEqual([t.title for t in got].count("R1"), 1)

    def test_untagged_seed_still_uses_the_callers_vibes(self):
        picker, lib, tags = make()
        tags._tags.pop("scorpions")
        tags._version += 1
        seed = by_title(lib, "No One Like You")
        for _ in range(10):
            got = picker.pick({"heavy"}, 4, seed=seed)
            self.assertEqual(len(got), 4)
            for t in got:
                self.assertIn("heavy", set().union(*(tags.vibes(a) for a in t.artists)), t.label)

    def test_seed_with_no_vibes_uses_same_genre(self):
        picker, lib, tags = make()
        tags._tags["metallica"] = {"vibes": [], "genres": ["metal"]}
        tags._version += 1
        seed = by_title(lib, "One")
        for _ in range(20):
            self.assertLessEqual({t.artist for t in picker.pick(set(), 2, seed=seed)},
                                 {"Metallica", "Ozzy Osbourne"})

    def test_other_versions_of_a_recent_song_stay_out(self):
        picker, lib, _ = make()
        picker.played(by_title(lib, "Whiplash - Remastered").uri, NOW - 3600)
        for _ in range(60):
            self.assertFalse([t for t in picker.pick({"heavy"}, 10) if t.title.startswith("Whiplash")])

    def test_other_versions_of_the_seed_and_excluded_stay_out(self):
        picker, lib, _ = make()
        seed = by_title(lib, "Whiplash - Remastered")
        for _ in range(60):
            self.assertFalse([t for t in picker.pick(set(), 10, seed=seed) if t.title.startswith("Whiplash")])
        ex = {by_title(lib, "Whiplash - Live").uri}
        for _ in range(60):
            self.assertFalse([t for t in picker.pick({"heavy"}, 10, exclude=ex) if t.title.startswith("Whiplash")])

    def test_playlist_words_match_whole_words(self):
        rows = [("A", "a1", {"focus"}, ["darkwave"]), ("B", "b1", {"focus"}, ["wave riders"])]
        picker, lib, _ = synthetic(rows)
        got = picker.pick({"wave"}, 5)
        self.assertEqual([t.title for t in got], ["b1"])

    def test_repeat_picks_do_no_per_artist_tag_lookups(self):
        picker, lib, tags = make()
        picker.pick({"heavy"}, 3)
        calls = []
        real = tags.vibes
        tags.vibes = lambda a: calls.append(a) or real(a)
        picker.pick({"heavy"}, 3)
        self.assertEqual(calls, [])

    def test_tag_version_moves_when_tags_are_added(self):
        class LLM:
            def complete_json(self, prompt, schema):
                return {"artists": [{"name": "Zed", "vibes": ["chill"], "genres": []}]}
        tags = ArtistTags(Path("/nonexistent/t.json"), llm=LLM())
        tags._save = lambda: None
        before = tags.version
        tags.tag_missing(["Zed"])
        self.assertNotEqual(tags.version, before)

    def test_none_vibes_is_empty(self):
        picker, *_ = make()
        self.assertEqual(len(picker.pick(None, 3)), 3)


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

    def test_work_out_is_energetic_not_focus(self):
        llm = FakeLLM(error=AssertionError("must not be asked"))
        self.assertEqual(map_words("music to work out to", llm), {"energetic"})
        self.assertEqual(map_words("workout", llm), {"energetic"})
        self.assertEqual(map_words("work music", llm), {"focus"})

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


class ArtistSpacingTests(unittest.TestCase):
    def test_weight_grows_with_the_root_of_an_artists_songs(self):
        rows = [("Big", f"B{i}", {"chill"}, []) for i in range(16)]
        rows += [(f"Small {k}", f"S{k}", {"chill"}, []) for k in range(4)]
        big = 0
        for rng in range(400):
            picker, *_ = synthetic(rows)
            picker._rng = random.Random(rng)
            big += picker.pick({"chill"}, 1)[0].artist == "Big"
        self.assertGreater(big, 400 * 0.4)  # 16/sqrt(16) = 4 against 4 x 1: about half,
        self.assertLess(big, 400 * 0.6)  # not 16 of 20

    def test_no_more_than_two_in_ten_counting_whats_lined_up(self):
        rows = [("Big", f"B{i}", {"chill"}, [], ) for i in range(40)]
        rows += [(f"Small {k}", f"S{k}", {"chill"}, []) for k in range(4)]
        for rng in range(40):
            picker, lib, _ = synthetic(rows)
            picker._rng = random.Random(rng)
            big = [t.uri for t in lib.tracks() if t.artist == "Big"]
            small = [t.uri for t in lib.tracks() if t.artist != "Big"]
            picker.played(big[0], NOW - 600)
            got = picker.pick({"chill"}, 1, after=[small[0], big[1], small[1], small[2]])
            self.assertNotEqual(got[0].artist, "Big", rng)

    def test_spacing_holds_across_a_session_of_top_ups(self):
        rows = [("Big", f"B{i}", {"chill"}, []) for i in range(40)]
        rows += [(f"Small {k}", f"S{k}-{j}", {"chill"}, []) for k in range(6) for j in range(6)]
        for rng in range(20):
            clock = Clock()
            picker, lib, _ = synthetic(rows)
            picker._rng, picker._clock = random.Random(rng), clock
            queue = [t.uri for t in picker.pick({"chill"}, 3)]
            for i in range(30):
                picker.played(queue[i], clock.now)
                clock.now += 200
                ahead = queue[i + 1:]
                if len(ahead) < 2:
                    queue += [t.uri for t in picker.pick({"chill"}, 2 - len(ahead), exclude=queue, after=ahead)]
            artists = [lib.by_uri(u).artist for u in queue]
            for i in range(len(artists) - 9):
                window = artists[i:i + 10]
                self.assertLessEqual(window.count("Big"), 2, (rng, artists))

    def test_a_playlist_spaces_its_own_songs(self):
        rows = [("Big", f"B{i}", {"chill"}, []) for i in range(40)]
        rows += [(f"Small {k}", f"S{k}-{j}", {"chill"}, []) for k in range(6) for j in range(6)]
        for rng in range(20):
            picker, *_ = synthetic(rows)
            picker._rng = random.Random(rng)
            artists = [t.artist for t in picker.pick({"chill"}, 30)]
            self.assertEqual(len(artists), 30)
            for i in range(len(artists) - 9):
                self.assertLessEqual(artists[i:i + 10].count("Big"), 2, (rng, artists))

    def test_spacing_gives_way_when_one_artist_is_left(self):
        rows = [("Big", f"B{i}", {"chill"}, []) for i in range(10)] + [("Other", "O1", {"chill"}, [])]
        picker, lib, _ = synthetic(rows)
        b = [t.uri for t in lib.tracks() if t.artist == "Big"]
        o = by_title(lib, "O1").uri
        got = picker.pick({"chill"}, 1, after=[b[0], o, b[1]], exclude=[o])
        self.assertEqual([t.artist for t in got], ["Big"])  # 3 of 10, but nothing else is left

    def test_spacing_gives_way_before_recent_songs_come_back(self):
        rows = [("Big", f"B{i}", {"chill"}, []) for i in range(10)] + [("Recent", "R1", {"chill"}, [])]
        picker, lib, _ = synthetic(rows)
        b = [t.uri for t in lib.tracks() if t.artist == "Big"]
        picker.played(by_title(lib, "R1").uri, NOW - 60)
        got = picker.pick({"chill"}, 1, after=[b[0], by_title(lib, "R1").uri, b[1]])
        self.assertEqual([t.artist for t in got], ["Big"])


class SimilarTaste:
    """A small library and its tags for seeded picks: three songs per artist."""
    ready = True
    built_at = 1.0
    version = 1
    VIBES = {
        "Radiohead": ({"dark", "sad"}, {"alt rock"}),       # the seed
        "Portishead": ({"dark", "sad"}, {"trip hop"}),      # every seed vibe
        "Elbow": ({"dark", "sad"}, {"alt rock"}),           # ...and the seed's genre
        "Snow Patrol": ({"mellow", "sad"}, {"pop rock"}),    # a shared vibe, the rest next to it
        "Immortal Technique": ({"dark"}, {"hip hop"}),
        "Death Cab for Cutie": ({"sad"}, {"indie rock"}),
        "Fort Minor": ({"energetic", "nostalgic"}, {"hip hop"}),  # only on a song featuring Portishead
        "Slayer": ({"dark", "heavy"}, {"thrash metal"}),     # a shared vibe, and a foreign one
        "Nirvana": ({"heavy", "sad"}, {"grunge"}),
        "Tears for Fears": ({"dark", "nostalgic"}, {"new wave"}),
    }

    def __init__(self, only=None, featuring=False):
        names = only or [a for a in self.VIBES if a != "Fort Minor"]
        self._tracks = [Track(uri=f"spotify:track:{a.replace(' ', '')}{i}", title=f"{a} {i}",
                              artists=(a,), album="", album_uri="", liked=False, playlists=())
                        for a in names for i in range(3)]
        if featuring:
            self._tracks.append(Track(uri="spotify:track:feat", title="Red to Black",
                                      artists=("Fort Minor", "Portishead"), album="", album_uri="",
                                      liked=False, playlists=()))

    def tracks(self):
        return list(self._tracks)

    def vibes(self, artist):
        return set(self.VIBES.get(artist, (set(), set()))[0])

    def genres(self, artist):
        return set(self.VIBES.get(artist, (set(), set()))[1])

    def of(self, *artists):
        return [t.uri for t in self._tracks if t.artist in artists]


SEED_KP = Track(uri="spotify:track:karma", title="Karma Police", artists=("Radiohead",), album="",
                album_uri="", liked=False, playlists=())
TIER_1 = {"Portishead", "Elbow"}
TIER_2 = {"Snow Patrol", "Immortal Technique", "Death Cab for Cutie"}
FOREIGN = {"Slayer", "Nirvana", "Tears for Fears"}


class SeedSimilarityTests(unittest.TestCase):
    def picker(self, lib=None, seed=1):
        lib = lib or SimilarTaste()
        return Picker(lib, lib, rng=random.Random(seed), clock=Clock()), lib

    def artists(self, picks):
        return {t.artist for t in picks}

    def test_all_the_seeds_vibes_come_first(self):
        for rng in range(30):
            picker, lib = self.picker(seed=rng)
            got = picker.pick({"dark", "sad"}, 1, seed=SEED_KP, exclude=lib.of("Radiohead"))
            self.assertLessEqual(self.artists(got), TIER_1, rng)

    def test_the_seeds_own_artist_is_not_in_the_first_tier(self):
        for rng in range(30):
            picker, lib = self.picker(seed=rng)
            got = picker.pick({"dark", "sad"}, 1, seed=SEED_KP)
            self.assertLessEqual(self.artists(got), TIER_1, rng)

    def test_a_seed_artist_alone_with_its_vibe_doesnt_take_over(self):
        # Seen live: Radiohead is his only dark+sad artist; the radio was half Radiohead
        lib = SimilarTaste(only=["Radiohead", *sorted(TIER_2)])
        counts: dict[str, int] = {}
        for rng in range(300):
            picker, _ = self.picker(lib, seed=rng)
            artist = picker.pick({"dark", "sad"}, 1, seed=SEED_KP)[0].artist
            counts[artist] = counts.get(artist, 0) + 1
        self.assertEqual(set(counts), {"Radiohead", *TIER_2})  # his songs are still in the mix
        self.assertLessEqual(counts["Radiohead"], 300 // 2)
        self.assertLessEqual(counts["Radiohead"], max(counts[a] for a in TIER_2) * 1.5)

    def test_a_featured_artist_doesnt_make_a_song_close(self):
        # Seen live: Red to Black (Fort Minor feat. ...) counted as all of Radiohead's vibes
        # through a featured artist and was picked every time
        lib = SimilarTaste(only=["Radiohead", *sorted(TIER_2)], featuring=True)
        picked = [self.picker(lib, seed=rng)[0].pick({"dark", "sad"}, 1, seed=SEED_KP)[0].title
                  for rng in range(60)]
        self.assertNotIn("Red to Black", picked)  # Fort Minor's own vibes are foreign

    def test_a_seed_never_gets_a_foreign_vibe_while_a_close_one_is_left(self):
        # Karma Police then Slayer (seen live): dark is shared, heavy is foreign
        for rng in range(30):
            picker, lib = self.picker(seed=rng)
            got = picker.pick({"dark", "sad"}, 2, seed=SEED_KP, exclude=lib.of("Radiohead", *TIER_1))
            self.assertEqual(len(got), 2)
            self.assertLessEqual(self.artists(got), TIER_2, rng)

    def test_tiers_fill_in_order(self):
        picker, lib = self.picker()
        got = picker.pick({"dark", "sad"}, 8, seed=SEED_KP, exclude=lib.of("Radiohead"))
        artists = [t.artist for t in got]
        self.assertEqual(len(got), 8)
        # tier 1 as far as the spacing lets it (2 by an artist in any 10), then the next
        self.assertEqual(sorted(artists[:4]), sorted(list(TIER_1) * 2))
        self.assertLessEqual(set(artists[4:]), TIER_2)

    def test_widens_past_the_close_artists_rather_than_nothing(self):
        picker, lib = self.picker()
        got = picker.pick({"dark", "sad"}, 2, seed=SEED_KP,
                          exclude=lib.of("Radiohead", *TIER_1, *TIER_2))
        self.assertEqual(len(got), 2)
        self.assertLessEqual(self.artists(got), FOREIGN)

    def test_the_seeds_genre_doubles_the_weight(self):
        picker, lib = self.picker(seed=3)
        hits = sum(picker.pick({"dark", "sad"}, 1, seed=SEED_KP, exclude=lib.of("Radiohead"))[0].artist == "Elbow"
                   for _ in range(900))
        self.assertGreater(hits, 540)  # 2:1 against Portishead: ~600 of 900
        self.assertLess(hits, 660)

    def test_explicit_vibes_with_a_seed_count_as_its_vibe(self):
        picker, lib = self.picker()
        stranger = Track(uri="spotify:track:x", title="X", artists=("Nobody",), album="", album_uri="",
                         liked=False, playlists=())
        for rng in range(20):
            picker, lib = self.picker(seed=rng)
            got = picker.pick({"dark", "sad"}, 1, seed=stranger, exclude=lib.of("Radiohead"))
            self.assertLessEqual(self.artists(got), TIER_1)

    def test_without_a_seed_any_shared_vibe_counts_as_before(self):
        seen = set()
        for rng in range(60):
            picker, lib = self.picker(seed=rng)
            seen |= self.artists(picker.pick({"dark"}, 1))
        self.assertEqual(seen, {"Radiohead", "Portishead", "Elbow", "Immortal Technique", "Slayer",
                                "Tears for Fears"})


class SessionDislikeTests(unittest.TestCase):
    """Extra dislikes live until the next successful note read; then the note is the truth."""

    class Memory:
        def __init__(self, text=""):
            self.text, self.fail = text, False

        def read(self, slug):
            return json.dumps({"error": "down"} if self.fail else {"text": self.text})

    LINE = "# Music\n- Dislike: Tudor doesn't like \"Ozzy Osbourne\".\n"

    def setUp(self):
        capture_stdout(self)  # the note reader's [music] lines

    def setup_pair(self):
        from taste.note import NoteReader
        mem = self.Memory()
        holder = {}
        picker, lib, _ = make(note=lambda: holder["reader"].note)
        reader = NoteReader(mem, lib)
        holder["reader"] = reader
        reader.pickers = [picker]
        return picker, reader, mem

    def artists(self, picker):
        return {t.artist for _ in range(40) for t in picker.pick({"heavy"}, 10)}

    def test_excluded_at_once_then_note_takes_over(self):
        picker, reader, mem = self.setup_pair()
        self.assertIn("Ozzy Osbourne", self.artists(picker))
        picker.add_dislike(None, "Ozzy Osbourne")
        self.assertNotIn("Ozzy Osbourne", self.artists(picker))
        mem.text = self.LINE
        reader.refresh()  # the note has the line: still excluded, extras gone
        self.assertEqual(picker._extra_artists, {})
        self.assertNotIn("Ozzy Osbourne", self.artists(picker))

    def test_undo_then_refresh_makes_it_pickable_again(self):
        picker, reader, mem = self.setup_pair()
        picker.add_dislike(None, "Ozzy Osbourne")
        mem.text = self.LINE
        reader.refresh()
        mem.text = "# Music\n"  # Undo removed the line
        reader.refresh()
        self.assertIn("Ozzy Osbourne", self.artists(picker))

    def test_failed_refresh_keeps_the_extras(self):
        picker, reader, mem = self.setup_pair()
        picker.add_dislike(None, "Ozzy Osbourne")
        mem.fail = True
        reader.refresh()
        self.assertNotIn("Ozzy Osbourne", self.artists(picker))
        self.assertTrue(picker._extra_artists)

    def test_a_dislike_added_during_a_read_survives_it(self):
        picker, reader, mem = self.setup_pair()
        read = mem.read

        def slow_read(slug):  # the dislike is saved while the older note is being read
            picker.add_dislike(None, "Ozzy Osbourne")
            return read(slug)
        mem.read = slow_read
        reader.refresh()
        self.assertNotIn("Ozzy Osbourne", self.artists(picker))


class Featured:
    """A library and its tags: six chill artists (2 songs each), a mellow one, a heavy band's
    song featuring a chill artist, and an untagged artist's song featuring one."""
    ready = True
    built_at = 1.0
    version = 1
    TAGS = {**{f"Chill {k}": {"chill"} for k in range(6)}, "Mellow": {"mellow"},
            "Owl Nest": {"heavy"}}

    def __init__(self):
        def t(uri, title, *artists):
            return Track(f"spotify:track:{uri}", title, artists, "A", "al", False, ())
        self._tracks = [t(f"c{k}{i}", f"Chill song {k}{i}", f"Chill {k}")
                        for k in range(6) for i in range(2)]
        self._tracks += [t(f"m{i}", f"Mellow song {i}", "Mellow") for i in range(2)]
        self.heavy = t("owl", "medicine", "Owl Nest", "Chill 0")  # metalcore, feat. a chill one
        self.untagged = t("nobody", "Duet", "Nobody Tagged", "Chill 1")
        self._tracks += [self.heavy, self.untagged]

    def tracks(self):
        return list(self._tracks)

    def playlists(self):
        return []

    def by_uri(self, uri):
        return next((t for t in self._tracks if t.uri == uri), None)

    def vibes(self, artist):
        return set(self.TAGS.get(artist, ()))

    def genres(self, artist):
        return set()

    def missing(self, artists):
        return [a for a in artists if a not in self.TAGS]


class MainArtistVibeTests(unittest.TestCase):
    """Without a seed a song fits a vibe by its main artist's vibes; one that fits only
    through a featured artist comes after the neighbours (seen live: Owl Nest's metalcore,
    feat. a chill artist, in a chill playlist)."""

    def pick(self, n, rng):
        lib = Featured()
        return lib, Picker(lib, lib, rng=random.Random(rng)).pick({"chill"}, n)

    def test_a_featured_artist_does_not_make_a_song_chill(self):
        for rng in range(30):
            lib, got = self.pick(15, rng)  # 12 chill + the untagged duet + 2 mellow
            self.assertEqual(len(got), 15)
            self.assertNotIn(lib.heavy.uri, [t.uri for t in got], rng)

    def test_it_comes_after_the_neighbours(self):
        for rng in range(10):
            lib, got = self.pick(16, rng)
            self.assertIn(lib.heavy.uri, [t.uri for t in got], rng)

    def test_an_untagged_main_artist_goes_by_its_featured_ones(self):
        for rng in range(30):
            lib, got = self.pick(13, rng)  # the direct tier alone: 12 chill + the duet
            uris = [t.uri for t in got]
            self.assertIn(lib.untagged.uri, uris, rng)
            self.assertFalse({"spotify:track:m0", "spotify:track:m1", lib.heavy.uri} & set(uris))


class Widening(Featured):
    """Chill is thin (2 artists, 2 songs each); then mellow, smooth and focus artists, 2 songs each."""
    TAGS = {"Chill 0": {"chill"}, "Chill 1": {"chill"}, **{f"Mellow {k}": {"mellow"} for k in range(3)},
            **{f"Smooth {k}": {"smooth"} for k in range(3)}, **{f"Focus {k}": {"focus"} for k in range(3)}}

    def __init__(self):
        self._tracks = [Track(f"spotify:track:{a.replace(' ', '')}-{i}", f"{a} song {i}", (a,), "A", "al",
                              False, ()) for a in self.TAGS for i in range(2)]


class NeighbourOrderTests(unittest.TestCase):
    """Neighbours are directed and drawn one at a time, closest first (seen live: a chill
    playlist widened into focus, which in his library is prog and djent)."""

    def vibes_of(self, vibes, n, rng):
        lib = Widening()
        got = Picker(lib, lib, rng=random.Random(rng)).pick(vibes, n)
        return [next(iter(lib.vibes(t.artist))) for t in got]

    def test_chill_widens_to_mellow_then_smooth_never_focus(self):
        for rng in range(20):
            got = self.vibes_of({"chill"}, 10, rng)  # 4 chill + all 6 mellow
            self.assertEqual(sorted(got), ["chill"] * 4 + ["mellow"] * 6, rng)
            got = self.vibes_of({"chill"}, 16, rng)  # then all 6 smooth
            self.assertEqual(got.count("smooth"), 6, rng)
            self.assertNotIn("focus", got, rng)
            self.assertNotIn("focus", self.vibes_of({"chill"}, 22, rng))  # nothing more: short, not focus

    def test_focus_still_widens_to_chill(self):
        for rng in range(10):
            got = self.vibes_of({"focus"}, 10, rng)  # 6 focus, then chill
            self.assertEqual(got.count("focus"), 6)
            self.assertEqual(got.count("chill"), 4)

    def test_neighbours_are_closest_first(self):
        from taste.picker import NEIGHBOURS, _widened
        self.assertEqual(NEIGHBOURS["chill"], ["mellow", "smooth"])
        self.assertEqual(NEIGHBOURS["focus"], ["chill"])
        self.assertEqual(_widened({"chill"}), ["mellow", "smooth"])
        self.assertEqual(_widened({"chill", "sad"}), ["mellow", "smooth"])  # each closest, then next
        self.assertEqual(_widened({"heavy", "upbeat"}), ["energetic", "party"])


if __name__ == "__main__":
    unittest.main()
