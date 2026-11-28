"""music_playlist: making and editing Tudor's playlists, and the session history."""
import json
import threading
import time
import unittest
from pathlib import Path

from dj import DJ
from spotify import SpotifyError, SpotifyRateLimited
from spotify_auth import SpotifyAuthError
from taste.history import History
from taste.picker import Picker
from taste.playlists import Playlists
from taste.tags import ArtistTags
from tests.fakes import FakePlaylistSpotify, FakeStaleLibrary, capture_stdout
from tests.test_dj import FakeRiff, assert_no_ids
from tests.test_taste_picker import Clock, make, more_heavy

SANDMAN = "spotify:track:5sICkBXVmaCQk5aISGR3x1"  # Enter Sandman by Metallica, in the fixture
NEED_SCOPE = "I need one more Spotify permission: run appy spotify-login."


class FakeNamer:
    """A JsonLLM that names playlists (or hangs, or fails)."""

    def __init__(self, name="Heavy Hitters", delay=0.0, error=None):
        self.name, self.delay, self.error = name, delay, error
        self.prompts: list[str] = []
        self.timeouts: list[float | None] = []

    def complete_json(self, prompt, schema, timeout=None):
        self.prompts.append(prompt)
        self.timeouts.append(timeout)
        if self.delay:
            time.sleep(self.delay)
        if self.error:
            raise self.error
        return {"name": self.name}


def playing(uri=SANDMAN, title="Enter Sandman", artist="Metallica"):
    return {"uri": uri, "context_uri": None, "progress_ms": 0, "title": title, "artist": artist}


class PlaylistTestCase(unittest.TestCase):
    def setUp(self):
        self.printed = capture_stdout(self)
        self.results: list[str] = []
        self.picker, lib, self.tags = make()
        self.lib = FakeStaleLibrary(lib)
        self.sp = FakePlaylistSpotify(now=playing())
        self.history = History()
        self.namer = FakeNamer()

    def dj(self, **kw):
        self.playlists = Playlists(self.sp, self.lib, self.picker, self.history,
                                   llm=kw.pop("llm", self.namer), **kw)
        return DJ(FakeRiff(), self.sp, sleep=lambda s: None, playlists=self.playlists)

    def call(self, dj, *args, **kwargs) -> dict:
        raw = dj.music_playlist(*args, **kwargs)
        self.results.append(raw)
        return json.loads(raw)

    def tearDown(self):
        ids = [pid for pid in self.sp.lists]
        for raw in self.results:  # tool results never carry Spotify URIs or IDs
            assert_no_ids(self, raw, ids)

    def new_lists(self) -> list[dict]:
        return [self.sp.lists[c] for c in self.sp.lists
                if any(call[0] == "create_playlist" and call[1] == self.sp.lists[c]["name"]
                       for call in self.sp.calls)]


