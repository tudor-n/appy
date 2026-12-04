"""Appy's bye, ready-made: a short line picked here and its audio made when Appy starts, so it
plays the moment Tudor steps through the door. The model took 0.8 s with a warm cache and 11 s
with a cold one, and by then he was out of earshot (live tests, 2026-12-04). Its byes were
generic anyway ("Catch you later.", "See ya.", "Later.")."""
from __future__ import annotations

import random
import threading
from typing import Callable

BYES = [
    ("Later, boss.", "neutral"),
    ("Catch you later, sir.", "neutral"),
    ("See ya.", "neutral"),
    ("Don't get lost out there.", "skeptical"),
    ("Off you go, then.", "neutral"),
    ("I'll hold the fort.", "happy"),
    ("Later, sir.", "neutral"),
    ("Try not to wander too far.", "skeptical"),
    ("See you in a bit.", "happy"),
    ("Bye, boss.", "neutral"),
    ("I'll be here. Obviously.", "skeptical"),
    ("I'll keep an eye on things.", "happy"),
    ("Hurry back, sir.", "happy"),
    ("I'll guard the desk.", "happy"),
    ("Don't forget to come back.", "skeptical"),
    ("See you soon, boss.", "happy"),
    ("Enjoy the outside world.", "skeptical"),
    ("Mind the doorframe.", "skeptical"),
    ("Laters.", "neutral"),
    ("Right, I'll be here.", "neutral"),
]


class Byes:
    """Each line once before any repeats, and never the same one twice in a row."""

    def __init__(self, render: Callable[[str], object], rng: random.Random | None = None):
        self._render, self._rng = render, rng or random.Random()
        self._audio: dict[str, object] = {}
        self._left: list[tuple[str, str]] = []
        self._last: str | None = None
        self._lock = threading.Lock()

    def warm(self) -> None:
        """Make every line's audio (call it in the background at startup)."""
        for line, _ in BYES:
            try:
                samples = self._render(line)
            except Exception as exc:  # no voice: the bye is skipped, never a crash
                print(f"[presence] couldn't make the bye audio: {type(exc).__name__}: {exc}")
                return
            if samples is not None:
                with self._lock:
                    self._audio[line] = samples

    def next(self) -> tuple[str, str]:
        with self._lock:
            if not self._left:
                self._left = list(BYES)
                self._rng.shuffle(self._left)
                if self._left[-1][0] == self._last:
                    self._left[0], self._left[-1] = self._left[-1], self._left[0]
            line = self._left.pop()
            self._last = line[0]
            return line

    def audio(self, line: str):
        with self._lock:
            return self._audio.get(line)
