"""Spotify Web API client, against httpx.MockTransport."""
import json
import unittest
from urllib.parse import parse_qs

import httpx

from spotify import Spotify, SpotifyError
from spotify_auth import SpotifyAuthError
from tests.fakes import capture_stdout


class FakeTokens:
    def __init__(self, tokens=("T1", "T2", "T3")):
        self.tokens = list(tokens)
        self.invalidated = 0

    def access_token(self):
        return self.tokens[0]

    def invalidate(self):
        self.invalidated += 1
        self.tokens.pop(0)


class Api:
    """Routes (method, path) to a handler returning (status, json-or-None)."""

    def __init__(self, routes):
        self.routes = routes
        self.requests: list[httpx.Request] = []

    def __call__(self, request):
        self.requests.append(request)
        handler = self.routes[(request.method, request.url.path)]
        status, body = handler(request) if callable(handler) else handler
        if body is None:
            return httpx.Response(status)
        return httpx.Response(status, json=body)


def client(routes, tokens=None):
    api = Api(routes)
    http = httpx.Client(transport=httpx.MockTransport(api), base_url="https://api.spotify.com/v1")
    return Spotify(tokens or FakeTokens(), http=http, sleep=lambda s: None), api


TRACK = {"name": "Hello", "uri": "spotify:track:h", "artists": [{"name": "Adele"}],
         "album": {"uri": "spotify:album:25"}}


class SearchTests(unittest.TestCase):
    def test_search_track_returns_name_artist_uri(self):
        sp, api = client({("GET", "/v1/search"): (200, {"tracks": {"items": [TRACK]}})})
        self.assertEqual(sp.search("hello", "track"),
                         [{"name": "Hello", "uri": "spotify:track:h", "artist": "Adele",
                           "artists": ["Adele"], "album_uri": "spotify:album:25"}])
        q = parse_qs(api.requests[0].url.query.decode())
        self.assertEqual(q["q"], ["hello"])
        self.assertEqual(q["type"], ["track"])
        self.assertEqual(q["limit"], ["5"])
        self.assertEqual(api.requests[0].headers["authorization"], "Bearer T1")

    def test_search_playlist_has_owner_and_skips_nulls(self):
        body = {"playlists": {"items": [None, {"name": "Gym", "uri": "spotify:playlist:g",
                                               "owner": {"display_name": "someone"}}]}}
        sp, _ = client({("GET", "/v1/search"): (200, body)})
        self.assertEqual(sp.search("gym", "playlist"),
                         [{"name": "Gym", "uri": "spotify:playlist:g", "owner": "someone"}])

    def test_search_artist(self):
        body = {"artists": {"items": [{"name": "Radiohead", "uri": "spotify:artist:r"}]}}
        sp, _ = client({("GET", "/v1/search"): (200, body)})
        self.assertEqual(sp.search("radiohead", "artist"),
                         [{"name": "Radiohead", "uri": "spotify:artist:r"}])


