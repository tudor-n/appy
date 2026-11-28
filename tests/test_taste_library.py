"""The library index: liked songs plus every playlist, merged and cached."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

import httpx

from spotify import Spotify, SpotifyError, SpotifyRateLimited
from spotify_auth import SpotifyAuthError
from taste.library import Library
from tests.test_spotify import Api, FakeTokens


def track(n, artist="Adele", album="25"):
    return {"type": "track", "uri": f"spotify:track:{n}", "name": f"Song {n}",
            "artists": [{"name": artist}], "album": {"name": album, "uri": f"spotify:album:{album}"}}


def playlist(pid, name, owner="tudor", description=""):
    return {"id": pid, "name": name, "uri": f"spotify:playlist:{pid}",
            "owner": {"id": owner}, "description": description}


def routes(liked, playlists, contents):
    r = {
        ("GET", "/v1/me"): (200, {"id": "tudor"}),
        ("GET", "/v1/me/tracks"): (200, {"items": [{"track": t} for t in liked], "next": None}),
        ("GET", "/v1/me/playlists"): (200, {"items": playlists, "next": None}),
    }
    for pid, items in contents.items():
        r[("GET", f"/v1/playlists/{pid}/items")] = (200, {"items": items, "next": None})
    return r


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "library.json"
        self.now = 1000.0

    def library(self, r):
        api = Api(r)
        http = httpx.Client(transport=httpx.MockTransport(api),
                            base_url="https://api.spotify.com/v1")
        sp = Spotify(FakeTokens(), http=http, sleep=lambda s: None, limits_path=None)
        return Library(self.path, spotify=sp, clock=lambda: self.now), api

    def test_build_merges_liked_and_playlists(self):
        lib, _ = self.library(routes(
            [track(1), track(2)],
            [playlist("a", "Road"), playlist("b", "Gym")],
            {"a": [{"track": track(1)}], "b": [{"track": track(1)}, {"track": track(3)}]}))
        lib.build()
        by = {t.uri: t for t in lib.tracks()}
        self.assertEqual(len(by), 3)
        one = by["spotify:track:1"]
        self.assertTrue(one.liked)
        self.assertEqual(sorted(one.playlists), ["Gym", "Road"])
        self.assertFalse(by["spotify:track:3"].liked)
        self.assertEqual(one.label, "Song 1 by Adele")
        self.assertEqual(lib.by_uri("spotify:track:2").title, "Song 2")
        self.assertIsNone(lib.by_uri("spotify:track:nope"))

    def test_skips_null_local_and_episode_items(self):
        items = [None, {"track": None}, {"track": {**track(9), "is_local": True}},
                 {"track": {**track(8), "type": "episode"}}, {"item": track(7)},
                 {"track": track(6)}]
        lib, _ = self.library(routes([], [playlist("a", "Mix")], {"a": items}))
        lib.build()
        self.assertEqual(sorted(t.uri for t in lib.tracks()),
                         ["spotify:track:6", "spotify:track:7"])

    def test_cache_roundtrip_and_ready(self):
        lib, _ = self.library(routes([track(1)], [playlist("a", "Road")],
                                     {"a": [{"track": track(2)}]}))
        self.assertFalse(lib.ready)
        lib.build()
        self.assertTrue(lib.ready)
        fresh = Library(self.path, clock=lambda: self.now)
        self.assertFalse(fresh.ready)
        self.assertTrue(fresh.load())
        self.assertTrue(fresh.ready)
        self.assertEqual(fresh.tracks(), lib.tracks())
        self.assertEqual(fresh.playlists(), lib.playlists())
        self.assertEqual([f.name for f in Path(self.dir.name).iterdir()], ["library.json"])

    def test_corrupt_cache_rebuilds(self):
        self.path.write_text("{not json")
        lib, _ = self.library(routes([track(1)], [], {}))
        self.assertFalse(lib.load())
        lib.ensure_fresh()
        self.assertEqual([t.uri for t in lib.tracks()], ["spotify:track:1"])
        self.assertEqual(json.loads(self.path.read_text())["tracks"][0]["uri"], "spotify:track:1")

    def test_ensure_fresh_only_when_old(self):
        lib, api = self.library(routes([track(1)], [], {}))
        lib.ensure_fresh()
        calls = len(api.requests)
        self.now += 3600
        lib.ensure_fresh()
        self.assertEqual(len(api.requests), calls)
        self.now += 86400
        lib.ensure_fresh()
        self.assertGreater(len(api.requests), calls)
        calls = len(api.requests)
        lib.mark_stale()
        lib.ensure_fresh()
        self.assertGreater(len(api.requests), calls)

    def test_ensure_fresh_uses_disk_cache(self):
        first, _ = self.library(routes([track(1)], [], {}))
        first.build()
        second, api = self.library(routes([], [], {}))
        self.now += 60
        second.ensure_fresh()
        self.assertEqual(api.requests, [])
        self.assertEqual(len(second.tracks()), 1)

    def test_artists_by_frequency(self):
        lib, _ = self.library(routes(
            [track(1, "Prince"), track(2, "Adele"), track(3, "Adele"), track(4, "Abba")],
            [], {}))
        lib.build()
        self.assertEqual(lib.artists(), ["Adele", "Prince", "Abba"])

    def test_made_by_appy_flag(self):
        lib, _ = self.library(routes([], [
            playlist("a", "Vibe", description="Made by Appy"),
            playlist("b", "Mine"), playlist("c", "Theirs", owner="someone")], {"a": [], "b": [], "c": []}))
        lib.build()
        flags = {p["name"]: (p["owner_is_tudor"], p["made_by_appy"]) for p in lib.playlists()}
        self.assertEqual(flags, {"Vibe": (True, True), "Mine": (True, False),
                                 "Theirs": (False, False)})
        self.assertEqual(lib.playlists()[0]["id"], "a")

    def test_made_by_appy_is_read_like_the_radio_and_playlists_read_it(self):
        # Spotify sends descriptions HTML-escaped; radio.py and playlists.py unescape and strip
        lib, api = self.library(routes([], [
            playlist("a", "Heavy Hitters", description="Made by&#32;Appy "),
            playlist("b", "Mine", description="Made by Appy &amp; Tudor")],
            {"a": [{"track": track(5)}], "b": []}))
        lib.build()
        self.assertEqual([p["made_by_appy"] for p in lib.playlists()], [True, False])
        self.assertEqual(lib.tracks(), [])  # Appy's own: no tracks taken from it

    def test_appys_own_playlists_add_no_tracks(self):
        # Ruling R1: Appy Radio and generated playlists are kept by name (play/add/remove
        # them) but their songs aren't Tudor's taste: they stay out of the index
        lib, api = self.library(routes([track(1)], [
            playlist("r", "Appy Radio", description="Made by Appy"),
            playlist("v", "Heavy Hitters", description="Made by Appy"),
            playlist("m", "Mine")],
            {"r": [{"track": track(5)}], "v": [{"track": track(6)}, {"track": track(7)}],
             "m": [{"track": track(7)}]}))
        lib.build()
        by = {t.uri: t for t in lib.tracks()}
        self.assertEqual(sorted(by), ["spotify:track:1", "spotify:track:7"])
        self.assertEqual(by["spotify:track:7"].playlists, ("Mine",))
        self.assertEqual([p["name"] for p in lib.playlists()], ["Appy Radio", "Heavy Hitters", "Mine"])
        self.assertEqual([p["made_by_appy"] for p in lib.playlists()], [True, True, False])
        read = [r.url.path for r in api.requests if r.url.path.endswith("/items")]
        self.assertEqual(read, ["/v1/playlists/m/items"])

    def test_unreadable_playlists_are_skipped(self):
        r = routes([track(1)], [playlist("a", "Good"), playlist("b", "Locked"),
                                playlist("c", "Gone")], {"a": [{"track": track(2)}]})
        r[("GET", "/v1/playlists/b/items")] = (403, {"error": {"status": 403}})
        r[("GET", "/v1/playlists/c/items")] = (404, {"error": {"status": 404}})
        lib, _ = self.library(r)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            lib.build()
        self.assertEqual(sorted(t.uri for t in lib.tracks()),
                         ["spotify:track:1", "spotify:track:2"])
        self.assertIn("[music] library: skipped Locked (", out.getvalue())
        self.assertIn("[music] library: skipped Gone (", out.getvalue())
        self.assertTrue(lib.ready)

    def test_failed_build_keeps_previous_index(self):
        lib, _ = self.library(routes([track(1)], [], {}))
        lib.build()
        before = self.path.read_text()
        broken, _ = self.library({("GET", "/v1/me"): (200, {"id": "tudor"}),
                                  ("GET", "/v1/me/playlists"): (200, {"items": [], "next": None}),
                                  ("GET", "/v1/me/tracks"): (503, None)})
        broken.load()
        with self.assertRaises(SpotifyError):
            broken.build()
        self.assertEqual(self.path.read_text(), before)
        self.assertEqual([t.uri for t in broken.tracks()], ["spotify:track:1"])

    def test_a_playlist_raising_any_error_is_skipped(self):
        # a logged-out token or a bug in one playlist's items mustn't sink the whole index
        lib, _ = self.library(routes([track(1)], [playlist("a", "Good"), playlist("b", "Odd")],
                                     {"a": [{"track": track(2)}], "b": []}))
        real = lib._spotify.playlist_tracks

        def items(pid):
            if pid == "b":
                raise SpotifyAuthError("Spotify logged me out. Run appy spotify-login again.")
            return real(pid)
        lib._spotify.playlist_tracks = items
        with contextlib.redirect_stdout(io.StringIO()) as out:
            lib.build()
        self.assertEqual(sorted(t.uri for t in lib.tracks()), ["spotify:track:1", "spotify:track:2"])
        self.assertIn("[music] library: skipped Odd (", out.getvalue())
        self.assertEqual([p["name"] for p in lib.playlists()], ["Good", "Odd"])

    def test_a_rate_limit_mid_build_aborts_and_keeps_the_old_index(self):
        # Finding: a 429 on one playlist's items must stop the build, not skip that
        # playlist and keep calling for the rest
        lib, _ = self.library(routes([track(1)], [], {}))
        lib.build()
        before, built_at = self.path.read_text(), lib.built_at
        r = routes([track(1), track(2)], [playlist("a", "Good"), playlist("b", "Limited"),
                                          playlist("c", "After")],
                   {"a": [{"track": track(3)}], "c": [{"track": track(4)}]})
        r[("GET", "/v1/playlists/b/items")] = (429, {"error": {"status": 429}}, {"Retry-After": "3600"})
        limited, api = self.library(r)
        limited.load()
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SpotifyRateLimited):
                limited.build()
        self.assertEqual(self.path.read_text(), before)
        self.assertEqual([t.uri for t in limited.tracks()], ["spotify:track:1"])
        self.assertEqual(limited.built_at, built_at)
        self.assertNotIn("/v1/playlists/c/items", [q.url.path for q in api.requests])

    def test_a_blocked_playlist_list_asks_for_no_liked_songs(self):
        # with playlists blocked, a build stops before paging every liked song
        lib, api = self.library(routes([track(1)], [], {}))
        lib._spotify.my_playlists_full = lambda: (_ for _ in ()).throw(
            SpotifyRateLimited(self.now + 3600, "playlists", now=self.now))
        with self.assertRaises(SpotifyRateLimited):
            lib.build()
        self.assertNotIn("/v1/me/tracks", [q.url.path for q in api.requests])

    def test_mark_stale_during_a_build_is_not_lost(self):
        lib, _ = self.library(routes([track(1)], [playlist("a", "Good")], {"a": []}))
        lib.build()
        self.assertFalse(lib.due())
        real = lib._spotify.my_playlists_full

        def edited_meanwhile():
            lib.mark_stale()  # Appy edits a playlist while the index is being built
            return real()
        lib._spotify.my_playlists_full = edited_meanwhile
        self.now += 60
        lib.build()
        self.assertTrue(lib.due())  # that build may have missed the edit: build again
        lib._spotify.my_playlists_full = real
        lib.build()
        self.assertFalse(lib.due())

    def test_mark_stale_makes_it_due_even_before_the_first_build(self):
        lib, _ = self.library(routes([track(1)], [], {}))
        self.assertTrue(lib.due())
        lib.mark_stale()
        lib.build()
        self.assertFalse(lib.due())
        lib.mark_stale()
        self.assertTrue(lib.due())
        self.assertTrue(lib.ready)  # the old index still serves meanwhile
        self.assertEqual(json.loads(self.path.read_text())["built_at"], 0.0)  # a restart rebuilds


class PlaylistTracksTests(unittest.TestCase):
    def test_follows_next_pages(self):
        def page(request):
            if request.url.params.get("offset") == "1":
                return 200, {"items": [{"track": track(2)}], "next": None}
            return 200, {"items": [{"track": track(1)}],
                         "next": "https://api.spotify.com/v1/playlists/p/items?offset=1"}
        api = Api({("GET", "/v1/playlists/p/items"): page})
        http = httpx.Client(transport=httpx.MockTransport(api),
                            base_url="https://api.spotify.com/v1")
        sp = Spotify(FakeTokens(), http=http, sleep=lambda s: None, limits_path=None)
        self.assertEqual([t["uri"] for t in sp.playlist_tracks("p")],
                         ["spotify:track:1", "spotify:track:2"])


if __name__ == "__main__":
    unittest.main()
