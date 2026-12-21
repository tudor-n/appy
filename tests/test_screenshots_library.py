"""The screenshots library (screenshots/library.py, screenshots/thumbs.py): Tudor's folder, Appy's
own images and the pages back from the smartboard, as one list. Temp dirs only: never his real
~/Pictures."""
import os
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

import re
import struct
import zlib

from screenshots.library import (ITEM_FIELDS, PAGE_MAX, PANEL_MAX, STRIP_MAX, Library,
                                  png_size)
from screenshots.thumbs import cache_name, fitted_jpeg
from tablet.store import ShownStore


def png(width: int = 64, height: int = 48, shade: int = 200) -> bytes:
    ok, buf = cv2.imencode(".png", np.full((height, width, 3), shade, np.uint8))
    assert ok
    return buf.tobytes()


def tree(root: Path) -> dict:
    """name -> (bytes, mtime_ns) for every entry under root."""
    out = {}
    for path in sorted(root.rglob("*")):
        st = path.stat()
        out[str(path.relative_to(root))] = (path.read_bytes() if path.is_file() else None, st.st_mtime_ns)
    return out


class LibraryCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.mine, self.board, self.cache = root / "mine", root / "board", root / "cache"
        self.mine.mkdir()
        self.board.mkdir()
        self.store = ShownStore(root / "shown")
        self.libs = []

    def tearDown(self):
        for lib in self.libs:
            lib.stop()
        self.tmp.cleanup()

    def lib(self, **kw) -> Library:
        lib = Library(self.mine, self.board, self.cache, store=self.store, **kw)
        self.libs.append(lib)
        return lib

    def put(self, name: str, data: bytes | None = None, mtime: float | None = None, where=None) -> Path:
        path = (where or self.mine) / name
        path.write_bytes(png() if data is None else data)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def look(self, created: float, kind: str = "look", caption: str = "the screen", **kw) -> dict:
        item = self.store.add_image(kind, png(), caption, show=False, **kw)
        for it in self.store._items:  # the test sets when it was taken
            if it["id"] == item["id"]:
                it["created"] = datetime.fromtimestamp(created).isoformat(timespec="seconds")
        return item


def crafted_png(width: int, height: int) -> bytes:
    """A PNG signature and an IHDR claiming width x height (no pixels behind it)."""
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    chunk = struct.pack(">I", len(ihdr)) + b"IHDR" + ihdr + struct.pack(">I", zlib.crc32(b"IHDR" + ihdr))
    return b"\x89PNG\r\n\x1a\n" + chunk


