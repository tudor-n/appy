"""screenshots.build and attach_hub: the panel's clicks, the smartboard's feed, a page back and
the board's strip, wired as main.py wires them. A UiBridge with no overlay (taps only), a real
Tablet and LabHub on temp dirs: no board, no clipboard, no real ~/Pictures."""
import os
import tempfile
import time
import unittest
from pathlib import Path

import lab_hub
import screenshots
from screenshots import BOARD_FULL_TURN, GOT_PAGE_TURN
from tablet.hub import Tablet
import tests.test_lab_hub as hub_tests
from tests.test_screenshots_library import png
from ui_bridge import UiBridge


class WiringTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.mine, self.boards = root / "mine", root / "boards"
        self.mine.mkdir()
        self.env = {"APPY_SCREENSHOTS_DIR": str(self.mine), "APPY_SMARTBOARD_DIR": str(self.boards)}
        self.ui = UiBridge(get_effort=lambda: "low", get_mode=lambda: "banter")
        self.taps = []
        self.ui.add_tap(self.taps.append)
        self.tablet = Tablet(root / "tablet", probe=lambda url: False)
        self.hub = lab_hub.build({}, version="jv", tablet=self.tablet, parse=hub_tests.BuildTests.parse)
        self.hub.feed = lab_hub.UiFeed(self.ui)
        self.ui.add_tap(self.hub.feed.on_ui)
        self.said = []
        self.shots = screenshots.build(self.env, ui=self.ui, tablet=self.tablet, say=self.said.append,
                                       cache=root / "cache")
        self.shots.attach_hub(self.hub)

    def tearDown(self):
        self.shots.stop()
        self.tmp.cleanup()

    def file(self, name="drawing.png", mtime=100.0) -> str:
        path = self.mine / name
        path.write_bytes(png(200, 100))
        os.utime(path, (mtime, mtime))
        return next(i["id"] for i in self.shots.library.items() if i["title"] == Path(name).stem)

    def wait_for(self, check, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if (found := check()):
                return found
            time.sleep(0.02)
        self.fail("it never came")

    def test_off_switch(self):
        self.assertIsNone(screenshots.build({"APPY_SCREENSHOTS": "0"}, ui=self.ui))

    def test_the_default_folders(self):
        shots = screenshots.build({}, ui=UiBridge(), cache=Path(self.tmp.name) / "c2")
        self.assertEqual(shots.library.mine_dir, Path.home() / "Pictures/Screenshots")
        self.assertEqual(shots.library.board_dir, Path.home() / "Pictures/Smartboard")
        self.assertIsNone(shots.smartboard)

    def test_drag_onto_a_target_sends_and_reports(self):
        item = self.file()
        self.shots.panel.open()
        first = self.hub.feed.wait(0, "", 0)
        self.ui.handle({"type": "screenshot_send", "id": item, "to": "smartboard"})
        sent = self.wait_for(lambda: [t for t in self.taps if t.get("type") == "screenshot_sent"])
        self.assertEqual(sent, [{"type": "screenshot_sent", "id": item, "to": "smartboard", "error": None}])
        got = self.hub.feed.wait(first["seq"], first["boot"], 0)
        pushes = [m for m in got["messages"] if m["type"] == "smartboard_push"]
        self.assertEqual([m["item"] for m in pushes], [item])
        self.assertNotIn("screenshot_sent", [m["type"] for m in got["messages"]])
        # a board that reloads before it acks gets it again
        self.assertEqual(self.hub.feed.wait(0, "", 0)["messages"][-1], pushes[0])

    def test_a_late_drop_is_not_carried_out(self):
        # the overlay queues a drop while its socket is down and sends it on reconnect, after
        # its card already said "Appy didn't answer": only a drop from the open panel counts
        item = self.file()
        self.ui.handle({"type": "screenshot_send", "id": item, "to": "smartboard"})
        sent = self.wait_for(lambda: [t for t in self.taps if t.get("type") == "screenshot_sent"])
        self.assertTrue(sent[0]["error"])
        self.assertEqual(self.shots.smartboard.pending(), [])
        self.shots.panel.open()
        self.ui.handle({"type": "screenshot_send", "id": "m-not-listed", "to": "tablet"})
        sent = self.wait_for(lambda: [t for t in self.taps if t.get("type") == "screenshot_sent"][1:])
        self.assertTrue(sent[0]["error"])
        self.assertEqual(self.tablet.store.shown(), [])

    def test_a_full_board_is_said_at_most_once_a_minute(self):
        item = self.file()
        for _ in range(3):
            push = self.shots.smartboard.push(item)
            self.hub.smartboard_ack([push["id"]], "full")
        self.assertEqual(self.said, [BOARD_FULL_TURN])
        self.shots.smartboard.clock = lambda: time.time() + 61
        push = self.shots.smartboard.push(item)
        self.hub.smartboard_ack([push["id"]], "full")
        self.assertEqual(self.said, [BOARD_FULL_TURN, BOARD_FULL_TURN])

    def test_the_sweep_keeps_what_pending_pushes_need(self):
        item = self.file()
        push = self.shots.smartboard.push(item)
        copy = self.shots.smartboard.copy(item)
        self.shots.smartboard.ack([push["id"]])  # now only the strip holds it
        stray = copy.parent / "0000000000000000.png"
        stray.write_bytes(b"old")
        self.shots.library.sweep()
        self.assertTrue(copy.is_file())
        self.assertFalse(stray.exists())
        other = self.file("other.png", 50)
        self.shots.smartboard.push(other)
        other_copy = self.shots.smartboard.copy(other)
        # the strip also lists it now: drop the strip
        (self.shots.cache / "sent.json").unlink()
        self.shots.library.sweep()
        self.assertTrue(other_copy.is_file())  # pending still needs it

    def test_a_drop_that_fails_says_why(self):
        self.shots.panel.open()
        self.ui.handle({"type": "screenshot_send", "id": "m-nothing", "to": "tablet"})
        sent = self.wait_for(lambda: [t for t in self.taps if t.get("type") == "screenshot_sent"])
        self.assertTrue(sent[0]["error"])

    def test_a_click_selects(self):
        item = self.file()
        self.shots.panel.open()
        self.ui.handle({"type": "screenshot_select", "id": item})
        self.assertEqual(self.shots.panel.selected()["id"], item)
        self.ui.handle({"type": "screenshots_closed"})
        self.assertIsNone(self.shots.panel.selected())
        self.assertFalse(self.shots.panel.is_open)

    def test_a_page_back_is_said_once_and_listed(self):
        self.file()
        self.shots.panel.open()
        item = self.hub.smartboard_page(png(40, 30))
        self.assertEqual(self.said, [GOT_PAGE_TURN])
        panels = [t for t in self.taps if t.get("type") == "screenshots"]
        self.assertEqual(panels[-1]["items"][0]["id"], item["id"])
        self.assertEqual(panels[-1]["items"][0]["label"], "Smartboard")

    def test_a_full_board_is_said(self):
        item = self.file()
        push = self.shots.smartboard.push(item)
        self.assertEqual(self.hub.smartboard_ack([push["id"]], "full"), 1)
        self.assertEqual(self.said, [BOARD_FULL_TURN])

    def test_the_strip_card(self):
        item = self.file()
        self.shots.sender.send(item, "smartboard")
        self.hub.refresh(force=True)
        self.assertEqual(self.hub.snapshot()["cards"]["pictures"]["items"][0]["id"], item)
        self.assertEqual(self.hub.picture(item).suffix, ".png")

    def test_the_board_cannot_send(self):
        item = self.file()
        for message in ({"type": "screenshot_send", "id": item, "to": "smartboard"},
                        {"type": "screenshot_select", "id": item}, {"type": "screenshots_closed"}):
            with self.assertRaises(ValueError):
                self.hub.feed.act(message)


if __name__ == "__main__":
    unittest.main()