class LibraryTests(unittest.TestCase):
    def test_my_playlists_follows_next_pages(self):
        pages = {
            "0": {"items": [{"name": "A", "uri": "spotify:playlist:a"}],
                  "next": "https://api.spotify.com/v1/me/playlists?offset=1&limit=50"},
            "1": {"items": [{"name": "B", "uri": "spotify:playlist:b"}], "next": None},
        }

        def handler(req):
            return 200, pages[parse_qs(req.url.query.decode()).get("offset", ["0"])[0]]

        sp, api = client({("GET", "/v1/me/playlists"): handler})
        self.assertEqual(sp.my_playlists(), [{"name": "A", "uri": "spotify:playlist:a"},
                                             {"name": "B", "uri": "spotify:playlist:b"}])
        self.assertEqual(len(api.requests), 2)

    def test_liked_tracks_pages_to_limit(self):
        def handler(req):
            q = parse_qs(req.url.query.decode())
            offset, limit = int(q["offset"][0]), int(q["limit"][0])
            items = [{"track": {"uri": f"spotify:track:{offset + i}"}} for i in range(limit)]
            return 200, {"items": items, "next": "more"}

        sp, api = client({("GET", "/v1/me/tracks"): handler})
        uris = sp.liked_tracks(100)
        self.assertEqual(len(uris), 100)
        self.assertEqual(uris[0], "spotify:track:0")
        self.assertEqual(uris[-1], "spotify:track:99")
        self.assertEqual(len(api.requests), 2)

    def test_music_vocabulary_lists_liked_artists_by_count_then_playlists(self):
        def tracks(req):
            items = [{"track": {"uri": f"spotify:track:{i}", "artists": [{"name": name}]}}
                     for i, name in enumerate(["Prince", "Kiss", "Prince", "Radiohead", "Prince", "Kiss"])]
            return 200, {"items": items, "next": None}

        sp, _ = client({("GET", "/v1/me/tracks"): tracks,
                        ("GET", "/v1/me/playlists"): (200, {"items": [{"name": "Gym", "uri": "u"}],
                                                            "next": None})})
        self.assertEqual(sp.music_vocabulary(), ["Prince", "Kiss", "Radiohead", "Gym"])

    def test_music_vocabulary_keeps_room_for_playlists(self):
        # 50 liked artists must not crowd out the playlist names
        def tracks(req):
            items = [{"track": {"uri": f"spotify:track:{i}", "artists": [{"name": f"Artist {i}"}]}}
                     for i in range(50)]
            return 200, {"items": items, "next": None}

        sp, _ = client({("GET", "/v1/me/tracks"): tracks,
                        ("GET", "/v1/me/playlists"): (200, {"items": [{"name": f"List {i}", "uri": "u"}
                                                                      for i in range(15)], "next": None})})
        names = sp.music_vocabulary()
        self.assertEqual(len(names), 40)
        self.assertEqual(names[:30], [f"Artist {i}" for i in range(30)])
        self.assertEqual(names[30:], [f"List {i}" for i in range(10)])

    def test_user_id_is_cached(self):
        sp, api = client({("GET", "/v1/me"): (200, {"id": "tudor"})})
        self.assertEqual(sp.user_id(), "tudor")
        self.assertEqual(sp.user_id(), "tudor")
        self.assertEqual(len(api.requests), 1)

    def test_devices(self):
        body = {"devices": [{"id": "d1", "name": "Riff", "is_active": False, "type": "Computer"}]}
        sp, _ = client({("GET", "/v1/me/player/devices"): (200, body)})
        self.assertEqual(sp.devices(), [{"id": "d1", "name": "Riff", "is_active": False}])


class PlaybackTests(unittest.TestCase):
    def test_play_sends_device_and_body(self):
        sp, api = client({("PUT", "/v1/me/player/play"): (204, None)})
        sp.play("abc", context_uri="spotify:playlist:g")
        sp.play("abc", uris=["spotify:track:h"])
        sp.play(None, uris=["spotify:track:h"])
        first, second, third = api.requests
        self.assertEqual(first.url.params["device_id"], "abc")
        self.assertEqual(json.loads(first.content), {"context_uri": "spotify:playlist:g"})
        self.assertEqual(json.loads(second.content), {"uris": ["spotify:track:h"]})
        self.assertNotIn("device_id", third.url.params)

    def test_play_from_a_track_in_its_album(self):
        # spotifyd can't play a bare track (no context), so tracks start inside their album
        sp, api = client({("PUT", "/v1/me/player/play"): (204, None)})
        sp.play("abc", context_uri="spotify:album:25", offset_uri="spotify:track:h")
        self.assertEqual(json.loads(api.requests[0].content),
                         {"context_uri": "spotify:album:25", "offset": {"uri": "spotify:track:h"}})

    def test_server_errors_are_retried_once(self):
        answers = [(502, {"error": {"status": 502}}), (204, None)]
        sp, api = client({("PUT", "/v1/me/player/play"): lambda req: answers.pop(0)})
        sp.play("abc", uris=["spotify:track:h"])
        self.assertEqual(len(api.requests), 2)

    def test_queue_and_shuffle(self):
        sp, api = client({("POST", "/v1/me/player/queue"): (204, None),
                          ("PUT", "/v1/me/player/shuffle"): (204, None)})
        sp.queue("spotify:track:h", "abc")
        sp.shuffle(True, "abc")
        self.assertEqual(api.requests[0].url.params["uri"], "spotify:track:h")
        self.assertEqual(api.requests[0].url.params["device_id"], "abc")
        self.assertEqual(api.requests[1].url.params["state"], "true")

    def test_401_refreshes_once_then_retries(self):
        seen = []

        def handler(req):
            seen.append(req.headers["authorization"])
            return (401, {"error": {"status": 401}}) if len(seen) == 1 else (204, None)

        tokens = FakeTokens()
        sp, _ = client({("PUT", "/v1/me/player/play"): handler}, tokens)
        sp.play("abc", uris=["spotify:track:h"])
        self.assertEqual(seen, ["Bearer T1", "Bearer T2"])
        self.assertEqual(tokens.invalidated, 1)

    def test_second_401_is_an_auth_error(self):
        tokens = FakeTokens()
        tokens.forgotten = 0
        tokens.forget = lambda: setattr(tokens, "forgotten", tokens.forgotten + 1)
        sp, _ = client({("GET", "/v1/me"): (401, {"error": {"status": 401}})}, tokens)
        with self.assertRaises(SpotifyAuthError):
            sp.user_id()
        self.assertEqual(tokens.forgotten, 1)  # re-read the file next time


