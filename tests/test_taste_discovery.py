"""Discovery: a few songs Tudor doesn't have yet, in the same vein, verified on Spotify."""
import contextlib
import io
import random
import threading
import time
import unittest
from unittest import mock

from taste.autodj import AutoDJ
from taste.discovery import Discovery
from taste.history import History
from taste.library import Track
from taste.match import normalize
from taste.note import MusicNote
from taste.picker import MAX_IN_A_ROW, SPACING_MAX, SPACING_WINDOW, Picker
from taste.llm import BACKGROUND_DELAY_S
from tests.test_taste_autodj import RADIO, AutoSpotify, Clock, FakeRadio, FakeTags, TwoArtists
from tests.test_taste_picker import make, more_heavy
from taste.playlists import _mix
from tests.test_taste_playlists import PlaylistTestCase


def hit(title, artist, n, *featured):
    return {"name": title, "uri": f"spotify:track:new{n}", "artist": artist,
            "artists": [artist, *featured], "album_uri": f"spotify:album:new{n}"}


# What Spotify has (outside the fixture library)
CATALOG = [
    hit("Midnight Pretenders - 2014 Remaster", "Tomoko Aran", 1),
    hit("Plastic Love", "Mariya Takeuchi", 2),
    hit("Stay With Me (Karaoke Version)", "Karaoke Stars", 3),
    hit("Stay With Me", "Miki Matsubara", 4),
    hit("Last Summer Whisper", "Anri", 5),
    hit("Smooth Operator", "Sade", 6),  # another version of a song in his library
    hit("Mayonaka no Door / Stay With Me", "Miki Matsubara", 7),
    hit("Sweet Memories", "Seiko Matsuda", 8),
    hit("Fly-Day Chinatown", "Yasuha", 9),
]


class FakeSearch:
    """spotify.Spotify.search over CATALOG: hits sharing a word with the query's title."""

    def __init__(self, catalog=CATALOG, delay=0.0, error=None):
        self.catalog, self.delay, self.error = list(catalog), delay, error
        self.queries: list[str] = []
        self._lock = threading.Lock()

    def search(self, query, kind="track", limit=5):
        with self._lock:
            self.queries.append(query)
        if self.delay:
            time.sleep(self.delay)
        if self.error:
            raise self.error
        words = set(normalize(query).split())
        return [dict(h) for h in self.catalog if words & set(normalize(h["name"]).split())][:limit]


_HANGING: list[threading.Event] = []  # slow fakes' waits, released when a test ends


class FakeLLM:
    """A JsonLLM naming songs (or hanging, or failing)."""

    def __init__(self, songs=(), delay=0.0, error=None):
        self.songs, self.delay, self.error = list(songs), delay, error
        self.prompts: list[str] = []
        self.schemas: list[dict] = []
        self.timeouts: list = []
        self.release = threading.Event()
        _HANGING.append(self.release)

    def complete_json(self, prompt, schema, timeout=None):
        self.prompts.append(prompt)
        self.schemas.append(schema)
        self.timeouts.append(timeout)
        if self.delay:
            self.release.wait(self.delay)
        if self.error:
            raise self.error
        return {"songs": [{"artist": a, "title": t} for t, a in self.songs]}


def quiet(case: unittest.TestCase) -> io.StringIO:
    """The [music] lines go to a buffer; when the test ends, slow fakes give up and the
    background threads are joined before printing goes back to normal."""
    out = io.StringIO()
    redirect = contextlib.redirect_stdout(out)
    redirect.__enter__()
    case.addCleanup(redirect.__exit__, None, None, None)

    def settle():
        for e in _HANGING:
            e.set()
        _HANGING.clear()
        for t in threading.enumerate():
            if t.name.startswith(("discovery", "playlist-")):
                t.join(5)
    case.addCleanup(settle)
    return out


class Quiet(unittest.TestCase):
    def setUp(self):
        self.log = quiet(self)


