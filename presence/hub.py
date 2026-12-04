"""What the rest of Appy asks about presence: the place machine while the laptop camera can
see, "in the room" (and silent) while it can't or when there are no cameras at all."""
from __future__ import annotations

import time
from typing import Callable

from presence.places import PLACE_WORDS, Places


class Hub:
    def __init__(self, places: Places | None, clock: Callable[[], float] = time.monotonic):
        self._places, self._clock = places, clock
        self._seeing = places is not None
        self._started = clock()

    def camera_ok(self, ok: bool) -> None:
        """The laptop camera's health, from the watcher. Blind: in the room, silent. Seeing
        again: pick up from "in the room", silently."""
        if self._places is None or ok == self._seeing:
            return
        self._seeing = ok
        if ok:
            self._places.resume(True)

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
        return f"{PLACE_WORDS[p.place()]} since {p.since():%H:%M}"
