"""The overlay's screenshots panel (screenshots/panel.py) and the one send behind every way of
asking (screenshots/send.py). A fake overlay, a real Library and Tablet on temp dirs, a fake
smartboard: no clipboard, no board, no real ~/Pictures."""
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from screenshots.library import Library
from screenshots.panel import Panel
from screenshots.send import Sender
from tablet.hub import Tablet
from ui_bridge import UiBridge
from tests.test_screenshots_library import png


class FakeUi:
    def __init__(self):
        self.sent = []

    def screenshots(self, items, selected):
        self.sent.append(("screenshots", [i["id"] for i in items], selected))

    def screenshots_close(self):
        self.sent.append(("close",))

    def screenshot_sent(self, item_id, to, error=None):
        self.sent.append(("sent", item_id, to, error))


class FakeSmartboard:
    def __init__(self, library):
        self.library, self.pushed = library, []

    def push(self, item_id):
        if self.library.get(item_id) is None:
            raise KeyError(item_id)
        self.library.board_copy(item_id)
        self.library.mark_sent(item_id, "smartboard")
        self.pushed.append(item_id)
        return {"type": "smartboard_push", "id": "p-00000001", "item": item_id}


class PanelCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.mine = root / "mine"
        self.mine.mkdir()
        self.tablet = Tablet(root / "tablet", probe=lambda url: False)
        self.lib = Library(self.mine, root / "board", root / "cache", store=self.tablet.store)
        self.ui = FakeUi()
        self.panel = Panel(self.ui, self.lib, poll_s=0.05)
        self.board = FakeSmartboard(self.lib)
        self.sender = Sender(self.lib, tablet=self.tablet, smartboard=self.board)

    def tearDown(self):
        self.panel.closed()
        self.tmp.cleanup()

    def file(self, name="a.png", mtime=100.0, data=None) -> str:
        path = self.mine / name
        path.write_bytes(data if data is not None else png())
        os.utime(path, (mtime, mtime))
        return next(i["id"] for i in self.lib.items() if i["title"] == Path(name).stem)


class PanelTests(PanelCase):
    def test_open_lists_and_close_hides(self):
        a, b = self.file("a.png", 100), self.file("b.png", 200)
        self.assertEqual(self.panel.open(), 2)
        self.assertTrue(self.panel.is_open)
        self.assertEqual(self.ui.sent, [("screenshots", [b, a], None)])
        self.panel.close()
        self.assertFalse(self.panel.is_open)
        self.assertEqual(self.ui.sent[-1], ("close",))

    def test_open_with_nothing(self):
        self.assertEqual(self.panel.open(), 0)
        self.assertTrue(self.panel.is_open)

    def test_select_only_a_listed_item_while_open(self):
        a = self.file()
        self.panel.select(a)
        self.assertIsNone(self.panel.selected())  # closed
        self.panel.open()
        self.panel.select("m-nothing")
        self.assertIsNone(self.panel.selected())
        self.panel.select(a)
        self.assertEqual(self.panel.selected()["id"], a)

    def test_closing_forgets_the_selection(self):
        a = self.file()
        self.panel.open()
        self.panel.select(a)
        self.panel.close()
        self.assertIsNone(self.panel.selected())
        self.panel.open()
        self.assertIsNone(self.panel.selected())
        self.panel.select(a)
        self.panel.closed()  # its ✕: the last word to the overlay is "closed"
        self.assertEqual(self.ui.sent[-1], ("close",))
        self.assertIsNone(self.panel.selected())
        self.assertFalse(self.panel.is_open)

    def test_refresh_only_when_something_changed(self):
        self.file("a.png", 100)
        self.panel.open()
        self.panel.refresh()
        self.assertEqual(len(self.ui.sent), 1)
        b = self.file("b.png", 200)
        self.panel.refresh()
        self.assertEqual(len(self.ui.sent), 2)
        self.assertEqual(self.ui.sent[-1][1][0], b)
        self.panel.close()
        self.file("c.png", 300)
        self.panel.refresh()
        self.assertEqual(self.ui.sent[-1], ("close",))

    def test_it_polls_while_open(self):
        self.file("a.png", 100)
        self.panel.open()
        c = self.file("c.png", 300)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and self.ui.sent[-1][1][0] != c:
            time.sleep(0.02)
        self.assertEqual(self.ui.sent[-1][1][0], c)

    def test_the_selection_rides_a_refresh(self):
        a = self.file("a.png", 100)
        self.panel.open()
        self.panel.select(a)
        self.file("b.png", 200)
        self.panel.refresh()
        self.assertEqual(self.ui.sent[-1][2], a)

    def test_sent_tells_the_overlay(self):
        self.panel.sent("m-1", "tablet", None)
        self.assertEqual(self.ui.sent[-1], ("sent", "m-1", "tablet", None))