class CreateTests(PlaylistTestCase):
    def test_create_vibe_playlist(self):
        more_heavy(self.lib._library, self.tags)  # so 10 spaced songs can all be heavy
        dj = self.dj()
        got = self.call(dj, "create", vibe="heavy", size=10)
        self.assertEqual(got, {"created": "Heavy Hitters", "count": 10})
        self.assertEqual(self.sp.created(), [("create_playlist", "Heavy Hitters", "Made by Appy", False)])
        made = self.new_lists()[0]
        self.assertEqual(len(made["uris"]), 10)
        self.assertEqual(len(set(made["uris"])), 10)
        for uri in made["uris"]:
            t = self.lib.by_uri(uri)
            self.assertTrue(any("heavy" in self.tags.vibes(a) for a in t.artists), t.label)
        self.assertEqual(self.lib.stale, 1)
        self.assertEqual(self.namer.timeouts, [3.0])
        self.assertIn("heavy", self.namer.prompts[0])

    def test_create_default_size_is_25(self):
        got = self.call(self.dj(), "create", vibe="chill")
        made = self.new_lists()[0]
        self.assertEqual(got["count"], len(made["uris"]))
        self.assertLessEqual(got["count"], 25)
        self.assertGreater(got["count"], 0)

    def test_create_uses_tudors_name(self):
        got = self.call(self.dj(), "create", name="Soldering", vibe="focus", size=5)
        self.assertEqual(got["created"], "Soldering")
        self.assertEqual(self.namer.prompts, [])

    def test_create_with_only_a_name_uses_it_as_the_vibe(self):
        got = self.call(self.dj(), "create", name="Heavy stuff", size=5)
        self.assertEqual(got, {"created": "Heavy stuff", "count": 5})

    def test_slow_namer_falls_back_without_hanging(self):
        dj = self.dj(llm=FakeNamer(delay=2.0), name_timeout=0.2)
        start = time.monotonic()
        got = self.call(dj, "create", vibe="heavy", size=5)
        self.assertLess(time.monotonic() - start, 1.0)
        self.assertEqual(got["created"], "Heavy mix")

    def test_failing_or_odd_namer_falls_back(self):
        for namer in (FakeNamer(error=RuntimeError("down")), FakeNamer(name="  "),
                      FakeNamer(name="x" * 200), FakeNamer(name="spotify:playlist:abc")):
            with self.subTest(name=namer.name):
                self.sp = FakePlaylistSpotify(now=playing())
                got = self.call(self.dj(llm=namer), "create", vibe="heavy", size=3)
                self.assertEqual(got["created"], "Heavy mix")

    def test_no_model_names_it_after_the_vibe(self):
        got = self.call(self.dj(llm=None), "create", vibe="party", size=3)
        self.assertEqual(got["created"], "Party mix")

    def test_create_needs_scope_message(self):
        self.sp.missing = {"playlist-modify-private"}
        dj = self.dj()
        for action, kw in (("create", {"vibe": "heavy"}), ("save_session", {}),
                           ("add", {"name": "rock and shit"}), ("remove", {"name": "rock and shit"})):
            with self.subTest(action=action):
                self.assertEqual(self.call(dj, action, **kw), {"error": NEED_SCOPE})
        self.assertEqual([c for c in self.sp.calls if c[0] != "currently_playing"], [])

    def test_create_needs_a_vibe(self):
        self.assertIn("error", self.call(self.dj(), "create"))
        self.assertEqual(self.sp.created(), [])

    def test_not_ready_says_so(self):
        lib = self.lib._library  # library fine, nothing tagged yet
        self.picker = Picker(lib, ArtistTags(Path("/nonexistent/tags.json"), library=lib))
        got = self.call(self.dj(), "create", vibe="heavy")
        self.assertEqual(got, {"error": "I'm still learning your library, give me a minute."})
        self.assertEqual(self.sp.created(), [])

    def test_a_403_on_create_is_said_as_a_playlist(self):
        def forbidden(*a, **k):
            raise SpotifyError("Spotify won't let me play that one.", status=403)
        self.sp.create_playlist = forbidden
        self.assertEqual(self.call(self.dj(), "create", vibe="heavy", size=3),
                         {"error": "Spotify won't let me change that playlist."})

    def test_a_403_on_fill_is_said_as_a_playlist(self):
        def forbidden(pid, uris):
            raise SpotifyError("Spotify won't let me play that one.", status=403)
        self.sp.add_to_playlist = forbidden
        got = self.call(self.dj(), "create", vibe="heavy", size=3)
        self.assertEqual(got, {"error": "I made Heavy Hitters but couldn't fill it: "
                                        "Spotify won't let me change that playlist."})

    def test_spotify_failing_mid_fill_says_so(self):
        def down(pid, uris):
            raise SpotifyError("I can't reach Spotify right now.")
        self.sp.add_to_playlist = down
        got = self.call(self.dj(), "create", vibe="heavy", size=3)
        self.assertIn("Heavy Hitters", got["error"])
        self.assertEqual(self.lib.stale, 1)  # the empty playlist exists: the index must see it


