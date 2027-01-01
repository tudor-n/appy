"""The DJ tools (play_music, music_control), with fake Riff and Spotify."""
import json
import time
import unittest

from dj import DJ, Ducker
from riff import Riff, RiffError, RiffNotRunning, SpotifydPlayer
from spotify import SpotifyError
from spotify_auth import SpotifyAuthError
from sound_stream import StreamGone
from tests.fakes import capture_stdout


class FakeRiff:
    def __init__(self, running=True, status="Playing", volume=0.8, now=None):
        self.running = running
        self._status = status
        self._volume = volume
        self.now = now
        self._loop = "None"
        self.calls: list[tuple] = []

    def _require(self):
        if not self.running:
            raise RiffNotRunning()

    def is_running(self):
        return self.running

    def status(self):
        self._require()
        return self._status

    def is_playing(self):
        return self.running and self._status == "Playing"

    def _record(self, name, *args):
        self._require()
        self.calls.append((name, *args))

    def loaded(self):
        self._require()
        return {"uri": None, "position_s": 0.0, "length_s": 0.0, "playing": self.is_playing(), **(self.now or {})}

    def play(self):
        self._record("play")
        self._status = "Playing"

    def pause(self):
        self._record("pause")
        self._status = "Paused"

    def next(self):
        self._record("next")

    def previous(self):
        self._record("previous")

    def volume(self):
        self._require()
        return self._volume

    def set_volume(self, v):
        self._record("set_volume", v)
        self._volume = min(1.0, max(0.0, v))

    def shuffle(self, on):
        self._record("shuffle", on)

    def restart(self):
        self._record("restart")
        self._status = "Playing"

    def loop(self):
        self._require()
        return self._loop

    def set_loop(self, mode):
        self._record("set_loop", mode)
        self._loop = mode

    def now_playing(self):
        self._require()
        return self.now


class FakeSpotify:
    def __init__(self, devices=None, search=None, playlists=None, liked=None,
                 play_error=None, device_polls_until_found=1):
        self._devices = devices if devices is not None else [
            {"id": "appy-id", "name": "Appy", "is_active": True}]
        self._search = search or {}
        self._playlists = playlists or []
        self._liked = liked or []
        self.play_error = play_error
        self.calls: list[tuple] = []
        self.device_polls = 0
        self.device_polls_until_found = device_polls_until_found

    def search(self, query, kind, limit=5):
        self.calls.append(("search", query, kind))
        return self._search.get(kind, [])

    albums = ()

    def my_albums(self):  # not in `calls`: most plays look here first
        return [dict(a) for a in self.albums]

    def my_playlists(self):
        self.calls.append(("my_playlists",))
        return self._playlists

    def liked_tracks(self, limit=100):
        self.calls.append(("liked_tracks", limit))
        return self._liked[:limit]

    def user_id(self):
        return "tudor"

    def devices(self):
        self.device_polls += 1
        return self._devices if self.device_polls >= self.device_polls_until_found else []

    def play(self, device_id, context_uri=None, uris=None, offset_uri=None, **kw):
        self.calls.append(("play", device_id, context_uri, uris) +
                          ((offset_uri,) if offset_uri else ()))
        if self.play_error:
            err, self.play_error = self.play_error, None
            raise err

    def queue(self, uri, device_id):
        self.calls.append(("queue", uri, device_id))

    web_now = None  # what currently_playing returns
    album = ()  # what album_tracks returns

    def currently_playing(self, timeout=None, retry=True):
        self.calls.append(("currently_playing",))
        return self.web_now

    def album_tracks(self, album_uri):
        self.calls.append(("album_tracks", album_uri))
        return list(self.album)

    def shuffle(self, on, device_id):
        self.calls.append(("shuffle", on, device_id))


HELLO = {"name": "Hello", "uri": "spotify:track:hello", "artist": "Adele",
         "album_uri": "spotify:album:25"}


def assert_no_ids(test: unittest.TestCase, raw: str, ids=()) -> None:
    """A tool result (play_music, music_control, music_playlist) never carries a Spotify
    URI, the player's device ID or any of `ids` (e.g. the test's playlist IDs)."""
    test.assertNotIn("spotify:", raw)
    test.assertNotIn("appy-id", raw)
    for value in json.loads(raw).values():
        for i in ids:
            test.assertNotEqual(value, i)
            if isinstance(value, str):
                test.assertNotRegex(value, rf"\b{i}\b")


class DJTestCase(unittest.TestCase):
    def setUp(self):
        self.results: list[str] = []

    def dj(self, riff=None, spotify="default"):
        self.riff = riff or FakeRiff()
        self.spotify = FakeSpotify(search={"track": [HELLO]}) if spotify == "default" else spotify
        return DJ(self.riff, self.spotify, sleep=lambda s: None)

    def run_tool(self, fn, *args, **kwargs) -> dict:
        raw = fn(*args, **kwargs)
        self.results.append(raw)
        return json.loads(raw)

    def tearDown(self):
        for raw in self.results:  # tool results never carry Spotify URIs or IDs
            assert_no_ids(self, raw)

    def spotify_calls(self, name):
        return [c for c in self.spotify.calls if c[0] == name]


class PlayMusicTests(DJTestCase):
    def test_play_track_uses_riff_device_and_names_real_track(self):
        dj = self.dj(riff=FakeRiff(now={"title": "Hello", "artist": "Adele", "album": "25"}))
        result = self.run_tool(dj.play_music, "hello", "track")
        self.assertEqual(self.spotify_calls("play"), [("play", "appy-id", "spotify:album:25", None, "spotify:track:hello")])
        self.assertEqual(result["playing"], "Hello by Adele")
        self.assertFalse(result["queued"])
        self.assertEqual((result["title"], result["artist"]), ("Hello", "Adele"))

    def test_playing_by_name_turns_repeat_off_first_but_queueing_does_not(self):
        riff = FakeRiff(now={"title": "Hello", "artist": "Adele"})
        riff._loop = "Track"
        dj = self.dj(riff=riff)
        self.run_tool(dj.play_music, "hello", "track", True)
        self.assertEqual(riff.calls, [])
        self.run_tool(dj.play_music, "hello", "track")
        self.assertEqual(riff.calls, [("set_loop", "None")])
        self.assertEqual(riff._loop, "None")

    def test_track_without_album_plays_bare(self):
        sp = FakeSpotify(search={"track": [{"name": "Hello", "uri": "spotify:track:hello", "artist": "Adele"}]})
        self.run_tool(self.dj(spotify=sp).play_music, "hello", "track")
        self.assertEqual(self.spotify_calls("play"), [("play", "appy-id", None, ["spotify:track:hello"])])

    def test_pauses_riff_when_appy_starts_something(self):
        paused = []
        sp = FakeSpotify(search={"track": [HELLO]})
        dj = DJ(FakeRiff(), sp, sleep=lambda s: None, pause_others=lambda: paused.append(1))
        dj.play_music("hello", "track")
        dj.play_music("", "liked")
        self.assertEqual(paused, [1, 1])
        dj.play_music("hello", "track", queue=True)  # queueing doesn't take over
        self.assertEqual(paused, [1, 1])

    def test_no_results_is_an_error(self):
        dj = self.dj(spotify=FakeSpotify())
        result = self.run_tool(dj.play_music, "zzqx nonsense", "track")
        self.assertIn("zzqx nonsense", result["error"])
        self.assertEqual(self.spotify_calls("play"), [])

    def test_empty_query_is_an_error(self):
        result = self.run_tool(self.dj().play_music, "  ", "track")
        self.assertIn("error", result)

    def test_unknown_kind_is_an_error(self):
        result = self.run_tool(self.dj().play_music, "x", "podcast")
        self.assertIn("error", result)

    def test_artist_plays_its_context(self):
        sp = FakeSpotify(search={"artist": [{"name": "Radiohead", "uri": "spotify:artist:r"}]})
        result = self.run_tool(self.dj(spotify=sp).play_music, "radiohead", "artist")
        self.assertEqual(self.spotify_calls("play"), [("play", "appy-id", "spotify:artist:r", None)])
        self.assertEqual(result["playing"], "Radiohead")

    def test_artist_without_the_auto_dj_plays_their_context(self):
        # (a song of theirs plays inside Appy Radio; without it, the artist stays the artist)
        sp = FakeSpotify(search={"artist": [{"name": "Kenny Loggins", "uri": "spotify:artist:kenny"}],
                                 "track": [{"name": "Danger Zone", "uri": "spotify:track:danger",
                                            "artist": "Kenny Loggins", "artists": ["Kenny Loggins"],
                                            "album_uri": "spotify:album:topgun"}]})
        result = self.run_tool(self.dj(spotify=sp).play_music, "Kenny Loggins", "artist")
        self.assertEqual(self.spotify_calls("play"), [("play", "appy-id", "spotify:artist:kenny", None)])
        self.assertEqual(result["playing"], "Kenny Loggins")

    def test_playlist_prefers_own_playlists(self):
        sp = FakeSpotify(playlists=[{"name": "Gym Mix", "uri": "spotify:playlist:mine2"},
                                    {"name": "gym", "uri": "spotify:playlist:mine"}],
                         search={"playlist": [{"name": "Gym", "uri": "spotify:playlist:public"}]})
        result = self.run_tool(self.dj(spotify=sp).play_music, "Gym", "playlist")
        self.assertEqual(self.spotify_calls("play"), [("play", "appy-id", "spotify:playlist:mine", None)])
        self.assertEqual(self.spotify_calls("search"), [])
        self.assertEqual(result["playing"], "gym")

    def test_playlist_substring_match_before_search(self):
        sp = FakeSpotify(playlists=[{"name": "Late Night Coding", "uri": "spotify:playlist:c"}])
        self.run_tool(self.dj(spotify=sp).play_music, "coding", "playlist")
        self.assertEqual(self.spotify_calls("play"), [("play", "appy-id", "spotify:playlist:c", None)])

    def test_playlist_falls_back_to_search(self):
        sp = FakeSpotify(search={"playlist": [{"name": "Lofi Beats", "uri": "spotify:playlist:l"}]})
        result = self.run_tool(self.dj(spotify=sp).play_music, "lofi", "playlist")
        self.assertEqual(self.spotify_calls("play"), [("play", "appy-id", "spotify:playlist:l", None)])
        self.assertEqual(result["playing"], "Lofi Beats")

    def test_liked_plays_collection(self):
        result = self.run_tool(self.dj().play_music, "", "liked")
        self.assertEqual(self.spotify_calls("play"),
                         [("play", "appy-id", "spotify:user:tudor:collection", None)])
        self.assertEqual(result["playing"], "your liked songs")

    def test_liked_falls_back_to_newest_100_shuffled(self):
        liked = [f"spotify:track:{i}" for i in range(150)]
        sp = FakeSpotify(liked=liked, play_error=SpotifyError("Spotify couldn't find that."))
        result = self.run_tool(self.dj(spotify=sp).play_music, "", "liked")
        plays = self.spotify_calls("play")
        self.assertEqual(len(plays), 2)
        self.assertEqual(plays[1], ("play", "appy-id", None, liked[:100]))
        self.assertEqual(self.spotify_calls("shuffle"), [("shuffle", True, "appy-id")])
        self.assertEqual(result["playing"], "your liked songs")

    def test_queue_track(self):
        result = self.run_tool(self.dj().play_music, "hello", "track", queue=True)
        self.assertEqual(self.spotify_calls("queue"), [("queue", "spotify:track:hello", "appy-id")])
        self.assertEqual(self.spotify_calls("play"), [])
        self.assertTrue(result["queued"])
        self.assertEqual(result["playing"], "Hello by Adele")

    def test_queue_an_album_or_playlist_is_error(self):
        # (an artist or a vibe naming one queues one of their songs: test_taste_autodj)
        for kind in ("album", "playlist", "liked"):
            with self.subTest(kind=kind):
                result = self.run_tool(self.dj().play_music, "ok computer", kind, queue=True)
                self.assertEqual(result["error"], "I can only queue songs: a song, or one of an artist's.")
        self.assertEqual(self.spotify.calls, [])

    def test_waits_for_the_background_player_device(self):
        # spotifyd registers with Spotify a moment after Appy starts it
        sp = FakeSpotify(search={"track": [HELLO]}, device_polls_until_found=3)
        self.run_tool(self.dj(spotify=sp).play_music, "hello", "track")
        self.assertEqual(sp.device_polls, 3)
        self.assertEqual(self.spotify_calls("play"), [("play", "appy-id", "spotify:album:25", None, "spotify:track:hello")])

    def test_plays_on_appy_even_with_riff_closed(self):
        riff = FakeRiff(running=False)
        self.run_tool(self.dj(riff=riff).play_music, "hello", "track")
        self.assertEqual(riff.calls, [])
        self.assertEqual(self.spotify_calls("play"), [("play", "appy-id", "spotify:album:25", None, "spotify:track:hello")])

    def test_no_player_device_is_an_error(self):
        sp = FakeSpotify(devices=[{"id": "phone", "name": "Pixel", "is_active": False}],
                         search={"track": [HELLO]}, device_polls_until_found=1)
        for kwargs in ({"query": "hello", "kind": "track"}, {"query": "hello", "kind": "track", "queue": True},
                       {"kind": "liked"}):
            with self.subTest(**kwargs):
                result = self.run_tool(self.dj(spotify=sp).play_music, **kwargs)
                self.assertEqual(result["error"], "My music player isn't running.")
        self.assertEqual(self.spotify_calls("play") + self.spotify_calls("queue"), [])
        self.assertEqual(self.riff.calls, [])

    def test_device_name_must_match_exactly(self):
        sp = FakeSpotify(devices=[{"id": "x", "name": "Happy Speaker", "is_active": False}],
                         search={"track": [HELLO]})
        result = self.run_tool(self.dj(spotify=sp).play_music, "hello", "track")
        self.assertEqual(result["error"], "My music player isn't running.")

    def test_restarts_a_player_that_died(self):
        # spotifyd exited mid-session: start it again instead of saying "not set up"
        state = {"running": False, "starts": 0}

        def start():
            state["starts"] += 1
            state["running"] = True
            return True

        dj = DJ(FakeRiff(), FakeSpotify(search={"track": [HELLO]}), sleep=lambda s: None,
                player_running=lambda: state["running"], start_player=start)
        result = json.loads(dj.play_music("hello", "track"))
        self.assertEqual(state["starts"], 1)
        self.assertEqual(result["playing"], "Hello by Adele")

    def test_player_not_set_up_skips_the_wait(self):
        sp = FakeSpotify(devices=[], search={"track": [HELLO]})
        dj = DJ(FakeRiff(), sp, sleep=lambda s: self.fail("must not wait"),
                player_running=lambda: False, start_player=lambda: False)
        result = json.loads(dj.play_music("hello", "track"))
        self.assertEqual(result["error"], "My music player isn't set up.")
        self.assertEqual(sp.device_polls, 0)

    def test_spotify_errors_become_tool_errors(self):
        sp = FakeSpotify(search={"track": [HELLO]}, play_error=SpotifyError("Spotify needs Premium for that."))
        result = self.run_tool(self.dj(spotify=sp).play_music, "hello", "track")
        self.assertEqual(result["error"], "Spotify needs Premium for that.")

    def test_auth_errors_become_tool_errors(self):
        sp = FakeSpotify(search={"track": [HELLO]},
                         play_error=SpotifyAuthError("Spotify logged me out. Run appy spotify-login again."))
        result = self.run_tool(self.dj(spotify=sp).play_music, "hello", "track")
        self.assertIn("spotify-login", result["error"])

    def test_not_logged_in_play_errors_but_control_works(self):
        dj = self.dj(spotify=None)
        self.assertIn("spotify-login", self.run_tool(dj.play_music, "hello", "track")["error"])
        self.assertTrue(self.run_tool(dj.music_control, "pause")["ok"])
        self.assertEqual(self.riff.calls, [("pause",)])


