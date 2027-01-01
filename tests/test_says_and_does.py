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

    def test_open_by_another_spelling_and_whats_left(self):
        projects = [{"slug": "mark-2---ninurta", "title": "Mark 2 - Ninurta"}, {"slug": "appy", "title": "Appy"},
                    {"slug": "dummy", "title": "Dummy"}]
        tools.set_desk(SimpleNamespace(is_open=lambda: False))
        tools.set_desk_projects(projects)
        self.addCleanup(tools.set_desk_projects, [])
        for said, slug, part in (("Open the Mark II project", "mark-2---ninurta", None),
                                 ("what do you still have left to do on you?", "appy", "tasks"),
                                 ("what's left to do on ninurta", "mark-2---ninurta", "tasks"),
                                 ("Appy, what's left on dummy?", "dummy", "tasks")):
            args = tools.forced_call(said, frozenset()).fallback_args
            self.assertEqual((args["action"], args["project"], args.get("part")), ("open", slug, part), said)
        for said in ("what's left on my plate?", "what do you think is left of the cake?", "open the mark to concepts"):
            call = tools.forced_call(said, frozenset())
            self.assertFalse(call and call.fallback_args.get("project"), said)

    def test_a_redo_closes_no_app_he_didnt_ask_to_close(self):
        ran = []
        tools.set_apps(SimpleNamespace(run=lambda *a: ran.append(a) or "{}"))
        self.addCleanup(tools.set_apps, None)
        tools.new_turn("what do you think I meant?", redo=True)
        self.assertIn("error", json.loads(tools.apps("close", "Visual Studio Code")))
        tools.new_turn("close firefox", redo=True)
        tools.apps("close", "firefox")
        tools.new_turn("get it off my screen")
        tools.apps("close", "firefox")
        self.assertEqual(len(ran), 2)