class RateLimitTests(PlaylistTestCase):
    """A playlist action that meets Spotify's rate limit says when it ends."""

    def setUp(self):
        super().setUp()
        self.block = SpotifyRateLimited(time.time() + 3600, "playlists")
        self.mine = self.sp.add_list("Gym")

    def test_an_edit_while_the_list_is_blocked(self):
        self.sp.fail_list = self.block
        got = self.call(self.dj(), "add", name="Gym")
        self.assertEqual(got, {"error": str(self.block)})
        self.assertIn("until about", got["error"])
        self.assertEqual([c for c in self.sp.calls if c[0] == "add_to_playlist"], [])

    def test_a_write_that_meets_the_block(self):
        def refused(pid, uris, position=None):
            raise self.block
        self.sp.add_to_playlist = refused
        self.assertEqual(self.call(self.dj(), "add", name="Gym"), {"error": str(self.block)})

    def test_a_named_create_while_the_list_is_blocked(self):
        self.sp.fail_list = self.block
        got = self.call(self.dj(), "create", name="Gym Two", vibe="heavy", size=5)
        self.assertEqual(got, {"error": str(self.block)})
        self.assertEqual(self.sp.created(), [])


class LaggingListTests(PlaylistTestCase):
    """Round 1: right after a create Spotify's list of his playlists lags; the client's
    shared list has the new one at once, so the same-name guard sees it."""

    def test_a_repeated_same_name_create_asks(self):
        from tests.test_spotify import client
        made = {"id": "n1", "uri": "spotify:playlist:n1", "owner": {"id": "tudor"}}
        sp, api = client({("GET", "/v1/me"): (200, {"id": "tudor"}),
                          ("GET", "/v1/me/playlists"): (200, {"items": [], "next": None}),  # lagging
                          ("POST", "/v1/me/playlists"): (201, made),
                          ("POST", "/v1/playlists/n1/items"): (201, {"snapshot_id": "s"})})
        sp._tokens.missing_scopes = lambda: set()
        playlists = Playlists(sp, self.lib, self.picker, self.history, llm=self.namer)
        dj = DJ(FakeRiff(), sp, sleep=lambda s: None, playlists=playlists)
        self.assertEqual(self.call(dj, "create", name="Gym Two", vibe="heavy", size=5)["created"], "Gym Two")
        again = self.call(dj, "create", name="Gym Two", vibe="heavy", size=5)
        self.assertIn("You already have a playlist called Gym Two", again["ask"])
        self.assertEqual(sum(1 for r in api.requests if r.method == "POST" and r.url.path == "/v1/me/playlists"), 1)


class SaveSessionTests(PlaylistTestCase):
    def test_save_session_in_order_deduped(self):
        a, b, c = "spotify:track:a", "spotify:track:b", "spotify:track:c"
        for i, uri in enumerate([a, b, a, "spotify:episode:pod", c, b, "spotify:local:x"]):
            self.history.add(uri, 100.0 + i)
        got = self.call(self.dj(), "save_session", name="Friday bench")
        self.assertEqual(got, {"created": "Friday bench", "count": 3})
        self.assertEqual(self.new_lists()[0]["uris"], [a, b, c])
        self.assertEqual(self.new_lists()[0]["description"], "Made by Appy")
        self.assertEqual(self.lib.stale, 1)

    def test_save_session_without_a_name_gets_one(self):
        self.history.add("spotify:track:a", 1.0)
        got = self.call(self.dj(), "save_session")
        self.assertTrue(got["created"])
        self.assertEqual(got["count"], 1)

    def test_nothing_played_yet(self):
        # the history only has what played on Appy's own player: Riff's songs aren't in it
        got = self.call(self.dj(), "save_session")
        self.assertEqual(got, {"error": "I only keep track of what plays on my own player, "
                                        "and nothing has yet."})
        self.assertEqual(self.sp.created(), [])