BLACK = [{"uri": f"spotify:track:b{n}", "title": t, "artists": ["Metallica"]}
         for n, t in enumerate(["Enter Sandman", "Sad But True", "Holier Than Thou"], 1)]


def song(title, artist, uri):
    return {"name": title, "uri": f"spotify:track:{uri}", "artist": artist}


class QuerySpotify(FakeSpotify):
    """FakeSpotify whose track search answers by query, as Spotify did live."""

    def __init__(self, tracks, **kw):
        super().__init__(**kw)
        self.tracks = tracks

    def search(self, query, kind, limit=5):
        self.calls.append(("search", query, kind))
        return list(self.tracks.get(query, [])) if kind == "track" else []


class WrongSongTests(DJTestCase):
    """Seen live 2026-12-03: Appy took Spotify's top hit whatever it was."""

    def played(self):
        (call,) = self.spotify_calls("play")
        uris = call[3]  # ("play", device, context, uris[, offset]): no album, so uris
        return uris[0]

    def test_a_hit_with_the_asked_title_beats_a_top_hit_with_another(self):
        # "Hero by Skillet": Spotify's top hit was Rise by Skillet, Hero by Skillet second
        sp = QuerySpotify({"Hero by Skillet": [song("Rise", "Skillet", "rise"),
                                               song("Hero", "Skillet", "hero")]})
        result = self.run_tool(self.dj(spotify=sp).play_music, "Hero by Skillet", "track")
        self.assertEqual(self.played(), "spotify:track:hero")
        self.assertEqual(result["playing"], "Hero by Skillet")

    def test_by_is_searched_without_it_when_no_hit_has_the_title(self):
        sp = QuerySpotify({"Hero by Skillet": [song("Rise", "Skillet", "rise")],
                           "Hero Skillet": [song("Hero", "Skillet", "hero")]})
        self.run_tool(self.dj(spotify=sp).play_music, "Hero by Skillet", "track")
        self.assertEqual(self.played(), "spotify:track:hero")

    def test_a_title_by_its_own_words_is_not_split(self):
        sp = QuerySpotify({"Stand by Me": [song("Stand By Me", "Ben E. King", "stand")]})
        self.run_tool(self.dj(spotify=sp).play_music, "Stand by Me", "track")
        self.assertEqual(self.played(), "spotify:track:stand")
        self.assertEqual([c[1] for c in self.spotify_calls("search")], ["Stand by Me"])

    def test_a_bare_title_is_looked_for_by_the_artist_playing(self):
        # "play some more prince. i vote kiss" came as "Kiss": Kissing a Fool by Michael
        # Buble played; Prince's Kiss isn't in Spotify's top 10 for "Kiss"
        sp = QuerySpotify({"Kiss": [song("Kissing a Fool", "Michael Bubl\u00e9", "fool"),
                                    song("Kiss from a Rose", "Seal", "rose")],
                           "Kiss Prince": [song("Kiss", "Prince", "kiss")]},
                          )
        dj = self.dj(riff=FakeRiff(now={"title": "Play in the Sunshine", "artist": "Prince"}),
                     spotify=sp)
        result = self.run_tool(dj.play_music, "Kiss", "track")
        self.assertEqual(self.played(), "spotify:track:kiss")
        self.assertEqual(result["playing"], "Kiss by Prince")

    def test_the_top_hit_still_plays_when_nothing_matches_better(self):
        sp = QuerySpotify({"Kiss": [song("Kissing a Fool", "Michael Bubl\u00e9", "fool")],
                           "Kiss Prince": [song("Purple Rain", "Prince", "rain")]})
        dj = self.dj(riff=FakeRiff(now={"title": "Play in the Sunshine", "artist": "Prince"}),
                     spotify=sp)
        self.run_tool(dj.play_music, "Kiss", "track")
        self.assertEqual(self.played(), "spotify:track:fool")

    def test_a_sure_top_hit_needs_no_second_search(self):
        sp = QuerySpotify({"Kiss by Prince": [song("Kiss", "Prince", "kiss")]})
        dj = self.dj(riff=FakeRiff(now={"title": "Hero", "artist": "Skillet"}), spotify=sp)
        self.run_tool(dj.play_music, "Kiss by Prince", "track")
        self.assertEqual(len(self.spotify_calls("search")), 1)


class SavedAlbumTests(DJTestCase):
    """21 Dec 2026: "Iron Man 2" played Iron Man 3, a song by a band called Iron Man, and a vibe."""

    def play(self, query, kind, results=None, albums=(("Iron Man 2", "AC/DC"), ("Prince", "Prince"))):
        sp = QuerySpotify(results or {})
        sp.albums = [{"name": n, "artist": a, "uri": f"spotify:album:{i}"} for i, (n, a) in enumerate(albums)]
        sp.search = lambda q, k, limit=5: list((results or {}).get(q, []))
        raw = self.run_tool(self.dj(spotify=sp).play_music, query, kind)
        plays = [c for c in sp.calls if c[0] == "play"]
        return raw, plays[-1][2] if plays else None

    def test_his_own_album_comes_first(self):
        third = {"Iron Man 2 soundtrack": [{"name": "Iron Man 3", "artist": "Brian Tyler", "uri": "spotify:album:x"}]}
        for query in ("Iron Man 2 soundtrack", "iron man 2", "Iron Man 2 AC/DC", "iron man 2 by ac dc"):
            self.assertEqual(self.play(query, "album", third)[1], "spotify:album:0", query)

    def test_sent_as_a_song_or_a_vibe(self):
        band = {"Iron Man 2 by AC/DC": [song("Highway To Hell (Made Famous By AC/DC)", "Iron Man", "x")]}
        self.assertEqual(self.play("Iron Man 2 by AC/DC", "track", band)[1], "spotify:album:0")
        self.assertEqual(self.play("iron man 2 ac dc", "vibe")[1], "spotify:album:0")

    def test_a_song_of_that_name_stays_a_song_and_an_artist_isnt_an_album(self):
        found = {"Iron Man 2 AC/DC": [song("Iron Man 2", "AC/DC", "s")], "Prince": [song("Kiss", "Prince", "kiss")]}
        self.assertIsNone(self.play("Iron Man 2 AC/DC", "track", found)[1])
        self.assertIsNone(self.play("Prince", "track", found)[1])

    def test_another_number_isnt_it(self):
        other = {"Iron Man 3": [{"name": "Iron Man 3", "artist": "Brian Tyler", "uri": "spotify:album:x"}]}
        self.assertEqual(self.play("Iron Man 3", "album", other)[1], "spotify:album:x")


class AsRecordedTests(DJTestCase):
    played = WrongSongTests.played

    def played_for(self, query, *hits):
        self.run_tool(self.dj(spotify=QuerySpotify({query: list(hits)})).play_music, query, "track")
        return self.played()

    def test_not_a_live_one_unless_asked(self):
        live, studio = song("Hero - Live From Nashville", "Nickelback", "live"), song("Hero", "Nickelback", "studio")
        self.assertEqual(self.played_for("Hero Nickelback", live, studio), "spotify:track:studio")
        self.assertEqual(self.played_for("Hero live Nickelback", live, studio), "spotify:track:live")
        self.assertEqual(self.played_for("Hero Nickelback", live, song("Hero", "Skillet", "other")), "spotify:track:live")

    def test_a_title_with_the_word_in_it_is_no_version(self):
        self.assertEqual(self.played_for("Live Forever Oasis", song("Live Forever", "Oasis", "a"),
                                         song("Live Forever - Remastered", "Oasis", "b")), "spotify:track:a")