class BoardTests(LibraryCase):
    def test_board_copy_is_fitted_and_cached(self):
        self.put("wide.png", data=png(4000, 1000))
        lib = self.lib()
        item_id = lib.items()[0]["id"]
        copy = lib.board_copy(item_id)
        self.assertEqual(copy.suffix, ".png")  # Tudor: PNG, so CAD line art stays crisp
        self.assertEqual(copy.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        img = cv2.imread(str(copy))
        self.assertEqual((img.shape[1], img.shape[0]), (2048, 512))
        mtime = copy.stat().st_mtime_ns
        time.sleep(0.01)
        self.assertEqual(lib.board_copy(item_id), copy)
        self.assertEqual(copy.stat().st_mtime_ns, mtime)
        self.assertFalse(str(copy).startswith(str(self.mine)))
        with self.assertRaises(KeyError):
            lib.board_copy("m-nothing")
        self.put("junk.png", data=b"nope", mtime=10)
        junk = next(i["id"] for i in lib.items() if i["title"] == "junk")
        with self.assertRaises(ValueError):
            lib.board_copy(junk)

    def test_a_page_comes_back(self):
        changed = []
        lib = self.lib(on_change=lambda: changed.append(1))
        data = png(300, 200)
        item = lib.add_board_page(data)
        files = os.listdir(self.board)
        self.assertEqual(len(files), 1)
        self.assertRegex(files[0], r"^smartboard-\d{8}-\d{6}\.png$")
        self.assertEqual((self.board / files[0]).read_bytes(), data)
        self.assertEqual(item["source"], "smartboard")
        self.assertEqual(item["id"], "b-" + files[0][:-4])
        top = lib.items()[0]
        self.assertEqual((top["source"], top["label"], top["id"]), ("smartboard", "Smartboard", item["id"]))
        self.assertTrue(changed)
        second = lib.add_board_page(png(10, 10))
        self.assertNotEqual(second["id"], item["id"])
        self.assertEqual(len(os.listdir(self.board)), 2)

    def test_a_page_makes_its_folder(self):
        lib = Library(self.mine, self.board / "new", self.cache)
        self.libs.append(lib)
        lib.add_board_page(png(10, 10))
        self.assertEqual(len(os.listdir(self.board / "new")), 1)

    def test_page_refusals(self):
        lib = self.lib()
        for bad in (b"GIF89a" + b"\0" * 100, png(30, 30)[:20], crafted_png(50000, 10),
                    b"\x89PNG\r\n\x1a\n" + b"\0" * (PAGE_MAX - 7)):
            with self.assertRaises(ValueError):
                lib.add_board_page(bad)
        self.assertEqual(os.listdir(self.board), [])
        self.assertEqual(png_size(png(30, 20)), (30, 20))
        with self.assertRaises(ValueError):
            png_size(crafted_png(10, 20000))

    def test_pages_are_never_pruned(self):
        lib = self.lib()
        for _ in range(30):
            lib.add_board_page(png(10, 10))
        self.assertEqual(len(os.listdir(self.board)), 30)
        self.assertEqual(sum(1 for i in lib.items() if i["source"] == "smartboard"), 30)


class StripTests(LibraryCase):
    def test_the_strip_lists_only_what_was_sent(self):
        self.put("a.png", mtime=100)
        self.put("b.png", mtime=200)
        self.put("c.png", mtime=300)
        lib = self.lib()
        ids = {i["title"]: i["id"] for i in lib.items()}
        shown = self.look(50, caption="shown one")
        self.look(60, caption="kept one")
        self.store.show(shown["id"])
        time.sleep(1.1)  # the store's shown_at is to the second
        lib.mark_sent(ids["a"], "smartboard")
        strip = lib.board_strip()
        self.assertEqual([r["id"] for r in strip], [ids["a"], "a-" + shown["id"]])
        self.assertEqual(set(strip[0]), {"id", "title", "label", "at"})
        self.assertEqual(strip[0]["label"], "Screenshot")
        self.assertTrue(lib.in_strip(ids["a"]))
        self.assertFalse(lib.in_strip(ids["b"]))
        # a copy of his file on the tablet shows under the file's own id, once
        self.store.add_image("screenshot", png(), "b", show=True, origin=ids["b"])
        lib.mark_sent(ids["b"], "tablet")
        strip = lib.board_strip()
        self.assertEqual([r["id"] for r in strip].count(ids["b"]), 1)
        self.assertEqual(strip[0]["id"], ids["b"])

    def test_the_strip_is_bounded(self):
        for n in range(12):
            self.put(f"s{n}.png", mtime=100 + n)
        lib = self.lib()
        for item in lib.items():
            lib.mark_sent(item["id"], "smartboard")
        self.assertEqual(len(lib.board_strip()), STRIP_MAX)

    def test_what_no_longer_resolves_is_skipped(self):
        path = self.put("gone.png", mtime=100)
        lib = self.lib()
        lib.mark_sent(lib.items()[0]["id"], "smartboard")
        path.unlink()
        self.assertEqual(lib.board_strip(), [])

    def test_the_sent_log_survives_a_new_library(self):
        self.put("a.png", mtime=100)
        lib = self.lib()
        lib.mark_sent(lib.items()[0]["id"], "tablet")
        self.assertEqual(self.lib().board_strip(), lib.board_strip())
        self.assertEqual(len(self.lib().board_strip()), 1)


class ListTests(LibraryCase):
    def test_one_list_newest_first(self):
        self.put("a.png", mtime=100)
        self.put("b.png", mtime=300)
        self.look(200)
        self.put("smartboard-1.png", mtime=400, where=self.board)
        items = self.lib().items()
        self.assertEqual([i["source"] for i in items], ["smartboard", "mine", "look", "mine"])
        self.assertEqual([i["label"] for i in items], ["Smartboard", "Screenshot", "Appy", "Screenshot"])
        for item in items:
            self.assertEqual(set(item), set(ITEM_FIELDS))
        self.assertEqual([i["id"][:2] for i in items], ["b-", "m-", "a-", "m-"])
        self.assertEqual(items[1]["title"], "b")
        self.assertEqual(items[2]["title"], "the screen")
        self.assertEqual(items[2]["at"], 200)
        self.assertEqual(items[0]["title"], "Smartboard page")
        self.assertTrue(Path(items[1]["path"]).is_absolute())

    def test_store_texts_and_copies_are_not_listed(self):
        self.store.add_text("text", "# hello")
        self.look(100, kind="screenshot", origin="m-abc")
        self.look(150, kind="look", origin="m-abc")
        wb = self.look(200, kind="whiteboard", caption="the board")
        items = self.lib().items()
        self.assertEqual([i["id"] for i in items], ["a-" + wb["id"]])
        self.assertEqual(items[0]["label"], "Whiteboard")
        self.assertEqual(items[0]["source"], "whiteboard")

    def test_the_folder_is_read_only(self):
        self.put("a.png", mtime=100)
        self.put("b.jpg", data=cv2.imencode(".jpg", np.zeros((40, 40, 3), np.uint8))[1].tobytes())
        self.put("junk.png", data=b"not an image")
        (self.mine / "sub").mkdir()
        before = tree(self.mine)
        lib = self.lib()
        items = lib.items()
        for item in items:
            try:
                lib.thumb_now(item["id"])
            except ValueError:
                pass
        lib.start()
        time.sleep(0.3)
        lib.stop()
        self.assertEqual(tree(self.mine), before)

    def test_no_folder_is_an_empty_list(self):
        lib = Library(self.mine / "nope", self.board / "nope", self.cache)
        self.libs.append(lib)
        self.assertEqual(lib.items(), [])
        self.assertIsNone(lib.get("m-123"))

    def test_odd_files_never_break_the_list(self):
        good = self.put("good.png", data=png(1000, 400), mtime=500)
        self.put("junk.png", data=b"this is text, not a picture", mtime=400)
        self.put("half.png", data=png(300, 300)[:100], mtime=300)
        self.put("notes.txt", data=b"hello", mtime=200)
        (self.mine / "folder.png").mkdir()
        lib = self.lib()
        items = lib.items()
        self.assertEqual(sorted(i["title"] for i in items), ["good", "half", "junk"])
        broken = [i for i in items if i["title"] in ("junk", "half")]
        for item in broken:
            self.assertEqual(item["thumb"], "")
            with self.assertRaises(ValueError):
                lib.thumb_now(item["id"])
        thumb = lib.thumb_now(next(i["id"] for i in items if i["title"] == "good"))
        img = cv2.imread(str(thumb))
        self.assertLessEqual(max(img.shape[:2]), 256)
        self.assertEqual(good.read_bytes(), png(1000, 400))
        # after a scan the broken ones are still listed, still without a thumb
        lib.start()
        time.sleep(0.3)
        again = {i["title"]: i["thumb"] for i in lib.items()}
        self.assertEqual(again["junk"], "")
        self.assertEqual(again["half"], "")
        self.assertTrue(Path(again["good"]).is_file())

    def test_listing_never_waits_for_thumbnails(self):
        for n in range(150):
            self.put(f"shot-{n:03}.png", mtime=1000 + n)
        made = threading.Event()

        def slow(src: Path, dest: Path) -> None:
            time.sleep(0.5)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(fitted_jpeg(src, 256, 80)[0])
        lib = self.lib(thumbnail=slow, on_change=made.set)
        t0 = time.monotonic()
        items = lib.items()
        self.assertLess(time.monotonic() - t0, 0.3)
        self.assertEqual(len(items), PANEL_MAX)
        self.assertTrue(all(i["thumb"] == "" for i in items))
        self.assertEqual(items[0]["title"], "shot-149")
        lib.start()
        self.assertTrue(made.wait(5))
        newest = lib.items()[0]
        self.assertEqual(newest["title"], "shot-149")
        self.assertTrue(Path(newest["thumb"]).is_file())

    def test_a_rewritten_file_gets_a_new_thumb(self):
        path = self.put("a.png", mtime=100)
        lib = self.lib()
        first = lib.thumb_now(lib.items()[0]["id"])
        self.assertEqual(lib.items()[0]["thumb"], str(first))
        path.write_bytes(png(80, 80, shade=20))
        os.utime(path, (200, 200))
        lib.thumb_now(lib.items()[0]["id"])
        thumb = lib.items()[0]["thumb"]
        self.assertNotEqual(thumb, str(first))
        self.assertTrue(Path(thumb).is_file())

    def test_version_moves_only_on_change(self):
        self.put("a.png", mtime=100)
        lib = self.lib()
        v = lib.version()
        self.assertEqual(lib.version(), v)
        self.put("b.png", mtime=200)
        self.assertNotEqual(lib.version(), v)

    def test_get_finds_an_item(self):
        self.put("a.png", mtime=100)
        lib = self.lib()
        item = lib.items()[0]
        self.assertEqual(lib.get(item["id"]), item)
        self.assertIsNone(lib.get("m-nothing"))
        with self.assertRaises(KeyError):
            lib.thumb_now("m-nothing")


class ThumbTests(unittest.TestCase):
    def test_fitted_never_upscales_and_cache_name_follows_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.png"
            path.write_bytes(png(100, 50))
            data, w, h = fitted_jpeg(path, 256, 80)
            self.assertEqual((w, h), (100, 50))
            self.assertEqual(cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR).shape[:2], (50, 100))
            path.write_bytes(png(4000, 1000))
            name = cache_name(path)
            self.assertEqual(fitted_jpeg(path, 256, 80)[1:], (256, 64))
            os.utime(path, (5, 5))
            self.assertNotEqual(cache_name(path), name)
            (Path(tmp) / "bad.png").write_bytes(b"nope")
            with self.assertRaises(ValueError):
                fitted_jpeg(Path(tmp) / "bad.png", 256, 80)



