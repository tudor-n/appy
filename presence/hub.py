"""What the rest of Appy asks about presence: the place machine while the laptop camera can
see, "in the room" (and silent) while it can't or when there are no cameras at all."""
from __future__ import annotations

import time
from datetime import datetime
from typing import Callable

from presence.places import PLACE_WORDS, Places

# A place reached this recently is just "at the desk": "since 10:20" said at 10:20 was read
# as "you've been here twenty minutes" (live, 2026-12-04)
SINCE_AFTER_S = 120


class Hub:
    def __init__(self, places: Places | None, clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], datetime] = datetime.now):
        self._places, self._clock, self._wall = places, clock, wall
        self._seeing = places is not None
        self._started = clock()
        self.watcher = None  # the camera loop, when there is one (stopped with the hub)

    def stop(self) -> None:
        if self.watcher is not None:
            self.watcher.stop()

    def camera_ok(self, ok: bool) -> None:
        """The laptop camera's health, from the watcher. Blind: in the room, silent. Seeing
        again: pick up from "in the room", silently."""
        if self._places is None or ok == self._seeing:
            return
        self._seeing = ok
        if ok:
            self._places.resume(True)
        else:
            self._places.pause()

    def _live(self) -> Places | None:
        return self._places if self._seeing else None

    def is_present(self) -> bool:
        p = self._live()
        return True if p is None else p.is_present()

    def here_for(self) -> float:
        p = self._live()
        return self._clock() - self._started if p is None else p.here_for()

    def heard(self) -> None:
        if p := self._live():
            p.heard()

    def place_line(self) -> str | None:
        p = self._live()
        return None if p is None else p.place_line()

    def place_words(self) -> str:
        """"at the workbench since 10:20", for the turn stamp ("" when nothing's known)."""
        p = self._live()
        if p is None or p.place() not in PLACE_WORDS or p.since() is None:
            return ""
        if p.place() == "doorway":
            return PLACE_WORDS["doorway"]
        if (self._wall() - p.since()).total_seconds() < SINCE_AFTER_S:
            return PLACE_WORDS[p.place()]
        return f"{PLACE_WORDS[p.place()]} since {p.since():%H:%M}"