class SameAlbumTests(DJTestCase):
    # seen live: "something else from the same album" became a skip, which played
    # whatever was queued instead
    def dj_playing(self, album=BLACK, now=BLACK[0]):
        dj = self.dj(riff=FakeRiff(now={"title": now["title"], "artist": "Metallica"}))
        self.spotify.web_now = {"uri": now["uri"], "title": now["title"], "artist": "Metallica",
                                "album": "Metallica", "album_uri": "spotify:album:blk"}
        self.spotify.album = album
        return dj

    def test_plays_another_song_from_the_album_in_it(self):
        for _ in range(10):
            dj = self.dj_playing()
            result = self.run_tool(dj.play_music, kind="same_album")
            play = self.spotify_calls("play")[-1]
            self.assertEqual(play[:4], ("play", "appy-id", "spotify:album:blk", None))
            self.assertIn(play[4], {"spotify:track:b2", "spotify:track:b3"})
            self.assertNotEqual(result.get("title"), "Enter Sandman")
            self.assertEqual(result["context"], "Metallica")

    def test_nothing_playing_or_no_album_says_so(self):
        dj = self.dj()
        self.assertIn("error", self.run_tool(dj.play_music, kind="same_album"))
        dj = self.dj_playing()
        self.spotify.web_now = {**self.spotify.web_now, "album_uri": ""}
        self.assertIn("error", self.run_tool(dj.play_music, kind="same_album"))
        self.assertEqual(self.spotify_calls("play"), [])

    def test_spotify_showing_another_song_than_the_player_plays_nothing(self):
        # e.g. Riff plays one song while Spotify still shows Appy's paused old one (or a phone)
        dj = self.dj_playing()
        self.riff.now = {"title": "Karma Police", "artist": "Radiohead"}
        self.assertIn("error", self.run_tool(dj.play_music, kind="same_album"))
        self.assertEqual(self.spotify_calls("play"), [])

    def test_an_album_of_one_song_says_so(self):
        dj = self.dj_playing(album=BLACK[:1])
        self.assertIn("error", self.run_tool(dj.play_music, kind="same_album"))
        self.assertEqual(self.spotify_calls("play"), [])


class MusicControlTests(DJTestCase):
    def test_transport_actions(self):
        dj = self.dj()
        for action, call in (("pause", "pause"), ("resume", "play"), ("next", "next"),
                             ("previous", "previous")):
            with self.subTest(action=action):
                self.assertTrue(self.run_tool(dj.music_control, action)["ok"])
                self.assertEqual(self.riff.calls[-1], (call,))
        self.assertEqual(self.spotify.calls, [])  # transport never touches the Web API

    def test_now_playing_also_names_the_song_before(self):
        # for "what was playing?": the watcher tells the DJ each song a player moves to
        dj = self.dj(riff=FakeRiff(now={"title": "Sad But True", "artist": "Metallica"}))
        self.assertNotIn("before", self.run_tool(dj.music_control, "now_playing"))
        dj.saw_song({"title": "Enter Sandman", "artist": "Metallica"})
        dj.saw_song({"title": "Enter Sandman", "artist": "Metallica"})  # a repeat isn't a change
        dj.saw_song({"title": "Sad But True", "artist": "Metallica"})
        result = self.run_tool(dj.music_control, "now_playing")
        self.assertEqual(result["title"], "Sad But True")
        self.assertEqual(result["before"], "Enter Sandman by Metallica")

    def test_now_playing_before_is_never_the_song_playing(self):
        # the watcher hasn't seen the newest song yet: the last one it saw is the one before
        dj = self.dj(riff=FakeRiff(now={"title": "Sad But True", "artist": "Metallica"}))
        dj.saw_song({"title": "Enter Sandman", "artist": "Metallica"})
        self.assertEqual(self.run_tool(dj.music_control, "now_playing")["before"],
                         "Enter Sandman by Metallica")
        dj.saw_song({"title": "Sad But True", "artist": "Metallica"})
        self.assertEqual(self.run_tool(dj.music_control, "now_playing")["before"],
                         "Enter Sandman by Metallica")

    def test_now_playing_before_is_from_the_same_player(self):
        # the watcher sees every player: Riff's song isn't what played before on Appy's
        dj = self.dj(riff=FakeRiff(now={"title": "Sad But True", "artist": "Metallica"}))
        dj.saw_song({"title": "Enter Sandman", "artist": "Metallica"}, self.riff)
        dj.saw_song({"title": "Karma Police", "artist": "Radiohead"}, object())  # another player
        dj.saw_song({"title": "Sad But True", "artist": "Metallica"}, self.riff)
        self.assertEqual(self.run_tool(dj.music_control, "now_playing")["before"],
                         "Enter Sandman by Metallica")

    def test_skip_and_back_name_the_song_that_started(self):
        # seen live: "next" said nothing about the new song and the model made one up
        class Changing(FakeRiff):
            def next(self):
                super().next()
                self.now = {"title": "Sad But True", "artist": "Metallica", "album": "Metallica"}

            def previous(self):
                super().previous()
                self.now = {"title": "Enter Sandman", "artist": "Metallica", "album": "Metallica"}

        dj = self.dj(riff=Changing(now={"title": "Enter Sandman", "artist": "Metallica"}))
        result = self.run_tool(dj.music_control, "next")
        self.assertEqual((result["title"], result["artist"]), ("Sad But True", "Metallica"))
        result = self.run_tool(dj.music_control, "previous")
        self.assertEqual((result["title"], result["artist"]), ("Enter Sandman", "Metallica"))

    def test_a_skip_while_paused_plays_the_new_song(self):
        class Changing(FakeRiff):
            def next(self):
                super().next()
                self.now = {"title": "Lying from You", "artist": "Linkin Park"}
            previous = next

        for action in ("next", "previous"):
            riff = Changing(status="Paused", now={"title": "Riot", "artist": "Three Days Grace"})
            result = self.run_tool(self.dj(riff=riff).music_control, action)
            self.assertEqual((result["title"], result["state"]), ("Lying from You", "playing"))
            self.assertEqual(riff.calls, [("next",), ("play",)])
        riff = Changing(now={"title": "Riot", "artist": "Three Days Grace"})  # playing: just the skip
        self.run_tool(self.dj(riff=riff).music_control, "next")
        self.assertEqual(riff.calls, [("next",)])

    def test_a_skip_the_player_never_shows_is_an_error(self):
        # the old song still showing is never reported as the new one, nor as a skip that
        # worked (report 1: "you didn't skip it" -> Appy insisted it had, 7/10)
        dj = self.dj(riff=FakeRiff(now={"title": "Enter Sandman", "artist": "Metallica"}))
        result = self.run_tool(dj.music_control, "next")
        self.assertEqual(result, {"error": "The player is still on Enter Sandman by Metallica: "
                                           "the skip didn't go through."})

    def test_another_song_with_a_like_title_is_a_skip_that_worked(self):
        # (review) "Up" by Shania Twain is not "Uprising" by Muse, nor "Up" by someone else
        for after in ({"title": "Uprising", "artist": "Muse"}, {"title": "Up", "artist": "R.E.M."}):
            with self.subTest(after=after):
                own = FakeRiff(now={"title": "Up", "artist": "Shania Twain"})  # MPRIS stuck
                sp = FakeSpotify()
                sp.web_now = {**after, "album": "", "device": "Appy"}
                dj = DJ(own, sp, sleep=lambda s: None, own_player=own)
                result = self.run_tool(dj.music_control, "next")
                self.assertTrue(result["ok"])
                self.assertNotIn("error", result)

    class Restarting(FakeRiff):
        """A Spotify-style player a few seconds into a song: "previous" starts it over;
        right after that, another one goes back (`back_to` None: it's the first song)."""
        def __init__(self, back_to, **kw):
            super().__init__(**kw)
            self.back_to = back_to

        def previous(self):
            super().previous()
            if sum(c == ("previous",) for c in self.calls) > 1 and self.back_to:
                self.now = self.back_to

    def test_previous_that_only_restarted_the_song_is_sent_again(self):
        # (review) mid-song, one "previous" only restarts it: going back takes a second one
        riff = self.Restarting({"title": "Fuel", "artist": "Metallica"},
                               now={"title": "Enter Sandman", "artist": "Metallica"})
        result = self.run_tool(self.dj(riff=riff).music_control, "previous")
        self.assertEqual((result["ok"], result["title"], result["artist"]), (True, "Fuel", "Metallica"))
        self.assertEqual(riff.calls.count(("previous",)), 2)

    def test_previous_on_the_first_song_restarts_it(self):
        # nothing before it: both "previous" start it over, which is what happened
        riff = self.Restarting(None, now={"title": "Enter Sandman", "artist": "Metallica"})
        result = self.run_tool(self.dj(riff=riff).music_control, "previous")
        self.assertEqual(result, {"ok": True, "restarted": True, "title": "Enter Sandman",
                                  "artist": "Metallica", "state": "playing"})
        self.assertEqual(riff.calls.count(("previous",)), 2)

    def test_previous_is_not_sent_again_when_the_web_api_shows_it_went_back(self):
        # only spotifyd's MPRIS lagging: a second one would go back two songs
        own = FakeRiff(now={"title": "Enter Sandman", "artist": "Metallica"})
        sp = FakeSpotify()
        sp.web_now = {"title": "Fuel", "artist": "Metallica", "album": "", "device": "Appy"}
        dj = DJ(own, sp, sleep=lambda s: None, own_player=own)
        self.assertTrue(self.run_tool(dj.music_control, "previous")["ok"])
        self.assertEqual(own.calls.count(("previous",)), 1)

    def test_a_skip_appys_player_shows_only_on_the_web_api_is_not_an_error(self):
        # spotifyd's MPRIS can stay on the old song (see _song_now): the Web API moved on.
        # It lags too, so its song isn't named
        own = FakeRiff(now={"title": "Enter Sandman", "artist": "Metallica"})
        sp = FakeSpotify()
        sp.web_now = {"title": "Sad But True", "artist": "Metallica", "album": "", "device": "Appy"}
        dj = DJ(own, sp, sleep=lambda s: None, own_player=own)
        result = self.run_tool(dj.music_control, "next")
        self.assertTrue(result["ok"])
        self.assertNotIn("title", result)
        sp.web_now = {**sp.web_now, "title": "Enter Sandman"}  # both still on the old song
        self.assertIn("error", self.run_tool(dj.music_control, "next"))

    def test_a_skip_nothing_can_check_is_left_alone(self):
        # no song before or after (the player can't say): not a failure that can be told
        dj = self.dj(riff=FakeRiff(now=None))
        result = self.run_tool(dj.music_control, "next")
        self.assertTrue(result["ok"])
        self.assertNotIn("error", result)

    def test_pause_and_resume_report_the_state_they_set(self):
        # MPRIS reports the new state a moment later (seen live: "playing" right after a pause)
        class Laggy(FakeRiff):
            def pause(self):
                self._record("pause")  # status stays "Playing" for now

        dj = self.dj(riff=Laggy(status="Playing"))
        self.assertEqual(self.run_tool(dj.music_control, "pause")["state"], "paused")
        self.assertEqual(self.run_tool(dj.music_control, "resume")["state"], "playing")

    def test_control_without_riff_is_friendly_and_does_not_launch(self):
        dj = self.dj(riff=FakeRiff(running=False))
        for action in ("pause", "next", "now_playing", "volume_up"):
            with self.subTest(action=action):
                self.assertEqual(self.run_tool(dj.music_control, action)["error"], "Riff isn't open.")

    def test_volume_steps_and_set_volume_percent(self):
        dj = self.dj(riff=FakeRiff(volume=0.5))
        self.run_tool(dj.music_control, "volume_up")
        self.assertAlmostEqual(self.riff._volume, 0.65)
        self.run_tool(dj.music_control, "volume_down")
        self.run_tool(dj.music_control, "volume_down")
        self.assertAlmostEqual(self.riff._volume, 0.35)
        self.run_tool(dj.music_control, "set_volume", 40)
        self.assertAlmostEqual(self.riff._volume, 0.40)

    def test_set_volume_needs_a_value(self):
        self.assertIn("error", self.run_tool(self.dj().music_control, "set_volume"))

    def test_volume_hook_takes_over_when_it_handles(self):
        dj = self.dj(riff=FakeRiff(volume=0.5))
        seen = []
        dj.set_volume_hook(lambda v: seen.append(v) or True)
        self.run_tool(dj.music_control, "set_volume", 70)
        self.assertEqual(seen, [0.7])
        self.assertEqual(self.riff.calls, [])

    def test_shuffle(self):
        dj = self.dj()
        self.run_tool(dj.music_control, "shuffle_on")
        self.run_tool(dj.music_control, "shuffle_off")
        self.assertEqual(self.riff.calls, [("shuffle", True), ("shuffle", False)])

    def test_now_playing(self):
        dj = self.dj(riff=FakeRiff(now={"title": "Karma Police", "artist": "Radiohead",
                                        "album": "OK Computer"}))
        self.assertEqual(self.run_tool(dj.music_control, "now_playing"),
                         {"title": "Karma Police", "artist": "Radiohead",
                          "album": "OK Computer", "state": "playing", "repeat": "off"})

    def test_repeat_actions_map_to_loopstatus(self):
        dj = self.dj()
        for action, mode, repeat in (("repeat_song", "Track", "song"),
                                     ("repeat_all", "Playlist", "all"),
                                     ("repeat_off", "None", "off")):
            with self.subTest(action=action):
                result = self.run_tool(dj.music_control, action)
                self.assertEqual(self.riff.calls[-1], ("set_loop", mode))
                self.assertEqual(result, {"ok": True, "state": "playing", "repeat": repeat})

    def test_now_playing_reports_repeat(self):
        now = {"title": "Karma Police", "artist": "Radiohead", "album": "OK Computer"}
        dj = self.dj(riff=FakeRiff(now=now))
        for mode, repeat in (("Track", "song"), ("Playlist", "all"), ("None", "off")):
            with self.subTest(mode=mode):
                self.riff._loop = mode
                self.assertEqual(self.run_tool(dj.music_control, "now_playing")["repeat"], repeat)

    def test_now_playing_survives_a_player_without_loopstatus(self):
        class NoLoop(FakeRiff):
            def loop(self):
                raise RiffError("no LoopStatus")

        now = {"title": "Karma Police", "artist": "Radiohead", "album": "OK Computer"}
        dj = self.dj(riff=NoLoop(now=now))
        result = self.run_tool(dj.music_control, "now_playing")
        self.assertEqual((result["title"], result["repeat"]), ("Karma Police", "off"))

    def test_play_still_happens_when_turning_repeat_off_fails(self):
        class NoLoop(FakeRiff):
            def set_loop(self, mode):
                raise RiffError("no LoopStatus")

        riff = NoLoop(now={"title": "Hello", "artist": "Adele"})
        result = self.run_tool(self.dj(riff=riff).play_music, "hello", "track")
        self.assertEqual(result["title"], "Hello")
        self.assertEqual(len(self.spotify_calls("play")), 1)

    def test_repeating_song(self):
        dj = self.dj()
        self.assertFalse(dj.repeating_song())
        self.riff._loop = "Track"
        self.assertTrue(dj.repeating_song())
        self.riff.running = False
        self.assertFalse(dj.repeating_song())

    def test_card_marks_repeat_only_for_a_repeated_song(self):
        dj = self.dj()
        card = lambda repeat: dj.music_card("music_control", json.dumps(  # noqa: E731
            {"title": "A", "artist": "B", "state": "playing", "repeat": repeat}))
        self.assertTrue(card("song")["repeat"])
        self.assertFalse(card("all")["repeat"])
        self.assertFalse(card("off")["repeat"])

    def test_now_playing_nothing(self):
        result = self.run_tool(self.dj(riff=FakeRiff(status="Stopped")).music_control, "now_playing")
        self.assertEqual(result["error"], "Nothing's playing in Riff.")

    def test_now_playing_nothing_on_appys_player_does_not_blame_riff(self):
        # seen live 4x in one session: "Nothing's playing in Riff." with spotifyd the player
        own = FakeRiff(status="Stopped")
        dj = DJ(own, FakeSpotify(), sleep=lambda s: None, own_player=own)
        result = self.run_tool(dj.music_control, "now_playing")
        self.assertEqual(result, {"error": "Nothing's playing on my player."})

    def test_unknown_action(self):
        self.assertIn("error", self.run_tool(self.dj().music_control, "rewind"))