class SameNameTests(PlaylistTestCase):
    """Seen live: "add this to my qwerty bench test playlist" became a create, and a second
    playlist of that name made every later edit of it ask "more than one"."""

    ASK = ("You already have a playlist called Qwerty Bench Test. Should I add this song "
           "to it, or make a new one?")

    def setUp(self):
        super().setUp()
        self.sp.add_list("Qwerty Bench Test")
        self.history.add("spotify:track:a", 1.0)

    def test_create_with_one_of_his_names_asks_and_makes_nothing(self):
        dj = self.dj()
        for name in ("Qwerty Bench Test", "my qwerty bench test playlist", "Qwerty bench-test"):
            with self.subTest(name=name):
                self.assertEqual(self.call(dj, "create", name=name, vibe="chill"), {"ask": self.ASK})
        self.assertEqual(self.sp.created(), [])

    def test_save_session_with_one_of_his_names_asks_and_makes_nothing(self):
        got = self.call(self.dj(), "save_session", name="qwerty bench test")
        self.assertEqual(got, {"ask": self.ASK})
        self.assertEqual(self.sp.created(), [])

    def test_other_names_and_unnamed_ones_are_made(self):
        dj = self.dj()
        self.assertEqual(self.call(dj, "create", name="Qwerty Bench Test 2", vibe="chill", size=3)["created"],
                         "Qwerty Bench Test 2")
        self.assertIn("created", self.call(dj, "create", vibe="chill", size=3))
        self.assertIn("created", self.call(dj, "save_session"))
        self.assertEqual(len(self.sp.created()), 3)

    def test_someone_elses_playlist_of_that_name_is_no_reason_to_ask(self):
        self.sp.add_list("Gym", owner="someone")
        got = self.call(self.dj(), "create", name="Gym", vibe="heavy", size=3)
        self.assertEqual(got["created"], "Gym")


