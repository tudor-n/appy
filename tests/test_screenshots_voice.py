"""Screenshots by voice (tools.screenshots_panel, tools.send_screenshot): opening and closing the
panel, and sending to the smartboard or the tablet only when Tudor's turn names the place. The model
picks both (no forced route, no ready-made line), so they go with other calls in the same turn.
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
from screenshots import BOARD_FULL_TURN, GOT_PAGE_TURN
from screenshots.library import Library
from screenshots.panel import Panel
from screenshots.send import Sender
from tablet.hub import Tablet
from tests.test_screenshots_library import png
from tests.test_screenshots_panel import FakeSmartboard, FakeUi
from tests.test_tablet_wiring import StoreLook


class VoiceCase(unittest.TestCase):
    def setUp(self):
        tools._last_send = None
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


class PanelTests(VoiceCase):
    def panel_call(self, said, open=True):
        tools.new_turn(said)
        return json.loads(tools.run_tool("screenshots_panel", json.dumps({"open": open})))

    def test_open_and_close(self):
        self.assertEqual(self.panel_call("show my screenshots"),
                         {"open": True, "count": 0, "note": "There aren't any screenshots yet."})
        self.assertTrue(self.panel.is_open)
        self.assertEqual(self.ui.sent[-1], ("screenshots", [], None))
        self.file()
        self.file("second.png", mtime=200.0)
        self.panel.closed()
        result = self.panel_call("pull up my screenshots and play some music")
        self.assertEqual((result["open"], result["count"]), (True, 2))
        self.assertIn("2 screenshots", result["note"])
        self.assertTrue(self.panel.is_open)
        self.assertEqual(self.panel_call("put them away", open=False), {"open": False, "note": "Put away."})
        self.assertFalse(self.panel.is_open)
        self.assertEqual(self.panel_call("close my screenshots", open=False),
                         {"open": False, "note": "It was already put away."})
        self.assertEqual(tools._turn["tools"], ["screenshots_panel"])

    def test_closing_forgets_the_selection(self):
        item = self.file()
        self.panel_call("open my screenshots")
        self.panel.select(item)
        self.panel_call("hide the screenshots", open=False)
        self.assertIsNone(self.panel.selected_id())

    def test_a_string_argument(self):
        """A model that writes the boolean as a string still gets what it meant."""
        tools.new_turn("close the screenshots")
        self.panel.open()
        tools.run_tool("screenshots_panel", '{"open": "false"}')
        self.assertFalse(self.panel.is_open)
        tools.run_tool("screenshots_panel", '{"open": "true"}')
        self.assertTrue(self.panel.is_open)

    def test_self_started_turns_never_open_it(self):
        tools.new_turn("open my screenshots")
        # GOT_PAGE_TURN names his screenshots panel, but a self-started turn has no words of his
        self.assertIn("screenshots panel", GOT_PAGE_TURN)
        tools.new_turn("")
        for open_ in (True, False):
            result = json.loads(tools.run_tool("screenshots_panel", json.dumps({"open": open_})))
            self.assertIn("error", result, open_)
        self.assertFalse(self.panel.is_open)
        self.assertNotIn("screenshots", [m[0] for m in self.ui.sent])
        self.panel.open()
        self.assertIn("error", json.loads(tools.run_tool("screenshots_panel", '{"open": false}')))
        self.assertTrue(self.panel.is_open)  # nor closed

    def test_off(self):
        tools.set_screenshots(None)
        self.assertEqual(self.panel_call("open my screenshots"), {"error": "Screenshots aren't set up."})

    def test_the_route_is_gone(self):
        """No ready-made line any more: main hands the turn to the model."""
        import main
        self.assertFalse(hasattr(main, "shots_route"))
        with self.assertRaises(ImportError):
            import screenshots.voice  # noqa: F401


class DJ:
    """Enough of a DJ for music_call: playing, no artists or playlists of his."""
    riff_state = staticmethod(lambda: "playing")
    names_artist = staticmethod(lambda words: False)
    names_playlist = staticmethod(lambda words: False)


class ForcedTests(VoiceCase):
    """No forced route: the model decides, as with show_on_tablet."""
    def forced(self, said, strict=False):
        return tools.forced_call(said, frozenset(), strict_music=strict)

    # what the old forced route took, and what it refused
    ONCE_FORCED = (
        "send it over to the smartboard", "look at this and send it over to the smartboard",
        "put this on the smart board", "throw it on the smart-board please",
        "Appy, can you send the last screenshot to my smartboard?", "send it to the smartboard",
        "OK, put it on the smartboard please", "take a screenshot and send it to the smartboard",
        "look at my screen and put it on the smart board", "could you send this over to the smartboard?",
        "and push that up on the smartboard", "send it to the tablet", "send this one to the tablet",
    )
    NEVER_FORCED = (
        "grab the whiteboard and put it on the smartboard",
        "remind me in 20 minutes to send it to the smartboard",
        "should I put it on the smartboard?",
        "tell Fifi to put it on the smartboard",
        "put the weather on the smartboard",
    )
    COMBINED = (
        "send it to the smartboard and play some music",
        "put this on the smartboard and tell me the weather",
        "smartboard this please",
        "throw my last screenshot on the TV",
    )

    def test_nothing_forces_a_send(self):
        self.assertFalse(hasattr(tools, "screenshot_send_call"))
        item = self.file()
        self.panel.open()
        self.panel.select(item)  # the old route forced the tablet only with a selection
        for said in self.ONCE_FORCED + self.NEVER_FORCED + self.COMBINED:
            call = self.forced(said)
            self.assertFalse(call and call.name == "send_screenshot", said)

    def test_the_whiteboard_keeps_its_route(self):
        with mock.patch.object(tools, "_whiteboard", object()):
            self.assertEqual(self.forced("grab the whiteboard").name, "whiteboard")

    def test_the_same_as_without_screenshots(self):
        """Screenshots being on changes no forced call: the turn reaches what it would anyway."""
        item = self.file()
        self.panel.open()
        self.panel.select(item)
        desk = SimpleNamespace(open_spec=lambda: None)
        tools.set_dj(DJ())
        self.addCleanup(tools.set_dj, None)
        with mock.patch.object(tools, "_whiteboard", object()), mock.patch.object(tools, "_desk", desk):
            for said in self.ONCE_FORCED + self.NEVER_FORCED + self.COMBINED:
                for strict in (False, True):
                    tools.set_screenshots(self.shots)
                    with_shots = self.forced(said, strict)
                    tools.set_screenshots(None)
                    without = self.forced(said, strict)
                    self.assertEqual(with_shots, without, (said, strict))
            tools.set_screenshots(self.shots)
            # the model gets both asks: no music or weather route takes the turn for itself
            for said in ("send it to the smartboard and play some music",
                         "put this on the smartboard and tell me the weather"):
                for strict in (False, True):
                    self.assertIsNone(self.forced(said, strict), (said, strict))

    def test_a_send_for_later_keeps_its_route(self):
        """A send inside a clause for later isn't a send now: the reminder is forced as before."""
        desk = SimpleNamespace(open_spec=lambda: None)
        with mock.patch.object(tools, "_desk", desk):
            for said in ("remind me in 20 minutes to send it to the smartboard",
                         "remind me tomorrow to put this on the smartboard",
                         "remind me in an hour to send it to the smartboard and the tablet"):
                call = self.forced(said)
                self.assertEqual(call and call.name, "desk_add", said)
            for said in ("send it to the smartboard and remind me in 20 minutes to look at it",
                         "remind me at 6 to call mom and show this on my tablet"):
                self.assertIsNone(self.forced(said), said)

    def test_a_send_with_other_asks_is_the_models(self):
        """A forced round offers one tool: a turn that also sends something somewhere isn't forced,
        whichever ask comes first, so nothing in it is lost."""
        desk = SimpleNamespace(open_spec=lambda: None)
        printer = SimpleNamespace(summary=lambda: "")
        tools.set_dj(DJ())
        self.addCleanup(tools.set_dj, None)
        with mock.patch.object(tools, "_desk", desk), mock.patch.object(tools, "_printer", printer):
            for alone in ("play some music", "what's the weather tomorrow", "check the print",
                          "remind me at 6 to call mom"):
                self.assertIsNotNone(self.forced(alone), alone)  # forced on their own, as before
            self.assertEqual(self.forced("play some music").name, "play_music")
            for said in ("play some music and send it to the smartboard",
                         "send it to the smartboard and play some music",
                         "what's the weather tomorrow and put this on the TV",
                         "put this on the board, then what's the weather tomorrow",
                         "check the print and put this on the smartboard",
                         "put this on the tablet and remind me at 6 to call mom",
                         "remind me at 6 to call mom and show this on my tablet",
                         "skip this song and throw it on the smart-board"):
                for strict in (False, True):
                    self.assertIsNone(self.forced(said, strict), (said, strict))


