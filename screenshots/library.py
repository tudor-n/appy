"""Every screenshot Tudor might want, as one list, newest first (the overlay's screenshots panel).

The sources, each with its own id and label:
- Tudor's own screenshots: the files in his screenshot folder (Spectacle's, `MINE_DIR`;
  `APPY_SCREENSHOTS_DIR`), flat, `EXTS` only. id `"m-" + sha1(name)[:12]`, label "Screenshot",
  `at` its mtime, `title` its name without the extension. THE FOLDER IS READ ONLY: nothing here
  writes, moves or deletes there; thumbnails and copies go to Appy's cache (`CACHE`).
- Appy's own images in the tablet's store (tablet/store.py): what he took when asked to look
  (kind "look", label "Appy") and whiteboard photos (kind "whiteboard", label "Whiteboard"), shown
  or not. id `"a-" + store id`, `at` when it was made, `title` its caption. A store image with an
  `origin` is a copy of a library item put on the tablet (screenshots/send.py): never listed twice.
- Pages sent back from the Lab Hub's smartboard (`BOARD_DIR`, `~/Pictures/Smartboard`;
  `APPY_SMARTBOARD_DIR`), kept forever, never pruned. id `"b-" + stem`, label "Smartboard".

A folder is listed again only when its mtime moved (each file is still stat'ed per call, so a
rewritten file gets a new thumb). Thumbnails are made on one background thread, newest first; a
listing never waits for them (an item without one has `thumb` ""), and a file that can't be read
(not an image, half written) is remembered until it changes, so it isn't retried in a loop.
"""
from __future__ import annotations

import hashlib
import os
import stat
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Callable

from screenshots.thumbs import cache_name, fitted_jpeg

MINE_DIR = Path.home() / "Pictures/Screenshots"
BOARD_DIR = Path.home() / "Pictures/Smartboard"
CACHE = Path.home() / ".local/share/appy/screenshots"
EXTS = (".png", ".jpg", ".jpeg", ".webp")
PANEL_MAX = 120
THUMB_SIDE = 256
THUMB_QUALITY = 80
NOTIFY_S = 0.4          # the thumbnailer tells on_change at most this often while it works

ITEM_FIELDS = ("id", "source", "label", "title", "at", "path", "thumb")
LABELS = {"mine": "Screenshot", "look": "Appy", "whiteboard": "Whiteboard", "smartboard": "Smartboard"}
STORE_KINDS = ("look", "whiteboard")


def _default_thumbnail(src: Path, dest: Path) -> None:
    data = fitted_jpeg(src, THUMB_SIDE, THUMB_QUALITY)[0]
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, dest)


def _epoch(iso) -> int | None:
    try:
        return round(datetime.fromisoformat(iso).timestamp())
    except (TypeError, ValueError):
        return None


def mine_id(name: str) -> str:
    return "m-" + hashlib.sha1(name.encode("utf-8", "surrogateescape")).hexdigest()[:12]