class AddTests(PlaylistTestCase):
    def setUp(self):
        super().setUp()
        self.gym = self.sp.add_list("Gym Mix")
        self.sp.add_list("Gym Classics", owner="someone")
        self.sp.add_list("rock and shit")

    def test_add_to_fuzzy_named_playlist(self):
        got = self.call(self.dj(), "add", name="gym mixx")
        self.assertEqual(got, {"added": "Enter Sandman by Metallica", "playlist": "Gym Mix"})
        self.assertEqual(self.sp.uris(self.gym), [SANDMAN])
        self.assertEqual(self.lib.stale, 1)

    def test_add_by_a_word_of_the_name(self):
        # "add this to my gym playlist": the words he said, when only one of his has them
        self.sp.add_list("Late Night Coding")
        got = self.call(self.dj(), "add", name="my coding playlist")
        self.assertEqual(got["playlist"], "Late Night Coding")

    def test_add_twice_does_not_duplicate(self):
        dj = self.dj()
        self.call(dj, "add", name="Gym Mix")
        got = self.call(dj, "add", name="Gym Mix")
        self.assertEqual(got["added"], "Enter Sandman by Metallica")
        self.assertTrue(got.get("already"))
        self.assertEqual(self.sp.uris(self.gym), [SANDMAN])

    def test_others_playlist_is_a_friendly_no(self):
        got = self.call(self.dj(), "add", name="Gym Classics")
        self.assertIn("Gym Classics", got["error"])
        self.assertEqual([c for c in self.sp.calls if c[0] == "add_to_playlist"], [])

    def test_nothing_playing(self):
        self.sp.now = None
        self.assertEqual(self.call(self.dj(), "add", name="Gym Mix"), {"error": "Nothing's playing."})

    def test_only_songs_go_in(self):
        self.sp.now = playing(uri="spotify:episode:e", title="A podcast", artist="")
        self.assertIn("error", self.call(self.dj(), "add", name="Gym Mix"))
        self.assertEqual(self.sp.uris(self.gym), [])

    def test_unknown_playlist_names_what_was_heard(self):
        got = self.call(self.dj(), "add", name="jazz brunch")
        self.assertEqual(got, {"error": "I couldn't find a playlist called jazz brunch."})
        self.assertEqual([c for c in self.sp.calls if c[0] == "add_to_playlist"], [])

    def test_needs_a_name(self):
        self.assertIn("error", self.call(self.dj(), "add"))

    def adds(self):
        return [c for c in self.sp.calls if c[0] == "add_to_playlist"]

    def test_numbered_series_need_the_right_number(self):
        # Finding 2: "running 2024" must never land in Running 2023
        r23, r24 = self.sp.add_list("Running 2023"), self.sp.add_list("Running 2024")
        dj = self.dj()
        self.assertEqual(self.call(dj, "add", name="running 2024")["playlist"], "Running 2024")
        self.assertEqual(self.sp.uris(r24), [SANDMAN])
        self.assertEqual(self.call(dj, "add", name="running 2025"),
                         {"error": "I couldn't find a playlist called running 2025."})
        self.assertEqual(self.call(dj, "add", name="gym mix 3"),
                         {"error": "I couldn't find a playlist called gym mix 3."})
        self.assertEqual(self.call(dj, "add", name="running"),
                         {"ask": "Which one: Running 2023 or Running 2024?"})
        self.assertEqual(self.sp.uris(r23), [])

    def test_bracketed_duplicates_ask_or_take_the_number(self):
        s23, s24 = self.sp.add_list("Summer (2023)"), self.sp.add_list("Summer (2024)")
        dj = self.dj()
        self.assertEqual(self.call(dj, "add", name="summer"),
                         {"ask": "Which one: Summer (2023) or Summer (2024)?"})
        self.assertEqual(self.adds(), [])
        self.assertEqual(self.call(dj, "add", name="summer 2024")["playlist"], "Summer (2024)")
        self.assertEqual(self.sp.uris(s23), [])

    def test_close_names_ask_instead_of_guessing(self):
        self.sp.add_list("Chill Vibes")
        self.sp.add_list("Chill Vibez")
        got = self.call(self.dj(), "add", name="chill vibe")
        self.assertEqual(got, {"ask": "Which one: Chill Vibes or Chill Vibez?"})
        self.assertEqual(self.adds(), [])

    def test_an_exact_name_wins_over_close_ones(self):
        self.sp.add_list("Gym Mix 2")
        self.assertEqual(self.call(self.dj(), "add", name="gym mix")["playlist"], "Gym Mix")

    def test_generic_words_pick_nothing(self):
        self.sp.add_list("Best of Queen")
        self.sp.add_list("New Finds")
        dj = self.dj()
        for word in ("new", "best", "mix", "songs"):
            with self.subTest(word=word):
                self.assertEqual(self.call(dj, "add", name=word),
                                 {"error": f"I couldn't find a playlist called {word}."})
        self.assertEqual(self.adds(), [])

    def test_not_found_does_not_echo_the_filler(self):
        self.assertEqual(self.call(self.dj(), "add", name="my Jazz Brunch playlist"),
                         {"error": "I couldn't find a playlist called Jazz Brunch."})

    def test_spotify_down_is_one_sentence(self):
        self.sp.fail_list = SpotifyError("I can't reach Spotify right now.")
        self.assertEqual(self.call(self.dj(), "add", name="Gym Mix"),
                         {"error": "I can't reach Spotify right now."})

    def test_logged_out_is_one_sentence(self):
        self.sp.fail_list = SpotifyAuthError("Spotify logged me out. Run appy spotify-login again.")
        self.assertEqual(self.call(self.dj(), "add", name="Gym Mix"),
                         {"error": "Spotify logged me out. Run appy spotify-login again."})

    def test_a_bug_is_still_one_sentence(self):
        self.sp.fail_list = KeyError("id")  # a stand-in bug (the fake raises it on purpose)
        got = self.call(self.dj(), "add", name="Gym Mix")
        self.assertEqual(list(got), ["error"])
        self.assertIn("[music] music_playlist add failed: KeyError: 'id'", self.printed.getvalue())


class NamesPlaylistTests(PlaylistTestCase):
    """DJ.names_playlist: whether words are (about) one of his playlists, from the index,
    for forcing music_playlist on "add this to X" (never Spotify on the turn's path)."""

    def test_close_names_count(self):
        dj = self.dj()
        for words in ("rock and shit", "Rock & shit", "prog and shit", "VULF", "60s cruising", "Plini"):
            with self.subTest(words=words):
                self.assertTrue(dj.names_playlist(words))

    def test_other_lists_do_not(self):
        dj = self.dj()
        for words in ("shopping list", "todo list", "reminders", "calendar", "notes", "oven",
                      "list", "", "70s cruising"):
            with self.subTest(words=words):
                self.assertFalse(dj.names_playlist(words))
        self.assertEqual(self.sp.calls, [])  # the index only

    def test_never_raises(self):
        dj = self.dj()
        self.lib.playlists = lambda: 1 / 0
        self.assertFalse(dj.names_playlist("rock and shit"))
        self.assertFalse(DJ(FakeRiff(), self.sp, sleep=lambda s: None).names_playlist("rock and shit"))


