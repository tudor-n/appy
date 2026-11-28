"""Appy Radio: the private playlist the auto-DJ plays from."""
import unittest

from spotify import SpotifyError, SpotifyRateLimited
from taste.library import Track
from taste.radio import TRUST_S, AppyRadio
from tests.fakes import FakePlaylistSpotify, FakeStaleLibrary, capture_stdout


def track(n: int) -> Track:
    return Track(uri=f"spotify:track:t{n}", title=f"Song {n}", artists=(f"Artist {n}",),
                 album="", album_uri="", liked=False, playlists=())


def uris(*ns) -> list[str]:
    return [f"spotify:track:t{n}" for n in ns]


class RadioTests(unittest.TestCase):
    def setUp(self):
        self.printed = capture_stdout(self)
        self.sp = FakePlaylistSpotify()
        self.lib = FakeStaleLibrary()
        self.now = 1000.0
        self.radio = AppyRadio(self.sp, self.lib, clock=lambda: self.now)

    def lists(self) -> int:
        return sum(1 for c in self.sp.calls if c[0] == "my_playlists_full")

    def test_ensure_finds_existing(self):
        self.sp.add_list("Appy Radio", description="Made by Appy", owner="someone")  # not his
        self.sp.add_list("Appy Radio")  # his, but not Appy's
        self.sp.add_list("appy radio", description="Made by Appy")  # not the exact name
        rid = self.sp.add_list("Appy Radio", description="Made by Appy")
        got = self.radio.ensure()
        self.assertEqual(got, {"id": rid, "uri": f"spotify:playlist:{rid}"})
        self.assertEqual(self.radio.context_uri, f"spotify:playlist:{rid}")
        self.assertEqual(self.sp.created(), [])
        self.assertEqual(self.lib.stale, 0)

    def test_ensure_creates_when_missing(self):
        self.assertIsNone(self.radio.context_uri)
        got = self.radio.ensure()
        self.assertEqual(self.sp.created(), [("create_playlist", "Appy Radio", "Made by Appy", False)])
        self.assertEqual(self.sp.lists[got["id"]]["public"], False)
        self.assertEqual(self.lib.stale, 1)
        self.radio.ensure()  # found by name now: never a second one
        self.assertEqual(len(self.sp.created()), 1)

    def test_ensure_recreates_when_deleted(self):
        # Review Focus 3: Tudor deletes Appy Radio mid-session; the cached id 404s
        old = self.sp.add_list("Appy Radio", uris(1), description="Made by Appy")
        self.radio.ensure()
        self.sp.delete(old)
        self.radio.append([track(2)])
        new = self.radio.ensure()["id"]
        self.assertNotEqual(new, old)
        self.assertEqual(len(self.sp.created()), 1)
        self.assertEqual(self.sp.uris(new), uris(2))
        self.assertEqual(self.radio.context_uri, f"spotify:playlist:{new}")

    def test_start_recreates_a_deleted_radio_even_if_its_id_still_works(self):
        # Deleting your own playlist in Spotify only unfollows it: writes to it still
        # succeed, but it's gone from his library, so the next auto-DJ makes a new one
        old = self.sp.add_list("Appy Radio", description="Made by Appy")
        self.radio.ensure()
        self.sp.delete(old, gone=False)
        self.now += TRUST_S  # its id is trusted for TRUST_S after the last find
        self.radio.start(track(1), [track(2)], "dev")
        new = self.radio.ensure()["id"]
        self.assertNotEqual(new, old)
        self.assertEqual(self.sp.uris(new), uris(1, 2))
        self.assertEqual(self.sp.uris(old), [])

    def test_renamed_radio_is_left_alone(self):
        old = self.sp.add_list("Appy Radio", uris(9), description="Made by Appy")
        self.radio.ensure()
        self.sp.lists[old]["name"] = "Soldering"  # Tudor kept it as his own
        self.now += TRUST_S
        self.radio.start(track(1), [], "dev")
        self.assertEqual(self.sp.uris(old), uris(9))
        self.assertEqual(len(self.sp.created()), 1)

    def test_start_replaces_contents_and_plays_at_seed(self):
        rid = self.sp.add_list("Appy Radio", uris(7, 8, 9), description="Made by Appy")
        self.radio.start(track(1), [track(2), track(3)], "dev")
        self.assertEqual(self.sp.uris(rid), uris(1, 2, 3))
        plays = [c for c in self.sp.calls if c[0] == "play"]
        self.assertEqual(plays, [("play", "dev", f"spotify:playlist:{rid}", None, "spotify:track:t1")])
        self.assertEqual(self.lib.stale, 0)  # its songs are already in the index

    def test_start_drops_the_seed_from_upcoming(self):
        rid = self.sp.add_list("Appy Radio", description="Made by Appy")
        self.radio.start(track(1), [track(1), track(2), track(2)], "dev")
        self.assertEqual(self.sp.uris(rid), uris(1, 2))

    def test_append_and_trim(self):
        rid = self.sp.add_list("Appy Radio", uris(*range(54)), description="Made by Appy")
        self.radio.append([track(54), track(55)])
        self.assertEqual(self.sp.uris(rid), uris(*range(56)))
        # t53 is playing: 53 played before it; keep the last 50 of those
        self.sp.now = {"uri": "spotify:track:t53", "context_uri": f"spotify:playlist:{rid}",
                       "progress_ms": 1000}
        self.assertEqual(self.radio.trim(keep=50), 3)
        self.assertEqual(self.sp.uris(rid), uris(*range(3, 56)))
        self.assertEqual(self.radio.trim(keep=50), 0)  # nothing more to do
        self.assertEqual(self.sp.uris(rid), uris(*range(3, 56)))

    def test_trim_never_removes_a_song_still_ahead(self):
        # removing goes by URI (every copy): an old song queued again stays
        rid = self.sp.add_list("Appy Radio", uris(0, 1, 2, 3, 0), description="Made by Appy")
        self.sp.now = {"uri": "spotify:track:t3", "context_uri": f"spotify:playlist:{rid}",
                       "progress_ms": 0}
        self.radio.trim(keep=1)
        self.assertEqual(self.sp.uris(rid), uris(0, 2, 3, 0))

    def test_trim_when_not_playing_the_radio_keeps_the_newest(self):
        rid = self.sp.add_list("Appy Radio", uris(*range(5)), description="Made by Appy")
        self.sp.now = {"uri": "spotify:track:x", "context_uri": "spotify:album:a", "progress_ms": 0}
        self.radio.trim(keep=3)
        self.assertEqual(self.sp.uris(rid), uris(2, 3, 4))

    def test_trim_survives_currently_playing_failing(self):
        rid = self.sp.add_list("Appy Radio", uris(*range(5)), description="Made by Appy")

        def boom():
            raise SpotifyError("I can't reach Spotify right now.")
        self.sp.currently_playing = boom
        self.radio.trim(keep=4)
        self.assertEqual(self.sp.uris(rid), uris(1, 2, 3, 4))

    def test_other_errors_are_not_retried(self):
        rid = self.sp.add_list("Appy Radio", description="Made by Appy")
        self.radio.ensure()

        def down(pid, items):
            raise SpotifyError("I can't reach Spotify right now.")
        self.sp.add_to_playlist = down
        with self.assertRaises(SpotifyError):
            self.radio.append([track(1)])
        self.assertEqual(self.sp.created(), [])
        self.assertEqual(self.radio.ensure()["id"], rid)

    def test_a_403_is_not_a_deleted_radio(self):
        # Finding 4: only a 404 (or being gone from his list) means it was deleted
        rid = self.sp.add_list("Appy Radio", description="Made by Appy")
        self.radio.ensure()

        def forbidden(pid, items):
            raise SpotifyError("Spotify won't let me play that one.", status=403)
        self.sp.add_to_playlist = forbidden
        for _ in range(3):
            with self.assertRaises(SpotifyError):
                self.radio.append([track(1)])
        self.assertEqual(self.sp.created(), [])
        self.assertEqual(self.radio.ensure()["id"], rid)

    def test_several_radios_reuse_one_and_never_make_another(self):
        first = self.sp.add_list("Appy Radio", description="Made by Appy")
        self.sp.add_list("Appy Radio", description="Made by Appy")
        self.assertEqual(self.radio.ensure()["id"], first)
        self.radio.start(track(1), [track(2)], "dev")
        self.assertEqual(AppyRadio(self.sp, self.lib).ensure()["id"], first)  # after a restart too
        self.assertEqual(self.sp.uris(first), uris(1, 2))
        self.assertEqual(self.sp.created(), [])

    def test_a_deleted_one_falls_back_to_another_radio_not_a_new_one(self):
        first = self.sp.add_list("Appy Radio", description="Made by Appy")
        second = self.sp.add_list("Appy Radio", description="Made by Appy")
        self.radio.ensure()
        self.sp.lists[first]["gone"] = True  # 404s, but the list still shows it for a moment
        self.radio.append([track(3)])
        self.assertEqual(self.sp.uris(second), uris(3))
        self.assertEqual(self.sp.created(), [])

    def test_a_just_made_radio_missing_from_the_list_is_kept(self):
        # Spotify's playlist list can lag a moment behind a create
        rid = self.radio.ensure()["id"]
        self.sp.lists[rid]["followed"] = False
        self.assertEqual(self.radio.ensure(refresh=True)["id"], rid)
        self.assertEqual(len(self.sp.created()), 1)

    def test_list_failure_with_a_cached_id_keeps_it(self):
        rid = self.sp.add_list("Appy Radio", description="Made by Appy")
        self.radio.ensure()
        self.sp.fail_list = SpotifyError("I can't reach Spotify right now.")
        self.now += TRUST_S
        self.assertEqual(self.radio.ensure()["id"], rid)
        self.assertEqual(self.sp.created(), [])

    def test_only_start_looks_inside_the_window(self):
        # Finding: every auto-DJ start listed all his playlists. Appends and trims trust the
        # id; a start looks once (the client serves that from its 60 s list) before it
        # replaces what's in the playlist
        rid = self.sp.add_list("Appy Radio", description="Made by Appy")
        self.radio.start(track(1), [track(2)], "dev")
        self.now += TRUST_S - 1
        self.radio.append([track(3)])
        self.radio.trim()
        self.assertEqual(self.lists(), 1)
        self.radio.start(track(4), [track(5)], "dev")
        self.assertEqual(self.lists(), 2)
        self.assertEqual(self.sp.uris(rid), uris(4, 5))

    def test_a_renamed_radio_inside_the_window_is_never_wiped(self):
        # Round 1: a start trusting the id would replace the songs of the playlist Tudor
        # renamed to keep
        old = self.sp.add_list("Appy Radio", uris(9), description="Made by Appy")
        self.radio.start(track(1), [], "dev")
        self.sp.lists[old]["name"] = "Soldering"
        self.now += 60
        self.radio.start(track(2), [track(3)], "dev")
        self.assertEqual(self.sp.uris(old), uris(1))  # his now: left as it was
        new = self.radio.context_uri.rsplit(":", 1)[1]
        self.assertNotEqual(new, old)
        self.assertEqual(self.sp.uris(new), uris(2, 3))
        self.assertEqual(len(self.sp.created()), 1)
        self.assertEqual(self.sp.calls[-1][:3], ("play", "dev", f"spotify:playlist:{new}"))

    def test_a_changed_description_inside_the_window_is_never_wiped(self):
        old = self.sp.add_list("Appy Radio", uris(9), description="Made by Appy")
        self.radio.start(track(1), [], "dev")
        self.sp.lists[old]["description"] = "mine now"
        self.radio.start(track(2), [], "dev")
        self.assertEqual(self.sp.uris(old), uris(1))
        self.assertEqual(len(self.sp.created()), 1)

    def test_a_rate_limited_start_uses_the_known_id(self):
        rid = self.sp.add_list("Appy Radio", description="Made by Appy")
        self.radio.start(track(1), [], "dev")
        self.sp.fail_list = SpotifyRateLimited(self.now + 3600, "playlists", now=self.now)
        self.radio.start(track(2), [], "dev")
        self.assertEqual(self.sp.uris(rid), uris(2))
        self.assertEqual(self.sp.created(), [])

    def test_two_starts_within_a_minute_list_once_over_http(self):
        from tests.test_spotify import client
        listed = {"items": [{"id": "r", "name": "Appy Radio", "uri": "spotify:playlist:r",
                             "owner": {"id": "tudor"}, "description": "Made by Appy"}], "next": None}
        sp, api = client({("GET", "/v1/me"): (200, {"id": "tudor"}),
                          ("GET", "/v1/me/playlists"): (200, listed),
                          ("PUT", "/v1/playlists/r/items"): (200, {"snapshot_id": "s"}),
                          ("PUT", "/v1/me/player/play"): (204, None)}, clock=lambda: self.now)
        radio = AppyRadio(sp, self.lib, clock=lambda: self.now)
        radio.start(track(1), [], "dev")
        self.now += 59
        radio.start(track(2), [], "dev")
        self.assertEqual(sum(1 for r in api.requests if r.url.path == "/v1/me/playlists"), 1)

    def test_a_create_starts_the_trust_window(self):
        self.radio.start(track(1), [], "dev")
        self.radio.append([track(2)])
        self.assertEqual(self.lists(), 1)
        self.assertEqual(len(self.sp.created()), 1)

    def test_ensure_refresh_looks_again(self):
        self.sp.add_list("Appy Radio", description="Made by Appy")
        self.radio.ensure()
        self.radio.ensure(refresh=True)
        self.assertEqual(self.lists(), 2)

    def test_a_404_looks_again_inside_the_window(self):
        old = self.sp.add_list("Appy Radio", description="Made by Appy")
        self.radio.ensure()
        self.sp.delete(old)
        self.radio.append([track(1)])
        self.assertEqual(self.lists(), 2)
        self.assertEqual(len(self.sp.created()), 1)

    def test_rate_limited_list_with_a_known_id_keeps_it(self):
        rid = self.sp.add_list("Appy Radio", description="Made by Appy")
        self.radio.ensure()
        self.now += TRUST_S
        self.sp.fail_list = SpotifyRateLimited(self.now + 3600, "playlists", now=self.now)
        self.assertEqual(self.radio.ensure()["id"], rid)
        self.radio.start(track(1), [], "dev")
        self.assertEqual(self.sp.uris(rid), uris(1))
        self.assertEqual(self.sp.created(), [])

    def test_rate_limited_list_with_no_known_id_raises(self):
        self.sp.fail_list = SpotifyRateLimited(self.now + 3600, "playlists", now=self.now)
        with self.assertRaises(SpotifyRateLimited):
            self.radio.ensure()
        self.assertEqual(self.sp.created(), [])


if __name__ == "__main__":
    unittest.main()