class RiffStateTests(DJTestCase):
    def test_riff_state(self):
        self.assertEqual(self.dj(riff=FakeRiff(running=False)).riff_state(), "closed")
        self.assertEqual(self.dj(riff=FakeRiff(status="Paused")).riff_state(), "paused")
        self.assertEqual(self.dj(riff=FakeRiff(status="Playing")).riff_state(), "playing")


class FailedPlayTests(DJTestCase):
    """A play that failed is an `error`, never a `playing` with a note beside it."""

    class NotAVibe:
        """An auto-DJ that finds no vibe words, so the words are taken for a name."""
        ready = True

        def keyword_vibes(self, words):
            return set()

    def rerouted(self, played: str) -> dict:
        dj = DJ(FakeRiff(), FakeSpotify(), sleep=lambda s: None, auto_dj=self.NotAVibe())
        dj._library_named = lambda q: ("artist", ("Plini", "spotify:artist:p", None, "Plini"))
        dj._play_found = lambda *a, **k: played
        return self.run_tool(dj.play_music, "plenty", "vibe")

    def test_a_vibe_taken_for_a_name_that_failed_says_nothing_was_played(self):
        failed = json.dumps({"error": "Spotify hasn't confirmed Atlas by Plini started: "
                                      "my player showed another song instead."})
        self.assertEqual(self.rerouted(failed), json.loads(failed))

    def test_a_vibe_taken_for_a_name_that_played_says_so(self):
        result = self.rerouted(json.dumps({"playing": "Plini", "queued": False}))
        self.assertEqual(result["note"], "plenty isn't a vibe: it's Plini, from your music, so I played that.")


class PlayResultTests(DJTestCase):
    def test_stale_track_is_not_reported_for_a_playlist(self):
        # Seen live: the J-pop playlist reported the previous song (No One Like You)
        sp = FakeSpotify(search={"playlist": [{"name": "Japanese TikTok Songs", "uri": "spotify:playlist:j"}]})
        riff = FakeRiff(now={"title": "No One Like You", "artist": "Scorpions", "album": "x"})
        result = self.run_tool(self.dj(riff=riff, spotify=sp).play_music, "J-pop", "playlist")
        self.assertEqual(result["playing"], "Japanese TikTok Songs")
        self.assertEqual(result["context"], "Japanese TikTok Songs")
        self.assertNotIn("title", result)

    def test_stale_track_on_appys_player_after_riff_was_playing(self):
        # Riff played R; Appy's player still shows its old song S1 for a moment after the
        # play request. S1 differs from R but is not the new song.
        riff = FakeRiff(now={"title": "R", "artist": "Riff song", "album": ""})
        appy = FakeRiff(now={"title": "S1", "artist": "Old", "album": ""}, status="Paused")
        sp = FakeSpotify(search={"playlist": [{"name": "Gym", "uri": "spotify:playlist:g"}]})
        dj = DJ(riff, sp, sleep=lambda s: None, own_player=appy)
        result = json.loads(dj.play_music("gym", "playlist"))
        self.assertNotIn("title", result)
        self.assertEqual(result["context"], "Gym")

    def test_new_track_and_context_are_reported(self):
        class Switching(FakeRiff):
            def now_playing(self):
                self.reads = getattr(self, "reads", 0) + 1
                return {"title": "Old", "artist": "A", "album": ""} if self.reads == 1 else \
                    {"title": "Ichiban", "artist": "B", "album": ""}

        sp = FakeSpotify(search={"playlist": [{"name": "Japanese TikTok Songs", "uri": "spotify:playlist:j"}]})
        result = self.run_tool(self.dj(riff=Switching(), spotify=sp).play_music, "J-pop", "playlist")
        self.assertEqual((result["title"], result["artist"], result["context"]),
                         ("Ichiban", "B", "Japanese TikTok Songs"))

    def test_a_song_is_never_paired_with_another_songs_title(self):
        # the player moved off the old song, but to another stale one, not the hit
        class Switching(FakeRiff):
            def now_playing(self):
                self.reads = getattr(self, "reads", 0) + 1
                return {"title": "Old", "artist": "A", "album": ""} if self.reads == 1 else \
                    {"title": "new year old me", "artist": "risy", "album": ""}

        dj = self.dj(riff=Switching())
        raw = dj.play_music("hello", "track")
        result = json.loads(raw)
        self.assertEqual((result["playing"], result["title"], result["artist"]),
                         ("Hello by Adele", "Hello", "Adele"))
        self.assertEqual(dj.music_card("play_music", raw)["title"], "Hello")

    class Reconnected(FakeRiff):
        """spotifyd's MPRIS as seen live after its Spotify connection came back: gone at
        first, then still on the last song it played before."""
        def now_playing(self):
            self.reads = getattr(self, "reads", 0) + 1
            return None if self.reads == 1 else {"title": "Just To Keep You Satisfied",
                                                  "artist": "Marvin Gaye", "album": ""}

    def test_an_artist_play_never_names_another_artists_song(self):
        # Seen live: "Masayoshi Takanaka" was reported as Marvin Gaye's song (his did play)
        sp = FakeSpotify(search={"artist": [{"name": "Masayoshi Takanaka", "uri": "spotify:artist:mt"}]})
        dj = DJ(FakeRiff(), sp, sleep=lambda s: None, own_player=self.Reconnected())
        result = self.run_tool(dj.play_music, "Masayoshi Takanaka", "artist")
        self.assertEqual(result["playing"], "Masayoshi Takanaka")
        self.assertNotIn("title", result)

    TAKANAKA = {"uri": "spotify:track:tr", "title": "トーキョーレギー", "artist": "Masayoshi Takanaka",
                "album": "", "device": "Appy", "is_playing": True}
    MARVIN = {"uri": "spotify:track:mg", "title": "Just To Keep You Satisfied", "artist": "Marvin Gaye",
              "album": "", "device": "Appy", "is_playing": True}

    def city_pop(self, before, after, own=None):
        """A playlist play on Appy's player: the Web API shows `before` until the play,
        then `after`."""
        class Switching(FakeSpotify):
            def currently_playing(self, timeout=None, retry=True):
                return dict(after if any(c[0] == "play" for c in self.calls) else before or {}) or None
        sp = Switching(search={"playlist": [{"name": "City Pop", "uri": "spotify:playlist:cp"}]})
        dj = DJ(FakeRiff(), sp, sleep=lambda s: None, own_player=own or self.Reconnected())
        return self.run_tool(dj.play_music, "city pop", "playlist")

    def test_appys_player_song_comes_from_the_web_api_over_stale_mpris(self):
        for before in (self.MARVIN, None):
            with self.subTest(before=before):
                result = self.city_pop(before, self.TAKANAKA)
                self.assertEqual((result["title"], result["artist"]), ("トーキョーレギー", "Masayoshi Takanaka"))

    def test_the_web_apis_song_must_be_new_playing_and_on_appy(self):
        # (review) the Web API lags too: what it showed before the play isn't the new song
        stale_mpris = FakeRiff(now=None)
        for after in ({**self.TAKANAKA, "device": "Tudor's Phone"},  # another device's song
                      {**self.TAKANAKA, "is_playing": False},  # paused there: not started
                      self.MARVIN):  # still the song from before the play
            with self.subTest(after=after):
                self.assertNotIn("title", self.city_pop(self.MARVIN, after, own=stale_mpris))
        old = FakeRiff(now={"title": "Old", "artist": "A", "album": ""})
        self.assertNotIn("title", self.city_pop(None, {**self.TAKANAKA, "title": "Old", "artist": "A"}, own=old))

    def test_liked_and_album_have_a_context_but_tracks_dont(self):
        sp = FakeSpotify(search={"track": [HELLO], "album": [{"name": "25", "uri": "spotify:album:25",
                                                               "artist": "Adele"}]})
        dj = self.dj(spotify=sp)
        self.assertEqual(self.run_tool(dj.play_music, "", "liked")["context"], "Liked Songs")
        self.assertEqual(self.run_tool(dj.play_music, "25", "album")["context"], "25")
        self.assertNotIn("context", self.run_tool(dj.play_music, "hello", "track"))


