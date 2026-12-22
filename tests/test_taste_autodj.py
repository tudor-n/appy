"""The auto-DJ: Appy Radio carries on after a song or a vibe, from Tudor's taste."""
import contextlib
import io
import json
import random
import unittest

from dj import DJ
from spotify import SpotifyError, SpotifyRateLimited
from taste.autodj import LATE_TRIES, PAUSE_STOP_S, RIFF_GRACE_S, AutoDJ
from taste.history import History
from taste.library import Track
from taste.picker import NOT_READY, Picker, TasteNotReady
from tests.test_dj import HELLO, FakeRiff, FakeSpotify, assert_no_ids

RADIO = "spotify:playlist:radio"


def track(n, title=None, artist=None, album_uri="") -> Track:
    return Track(uri=f"spotify:track:t{n}", title=title or f"Song {n}",
                 artists=(artist or f"Artist {n}",), album="", album_uri=album_uri, liked=False,
                 playlists=())


SEED = track(0, "Karma Police", "Radiohead")
POOL = [track(n) for n in range(1, 30)]


class FakeRadio:
    context_uri = RADIO

    def __init__(self):
        self.calls: list[tuple] = []
        self.fail: Exception | None = None

    def start(self, seed, upcoming, device):
        self.calls.append(("start", seed.uri, [t.uri for t in upcoming], device))
        if self.fail:
            raise self.fail

    def append(self, tracks):
        self.calls.append(("append", [t.uri for t in tracks]))

    def trim(self, keep=50):
        self.calls.append(("trim",))
        return 0

    def named(self, name):
        return [c for c in self.calls if c[0] == name]


class FakePicker:
    def __init__(self, pool=POOL, ready=True):
        self.pool = list(pool)
        self.ready = ready
        self.calls: list[tuple] = []
        self.played_calls: list[tuple] = []
        self.during_pick = None  # runs inside pick(): what a turn does meanwhile

    def pick(self, vibes, n, seed=None, exclude=(), after=None):
        self.calls.append((set(vibes), n, seed.uri if seed else None, set(exclude)))
        self.after = after
        if not self.ready:
            raise TasteNotReady(NOT_READY)
        if self.during_pick:
            hook, self.during_pick = self.during_pick, None
            hook()
        skip = set(exclude) | ({seed.uri} if seed else set())
        return [t for t in self.pool if t.uri not in skip][:n]

    def played(self, uri, at):
        self.played_calls.append((uri, at))


class FakeTags:
    def __init__(self, vibes=None):
        self._vibes = vibes if vibes is not None else {"Radiohead": {"dark", "sad"}}
        self.tagged: list[list[str]] = []

    def vibes(self, artist):
        return set(self._vibes.get(artist, ()))

    def missing(self, artists):
        return [a for a in artists if a not in self._vibes]

    def tag_missing(self, artists):
        self.tagged.append(list(artists))
        return 0