class RateLimitTests(Quiet):
    """While Spotify's search is rate-limited, discovery neither asks the model nor
    searches, and a block hit mid-way is said once."""

    def setUp(self):
        super().setUp()
        self.picker, self.lib, self.tags = make()

    def test_no_model_and_no_search_while_search_is_blocked(self):
        from spotify import SpotifyRateLimited
        search = FakeSearch()
        search.rate_limit = lambda family: (SpotifyRateLimited(time.time() + 3600, "search")
                                            if family == "search" else None)
        llm = FakeLLM([("Plastic Love", "Mariya Takeuchi")])
        got = Discovery(llm, search, self.lib, tags=self.tags).suggest({"chill"}, n=1)
        self.assertEqual(got, [])
        self.assertEqual((llm.prompts, search.queries), ([], []))
        self.assertIn("slow down on searches", self.log.getvalue())

    def test_a_block_mid_search_is_said_once(self):
        from spotify import SpotifyRateLimited
        search = FakeSearch(error=SpotifyRateLimited(time.time() + 3600, "search"))
        llm = FakeLLM([("Plastic Love", "Mariya Takeuchi"), ("Stay With Me", "Miki Matsubara"),
                       ("Last Summer Whisper", "Anri")])
        Discovery(llm, search, self.lib, tags=self.tags).suggest({"chill"}, n=2, timeout=5)
        self.assertEqual(self.log.getvalue().count("slow down on searches"), 1, self.log.getvalue())