class SendTests(PanelCase):
    def test_send_to_the_smartboard(self):
        a = self.file()
        result = self.sender.send(a, "smartboard")
        self.assertEqual(self.board.pushed, [a])
        self.assertEqual(result, {"sent": "smartboard", "id": a, "title": "a",
                                  "note": "It's on the smartboard now."})
        self.assertTrue(self.lib.in_strip(a))

    def test_send_his_screenshot_to_the_tablet(self):
        a = self.file()
        result = self.sender.send(a, "tablet")
        self.assertEqual(result["sent"], "tablet")
        self.assertEqual(result["note"], "It's on the tablet now.")
        top = self.tablet.store.shown()[0]
        self.assertEqual((top["kind"], top["origin"], top["caption"]), ("screenshot", a, "a"))
        self.assertEqual([i["id"] for i in self.lib.items()], [a])  # listed once
        self.assertEqual([r["id"] for r in self.lib.board_strip()], [a])

    def test_send_a_page_to_the_tablet(self):
        page = self.lib.add_board_page(png(30, 20))
        self.sender.send(page["id"], "tablet")
        self.assertEqual(self.tablet.store.shown()[0]["kind"], "smartboard")

    def test_send_a_look_to_the_tablet(self):
        look = self.tablet.store.add_image("look", png(), "the screen", show=False)
        before = len(self.tablet.store.items())
        result = self.sender.send("a-" + look["id"], "tablet")
        self.assertEqual(result["sent"], "tablet")
        self.assertEqual(len(self.tablet.store.items()), before)
        self.assertEqual(self.tablet.store.shown()[0]["id"], look["id"])

    def test_send_errors(self):
        a = self.file()
        self.assertIn("error", self.sender.send("m-nothing", "smartboard"))
        self.assertIn("error", self.sender.send(a, "fridge"))
        self.assertEqual(Sender(self.lib).send(a, "smartboard"), {"error": "The smartboard isn't set up."})
        self.assertEqual(Sender(self.lib).send(a, "tablet"), {"error": "The tablet isn't set up."})
        junk = self.file("junk.png", 50, data=b"not a picture")
        self.assertIn("error", self.sender.send(junk, "smartboard"))
        self.assertIn("error", self.sender.send(junk, "tablet"))
        self.assertEqual(self.board.pushed, [])



class SlowLibrary:
    """A library whose scan takes a while (his folder on a busy disk)."""

    def __init__(self, delay=0.4):
        self.delay, self.n = delay, 0
        self.started = threading.Event()

    def items(self, limit=120):
        self.started.set()
        time.sleep(self.delay)
        self.n += 1
        return [{"id": f"m-{self.n}", "source": "mine", "label": "Screenshot", "title": "a",
                 "at": self.n, "path": "/nowhere/a.png", "thumb": ""}]

    def get(self, item_id):
        return None

    def version(self):  # what an older Panel asked for: a scan too
        from screenshots.library import version_of
        return version_of(self.items())


class PanelRaceTests(unittest.TestCase):
    def test_closing_while_a_refresh_runs_stays_closed(self):
        ui = UiBridge()
        ui.emit = lambda payload: None
        lib = SlowLibrary(delay=0)
        panel = Panel(ui, lib, poll_s=60)
        ui.on_screenshots_closed = panel.closed  # as screenshots.build wires it
        panel.open()
        lib.delay = 0.4
        lib.started.clear()
        worker = threading.Thread(target=panel.refresh)
        worker.start()
        self.assertTrue(lib.started.wait(2))
        ui.handle({"type": "screenshots_closed"})  # its ✕ while the scan runs
        worker.join(3)
        self.assertIsNone(ui.last_screenshots)
        self.assertIn({"type": "screenshots_close"}, ui.replay())
        self.assertFalse(panel.is_open)

    def test_a_click_never_waits_on_a_scan(self):
        ui = FakeUi()
        lib = SlowLibrary(delay=0)
        panel = Panel(ui, lib, poll_s=60)
        panel.open()
        lib.delay = 1.0
        lib.started.clear()
        worker = threading.Thread(target=panel.refresh)
        worker.start()
        self.assertTrue(lib.started.wait(2))
        t0 = time.monotonic()
        panel.select("m-1")
        panel.closed()
        self.assertLess(time.monotonic() - t0, 0.3)
        worker.join(3)
        self.assertEqual(ui.sent[-1], ("close",))  # the late scan sent nothing after it

    def test_lists(self):
        ui = FakeUi()
        panel = Panel(ui, SlowLibrary(delay=0), poll_s=60)
        self.assertFalse(panel.lists("m-1"))
        panel.open()
        self.assertTrue(panel.lists("m-1"))
        self.assertFalse(panel.lists("m-9"))
        panel.closed()
        self.assertFalse(panel.lists("m-1"))


class SendFailureTests(PanelCase):
    def test_a_disk_error_is_an_answer_not_a_crash(self):
        a = self.file()
        with mock.patch.object(self.tablet.store, "add_image", side_effect=OSError(28, "No space left on device")):
            result = self.sender.send(a, "tablet")
        self.assertIn("No space left", result["error"])


if __name__ == "__main__":
    unittest.main()
