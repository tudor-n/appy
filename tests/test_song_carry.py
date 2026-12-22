"""The song goes along when the board switches: what's noted, where it goes on, and when it doesn't."""
import json
import unittest

from dj import DJ
from handover import Handover
from riff import MprisPlayer, RiffError
from song_carry import LOST_S, WAIT_S, SongCarry, checked, start_at
from spotify import SpotifyError
from tests.fakes import capture_stdout
from tests.test_dj import FakeRiff, FakeSpotify

CREEP = "spotify:track:creep"
ALBUM = "spotify:album:pablo"


def a_song(**kw):
    return {"uri": CREEP, "context": ALBUM, "title": "Creep", "artist": "Radiohead", "radio": False,
            "playing": True, "position_s": 60.0, "length_s": 240.0, "at": 1000.0, **kw}


class Web(FakeSpotify):
    now, plays = None, None

    def currently_playing(self, timeout=None, retry=True):
        self.calls.append(("now",))
        return self.now

    def play(self, device_id, context_uri=None, uris=None, offset_uri=None, position_ms=0, **kw):
        if self.play_error:
            err, self.play_error = self.play_error, None
            raise err
        self.plays = [*(self.plays or []), (context_uri or uris, offset_uri, position_ms)]


class Side:
    """One Appy: his player, his DJ, his carry and his handover."""

    def __init__(self, case, running=True, auto_dj=None):
        self.case = case
        self.own = FakeRiff(running=running, status="Stopped")
        self.web = Web()
        self.dj = DJ(self.own, self.web, sleep=lambda s: None, own_player=self.own, auto_dj=auto_dj)
        self.waiting, self.touched = False, []
        self.carry = SongCarry(self.dj, [self.own], waiting=lambda: self.waiting, clock=lambda: case.t,
                               touch=lambda: self.touched.append(1), spawn=lambda fn: fn())
        self.handover = Handover(mode=lambda: "normal", effort=lambda: "none")
        self.handover.song = self.carry.export

    def plays(self, position=60.0, **kw):
        self.own._status = "Playing"
        self.own.now = {"uri": CREEP, "title": "Creep", "artist": "Radiohead", "length_s": 240.0,
                        "position_s": position, **kw}
        self.web.now = {"uri": CREEP, "context_uri": ALBUM}
        self.carry.watch()