class MusicCardTests(DJTestCase):
    def test_card_shows_the_playlist(self):
        dj = self.dj()
        card = dj.music_card("play_music", json.dumps(
            {"playing": "Gym", "queued": False, "title": "Pain", "artist": "Three Days Grace",
             "context": "Gym"}))
        self.assertEqual(card, {"widget": "music", "title": "Pain", "artist": "Three Days Grace",
                                "state": "playing", "context": "Gym", "repeat": False})

    def test_card_with_only_the_playlist_known(self):
        card = self.dj().music_card("play_music", json.dumps(
            {"playing": "Japanese TikTok Songs", "queued": False, "context": "Japanese TikTok Songs"}))
        self.assertEqual(card, {"widget": "music", "title": "Japanese TikTok Songs", "artist": "",
                                "state": "playing", "context": None, "repeat": False})

    def test_music_card_for_play_and_now_playing_only(self):
        dj = self.dj(riff=FakeRiff(now={"title": "Hello", "artist": "Adele", "album": "25"}))
        played = dj.play_music("hello", "track")
        self.assertEqual(dj.music_card("play_music", played),
                         {"widget": "music", "title": "Hello", "artist": "Adele", "state": "playing",
                          "context": None, "repeat": False})
        now = dj.music_card("music_control", dj.music_control("now_playing"))
        self.assertEqual(now["title"], "Hello")
        self.assertIsNone(dj.music_card("music_control", dj.music_control("pause")))
        self.assertIsNone(dj.music_card("play_music", dj.play_music("hello", "track", queue=True)))
        self.assertIsNone(dj.music_card("play_music", json.dumps({"error": "x"})))
        self.assertIsNone(dj.music_card("get_weather", played))

    def test_paused_now_playing_card(self):
        dj = self.dj(riff=FakeRiff(status="Paused", now={"title": "A", "artist": "B", "album": ""}))
        self.assertEqual(dj.music_card("music_control", dj.music_control("now_playing"))["state"], "paused")


class FakeTimer:
    """threading.Timer stand-in: fire() runs it by hand."""
    made: list["FakeTimer"] = []

    def __init__(self, delay, fn):
        self.delay, self.fn, self.started, self.cancelled = delay, fn, False, False
        FakeTimer.made.append(self)

    def start(self):
        self.started = True

    def cancel(self):
        self.cancelled = True

    def fire(self):
        if self.started and not self.cancelled:
            self.fn()


def at_once(step):
    """The ducker's fades, without the waiting."""
    while step():
        pass


class DuckerTests(unittest.TestCase):
    def setUp(self):
        self.printed = capture_stdout(self)  # "[music] ducking failed: ..." and the like
        FakeTimer.made = []
        self.riff = FakeRiff(volume=0.8)
        self.ducker = Ducker(self.riff, timer=FakeTimer, run=lambda fn: fn(), fader=at_once)
        self.step = None

    def by_hand(self, step):
        """A fader that waits: self.step() is its next step."""
        self.step = step

    def volumes(self) -> list:
        """Every volume the player was given."""
        return [call[1] for call in self.riff.calls if call[0] == "set_volume"]

    def fire_last(self):
        FakeTimer.made[-1].fire()

    def test_music_nearly_silent_while_tudor_talks(self):
        # Over music the laptop mic needs quiet; Appy's own replies only need it softer
        self.ducker.hold("user")
        self.assertAlmostEqual(self.riff._volume, 0.05)
        self.ducker.hold("appy")
        self.ducker.release("user")  # Appy started answering: back to the gentle level
        self.assertAlmostEqual(self.riff._volume, 0.6)
        self.ducker.release("appy")
        self.fire_last()
        self.assertAlmostEqual(self.riff._volume, 0.8)

    def test_still_heard_while_he_talks_when_the_mic_does_not_hear_it(self):
        # The ReSpeaker takes the music out of what it hears: no need for silence, and Appy's own
        # voice (which the open ear takes for Tudor at first) doesn't push it down further
        clean = [True]
        ducker = Ducker(self.riff, timer=FakeTimer, run=lambda fn: fn(), fader=at_once,
                        mic_is_clean=lambda: clean[0])
        ducker.hold("user")
        self.assertAlmostEqual(self.riff._volume, 0.6)
        ducker.hold("appy")
        ducker.release("user")
        self.assertAlmostEqual(self.riff._volume, 0.6)
        self.assertGreater(min(self.volumes()), 0.6 - 1e-9)
        clean[0] = False
        ducker.hold("user")
        self.assertAlmostEqual(self.riff._volume, 0.05)

    def test_ducks_by_a_fixed_step_on_the_log_volume_scale(self):
        # Riff and spotifyd map volume logarithmically (~60 dB range): a quarter of the
        # volume is ~45 dB down, i.e. silent (seen live). A 0.2 step is ~12 dB down. Quiet
        # music only goes to half of it: a step would leave silence.
        for saved, ducked in ((0.9, 0.7), (0.5, 0.3), (0.2, 0.1)):
            with self.subTest(saved=saved):
                riff = FakeRiff(volume=saved)
                Ducker(riff, timer=FakeTimer, run=lambda fn: fn(), fader=at_once).hold("appy")
                self.assertAlmostEqual(riff._volume, ducked)

    def test_ducks_and_restores_after_both_release(self):
        self.ducker.hold("user")
        self.assertAlmostEqual(self.riff._volume, 0.05)
        self.ducker.hold("appy")
        self.ducker.release("appy")
        self.assertEqual(FakeTimer.made, [])  # Tudor's turn is still open
        self.assertAlmostEqual(self.riff._volume, 0.05)
        self.ducker.release("user")
        self.assertEqual(FakeTimer.made[-1].delay, 0.5)
        self.fire_last()
        self.assertAlmostEqual(self.riff._volume, 0.8)

    def test_no_duck_when_not_playing(self):
        self.riff._status = "Paused"
        self.ducker.hold("appy")
        self.ducker.release("appy")
        self.assertEqual(self.riff.calls, [])

    def test_new_hold_cancels_pending_restore(self):
        self.ducker.hold("appy")
        self.ducker.release("appy")
        pending = FakeTimer.made[-1]
        self.ducker.hold("appy")
        self.assertTrue(pending.cancelled)
        pending.fire()
        self.assertAlmostEqual(self.riff._volume, 0.6)

    def test_manual_change_while_ducked_is_kept(self):
        self.ducker.hold("appy")
        self.riff._volume = 0.35  # Tudor drags Riff's slider
        self.ducker.release("appy")
        self.fire_last()
        self.assertAlmostEqual(self.riff._volume, 0.35)

    def test_volume_command_while_ducked_updates_saved(self):
        self.ducker.hold("appy")
        self.assertTrue(self.ducker.on_volume_change(0.6))
        self.assertAlmostEqual(self.riff._volume, 0.4)
        self.ducker.release("appy")
        self.fire_last()
        self.assertAlmostEqual(self.riff._volume, 0.6)

    def test_volume_command_when_not_ducked_is_not_handled(self):
        self.assertFalse(self.ducker.on_volume_change(0.6))
        self.assertEqual(self.riff.calls, [])

    def test_restore_now(self):
        self.ducker.hold("user")
        self.ducker.hold("appy")
        self.ducker.restore_now()
        self.assertAlmostEqual(self.riff._volume, 0.8)
        self.ducker.hold("appy")  # and it ducks again afterwards
        self.assertAlmostEqual(self.riff._volume, 0.6)

    def test_release_without_hold_is_harmless(self):
        self.ducker.release("user")
        self.assertEqual(FakeTimer.made, [])

    def test_volume_up_while_ducked_steps_from_the_real_level(self):
        dj = DJ(self.riff, None, sleep=lambda s: None)
        dj.set_volume_hook(self.ducker.on_volume_change, self.ducker.saved_volume)
        self.ducker.hold("user")  # Tudor says "turn it up" over the music
        self.assertTrue(json.loads(dj.music_control("volume_up"))["ok"])
        self.assertAlmostEqual(self.riff._volume, 0.2)  # 0.95, still nearly silent
        self.ducker.release("user")
        self.fire_last()
        self.assertAlmostEqual(self.riff._volume, 0.95)

    def test_saved_volume_only_while_ducked(self):
        self.assertIsNone(self.ducker.saved_volume())
        self.ducker.hold("appy")
        self.assertAlmostEqual(self.ducker.saved_volume(), 0.8)

    def test_unexpected_errors_never_escape(self):
        class Exploding(FakeRiff):
            def volume(self):
                raise RuntimeError("bus exploded")

        ducker = Ducker(Exploding(), timer=FakeTimer, run=lambda fn: fn(), fader=at_once)
        ducker.hold("user")  # must not raise on the mic thread
        ducker.release("user")
        ducker.restore_now()
        self.assertFalse(ducker.on_volume_change(0.5))

    def test_hold_and_release_run_on_the_worker(self):
        queued = []
        ducker = Ducker(self.riff, timer=FakeTimer, run=queued.append, fader=at_once)
        ducker.hold("appy")  # returns at once: no D-Bus on the caller's thread
        self.assertEqual(self.riff.calls, [])
        for fn in queued:
            fn()
        self.assertAlmostEqual(self.riff._volume, 0.6)

    def test_default_worker_processes_in_order(self):
        ducker = Ducker(self.riff, timer=FakeTimer, fader=at_once)
        ducker.hold("appy")
        ducker.flush()
        self.assertAlmostEqual(self.riff._volume, 0.6)

    def test_follows_the_player_that_takes_over(self):
        from riff import ActivePlayer

        riff, appy = FakeRiff(volume=0.8), FakeRiff(status="Paused", volume=0.6)
        ducker = Ducker(ActivePlayer([appy, riff]), timer=FakeTimer, run=lambda fn: fn(), fader=at_once)
        ducker.hold("user")  # Tudor: "play Karma Police" over Riff
        self.assertAlmostEqual(riff._volume, 0.05)
        riff._status, appy._status = "Paused", "Playing"  # Spotify moved playback to Appy
        ducker.hold("appy")  # Appy answers over his own player
        ducker.release("user")  # (main releases Tudor's hold as Appy starts talking)
        self.assertAlmostEqual(riff._volume, 0.8)  # Riff is back where it was
        self.assertAlmostEqual(appy._volume, 0.4)
        ducker.release("appy")
        ducker.release("user")
        self.fire_last()
        self.assertAlmostEqual(appy._volume, 0.6)
        self.assertAlmostEqual(riff._volume, 0.8)

    def test_failed_restore_keeps_the_volume_and_retries(self):
        # A D-Bus hiccup during the restore must not make the ducked level the new normal
        from riff import RiffError

        class Flaky(FakeRiff):
            fail = False

            def set_volume(self, v):
                if v > 0.6 and self.fail:
                    self.fail = False
                    raise RiffError("Riff didn't answer.")
                super().set_volume(v)

        riff = Flaky(volume=0.8)
        ducker = Ducker(riff, timer=FakeTimer, run=lambda fn: fn(), fader=at_once)
        ducker.hold("appy")
        riff.fail = True
        ducker.release("appy")
        FakeTimer.made[-1].fire()  # fails
        self.assertAlmostEqual(riff._volume, 0.6)
        self.assertAlmostEqual(ducker.saved_volume(), 0.8)
        FakeTimer.made[-1].fire()  # the retry
        self.assertAlmostEqual(riff._volume, 0.8)

    def test_nothing_ducks_after_shutdown(self):
        # Ctrl+C mid-reply: queued sentences may still report "playing" after the restore
        self.ducker.hold("appy")
        self.ducker.close()
        self.assertAlmostEqual(self.riff._volume, 0.8)
        self.ducker.hold("appy")
        self.assertAlmostEqual(self.riff._volume, 0.8)

    def test_ducks_every_player_that_is_playing(self):
        from riff import ActivePlayer

        riff, appy = FakeRiff(volume=0.8), FakeRiff(volume=0.6)
        ducker = Ducker(ActivePlayer([appy, riff]), timer=FakeTimer, run=lambda fn: fn(), fader=at_once)
        ducker.hold("appy")
        self.assertAlmostEqual(appy._volume, 0.4)
        self.assertAlmostEqual(riff._volume, 0.6)
        ducker.release("appy")
        self.fire_last()
        self.assertAlmostEqual(appy._volume, 0.6)
        self.assertAlmostEqual(riff._volume, 0.8)

    def test_volume_command_goes_to_the_player_now_playing(self):
        # Mid-turn takeover: Riff was ducked, then Appy's player started
        from riff import ActivePlayer

        riff, appy = FakeRiff(volume=0.8), FakeRiff(status="Paused", volume=0.6)
        active = ActivePlayer([appy, riff])
        ducker = Ducker(active, timer=FakeTimer, run=lambda fn: fn(), fader=at_once)
        ducker.hold("appy")
        riff._status, appy._status = "Paused", "Playing"
        ducker.hold("appy")  # Appy talks on over his own player
        self.assertAlmostEqual(ducker.saved_volume(), 0.6)
        self.assertTrue(ducker.on_volume_change(0.9))
        self.assertAlmostEqual(appy._volume, 0.7)
        self.assertAlmostEqual(riff._volume, 0.8)  # untouched, back where it was

    def test_crash_while_ducked_is_undone_at_the_next_start(self):
        import tempfile
        from pathlib import Path

        state = Path(tempfile.mkdtemp()) / "ducked.json"
        riff = FakeRiff(volume=0.8)
        Ducker(riff, timer=FakeTimer, run=lambda fn: fn(), fader=at_once, state_file=state).hold("user")
        self.assertAlmostEqual(riff._volume, 0.05)
        self.assertTrue(state.exists())  # ...and Appy dies here
        riff._status = "Paused"
        Ducker(riff, timer=FakeTimer, run=lambda fn: fn(), fader=at_once, state_file=state).recover()
        self.assertAlmostEqual(riff._volume, 0.8)
        self.assertFalse(state.exists())

    def test_normal_restore_clears_the_state_file(self):
        import tempfile
        from pathlib import Path

        state = Path(tempfile.mkdtemp()) / "ducked.json"
        ducker = Ducker(self.riff, timer=FakeTimer, run=lambda fn: fn(), fader=at_once, state_file=state)
        ducker.hold("appy")
        ducker.release("appy")
        self.fire_last()
        self.assertFalse(state.exists())

    def test_riff_errors_are_swallowed(self):
        self.ducker.hold("appy")
        self.riff.running = False  # Riff quit while ducked
        self.ducker.release("appy")
        self.fire_last()
        self.ducker.restore_now()
        self.ducker.hold("user")
        self.assertFalse(self.ducker.on_volume_change(0.3))

    def assert_ramp(self, volumes, start, end, biggest):
        self.assertAlmostEqual(volumes[-1], end)
        moves = [b - a for a, b in zip([start, *volumes], volumes)]
        self.assertTrue(all(move * (end - start) > 0 for move in moves), moves)
        self.assertLess(max(map(abs, moves)), biggest)

    def test_it_goes_down_and_comes_back_on_a_ramp(self):
        self.ducker.hold("appy")
        down = self.volumes()
        self.assert_ramp(down, 0.8, 0.6, 0.03)
        self.ducker.release("appy")
        self.assertEqual(self.volumes(), down)  # not before the pause is over
        self.fire_last()
        up = self.volumes()[len(down):]
        self.assert_ramp(up, 0.6, 0.8, 0.01)
        self.assertGreater(len(up), 2 * len(down))  # slower than it went down

    def test_talking_again_while_it_comes_back(self):
        # the level halfway up must not become the one it goes back to
        ducker = Ducker(self.riff, timer=FakeTimer, run=lambda fn: fn(), fader=self.by_hand)
        ducker.hold("appy")
        at_once(self.step)
        ducker.release("appy")
        self.fire_last()
        for _ in range(5):
            self.step()
        halfway = self.riff._volume
        self.assertTrue(0.6 < halfway < 0.8)
        self.assertAlmostEqual(ducker.saved_volume(), 0.8)
        before = len(self.volumes())
        ducker.hold("appy")
        at_once(self.step)
        self.assert_ramp(self.volumes()[before:], halfway, 0.6, 0.03)
        ducker.release("appy")
        self.fire_last()
        at_once(self.step)
        self.assertAlmostEqual(self.riff._volume, 0.8)
        self.assertIsNone(ducker.saved_volume())

    def test_a_volume_command_on_the_way_back_up(self):
        ducker = Ducker(self.riff, timer=FakeTimer, run=lambda fn: fn(), fader=self.by_hand)
        ducker.hold("appy")
        at_once(self.step)
        ducker.release("appy")
        self.fire_last()
        self.step()
        self.assertTrue(ducker.on_volume_change(0.4))
        at_once(self.step)
        self.assertAlmostEqual(self.riff._volume, 0.4)
        self.assertIsNone(ducker.saved_volume())

    def test_quitting_halfway_down_puts_it_back_at_once(self):
        ducker = Ducker(self.riff, timer=FakeTimer, run=lambda fn: fn(), fader=self.by_hand)
        ducker.hold("appy")
        self.step()
        ducker.close()
        self.assertAlmostEqual(self.riff._volume, 0.8)
        self.assertFalse(self.step())
        self.assertAlmostEqual(self.riff._volume, 0.8)

    def test_a_player_closed_halfway_is_let_go(self):
        ducker = Ducker(self.riff, timer=FakeTimer, run=lambda fn: fn(), fader=self.by_hand)
        ducker.hold("appy")
        self.step()
        self.riff.running = False
        self.assertFalse(self.step())
        self.assertIsNone(ducker.saved_volume())

    def test_spotify_players_get_one_volume_each_way(self):
        # live, 1 Jan: each of a fade's 50 steps is a request to Spotify there. It refused them (429),
        # and the next play left the old song on
        self.assertFalse(SpotifydPlayer.fades or Riff.fades)
        self.riff.fades = False
        ducker = Ducker(self.riff, timer=FakeTimer, run=lambda fn: fn(), fader=at_once)
        ducker.hold("appy")
        ducker.release("appy")
        self.fire_last()
        self.assertEqual([round(v, 3) for v in self.volumes()], [0.6, 0.8])
        self.assertIsNone(ducker.saved_volume())

    def test_the_default_fader_takes_its_time(self):
        ducker = Ducker(self.riff, timer=FakeTimer, run=lambda fn: fn())
        began = time.monotonic()
        ducker.hold("appy")
        self.assertLess(time.monotonic() - began, 0.1)  # the mic's thread isn't kept waiting
        while self.riff._volume > 0.6 + 1e-9 and time.monotonic() - began < 3:
            time.sleep(0.005)
        self.assertAlmostEqual(self.riff._volume, 0.6)
        self.assertGreater(time.monotonic() - began, 0.2)

