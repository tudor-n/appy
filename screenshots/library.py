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

The smartboard side: `board_copy` (the PNG the board gets, in the cache), `add_board_page` (a page
back, checked by its PNG header before anything is written), `mark_sent` and `board_strip` (the
board's strip: only what was sent to the smartboard or the tablet, from `cache/sent.json` and the
tablet's SHOWN list).
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Callable

from screenshots.thumbs import cache_name, fitted_jpeg, fitted_png

MINE_DIR = Path.home() / "Pictures/Screenshots"
BOARD_DIR = Path.home() / "Pictures/Smartboard"
CACHE = Path.home() / ".local/share/appy/screenshots"
EXTS = (".png", ".jpg", ".jpeg", ".webp")
PANEL_MAX = 120
THUMB_SIDE = 256
THUMB_QUALITY = 80
BOARD_SIDE = 2048       # the copy the smartboard gets: PNG (Tudor: CAD line art stays crisp)
STRIP_MAX = 8           # the smartboard's strip of recent pictures
SENT_KEEP = 50          # the sent log keeps this many
PAGE_MAX = 20 * 1024 * 1024   # a page back from the smartboard: at most this many bytes
PAGE_SIDE_MAX = 16384         # ...and this many px a side (its PNG header says)
PAGE_PIXELS_MAX = 64_000_000  # ...and this many px in all
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
NOTIFY_S = 0.4          # the thumbnailer tells on_change at most this often while it works
RELIST_S = 10.0         # a folder is listed again at least this often (a coarse mtime can miss one)
SWEEP_S = 24 * 3600     # the cache is swept at start and then daily
FAILED_MAX = 2000       # files remembered as unreadable (a sweep forgets the ones gone)

ITEM_FIELDS = ("id", "source", "label", "title", "at", "path", "thumb")
LABELS = {"mine": "Screenshot", "look": "Appy", "whiteboard": "Whiteboard", "smartboard": "Smartboard"}
STORE_KINDS = ("look", "whiteboard")


def write_atomically(dest: Path, data: bytes) -> None:
    """`data` to `dest` through a temp file of its own in the same folder (two writers of the same
    file never share a temp name)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, dest)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _default_thumbnail(src: Path, dest: Path) -> None:
    write_atomically(dest, fitted_jpeg(src, THUMB_SIDE, THUMB_QUALITY)[0])


def version_of(items: list[dict]) -> tuple:
    """What changes when anything listed (or a thumb) does: the panel refreshes only then."""
    digest = hashlib.sha1(repr([(i["id"], i["at"], i["thumb"]) for i in items]).encode())
    return (len(items), digest.hexdigest())


def _epoch(iso) -> int | None:
    try:
        return round(datetime.fromisoformat(iso).timestamp())
    except (TypeError, ValueError):
        return None


def png_size(data: bytes) -> tuple[int, int]:
    """(width, height) from a PNG's IHDR. ValueError if it isn't a PNG, a side is over
    PAGE_SIDE_MAX or it's over PAGE_PIXELS_MAX in all (read before anything decodes it: a header
    can claim 50000 x 50000)."""
    if len(data) < 24 or data[:8] != PNG_SIGNATURE or data[12:16] != b"IHDR":
        raise ValueError("not a PNG")
    width, height = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    if not (0 < width <= PAGE_SIDE_MAX and 0 < height <= PAGE_SIDE_MAX):
        raise ValueError(f"a PNG of {width} x {height} px: too big a page")
    if width * height > PAGE_PIXELS_MAX:
        raise ValueError(f"a PNG of {width} x {height} px: too many pixels for a page")
    return width, height


def mine_id(name: str) -> str:
    return "m-" + hashlib.sha1(name.encode("utf-8", "surrogateescape")).hexdigest()[:12]


class Library:
    def __init__(self, mine_dir: Path, board_dir: Path, cache: Path, store=None,
                 on_change: Callable[[], None] | None = None,
                 thumbnail: Callable[[Path, Path], None] | None = None,
                 clock: Callable[[], float] = time.time):
        self.mine_dir, self.board_dir, self.cache = Path(mine_dir), Path(board_dir), Path(cache)
        self.store = store
        self.on_change = on_change
        self._thumbnail = thumbnail or _default_thumbnail
        self.clock = clock
        self._lock = threading.Lock()
        self._listed: dict[Path, tuple[int, list[str], float]] = {}  # folder -> (mtime_ns, names, when)
        self._failed: set[str] = set()                          # cache names that can't be read
        self._cond = threading.Condition()
        self._queue: deque[tuple[str, Path]] = deque()
        self._queued: set[str] = set()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._swept_at: float | None = None
        # the board copies still needed beyond the strip's (Screenshots.attach_hub: the pending
        # pushes' copies), for the sweep
        self.keep_board: Callable[[], set[str]] | None = None

    # -- the sources ---------------------------------------------------------------------------
    def _names(self, folder: Path) -> list[str]:
        """The image names in `folder`, listed again when its mtime moved (or RELIST_S passed)."""
        try:
            mtime = folder.stat().st_mtime_ns
        except OSError:
            return []
        with self._lock:
            known = self._listed.get(folder)
        if known and known[0] == mtime and time.monotonic() - known[2] < RELIST_S:
            return known[1]
        try:
            names = [n for n in os.listdir(folder)
                     if not n.startswith(".") and n.lower().endswith(EXTS)]
        except OSError:
            return []
        with self._lock:
            self._listed[folder] = (mtime, names, time.monotonic())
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
                if len(self._failed) >= FAILED_MAX:
                    self._failed.clear()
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
                    if self._swept_at is None or time.monotonic() - self._swept_at >= SWEEP_S:
                        break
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
            if not job and (self._swept_at is None or time.monotonic() - self._swept_at >= SWEEP_S):
                self.sweep()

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
        return version_of(self.items())

    def sweep(self) -> int:
        """Delete what the cache no longer needs: thumbnails of files gone or changed, board
        copies that no pending push or the strip uses, stray temp files. Never touches his
        folder or the board folder. How many files went."""
        self._swept_at = time.monotonic()
        try:
            rows = self._all()
            current = {r["_cname"] for r in rows}
            strip = {r["id"] for r in self.board_strip()}
            keep_board = {f"{r['_cname']}.png" for r in rows if r["id"] in strip}
            if self.keep_board is not None:
                keep_board |= set(self.keep_board())
        except Exception as exc:  # better to keep everything than to guess
            print(f"[screenshots] sweep skipped: {type(exc).__name__}: {exc}")
            return 0
        with self._lock:
            self._failed &= current
        gone = 0
        for folder, keep in ((self.cache / "thumbs", {f"{c}.jpg" for c in current}),
                             (self.cache / "board", keep_board)):
            try:
                names = os.listdir(folder)
            except OSError:
                continue
            for name in names:
                stray = name.endswith(".tmp") and self._old(folder / name)
                if name in keep or (name.endswith(".tmp") and not stray):
                    continue
                try:
                    (folder / name).unlink()
                    gone += 1
                except OSError:
                    pass
        return gone

    @staticmethod
    def _old(path: Path, age_s: float = 3600.0) -> bool:
        try:
            return time.time() - path.stat().st_mtime > age_s
        except OSError:
            return False

    # -- the smartboard ----------------------------------------------------------------------------
    def board_copy(self, item_id: str) -> Path:
        """What the smartboard gets: a PNG at most BOARD_SIDE px on its longest side, in the cache
        (made once per version of the file). KeyError for an unknown id, ValueError for a file
        that isn't an image."""
        row = self._row(item_id)
        dest = self.cache / "board" / f"{row['_cname']}.png"
        if dest.is_file():
            return dest
        write_atomically(dest, fitted_png(Path(row["path"]), BOARD_SIDE)[0])
        return dest

    def add_board_page(self, png: bytes) -> dict:
        """A page sent back from the smartboard: kept as it came, forever, in the board folder
        (smartboard-YYYYMMDD-HHMMSS.png). ValueError if it isn't a PNG, a side is over
        PAGE_SIDE_MAX or it's over PAGE_MAX bytes; nothing is written then."""
        if not isinstance(png, (bytes, bytearray)):
            raise ValueError("not a PNG")
        if len(png) > PAGE_MAX:
            raise ValueError("too big")
        png_size(png)
        self.board_dir.mkdir(parents=True, exist_ok=True)
        stem = f"smartboard-{datetime.fromtimestamp(self.clock()):%Y%m%d-%H%M%S}"
        for n in range(1, 1000):
            name = f"{stem}.png" if n == 1 else f"{stem}-{n}.png"
            try:
                with open(self.board_dir / name, "xb") as f:
                    f.write(png)
                break
            except FileExistsError:
                continue
        else:
            raise ValueError("no free name for the page")
        with self._lock:
            self._listed.pop(self.board_dir, None)  # list it again: a coarse mtime may not have moved
        path = self.board_dir / name
        item = self.get("b-" + path.stem) or {
            "id": "b-" + path.stem, "source": "smartboard", "label": LABELS["smartboard"],
            "title": "Smartboard page", "at": round(self.clock()), "path": str(path), "thumb": ""}
        self._tell()
        return item

    def _sent(self) -> list[dict]:
        try:
            data = json.loads((self.cache / "sent.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        rows = data.get("sent") if isinstance(data, dict) else None
        return [r for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str)
                and isinstance(r.get("at"), (int, float))] if isinstance(rows, list) else []

    def mark_sent(self, item_id: str, to: str) -> None:
        """What was sent where (the smartboard's strip): the newest SENT_KEEP are kept."""
        with self._lock:
            rows = self._sent() + [{"id": item_id, "to": to, "at": self.clock()}]
            self.cache.mkdir(parents=True, exist_ok=True)
            tmp = self.cache / "sent.json.tmp"
            tmp.write_text(json.dumps({"sent": rows[-SENT_KEEP:]}), encoding="utf-8")
            os.replace(tmp, self.cache / "sent.json")

    def board_strip(self) -> list[dict]:
        """The smartboard's strip: what was sent to the smartboard or the tablet (never the
        panel's whole list), newest first, each once, at most STRIP_MAX; {"id", "title",
        "label", "at"}. What no longer resolves (a file gone, a look pruned) is left out."""
        sent: dict[str, float] = {}
        rows = [(r["id"], float(r["at"])) for r in self._sent()]
        if self.store is not None:
            for it in self.store.shown():
                if it.get("type") != "image":
                    continue
                at = _epoch(it.get("shown_at"))
                if at is not None:
                    rows.append((it.get("origin") or "a-" + str(it.get("id")), float(at)))
        for item_id, at in rows:
            sent[item_id] = max(at, sent.get(item_id, at))
        known = {r["id"]: r for r in self._all()}
        out = []
        for item_id, at in sorted(sent.items(), key=lambda kv: -kv[1]):
            row = known.get(item_id)
            if row is None:
                continue
            out.append({"id": item_id, "title": row["title"], "label": row["label"], "at": round(at)})
            if len(out) == STRIP_MAX:
                break
        return out

    def in_strip(self, item_id: str) -> bool:
        return any(r["id"] == item_id for r in self.board_strip())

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