class AutoSpotify(FakeSpotify):
    """test_dj's FakeSpotify plus what Spotify says is playing."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.now: dict | None = None
        self.limits: dict[str, SpotifyRateLimited] = {}  # family -> what a call would raise

    def currently_playing(self, timeout=None, retry=True):
        if "player" in self.limits:
            raise self.limits["player"]
        now = self.now() if callable(self.now) else self.now
        return dict(now) if now else None

    def rate_limit(self, family):
        return self.limits.get(family)


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


class AutoDJTestCase(unittest.TestCase):
    def setUp(self):
        self.log = io.StringIO()  # the [music] lines
        quiet = contextlib.redirect_stdout(self.log)
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)
        self.radio = FakeRadio()
        self.picker = FakePicker()
        self.sp = AutoSpotify(search={"track": [HELLO]})
        self.history = History()
        self.tags = FakeTags()
        self.clock = Clock()
        self.repeat = False
        self.spawned: list = []
        self.slept: list = []
        self.auto = AutoDJ(self.picker, self.radio, self.sp, self.history, tags=self.tags,
                           repeating=lambda: self.repeat, clock=self.clock,
                           sleep=self.slept.append, spawn=self.spawned.append)

    def now(self, t: Track, context=RADIO):
        self.sp.now = {"uri": t.uri, "context_uri": context, "title": t.title,
                       "artist": t.artist, "progress_ms": 0}

    def change_to(self, t: Track, context=RADIO):
        self.now(t, context)
        return self.auto.on_track_change()


class StartTests(AutoDJTestCase):
    def test_single_song_seeds_radio_with_two_ahead(self):
        started = self.auto.start(SEED, set(), "appy-id")
        self.assertEqual(started, SEED)
        self.assertEqual(self.radio.calls, [("start", SEED.uri, [POOL[0].uri, POOL[1].uri], "appy-id")])
        vibes, n, seed, _ = self.picker.calls[0]
        self.assertEqual((vibes, n, seed), ({"dark", "sad"}, 2, SEED.uri))  # the seed's vibe
        self.assertTrue(self.auto.active)
        self.assertEqual(self.spawned, [])  # Radiohead is tagged: nothing to do

    def test_vibe_play_starts_radio(self):
        started = self.auto.start(None, {"chill"}, "appy-id")
        self.assertEqual(started, POOL[0])
        self.assertEqual(self.radio.calls, [("start", POOL[0].uri, [POOL[1].uri, POOL[2].uri], "appy-id")])
        self.assertEqual(self.picker.calls[0][:3], ({"chill"}, 3, None))
        self.assertTrue(self.auto.active)

    def test_radio_plays_in_order(self):
        # shuffle left on (by "shuffle on", or the liked-songs fallback) would scramble it
        self.auto.start(SEED, set(), "appy-id")
        self.assertEqual([c for c in self.sp.calls if c[0] == "shuffle"], [("shuffle", False, "appy-id")])

        def refused(on, device_id):
            raise SpotifyError("Spotify didn't answer.")
        self.sp.shuffle = refused  # best effort: the radio still plays
        self.assertEqual(self.auto.start(None, {"chill"}, "appy-id"), POOL[0])
        self.assertTrue(self.auto.active)

    def test_untagged_seed_is_tagged_off_the_turn(self):
        stranger = track(99, "Some Song", "Unknown Band")
        self.auto.start(stranger, set(), "appy-id")
        self.assertEqual(self.picker.calls[0][:3], (set(), 2, stranger.uri))  # the picker widens
        self.assertEqual(self.tags.tagged, [])  # not on the turn's path...
        self.assertEqual(len(self.spawned), 1)
        self.spawned[0]()  # ...but on a thread of its own
        self.assertEqual(self.tags.tagged, [["Unknown Band"]])
        self.assertTrue(self.auto.active)

    def test_nothing_to_pick_leaves_it_off(self):
        self.picker.pool = []
        self.assertIsNone(self.auto.start(SEED, set(), "appy-id"))
        self.assertIsNone(self.auto.start(None, {"chill"}, "appy-id"))
        self.assertEqual(self.radio.calls, [])
        self.assertFalse(self.auto.active)

    def test_failures_leave_it_off(self):
        self.auto.start(SEED, set(), "appy-id")
        self.radio.fail = SpotifyError("Spotify didn't answer.")
        with self.assertRaises(SpotifyError):
            self.auto.start(SEED, set(), "appy-id")
        self.assertFalse(self.auto.active)
        self.picker.ready = False
        with self.assertRaises(TasteNotReady):
            self.auto.start(SEED, set(), "appy-id")
        self.assertFalse(self.auto.active)

    def test_new_song_restarts_with_new_seed(self):
        self.auto.start(SEED, set(), "appy-id")
        other = track(50, "Hello", "Adele")
        self.picker.pool = [track(n) for n in range(60, 70)]
        self.auto.start(other, set(), "appy-id")
        self.assertEqual(self.radio.named("start")[-1],
                         ("start", other.uri, ["spotify:track:t60", "spotify:track:t61"], "appy-id"))
        self.change_to(self.picker.pool[0])  # one ahead: one more, from the new seed
        vibes, n, seed, exclude = self.picker.calls[-1]
        self.assertEqual((n, seed), (1, other.uri))
        self.assertEqual(exclude, {other.uri, "spotify:track:t60", "spotify:track:t61"})
        self.assertEqual(self.radio.named("append"), [("append", ["spotify:track:t62"])])


class TopUpTests(AutoDJTestCase):
    def test_top_up_keeps_two_ahead(self):
        self.auto.start(SEED, set(), "appy-id")
        self.assertIsNone(self.change_to(SEED))  # the seed: two ahead already, card shown by the tool
        self.assertEqual(self.radio.named("append"), [])
        card = self.change_to(POOL[0])
        self.assertEqual(card, {"title": "Song 1", "artist": "Artist 1"})  # the card's next song
        self.assertEqual(self.radio.named("append"), [("append", [POOL[2].uri])])
        _, n, seed, exclude = self.picker.calls[-1]
        self.assertEqual((n, seed), (1, SEED.uri))  # still the seed's vibe
        self.assertEqual(exclude, {SEED.uri, POOL[0].uri, POOL[1].uri})  # never twice in the radio
        self.change_to(POOL[1])
        self.assertEqual(self.radio.named("append")[-1], ("append", [POOL[3].uri]))
        self.assertGreaterEqual(len(self.radio.named("trim")), 2)  # played ones beyond the last 50 go

    def test_skipping_ahead_tops_up_more(self):
        self.auto.start(None, {"heavy"}, "appy-id")
        self.change_to(POOL[2])  # jumped to the last one: two more
        self.assertEqual(self.radio.named("append"), [("append", [POOL[3].uri, POOL[4].uri])])
        self.assertEqual(self.picker.calls[-1][:3], ({"heavy"}, 2, None))

    def test_no_top_up_while_repeating_song(self):
        self.auto.start(SEED, set(), "appy-id")
        self.repeat = True
        self.change_to(POOL[1])  # skipped to the last pick while the song repeats
        self.assertEqual(self.radio.named("append"), [])
        self.assertTrue(self.auto.active)
        self.repeat = False  # repeat off: the next change catches up
        self.change_to(POOL[1])
        self.assertEqual(self.radio.named("append"), [("append", [POOL[2].uri, POOL[3].uri])])

    def test_waits_for_spotify_to_catch_up_with_the_player(self):
        self.auto.start(SEED, set(), "appy-id")
        reports = [SEED, SEED, POOL[0]]  # Spotify still says the old song at first
        self.sp.currently_playing = lambda: {"uri": (t := reports.pop(0)).uri, "context_uri": RADIO,
                                             "title": t.title, "artist": t.artist}
        card = self.auto.on_track_change({"title": "Song 1", "artist": "Artist 1", "album": ""})
        self.assertEqual(card, {"title": "Song 1", "artist": "Artist 1"})
        self.assertEqual(len(self.slept), 2)
        self.assertEqual(self.radio.named("append"), [("append", [POOL[2].uri])])

    def test_song_not_from_the_radio_is_left_alone(self):
        # e.g. a song Tudor queued plays ahead of the radio
        self.auto.start(SEED, set(), "appy-id")
        self.change_to(track(77))
        self.change_to(track(78), context=None)  # Spotify may give a queued song no context
        self.assertEqual(self.radio.named("append"), [])
        self.assertTrue(self.auto.active)
        self.assertEqual(self.history.unique(), [track(77).uri, track(78).uri])

    def test_top_up_for_a_replaced_session_is_dropped(self):
        # A turn starts a new song while the watcher is picking for the old one
        self.auto.start(SEED, set(), "appy-id")
        other = track(50)
        self.picker.during_pick = lambda: self.auto.start(other, set(), "appy-id")
        self.change_to(POOL[1])
        self.assertEqual(self.radio.named("append"), [])
        self.assertEqual(self.radio.named("start")[-1][1], other.uri)

    def test_watcher_errors_are_swallowed(self):
        self.auto.start(SEED, set(), "appy-id")

        def broken():
            raise SpotifyError("Spotify didn't answer.")
        self.sp.currently_playing = broken
        self.assertIsNone(self.auto.on_track_change())
        self.now(POOL[1])
        self.radio.append = lambda tracks: (_ for _ in ()).throw(SpotifyError("nope"))
        del self.sp.currently_playing
        self.assertIsNone(self.auto.on_track_change())


class TwoArtists:
    """A library of two heavy artists, ten songs each, for the real picker."""
    ready = True
    built_at = 1.0
    version = 1

    def __init__(self, songs=None):
        songs = songs or {"X": 10, "Y": 10}  # artist: how many songs
        self._tracks = [Track(uri=f"spotify:track:{a}{i}", title=f"{a} song {i}", artists=(a,),
                              album="", album_uri="", liked=False, playlists=())
                        for a, k in songs.items() for i in range(k)]

    def tracks(self):
        return list(self._tracks)

    def by_uri(self, uri):
        return next((t for t in self._tracks if t.uri == uri), None)

    def playlists(self):
        return []

    # the ArtistTags side
    def vibes(self, artist):
        return {"heavy"}

    def genres(self, artist):
        return set()

    def missing(self, artists):
        return []


class RealPickerTopUpTests(unittest.TestCase):
    def play_through(self, rng_seed, seed_song, songs=None, played=12, seed_uri="spotify:track:X0") -> list[str]:
        """The artists in Appy Radio, in order, after its first `played` songs played in turn."""
        lib = TwoArtists(songs)
        clock = Clock(5000.0)
        picker = Picker(lib, lib, rng=random.Random(rng_seed), clock=clock)
        radio, sp = FakeRadio(), AutoSpotify()
        auto = AutoDJ(picker, radio, sp, History(), tags=lib, library=lib, clock=clock,
                      sleep=lambda s: None, spawn=lambda fn: None)

        def contents():
            _, first, upcoming, _ = radio.named("start")[0]
            return [first] + upcoming + [u for c in radio.named("append") for u in c[1]]
        with contextlib.redirect_stdout(io.StringIO()):
            if seed_song:
                auto.start(lib.by_uri(seed_uri), set(), "appy-id")
            else:
                auto.start(None, {"heavy"}, "appy-id")
            for i in range(played):
                clock.t += 200
                sp.now = {"uri": contents()[i], "context_uri": RADIO, "title": "", "artist": ""}
                auto.on_track_change()
        return [lib.by_uri(u).artist for u in contents()]

    def test_picker_counts_the_songs_lined_up(self):
        lib = TwoArtists()
        for rng_seed in range(20):
            picker = Picker(lib, lib, rng=random.Random(rng_seed))
            got = picker.pick({"heavy"}, 1, seed=lib.by_uri("spotify:track:Y0"),
                              after=["spotify:track:X1", "spotify:track:X2"])
            self.assertEqual(got[0].artist, "Y")  # the seed played long ago: not the run's end

    def test_top_ups_never_make_three_in_a_row(self):
        for seed_song in (True, False):
            for rng_seed in range(40):
                with self.subTest(seed_song=seed_song, rng=rng_seed):
                    artists = self.play_through(rng_seed, seed_song)
                    self.assertGreaterEqual(len(artists), 14)
                    runs = ["".join(artists[i:i + 3]) for i in range(len(artists) - 2)]
                    self.assertNotIn("XXX", runs, artists)
                    self.assertNotIn("YYY", runs, artists)


    def test_a_big_artist_is_spaced_out_over_a_session(self):
        # Seen in a simulation on his library: D'Angelo (many songs) 11 of 20 after John Mayer
        songs = {"X": 40, **{f"S{k}": 6 for k in range(6)}}
        for seed_song in (True, False):  # the seed by a small artist: X shares its every vibe
            for rng_seed in range(30):
                with self.subTest(seed_song=seed_song, rng=rng_seed):
                    artists = self.play_through(rng_seed, seed_song, songs, played=28,
                                                seed_uri="spotify:track:S00")
                    self.assertGreaterEqual(len(artists), 30)
                    for i in range(len(artists) - 9):
                        window = artists[i:i + 10]
                        self.assertLessEqual(max(window.count(a) for a in set(window)), 2, artists)


class HistoryTests(AutoDJTestCase):
    def test_history_feeds_session_and_picker(self):
        # every song on Appy's player counts, auto-DJ or not (his gym playlist too)
        self.change_to(track(5), context="spotify:playlist:gym")
        self.clock.t = 1200.0
        self.change_to(track(6), context="spotify:playlist:gym")
        self.change_to(track(6), context="spotify:playlist:gym")  # the same song still: once
        self.assertEqual(self.history.unique(), ["spotify:track:t5", "spotify:track:t6"])
        self.assertEqual(self.picker.played_calls,
                         [("spotify:track:t5", 1000.0), ("spotify:track:t6", 1200.0)])
        self.assertFalse(self.auto.active)
        self.assertEqual(self.radio.calls, [])


class StopRuleTests(AutoDJTestCase):
    def test_spotify_late_with_a_song_change_doesnt_stop_the_radio(self):
        self.auto.start(SEED, set(), "appy-id")
        self.now(track(99), "spotify:playlist:gym")  # the song and playlist from before the start
        self.assertIsNone(self.auto.on_track_change({"title": SEED.title, "artist": "Radiohead"}))
        self.assertTrue(self.auto.active)
        self.now(SEED)
        self.auto.tick(own_playing=True, riff_playing=False)  # looks again: Spotify has it now
        self.assertTrue(self.auto.active)
        self.assertEqual(self.auto._last_uri, SEED.uri)

    def test_another_playlist_still_stops_it_in_the_end(self):
        self.auto.start(SEED, set(), "appy-id")
        self.now(track(99), "spotify:playlist:gym")
        self.auto.on_track_change({"title": "Another title for it", "artist": "x"})
        for _ in range(LATE_TRIES):
            self.auto.tick(own_playing=True, riff_playing=False)
        self.assertFalse(self.auto.active)

    def dj(self, own=None):
        self.own = own or FakeRiff(now={"title": "Karma Police", "artist": "Radiohead"})
        self.sp._search = {"track": [HELLO],
                           "album": [{"name": "25", "uri": "spotify:album:25", "artist": "Adele"}],
                           "artist": [{"name": "Adele", "uri": "spotify:artist:adele"}]}
        self.sp._playlists = [{"name": "gym", "uri": "spotify:playlist:gym"}]
        return DJ(self.own, self.sp, sleep=lambda s: None, auto_dj=self.auto)

    def test_each_stop_rule(self):
        plays = {"playlist": ("gym", "playlist"), "album": ("25", "album"), "liked": ("", "liked")}
        for name, (query, kind) in plays.items():
            with self.subTest(play=name):
                dj = self.dj()
                self.auto.start(SEED, set(), "appy-id")
                raw = dj.play_music(query, kind)
                assert_no_ids(self, raw)
                self.assertNotIn("error", json.loads(raw))
                self.assertFalse(self.auto.active)

        with self.subTest("an artist starts one of their songs inside the radio"):
            dj = self.dj()
            self.auto.start(SEED, set(), "appy-id")
            result = json.loads(dj.play_music("adele", "artist"))
            self.assertEqual(self.radio.named("start")[-1][1], HELLO["uri"])
            self.assertEqual(result["title"], "Hello")
            self.assertTrue(self.auto.active)

        with self.subTest("queueing a song keeps it going"):
            dj = self.dj()
            self.auto.start(SEED, set(), "appy-id")
            dj.play_music("hello", "track", queue=True)
            self.assertTrue(self.auto.active)

        with self.subTest("paused for more than 30 minutes"):
            self.auto.start(SEED, set(), "appy-id")
            self.auto.tick(own_playing=False, riff_playing=False)
            self.clock.t += PAUSE_STOP_S
            self.auto.tick(own_playing=False, riff_playing=False)
            self.assertTrue(self.auto.active)
            self.clock.t += 1
            self.auto.tick(own_playing=False, riff_playing=False)
            self.assertFalse(self.auto.active)

        with self.subTest("playing again resets the pause"):
            self.auto.start(SEED, set(), "appy-id")
            self.auto.tick(own_playing=False, riff_playing=False)
            self.clock.t += PAUSE_STOP_S - 60
            self.auto.tick(own_playing=True, riff_playing=False)
            self.auto.tick(own_playing=False, riff_playing=False)
            self.clock.t += PAUSE_STOP_S - 60
            self.auto.tick(own_playing=False, riff_playing=False)
            self.assertTrue(self.auto.active)

        with self.subTest("stop the music, then 30 minutes"):
            dj = self.dj()
            self.auto.start(SEED, set(), "appy-id")
            self.assertTrue(json.loads(dj.music_control("pause"))["ok"])
            self.auto.tick(own_playing=self.own.is_playing(), riff_playing=False)
            self.assertTrue(self.auto.active)  # a pause alone doesn't end the radio
            self.clock.t += PAUSE_STOP_S + 1
            self.auto.tick(own_playing=self.own.is_playing(), riff_playing=False)
            self.assertFalse(self.auto.active)

        with self.subTest("playback moved to Riff"):
            self.auto.start(SEED, set(), "appy-id")
            self.auto.tick(own_playing=False, riff_playing=True)  # Riff not paused yet, Appy's not started
            self.assertTrue(self.auto.active)
            self.clock.t += RIFF_GRACE_S + 1
            self.auto.tick(own_playing=False, riff_playing=True)
            self.assertFalse(self.auto.active)

        with self.subTest("Appy Radio no longer the context"):
            self.auto.start(SEED, set(), "appy-id")
            self.change_to(track(8), context="spotify:album:other")
            self.assertFalse(self.auto.active)
            self.change_to(POOL[1])  # back on the radio by hand: still off, no top-up
            self.assertEqual(self.radio.named("append"), [])

        with self.subTest("stopped: ticks and changes do nothing"):
            self.radio.calls.clear()
            self.auto.stop("test")
            self.auto.tick(own_playing=False, riff_playing=True)
            self.change_to(POOL[1])
            self.assertEqual(self.radio.calls, [])


class LoadedPlayer(FakeRiff):
    """Appy's own player whose MPRIS says which song its audio player has loaded."""

    def __init__(self, loaded, **kw):
        super().__init__(**kw)
        self.loaded = loaded

    TITLES = {"spotify:track:imfree": ("I'm Free", "Kenny Loggins"), HELLO["uri"]: ("Hello", "Adele"),
              "spotify:track:relinked": ("Hello", "Adele")}

    def track_uri(self):
        self._require()
        return self.loaded() if callable(self.loaded) else self.loaded

    def now_playing(self):  # MPRIS's title goes with its track id
        uri = self.track_uri()
        if uri is None:
            return super().now_playing()
        title, artist = self.TITLES[uri]
        return {"title": title, "artist": artist, "album": ""}