class PlaylistWriteTests(unittest.TestCase):
    """Spotify retired /playlists/{id}/tracks (403 for everything, seen live): items it is."""

    def setUp(self):
        capture_stdout(self)  # "[music] playlists are created with ..."

    def test_create_playlist_on_me(self):
        sp, api = client({("POST", "/v1/me/playlists"): (201, {"id": "p1", "uri": "spotify:playlist:p1",
                                                               "name": "Heavy"})})
        self.assertEqual(sp.create_playlist("Heavy", "Made by Appy"),
                         {"id": "p1", "uri": "spotify:playlist:p1"})
        self.assertEqual(json.loads(api.requests[0].content),
                         {"name": "Heavy", "description": "Made by Appy", "public": False})
        self.assertEqual(sp.create_endpoint, "/me/playlists")

    def test_create_falls_back_to_the_user_path_once(self):
        for status in (404, 405):
            with self.subTest(status=status):
                sp, api = client({("POST", "/v1/me/playlists"): (status, {"error": {"status": status}}),
                                  ("GET", "/v1/me"): (200, {"id": "tudor"}),
                                  ("POST", "/v1/users/tudor/playlists"): (201, {"id": "p2", "uri": "spotify:playlist:p2"})})
                self.assertEqual(sp.create_playlist("A", "Made by Appy", public=True)["id"], "p2")
                self.assertEqual(json.loads(api.requests[-1].content)["public"], True)
                self.assertEqual(sp.create_endpoint, "/users/tudor/playlists")
                sp.create_playlist("B", "Made by Appy")  # straight to the one that works
                self.assertEqual([r.url.path for r in api.requests],
                                 ["/v1/me/playlists", "/v1/me", "/v1/users/tudor/playlists",
                                  "/v1/users/tudor/playlists"])

    def test_create_other_errors_are_not_retried(self):
        sp, api = client({("POST", "/v1/me/playlists"): (403, {"error": {"status": 403}})})
        with self.assertRaises(SpotifyError):
            sp.create_playlist("A", "Made by Appy")
        self.assertEqual(len(api.requests), 1)

    def test_create_without_an_id_is_an_error(self):
        sp, _ = client({("POST", "/v1/me/playlists"): (201, {})})
        with self.assertRaises(SpotifyError):
            sp.create_playlist("A", "Made by Appy")

    def test_add_posts_items_in_hundreds(self):
        sp, api = client({("POST", "/v1/playlists/p1/items"): (201, {"snapshot_id": "s"})})
        uris = [f"spotify:track:{i}" for i in range(150)]
        sp.add_to_playlist("p1", uris)
        self.assertEqual([json.loads(r.content) for r in api.requests],
                         [{"uris": uris[:100]}, {"uris": uris[100:]}])
        sp.add_to_playlist("p1", [])
        self.assertEqual(len(api.requests), 2)

    def test_add_at_a_position(self):
        sp, api = client({("POST", "/v1/playlists/p1/items"): (201, {"snapshot_id": "s"})})
        uris = [f"spotify:track:{i}" for i in range(150)]
        sp.add_to_playlist("p1", uris, position=12)
        self.assertEqual([json.loads(r.content) for r in api.requests],
                         [{"uris": uris[:100], "position": 12}, {"uris": uris[100:], "position": 112}])

    def test_search_track_lists_every_artist(self):
        feat = {**TRACK, "name": "Timber", "artists": [{"name": "Pitbull"}, {"name": "Kesha"}]}
        sp, _ = client({("GET", "/v1/search"): (200, {"tracks": {"items": [feat]}})})
        hit = sp.search("timber", "track")[0]
        self.assertEqual((hit["artist"], hit["artists"]), ("Pitbull", ["Pitbull", "Kesha"]))

    def test_remove_deletes_items(self):
        sp, api = client({("DELETE", "/v1/playlists/p1/items"): (200, {"snapshot_id": "s"})})
        sp.remove_from_playlist("p1", ["spotify:track:a", "spotify:track:b"])
        self.assertEqual(json.loads(api.requests[0].content),
                         {"items": [{"uri": "spotify:track:a"}, {"uri": "spotify:track:b"}]})

    def test_remove_falls_back_to_the_old_body_once(self):
        def handler(req):
            body = json.loads(req.content)
            return (200, {"snapshot_id": "s"}) if "tracks" in body else (400, {"error": {"status": 400}})

        sp, api = client({("DELETE", "/v1/playlists/p1/items"): handler})
        sp.remove_from_playlist("p1", ["spotify:track:a"])
        sp.remove_from_playlist("p1", ["spotify:track:b"])
        self.assertEqual([json.loads(r.content) for r in api.requests],
                         [{"items": [{"uri": "spotify:track:a"}]}, {"tracks": [{"uri": "spotify:track:a"}]},
                          {"tracks": [{"uri": "spotify:track:b"}]}])

    def test_remove_still_failing_raises(self):
        sp, _ = client({("DELETE", "/v1/playlists/p1/items"): (400, {"error": {"status": 400}})})
        with self.assertRaises(SpotifyError):
            sp.remove_from_playlist("p1", ["spotify:track:a"])

    def test_replace_puts_the_first_hundred_then_adds(self):
        sp, api = client({("PUT", "/v1/playlists/p1/items"): (200, {"snapshot_id": "s"}),
                          ("POST", "/v1/playlists/p1/items"): (201, {"snapshot_id": "s"})})
        uris = [f"spotify:track:{i}" for i in range(120)]
        sp.replace_playlist("p1", uris)
        self.assertEqual([(r.method, json.loads(r.content)) for r in api.requests],
                         [("PUT", {"uris": uris[:100]}), ("POST", {"uris": uris[100:]})])
        sp.replace_playlist("p1", [])  # empties it
        self.assertEqual(json.loads(api.requests[-1].content), {"uris": []})

    def test_currently_playing(self):
        # GET /me/player: as currently-playing, plus the device it's on (music_dislike
        # trusts it only on Appy's own player)
        body = {"is_playing": True, "progress_ms": 1234,
                "device": {"id": "d1", "name": "Appy", "is_active": True},
                "context": {"uri": "spotify:playlist:r"},
                "item": {"type": "track", "uri": "spotify:track:h", "name": "Under Pressure",
                         "artists": [{"name": "Queen"}, {"name": "David Bowie"}],
                         "album": {"name": "Hot Space"}}}
        sp, _ = client({("GET", "/v1/me/player"): (200, body)})
        self.assertEqual(sp.currently_playing(),
                         {"uri": "spotify:track:h", "context_uri": "spotify:playlist:r",
                          "progress_ms": 1234, "title": "Under Pressure", "artist": "Queen",
                          "artists": ["Queen", "David Bowie"], "album": "Hot Space",
                          "device": "Appy"})

    def test_currently_playing_can_be_quick(self):
        # what's playing on Appy's own player: ~2 s at most, never retried (MPRIS is the
        # fallback), unlike the 8 s and one retry other calls get
        seen = []

        def bad_gateway(request):
            seen.append(request.extensions["timeout"])
            return 502, {"error": {"status": 502}}
        sp, api = client({("GET", "/v1/me/player"): bad_gateway})
        with self.assertRaises(SpotifyError):
            sp.currently_playing(timeout=2.0, retry=False)
        self.assertEqual(len(api.requests), 1)
        self.assertEqual(seen[0]["read"], 2.0)
        with self.assertRaises(SpotifyError):
            sp.currently_playing()  # the default: tried again once
        self.assertEqual(len(api.requests), 3)

    def test_currently_playing_timing_out_is_a_spotify_error(self):
        def slow(request):
            raise httpx.ReadTimeout("slow", request=request)
        sp, _ = client({("GET", "/v1/me/player"): slow})
        with self.assertRaises(SpotifyError):
            sp.currently_playing(timeout=2.0, retry=False)

    def test_currently_playing_nothing(self):
        for status, body in ((204, None), (200, {"item": None, "context": None})):
            with self.subTest(status=status):
                sp, _ = client({("GET", "/v1/me/player"): (status, body)})
                self.assertIsNone(sp.currently_playing())

    def test_currently_playing_without_a_context(self):
        body = {"progress_ms": 0, "context": None, "item": {"uri": "spotify:track:h", "name": "Hello"}}
        sp, _ = client({("GET", "/v1/me/player"): (200, body)})
        self.assertEqual(sp.currently_playing()["context_uri"], None)
        self.assertEqual(sp.currently_playing()["artist"], "")
        self.assertEqual((sp.currently_playing()["device"], sp.currently_playing()["album"]), ("", ""))

    def test_insufficient_scope_asks_for_the_login(self):
        sp, _ = client({("POST", "/v1/playlists/p1/items"): (
            403, {"error": {"status": 403, "message": "Insufficient client scope"}})})
        with self.assertRaises(SpotifyError) as ctx:
            sp.add_to_playlist("p1", ["spotify:track:a"])
        self.assertEqual(str(ctx.exception), "I need one more Spotify permission: run appy spotify-login.")
        self.assertEqual(ctx.exception.status, 403)

    def test_errors_carry_the_status(self):
        sp, _ = client({("POST", "/v1/playlists/p1/items"): (404, {"error": {"status": 404}})})
        with self.assertRaises(SpotifyError) as ctx:
            sp.add_to_playlist("p1", ["spotify:track:a"])
        self.assertEqual(ctx.exception.status, 404)

    def test_writes_that_add_are_never_retried(self):
        # Finding 3: a 5xx after a POST may have happened anyway; a retry could make a
        # second playlist, add a song twice or queue it twice
        bad = (502, {"error": {"status": 502}})
        for name, path, call in (
                ("create", ("POST", "/v1/me/playlists"), lambda sp: sp.create_playlist("A", "Made by Appy")),
                ("add", ("POST", "/v1/playlists/p1/items"), lambda sp: sp.add_to_playlist("p1", ["spotify:track:a"])),
                ("queue", ("POST", "/v1/me/player/queue"), lambda sp: sp.queue("spotify:track:a", "d"))):
            with self.subTest(name=name):
                sp, api = client({path: bad})
                with self.assertRaises(SpotifyError):
                    call(sp)
                self.assertEqual(len(api.requests), 1)

    def test_writes_that_set_are_retried(self):
        for method, call in (("PUT", lambda sp: sp.replace_playlist("p1", ["spotify:track:a"])),
                             ("DELETE", lambda sp: sp.remove_from_playlist("p1", ["spotify:track:a"]))):
            with self.subTest(method=method):
                answers = [(502, {"error": {"status": 502}}), (200, {"snapshot_id": "s"})]
                sp, api = client({(method, "/v1/playlists/p1/items"): lambda req: answers.pop(0)})
                call(sp)
                self.assertEqual(len(api.requests), 2)

    def test_scopes_come_from_the_token_store(self):
        tokens = FakeTokens()
        tokens.granted_scopes = lambda: {"a"}
        tokens.missing_scopes = lambda: {"b"}
        sp, _ = client({}, tokens)
        self.assertEqual(sp.granted_scopes(), {"a"})
        self.assertEqual(sp.missing_scopes(), {"b"})