class FakeStream:
    """sound_stream.SoundStream: the player's stream on this computer."""
    fades = True

    def __init__(self, level=1.0, open=True):
        self.level, self.open, self.levels = level, open, []

    def there(self):
        return self.open

    def volume(self):
        if not self.open:
            raise StreamGone("no stream")
        return self.level

    def set_volume(self, v):
        self.volume()
        self.level = v
        self.levels.append(v)


class StreamDuckerTests(unittest.TestCase):
    """The player's stream goes down, so Spotify hears nothing of it."""

    def setUp(self):
        capture_stdout(self)
        FakeTimer.made = []
        self.player, self.stream = FakeRiff(volume=0.9), FakeStream()
        self.player.fades = False  # as every Spotify player
        self.ducker = self.make()

    def make(self, **kw) -> Ducker:
        return Ducker(self.player, streams={self.player: self.stream}, timer=FakeTimer,
                      run=lambda fn: fn(), **{"fader": at_once, "mic_is_clean": lambda: True, **kw})

    def sent(self) -> list:
        """What reached the player's own volume: each one is a request to Spotify."""
        return [call for call in self.player.calls if call[0] == "set_volume"]

    def up(self):
        self.ducker.release("appy")
        self.ducker.release("user")
        FakeTimer.made[-1].fire()

    def test_a_long_talk_over_music_sends_spotify_nothing(self):
        for _ in range(30):
            self.ducker.hold("user")
            self.ducker.hold("appy")
            self.assertAlmostEqual(self.stream.level, 0.8)
            self.up()
            self.assertAlmostEqual(self.stream.level, 1.0)
        self.assertEqual(self.sent(), [])
        self.assertGreater(len(self.stream.levels), 30 * 20)  # and it was a fade
        steps = [abs(b - a) for a, b in zip([1.0, *self.stream.levels], self.stream.levels)]
        self.assertLess(max(steps), 0.03)

    def test_without_a_stream_it_is_one_volume_each_way(self):
        self.stream.open = False
        self.ducker.hold("appy")
        self.stream.open = True  # it opens while he talks: the way back is the way it came
        self.ducker.hold("user")
        self.up()
        self.assertEqual([round(v, 3) for _, v in self.sent()], [0.7, 0.9])
        self.assertEqual(self.stream.levels, [])

    def test_a_volume_command_goes_to_the_player(self):
        self.ducker.hold("user")
        self.assertIsNone(self.ducker.saved_volume())
        self.assertFalse(self.ducker.on_volume_change(0.5))  # the DJ sets it itself then
        self.up()
        self.assertAlmostEqual(self.stream.level, 1.0)

    def test_paused_while_ducked_it_is_put_back_when_it_plays_again(self):
        # "pause": the stream goes, and a new one opens at the level the old one had
        self.ducker.hold("user")
        self.player._status, self.stream.open = "Paused", False
        self.ducker.hold("appy")
        self.up()
        self.ducker.tick()
        self.assertAlmostEqual(self.stream.level, 0.8)
        self.player._status, self.stream.open = "Playing", True
        self.ducker.tick()
        self.assertAlmostEqual(self.stream.level, 1.0)
        count = len(self.stream.levels)
        self.ducker.tick()
        self.assertEqual(len(self.stream.levels), count)

    def test_talking_again_before_that_keeps_the_right_level(self):
        self.ducker.hold("user")
        self.stream.open = False
        self.up()
        self.stream.open = True
        self.ducker.hold("user")
        self.assertAlmostEqual(self.stream.level, 0.8)  # not lower still
        self.ducker.tick()
        self.assertAlmostEqual(self.stream.level, 0.8)  # and not up while he talks
        self.up()
        self.assertAlmostEqual(self.stream.level, 1.0)

    def test_it_goes_halfway_down(self):
        ducker = self.ducker = self.make(fader=lambda step: setattr(self, "step", step))
        ducker.hold("appy")
        self.step()
        self.stream.open = False
        self.assertFalse(self.step())
        self.stream.open = True
        self.up()
        at_once(self.step)
        self.assertAlmostEqual(self.stream.level, 1.0)

    def test_killed_while_ducked_the_next_start_puts_it_back(self):
        import tempfile
        from pathlib import Path

        state = Path(tempfile.mkdtemp()) / "ducked.json"
        self.make(state_file=state).hold("user")
        self.assertTrue(state.exists())  # killed here; the next song opens at the remembered level
        self.stream.open = False
        ducker = self.make(state_file=state)
        ducker.recover()
        ducker.tick()
        self.assertTrue(state.exists())  # not put back yet
        self.stream.open = True
        ducker.tick()
        self.assertAlmostEqual(self.stream.level, 1.0)
        self.assertFalse(state.exists())
        self.assertEqual(self.sent(), [])

    def test_quitting_puts_it_back_at_once(self):
        self.ducker.hold("user")
        self.ducker.close()
        self.assertEqual(self.stream.levels[-1], 1.0)
        self.assertAlmostEqual(self.stream.levels[-2], 0.8)

    def test_the_mixer_moved_by_hand_is_kept(self):
        self.ducker.hold("appy")
        self.stream.level = 0.5
        self.up()
        self.assertAlmostEqual(self.stream.level, 0.5)


