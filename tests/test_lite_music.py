"""The lite Appy's music: when it runs, the screensaver, the TV's output, and (with a real D-Bus
daemon and a stand-in spotifyd) the way to the player. No Spotify, no sound card."""
import os
import shutil
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import lite as lite_mod
import lite_music
import tools
from riff import RiffError
from lite_music import AWAY_S, RESUME_S, LiteMusic, PrivateBus, tv_output
from player import BackgroundPlayer
from spotify import SpotifyError
from taste.llm import LLMError
from tests.fakes import FakeClient, capture_stdout
from tests.test_dj import FakeRiff, FakeSpotify
from tests.test_lite import LiteCase

ROOT = Path(__file__).resolve().parent.parent


class FakeBackground:
    name, problem = lite_music.DEVICE_NAME, None

    def __init__(self):
        self.calls, self.up = [], False

    def start(self):
        self.calls.append("start")
        self.up = True
        return True

    def stop(self):
        self.calls.append("stop")
        self.up = False

    def running(self):
        return self.up

    def pid(self):
        return 1 if self.up else None


class FakeBus:
    def __init__(self):
        self.up = False

    def start(self):
        self.up = True
        return True

    def stop(self):
        self.up = False


def make(test, spotify=None, own=None, clock=time.monotonic):
    tmp = Path(tempfile.mkdtemp())
    test.addCleanup(shutil.rmtree, tmp)
    test.unmuted = []
    return LiteMusic(FakeClient([]), "m", background=FakeBackground(), bus=FakeBus(), clock=clock, threads=False,
                     spotify=spotify or FakeSpotify(devices=[{"id": "desk", "name": "Appy"},
                                                             {"id": "lab", "name": "Appy lab"}]),
                     own=own or FakeRiff(status="Paused"), before_start=lambda: test.unmuted.append(1),
                     paths={"library": tmp / "library.json", "tags": tmp / "tags.json"})


class RunningTests(unittest.TestCase):
    def setUp(self):
        capture_stdout(self)
        self.t = 100.0
        self.own = FakeRiff(status="Playing", now={"title": "Creep", "artist": "Radiohead"})
        self.music = make(self, own=self.own, clock=lambda: self.t)

    def test_only_while_the_board_is_his(self):
        self.assertEqual(self.music.background.calls, [])
        self.music.wake()
        self.music.wake()
        self.assertEqual((self.music.background.calls, self.music.bus.up, self.unmuted), (["start"], True, [1]))
        self.music.sleep()
        self.assertEqual((self.music.background.calls, self.music.bus.up), (["start", "stop"], False))
        # on standby nothing brings it back
        self.assertIn("isn't set up", self.music.dj.play_music(kind="liked"))
        self.assertEqual(self.music.background.calls, ["start", "stop"])
        self.assertEqual(self.music.dj.spotify.calls, [])

    def test_it_plays_on_the_labs_device_not_the_workstations(self):
        self.music.wake()
        self.music.dj._sleep = lambda s: None
        self.music.dj.spotify._liked = ["spotify:track:1", "spotify:track:2"]
        self.music.dj.play_music(kind="liked")
        plays = [c for c in self.music.dj.spotify.calls if c[0] == "play"]
        self.assertEqual([c[1] for c in plays], ["lab"])

    def away(self, seconds):
        end = self.t + seconds
        self.music.presence(False)
        self.t = end
        self.music.presence(False)

    def test_the_screensaver_pauses_and_he_comes_back(self):
        self.music.wake()
        self.away(AWAY_S - 1)
        self.music.presence(True)
        self.assertEqual(self.own.calls, [])  # a blink (hub-server restarting)
        self.away(AWAY_S)
        self.assertEqual(self.own.calls, [("pause",)])
        self.t += 60
        self.music.presence(True)
        self.assertEqual(self.own.calls, [("pause",), ("play",)])
        self.music.presence(True)
        self.assertEqual(len(self.own.calls), 2)

    def test_a_pause_whose_answer_was_late_is_still_undone(self):
        self.music.wake()
        pause = self.own.pause

        def late():
            pause()
            raise RiffError("Riff didn't answer.")
        self.own.pause = late
        self.away(AWAY_S)
        self.t += 60
        self.music.presence(True)
        self.assertEqual(self.own.calls, [("pause",), ("play",)])

    def test_a_song_that_starts_while_hes_away_waits_too(self):
        self.music.wake()
        self.away(AWAY_S)
        self.own.play()  # the turn he left behind got to its song
        self.t += 1
        self.music.presence(False)
        self.assertEqual(self.own.calls[-1], ("pause",))
        self.music.presence(True)
        self.assertEqual(self.own.calls[-1], ("play",))

    def test_work_under_way_ends_with_the_board(self):
        tokens = SimpleNamespace(access_token=lambda: "t")
        http = SimpleNamespace(request=lambda *a, **k: self.fail("Spotify was called on standby"))
        spotify = lite_music.LiteSpotify(tokens, http=http, limits_path=None)
        music = make(self, spotify=spotify)
        with self.assertRaises(SpotifyError):
            spotify.devices()
        with self.assertRaises(LLMError):
            music.auto_dj._llm.complete_json("tag", {})
        music.wake()
        self.assertTrue(spotify.allowed())
        music.sleep()
        self.assertFalse(spotify.allowed())

    def test_away_for_long_or_paused_by_him_it_stays_quiet(self):
        self.music.wake()
        self.away(AWAY_S)
        self.t += RESUME_S
        self.music.presence(True)
        self.assertEqual(self.own.calls, [("pause",)])
        self.away(AWAY_S)  # paused already, not by the screensaver
        self.music.presence(True)
        self.assertEqual(self.own.calls, [("pause",)])


class TvTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)

    def pcm(self, card, device, name, monitor=None):
        folder = self.root / f"card{card}" / f"pcm{device}p"
        folder.mkdir(parents=True)
        (folder / "info").write_text(f"card: {card}\ndevice: {device}\nid: {name}\nname: {name}\n")
        if monitor is not None:
            (self.root / f"card{card}" / "eld#0.0").write_text(f"monitor_present\t\t{monitor}\n")

    def test_the_hdmi_output_with_a_screen(self):
        self.assertIsNone(tv_output(self.root))
        self.pcm(1, 0, "ALC256 Analog")
        self.assertIsNone(tv_output(self.root))
        self.pcm(0, 3, "HDMI 0", monitor=0)
        self.assertEqual(tv_output(self.root), ("plughw:0,3", 0))
        self.pcm(2, 7, "HDMI 0", monitor=1)
        self.assertEqual(tv_output(self.root), ("plughw:2,7", 2))

    def test_several_outputs_on_one_card(self):
        for device in (3, 7, 10):
            self.pcm(0, device, "HDMI")
        for i, there in enumerate((0, 0, 1)):
            (self.root / f"card0/eld#0.{i}").write_text(f"monitor_present\t\t{there}\n")
        self.assertEqual(tv_output(self.root), ("plughw:0,10", 0))

    def test_the_boards_shared_output_when_it_works(self):
        rc, tried = self.root / "asoundrc", []
        works = lambda name: tried.append(name) or True
        self.assertIsNone(lite_music.shared_output(rc, works))
        rc.write_text("pcm.other { }")
        self.assertIsNone(lite_music.shared_output(rc, works))
        self.assertEqual(tried, [])
        rc.write_text("pcm.labhub {\n  type plug\n}\n")
        self.assertEqual(lite_music.shared_output(rc, works), "labhub")
        self.assertIsNone(lite_music.shared_output(rc, lambda name: False))
        capture_stdout(self)
        self.assertFalse(lite_music.pcm_opens("no-such-output"))

    def test_off_until_its_set_up(self):
        out = capture_stdout(self)
        with mock.patch.object(lite_music, "BackgroundPlayer", lambda **kw: SimpleNamespace(
                binary=self.root / "none", logged_in=lambda: True)):
            self.assertIsNone(LiteMusic.from_env(None, "m", env={"SPOTIFY_CLIENT_ID": "x"}))
            self.assertIsNone(LiteMusic.from_env(None, "m", env={}))
        self.assertIn("not set up", out.getvalue())