class DJRadioTests(AutoDJTestCase):
    def dj(self, own=None):
        self.own = own or FakeRiff(now={"title": "Hello", "artist": "Adele"})
        return DJ(self.own, self.sp, sleep=lambda s: None, auto_dj=self.auto)

    def plays(self):
        return [c for c in self.sp.calls if c[0] == "play"]

    def test_single_song_plays_inside_the_radio(self):
        raw = self.dj().play_music("hello", "track")
        assert_no_ids(self, raw)
        result = json.loads(raw)
        self.assertEqual(self.radio.named("start"), [("start", HELLO["uri"], [POOL[0].uri, POOL[1].uri], "appy-id")])
        self.assertEqual(self.plays(), [])  # no album takeover
        self.assertEqual((result["playing"], result["title"], result["artist"]),
                         ("Hello by Adele", "Hello", "Adele"))
        self.assertTrue(self.auto.active)

    def test_vibe_play(self):
        self.own = FakeRiff(now={"title": "Song 1", "artist": "Artist 1"})
        raw = self.dj(self.own).play_music("something chill", "vibe")
        assert_no_ids(self, raw)
        result = json.loads(raw)
        self.assertEqual(self.picker.calls[0][:3], ({"chill"}, 3, None))
        self.assertEqual(self.radio.named("start")[0][1], POOL[0].uri)
        self.assertEqual((result["title"], result["artist"]), ("Song 1", "Artist 1"))
        self.assertEqual(result["vibe"], "chill")
        self.assertTrue(self.auto.active)

    def lagging(self, *songs):
        """Appy's player as seen live: the song before the play, then another old one
        (never the radio's first song) while Spotify switches."""
        class Lagging(FakeRiff):
            def now_playing(self):
                self.reads = getattr(self, "reads", 0) + 1
                return dict(songs[min(self.reads, len(songs)) - 1])
        return Lagging()

    def test_vibe_play_names_the_first_radio_song_not_the_old_one(self):
        # Seen live: "playing" was Metallica's song, title/artist the previous one (risy)
        own = self.lagging({"title": "Prev", "artist": "Someone", "album": ""},
                           {"title": "new year old me", "artist": "risy", "album": ""})
        dj = self.dj(own)
        raw = dj.play_music("something heavy", "vibe")
        result = json.loads(raw)
        self.assertEqual((result["playing"], result["title"], result["artist"]),
                         ("Song 1 by Artist 1", "Song 1", "Artist 1"))
        card = dj.music_card("play_music", raw)
        self.assertEqual((card["title"], card["artist"]), ("Song 1", "Artist 1"))

    def test_single_song_on_the_radio_names_that_song_not_the_old_one(self):
        own = self.lagging({"title": "Prev", "artist": "Someone", "album": ""},
                           {"title": "new year old me", "artist": "risy", "album": ""})
        dj = self.dj(own)
        raw = dj.play_music("hello", "track")
        result = json.loads(raw)
        self.assertTrue(self.radio.named("start"))
        self.assertEqual((result["playing"], result["title"], result["artist"]),
                         ("Hello by Adele", "Hello", "Adele"))
        self.assertEqual(dj.music_card("play_music", raw)["title"], "Hello")

    def test_vibe_can_not_be_queued_or_empty(self):
        dj = self.dj()
        self.assertIn("error", json.loads(dj.play_music("chill", "vibe", queue=True)))
        self.assertIn("error", json.loads(dj.play_music("", "vibe")))
        self.assertEqual(self.radio.calls, [])

    def test_not_ready_falls_back_to_plain_play(self):
        # Review Focus 1: the index or tags aren't built yet
        self.picker.ready = False
        dj = self.dj()
        raw = dj.play_music("hello", "track")
        assert_no_ids(self, raw)
        self.assertEqual(self.plays(), [("play", "appy-id", "spotify:album:25", None, HELLO["uri"])])
        self.assertEqual(json.loads(raw)["title"], "Hello")
        self.assertFalse(self.auto.active)
        raw = dj.play_music("something chill", "vibe")
        assert_no_ids(self, raw)
        self.assertEqual(json.loads(raw), {"error": NOT_READY})
        self.assertEqual(len(self.plays()), 1)

    def test_not_ready_vibe_says_so_at_once_and_changes_nothing(self):
        # no model call to map the words (up to 3 s) and no repeat change before saying so
        self.picker.ready = False
        mapped = []
        self.auto.vibes_for = lambda text: mapped.append(text) or {"chill"}
        dj = self.dj()
        raw = dj.play_music("music for soldering", "vibe")
        self.assertEqual(json.loads(raw), {"error": NOT_READY})
        self.assertEqual(mapped, [])
        self.assertEqual([c for c in self.own.calls if c[0] == "set_loop"], [])
        self.assertEqual((self.radio.calls, self.plays()), ([], []))

    def test_nothing_picked_plays_the_song_alone(self):
        self.picker.pool = []
        dj = self.dj()
        dj.play_music("hello", "track")
        self.assertEqual(self.plays(), [("play", "appy-id", "spotify:album:25", None, HELLO["uri"])])
        result = json.loads(dj.play_music("chill", "vibe"))
        self.assertIn("error", result)
        self.assertFalse(self.auto.active)

    def test_radio_failure_falls_back_to_plain_play(self):
        self.radio.fail = SpotifyError("Spotify didn't answer.")
        dj = self.dj()
        dj.play_music("hello", "track")
        self.assertEqual(self.plays(), [("play", "appy-id", "spotify:album:25", None, HELLO["uri"])])
        raw = dj.play_music("chill", "vibe")  # the picks themselves, without the radio
        assert_no_ids(self, raw)
        self.assertFalse(self.auto.active)

    def fallback(self, album_uris, fail=None):
        """A vibe with the radio down: picks 1..3 with these album uris."""
        self.radio.fail = fail or SpotifyRateLimited(self.clock.t + 60, "playlist", now=self.clock.t)
        self.picker.pool = [track(n, album_uri=a) for n, a in enumerate(album_uris, 1)]
        dj = self.dj()
        return dj, dj.play_music("chill", "vibe")

    def test_vibe_without_radio_plays_first_pick_in_its_album_and_queues_nothing(self):
        # seen live: queued picks can't be taken back out of Spotify's queue, so they
        # played ahead of the next thing Tudor asked for (an album, "another from it")
        dj, raw = self.fallback(["spotify:album:a1", "spotify:album:a2", "spotify:album:a3"])
        self.assertEqual([c for c in self.sp.calls if c[0] in ("play", "queue")], [
            ("play", "appy-id", "spotify:album:a1", None, "spotify:track:t1")])
        result = json.loads(raw)
        self.assertNotIn("error", result)
        self.assertIn("Song 1", result["playing"])
        self.assertNotIn("Song 2", result["playing"])
        assert_no_ids(self, raw)
        self.assertFalse(self.auto.active)  # no radio, nothing for the auto-DJ to top up

    def test_vibe_fallback_skips_a_first_pick_without_an_album(self):
        _, raw = self.fallback(["", "spotify:album:a2", "spotify:album:a3"], fail=SpotifyError("down"))
        self.assertEqual(self.plays()[-1], ("play", "appy-id", "spotify:album:a2", None, "spotify:track:t2"))
        self.assertEqual([c for c in self.sp.calls if c[0] == "queue"], [])
        self.assertIn("Song 2", json.loads(raw)["playing"])

    def test_vibe_fallback_with_nothing_playable_keeps_the_old_music(self):
        for albums in (["", "", ""], ["spotify:album:a1", "", ""]):
            self.sp.calls.clear()
            if albums[0]:
                self.sp.play_error = SpotifyError("Spotify didn't answer.")
            dj, raw = self.fallback(albums)
            self.assertIn("error", json.loads(raw))
            assert_no_ids(self, raw)
            self.assertEqual(self.plays(), [("play", "appy-id", "spotify:album:a1", None, "spotify:track:t1")]
                             if albums[0] else [])
            self.assertFalse([c for c in self.own.calls if c[0] == "pause"])  # still playing
            self.assertFalse(self.auto.active)

    def test_anything_unexpected_still_plays(self):
        def boom(*a, **k):
            raise RuntimeError("bug")
        self.auto.start = boom
        dj = self.dj()
        raw = dj.play_music("hello", "track")
        self.assertEqual(self.plays(), [("play", "appy-id", "spotify:album:25", None, HELLO["uri"])])
        self.assertNotIn("error", json.loads(raw))
        raw = dj.play_music("chill", "vibe")
        self.assertIn("error", json.loads(raw))
        assert_no_ids(self, raw)

    def test_names_artist_uses_the_library(self):
        class Matcher:
            def best(self, query, kind):
                return ("Nirvana", 100.0) if query.lower() == "nirvana" else ("Nirvana", 40.0)
        dj = DJ(FakeRiff(), self.sp, sleep=lambda s: None, matcher=Matcher())
        self.assertTrue(dj.names_artist("nirvana"))
        self.assertFalse(dj.names_artist("heavy"))
        self.assertFalse(DJ(FakeRiff(), self.sp).names_artist("nirvana"))  # no library: never

    # Seen live: spotifyd resolved the radio's first song against the playlist as it was
    # before Appy Radio's songs were replaced ("Failed to resolve index"), so the song
    # before it played on while the result named the new one
    OLD = {"uri": "spotify:track:imfree", "context_uri": RADIO, "title": "I'm Free",
           "artist": "Kenny Loggins", "device": "Appy"}

    def test_a_radio_start_that_never_shows_is_sent_once_more_then_not_named(self):
        self.sp.now = self.OLD
        raw = self.dj().play_music("hello", "track")
        assert_no_ids(self, raw)
        result = json.loads(raw)
        self.assertEqual(self.plays(), [("play", "appy-id", RADIO, None, HELLO["uri"])])  # once more
        # an error, never a `playing` (report 2 §7: Gemma took `playing` + a note as success 10/10)
        # (review) Riff is paused by then: only "my player showed another song" is known
        self.assertEqual(result, {"error": "Spotify hasn't confirmed Hello by Adele started: "
                                           "my player showed another song instead."})
        self.assertIsNone(self.dj().music_card("play_music", raw))  # no card for an unknown song

    def test_a_vibe_start_that_never_shows_is_an_error_without_the_vibe(self):
        self.sp.now = self.OLD
        result = json.loads(self.dj().play_music("something chill", "vibe"))
        self.assertIn("error", result)
        self.assertIn("Song 1 by Artist 1", result["error"])
        self.assertNotIn("playing", result)
        self.assertNotIn("vibe", result)

    def test_a_vibe_start_sent_again_that_shows_is_named(self):
        plays = self.plays
        self.sp.now = lambda: (self.OLD if not plays() else
                               {"uri": POOL[0].uri, "context_uri": RADIO, "title": "Song 1",
                                "artist": "Artist 1", "device": "Appy"})
        result = json.loads(self.dj().play_music("something chill", "vibe"))
        self.assertEqual(self.plays(), [("play", "appy-id", RADIO, None, POOL[0].uri)])
        self.assertEqual((result["title"], result["artist"]), ("Song 1", "Artist 1"))
        self.assertNotIn("note", result)

    def test_a_start_that_shows_or_cant_be_checked_is_left_alone(self):
        hello = {"uri": HELLO["uri"], "context_uri": RADIO, "title": "Hello", "artist": "Adele",
                 "device": "Appy"}
        for now in (hello, None, SpotifyError("I can't reach Spotify right now.")):
            with self.subTest(now=now):
                self.sp.calls.clear()
                if isinstance(now, Exception):
                    self.sp.now = None
                    self.sp.limits["player"] = now
                else:
                    self.sp.now = now
                result = json.loads(self.dj().play_music("hello", "track"))
                self.sp.limits.clear()
                self.assertEqual(self.plays(), [])
                self.assertEqual(result["title"], "Hello")
                self.assertNotIn("note", result)

    # Seen live (2026-12-01): the Web API named the radio's new first song (spotifyd's
    # Connect state had moved to it once the replaced playlist reached it) while
    # spotifyd's audio player kept the song before, so "Chasing Cars" was announced over
    # "Never Know", and the next play then started Chasing Cars. spotifyd's MPRIS follows
    # the song actually loaded: a start counts only once both show it.
    HELLO_NOW = {"uri": HELLO["uri"], "context_uri": RADIO, "title": "Hello", "artist": "Adele",
                 "device": "Appy"}

    def loaded_dj(self, loaded):
        self.own = LoadedPlayer(loaded)  # Appy's own player (spotifyd), not Riff
        return DJ(FakeRiff(status="Paused"), self.sp, sleep=lambda s: None, auto_dj=self.auto,
                  own_player=self.own)

    def test_a_start_the_web_api_shows_but_the_player_never_loaded_is_sent_again(self):
        self.sp.now = self.HELLO_NOW
        plays = self.plays
        raw = self.loaded_dj(lambda: self.OLD["uri"] if not plays() else HELLO["uri"]).play_music("hello", "track")
        result = json.loads(raw)
        self.assertEqual(self.plays(), [("play", "appy-id", RADIO, None, HELLO["uri"])])  # once more
        self.assertEqual((result["title"], result["artist"]), ("Hello", "Adele"))
        self.assertNotIn("note", result)

    def test_a_start_the_player_never_loads_is_not_named(self):
        self.sp.now = self.HELLO_NOW
        result = json.loads(self.loaded_dj(self.OLD["uri"]).play_music("hello", "track"))
        self.assertEqual(len(self.plays()), 1)
        self.assertIn("error", result)
        self.assertNotIn("playing", result)

    def test_a_start_both_show_or_the_player_cant_say_is_left_alone(self):
        for loaded in (HELLO["uri"], None):
            with self.subTest(loaded=loaded):
                self.sp.calls.clear()
                self.sp.now = self.HELLO_NOW
                result = json.loads(self.loaded_dj(loaded).play_music("hello", "track"))
                self.assertEqual(self.plays(), [])
                self.assertEqual(result["title"], "Hello")

    def test_a_relinked_song_the_player_loaded_under_another_id_counts(self):
        self.sp.now = self.HELLO_NOW
        result = json.loads(self.loaded_dj("spotify:track:relinked").play_music("hello", "track"))
        self.assertEqual(self.plays(), [])  # MPRIS has "Hello" by title
        self.assertEqual(result["title"], "Hello")

    def test_the_player_alone_confirms_when_the_web_api_cant_be_asked(self):
        self.sp.now = None
        self.sp.limits["player"] = SpotifyRateLimited(self.clock.t + 60, "player", now=self.clock.t)
        result = json.loads(self.loaded_dj(self.OLD["uri"]).play_music("hello", "track"))
        self.sp.limits.clear()
        self.assertEqual(len(self.plays()), 1)  # MPRIS shows the old song: sent once more
        self.assertIn("error", result)
        self.assertNotIn("playing", result)

    def reads_then(self, n_old, then):
        """What the Web API answers: the old song for `n_old` reads, then `then` (a song,
        or an exception to raise). Returns the list of reads."""
        reads = []
        hello = {"uri": HELLO["uri"], "context_uri": RADIO, "title": "Hello", "artist": "Adele",
                 "device": "Appy"}

        def now():
            reads.append(1)
            if len(reads) <= n_old:
                return self.OLD
            if isinstance(then, Exception):
                raise then
            return then or hello
        self.sp.now = now
        return reads

    def timed_dj(self):
        self.own = FakeRiff(now={"title": "Hello", "artist": "Adele"})
        self.dj_slept = []
        return DJ(self.own, self.sp, sleep=self.dj_slept.append, auto_dj=self.auto)

    def test_a_slow_start_is_waited_for_not_sent_again(self):
        # (review) spotifyd can take over 2 s to start a playlist: no second play for that
        self.reads_then(4, None)  # it shows on the 5th read, 4 s in
        result = json.loads(self.timed_dj().play_music("hello", "track"))
        self.assertEqual(self.plays(), [])
        self.assertEqual(result["title"], "Hello")

    def test_a_rate_limit_stops_the_check_and_sends_nothing_again(self):
        reads = self.reads_then(1, SpotifyRateLimited(self.clock.t + 60, "player", now=self.clock.t))
        result = json.loads(self.timed_dj().play_music("hello", "track"))
        self.assertEqual((len(reads), self.plays()), (2, []))
        self.assertEqual(result["title"], "Hello")
        # while the auto-DJ waits out a rate limit on the player, nothing is asked at all
        reads = self.reads_then(99, None)
        self.auto._hold(SpotifyRateLimited(self.clock.t + 60, "player", now=self.clock.t))
        result = json.loads(self.timed_dj().play_music("hello", "track"))
        self.assertEqual((reads, self.plays()), ([], []))
        self.assertEqual(result["title"], "Hello")

    def test_the_check_is_bounded(self):
        from dj import CONFIRM_S
        reads = self.reads_then(99, None)  # never shows
        result = json.loads(self.timed_dj().play_music("hello", "track"))
        self.assertEqual(len(self.plays()), 1)  # sent once more, no more
        self.assertNotIn("title", result)
        self.assertEqual(sum(self.dj_slept), 2 * CONFIRM_S)  # two looks, CONFIRM_S each
        self.assertLessEqual(len(reads), 2 * (CONFIRM_S + 1))

    KENNY = {"name": "Kenny Loggins", "uri": "spotify:artist:kenny"}

    @staticmethod
    def kenny(title, n, artist="Kenny Loggins"):
        return {"name": title, "uri": f"spotify:track:k{n}", "artist": artist, "artists": [artist],
                "album_uri": f"spotify:album:k{n}"}

    def artist_dj(self, tracks, playing="Footloose"):
        self.sp._search = {"artist": [self.KENNY], "track": tracks}
        return self.dj(FakeRiff(now={"title": playing, "artist": "Kenny Loggins"}))

    def test_an_artist_play_lines_up_their_songs_not_played_lately(self):
        # Seen live: an artist's context always starts at their top song (Footloose), so "a
        # different one from Kenny" played it again. Their songs not played lately go first,
        # in Appy Radio; the auto-DJ carries on after them in their vibe
        dj = self.artist_dj([self.kenny("Footloose", 1), self.kenny("Top Gun Anthem", 2, "Harold Faltermeyer"),
                             self.kenny("Danger Zone", 3), self.kenny("I'm Free", 4),
                             self.kenny("This Is It", 5), self.kenny("Alright", 6)])
        dj.saw_song({"title": "Danger Zone - Remastered", "artist": "Kenny Loggins"})
        raw = dj.play_music("Kenny Loggins", "artist")
        assert_no_ids(self, raw)
        result = json.loads(raw)
        self.assertIn(("search", 'artist:"Kenny Loggins"', "track"), self.sp.calls)
        self.assertEqual(self.radio.named("start"),
                         [("start", "spotify:track:k4", ["spotify:track:k5", "spotify:track:k6"], "appy-id")])
        self.assertEqual((result["title"], result["artist"]), ("I'm Free", "Kenny Loggins"))
        self.assertTrue(self.auto.active)

    def test_an_artist_with_few_new_songs_gets_picks_after_them(self):
        dj = self.artist_dj([self.kenny("Footloose", 1), self.kenny("Danger Zone", 3)])
        dj.play_music("Kenny Loggins", "artist")
        self.assertEqual(self.radio.named("start"),
                         [("start", "spotify:track:k3", [POOL[0].uri, POOL[1].uri], "appy-id")])
        dj = self.artist_dj([self.kenny("Footloose", 1)])  # only the one playing: that again
        dj.play_music("Kenny Loggins", "artist")
        self.assertEqual(self.radio.named("start")[-1][1], "spotify:track:k1")

    def test_an_artist_plays_their_context_when_taste_isnt_ready_or_none_of_theirs_is_found(self):
        self.picker.ready = False
        dj = self.artist_dj([self.kenny("Danger Zone", 3), self.kenny("I'm Free", 4), self.kenny("Alright", 6)])
        result = json.loads(dj.play_music("Kenny Loggins", "artist"))
        self.assertEqual(self.plays(), [("play", "appy-id", "spotify:artist:kenny", None)])
        self.assertEqual(result["playing"], "Kenny Loggins")
        self.picker.ready = True
        self.sp.calls.clear()
        self.artist_dj([self.kenny("Top Gun Anthem", 2, "Harold Faltermeyer")]).play_music("Kenny Loggins", "artist")
        self.assertEqual(self.plays(), [("play", "appy-id", "spotify:artist:kenny", None)])
        self.assertEqual(self.radio.named("start"), [])

    # Spotify's track search as it answered live on 11 Dec: 5 hits at most, `artist:"Prince"`
    # mostly other artists; the plain name has more of his
    PRINCE = {"name": "Prince", "uri": "spotify:artist:prince"}

    @staticmethod
    def song(title, n, artist="Prince"):
        return {"name": title, "uri": f"spotify:track:p{n}", "artist": artist, "artists": [artist],
                "album_uri": f"spotify:album:p{n}"}

    def prince_dj(self, playing=("As The Years Go Passing By", "Albert King")):
        searches = {
            ('artist:"Prince"', "track"): [self.song("Purple Rain", 1), self.song("Rechazame", 90, "Prince Royce"),
                                           self.song("Corazón Sin Cara", 91, "Prince Royce"),
                                           self.song("Sometimes", 92, "Mattyeux")],
            ("Prince", "track"): [self.song("When Doves Cry", 2), self.song("Purple Rain", 1),
                                  self.song("Kiss", 3), self.song("Prince Ali", 93, "Will Smith"),
                                  self.song("Let's Go Crazy", 4)],
            ("Kiss Prince", "track"): [self.song("Kiss", 3)],
            ("Prince", "artist"): [self.PRINCE],
        }
        self.sp.search = lambda q, kind, limit=5: (self.sp.calls.append(("search", q, kind))
                                                   or list(searches.get((q, kind), [])))
        return self.dj(FakeRiff(now={"title": playing[0], "artist": playing[1]}))

    def test_an_artist_play_finds_their_songs_by_their_plain_name_too(self):
        # Seen live 11 Dec: only Purple Rain was theirs, so Avenged Sevenfold came right after it
        self.prince_dj().play_music("Prince", "artist")
        self.assertEqual(self.radio.named("start"), [("start", "spotify:track:p1",
                                                      ["spotify:track:p2", "spotify:track:p3"], "appy-id")])

    def test_an_artist_play_skips_their_songs_already_queued(self):
        dj = self.prince_dj()
        dj.play_music("Kiss Prince", "track", queue=True)
        dj.play_music("Prince", "artist")
        start = self.radio.named("start")[0]
        self.assertEqual(start[1], "spotify:track:p1")
        self.assertNotIn("spotify:track:p3", start[2])

    def test_queueing_an_artist_queues_one_of_their_songs_not_lined_up_yet(self):
        # Seen live 11 Dec: "queue kiss by prince and then something else by prince": the
        # second came as kind "vibe", and a vibe or artist couldn't be queued at all
        dj = self.prince_dj(playing=("Purple Rain", "Prince"))
        dj.play_music("Kiss Prince", "track", queue=True)
        for kind in ("artist", "vibe"):
            with self.subTest(kind=kind):
                raw = dj.play_music("Prince", kind, queue=True)
                assert_no_ids(self, raw)
                self.assertTrue(json.loads(raw)["queued"])
        self.assertEqual([c[1] for c in self.sp.calls if c[0] == "queue"],
                         ["spotify:track:p3", "spotify:track:p2", "spotify:track:p4"])
        self.assertEqual(json.loads(dj.play_music("Prince", "artist", queue=True)),
                         {"error": "I've lined up every song of Prince's I could find."})
        self.assertEqual((self.radio.calls, self.plays()), ([], []))  # nothing else changed

    def test_vibe_without_auto_dj_is_an_error(self):
        dj = DJ(FakeRiff(), self.sp, sleep=lambda s: None)
        self.assertIn("error", json.loads(dj.play_music("chill", "vibe")))


