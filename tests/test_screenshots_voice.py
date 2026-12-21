"""Screenshots by voice (screenshots/voice.py, tools.send_screenshot, tools.screenshot_send_call):
opening and closing the panel, and sending to the smartboard or the tablet only when Tudor asks.
A fake looker, a real Tablet, Library and Panel on temp dirs, a recording fake smartboard."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import cv2
import numpy as np

import tools
from screenshots.library import Library
from screenshots.panel import Panel
from screenshots.send import Sender
from screenshots.voice import route
from tablet.hub import Tablet
from tests.test_screenshots_library import png
from tests.test_screenshots_panel import FakeSmartboard, FakeUi
from tests.test_tablet_wiring import StoreLook


class VoiceCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.mine = root / "mine"
        self.mine.mkdir()
        self.tablet = Tablet(root / "tablet", probe=lambda url: False)
        self.looker = StoreLook(self.tablet.store)
        self.lib = Library(self.mine, root / "board", root / "cache", store=self.tablet.store)
        self.ui = FakeUi()
        self.panel = Panel(self.ui, self.lib, poll_s=60)
        self.board = FakeSmartboard(self.lib)
        self.shots = SimpleNamespace(library=self.lib, panel=self.panel, smartboard=self.board,
                                     sender=Sender(self.lib, tablet=self.tablet, smartboard=self.board))
        tools.set_tablet(self.tablet)
        tools.set_look(self.looker)
        tools.set_screenshots(self.shots)

    def tearDown(self):
        self.panel.closed()
        tools.set_screenshots(None)
        tools.set_tablet(None)
        tools.set_look(None)
        tools.new_turn("")
        tools.new_turn("")
        self.tmp.cleanup()

    def file(self, name="drawing.png", mtime=100.0) -> str:
        path = self.mine / name
        path.write_bytes(png())
        os.utime(path, (mtime, mtime))
        return next(i["id"] for i in self.lib.items() if i["title"] == Path(name).stem)

    def keep_old_look(self, minutes=89):
        then = datetime.now() - timedelta(minutes=minutes)
        data = cv2.imencode(".png", np.full((20, 40, 3), 60, np.uint8))[1].tobytes()
        with mock.patch("tablet.store._now", return_value=then.isoformat(timespec="seconds")):
            return self.tablet.store.add_image("look", data, f"the laptop screen · {then:%H:%M}", show=False)

    def send(self, said, to="smartboard"):
        tools.new_turn(said)
        return json.loads(tools.run_tool("send_screenshot", json.dumps({"to": to})))


class RouteTests(VoiceCase):
    def test_open_and_close_phrasings(self):
        for said in ("open my screenshots", "Appy, show me my screenshots please",
                     "bring up the screenshots panel", "where are my screenshots?"):
            self.panel.closed()
            self.assertEqual(route(said, self.panel), ("There aren't any screenshots yet.", "neutral"), said)
            self.assertTrue(self.panel.is_open, said)
        self.file()
        self.panel.closed()
        self.assertEqual(route("pull up my screenshots", self.panel), ("Here are your screenshots.", "happy"))
        for said in ("close the screenshots", "put my screenshots away", "hide the screenshots panel"):
            self.panel.open()
            self.assertEqual(route(said, self.panel), ("Put away.", "neutral"), said)
            self.assertFalse(self.panel.is_open, said)
        self.assertEqual(route("close my screenshots", self.panel), ("They're already put away.", "neutral"))
        for said in ("take a screenshot", "what's in my screenshots folder called?", "close the desk",
                     "send my screenshots to the smartboard"):
            self.assertIsNone(route(said, self.panel), said)


class ForcedTests(VoiceCase):
    def forced(self, said):
        return tools.forced_call(said, frozenset())

    def test_forced_send_phrasings(self):
        for said in ("send it over to the smartboard", "look at this and send it over to the smartboard",
                     "put this on the smart board", "throw it on the smart-board please",
                     "Appy, can you send the last screenshot to my smartboard?"):
            call = self.forced(said)
            self.assertIsNotNone(call, said)
            self.assertEqual((call.name, call.fallback_args, call.pinned),
                             ("send_screenshot", {"to": "smartboard"}, ("to",)), said)
        for said in ("don't send it to the smartboard", "did you send it to the smartboard?",
                     "what's on the smartboard?", "put the weather on the smartboard"):
            call = self.forced(said)
            self.assertFalse(call and call.name == "send_screenshot", said)
        self.assertIsNone(tools.screenshot_send_call("send it to the tablet"))
        item = self.file()
        self.panel.open()
        self.panel.select(item)
        call = tools.screenshot_send_call("send it to the tablet")
        self.assertEqual((call.name, call.fallback_args), ("send_screenshot", {"to": "tablet"}))
        tools.set_screenshots(None)
        self.assertIsNone(tools.screenshot_send_call("send it over to the smartboard"))

    def test_the_whiteboard_keeps_its_route(self):
        with mock.patch.object(tools, "_whiteboard", object()):
            self.assertEqual(self.forced("grab the whiteboard").name, "whiteboard")

    NOT_FORCED = (
        "grab the whiteboard and put it on the smartboard",
        "take a photo of the whiteboard and send it to the smartboard",
        "read the whiteboard and send it to the tablet",
        "remind me in 20 minutes to send it to the smartboard",
        "remember to send it to the smartboard",
        "remind me tomorrow to put this on the smartboard",
        "should I put it on the smartboard?",
        "I'll put it on the smartboard later",
        "tell Fifi to put it on the smartboard",
        "the arm is done, I didn't send it to the smartboard",
        "why did you send it to the smartboard",
        "put the weather on the smartboard",
        "we won't put it on the smartboard",
    )

    def test_what_isnt_a_send_isnt_forced(self):
        item = self.file()
        self.panel.open()
        self.panel.select(item)  # even with a selection (the tablet's route needs one)
        for said in self.NOT_FORCED:
            self.assertIsNone(tools.screenshot_send_call(said), said)

    def test_those_reach_what_they_reached_before(self):
        item = self.file()
        self.panel.open()
        self.panel.select(item)
        desk = SimpleNamespace(open_spec=lambda: None)
        with mock.patch.object(tools, "_whiteboard", object()), mock.patch.object(tools, "_desk", desk):
            for said in self.NOT_FORCED:
                tools.set_screenshots(self.shots)
                with_shots = self.forced(said)
                tools.set_screenshots(None)
                without = self.forced(said)
                self.assertEqual(with_shots, without, said)
        tools.set_screenshots(self.shots)
        # the whiteboard ones go to the model (it calls whiteboard), as before; a reminder is the desk's
        with mock.patch.object(tools, "_desk", desk):
            self.assertEqual(self.forced("remind me in 20 minutes to send it to the smartboard").name, "desk_add")

    def test_still_forced(self):
        for said in ("send it to the smartboard", "OK, put it on the smartboard please",
                     "take a screenshot and send it to the smartboard",
                     "look at my screen and put it on the smart board",
                     "could you send this over to the smartboard?", "and push that up on the smartboard"):
            call = tools.screenshot_send_call(said)
            self.assertEqual(call and call.fallback_args, {"to": "smartboard"}, said)


class SendTests(VoiceCase):
    def test_selected_one_goes(self):
        item = self.file()
        self.panel.open()
        self.panel.select(item)
        result = self.send("send it over to the smartboard")
        self.assertEqual(self.board.pushed, [item])
        self.assertEqual(self.looker.calls, [])
        self.assertTrue(result["selected"])
        self.assertEqual(result["sent"], "smartboard")

    def test_selected_one_to_the_tablet(self):
        item = self.file()
        self.panel.open()
        self.panel.select(item)
        result = self.send("send this one to the tablet", to="tablet")
        self.assertTrue(result["selected"])
        self.assertEqual(self.tablet.store.shown()[0]["origin"], item)
        self.assertEqual(self.looker.calls, [])

    def test_selected_but_he_names_the_screen(self):
        self.keep_old_look()
        item = self.file()
        self.panel.open()
        self.panel.select(item)
        result = self.send("take a new screenshot and send it to the smartboard")
        self.assertEqual(self.looker.calls, ["screen"])
        newest = self.tablet.store.latest("look")
        self.assertEqual(self.board.pushed, ["a-" + newest["id"]])
        self.assertNotIn("selected", result)

    def test_after_closing_send_means_the_screen(self):
        old = self.keep_old_look()
        item = self.file()
        self.panel.open()
        self.panel.select(item)
        self.panel.close()
        self.send("look at this and send it over to the smartboard")
        self.assertEqual(self.looker.calls, ["screen"])
        self.assertEqual(len(self.board.pushed), 1)
        self.assertNotIn(self.board.pushed[0], (item, "a-" + old["id"]))

    def test_look_and_send_to_the_smartboard(self):
        old = self.keep_old_look()
        result = self.send("look at this and send it over to the smartboard")
        self.assertEqual(self.looker.calls, ["screen"])
        newest = self.tablet.store.latest("look")
        self.assertNotEqual(newest["id"], old["id"])
        self.assertEqual(self.board.pushed, ["a-" + newest["id"]])
        self.assertIn("just now", result["note"])
        self.assertIn("on the smartboard", result["note"])
        self.assertEqual(result["description"], "VS Code, a red test.")
        self.assertEqual(tools._turn["tools"], ["look", "send_screenshot"])
        self.assertEqual(self.tablet.store.shown(), [])  # not put on the tablet

    def test_kept_look_says_its_age(self):
        old = self.keep_old_look()
        result = self.send("send the last screenshot to the smartboard")
        self.assertEqual(self.looker.calls, [])
        self.assertEqual(self.board.pushed, ["a-" + old["id"]])
        self.assertTrue(result["stale"])
        self.assertIn("89 min old", result["note"])
        self.assertIn("on the smartboard", result["note"])

    def test_no_look_at_all(self):
        result = self.send("send the last screenshot to the smartboard")
        self.assertIn("error", result)
        self.assertEqual(self.board.pushed, [])

    def test_the_model_cant_send_what_wasnt_aimed(self):
        self.keep_old_look()
        item = self.file()
        self.panel.open()
        self.panel.select(item)
        for said in ("grab the whiteboard and put it on the smartboard", "put the weather on the smartboard",
                     "the smartboard looks great today", "start a timer and show it on the smartboard",
                     "what's on the tablet?"):
            for to in ("smartboard", "tablet"):
                self.assertIn("error", self.send(said, to=to), (said, to))
        self.assertIn("error", self.send("send it to the smartboard", to="tablet"))
        self.assertEqual(self.board.pushed, [])
        self.assertEqual(self.looker.calls, [])
        self.assertEqual(self.tablet.store.shown(), [])

    def test_the_smartboards_screen_isnt_his_screen(self):
        item = self.file()
        self.panel.open()
        self.panel.select(item)
        result = self.send("put it on the smartboard screen")
        self.assertEqual(self.board.pushed, [item])
        self.assertTrue(result["selected"])
        self.assertEqual(self.looker.calls, [])

    def test_a_vanished_selection_is_said_not_replaced(self):
        self.keep_old_look()
        item = self.file()
        self.panel.open()
        self.panel.select(item)
        (self.mine / "drawing.png").unlink()
        result = self.send("send it over to the smartboard")
        self.assertIn("isn't there any more", result["error"])
        self.assertEqual(self.board.pushed, [])
        self.assertEqual(self.looker.calls, [])

    def test_not_asked_means_not_sent(self):
        self.keep_old_look()
        item = self.file()
        self.panel.open()
        self.panel.select(item)
        result = self.send("what do you think of this?")
        self.assertIn("error", result)
        self.assertEqual(self.board.pushed, [])
        self.assertEqual(self.looker.calls, [])

    def test_a_robot_isnt_a_screenshot(self):
        result = self.send("look at dummy and send it to the smartboard")
        self.assertIn("error", result)
        self.assertEqual(self.board.pushed, [])

    def test_no_smartboard(self):
        self.shots.smartboard = None
        self.shots.sender.smartboard = None
        self.assertIn("error", self.send("send it over to the smartboard"))

    def test_off(self):
        tools.set_screenshots(None)
        self.assertEqual(self.send("send it over to the smartboard"), {"error": "Screenshots aren't set up."})

    def test_tablet_without_selection_is_todays_path(self):
        self.keep_old_look()
        result = self.send("look at this and send it to the tablet", to="tablet")
        self.assertEqual(self.looker.calls, ["screen"])
        self.assertEqual(self.tablet.store.shown()[0]["id"], self.tablet.store.latest("look")["id"])
        self.assertEqual(result["shown"], "last_look")
        self.assertEqual(self.board.pushed, [])

    def test_the_schema(self):
        schema = tools.SCREENSHOT_TOOL_SCHEMAS[0]["function"]
        self.assertEqual(schema["name"], "send_screenshot")
        self.assertEqual(schema["parameters"]["properties"]["to"]["enum"], ["smartboard", "tablet"])
        self.assertEqual(schema["parameters"]["required"], ["to"])
        self.assertLess(len(schema["description"]), 400)
        self.assertIn("send_screenshot", tools.TOOL_MAP)


if __name__ == "__main__":
    unittest.main()