class LostNameTests(unittest.TestCase):
    def test_reached_by_its_other_name(self):
        first, other = "org.mpris.MediaPlayer2.spotifyd.instance7", "rs.spotifyd.instance7"

        class Bus:
            bus_name, owned, state, sent = "", {other}, "Stopped", []
            def has_owner(self, name): return name in self.owned
            def get(self, prop): return self.state
            def call(self, method, *a, **k): self.sent.append((self.bus_name, method)); self.state = method + "d"
        bus = Bus()
        player = lite_music.LitePlayer(bus, pid=lambda: 7)
        self.assertFalse(player.is_running())  # idle, not the playback device
        bus.state = "Playing"
        self.assertTrue(player.is_playing())
        player.pause()
        self.assertEqual((bus.sent, player.is_running(), player.is_playing()), ([(other, "Pause")], True, False))
        bus.owned = {first, other}  # it has its name back
        self.assertTrue(player.is_running())
        self.assertEqual(bus.bus_name, first)


class InLiteTests(LiteCase):
    def setUp(self):
        super().setUp()
        self.own = FakeRiff(status="Playing", now={"title": "Creep", "artist": "Radiohead"})
        self.music = make(self, own=self.own, clock=lambda: self.t)
        real = lite_mod.Lite
        with mock.patch.object(sys.modules["tests.test_lite"], "Lite", lambda **kw: real(**kw, music=self.music)):
            self.make()

    def test_the_workstations_song_goes_on_once_hes_in_the_room(self):
        song = {"uri": "spotify:track:creep", "context": "spotify:album:pablo", "title": "Creep", "artist": "Radiohead",
                "radio": False, "playing": True, "position_s": 60.0, "length_s": 240.0, "at": time.time()}
        music = self.lite.music
        music.dj._sleep, music.carry._spawn, music.own._status = lambda s: None, lambda fn: fn(), "Stopped"
        plays = lambda: [c[1:] for c in music.dj.spotify.calls if c[0] == "play"]
        self.lite.handover.receive({"format": 1, "chat": [], "song": song})
        self.run_for(2)
        self.assertIsNone(self.lite.handover.export()["song"])
        self.assertEqual(plays(), [])  # on standby
        self.role(here=False)
        self.run_for(2)
        self.assertEqual(plays(), [])
        self.role(here=True)
        self.run_for(2)
        self.assertEqual(plays(), [("lab", "spotify:album:pablo", None, "spotify:track:creep")])
        music.own.now, music.own._status = {**song, "position_s": 90.0}, "Playing"
        music.watch_once()
        self.assertEqual(self.lite.handover.export()["song"]["uri"], "spotify:track:creep")
        self.role(active=False)
        self.assertIsNone(self.lite.handover.export()["song"])

    def test_he_has_the_music_tools_and_uses_them(self):
        self.run_for(2)
        self.assertEqual(self.music.background.calls, [])  # standby
        self.role()
        self.run_for(1)
        self.assertEqual(self.music.background.calls, ["start"])
        self.type("pause the music")
        self.run_for(1)
        self.assertEqual(self.own.calls, [("pause",)])
        names = {t["function"]["name"] for t in self.client.calls[0]["tools"]}
        self.assertTrue({"play_music", "music_control", "music_dislike", "music_playlist"} <= names)
        self.assertIn(lite_mod.lite_prompt(True), self.client.calls[0]["messages"][0]["content"])
        self.assertNotIn("play music, see", lite_mod.lite_prompt(True))
        self.assertNotIn(lite_mod.NO_MUSIC, self.said)

    def test_the_card_the_screensaver_and_the_handover_back(self):
        self.role(cards={"music": {"title": "Old", "artist": "x", "playing": True, "player": "Riff"}})
        self.assertNotIn("music", self.lite.hub.snapshot()["cards"])  # the workstation's song isn't on here
        self.run_for(1)
        self.lite.hub.refresh()
        self.assertEqual(self.lite.hub.snapshot()["cards"]["music"]["title"], "Creep")
        self.role(here=False)
        self.run_for(AWAY_S + 1)
        self.assertEqual(self.own.calls, [("pause",)])
        self.role(here=True)
        self.run_for(1)
        self.assertEqual(self.own.calls, [("pause",), ("play",)])
        self.role(active=False)
        self.run_for(1)
        self.assertEqual(self.music.background.calls, ["start", "stop"])