class SuggestTests(Quiet):
    def setUp(self):
        super().setUp()
        self.picker, self.lib, self.tags = make()

    def discovery(self, llm, search=None, **kw):
        return Discovery(llm, search or FakeSearch(), self.lib, tags=self.tags, **kw)

    def test_only_verified_songs_kept(self):
        llm = FakeLLM([("Midnight Pretenders", "Tomoko Aran"),  # a remaster: the same song
                       ("Plastic Love", "Anri"),  # real song, wrong artist
                       ("Neon Harbour Dreams", "Anri"),  # invented
                       ("Stay With Me", "Miki Matsubara"),  # a karaoke hit comes first
                       ("Mayonaka no Door", "Miki Matsubara"),  # only a longer title exists
                       ("Last Summer Whisper", "Anri")])
        got = self.discovery(llm).suggest({"chill"}, n=3)
        self.assertEqual([(t.title, t.artist, t.uri) for t in got],
                         [("Midnight Pretenders - 2014 Remaster", "Tomoko Aran", "spotify:track:new1"),
                          ("Stay With Me", "Miki Matsubara", "spotify:track:new4"),
                          ("Last Summer Whisper", "Anri", "spotify:track:new5")])
        self.assertTrue(all(isinstance(t, Track) and not t.liked for t in got))

    def test_asks_for_more_than_needed_with_context(self):
        llm = FakeLLM([("Sweet Memories", "Seiko Matsuda")])
        d = self.discovery(llm)
        d.suggest({"chill"}, n=3, timeout=2.0)
        prompt = llm.prompts[0]
        self.assertIn("6", prompt)  # twice as many: verification drops some
        self.assertIn("chill", prompt)
        self.assertIn("Vulfpeck", prompt)  # an artist he already has, for context...
        self.assertIn("no songs by them", prompt)  # ...and to stay away from (seen live)
        self.assertNotIn("spotify:", prompt)
        self.assertEqual(llm.timeouts, [2.0])
        # exactly 6, artist first (seen live: no count gave 1 of 10, title first the
        # listed artists' best-known songs)
        songs = llm.schemas[0]["properties"]["songs"]
        self.assertEqual((songs["minItems"], songs["maxItems"]), (6, 6))
        self.assertEqual(list(songs["items"]["properties"]), ["artist", "title"])
        seed = self.lib.by_uri("spotify:track:fixture-karma-police")
        d.suggest(set(), seed=seed, n=2)
        self.assertIn("Karma Police", llm.prompts[1])
        self.assertIn("Radiohead", llm.prompts[1])
        self.assertIn("4", llm.prompts[1])
        self.assertIn("other artists similar to Radiohead", llm.prompts[1])
        self.assertEqual(llm.schemas[1]["properties"]["songs"]["maxItems"], 4)

    def test_library_songs_excluded(self):
        llm = FakeLLM([("Smooth Operator", "Sade"),  # his (as "- Single Version"): another version
                       ("Karma Police", "Radiohead"),  # his, named as it is
                       ("Sweet Memories", "Seiko Matsuda")])
        search = FakeSearch(CATALOG + [hit("Karma Police", "Radiohead", 10)])
        got = self.discovery(llm, search).suggest({"chill"}, n=3)
        self.assertEqual([t.title for t in got], ["Sweet Memories"])
        self.assertNotIn("Karma Police Radiohead", search.queries)  # no search for his own

    def test_dislikes_excluded(self):
        llm = FakeLLM([("Sweet Memories", "Seiko Matsuda"), ("Fly-Day Chinatown", "Yasuha")])
        self.picker.add_dislike(None, "Yasuha")
        got = self.discovery(llm, disliked=self.picker.is_disliked).suggest({"chill"}, n=3)
        self.assertEqual([t.title for t in got], ["Sweet Memories"])

    def test_timeout_returns_empty(self):
        for llm in (FakeLLM([("Sweet Memories", "Seiko Matsuda")], delay=10.0),
                    FakeLLM(error=RuntimeError("down")), FakeLLM([])):
            with self.subTest(llm=llm.delay or llm.error):
                d = self.discovery(llm)
                start = time.monotonic()
                self.assertEqual(d.suggest({"chill"}, n=3, timeout=0.2), [])
                self.assertLess(time.monotonic() - start, 5.0)  # not the model's 10 s
        # search failing: never raises either
        d = self.discovery(FakeLLM([("Sweet Memories", "Seiko Matsuda")]),
                           FakeSearch(error=RuntimeError("Spotify didn't answer.")))
        self.assertEqual(d.suggest({"chill"}, n=3), [])

    def test_a_featured_disliked_artist_is_never_offered(self):
        search = FakeSearch(CATALOG + [hit("Timber", "Pitbull", 20, "Kesha")])
        d = self.discovery(FakeLLM([("Timber", "Pitbull")]), search)
        got = d.suggest({"party"}, n=1)
        self.assertEqual(got[0].artists, ("Pitbull", "Kesha"))  # every artist, not just the first
        self.picker.add_dislike(None, "Kesha")
        for said in ("Pitbull feat. Kesha", "Pitbull (ft. Kesha)", "Pitbull, Kesha", "Pitbull x Kesha"):
            with self.subTest(said=said):
                search.queries.clear()
                d = self.discovery(FakeLLM([("Timber", said)]), search, disliked=self.picker.is_disliked)
                self.assertEqual(d.suggest({"party"}, n=1), [])
                self.assertEqual(search.queries, [])  # caught before the search
        d = self.discovery(FakeLLM([("Timber", "Pitbull")]), search, disliked=self.picker.is_disliked)
        self.assertEqual(d.suggest({"party"}, n=1), [])  # caught on the hit's artists

    def test_prefers_the_studio_song(self):
        live = hit("Sweet Memories - Live", "Seiko Matsuda", 30)
        for catalog, want in (([live, hit("Sweet Memories", "Seiko Matsuda", 31)], "spotify:track:new31"),
                              ([hit("Sweet Memories (Acoustic)", "Seiko Matsuda", 32),
                                hit("Sweet Memories - Remix", "Seiko Matsuda", 33),
                                hit("Sweet Memories - 2011 Remaster", "Seiko Matsuda", 34)],
                               "spotify:track:new34"),
                              ([live], "spotify:track:new30")):  # only a live one: that's it
            with self.subTest(want=want):
                d = self.discovery(FakeLLM([("Sweet Memories", "Seiko Matsuda")]), FakeSearch(catalog))
                self.assertEqual([t.uri for t in d.suggest({"chill"}, n=1)], [want])
        # asked for a live one by name: the live one is the song
        d = self.discovery(FakeLLM([("Sweet Memories - Live", "Seiko Matsuda")]),
                           FakeSearch([hit("Sweet Memories", "Seiko Matsuda", 31), live]))
        self.assertEqual([t.uri for t in d.suggest({"chill"}, n=1)], ["spotify:track:new30"])

    def test_what_is_verified_by_the_deadline_comes_back(self):
        llm = FakeLLM([("Sweet Memories", "Seiko Matsuda"), ("Fly-Day Chinatown", "Yasuha")])
        d = self.discovery(llm, FakeSearch(delay=0.15))
        got = d.suggest({"chill"}, n=2, timeout=0.5)  # both searches run side by side
        self.assertEqual(len(got), 2)

    def test_cached_per_vibes_and_seed_artist_for_30_minutes(self):
        clock = Clock(100.0)
        llm = FakeLLM([("Sweet Memories", "Seiko Matsuda")])
        d = self.discovery(llm, clock=clock)
        self.assertEqual(d.cached({"chill"}), [])
        d.suggest({"chill"}, n=1)
        self.assertEqual([t.title for t in d.cached({"chill"})], ["Sweet Memories"])
        self.assertEqual(d.cached({"heavy"}), [])
        seed = self.lib.by_uri("spotify:track:fixture-karma-police")
        self.assertEqual(d.cached({"chill"}, seed=seed), [])
        clock.t += 29 * 60
        self.assertEqual(len(d.cached({"chill"})), 1)
        clock.t += 2 * 60
        self.assertEqual(d.cached({"chill"}), [])

    def test_prefetch_runs_off_the_caller_and_not_twice(self):
        spawned = []
        llm = FakeLLM([("Sweet Memories", "Seiko Matsuda"), ("Fly-Day Chinatown", "Yasuha")])
        d = self.discovery(llm, spawn=spawned.append)
        d.prefetch({"chill"})
        d.prefetch({"chill"})  # one at a time per vibe
        self.assertEqual((len(spawned), llm.prompts), (1, []))
        spawned[0]()
        self.assertEqual(len(d.cached({"chill"})), 2)
        d.prefetch({"chill"})  # a refill soon after: it asks for others
        self.assertEqual(len(spawned), 1)