class CacheTests(LibraryCase):
    def test_the_sweep_drops_stale_thumbs_and_unused_copies(self):
        path = self.put("a.png", mtime=100)
        lib = self.lib()
        item = lib.items()[0]["id"]
        old_thumb = lib.thumb_now(item)
        old_copy = lib.board_copy(item)
        path.write_bytes(png(90, 90, shade=10))
        os.utime(path, (200, 200))
        new_thumb = lib.thumb_now(item)
        kept = lib.board_copy(item)
        lib.keep_board = lambda: {kept.name}
        before = tree(self.mine)
        lib.sweep()
        self.assertFalse(old_thumb.exists())
        self.assertTrue(new_thumb.is_file())
        self.assertFalse(old_copy.exists())
        self.assertTrue(kept.is_file())
        self.assertEqual(tree(self.mine), before)  # his folder untouched
        lib.keep_board = None
        lib.sweep()
        self.assertFalse(kept.exists())  # neither pending nor in the strip

    def test_the_sweep_keeps_the_strips_copies(self):
        self.put("a.png", mtime=100)
        lib = self.lib()
        item = lib.items()[0]["id"]
        copy = lib.board_copy(item)
        lib.mark_sent(item, "smartboard")
        lib.sweep()
        self.assertTrue(copy.is_file())

    def test_the_failed_list_forgets_files_gone(self):
        path = self.put("junk.png", data=b"nope", mtime=100)
        lib = self.lib()
        with self.assertRaises(ValueError):
            lib.thumb_now(lib.items()[0]["id"])
        self.assertEqual(len(lib._failed), 1)
        path.unlink()
        lib.sweep()
        self.assertEqual(lib._failed, set())

    def test_no_temp_files_are_left(self):
        self.put("a.png", mtime=100)
        lib = self.lib()
        item = lib.items()[0]["id"]
        lib.thumb_now(item)
        lib.board_copy(item)
        leftovers = [p for p in self.cache.rglob("*") if p.name.endswith(".tmp")]
        self.assertEqual(leftovers, [])

    def test_a_page_with_too_many_pixels(self):
        with self.assertRaises(ValueError):
            png_size(crafted_png(10000, 10000))
        self.assertEqual(png_size(crafted_png(8000, 8000)), (8000, 8000))

    def test_a_page_is_answered_even_if_the_listing_misses_it(self):
        lib = self.lib()
        with mock.patch.object(Library, "get", return_value=None):
            item = lib.add_board_page(png(10, 10))
        self.assertTrue(item["id"].startswith("b-smartboard-"))
        self.assertEqual(item["source"], "smartboard")
        self.assertTrue(Path(item["path"]).is_file())


if __name__ == "__main__":
    unittest.main()
