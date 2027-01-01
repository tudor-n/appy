"""Black or white: how light it is behind Appy, so the overlay can turn his colours over
(appy-ui/src/theme.rs). His body is a light grey: on a white page he was hard to see.

A Wayland window can't see what's under it, so Spectacle takes a picture (in the background, as
look.py does), only the brightness in a ring around him is read, and the picture is deleted. He
himself, his chat and his cards are left out. It looks when he settles somewhere new, and shortly
after the window in front changes on his monitor; never on a timer.

APPY_BACKDROP: "auto" (the default), "light" or "dark" to say what's behind him, "0" for off.
Asked for ("dark mode", tools.set_colors), his colours are dark, light or auto until he's asked
again, also after a restart: that choice is kept in STORE and wins over APPY_BACKDROP.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

import look

RING = 40  # logical px around his body that count as "behind him"
# Lightness 0-255. Between the two he stays as he is, so a mid-grey never makes him flicker
LIGHT, DARK = 150, 110
WINDOW_SETTLES_S = 0.8  # KDE's own window animations are over by then
# Between pictures when windows change (a move is looked at right away): Spectacle takes about 3 s
# of CPU to start (0.6 s on the clock), whatever the format
MIN_GAP_S = 10.0
STORE = Path.home() / ".local/share/appy/colors.json"
# What he's asked to be -> is it light behind him: on white he's dark, so "dark" is as if on white
COLORS = {"dark": True, "light": False, "auto": None}


def lightness(img, body, avoid=(), size=None) -> float | None:
    """The median lightness (0-255) of `img`, one output's picture, in a ring around `body`
    ([x, y, w, h], logical px) without the `avoid` rects. `size`: the output's logical (w, h).
    None if nothing of the ring is left."""
    h, w = img.shape[:2]
    fx, fy = (w / size[0], h / size[1]) if size else (1.0, 1.0)

    def box(rect, grow=0):
        x, y, rw, rh = rect
        x0, x1 = (min(w, max(0, round(v * fx))) for v in (x - grow, x + rw + grow))
        y0, y1 = (min(h, max(0, round(v * fy))) for v in (y - grow, y + rh + grow))
        return slice(y0, y1), slice(x0, x1)

    ring = np.zeros((h, w), bool)
    ring[box(body, RING)] = True
    for rect in (body, *avoid):
        ring[box(rect)] = False
    ys, xs = box(body, RING)
    part, keep = img[ys, xs], ring[ys, xs]
    if not keep.any():
        return None
    return float(np.median(cv2.cvtColor(part[..., :3], cv2.COLOR_BGR2GRAY)[keep]))


def is_light(value: float, before: bool | None) -> bool:
    if value >= LIGHT:
        return True
    if value <= DARK:
        return False
    return before if before is not None else value >= (LIGHT + DARK) / 2


def _rect(value) -> list[float] | None:
    ok = isinstance(value, list) and len(value) == 4 and all(
        isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) < 1e5 for v in value)
    return value if ok else None


class Backdrop:
    """`tell(light)` when it changes. `placed` and `window_changed` only wake the thread."""

    def __init__(self, tell: Callable[[bool], None], capture=look.spectacle, screens=look.read_kscreen,
                 forced: bool | None = None, clock=time.monotonic,
                 active_output: Callable[[], str | None] = lambda: None, off: bool = False,
                 store: Path | None = None):
        self._tell, self._capture, self._screens, self._clock = tell, capture, screens, clock
        self._forced, self._active_output = forced, active_output
        self._off, self._store = off, store  # off: he keeps his colours until he's asked
        self.light = forced
        self._spot: dict | None = None
        self._due: float | None = None
        self._looked = float("-inf")
        self._cond = threading.Condition()

    def placed(self, data: dict) -> None:
        """The overlay's `placed`: he has settled at `body` on output `monitor`."""
        body, monitor = _rect(data.get("body")), data.get("monitor")
        if not body or not isinstance(monitor, str):
            return
        avoid = data.get("avoid")
        spot = {"monitor": monitor, "body": body,
                "avoid": [r for r in map(_rect, avoid if isinstance(avoid, list) else []) if r]}
        with self._cond:
            self._spot, self._due = spot, self._clock()
            self._cond.notify()

    def window_changed(self, *_) -> None:
        output = self._active_output()
        with self._cond:
            if self._spot is None or output not in (None, self._spot["monitor"]):
                return
            due = max(self._clock() + WINDOW_SETTLES_S, self._looked + MIN_GAP_S)
            self._due = due if self._due is None else max(self._due, due)
            self._cond.notify()

    def choose(self, colors: str) -> None:
        """His colours as asked for: "dark", "light", or "auto" by what's behind him. Kept."""
        with self._cond:
            self._forced, self._off = COLORS[colors], False
            if self._forced is not None:
                self.light = self._forced
                self._tell(self._forced)
            elif self._spot is not None:
                self._due = self._clock()  # look now
                self._cond.notify()
        if self._store is None:
            return
        try:
            self._store.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._store.with_suffix(".tmp")
            tmp.write_text(json.dumps({"colors": colors}))
            os.replace(tmp, self._store)
        except OSError as exc:  # they're right now, and after a restart as before
            print(f"[backdrop] couldn't keep his colours: {exc}", flush=True)

    def look(self) -> None:
        """Take the picture, read the brightness, and tell if it turned over."""
        with self._cond:
            spot, self._due, self._looked = self._spot, None, self._clock()
        if self._off:
            return
        if self._forced is not None:
            self._tell(self._forced)
            return
        if spot is None:
            return
        screens = self._screens()
        screen = next((s for s in screens if s["name"] == spot["monitor"]), None)
        if screen is None:
            return
        with tempfile.TemporaryDirectory(prefix="appy-backdrop-") as tmp:
            path = Path(tmp) / "screen.jpg"
            self._capture("-f", path)
            img = cv2.imread(str(path), cv2.IMREAD_REDUCED_COLOR_4)  # plenty for a brightness
        if img is None:
            return
        value = lightness(look.crop_output(img, screens, screen["name"]), spot["body"], spot["avoid"],
                          (screen["w"], screen["h"]))
        if value is None:
            return
        with self._cond:
            light = is_light(value, self.light)
            if self._forced is not None or light == self.light:  # asked for during the picture
                return
            print(f"[backdrop] {'light' if light else 'dark'} behind him ({value:.0f})", flush=True)
            self.light = light
            self._tell(light)

    def start(self) -> None:
        threading.Thread(target=self._run, name="backdrop", daemon=True).start()

    def _run(self) -> None:
        while True:
            with self._cond:
                while self._due is None or self._due > self._clock():
                    self._cond.wait(None if self._due is None else max(0.01, self._due - self._clock()))
            try:
                self.look()
            except Exception as exc:  # his colours stay as they are
                print(f"[backdrop] couldn't look: {type(exc).__name__}: {exc}", flush=True)


def _kept(store: Path) -> str | None:
    """The colours he was last asked for, or None."""
    try:
        colors = json.loads(store.read_text()).get("colors")
    except (OSError, ValueError, AttributeError):
        return None
    return colors if isinstance(colors, str) and colors in COLORS else None


def build(tell: Callable[[bool], None], active_output=lambda: None, env=os.environ,
          store: Path = STORE) -> Backdrop:
    want = (env.get("APPY_BACKDROP") or "auto").strip().lower()
    forced, off = {"light": True, "dark": False}.get(want), want in ("0", "off", "no")
    if kept := _kept(store):
        forced, off = COLORS[kept], False
    return Backdrop(tell, active_output=active_output, forced=forced, off=off, store=store)
