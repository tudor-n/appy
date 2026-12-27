"""What he asked for plainly and Appy only answered (24-27 Dec): the mode, the desk card, the loop."""
import json
import unittest
from types import SimpleNamespace

import tools


class LoopDJ:
    def __init__(self, play='{"playing": "x"}'):
        self.play, self.calls = play, []

    def play_music(self, query, kind, queue):
        self.calls.append((query, kind))
        return self.play

    def music_control(self, action, value=None):
        self.calls.append(action)
        return '{"ok": true}'


class LoopTests(unittest.TestCase):
    def tearDown(self):
        tools.set_dj(None)
        tools.new_turn()

    def play(self, said, query, **dj):
        fake = LoopDJ(**dj)
        tools.set_dj(fake)
        tools.new_turn(said)
        return json.loads(tools.play_music(query, "track")), fake.calls

    def test_play_and_loop_does_both(self):
        for said, query in (("play hemorrhage and loop it", "hemorrhage and loop it"),
                            ("play hells bells, put it on repeat", "Hells Bells"),
                            ("play x and then keep it on loop please", "x")):
            out, calls = self.play(said, query)
            self.assertEqual(out["repeat"], "song", said)
            self.assertEqual(calls, [(query.split(" and ")[0], "track"), "repeat_song"])

    def test_a_song_not_found_or_a_plain_play_loops_nothing(self):
        self.assertEqual(self.play("play x and loop it", "x", play='{"error": "none"}')[1], [("x", "track")])
        self.assertEqual(self.play("play loop by someone", "loop")[1], [("loop", "track")])


class PlainAskTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(tools.reset_mode)
        self.addCleanup(tools.set_desk, None)

    def test_back_to_banter(self):
        tools.set_mode("focus")
        for said in ("You can go back to banter mode.", "You can relax now by the way", "go back to banter mode"):
            self.assertEqual(tools.forced_call(said, frozenset()).fallback_args, {"mode": "banter"}, said)
        for said in ("you can focus on the sensors", "can you relax the tolerances?"):
            self.assertIsNone(tools.forced_call(said, frozenset()), said)

    def test_close_projects(self):
        tools.set_desk(SimpleNamespace(is_open=lambda: True))
        for said in ("Appy, you can close projects", "Appy closed the project tabs", "close all the projects"):
            self.assertEqual(tools.forced_call(said, frozenset()).fallback_args, {"action": "close"}, said)
        for said in ("I closed the project", "close projects are the best ones"):
            self.assertIsNone(tools.forced_call(said, frozenset()), said)
