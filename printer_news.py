"""When Appy says printer news (docs/superpowers/specs/2026-12-05-printer-design.md).

A print event (printer.Event) is said on its own, anywhere in the lab (Tudor), as a self-started
"printer" turn: never over him (a few quiet seconds after any turn), one at a time, the latest per
print. Dropped because he spoke, it comes again; said, it's told (printer.Told) and done.
- Out of the room: kept for the hello (`take_kept`); back with no hello, it's said on its own.
- Focus: a start or finish waits for banter; a pause or failure is still said.
- Works without the cameras: `present` is then always True.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime
from typing import Callable

from presence.turns import kept_line, printer_turn

HELLO_WAIT_S = 10.0   # back in the room: the hello has this long to take the kept news
IN_FLIGHT_S = 120.0   # a queued line never reported back is free again after this
BUSY_S = 120.0        # a turn that never ends (a thrown-away voice start) stops blocking
TICK_S = 0.5
# a failure or pause waits this long, then is checked against the printer once more: the cancel
# code can come a report after FAILED, and a pause may be resumed (final review)
SETTLE_S = 3.0
TOLD_KINDS = ("started", "finished", "failed")
FOCUS_KINDS = ("paused", "failed")


class PrinterNews:
    def __init__(self, queue: Callable[[str, str], None], mode: Callable[[], str],
                 present: Callable[[], bool], told, projects: Callable[[], list[str] | None] =
                 lambda: None, quiet_s: float = 5.0, clock: Callable[[], float] = time.monotonic,
                 current: Callable[[], dict | None] = lambda: None):
        self._queue, self._mode, self._present, self._told = queue, mode, present, told
        self._current = current                  # the printer's summary now (Printer.summary)
        self._seen: dict[str, float] = {}       # job -> when its latest event came
        self._hello: list = []                   # taken by a hello not yet said (or dropped)
        self._hello_at = 0.0
        self._projects, self._quiet_s, self._clock = projects, quiet_s, clock
        self._lock = threading.Lock()
        self._pending: dict[str, object] = {}   # job -> the latest event to say
        self._kept: dict[str, object] = {}      # job -> the latest event while he was out
        self._in_flight: tuple | None = None    # (event, queued at, asked)
        self._quiet_from = clock()
        self._busy_since: float | None = None
        self._here_since: float | None = None
        self._stop = threading.Event()

    def start(self) -> None:
        def loop():
            while not self._stop.wait(TICK_S):
                try:
                    self.tick()
                except Exception as exc:
                    print(f"[printer] news: {type(exc).__name__}: {exc}")
        threading.Thread(target=loop, daemon=True, name="printer-news").start()

    def stop(self) -> None:
        self._stop.set()

    def event(self, event) -> None:
        if event.kind in TOLD_KINDS and self._told.has(event.job, event.kind):
            return
        with self._lock:
            self._kept.pop(event.job, None)
            self._pending.pop(event.job, None)
            self._pending[event.job] = event
            self._seen[event.job] = self._clock()

    def tick(self) -> None:
        now = self._clock()
        with self._lock:
            if not self._present():
                self._kept.update(self._pending)
                self._pending.clear()
                self._here_since = None
                return
            if self._here_since is None:
                self._here_since = now
            if self._kept and now - self._here_since >= HELLO_WAIT_S:  # no hello took it
                self._pending.update(self._kept)
                self._kept.clear()
            if self._hello and now - self._hello_at >= IN_FLIGHT_S:  # never reported back
                for e in self._hello:
                    self._pending.setdefault(e.job, e)
                self._hello = []
            if self._in_flight and now - self._in_flight[1] >= IN_FLIGHT_S:
                self._pending.setdefault(self._in_flight[0].job, self._in_flight[0])
                self._in_flight = None
            busy = self._busy_since is not None and now - self._busy_since < BUSY_S
            if self._in_flight or busy or now - self._quiet_from < self._quiet_s:
                return
            focus = self._mode() != "banter"
            event = None
            for e in list(self._pending.values()):
                if focus and e.kind not in FOCUS_KINDS:
                    continue
                if e.kind in ("paused", "failed"):
                    if now - self._seen.get(e.job, now) < SETTLE_S:
                        continue
                    if self._outdated(e):
                        del self._pending[e.job]
                        continue
                event = e
                break
            if event is None:
                return
            del self._pending[event.job]
            asked = event.kind == "started" and not self._told.has(event.job, "asked")
            self._in_flight = (event, now, asked)
        try:  # outside the lock: the desk's projects are read over the network
            projects = self._projects()
        except Exception:
            projects = None
        self._queue("printer", printer_turn(event, datetime.now().hour, projects, asked))

    def _outdated(self, event) -> bool:
        """A failure that turned out a cancel, or a pause already resumed or ended."""
        try:
            now = self._current()
        except Exception:
            return False
        if not now or now.get("job") != event.job:
            return False
        if event.kind == "failed":
            return now["state"] == "cancelled"
        return now["state"] in ("preparing", "printing", "finished", "cancelled")

    def turn_started(self) -> None:
        with self._lock:
            self._busy_since = self._clock()

    def turn_done(self) -> None:
        with self._lock:
            self._quiet_from, self._busy_since = self._clock(), None

    def result(self, said: bool) -> None:
        """What main.py did with the last queued printer line: said, or dropped (he spoke)."""
        with self._lock:
            flight, self._in_flight = self._in_flight, None
            if flight is None:
                return
            event, _, asked = flight
            if not said:
                self._pending.setdefault(event.job, event)  # a newer event for it wins
                return
        if event.kind in TOLD_KINDS:
            self._told.add(event.job, event.kind)
        if asked:
            self._told.add(event.job, "asked")

    def take_kept(self, current: bool = False) -> str | None:
        """The news kept while he was out, for the hello (then it's told). `current` (the lite
        Appy, who may keep it for hours): a pause since resumed or a failure that was a cancel is
        dropped, and one too fresh to know stays for later."""
        with self._lock:
            now, kept = self._clock(), []
            for e in list(self._kept.values()):
                if current and e.kind in ("paused", "failed"):
                    if now - self._seen.get(e.job, now) < SETTLE_S:
                        continue
                    if self._outdated(e):
                        del self._kept[e.job]
                        continue
                del self._kept[e.job]
                kept.append(e)
            if not kept:
                return None
            self._hello, self._hello_at = self._hello + kept, self._clock()
        return "; ".join(kept_line(e) for e in kept)

    def hello_result(self, said: bool) -> None:
        """What main.py did with the hello that took the kept news: said (told), or dropped
        (kept again: said on its own if no other hello takes it). Final review I-1."""
        with self._lock:
            taken, self._hello = self._hello, []
            if not said:
                for e in taken:
                    self._kept.setdefault(e.job, e)
                return
        for e in taken:
            if e.kind in TOLD_KINDS:
                self._told.add(e.job, e.kind)

    def told(self, job: str, kind: str) -> None:
        """Said elsewhere (the corner remark, the board's lite Appy): told, and not said again,
        a queued line for it included (`waiting`)."""
        self._told.add(job, kind)
        with self._lock:
            for box in (self._pending, self._kept):
                if job in box and box[job].kind == kind:
                    del box[job]
            if self._in_flight and (self._in_flight[0].job, self._in_flight[0].kind) == (job, kind):
                self._in_flight = None
            self._hello = [e for e in self._hello if (e.job, e.kind) != (job, kind)]

    def waiting(self) -> bool:
        """Whether the last queued printer line is still to be said: not once it was told
        elsewhere, or given up on (it's queued again then)."""
        with self._lock:
            return self._in_flight is not None