class FakeMemory:
    def __init__(self, reply=None):
        self.reply = reply
        self.calls: list[tuple] = []

    def remember(self, text, slug=None):
        self.calls.append((text, slug))
        if self.reply is not None:
            return self.reply
        return json.dumps({"slug": slug, "line": f"- {text}", "commit": "abc123"})


class FakePicker:
    def __init__(self):
        self.added: list[tuple] = []

    def add_dislike(self, song=None, artist=None):
        self.added.append((song, artist))


class Songs(FakeRiff):
    """Plays `songs` one after another; like spotifyd, a skip keeps the pause, and after the last
    song it's stopped and Play does nothing."""

    def __init__(self, songs, **kw):
        super().__init__(now=songs[0] if songs else None, **kw)
        self.songs = list(songs)

    def next(self):
        super().next()
        self.songs = self.songs[1:]
        if self.songs:
            self.now = self.songs[0]
        else:
            self._status = "Stopped"

    def play(self):
        self._record("play")
        if self._status == "Paused":
            self._status = "Playing"


def a_song(title, artist):
    return {"title": title, "artist": artist, "album": "x"}


class DislikeTests(DJTestCase):
    def disliker(self, memory="default", now="default", **kw):
        now = {"title": "Hello", "artist": "Adele", "album": "25"} if now == "default" else now
        dj = self.dj(Songs([now, a_song("Creep", "Radiohead")] if now else [], **kw))
        self.memory = FakeMemory() if memory == "default" else memory
        self.pickers = [FakePicker(), FakePicker()]
        self.refreshed = []
        dj.set_taste(self.memory, self.pickers, refresh=lambda: self.refreshed.append(1))
        return dj

    def test_dislike_song_saves_skips_and_excludes(self):
        from taste.note import parse
        dj = self.disliker()
        out = self.run_tool(dj.music_dislike, "song")
        text, slug = self.memory.calls[0]
        self.assertEqual(slug, "music")
        self.assertEqual(text, "Dislike: Tudor doesn't like \"Hello\" by \"Adele\".")
        note = parse("- " + text, None)
        self.assertEqual((note.dislike_songs, note.dislike_artists), ({("Hello", "Adele")}, set()))
        self.assertTrue(out["skipped"])
        self.assertEqual(out["commit"], "abc123")
        for p in self.pickers:
            self.assertEqual(p.added, [(("Hello", "Adele"), None)])
        self.assertIn(("next",), self.riff.calls)
        for _ in range(100):  # the note is re-read off the turn's thread
            if self.refreshed:
                break
            time.sleep(0.01)
        self.assertEqual(self.refreshed, [1])

    def test_dislike_already_noted_still_succeeds(self):
        dj = self.disliker(memory=FakeMemory(json.dumps({"slug": "music", "line": "- x", "commit": None})))
        out = self.run_tool(dj.music_dislike, "song")
        self.assertTrue(out["skipped"])
        self.assertEqual(len(self.pickers[0].added), 1)

    def test_dislike_saved_but_not_skipped_is_an_error_that_keeps_the_commit(self):
        class Stuck(FakeRiff):
            def next(self):
                raise RiffError("Riff didn't answer.")

        dj = self.disliker()
        dj.riff = Stuck(now={"title": "Hello", "artist": "Adele", "album": "25"})
        out = self.run_tool(dj.music_dislike, "song")
        self.assertEqual(out["error"], "I saved that you don't like it, but couldn't skip the song: "
                                       "Riff didn't answer.")
        self.assertNotIn("skipped", out)
        self.assertEqual((out["line"], out["commit"]), ('- Dislike: Tudor doesn\'t like "Hello" by "Adele".',
                                                        "abc123"))
        # the memory chip (with Undo) still shows for it
        from memory_review import MemoryReview
        chips = []
        review = MemoryReview(None, lambda items: None, lambda *a: chips.append(a))
        review.tool_committed("music_dislike", self.results[-1])
        self.assertEqual(chips, [("remember", out["line"], [out["line"].removeprefix("- ")], [], "abc123")])

    def test_dislike_artist(self):
        dj = self.disliker()
        out = self.run_tool(dj.music_dislike, "artist")
        self.assertEqual(self.memory.calls[0][0], "Dislike: Tudor doesn't like \"Adele\".")
        for p in self.pickers:
            self.assertEqual(p.added, [(None, "Adele")])
        self.assertTrue(out["skipped"])
        self.assertIn(("next",), self.riff.calls)

    def test_the_song_after_a_dislike_plays_and_is_named(self):
        dj = self.disliker(status="Paused")
        out = self.run_tool(dj.music_dislike, "song")
        self.assertEqual((out["title"], out["state"], self.riff._status), ("Creep", "playing", "Playing"))

    def test_a_disliked_artists_next_songs_are_skipped_too(self):
        dj = self.disliker()
        self.riff.songs = [self.riff.now, a_song("Skyfall", "Adele"), a_song("Someone Like You", "Adele"), a_song("Creep", "Radiohead")]
        self.assertEqual(self.run_tool(dj.music_dislike, "artist")["title"], "Creep")

    def test_a_dislike_whose_skip_didnt_take_says_so(self):
        dj = self.disliker()
        self.riff.next = lambda: None
        out = self.run_tool(dj.music_dislike, "song")
        self.assertIn("couldn't skip the song: The player is still on Hello", out["error"])
        self.assertEqual(out["commit"], "abc123")

    def test_disliking_the_last_song_says_nothing_plays(self):
        dj = self.disliker()
        self.riff.songs = self.riff.songs[:1]
        self.assertIn("That was the last song", self.run_tool(dj.music_dislike, "song")["error"])

    def test_artist_unknown_saves_nothing(self):
        dj = self.disliker(now={"title": "Hello", "artist": "", "album": ""})
        out = self.run_tool(dj.music_dislike, "artist")
        self.assertEqual(out, {"error": "Nothing's playing."})
        self.assertEqual(self.memory.calls, [])

    def test_nothing_playing_is_friendly(self):
        dj = self.disliker(now=None)
        out = self.run_tool(dj.music_dislike, "song")
        self.assertEqual(out, {"error": "Nothing's playing."})
        self.assertEqual(self.memory.calls, [])
        self.assertEqual(self.riff.calls, [])
        self.assertEqual([p.added for p in self.pickers], [[], []])

    def test_memory_down_changes_nothing(self):
        failing = [None, FakeMemory(json.dumps({"error": "I can't reach my memory right now."})),
                   FakeMemory("not json")]
        for memory in failing:
            with self.subTest(memory=memory):
                dj = self.disliker(memory=memory)
                out = self.run_tool(dj.music_dislike, "song")
                self.assertEqual(out, {"error": "I couldn't save that, so I'll leave the song on."})
                self.assertEqual(self.riff.calls, [])
                self.assertEqual([p.added for p in self.pickers], [[], []])
                self.assertEqual(self.refreshed, [])

    def test_bad_target(self):
        dj = self.disliker()
        self.assertIn("error", self.run_tool(dj.music_dislike, "album"))
        self.assertEqual(self.memory.calls, [])


class NowSpotify(FakeSpotify):
    """FakeSpotify plus what the Web API says is playing (`now`; an exception is raised)."""

    def __init__(self, now=None, **kw):
        super().__init__(**kw)
        self.now = now

    def currently_playing(self, **kw):
        self.calls.append(("currently_playing", kw))
        if isinstance(self.now, Exception):
            raise self.now
        return dict(self.now) if self.now else None


# Seen live: a song removed from a playlist stayed in spotifyd's MPRIS metadata while the
# Web API (and the speakers) had moved on to the next one
STALE = {"title": "Para Machuchar Meu Coracao", "artist": "Stan Getz", "album": "Getz/Gilberto"}
FRESH = {"uri": "spotify:track:riders", "context_uri": None, "progress_ms": 0,
         "title": "Riders On The Storm", "artist": "The Doors", "artists": ["The Doors"],
         "album": "L.A. Woman", "album_uri": "spotify:album:law", "device": "Appy",
         "is_playing": True}


NOTHING_LOADED = ("Nothing's loaded on my player yet. Name a song, an artist or a mood, or say your "
                  "liked songs.")


