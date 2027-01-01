"""The music player's own sound stream (sound_stream.py). pactl is a fake: nothing here makes or
changes a sound."""
import json
import subprocess
import unittest
from types import SimpleNamespace

from riff import RiffError
from sound_stream import SoundStream, StreamGone


class FakePactl:
    """`pactl` with a few streams: {index: [pid, value]}."""

    def __init__(self, streams=None):
        self.streams = streams if streams is not None else {"12": ["77", 65536], "13": ["500", 65536]}
        self.calls: list[tuple] = []
        self.error = None

    def __call__(self, cmd, **kw):
        self.calls.append(tuple(cmd[1:]))
        assert kw["timeout"] <= 2
        if self.error:
            raise self.error
        if "list" in cmd:
            return SimpleNamespace(returncode=0, stdout=json.dumps([
                {"index": int(i), "properties": {"application.process.id": pid},
                 "volume": {"front-left": {"value": value}, "front-right": {"value": value}}}
                for i, (pid, value) in self.streams.items()] + [{"index": 1, "properties": {}, "volume": {}}]))
        index, value = cmd[-2:]
        if index not in self.streams:
            return SimpleNamespace(returncode=1, stdout="")
        self.streams[index][1] = int(value)
        return SimpleNamespace(returncode=0, stdout="")


class SoundStreamTests(unittest.TestCase):
    def setUp(self):
        self.pactl, self.pid = FakePactl(), 500
        self.stream = SoundStream(lambda: self.pid, run=self.pactl)

    def test_only_the_players_own_stream(self):
        self.assertTrue(self.stream.there())
        self.assertAlmostEqual(self.stream.volume(), 1.0)
        self.stream.set_volume(0.8)
        self.assertEqual(self.pactl.streams["12"][1], 65536)
        self.assertLess(self.pactl.streams["13"][1], 65536)

    def test_a_fifth_down_is_12_db_as_on_the_players_own_scale(self):
        self.stream.set_volume(0.8)
        self.assertAlmostEqual(self.pactl.streams["13"][1], 41350, delta=2)  # pactl calls it -12.00 dB
        self.assertAlmostEqual(self.stream.volume(), 0.8, places=3)

    def test_a_new_stream_of_the_same_player_is_found(self):
        self.stream.set_volume(0.8)
        self.pactl.streams = {"20": ["500", 41350]}
        self.stream.set_volume(0.9)
        self.assertGreater(self.pactl.streams["20"][1], 41350)

    def test_gone(self):
        for streams, pid in (({}, 500), ({"12": ["77", 65536]}, 500), ({"13": ["500", 65536]}, None)):
            self.pactl.streams, self.pid = streams, pid
            self.assertFalse(self.stream.there())
            self.assertRaises(StreamGone, self.stream.volume)
            self.assertRaises(StreamGone, self.stream.set_volume, 0.8)

    def test_no_pactl_or_a_hung_one(self):
        for error in (FileNotFoundError("pactl"), subprocess.TimeoutExpired("pactl", 1)):
            self.pactl.error = error
            self.assertFalse(self.stream.there())
            self.assertRaises(RiffError, self.stream.set_volume, 0.8)


if __name__ == "__main__":
    unittest.main()