class PickerTests(unittest.TestCase):
    def test_is_disliked_by_name_containment(self):
        note = MusicNote(dislike_artists={"Nickelback and Creed"},
                         dislike_songs={("Wind of Change", "Scorpions")})
        picker, _, _ = make(note=note)
        self.assertTrue(picker.is_disliked("Photograph", ("Nickelback",)))  # a merged note line
        self.assertTrue(picker.is_disliked("Higher", ("Creed",)))
        self.assertTrue(picker.is_disliked("Wind Of Change - Remastered", ("Scorpions",)))
        self.assertFalse(picker.is_disliked("Still Loving You", ("Scorpions",)))
        self.assertFalse(picker.is_disliked("Creeping Death", ("Metallica",)))
        self.assertFalse(picker.is_disliked("Nick", ("Nick",)))  # a whole word sequence, not letters
        picker.add_dislike(None, "Yasuha")  # said this session
        self.assertTrue(picker.is_disliked("Fly-Day Chinatown", ("Yasuha",)))
        picker.add_dislike(("Plastic Love", "Mariya Takeuchi"), None)
        self.assertTrue(picker.is_disliked("Plastic Love", ("Mariya Takeuchi", "Someone")))

    def test_a_bare_dislike_blocks_a_title_only_when_it_is_no_artist(self):
        # Player is a band in his library: songs called "Player" stay open
        picker, lib, _ = make(note=MusicNote(dislike_artists={"Player", "Wind of Change"}))
        self.assertIn("Player", lib.artists())
        self.assertFalse(picker.is_disliked("Player", ("Someone Else",)))
        self.assertTrue(picker.is_disliked("Baby Come Back", ("Player",)))
        # an unknown name may be a song: it blocks that title
        self.assertTrue(picker.is_disliked("Wind of Change", ("Scorpions",)))

    def test_picker_counts_new_songs_played(self):
        a, b = new(0, "X"), new(1, "X")
        for rng_seed in range(10):
            lib = TwoArtists({"X": 10, "Y": 10})
            picker = Picker(lib, lib, rng=random.Random(rng_seed), clock=Clock(5000.0))
            picker.remember([a, b])  # outside his library: only Appy knows who they're by
            picker.played(a.uri, 4000.0)
            picker.played(b.uri, 4100.0)
            self.assertEqual(picker.pick({"heavy"}, 1)[0].artist, "Y")  # not a third X in a row
            self.assertFalse(picker.fits(a))  # played: the 2-hour rule
            self.assertFalse(picker.fits(new(2, "X")))  # a third in a row
            self.assertTrue(picker.fits(new(3, "Q")))
            self.assertFalse(picker.fits(new(3, "Q"), after=["spotify:track:N3"]))  # lined up already
            self.assertFalse(picker.fits(new(3, "Q"), exclude=["spotify:track:N3"]))
            self.assertFalse(picker.fits(new(4, "Y"), after=["spotify:track:Y1", "spotify:track:Y2"]))


def new(n, artist=None):
    return Track(uri=f"spotify:track:N{n}", title=f"New song {n}", artists=(artist or f"N{n}",),
                 album="", album_uri="", liked=False, playlists=())