STAND_IN = '''#!{python}
"""spotifyd, as far as riff.py sees it: its MPRIS name on the session bus."""
import os, sys
sys.path[:0] = {path!r}
from jeepney import DBusAddress, MessageType, message_bus, new_error, new_method_return
from jeepney.io.blocking import open_dbus_connection
assert sys.argv[sys.argv.index("--device-name") + 1] == "Appy lab"
conn = open_dbus_connection(bus="SESSION")
conn.send_and_get_reply(message_bus.RequestName("org.mpris.MediaPlayer2.spotifyd.instance%d" % os.getpid()))
state = "Playing"
while True:
    msg = conn.receive()
    if msg.header.message_type != MessageType.method_call:
        continue
    member = msg.header.fields.get(3)
    if member == "Get":
        prop = msg.body[1]
        value = {{"PlaybackStatus": ("s", state), "LoopStatus": ("s", "None"),
                 "Metadata": ("a{{sv}}", {{"xesam:title": ("s", "Creep"), "xesam:artist": ("as", ["Radiohead"])}})}}[prop]
        conn.send(new_method_return(msg, "v", (value,)))
    else:
        state = {{"Pause": "Paused", "Play": "Playing"}}.get(member, state)
        conn.send(new_method_return(msg))
'''


@unittest.skipUnless(shutil.which("dbus-daemon"), "no dbus-daemon")
class RealBusTests(unittest.TestCase):
    def test_from_him_to_the_player_and_back(self):
        capture_stdout(self)
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        self.enterContext(mock.patch.dict(os.environ))
        binary = tmp / "spotifyd"
        binary.write_text(textwrap.dedent(STAND_IN).format(python=sys.executable, path=[p for p in sys.path if p]))
        binary.chmod(0o755)
        (tmp / "cache/oauth").mkdir(parents=True)
        (tmp / "cache/oauth/credentials.json").write_text("{}")
        background = BackgroundPlayer(binary=binary, cache=tmp / "cache", name=lite_music.DEVICE_NAME, output=())
        music = LiteMusic(FakeClient([]), "m", background=background, bus=PrivateBus(), spotify=None, threads=False,
                          paths={"library": tmp / "l.json", "tags": tmp / "t.json"})
        self.addCleanup(music.stop)
        for stint in range(2):  # the second one gets a new bus: riff.py's connection must follow
            music.wake()
            until = time.monotonic() + 10
            while not music.own.is_playing() and time.monotonic() < until:
                time.sleep(0.05)
            self.assertEqual(music.dj.hub_now(), {"title": "Creep", "artist": "Radiohead", "playing": True,
                                                  "player": "Appy's player"}, (tmp / "spotifyd.log").read_text()[-600:])
            music.player.pause()
            self.assertEqual(music.dj.riff_state(), "paused")
            pid = background.pid()
            music.sleep()
            self.assertFalse(Path(f"/proc/{pid}").exists())
            self.assertEqual(music.dj.riff_state(), "closed")


if __name__ == "__main__":
    unittest.main()