class DropDislikedTests(AutoDJTestCase):
    """A dislike clears what Appy Radio has lined up, then tops up."""

    def setUp(self):
        super().setUp()
        self.ozzy = [track(40 + i, f"Ozzy {i}", "Ozzy Osbourne & Friends") for i in range(2)]
        self.pool = POOL + self.ozzy
        by_uri = {t.uri: t for t in self.pool + [SEED]}

        class Lib:
            def by_uri(self, uri):
                return by_uri.get(uri)
        self.auto._library = Lib()
        self.radio.remove = lambda uris: self.radio.calls.append(("remove", list(uris)))

    def line_up(self, upcoming):
        self.auto._active = True
        self.auto._queued = [SEED.uri] + [t.uri for t in upcoming]
        self.now(SEED)

    def test_artist_dislike_removes_lined_up_songs_and_tops_up(self):
        self.line_up(self.ozzy)
        self.picker.pool = [t for t in self.pool if "Ozzy" not in t.artist]  # the picker already excludes them
        self.auto.drop_disliked(None, "Ozzy Osbourne & Friends")
        self.assertEqual(self.radio.named("remove"), [("remove", [t.uri for t in self.ozzy])])
        added = self.radio.named("append")[0][1]
        self.assertEqual(len(added), 2)
        self.assertFalse(set(added) & {t.uri for t in self.ozzy})
        self.assertEqual(self.auto._queued, [SEED.uri] + added)

    def test_song_dislike_and_ampersand_match(self):
        self.line_up([POOL[0], self.ozzy[0]])
        self.auto.drop_disliked(("Ozzy 0", "Ozzy Osbourne and Friends"), None)
        self.assertEqual(self.radio.named("remove"), [("remove", [self.ozzy[0].uri])])
        self.assertEqual(len(self.radio.named("append")[0][1]), 1)

    def test_playing_song_is_left_to_the_skip(self):
        self.line_up([POOL[0], POOL[1]])
        self.auto.drop_disliked(None, SEED.artist)
        self.assertEqual(self.radio.named("remove"), [])

    def test_nothing_when_auto_dj_is_off_or_nothing_matches(self):
        self.line_up(self.ozzy)
        self.auto._active = False
        self.auto.drop_disliked(None, "Ozzy Osbourne & Friends")
        self.auto._active = True
        self.auto.drop_disliked(None, "Nobody")
        self.assertEqual(self.radio.calls, [])