class FakeDiscovery:
    """What the auto-DJ sees of Discovery: a cache it reads and a refill it asks for."""

    def __init__(self, tracks=()):
        self.tracks = list(tracks)  # what a refill finds
        self.prefetched: list[tuple] = []

    def cached(self, vibes, seed=None):
        return list(self.tracks) if self.prefetched else []

    def prefetch(self, vibes, seed=None, n=4):
        self.prefetched.append((set(vibes), seed.uri if seed else None))

    def suggest(self, *a, **kw):
        raise AssertionError("the auto-DJ never waits on the model")


class AutoDJDiscoveryTests(Quiet):
    def play_through(self, discovery, songs=None, played=20, rng_seed=1, seed_song=False, dislike=None):
        lib = TwoArtists(songs or {"X": 10, "Y": 10, "Z": 10, "W": 10})
        clock = Clock(5000.0)
        self.picker = Picker(lib, lib, rng=random.Random(rng_seed), clock=clock)
        if dislike:
            self.picker.add_dislike(None, dislike)
        self.radio, sp = FakeRadio(), AutoSpotify()
        auto = AutoDJ(self.picker, self.radio, sp, History(), tags=lib, library=lib, clock=clock,
                      sleep=lambda s: None, spawn=lambda fn: fn(), discovery=discovery)

        def contents():
            _, first, upcoming, _ = self.radio.named("start")[0]
            return [first] + upcoming + [u for c in self.radio.named("append") for u in c[1]]
        if seed_song:
            auto.start(lib.by_uri("spotify:track:X0"), set(), "appy-id")
        else:
            auto.start(None, {"heavy"}, "appy-id")
        for i in range(played):
            clock.t += 200
            sp.now = {"uri": contents()[i], "context_uri": RADIO, "title": "", "artist": ""}
            auto.on_track_change()
        self.lib, self.auto, self.sp = lib, auto, sp
        return contents()

    def test_autodj_mixes_one_in_five(self):
        discovery = FakeDiscovery([new(n) for n in range(10)])
        got = self.play_through(discovery)
        self.assertGreaterEqual(len(got), 22)
        found = [i for i, u in enumerate(got) if u.startswith("spotify:track:N")]
        self.assertEqual(found, [4, 9, 14, 19])  # every fifth song is a new one
        self.assertEqual(len(set(got)), len(got))  # each once
        self.assertEqual(discovery.prefetched[0], ({"heavy"}, None))  # asked for at the start

    def test_new_songs_keep_the_artist_rules(self):
        # every new song is by X, an artist he has: some don't fit, the picker's go there
        for rng_seed in range(15):
            with self.subTest(rng=rng_seed):
                discovery = FakeDiscovery([new(n, "X") for n in range(10)])
                got = self.play_through(discovery, {"X": 10, "Y": 10, "Z": 10}, played=24,
                                        rng_seed=rng_seed, seed_song=True)
                artists = ["X" if u.startswith("spotify:track:N") else self.lib.by_uri(u).artist
                           for u in got]
                for i, u in enumerate(got):
                    if not u.startswith("spotify:track:N"):
                        continue
                    for j in range(max(0, i - MAX_IN_A_ROW), i + 1):
                        self.assertNotEqual(len(set(artists[j:j + MAX_IN_A_ROW + 1])), 1, artists)
                    for s in range(max(0, i - SPACING_WINDOW + 1), i + 1):
                        self.assertLessEqual(artists[s:s + SPACING_WINDOW][:i - s + 1].count("X"),
                                             SPACING_MAX, (i, artists))

    def test_disliked_new_songs_are_skipped(self):
        discovery = FakeDiscovery([new(0, "Nickelback"), new(1)])
        got = self.play_through(discovery, dislike="Nickelback", played=12)
        self.assertNotIn("spotify:track:N0", got)
        self.assertIn("spotify:track:N1", got)

    def test_a_dislike_drops_a_new_song_lined_up(self):
        featured = Track(uri="spotify:track:N0", title="Timber", artists=("Pitbull", "Kesha"),
                         album="", album_uri="", liked=False, playlists=())
        got = self.play_through(FakeDiscovery([featured]), played=4)
        self.assertEqual(got[4], "spotify:track:N0")  # next after the song playing
        self.radio.remove = lambda uris: self.radio.calls.append(("remove", list(uris)))
        self.auto.drop_disliked(None, "Kesha")  # featured on it
        self.assertEqual(self.radio.named("remove"), [("remove", ["spotify:track:N0"])])

    def test_refills_when_the_cache_runs_low(self):
        discovery = FakeDiscovery([new(n) for n in range(3)])
        self.play_through(discovery, played=11)  # new songs go at 4 and 9
        self.assertEqual(len(discovery.prefetched), 2)  # at the start, then with one left

    def test_never_blocks_a_pick(self):
        # nothing in the cache, and a model that would hang: picks come at once, from the picker
        spawned = []
        lib = TwoArtists({"X": 10, "Y": 10, "Z": 10})
        llm = FakeLLM([("Sweet Memories", "Seiko Matsuda")], delay=5.0)
        discovery = Discovery(llm, FakeSearch(), lib, spawn=spawned.append)
        clock = Clock(5000.0)
        picker = Picker(lib, lib, rng=random.Random(3), clock=clock)
        radio, sp = FakeRadio(), AutoSpotify()
        auto = AutoDJ(picker, radio, sp, History(), tags=lib, library=lib, clock=clock,
                      sleep=lambda s: None, spawn=lambda fn: fn(), discovery=discovery)
        start = time.monotonic()
        auto.start(None, {"heavy"}, "appy-id")
        for i in range(8):
            clock.t += 200
            _, first, upcoming, _ = radio.named("start")[0]
            line = [first] + upcoming + [u for c in radio.named("append") for u in c[1]]
            sp.now = {"uri": line[i], "context_uri": RADIO, "title": "", "artist": ""}
            auto.on_track_change()
        self.assertLess(time.monotonic() - start, 1.0)
        self.assertEqual(llm.prompts, [])  # the model never ran on the start or a top-up
        self.assertEqual(len(spawned), 1)  # its refill waits on a thread of its own
        self.assertEqual(sum(len(c[1]) for c in radio.named("append")), 7)  # one per song after the first