class OwnPlayerSongTests(DJTestCase):
    """What's playing on Appy's own player comes from the Web API (exact, fresh) when it
    reports his device; MPRIS otherwise. Riff's MPRIS was seen ahead of the Web API."""

    def setUp(self):
        super().setUp()
        from riff import ActivePlayer
        self.printed = capture_stdout(self)
        self.own = FakeRiff(now=STALE)
        self.tudors = FakeRiff(now={"title": "Riff Song", "artist": "Riff Artist", "album": ""},
                               status="Paused")
        self.riff = ActivePlayer([self.own, self.tudors])
        self.spotify = NowSpotify(now=FRESH)
        self.memory = FakeMemory()

    def make(self):
        self.t = 0.0
        dj = DJ(self.riff, self.spotify, sleep=lambda s: None, own_player=self.own, clock=lambda: self.t)
        dj.set_taste(self.memory, [FakePicker()])
        return dj

    def watched(self):
        """With the player's watcher, which has shown its song for a while."""
        dj = self.make()
        dj.saw_song(self.own.now, self.own)
        self.t = 60.0
        return dj

    def disliked(self):
        self.run_tool(self.watched().music_dislike, "song")
        return self.memory.calls[0][0]

    def test_dislike_on_his_player_names_the_web_api_song(self):
        self.assertEqual(self.disliked(), 'Dislike: Tudor doesn\'t like "Riders On The Storm" by "The Doors".')
        self.assertIn(("next",), self.own.calls)

    def test_dislike_falls_back_to_mpris_when_the_web_api_fails_or_is_elsewhere(self):
        for now in (SpotifyError("I can't reach Spotify right now."), None,
                    {**FRESH, "device": "Tudor's Phone"}):
            with self.subTest(now=now):
                self.spotify.now, self.memory = now, FakeMemory()
                self.assertIn('"Para Machuchar Meu Coracao" by "Stan Getz"', self.disliked())

    def test_the_web_api_is_asked_briefly_and_few_times(self):
        self.own.now = {k: FRESH[k] for k in ("title", "artist", "album")}
        self.disliked()
        calls = self.spotify_calls("currently_playing")
        self.assertEqual(set(map(str, calls)), {str(("currently_playing", {"timeout": 2.0, "retry": False}))})
        self.assertLessEqual(len(calls), 2)  # the song, and whether the skip took

    def test_a_late_web_api_doesnt_get_the_song_before_disliked(self):
        dj = self.watched()
        dj.saw_song({**FRESH}, self.own)  # the player played it, then moved on; Spotify never catches up
        self.own.now = a_song("Hello", "Adele")
        dj.saw_song(self.own.now, self.own)
        slept = []
        dj._sleep = slept.append
        dj.music_dislike("song")
        self.assertIn('"Hello" by "Adele"', self.memory.calls[0][0])

    def test_a_song_that_cant_be_told_is_neither_saved_nor_skipped(self):
        dj = self.watched()
        self.own.now = a_song("Hello", "Adele")  # just changed; Spotify names one it never played
        dj.saw_song(self.own.now, self.own)
        out = self.run_tool(dj.music_dislike, "song")
        self.assertIn("Hello by Adele or Riders On The Storm by The Doors", out["error"])
        self.assertEqual((self.memory.calls, self.own.calls), ([], []))
        self.t += 20  # it stays like that: the player's own report is stuck, as seen live
        self.run_tool(dj.music_dislike, "song")
        self.assertIn('"Riders On The Storm"', self.memory.calls[0][0])

    def test_a_dislike_just_after_a_song_change_waits_for_the_two_to_agree(self):
        dj = self.watched()
        self.own.now = a_song("Hello", "Adele")  # the Web API still has the song before
        dj._sleep = lambda s: setattr(self.spotify, "now", {**FRESH, "title": "Hello", "artist": "Adele"})
        dj.music_dislike("song")
        self.assertIn('"Hello" by "Adele"', self.memory.calls[0][0])

    def play(self, kind="playlist", **now):
        self.spotify._playlists = [{"name": "gym", "uri": "spotify:playlist:gym", "tracks": 3}]
        self.spotify.now = {**FRESH, "title": STALE["title"], **now}
        return self.run_tool(self.make().play_music, "gym", kind)

    def test_a_play_that_never_took_is_an_error(self):
        out = self.play(context_uri="spotify:playlist:old")
        self.assertIn("still on Para Machuchar", out["error"])
        self.assertNotIn("playing", out)

    def test_a_playlist_that_starts_with_the_same_song_isnt(self):
        self.assertEqual(self.play(context_uri="spotify:playlist:gym")["playing"], "gym")

    def test_liked_songs_that_start_with_the_same_song_arent_either(self):
        self.assertEqual(self.play("liked", context_uri="spotify:user:tudor:collection")["playing"], "your liked songs")
        self.assertIn("error", self.play("liked", context_uri="spotify:playlist:old"))

    def test_a_song_loaded_but_paused_is_started(self):
        self.own._status = "Paused"
        self.assertEqual(self.play(context_uri="spotify:playlist:gym")["playing"], "gym")
        self.assertEqual(self.own._status, "Playing")

    def test_a_resume_that_does_nothing_is_an_error(self):
        self.own._status = "Paused"
        self.own.play = lambda: None
        self.assertIn("error", self.run_tool(self.make().music_control, "resume"))

    def test_a_song_queued_while_nothing_plays_says_so(self):
        self.spotify._search = {"track": [HELLO]}
        self.assertNotIn("note", self.run_tool(self.make().play_music, "hello", "track", True))
        self.own._status = "Paused"
        self.assertIn("Nothing's playing", self.run_tool(self.make().play_music, "hello", "track", True)["note"])

    def test_a_slow_web_api_means_mpris(self):
        import httpx
        from tests.test_spotify import client

        def slow(request):
            raise httpx.ReadTimeout("slow", request=request)
        self.spotify, _ = client({("GET", "/v1/me/player"): slow})
        self.assertIn('"Para Machuchar Meu Coracao" by "Stan Getz"', self.disliked())

    def test_dislike_on_riff_uses_riffs_mpris(self):
        self.own._status, self.tudors._status = "Paused", "Playing"
        self.assertIn('"Riff Song" by "Riff Artist"', self.disliked())
        self.assertEqual(self.spotify_calls("currently_playing"), [])

    def test_now_playing_and_its_card_on_his_player(self):
        dj = self.make()
        raw = dj.music_control("now_playing")
        self.assertEqual(self.run_tool(lambda: raw),
                         {"title": "Riders On The Storm", "artist": "The Doors", "album": "L.A. Woman",
                          "state": "playing", "repeat": "off"})
        self.assertEqual(dj.music_card("music_control", raw)["title"], "Riders On The Storm")
        self.spotify.now = SpotifyError("down")
        self.assertEqual(json.loads(dj.music_control("now_playing"))["title"], STALE["title"])

    def test_now_playing_asks_the_web_api_when_no_player_is_on_the_bus(self):
        # Seen live: right after spotifyd's Spotify connection dropped and came back, its
        # MPRIS name was gone (Riff closed) while it played: "No music player is open."
        self.own.running = self.tudors.running = False
        dj = self.make()
        self.assertEqual(self.run_tool(dj.music_control, "now_playing"),
                         {"title": "Riders On The Storm", "artist": "The Doors", "album": "L.A. Woman",
                          "state": "playing", "repeat": "off"})
        self.spotify.now = {**FRESH, "is_playing": False}
        self.assertEqual(self.run_tool(dj.music_control, "now_playing")["state"], "paused")
        for now in (None, {**FRESH, "device": "Tudor's Phone"}, SpotifyError("down")):
            with self.subTest(now=now):
                self.spotify.now = now
                self.assertEqual(self.run_tool(dj.music_control, "now_playing"),
                                 {"error": NOTHING_LOADED})

    def test_restart_on_his_player_plays_the_song_again_in_its_context(self):
        # seen live: a song that never started (spotifyd lost its audio key) had no way to
        # be started again; sending its play again loads it anew
        for context, played in (("spotify:playlist:radio", "spotify:playlist:radio"),
                                ("spotify:album:law", "spotify:album:law"),
                                ("spotify:artist:doors", "spotify:album:law"),  # no offset in an artist
                                (None, "spotify:album:law")):
            with self.subTest(context=context):
                self.spotify.calls.clear()
                self.spotify.now = {**FRESH, "context_uri": context}
                dj = self.make()
                raw = dj.music_control("restart")
                result = self.run_tool(lambda: raw)
                self.assertEqual(self.spotify_calls("play"),
                                 [("play", "appy-id", played, None, "spotify:track:riders")])
                self.assertEqual((result["ok"], result["state"], result["title"], result["artist"]),
                                 (True, "playing", "Riders On The Storm", "The Doors"))
                self.assertEqual(dj.music_card("music_control", raw)["title"], "Riders On The Storm")
        self.assertNotIn(("restart",), self.own.calls)

    def test_restart_works_with_no_player_on_the_bus(self):
        self.own.running = self.tudors.running = False
        self.spotify.now = {**FRESH, "context_uri": "spotify:playlist:radio"}
        self.assertTrue(self.run_tool(self.make().music_control, "restart")["ok"])
        self.assertEqual(len(self.spotify_calls("play")), 1)

    def test_restart_on_riff_goes_over_mpris(self):
        self.own._status, self.tudors._status = "Paused", "Playing"
        result = self.run_tool(self.make().music_control, "restart")
        self.assertIn(("restart",), self.tudors.calls)
        self.assertEqual(self.spotify_calls("play"), [])
        self.assertEqual((result["state"], result["title"]), ("playing", "Riff Song"))

    def test_restart_with_nothing_anywhere_is_an_error(self):
        self.own.running = self.tudors.running = False
        self.spotify.now = None
        self.assertEqual(self.run_tool(self.make().music_control, "restart"),
                         {"error": NOTHING_LOADED})
        self.spotify.now = {**FRESH, "context_uri": "spotify:playlist:radio"}
        self.spotify.play_error = SpotifyError("Spotify didn't answer.")
        self.assertEqual(self.run_tool(self.make().music_control, "restart"),
                         {"error": "Spotify didn't answer."})

    def test_repeat_shows_the_card_for_the_song_playing(self):
        # (f) seen live: "put this on repeat" showed no card, so its loop mark never showed
        dj = self.make()
        for action, repeat, marked in (("repeat_song", "song", True), ("repeat_all", "all", False),
                                       ("repeat_off", "off", False)):
            with self.subTest(action=action):
                raw = dj.music_control(action)
                self.results.append(raw)
                card = dj.music_card("music_control", raw)
                self.assertEqual((card["title"], card["artist"], card["repeat"]),
                                 ("Riders On The Storm", "The Doors", marked))
                self.assertEqual(json.loads(raw)["repeat"], repeat)

    def test_repeat_on_riff_shows_riffs_song(self):
        self.own._status, self.tudors._status = "Paused", "Playing"
        dj = self.make()
        card = dj.music_card("music_control", dj.music_control("repeat_song"))
        self.assertEqual((card["title"], card["repeat"]), ("Riff Song", True))

    def test_repeat_with_nothing_known_still_repeats_without_a_card(self):
        self.own.now, self.spotify.now = None, None
        dj = self.make()
        raw = dj.music_control("repeat_song")
        self.assertEqual(json.loads(raw), {"ok": True, "state": "playing", "repeat": "song"})
        self.assertIsNone(dj.music_card("music_control", raw))


class RateLimitTurnTests(DJTestCase):
    def test_a_playlist_play_while_blocked_says_when(self):
        from spotify import SpotifyRateLimited
        block = SpotifyRateLimited(time.time() + 3600, "playlists")
        sp = FakeSpotify()

        def blocked():
            raise block
        sp.my_playlists = blocked
        result = self.run_tool(self.dj(spotify=sp).play_music, "Gym", "playlist")
        self.assertEqual(result, {"error": str(block)})
        self.assertEqual(self.spotify_calls("play"), [])


class DislikeRadioTests(DislikeTests):
    def test_radio_is_cleared_before_the_skip(self):
        events = []

        class Auto:
            def drop_disliked(_, song, artist):
                events.append(("drop", song, artist))
        dj = self.disliker()
        dj._auto_dj = Auto()
        real_next = self.riff.next
        self.riff.next = lambda: (events.append(("next",)), real_next())
        self.run_tool(dj.music_dislike, "artist")
        self.assertEqual(events, [("drop", None, "Adele"), ("next",)])
        self.run_tool(self.disliker(memory=None).music_dislike, "song")

    def test_a_rate_limited_radio_is_said(self):
        # the dislike is saved and skipped; Appy Radio couldn't drop the songs lined up
        class Auto:
            def drop_disliked(_, song, artist):
                return "Spotify's asked me to slow down on playlists until about 09:40."
        dj = self.disliker()
        dj._auto_dj = Auto()
        out = self.run_tool(dj.music_dislike, "song")
        self.assertTrue(out["skipped"])
        self.assertEqual(out["note"], "Spotify's asked me to slow down on playlists until about 09:40.")


class HubNowTests(unittest.TestCase):
    """DJ.hub_now: the Lab Hub's NOW PLAYING card, from MPRIS only."""

    def test_what_plays(self):
        song = {"title": "Karma Police", "artist": "Radiohead", "album": "OK Computer"}
        dj = DJ(FakeRiff(now=song), FakeSpotify(), sleep=lambda s: None)
        self.assertEqual(dj.hub_now(), {"title": "Karma Police", "artist": "Radiohead",
                                        "playing": True, "player": "Riff"})
        paused = DJ(FakeRiff(now=song, status="Paused"), FakeSpotify(), sleep=lambda s: None)
        self.assertFalse(paused.hub_now()["playing"])

    def test_nothing(self):
        self.assertIsNone(DJ(FakeRiff(now=None), FakeSpotify(), sleep=lambda s: None).hub_now())
        self.assertIsNone(DJ(FakeRiff(running=False), FakeSpotify(), sleep=lambda s: None).hub_now())
        stopped = DJ(FakeRiff(now={"title": "x", "artist": ""}, status="Stopped"), FakeSpotify(),
                     sleep=lambda s: None)
        self.assertIsNone(stopped.hub_now())


if __name__ == "__main__":
    unittest.main()
