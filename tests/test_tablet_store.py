"""The tablet's shown-items store (tablet/store.py) and Markdown blocks (tablet/markdown.py)."""
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np

from tablet.markdown import md_blocks
from tablet.store import SHOWN_MAX, ShownStore


def png(width: int, height: int) -> bytes:
    ok, buf = cv2.imencode(".png", np.full((height, width, 3), 200, np.uint8))
    assert ok
    return buf.tobytes()


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "shown"
        self.changes = 0

        def changed():
            self.changes += 1
        self.store = ShownStore(self.root, on_change=changed)

    def tearDown(self):
        self.tmp.cleanup()

    def size(self, item):
        img = cv2.imread(str(self.root / item["file"]))
        return img.shape[1], img.shape[0]

    def test_a_wide_image_is_resized_to_2048_jpeg(self):
        item = self.store.add_image("look", png(3000, 1000), "the screen")
        self.assertEqual(item["type"], "image")
        self.assertTrue(item["file"].endswith(".jpg"))
        self.assertEqual(self.size(item), (2048, 683))
        self.assertEqual((item["w"], item["h"]), (2048, 683))
        self.assertEqual(item["caption"], "the screen")

    def test_a_small_image_keeps_its_size(self):
        item = self.store.add_image("whiteboard", png(800, 600))
        self.assertEqual(self.size(item), (800, 600))

    def test_an_image_from_a_path(self):
        path = Path(self.tmp.name) / "x.png"
        path.write_bytes(png(100, 50))
        item = self.store.add_image("look", path)
        self.assertEqual(self.size(item), (100, 50))
        item2 = self.store.add_image("look", str(path))
        self.assertEqual(self.size(item2), (100, 50))

    def test_not_an_image(self):
        with self.assertRaises(ValueError):
            self.store.add_image("look", b"not an image")

    def test_text_becomes_blocks(self):
        item = self.store.add_text("text", "# Hi\n\n- **a**\n- b", caption="hi")
        self.assertEqual(item["type"], "text")
        kinds = [b["t"] for b in item["blocks"]]
        self.assertEqual(kinds, ["h", "li", "li"])
        self.assertTrue(item["blocks"][1]["runs"][0]["b"])

    def test_a_mermaid_block_drawn(self):
        item = self.store.add_text("text", "Look:\n\n```mermaid\ngraph TD; A-->B\n```\n",
                                   draw=lambda src: png(400, 200))
        img = [b for b in item["blocks"] if b["t"] == "img"]
        self.assertEqual(len(img), 1)
        self.assertNotIn("png", img[0])
        self.assertTrue((self.root / img[0]["file"]).is_file())
        self.assertEqual((img[0]["w"], img[0]["h"]), (400, 200))

    def test_a_mermaid_block_not_drawn_shows_as_text(self):
        item = self.store.add_text("text", "```mermaid\ngraph TD; A-->\n```", draw=lambda src: None)
        self.assertEqual([b["t"] for b in item["blocks"]], ["code", "note"])
        self.assertEqual(item["blocks"][0]["text"], "graph TD; A-->")
        self.assertEqual(item["blocks"][1]["text"], "couldn't draw this diagram")

    def test_only_the_last_20_are_shown_and_old_files_go(self):
        first = self.store.add_image("look", png(10, 10))
        for _ in range(SHOWN_MAX + 4):
            self.store.add_text("text", "hello")
        shown = self.store.shown()
        self.assertEqual(len(shown), 20)
        self.assertNotIn(first["id"], [i["id"] for i in shown])
        # the look is still the newest kept look (the per-kind keep), so its file stays
        self.assertTrue((self.root / first["file"]).is_file())
        self.assertEqual(len(self.store.items()), 21)

    def test_kept_files_beyond_both_limits_are_deleted(self):
        looks = [self.store.add_image("look", png(10, 10)) for _ in range(SHOWN_MAX + 3)]
        self.assertFalse((self.root / looks[0]["file"]).exists())
        self.assertTrue((self.root / looks[-1]["file"]).exists())

    def test_kept_but_not_shown(self):
        item = self.store.add_image("look", png(10, 10), show=False)
        self.assertEqual(self.store.shown(), [])
        self.assertEqual(self.store.latest("look")["id"], item["id"])
        self.assertIsNone(self.store.latest("whiteboard"))
        shown = self.store.show(item["id"])
        self.assertEqual(self.store.shown()[0]["id"], shown["id"])
        self.assertIsNone(self.store.show("nope"))

    def test_show_latest_brings_its_group(self):
        a = self.store.add_image("whiteboard", png(10, 10), group="g1", show=False)
        b = self.store.add_text("whiteboard", "lines", group="g1", show=False)
        self.store.add_text("text", "other")
        shown = self.store.show_latest("whiteboard")
        self.assertEqual({i["id"] for i in shown}, {a["id"], b["id"]})
        top = [i["id"] for i in self.store.shown()[:2]]
        self.assertEqual(set(top), {a["id"], b["id"]})
        self.assertEqual(self.store.show_latest("look"), [])

    def test_newest_first_and_reshowing_moves_to_top(self):
        a = self.store.add_text("text", "a")
        b = self.store.add_text("text", "b")
        self.assertEqual([i["id"] for i in self.store.shown()], [b["id"], a["id"]])
        self.store.show(a["id"])
        self.assertEqual([i["id"] for i in self.store.shown()], [a["id"], b["id"]])

    def test_it_survives_a_restart(self):
        item = self.store.add_image("look", png(10, 10), "c")
        again = ShownStore(self.root)
        self.assertEqual(again.shown()[0]["id"], item["id"])
        self.assertEqual(again.latest("look")["caption"], "c")

    def test_origin_is_kept(self):
        item = self.store.add_image("screenshot", png(100, 50), origin="m-1")
        self.assertEqual(item["origin"], "m-1")
        again = ShownStore(self.root)
        self.assertEqual(again.items()[0]["origin"], "m-1")
        plain = self.store.add_image("look", png(100, 50))
        self.assertNotIn("origin", plain)

    def test_a_broken_index_starts_empty(self):
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "index.json").write_text("{nope")
        self.assertEqual(ShownStore(self.root).shown(), [])

    def test_on_change_fires(self):
        item = self.store.add_text("text", "a")
        self.store.show(item["id"])
        self.assertEqual(self.changes, 2)

    def test_path_of(self):
        item = self.store.add_image("look", png(10, 10))
        self.assertEqual(self.store.path_of(item["file"]), self.root / item["file"])
        self.assertIsNone(self.store.path_of("../index.json"))
        self.assertIsNone(self.store.path_of("index.json"))
        self.assertIsNone(self.store.path_of("nope.jpg"))

    def test_path_of_serves_only_what_is_shown(self):
        kept = self.store.add_image("look", png(10, 10), show=False)
        self.assertIsNone(self.store.path_of(kept["file"]))
        self.store.show(kept["id"])
        self.assertEqual(self.store.path_of(kept["file"]), self.root / kept["file"])


