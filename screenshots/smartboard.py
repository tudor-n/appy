"""Pictures pushed to the Lab Hub's smartboard (the board on the TV), as a list the board
acknowledges.

The board hears of a push through the UiFeed it already long-polls (`smartboard_push`, board only),
fetches the picture (GET /api/tablet/hub/pictures/<item>: the library's PNG board copy), places it,
and acks (POST /api/tablet/hub/smartboard/ack). Until it acks, every reset of its feed repeats the
push (`pending()` is the feed's `board_replay`), so a board that's off or reloading still gets it.
The list is kept in a file across an Appy restart; a push older than PENDING_MAX_S, or past
PENDING_MAX, is dropped. Each push records its board copy, so a look the tablet's store has
pruned meanwhile is still served. Appy's confirmation never waits for the board.

An ack may carry the board's `reason`: "full" (it holds 30 pictures or 150 MB and refused this
one) makes `on_full` run once, so Appy tells Tudor.
"""
from __future__ import annotations

import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Callable

PENDING_MAX = 10
PENDING_MAX_S = 24 * 3600
REASON_CHARS = 40
FULL_EVERY_S = 60.0     # "the smartboard is full" is said at most this often


class Smartboard:
    def __init__(self, path: Path, library, feed_push: Callable[[dict], None] | None = None,
                 clock: Callable[[], float] = time.time):
        self.path = Path(path)
        self.library = library
        self.feed_push = feed_push
        self.clock = clock
        self.on_full: Callable[[], None] | None = None
        self._full_at: float | None = None
        self._lock = threading.Lock()
        self._pending: list[dict] = self._load()   # {"msg", "copy", "since"}, oldest first

    def _load(self) -> list[dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        rows = data.get("pending") if isinstance(data, dict) else None
        return [r for r in rows if isinstance(r, dict) and isinstance(r.get("msg"), dict)
                and isinstance(r["msg"].get("id"), str) and isinstance(r.get("since"), (int, float))
                ] if isinstance(rows, list) else []

    def _save(self) -> None:  # with the lock held
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps({"pending": self._pending}), encoding="utf-8")
        os.replace(tmp, self.path)

    def _trim(self) -> bool:  # with the lock held; True when something was dropped
        now = self.clock()
        keep = [r for r in self._pending if now - r["since"] <= PENDING_MAX_S][-PENDING_MAX:]
        dropped = len(keep) != len(self._pending)
        self._pending = keep
        return dropped

    def push(self, item_id: str) -> dict:
        """Send a library item to the board: its copy is made first (ValueError for a file that
        isn't an image, KeyError for an unknown id: nothing is queued then)."""
        item = self.library.get(item_id)
        if item is None:
            raise KeyError(item_id)
        copy = self.library.board_copy(item_id)
        msg = {"type": "smartboard_push", "id": "p-" + secrets.token_hex(4), "item": item_id,
               "title": item.get("title") or "", "at": round(self.clock())}
        self.library.mark_sent(item_id, "smartboard")
        with self._lock:
            self._pending.append({"msg": msg, "copy": str(copy), "since": self.clock()})
            self._trim()
            self._save()
        if self.feed_push is not None:
            try:
                self.feed_push(msg)
            except Exception as exc:  # the pending list still brings it on the next reset
                print(f"[smartboard] feed push failed: {type(exc).__name__}: {exc}")
        return dict(msg)

    def pending(self) -> list[dict]:
        """The pushes the board hasn't acked, oldest first."""
        with self._lock:
            if self._trim():
                try:
                    self._save()
                except OSError as exc:
                    print(f"[smartboard] couldn't save the pending list: {exc}")
            return [dict(r["msg"]) for r in self._pending]

    def ack(self, ids, reason=None) -> int:
        """The board has these pushes (or refused them: `reason`); how many were pending."""
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            raise ValueError("ids must be a list of push ids")
        if reason is not None and not (isinstance(reason, str) and len(reason) <= REASON_CHARS):
            raise ValueError("reason must be a short text")
        with self._lock:
            before = len(self._pending)
            self._pending = [r for r in self._pending if r["msg"]["id"] not in ids]
            n = before - len(self._pending)
            if n:
                self._save()
        if n and reason == "full" and self.on_full is not None:
            now = self.clock()
            if self._full_at is not None and now - self._full_at < FULL_EVERY_S:
                return n
            self._full_at = now
            try:
                self.on_full()
            except Exception as exc:
                print(f"[smartboard] full hook failed: {type(exc).__name__}: {exc}")
        return n

    def copy(self, item_id: str) -> Path | None:
        """The board copy a pending push of `item_id` recorded, if it's still there."""
        with self._lock:
            paths = [r.get("copy") for r in reversed(self._pending) if r["msg"].get("item") == item_id]
        for p in paths:
            if isinstance(p, str) and Path(p).is_file():
                return Path(p)
        return None

    def copy_names(self) -> set[str]:
        """The file names of the pending pushes' board copies (the cache sweep keeps them)."""
        with self._lock:
            return {Path(r["copy"]).name for r in self._pending if isinstance(r.get("copy"), str)}

    def servable(self, item_id: str) -> bool:
        """Whether the board may fetch it: a push is pending, or it's in the board's strip."""
        if any(m.get("item") == item_id for m in self.pending()):
            return True
        return self.library.in_strip(item_id)