class Library:
    def __init__(self, mine_dir: Path, board_dir: Path, cache: Path, store=None,
                 on_change: Callable[[], None] | None = None,
                 thumbnail: Callable[[Path, Path], None] | None = None):
        self.mine_dir, self.board_dir, self.cache = Path(mine_dir), Path(board_dir), Path(cache)
        self.store = store
        self.on_change = on_change
        self._thumbnail = thumbnail or _default_thumbnail
        self._lock = threading.Lock()
        self._listed: dict[Path, tuple[int, list[str]]] = {}   # folder -> (mtime_ns, names)
        self._failed: set[str] = set()                          # cache names that can't be read
        self._cond = threading.Condition()
        self._queue: deque[tuple[str, Path]] = deque()
        self._queued: set[str] = set()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # -- the sources ---------------------------------------------------------------------------
    def _names(self, folder: Path) -> list[str]:
        """The image names in `folder`, listed again only when its mtime moved."""
        try:
            mtime = folder.stat().st_mtime_ns
        except OSError:
            return []
        with self._lock:
            known = self._listed.get(folder)
        if known and known[0] == mtime:
            return known[1]
        try:
            names = [n for n in os.listdir(folder)
                     if not n.startswith(".") and n.lower().endswith(EXTS)]
        except OSError:
            return []
        with self._lock:
            self._listed[folder] = (mtime, names)
        return names

    def _folder(self, folder: Path, source: str) -> list[dict]:
        out = []
        for name in self._names(folder):
            path = folder / name
            try:
                st = path.stat()
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            stem = Path(name).stem
            out.append({"id": mine_id(name) if source == "mine" else "b-" + stem, "source": source,
                        "label": LABELS[source],
                        "title": stem if source == "mine" else "Smartboard page",
                        "at": round(st.st_mtime), "path": str(path),
                        "_key": st.st_mtime_ns / 1e9, "_cname": cache_name(path, st)})
        return out

    def _stored(self) -> list[dict]:
        if self.store is None:
            return []
        out = []
        for it in self.store.items():
            if (it.get("type") != "image" or it.get("kind") not in STORE_KINDS or it.get("origin")
                    or not it.get("file")):
                continue
            path = Path(self.store.root) / it["file"]
            try:
                st = path.stat()
            except OSError:
                continue  # pruned in between
            at = _epoch(it.get("created")) or round(st.st_mtime)
            out.append({"id": "a-" + str(it["id"]), "source": it["kind"], "label": LABELS[it["kind"]],
                        "title": it.get("caption") or "", "at": at, "path": str(path),
                        "_key": float(at) + it.get("seq", 0) * 1e-6, "_cname": cache_name(path, st)})
        return out

    def _all(self) -> list[dict]:
        rows = (self._folder(self.mine_dir, "mine") + self._stored()
                + self._folder(self.board_dir, "smartboard"))
        rows.sort(key=lambda r: -r["_key"])
        return rows

    # -- thumbnails ------------------------------------------------------------------------------
    def _thumb_path(self, cname: str) -> Path:
        return self.cache / "thumbs" / f"{cname}.jpg"

    def _public(self, rows: list[dict]) -> list[dict]:
        """The rows as ITEM_FIELDS dicts; the ones without a thumb yet are queued, newest first."""
        out, missing = [], []
        for r in rows:
            thumb = self._thumb_path(r["_cname"])
            have = thumb.is_file()
            if not have and r["_cname"] not in self._failed:
                missing.append((r["_cname"], Path(r["path"])))
            out.append({**{k: r[k] for k in ITEM_FIELDS if k != "thumb"},
                        "thumb": str(thumb) if have else ""})
        if missing:
            with self._cond:
                for job in reversed(missing):
                    if job[0] not in self._queued:
                        self._queued.add(job[0])
                        self._queue.appendleft(job)
                self._cond.notify_all()
        return out

    def _make(self, cname: str, src: Path) -> Path:
        dest = self._thumb_path(cname)
        if dest.is_file():
            return dest
        if cname in self._failed:
            raise ValueError("not an image that can be read")
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            self._thumbnail(src, dest)
            if not dest.is_file():
                raise ValueError("no thumbnail was made")
        except Exception as exc:
            with self._lock:
                self._failed.add(cname)
            raise ValueError(f"no thumbnail: {exc}") from None
        return dest

    def _work(self) -> None:
        made, told = 0, time.monotonic()
        while not self._stop.is_set():
            with self._cond:
                while not self._queue and not self._stop.is_set():
                    if made:
                        break
                    self._cond.wait(1.0)
                job = self._queue.popleft() if self._queue else None
                if job:
                    self._queued.discard(job[0])
            if job and not self._stop.is_set():
                try:
                    self._make(*job)
                    made += 1
                except ValueError:
                    pass
            if made and (not job or time.monotonic() - told >= NOTIFY_S):
                made, told = 0, time.monotonic()
                self._tell()

    def _tell(self) -> None:
        if self.on_change is None:
            return
        try:
            self.on_change()
        except Exception as exc:  # the panel's refresh must never stop the thumbnailer
            print(f"[screenshots] change hook failed: {type(exc).__name__}: {exc}")

    # -- what the rest of Appy uses ------------------------------------------------------------------
    def items(self, limit: int = PANEL_MAX) -> list[dict]:
        """The newest `limit` items, newest first; `thumb` is "" until it's made."""
        return self._public(self._all()[:limit])

    def get(self, item_id: str) -> dict | None:
        row = next((r for r in self._all() if r["id"] == item_id), None)
        return self._public([row])[0] if row else None

    def _row(self, item_id: str) -> dict:
        row = next((r for r in self._all() if r["id"] == item_id), None)
        if row is None:
            raise KeyError(item_id)
        return row

    def thumb_now(self, item_id: str) -> Path:
        """The item's thumbnail, made now if it isn't yet. KeyError for an unknown id,
        ValueError for a file that isn't an image."""
        row = self._row(item_id)
        return self._make(row["_cname"], Path(row["path"]))

    def version(self) -> tuple:
        """Changes when anything listed (or a thumb) does: the panel refreshes only then."""
        rows = self.items()
        digest = hashlib.sha1(repr([(r["id"], r["at"], r["thumb"]) for r in rows]).encode())
        return (len(rows), digest.hexdigest())

    def start(self) -> None:
        """The thumbnailer: the newest PANEL_MAX are warmed first."""
        if self._thread:
            return
        self._stop.clear()
        self.items()
        self._thread = threading.Thread(target=self._work, daemon=True, name="screenshots-thumbs")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._cond:
            self._cond.notify_all()
        if self._thread:
            self._thread.join(timeout=2.0)
            self._thread = None
