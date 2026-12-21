"""Pushes to the Lab Hub's smartboard (screenshots/smartboard.py): a pending list the board
acknowledges, kept across a restart. Temp dirs and fakes only: no board, no real ~/Pictures."""
import tempfile
import unittest
from pathlib import Path

from lab_hub import LabHub
from screenshots.library import Library
from screenshots.smartboard import PENDING_MAX, PENDING_MAX_S, Smartboard
from tablet.store import ShownStore
from tests.test_screenshots_library import png


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class SmartboardCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.mine = root / "mine"
        self.mine.mkdir()
        self.store = ShownStore(root / "shown")
        self.lib = Library(self.mine, root / "board", root / "cache", store=self.store)
        self.clock = Clock()
        self.pushed = []
        self.path = root / "cache" / "pending.json"
        self.board = Smartboard(self.path, self.lib, feed_push=self.pushed.append, clock=self.clock)

    def tearDown(self):
        self.lib.stop()
        self.tmp.cleanup()

    def file(self, name="a.png", data=None) -> str:
        (self.mine / name).write_bytes(data if data is not None else png(300, 200))
        return next(i["id"] for i in self.lib.items() if i["title"] == Path(name).stem)


class PushTests(SmartboardCase):
    def test_push_then_ack(self):
        item_id = self.file()
        msg = self.board.push(item_id)
        self.assertEqual(msg["type"], "smartboard_push")
        self.assertRegex(msg["id"], r"^p-[0-9a-f]{8}$")
        self.assertEqual(msg["item"], item_id)
        self.assertEqual(msg["title"], "a")
        self.assertEqual(msg["at"], round(self.clock.t))
        self.assertEqual(set(msg), {"type", "id", "item", "title", "at"})
        self.assertEqual(self.pushed, [msg])
        self.assertEqual(self.board.pending(), [msg])
        self.assertTrue(self.board.servable(item_id))
        self.assertEqual(self.board.ack([msg["id"]]), 1)
        self.assertEqual(self.board.pending(), [])
        self.assertTrue(self.board.servable(item_id))  # in the strip now
        self.assertEqual(self.board.ack([msg["id"]]), 0)
        for bad in ("x", [1], None, {"ids": []}):
            with self.assertRaises(ValueError):
                self.board.ack(bad)

    def test_pending_survives_restart_and_expires(self):
        item_id = self.file()
        msg = self.board.push(item_id)
        again = Smartboard(self.path, self.lib, clock=self.clock)
        self.assertEqual(again.pending(), [msg])
        self.clock.t += PENDING_MAX_S + 1
        self.assertEqual(again.pending(), [])
        self.clock.t += 10
        msgs = [again.push(item_id) for _ in range(12)]
        self.assertEqual(len(again.pending()), PENDING_MAX)
        self.assertEqual(again.pending(), msgs[2:])

    def test_a_broken_file_is_not_queued(self):
        junk = self.file("junk.png", b"not a picture")
        with self.assertRaises(ValueError):
            self.board.push(junk)
        self.assertEqual(self.board.pending(), [])
        self.assertEqual(self.pushed, [])
        self.assertFalse(self.lib.in_strip(junk))
        with self.assertRaises(KeyError):
            self.board.push("m-nothing")

    def test_a_full_board_is_told_once(self):
        fulls = []
        self.board.on_full = lambda: fulls.append(1)
        msg = self.board.push(self.file())
        self.assertEqual(self.board.ack([msg["id"]], reason="full"), 1)
        self.assertEqual(fulls, [1])
        self.board.ack([msg["id"]], reason="full")  # acked again: not news
        self.assertEqual(fulls, [1])
        other = self.board.push(self.file("b.png"))
        self.board.ack([other["id"]], reason="missing")
        self.assertEqual(fulls, [1])
        with self.assertRaises(ValueError):
            self.board.ack([other["id"]], reason=3)

    def test_a_pruned_look_is_still_served(self):
        look = self.store.add_image("look", png(400, 300), "the screen", show=False)
        item_id = "a-" + look["id"]
        self.board.push(item_id)
        for n in range(25):
            self.store.add_image("look", png(40, 30), f"look {n}", show=False)
        self.assertIsNone(self.lib.get(item_id))  # the store pruned it
        hub = LabHub({})
        hub.library, hub.smartboard = self.lib, self.board
        path = hub.picture(item_id)
        self.assertTrue(path.is_file())
        self.assertEqual(path.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")


if __name__ == "__main__":
    unittest.main()