class RemoveTests(PlaylistTestCase):
    def setUp(self):
        super().setUp()
        self.rock = self.sp.add_list("rock and shit", [SANDMAN, "spotify:track:other"])
        self.mine = self.sp.add_list("Heavy Hitters", [SANDMAN], description="Made by Appy")

    def removes(self):
        return [c for c in self.sp.calls if c[0] == "remove_from_playlist"]

    def test_remove_from_tudors_needs_confirm(self):
        dj = self.dj()
        got = self.call(dj, "remove", name="rock and shit")
        self.assertEqual(got, {"confirm": "Remove Enter Sandman by Metallica from rock and shit?"})
        self.assertEqual(self.removes(), [])
        self.assertEqual(self.lib.stale, 0)
        dj.new_turn()  # Tudor said yes: his next message
        got = self.call(dj, "remove", name="rock and shit", confirm=True)
        self.assertEqual(got, {"removed": "Enter Sandman by Metallica", "playlist": "rock and shit"})
        self.assertEqual(self.sp.uris(self.rock), ["spotify:track:other"])
        self.assertEqual(self.lib.stale, 1)

    def test_a_yes_in_the_same_turn_asks_again(self):
        # the agent allows several tool rounds per turn: remove -> confirm -> remove(confirm)
        # in one turn is the model answering for Tudor, not Tudor saying yes
        dj = self.dj()
        dj.new_turn()
        self.call(dj, "remove", name="rock and shit")
        for _ in range(2):
            got = self.call(dj, "remove", name="rock and shit", confirm=True)
            self.assertEqual(got, {"confirm": "Remove Enter Sandman by Metallica from rock and shit?"})
        self.assertEqual(self.removes(), [])
        self.assertEqual(self.lib.stale, 0)
        dj.new_turn()  # the question still stands for his real answer
        got = self.call(dj, "remove", name="rock and shit", confirm=True)
        self.assertEqual(got["removed"], "Enter Sandman by Metallica")

    def test_remove_from_appys_without_confirm(self):
        got = self.call(self.dj(), "remove", name="heavy hitters")
        self.assertEqual(got, {"removed": "Enter Sandman by Metallica", "playlist": "Heavy Hitters"})
        self.assertEqual(self.sp.uris(self.mine), [])

    def test_confirm_without_asking_first_asks(self):
        # the model must not skip the question: a yes only counts after it was asked
        got = self.call(self.dj(), "remove", name="rock and shit", confirm=True)
        self.assertEqual(got, {"confirm": "Remove Enter Sandman by Metallica from rock and shit?"})
        self.assertEqual(self.removes(), [])

    def test_yes_removes_the_song_that_was_asked_about(self):
        dj = self.dj()
        self.call(dj, "remove", name="rock and shit")
        self.sp.now = playing(uri="spotify:track:other", title="Other", artist="Someone")  # song moved on
        dj.new_turn()
        got = self.call(dj, "remove", name="rock and shit", confirm=True)
        self.assertEqual(got["removed"], "Enter Sandman by Metallica")
        self.assertEqual(self.sp.uris(self.rock), ["spotify:track:other"])

    def test_a_stale_question_is_asked_again(self):
        clock = Clock(1000.0)
        dj = self.dj(clock=clock)
        self.call(dj, "remove", name="rock and shit")
        clock.now += 600
        dj.new_turn()
        got = self.call(dj, "remove", name="rock and shit", confirm=True)
        self.assertIn("confirm", got)
        self.assertEqual(self.removes(), [])

    def test_another_playlist_action_cancels_the_question(self):
        # Finding 5: a "yes" to something else must not remove the song
        self.sp.add_list("Gym Mix")
        dj = self.dj()
        self.call(dj, "remove", name="rock and shit")
        self.call(dj, "add", name="Gym Mix")
        dj.new_turn()
        got = self.call(dj, "remove", name="rock and shit", confirm=True)
        self.assertEqual(got, {"confirm": "Remove Enter Sandman by Metallica from rock and shit?"})
        self.assertEqual(self.removes(), [])

    def test_another_tool_cancels_the_question(self):
        import tools
        tools.set_dj(self.dj())
        self.addCleanup(tools.set_dj, None)
        self.addCleanup(tools.reset_mode)
        ask = json.dumps({"action": "remove", "name": "rock and shit"})
        yes = json.dumps({"action": "remove", "name": "rock and shit", "confirm": True})
        self.results.append(tools.run_tool("music_playlist", ask))
        tools.new_turn()
        tools.run_tool("set_mode", json.dumps({"mode": "focus"}))
        got = tools.run_tool("music_playlist", yes)
        self.results.append(got)
        self.assertIn("confirm", json.loads(got))
        self.assertEqual(self.removes(), [])
        # asked, then answered on his next message with nothing in between: removed
        tools.new_turn()
        self.results.append(tools.run_tool("music_playlist", yes))
        self.assertEqual(len(self.removes()), 1)

    def test_remove_asks_which_one_too(self):
        self.sp.add_list("Metal 2023", [SANDMAN])
        self.sp.add_list("Metal 2024", [SANDMAN])
        got = self.call(self.dj(), "remove", name="metal", confirm=True)
        self.assertEqual(got, {"ask": "Which one: Metal 2023 or Metal 2024?"})
        self.assertEqual(self.removes(), [])

    def test_not_in_the_playlist(self):
        self.sp.now = playing(uri="spotify:track:nope", title="Nope", artist="Nobody")
        got = self.call(self.dj(), "remove", name="rock and shit")
        self.assertEqual(got, {"error": "Nope by Nobody isn't in rock and shit."})

    def test_others_playlist_is_a_friendly_no(self):
        self.sp.add_list("Their Mix", [SANDMAN], owner="someone")
        got = self.call(self.dj(), "remove", name="Their Mix", confirm=True)
        self.assertIn("Their Mix", got["error"])
        self.assertEqual(self.removes(), [])