class ErrorMappingTests(unittest.TestCase):
    def check(self, status, body, expected, path=("PUT", "/v1/me/player/play"), **play):
        sp, _ = client({path: (status, body)})
        with self.assertRaises(SpotifyError) as ctx:
            sp.play("abc", **(play or {"uris": ["spotify:track:h"]}))
        self.assertEqual(str(ctx.exception), expected)

    def test_error_mapping(self):
        cases = [
            (403, {"error": {"status": 403, "reason": "PREMIUM_REQUIRED"}}, {},
             "Spotify needs Premium for that."),
            (403, {"error": {"status": 403, "message": "Forbidden"}},
             {"context_uri": "spotify:playlist:37i9dQZF1DXcBWIGoYBM5M"},
             "Spotify won't let me play that one."),
            (404, {"error": {"status": 404, "reason": "NO_ACTIVE_DEVICE"}}, {},
             "Riff isn't showing up on Spotify."),
            (429, {"error": {"status": 429}}, {},
             "Spotify's rate-limiting me, try again in a moment."),
        ]
        for status, body, play, expected in cases:
            with self.subTest(status=status, expected=expected):
                self.check(status, body, expected, **play)

    def test_network_down(self):
        def boom(request):
            raise httpx.ConnectError("no route")

        http = httpx.Client(transport=httpx.MockTransport(boom), base_url="https://api.spotify.com/v1")
        with self.assertRaises(SpotifyError) as ctx:
            Spotify(FakeTokens(), http=http, sleep=lambda s: None).devices()
        self.assertEqual(str(ctx.exception), "I can't reach Spotify right now.")

    def test_other_errors_are_generic(self):
        sp, _ = client({("GET", "/v1/me/player/devices"): (500, {"error": {"status": 500}})})
        with self.assertRaises(SpotifyError) as ctx:
            sp.devices()
        self.assertEqual(str(ctx.exception), "Spotify had a problem (500).")


if __name__ == "__main__":
    unittest.main()