class RateLimitTests(AutoDJTestCase):
    """Finding: Spotify rate-limited the playlist endpoints for ~15.8 h. The watcher leaves
    Appy Radio alone until the block ends, and says so once."""

    def limited(self, family="playlists", seconds=3600):
        return SpotifyRateLimited(self.clock.t + seconds, family, now=self.clock.t)

    def said(self) -> int:
        return self.log.getvalue().count("auto-DJ: Spotify's asked me to slow down")

    def test_watcher_does_not_call_a_blocked_family(self):
        self.auto.start(SEED, set(), "appy-id")
        self.sp.limits["playlists"] = self.limited()
        card = self.change_to(POOL[0])
        self.assertEqual(card, {"title": "Song 1", "artist": "Artist 1"})  # the card still moves on
        self.change_to(POOL[1])
        self.assertEqual(self.radio.named("append"), [])
        self.assertEqual(self.radio.named("trim"), [])
        self.assertEqual([u for u, _ in self.picker.played_calls], [POOL[0].uri, POOL[1].uri])
        self.assertTrue(self.auto.active)
        self.assertEqual(self.said(), 1)  # once, not per song
        del self.sp.limits["playlists"]  # the block is over: it catches up
        self.clock.t += 3600
        self.change_to(POOL[1])
        self.assertEqual(self.radio.named("append"), [("append", [POOL[2].uri, POOL[3].uri])])

    def test_a_block_hit_mid_top_up_holds_until_it_ends(self):
        # the first 429 lands on the watcher's own call (a client that doesn't say so first)
        self.auto.start(SEED, set(), "appy-id")
        block = self.limited()

        def refused(tracks):
            self.radio.calls.append(("append", [t.uri for t in tracks]))
            raise block
        self.radio.append = refused
        self.change_to(POOL[0])
        self.assertEqual(len(self.radio.named("append")), 1)
        self.clock.t += 1800
        self.change_to(POOL[1])
        self.assertEqual(len(self.radio.named("append")), 1)  # not tried again meanwhile
        self.assertEqual(self.radio.named("trim"), [])
        self.assertEqual(self.said(), 1)
        self.clock.t += 1800
        self.change_to(POOL[1])
        self.assertEqual(len(self.radio.named("append")), 2)

    def test_a_blocked_player_asks_nothing(self):
        self.auto.start(SEED, set(), "appy-id")
        self.sp.limits["player"] = self.limited("player")
        self.now(POOL[0])
        self.assertIsNone(self.auto.on_track_change())
        self.assertIsNone(self.auto.on_track_change())
        self.assertEqual(self.radio.named("append"), [])
        self.assertEqual(self.said(), 1)

    def test_a_dislike_while_blocked_says_so(self):
        self.auto._active = True
        self.auto._queued = [SEED.uri, POOL[0].uri]
        self.now(SEED)
        self.radio.remove = lambda uris: self.radio.calls.append(("remove", list(uris)))
        self.sp.limits["playlists"] = self.limited()
        note = self.auto.drop_disliked(None, "Artist 1")
        self.assertEqual(note, str(self.sp.limits["playlists"]))
        self.assertEqual(self.radio.named("remove"), [])
        self.assertIsNone(AutoDJ(self.picker, self.radio, AutoSpotify(), self.history)
                          .drop_disliked(None, "Artist 1"))  # off: nothing to say


if __name__ == "__main__":
    unittest.main()