class ActionTests(PlaylistTestCase):
    def test_unknown_action(self):
        self.assertIn("error", self.call(self.dj(), "shuffle"))

    def test_without_playlists_set_up(self):
        dj = DJ(FakeRiff(), self.sp, sleep=lambda s: None)
        raw = dj.music_playlist("create", vibe="heavy")
        self.assertIn("error", json.loads(raw))

    def test_without_spotify(self):
        dj = DJ(FakeRiff(), None, sleep=lambda s: None)
        self.assertEqual(json.loads(dj.music_playlist("create", vibe="heavy")),
                         {"error": "Spotify isn't logged in. Run appy spotify-login."})

    def test_size_is_sane(self):
        dj = self.dj()
        real, asked = self.picker.pick, []

        def pick(vibes, n, seed=None, exclude=()):
            asked.append(n)
            return real(vibes, min(n, 3), seed, exclude)
        self.picker.pick = pick
        for size, want in (("lots", 25), (None, 25), (0, 1), (-3, 1), (7.9, 7), ("4", 4), (10_000, 100)):
            with self.subTest(size=size):
                asked.clear()
                self.call(dj, "create", vibe="heavy", size=size)
                self.assertEqual(asked, [want])


class HistoryTests(unittest.TestCase):
    def test_play_order_and_unique(self):
        h = History()
        for uri, at in (("a", 1.0), ("b", 2.0), ("a", 3.0), ("c", 4.0)):
            h.add(uri, at)
        self.assertEqual(h.tracks(), ["a", "b", "a", "c"])
        self.assertEqual(h.unique(), ["a", "b", "c"])
        self.assertEqual(h.tracks(since=2.5), ["a", "c"])
        self.assertEqual(h.unique(since=2.0), ["b", "a", "c"])

    def test_thread_safe(self):
        h = History()

        def feed(k):
            for i in range(500):
                h.add(f"{k}-{i}", float(i))
        threads = [threading.Thread(target=feed, args=(k,)) for k in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(h.tracks()), 2000)


if __name__ == "__main__":
    unittest.main()
