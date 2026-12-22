"""What Appy has sent to the tablet (SHOWN), and what he keeps ready to send.

An item is an image (a screenshot, a whiteboard photo) or a text (Markdown, parsed into blocks
by tablet/markdown.py; its Mermaid diagrams drawn as PNGs). Items can be *kept* without being
*shown*: a "look" keeps its screenshot (PR 2) but it goes on the tablet only when Tudor asks
(show_on_tablet("last_look") -> show_latest("look")).

Kept on disk under `root` (~/.local/share/appy/shown/): index.json and one file per image.
What stays: the SHOWN_MAX most recently shown items, plus the KEEP_PER_KIND newest of each kind.
Everything else is pruned, files and all.

Item dict: {"id", "kind", "type": "image" | "text", "caption", "created" (iso), "shown_at" (iso
or None), "group" (or None), "seq", "shown_seq"; images: "file", "w", "h" (and "origin" for a
copy of a screenshots-library item); texts: "blocks"}.
"""
from __future__ import annotations

import json
import os
import secrets
import threading
from datetime import datetime
from pathlib import Path
from typing import Callable

from tablet.markdown import md_blocks

SHOWN_MAX = 20
KEEP_PER_KIND = 20
MAX_WIDTH = 2048
JPEG_QUALITY = 85
INDEX = "index.json"


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _decode(image: bytes | str | Path) -> np.ndarray:
    import cv2  # here: the lite Appy on the lab board runs without OpenCV
    import numpy as np
    data = image if isinstance(image, (bytes, bytearray)) else Path(image).read_bytes()
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("not an image OpenCV can read")
    return img


def _fit(img: np.ndarray) -> np.ndarray:
    import cv2
    h, w = img.shape[:2]
    if w <= MAX_WIDTH:
        return img
    return cv2.resize(img, (MAX_WIDTH, round(h * MAX_WIDTH / w)), interpolation=cv2.INTER_AREA)