class CarryTests(unittest.TestCase):
    def setUp(self):
        capture_stdout(self)
        self.t = 1000.0
        self.here, self.there = Side(self), Side(self, running=False)
        self.there.handover.on_song = lambda s: self.there.carry.receive(s, play=True)

    def switch(self):
        self.there.handover.receive(json.loads(json.dumps(self.here.handover.export())))

    def test_it_goes_on_in_its_album_where_it_was(self):
        self.here.plays()
        self.t += 2
        self.switch()
        self.assertEqual(self.there.web.plays, [(ALBUM, CREEP, 62000)])
        self.switch()  # the same document again
        self.assertEqual(len(self.there.web.plays), 1)

    def test_after_a_crash_about_where_it_stopped(self):
        self.here.plays()
        doc = self.here.handover.export()
        self.t += 40 + LOST_S  # played on for 40 s, then he was gone
        self.there.handover.receive(doc)
        self.assertEqual(self.there.web.plays, [(ALBUM, CREEP, 100000)])

    def test_a_paused_song_waits_for_resume(self):
        self.here.plays()
        self.here.own._status = "Paused"
        self.here.carry.watch()
        self.switch()
        self.assertIsNone(self.there.web.plays)
        out = json.loads(self.there.dj.music_control("resume"))
        self.assertEqual((out["title"], self.there.web.plays), ("Creep", [(ALBUM, CREEP, 60000)]))

    def test_nothing_starts_over_what_plays_or_was_asked_for(self):
        self.here.plays()
        self.there.own.running, self.there.own._status = True, "Playing"
        self.switch()
        self.assertIsNone(self.there.web.plays)
        self.there = Side(self, running=False)
        self.there.carry.receive(a_song(), play=False)
        devices = self.there.web.devices

        def asked_meanwhile():
            self.there.dj.asked += 1
            return devices()
        self.there.web.devices = asked_meanwhile
        self.there.carry.take_over(here=True)
        self.assertIsNone(self.there.web.plays)

    def test_with_the_screensaver_on_it_waits_for_him(self):
        for away, plays in ((600, [(ALBUM, CREEP, 60000)]), (WAIT_S + 1, None)):
            side = Side(self, running=False)
            side.carry.receive(a_song(at=self.t), play=False)
            side.carry.take_over(here=False)
            self.assertIsNone(side.web.plays)
            self.t += away
            side.carry.there()
            side.carry.there()
            self.assertEqual(side.web.plays, plays)

    def test_paused_by_the_screensaver_counts_as_playing(self):
        self.here.plays()
        self.here.own._status, self.here.waiting = "Paused", True
        self.here.carry.watch()
        self.t += 600
        self.switch()
        self.assertEqual(self.there.web.plays, [(ALBUM, CREEP, 60000)])

    def test_a_context_that_cant_start_at_a_song(self):
        self.there.web.play_error = SpotifyError("no")
        self.there.carry.receive(a_song(at=self.t), play=True)
        self.assertEqual(self.there.web.plays, [([CREEP], None, 60000)])

    def test_appy_radio_goes_on_with_the_auto_dj(self):
        started = []

        class Radio:
            active = False

            def start(self, seed, vibes, device, position_ms=0):
                started.append((seed.uri, position_ms))
                return seed
        side = Side(self, running=False, auto_dj=Radio())
        side.carry.receive(a_song(at=self.t, radio=True), play=True)
        self.assertEqual((started, side.web.plays), ([(CREEP, 60000)], None))

    def test_the_document_moves_only_when_the_song_does(self):
        self.here.plays()
        for _ in range(5):
            self.t += 3
            self.here.plays(position=self.t - 940)
        self.assertEqual(len(self.here.touched), 1)
        self.here.plays(position=200)  # he jumped in it
        self.assertEqual(len(self.here.touched), 2)
        self.assertEqual(self.here.web.calls.count(("now",)), 1)

    def test_where_to_start(self):
        self.assertEqual(start_at(a_song(), 1005.0), 60.0)
        self.assertEqual(start_at(a_song(position_s=239.0), 1002.0), 235.0)
        self.assertIsNone(start_at(a_song(), 2000.0))  # it ended long ago
        self.assertEqual(start_at(a_song(playing=False), 9000.0), 60.0)
        self.assertIsNone(start_at(a_song(length_s=0), 1700.0))

    def test_only_a_song_is_taken(self):
        self.assertEqual(checked(a_song()), a_song())
        for bad in (None, "x", a_song(uri="spotify:album:x"), a_song(position_s="1"), a_song(at=float("nan")),
                    a_song(playing=1), a_song(length_s=-1)):
            self.assertIsNone(checked(bad))
        self.assertIsNone(checked(a_song(context="http://x"))["context"])
        self.here.handover.receive({"format": 1, "chat": []})  # an Appy from before this


class LoadedTests(unittest.TestCase):
    def player(self, position):
        class Bus:
            bus_name = ""

            def has_owner(self, name):
                return True

            def get(self, prop):
                if prop == "Position" and position is None:
                    raise RiffError("no")
                return {"PlaybackStatus": "Playing", "Position": position,
                        "Metadata": {"mpris:trackid": "/spotify/track/abc", "xesam:title": "Creep",
                                     "xesam:artist": ["Radiohead"], "mpris:length": 240_000_000}}[prop]
        player = MprisPlayer(Bus())
        player._resolve = lambda: "x"
        return player

    def test_from_mpris(self):
        self.assertEqual(self.player(61_500_000).loaded(), {
            "uri": "spotify:track:abc", "title": "Creep", "artist": "Radiohead", "position_s": 61.5,
            "length_s": 240.0, "playing": True})
        self.assertIsNone(self.player(None).loaded()["position_s"])


if __name__ == "__main__":
    unittest.main()