class FakeFinder:
    """Discovery for a playlist: what it holds already, and what a fill finds."""

    def __init__(self, cache=(), found=()):
        self.cache, self.found = list(cache), list(found)
        self.calls: list[tuple] = []

    def cached(self, vibes, seed=None):
        return list(self.cache)

    def suggest(self, vibes, seed=None, n=3, timeout=4.0):
        self.calls.append((set(vibes), n, timeout))
        return self.found[:n]


class PlaylistDiscoveryTests(PlaylistTestCase):
    def setUp(self):
        super().setUp()
        self.log = quiet(self)
        self.spawned: list = []

    def dj(self, **kw):
        return super().dj(spawn=self.spawned.append, **kw)

    def made(self) -> list[str]:
        return self.new_lists()[0]["uris"]

    def pid(self) -> str:
        return next(pid for pid, p in self.sp.lists.items() if p["uris"] == self.made())

    def test_cached_songs_go_in_at_once(self):
        finder = FakeFinder([new(n) for n in range(10)])
        got = self.call(self.dj(discovery=finder), "create", vibe="chill", size=25)
        self.assertEqual((got["count"], got["new_songs"]), (25, 5))
        uris = self.made()
        self.assertEqual(len(uris), 25)
        found = [i for i, u in enumerate(uris) if u.startswith("spotify:track:N")]
        self.assertEqual(len(found), 5)
        self.assertLess(found[0], 10)  # mixed in, not appended at the end
        self.assertLess(found[-1], 24)
        self.assertEqual(len(set(uris)), 25)
        self.assertEqual(self.spawned, [])  # a fifth already: no fill
        self.assertEqual(finder.calls, [])

    def test_playlist_twenty_percent(self):
        # nothing held yet: made at once from the picker, then the fill swaps in a fifth
        llm = FakeLLM([("Midnight Pretenders", "Tomoko Aran"), ("Stay With Me", "Miki Matsubara"),
                       ("Last Summer Whisper", "Anri"), ("Sweet Memories", "Seiko Matsuda"),
                       ("Fly-Day Chinatown", "Yasuha"), ("Plastic Love", "Mariya Takeuchi")],
                      delay=10.0)
        discovery = Discovery(llm, FakeSearch(), self.lib, tags=self.tags)
        got = self.call(self.dj(discovery=discovery), "create", vibe="chill", size=25)
        self.assertEqual(got, {"created": "Heavy Hitters", "count": 25})
        self.assertEqual(llm.prompts, [])  # the reply never waited on the model
        before = self.made()
        self.assertEqual(len(self.spawned), 1)
        llm.delay = 0
        self.spawned[0]()
        after = self.made()
        self.assertEqual(len(after), 25)
        self.assertEqual(after[:10], before[:10])  # what may be playing already stays
        swapped = [i for i, u in enumerate(after) if u.startswith("spotify:track:new")]
        self.assertEqual(len(swapped), 5)
        self.assertTrue(all(i >= 10 for i in swapped), swapped)
        self.assertGreater(len(set(range(10, 25)) - set(swapped)), 0)
        self.assertEqual(len(set(after)), 25)
        self.assertIn("[music] added 5 new songs to Heavy Hitters", self.log.getvalue())
        self.assertEqual(llm.timeouts, [20.0])

    def test_fill_keeps_dislikes_out(self):
        llm = FakeLLM([("Sweet Memories", "Seiko Matsuda"), ("Fly-Day Chinatown", "Yasuha")])
        discovery = Discovery(llm, FakeSearch(), self.lib, tags=self.tags)
        self.picker.add_dislike(None, "Yasuha")
        self.call(self.dj(discovery=discovery), "create", vibe="chill", size=25)
        self.spawned[0]()
        self.assertIn("spotify:track:new8", self.made())  # Sweet Memories
        self.assertNotIn("spotify:track:new9", self.made())

    def test_fill_leaves_a_deleted_or_renamed_playlist_alone(self):
        changes = {"renamed": lambda pid: self.sp.lists[pid].update(name="Mine now"),
                   "description": lambda pid: self.sp.lists[pid].update(description="Tudor's"),
                   "deleted": lambda pid: self.sp.delete(pid)}
        for what, change in changes.items():
            with self.subTest(what=what):
                self.sp.lists.clear()
                self.spawned.clear()
                finder = FakeFinder(found=[new(n) for n in range(5)])
                self.call(self.dj(discovery=finder), "create", vibe="chill", size=25)
                pid = self.pid()
                before = list(self.sp.lists[pid]["uris"])
                change(pid)
                calls = len(self.sp.calls)
                self.spawned[0]()  # never raises
                self.assertEqual(self.sp.lists[pid]["uris"], before)
                self.assertFalse([c for c in self.sp.calls[calls:]
                                  if c[0] in ("add_to_playlist", "remove_from_playlist")])

    def test_rounds_down_and_skips_small_playlists(self):
        finder = FakeFinder([new(n) for n in range(10)])
        more_heavy(self.lib._library, self.tags)
        self.call(self.dj(discovery=finder), "create", vibe="heavy", size=9)
        self.assertEqual(sum(u.startswith("spotify:track:N") for u in self.made()), 1)
        self.sp.lists.clear()
        got = self.call(self.dj(discovery=finder), "create", vibe="heavy", size=4)
        self.assertEqual(got, {"created": "Heavy Hitters", "count": 4})  # 20% of 4 is none
        self.assertEqual((self.spawned, finder.calls), ([], []))

    def test_nothing_found_is_all_picker(self):
        finder = FakeFinder()
        got = self.call(self.dj(discovery=finder), "create", vibe="chill", size=25)
        self.assertEqual(got, {"created": "Heavy Hitters", "count": 25})
        before = self.made()
        self.spawned[0]()
        self.assertEqual(self.made(), before)
        self.assertEqual(finder.calls, [({"chill"}, 5, 20.0)])
        # up to 10 songs: nothing past the first 10 to swap, so no fill at all
        self.sp.lists.clear()
        self.spawned.clear()
        self.call(self.dj(discovery=finder), "create", vibe="chill", size=10)
        self.assertEqual(self.spawned, [])

    def test_new_songs_stay_a_fifth_of_a_short_playlist(self):
        picks = [new(100 + n) for n in range(7)]  # the picker found only 7 of 25
        out, k = _mix(picks, [new(n) for n in range(5)], 25)
        self.assertEqual((len(out), k), (8, 1))  # 2 of 9 would be over a fifth