class ShownStore:
    def __init__(self, root: Path, on_change: Callable[[], None] | None = None):
        self.root = Path(root)
        self.on_change = on_change
        self._lock = threading.RLock()
        self._items: list[dict] = self._load()
        self._seq = max((max(i.get("seq", 0), i.get("shown_seq") or 0) for i in self._items),
                        default=0)

    # -- reading --------------------------------------------------------------------------
    def _load(self) -> list[dict]:
        try:
            data = json.loads((self.root / INDEX).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        items = data.get("items") if isinstance(data, dict) else None
        return [i for i in items if isinstance(i, dict) and "id" in i] if isinstance(items, list) else []

    def items(self) -> list[dict]:
        """Everything kept, newest first."""
        with self._lock:
            return [dict(i) for i in sorted(self._items, key=lambda i: -i["seq"])]

    def shown(self) -> list[dict]:
        """What the tablet's SHOWN tab holds, most recently shown first (at most SHOWN_MAX)."""
        with self._lock:
            on = [i for i in self._items if i.get("shown_seq")]
            on.sort(key=lambda i: -i["shown_seq"])
            return [dict(i) for i in on[:SHOWN_MAX]]

    def latest(self, kind: str) -> dict | None:
        """The newest kept item of `kind` ("look", "whiteboard", "text", ...), shown or not."""
        with self._lock:
            mine = [i for i in self._items if i["kind"] == kind]
            return dict(max(mine, key=lambda i: i["seq"])) if mine else None

    def path_of(self, name: str) -> Path | None:
        """The file of an image (for the server), only if an item on SHOWN names it: a screenshot
        kept without being shown is never served, even to a paired device that guesses its name."""
        with self._lock:
            on = self.shown()
            names = {i.get("file") for i in on}
            names |= {b.get("file") for i in on for b in i.get("blocks") or ()}
        if not name or name not in names or "/" in name or name.startswith("."):
            return None
        path = self.root / name
        return path if path.is_file() else None

    # -- adding and showing -------------------------------------------------------------------
    def add_image(self, kind: str, image: bytes | str | Path, caption: str = "",
                  show: bool = True, group: str | None = None, origin: str | None = None) -> dict:
        """Keep an image (PNG/JPEG bytes or a file), at most MAX_WIDTH wide, as JPEG q85.
        `origin`: the screenshots library's id of what this is a copy of (screenshots/send.py),
        so the library doesn't list the copy a second time. Raises ValueError if it isn't an image."""
        img = _fit(_decode(image))
        import cv2
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
        if not ok:
            raise ValueError("couldn't encode the image")
        item_id = self._new_id()
        name = f"{item_id}.jpg"
        self._write(name, buf.tobytes())
        h, w = img.shape[:2]
        item = {"id": item_id, "kind": kind, "type": "image", "caption": caption,
                "group": group, "file": name, "w": w, "h": h}
        if origin:
            item["origin"] = origin
        return self._add(item, show)

    def add_text(self, kind: str, markdown: str, caption: str = "", show: bool = True,
                 group: str | None = None,
                 draw: Callable[[str], bytes | None] | None = None) -> dict:
        """Keep a text. Its ```mermaid blocks go to `draw` (tablet.mermaid.Diagrams.draw):
        drawn ones become images, the rest show as code with "couldn't draw this diagram"."""
        item_id = self._new_id()
        blocks = md_blocks(markdown, draw=draw)
        n = 0
        for block in blocks:
            if block["t"] == "img":
                n += 1
                img = _fit(_decode(block.pop("png")))
                import cv2
                ok, buf = cv2.imencode(".png", img)
                if not ok:
                    raise ValueError("couldn't encode a diagram")
                name = f"{item_id}-{n}.png"
                self._write(name, buf.tobytes())
                block.update(file=name, w=img.shape[1], h=img.shape[0])
        return self._add({"id": item_id, "kind": kind, "type": "text", "caption": caption,
                          "group": group, "blocks": blocks}, show)

    def show(self, item_id: str) -> dict | None:
        """Put a kept item on top of SHOWN (again). None if there's no such item."""
        with self._lock:
            item = next((i for i in self._items if i["id"] == item_id), None)
            if item is None:
                return None
            self._mark_shown(item)
            self._save()
            out = dict(item)
        self._changed()
        return out

    def show_latest(self, kind: str) -> list[dict]:
        """Show the newest item of `kind`, with the other items of its group (a whiteboard's
        photo, text and diagrams), the newest on top. [] when there's none."""
        with self._lock:
            newest = self.latest(kind)
            if newest is None:
                return []
            group = newest.get("group")
            mine = [i for i in self._items
                    if i["id"] == newest["id"] or (group and i.get("group") == group)]
            for item in sorted(mine, key=lambda i: i["seq"]):
                self._mark_shown(item)
            self._save()
            out = [dict(i) for i in mine]
        self._changed()
        return out

    # -- inside ---------------------------------------------------------------------------
    def _new_id(self) -> str:
        return f"s{datetime.now():%Y%m%d%H%M%S}-{secrets.token_hex(3)}"

    def _write(self, name: str, data: bytes) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / name).write_bytes(data)

    def _mark_shown(self, item: dict) -> None:
        self._seq += 1
        item["shown_seq"], item["shown_at"] = self._seq, _now()

    def _add(self, item: dict, show: bool) -> dict:
        with self._lock:
            self._seq += 1
            item.update(seq=self._seq, created=_now(), shown_at=None, shown_seq=None)
            if show:
                self._mark_shown(item)
            self._items.append(item)
            self._prune()
            self._save()
            out = dict(item)
        self._changed()
        return out

    def _prune(self) -> None:
        keep = {i["id"] for i in self.shown()}
        by_kind: dict[str, list[dict]] = {}
        for i in self._items:
            by_kind.setdefault(i["kind"], []).append(i)
        for mine in by_kind.values():
            keep |= {i["id"] for i in sorted(mine, key=lambda i: -i["seq"])[:KEEP_PER_KIND]}
        gone = [i for i in self._items if i["id"] not in keep]
        self._items = [i for i in self._items if i["id"] in keep]
        for item in gone:
            files = [item.get("file")] + [b.get("file") for b in item.get("blocks") or ()]
            for name in filter(None, files):
                try:
                    (self.root / name).unlink()
                except OSError:
                    pass

    def _save(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.root / (INDEX + ".tmp")
        tmp.write_text(json.dumps({"items": self._items}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.root / INDEX)

    def _changed(self) -> None:
        if self.on_change:
            try:
                self.on_change()
            except Exception as exc:  # the tablet's feed must never break a store change
                print(f"[tablet] change hook failed: {type(exc).__name__}: {exc}")