class PanelForcedTests(VoiceCase):
    """No forced route takes a turn that names his screenshots now: the model opens or closes the
    panel (screenshots_panel) and does whatever else the turn asks."""
    PANEL = (
        "show my screenshots", "show me my screenshots", "open my screenshots", "open up my screenshots",
        "Appy, show me my screenshots please", "pull up my screenshots", "bring up the screenshots panel",
        "where are my screenshots?", "look at my screenshots", "open screenshots", "open the screenshot panel",
        "close the screenshots", "close my screenshots", "hide the screenshots panel", "put my screenshots away",
        "open my screenshots and play some music", "play some music and open my screenshots",
        "play some lofi and show me my screenshots", "skip this song and show my screenshots",
        "close the screenshots and play some music", "what's the weather tomorrow and open my screenshots",
        "open my screenshots and what's the weather tomorrow", "check the print and pull up my screenshots",
        "close the screenshots and look at this", "look at this and open my screenshots",
        "open my screenshots and remind me at 6 to call mom",
        "remind me at 6 to call mom and open my screenshots",
    )

    def setUp(self):
        super().setUp()
        tools.set_dj(DJ())
        # the worst case for "open my screenshots": an app the index would open on that name, and
        # one open that it would close
        apps = SimpleNamespace(watching=True, index=SimpleNamespace(confident=lambda name: True),
                               is_open=lambda name, strong=False: True)
        tools.set_apps(apps)
        desk = SimpleNamespace(open_spec=lambda: None)
        printer = SimpleNamespace(summary=lambda: "")
        for name, fake in (("_desk", desk), ("_printer", printer), ("_whiteboard", object())):
            patch = mock.patch.object(tools, name, fake)
            patch.start()
            self.addCleanup(patch.stop)

    def tearDown(self):
        tools.set_dj(None)
        tools.set_apps(None)
        super().tearDown()

    def forced(self, said, strict=False):
        return tools.forced_call(said, frozenset(), strict_music=strict)

    def test_nothing_forces_a_panel_turn(self):
        for said in self.PANEL:
            for strict in (False, True):
                call = self.forced(said, strict)
                self.assertIsNone(call, (said, strict, call and call.name))

    def test_what_took_them_before(self):
        """Without screenshots (no panel tool), these turns go where they always went: the music,
        the weather and the apps routes took them."""
        tools.set_screenshots(None)
        self.assertEqual(self.forced("play some music and open my screenshots").name, "play_music")
        self.assertEqual(self.forced("what's the weather tomorrow and open my screenshots").name, "get_weather")
        self.assertEqual(self.forced("open my screenshots").name, "apps")
        self.assertEqual(self.forced("close the screenshots").name, "apps")

    def test_the_others_on_their_own_are_still_forced(self):
        self.assertEqual(self.forced("play some music").name, "play_music")
        self.assertEqual(self.forced("what's the weather tomorrow").name, "get_weather")
        self.assertEqual(self.forced("look at this").name, "look")
        self.assertEqual(self.forced("open the slicer").name, "apps")
        self.assertEqual(self.forced("show me the last screenshot"), None)

    def test_a_panel_for_later_keeps_its_route(self):
        """Opening the panel inside a clause for later isn't an ask now: the reminder is forced."""
        for said in ("remind me tomorrow to open my screenshots",
                     "remind me in 20 minutes to look at my screenshots"):
            call = self.forced(said)
            self.assertEqual(call and call.name, "desk_add", said)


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

    def test_naming_the_place_is_enough(self):
        """However he says it, and whatever else he asks for in the same turn."""
        item = self.file()
        self.panel.open()
        self.panel.select(item)
        for said in ForcedTests.COMBINED:
            result = self.send(said)
            self.assertNotIn("error", result, said)
            self.assertTrue(result["selected"], said)
        self.assertEqual(self.board.pushed, [item] * len(ForcedTests.COMBINED))
        self.assertEqual(self.looker.calls, [])
        for said in ("send it to the smart-board", "put it on the board", "show this on my smart board"):
            self.assertNotIn("error", self.send(said), said)
        result = self.send("put it on the tablet and play some music", to="tablet")
        self.assertTrue(result["selected"])
        self.assertEqual(self.tablet.store.shown()[0]["origin"], item)

    def test_combined_without_a_selection(self):
        old = self.keep_old_look(minutes=1)
        result = self.send("send it to the smartboard and play some music")
        self.assertNotIn("error", result)
        self.assertEqual(self.board.pushed, ["a-" + old["id"]])

    def test_not_naming_the_place_isnt_sent(self):
        self.keep_old_look()
        item = self.file()
        self.panel.open()
        self.panel.select(item)
        for said in ("what do you think of this?", "send it over", "send it", "play some music"):
            for to in ("smartboard", "tablet"):
                result = self.send(said, to=to)
                self.assertEqual(result, {"error": f"He didn't ask to send anything to the {to}: "
                                                   "nothing was sent."}, (said, to))
        self.assertIn("error", self.send("send it to the smartboard", to="tablet"))
        self.assertIn("error", self.send("put it on the tablet", to="smartboard"))
        self.assertIn("error", self.send("look at the whiteboard"))  # "whiteboard" isn't "the board"
        self.assertEqual(self.board.pushed, [])
        self.assertEqual(self.looker.calls, [])
        self.assertEqual(self.tablet.store.shown(), [])

    def test_send_it_over_too_goes_where_the_last_one_went(self):
        self.assertNotIn("error", self.send("look at this and send it to the smartboard"))
        self.assertNotIn("error", self.send("now look at this and send it over too"))
        self.assertEqual(len(self.board.pushed), 2)
        for said in ("send it over later", "what do you think of this?", "play some music"):
            self.assertIn("error", self.send(said), said)
        self.assertIn("error", self.send("send it over too", to="tablet"))  # the last went elsewhere
        tools._last_send["at"] -= tools.SEND_AGAIN_S + 1
        self.assertIn("error", self.send("send it over too"))
        self.assertEqual(len(self.board.pushed), 2)

    def test_a_send_for_later_isnt_sent_now(self):
        """A model that calls send_screenshot for a reminder anyway sends nothing."""
        self.keep_old_look(minutes=1)
        item = self.file()
        self.panel.open()
        self.panel.select(item)
        later = {"error": "He asked to send it later, not now: nothing was sent."}
        for said in ("remind me in 20 minutes to send it to the smartboard",
                     "remind me tomorrow to put this on the smartboard",
                     "remember to send it to the smartboard", "send it to the smartboard later",
                     "remind me in an hour to send it to the smartboard and the tablet"):
            self.assertEqual(self.send(said), later, said)
        self.assertEqual(self.send("don't forget to put it on the tablet tonight", to="tablet"), later)
        self.assertEqual(self.board.pushed, [])
        self.assertEqual(self.tablet.store.shown(), [])
        # the send isn't inside the reminder's clause: it goes now
        result = self.send("send it to the smartboard and remind me in 20 minutes to look at it")
        self.assertTrue(result["selected"])
        self.assertEqual(self.board.pushed, [item])
        result = self.send("remind me at 6 to call mom and show this on my tablet", to="tablet")
        self.assertTrue(result["selected"])

    def test_self_started_turns_never_send(self):
        self.keep_old_look()
        item = self.file()
        self.panel.open()
        self.panel.select(item)
        tools.new_turn("send it to the smartboard and the tablet")
        # main starts GOT_PAGE_TURN, BOARD_FULL_TURN and the other self-started lines with
        # new_turn(""): the line goes to the model, never into the turn's words (his last words
        # stay "before"), even when the line names the smartboard
        self.assertIn("smartboard", GOT_PAGE_TURN + BOARD_FULL_TURN)
        tools.new_turn("")
        for to in ("smartboard", "tablet"):
            self.assertIn("error", json.loads(tools.run_tool("send_screenshot", json.dumps({"to": to}))), to)
        self.assertEqual(self.board.pushed, [])
        self.assertEqual(self.looker.calls, [])
        self.assertEqual(self.tablet.store.shown(), [])

    def test_show_on_tablet_sends_the_selected_one(self):
        """The model may call show_on_tablet("last_look") for "send it to the tablet": with one
        selected in his panel, that one goes, as through send_screenshot."""
        old = self.keep_old_look(minutes=1)
        item = self.file()
        self.panel.open()
        self.panel.select(item)
        tools.new_turn("send it to the tablet")
        result = json.loads(tools.run_tool("show_on_tablet", json.dumps({"what": "last_look"})))
        self.assertTrue(result["selected"])
        self.assertEqual(self.tablet.store.shown()[0]["origin"], item)
        self.assertEqual(self.looker.calls, [])
        # naming the screen still means a look; no selection, a self-started turn: the latest look
        tools.new_turn("look at my screen and send it to the tablet")
        result = json.loads(tools.run_tool("show_on_tablet", json.dumps({"what": "last_look"})))
        self.assertNotIn("selected", result)
        self.assertEqual(self.looker.calls, ["screen"])
        newest = self.tablet.store.latest("look")
        self.assertNotEqual(newest["id"], old["id"])
        self.assertEqual(self.tablet.store.shown()[0]["id"], newest["id"])
        tools.new_turn("")
        result = json.loads(tools.run_tool("show_on_tablet", json.dumps({"what": "last_look"})))
        self.assertNotIn("selected", result)
        self.panel.close()
        tools.new_turn("send it to the tablet")
        result = json.loads(tools.run_tool("show_on_tablet", json.dumps({"what": "last_look"})))
        self.assertNotIn("selected", result)
        self.assertEqual(result["shown"], "last_look")
        self.assertEqual(self.board.pushed, [])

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
        panel = tools.SCREENSHOT_TOOL_SCHEMAS[1]["function"]
        self.assertEqual(panel["name"], "screenshots_panel")
        self.assertEqual(panel["parameters"]["properties"]["open"]["type"], "boolean")
        self.assertEqual(panel["parameters"]["required"], ["open"])
        self.assertLess(len(panel["description"]), 400)
        self.assertIn("screenshots_panel", tools.TOOL_MAP)
        self.assertEqual(len(tools.SCREENSHOT_TOOL_SCHEMAS), 2)


if __name__ == "__main__":
    unittest.main()