class MarkdownTests(unittest.TestCase):
    def test_headings_paragraphs_and_lists(self):
        blocks = md_blocks("# Title\n\nSome *soft* text\nwrapped.\n\n1. one\n2. two\n\n> quoted")
        self.assertEqual([b["t"] for b in blocks], ["h", "p", "li", "li", "quote"])
        self.assertEqual(blocks[0]["level"], 1)
        self.assertEqual("".join(r["text"] for r in blocks[1]["runs"]), "Some soft text wrapped.")
        self.assertTrue(blocks[1]["runs"][1]["i"])
        self.assertEqual(blocks[2]["n"], 1)
        self.assertIsNone(md_blocks("- x")[0]["n"])

    def test_inline_code_and_bold(self):
        runs = md_blocks("run `make` **now**")[0]["runs"]
        self.assertEqual([(r["text"], r["code"], r["b"]) for r in runs],
                         [("run ", False, False), ("make", True, False), (" ", False, False),
                          ("now", False, True)])

    def test_code_fence(self):
        blocks = md_blocks("```python\nx = 1\n  y\n```")
        self.assertEqual(blocks, [{"t": "code", "text": "x = 1\n  y"}])

    def test_an_unclosed_fence_runs_to_the_end(self):
        self.assertEqual(md_blocks("```\nab")[0], {"t": "code", "text": "ab"})

    def test_html_is_just_text(self):
        runs = md_blocks("<b>hi</b>")[0]["runs"]
        self.assertEqual(runs[0]["text"], "<b>hi</b>")

    def test_mermaid_without_draw_is_code(self):
        blocks = md_blocks("```mermaid\ngraph TD\n```")
        self.assertEqual(blocks, [{"t": "code", "text": "graph TD"}])

    def test_mermaid_with_draw(self):
        seen = []
        blocks = md_blocks("```mermaid\ngraph TD\n```", draw=lambda s: seen.append(s) or b"PNG")
        self.assertEqual(seen, ["graph TD"])
        self.assertEqual(blocks, [{"t": "img", "png": b"PNG"}])

    def test_empty(self):
        self.assertEqual(md_blocks("   \n\n"), [])


if __name__ == "__main__":
    unittest.main()