class FakeTimer:
    """threading.Timer that only records what it was given."""
    made: list = []

    def __init__(self, delay, fn):
        self.delay, self.fn, self.daemon, self.started = delay, fn, False, False
        FakeTimer.made.append(self)

    def start(self):
        self.started = True


class BackgroundDelayTests(Quiet):
    """Model calls that can wait (the seed's tagging, discovery's prefetch, a new playlist's
    fill) start BACKGROUND_DELAY_S after they're asked for: Appy is speaking his reply on the
    same model server meanwhile. The auto-DJ's are dropped when its session is over by then."""

    def setUp(self):
        super().setUp()
        FakeTimer.made = []
        self.lib = TwoArtists({"X": 10, "Y": 10})
        self.tags = FakeTags({"X": {"heavy"}, "Y": {"heavy"}})
        self.discovery = FakeDiscovery([new(n) for n in range(5)])
        self.spawned: list = []
        clock = Clock(5000.0)
        self.auto = AutoDJ(Picker(self.lib, self.lib, rng=random.Random(1), clock=clock), FakeRadio(),
                           AutoSpotify(), History(), tags=self.tags, library=self.lib, clock=clock,
                           sleep=lambda s: None, spawn=self.spawned.append, discovery=self.discovery)
        self.stranger = Track(uri="spotify:track:S1", title="Some Song", artists=("Unknown Band",),
                              album="", album_uri="", liked=False, playlists=())

    def run_spawned(self):
        todo, self.spawned[:] = list(self.spawned), []
        for fn in todo:
            fn()

    def test_nothing_touches_the_model_within_the_turn(self):
        self.auto.start(self.stranger, set(), "appy-id")
        self.assertEqual((self.tags.tagged, self.discovery.prefetched), ([], []))
        self.assertEqual(len(self.spawned), 2)  # the seed's tagging and the prefetch, for later
        self.run_spawned()
        self.assertEqual(self.tags.tagged, [["Unknown Band"]])
        self.assertEqual(self.discovery.prefetched, [(set(), "spotify:track:S1")])

    def test_a_stopped_session_does_not_run_its_work(self):
        self.auto.start(self.stranger, set(), "appy-id")
        self.auto.stop("Tudor asked for a playlist")
        self.run_spawned()
        self.assertEqual((self.tags.tagged, self.discovery.prefetched), ([], []))

    def test_a_restart_runs_only_the_new_sessions_work(self):
        self.auto.start(self.stranger, set(), "appy-id")
        old = list(self.spawned)
        self.spawned.clear()
        self.auto.start(self.stranger, set(), "appy-id")  # the same untagged artist again
        for fn in old:
            fn()
        self.assertEqual((self.tags.tagged, self.discovery.prefetched), ([], []))
        self.run_spawned()
        self.assertEqual(self.tags.tagged, [["Unknown Band"]])
        self.assertEqual(len(self.discovery.prefetched), 1)

    def test_the_auto_djs_work_runs_after_the_delay(self):
        with mock.patch.object(threading, "Timer", FakeTimer):
            auto = AutoDJ(Picker(self.lib, self.lib, rng=random.Random(1)), FakeRadio(), AutoSpotify(),
                          History(), tags=self.tags, library=self.lib, sleep=lambda s: None,
                          discovery=self.discovery)
            auto.start(self.stranger, set(), "appy-id")
        self.assertEqual([(t.delay, t.daemon, t.started) for t in FakeTimer.made],
                         [(BACKGROUND_DELAY_S, True, True)] * 2)
        self.assertEqual(BACKGROUND_DELAY_S, 30.0)
        self.assertEqual((self.tags.tagged, self.discovery.prefetched), ([], []))
        for t in FakeTimer.made:
            t.fn()
        self.assertEqual(self.tags.tagged, [["Unknown Band"]])
        self.assertEqual(len(self.discovery.prefetched), 1)


class PlaylistFillDelayTests(PlaylistTestCase):
    def setUp(self):
        super().setUp()
        self.log = quiet(self)
        FakeTimer.made = []

    def test_the_fill_runs_after_the_delay(self):
        finder = FakeFinder(found=[new(n) for n in range(5)])
        with mock.patch.object(threading, "Timer", FakeTimer):
            self.call(self.dj(discovery=finder), "create", vibe="chill", size=25)
        self.assertEqual(finder.calls, [])  # nothing on the model within the turn
        self.assertEqual([(t.delay, t.daemon, t.started) for t in FakeTimer.made],
                         [(BACKGROUND_DELAY_S, True, True)])
        pid = next(iter(self.sp.lists))
        self.sp.lists[pid]["name"] = "Mine now"  # not cancelled: the fill checks the playlist itself
        FakeTimer.made[0].fn()
        self.assertEqual(finder.calls, [({"chill"}, 5, 20.0)])


if __name__ == "__main__":
    unittest.main()
