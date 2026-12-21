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

import cv2
import numpy as np

from screenshots.library import ITEM_FIELDS, PANEL_MAX, Library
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


if __name__ == "__main__":
    unittest.main()
