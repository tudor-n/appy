"""When Appy says printer news (docs/superpowers/specs/2026-12-05-printer-design.md).

A print event (printer.Event) is said on its own, anywhere in the lab (Tudor), as a self-started
"printer" turn: never over him (a few quiet seconds after any turn), one at a time, the latest per
print. Dropped because he spoke, it comes again; said, it's told (printer.Told) and done.
- Out of the room: kept for the hello (`take_kept`); back with no hello, it's said on its own.
- Focus: a start or finish waits for banter; a pause or failure is still said.
- Works without the cameras: `present` is then always True.
"""
from __future__ import annotations

import math
import threading
import time
from datetime import datetime
from typing import Callable

from printer import Event
from presence.turns import kept_line, printer_turn

HELLO_WAIT_S = 10.0   # back in the room: the hello has this long to take the kept news
IN_FLIGHT_S = 120.0   # a queued line never reported back is free again after this
BUSY_S = 120.0        # a turn that never ends (a thrown-away voice start) stops blocking
TICK_S = 0.5
# a failure or pause waits this long, then is checked against the printer once more: the cancel
# code can come a report after FAILED, and a pause may be resumed (final review)
SETTLE_S = 3.0
# a start held back this long (focus) is no news: the line says it has just started
START_FRESH_S = 600.0
# after a line the model couldn't say (its server is down): each try shuts the ear for a while
RETRY_S = (60.0, 300.0, 900.0)
# told to be quiet in the middle of a line: that one isn't said again before this
HUSHED_S = 300.0
TOLD_KINDS = ("started", "finished", "failed")
FOCUS_KINDS = ("paused", "failed")
# The same pause again this soon after it was said (it stopped again as he tried to resume it, or the
# hello had just told him): he knows. Still paused at REMIND_S, it's said once more. Live 22 Dec
# 2026: one print's pause was said ten times in an evening
SAME_PAUSE_S = 180.0
REMIND_S = 600.0
# A print can pause more than once, so a told pause is kept with when it was said (epoch s): any
# pause of that print before then is told (what the board's lite Appy needs, handover.py)
PAUSED_AT = "paused@"


def _told_until(kind: str) -> float | None:
    """When a pause was said, from its told mark; None for any other mark."""
    try:
        return float(kind.removeprefix(PAUSED_AT)) if kind.startswith(PAUSED_AT) else None
    except ValueError:
        return None


class PrinterNews:
    def __init__(self, queue: Callable[[str, str], None], mode: Callable[[], str],
                 present: Callable[[], bool], told, projects: Callable[[], list[str] | None] =
                 lambda: None, quiet_s: float = 5.0, clock: Callable[[], float] = time.monotonic,
                 current: Callable[[], dict | None] = lambda: None,
                 wall: Callable[[], float] = time.time):
        self._queue, self._mode, self._present, self._told = queue, mode, present, told
        self._current = current                  # the printer's summary now (Printer.summary)
        self._seen: dict[str, float] = {}       # job -> when its latest event came
        self._wall, self._seen_at = wall, {}     # the same in epoch s, for the pauses told
        self._hello: list = []                   # taken by a hello not yet said (or dropped)
        self._hello_at = 0.0
        self._projects, self._quiet_s, self._clock = projects, quiet_s, clock
        self._lock = threading.Lock()
        self._pending: dict[str, object] = {}   # job -> the latest event to say
        self._pause_said: dict[str, tuple] = {}  # job -> (when, reason) of the last pause told
        self._hushed: dict[str, float] = {}      # job -> its news waits until then
        self._not_before: dict[str, float] = {}  # job -> its pause waits until then
        self._kept: dict[str, object] = {}      # job -> the latest event while he was out
        self._in_flight: tuple | None = None    # (event, queued at, asked)
        self._also: list = []                   # other finishes in the queued line
        self._trying = False                    # main is saying the queued line (recheck)
        self._failed, self._retry_at = 0, -math.inf  # lines in a row not said, and the next try
        self._line_projects: list[str] | None = None  # what that line may offer to note it in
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
            self._failed, self._retry_at = 0, -math.inf  # an older line's pause isn't this one's
            self._seen[event.job], self._seen_at[event.job] = self._clock(), self._wall()
            at, reason = self._pause_said.get(event.job, (-REMIND_S, None))
            self._not_before.pop(event.job, None)
            self._hushed.pop(event.job, None)
            if event.kind == "paused" and reason == event.reason and self._clock() - at < SAME_PAUSE_S:
                self._not_before[event.job] = at + REMIND_S

    def untold(self) -> list[dict]:
        """The finishes, failures and pauses not said yet, for the other Appy (handover.py): he
        may come back to that one, whose printer only shows the print after it."""
        with self._lock:
            events = {**self._kept, **self._pending}
            return [{"kind": e.kind, "job": e.job, "file": e.file, "reason": e.reason,
                     "at": self._seen_at.get(e.job, 0)} for e in events.values() if e.kind != "started"]

    def take_over(self, raw: dict) -> None:
        """One of the other Appy's `untold`: news here too, unless it was told, is known, or isn't
        so any more. Anything malformed is ignored."""
        kind, job, file, reason, at = (raw.get(k) for k in ("kind", "job", "file", "reason", "at"))
        if not (kind in ("finished", "failed", "paused") and isinstance(job, str) and job and isinstance(file, str)
                and (reason is None or isinstance(reason, str))
                and isinstance(at, (int, float)) and not isinstance(at, bool)):
            return
        event = Event(kind, job[:200], file[:200], 0, reason and reason[:300])
        if self._told_already(event, at) or self._over(event):
            return
        with self._lock:
            if job in self._pending or job in self._kept or any(e.job == job for e in self._hello) or (
                    self._in_flight and self._in_flight[0].job == job) or any(e.job == job for e in self._also):
                return
            self._pending[job] = event
            self._seen[job], self._seen_at[job] = self._clock(), at

    def _told_already(self, event, at: float) -> bool:
        if event.kind != "paused":
            return self._told.has(event.job, event.kind)
        return any((until := _told_until(kind)) is not None and at <= until + 1
                   for kind in self._told.export().get(event.job, ()))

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
                for e in (self._in_flight[0], *self._also):
                    self._pending.setdefault(e.job, e)
                self._in_flight, self._also = None, []
            busy = self._busy_since is not None and now - self._busy_since < BUSY_S
            if self._in_flight or busy or now - self._quiet_from < self._quiet_s or now < self._retry_at:
                return
            focus = self._mode() != "banter"
            event = None
            for e in list(self._pending.values()):
                if now < self._hushed.get(e.job, now):
                    continue
                if focus and e.kind not in FOCUS_KINDS:
                    continue
                if e.kind == "started" and (now - self._seen.get(e.job, now) > START_FRESH_S or self._over(e)):
                    del self._pending[e.job]
                    continue
                if e.kind in ("paused", "failed"):
                    if now - self._seen.get(e.job, now) < SETTLE_S:
                        continue
                    if self._outdated(e):
                        del self._pending[e.job]
                        continue
                    if e.kind == "paused" and now < self._not_before.get(e.job, now):
                        continue
                event = e
                break
            if event is None:
                return
            del self._pending[event.job]
            asked = event.kind == "started" and not self._told.has(event.job, "asked")
            self._in_flight = (event, now, asked)
            # finished while he was out or Appy was off: one line for them all (three in a row, 26 Dec)
            self._also = [e for e in self._pending.values() if e.kind == event.kind == "finished"
                          and now >= self._hushed.get(e.job, now)]
            for e in self._also:
                del self._pending[e.job]
            also = [e.file for e in self._also]
        try:  # outside the lock: the desk's projects are read over the network
            projects = self._projects()
        except Exception:
            projects = None
        self._line_projects = projects
        self._queue("printer", printer_turn(event, datetime.now().hour, projects, asked, also))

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

    def _over(self, event) -> bool:
        """`_outdated`, or a start or pause of a print that isn't on the printer any more."""
        try:
            now = self._current()
        except Exception:
            return False
        if now and now.get("state") != "off" and event.kind in ("started", "paused"):
            if now.get("job") != event.job:
                return True
            if event.kind == "started":
                return now["state"] not in ("preparing", "printing", "paused")
        return event.kind in ("paused", "failed") and self._outdated(event)

    def turn_started(self) -> None:
        with self._lock:
            self._busy_since = self._clock()

    def turn_done(self) -> None:
        with self._lock:
            self._quiet_from, self._busy_since = self._clock(), None

    def result(self, said: bool, cut: bool = False, hushed: bool = False) -> None:
        """What main.py did with the last queued printer line: said, or dropped (he spoke). `cut`: he
        talked over it, which is no failure either; `hushed`: only to have him quiet."""
        with self._lock:
            flight, self._in_flight = self._in_flight, None
            also, self._also = self._also, []
            tried, self._trying = self._trying, False
            if said:
                self._failed = 0
            elif tried and not cut:
                self._retry_at = self._clock() + RETRY_S[min(self._failed, len(RETRY_S) - 1)]
                self._failed += 1
            if flight is None:
                return
            event, _, asked = flight
            if not said:
                self._hush((event, *also) if hushed else ())
                for e in (event, *also):
                    self._pending.setdefault(e.job, e)  # a newer event for it wins
                return
        for e in (event, *also):
            self._mark(e.job, e.kind, e.reason)
        if asked:
            self._told.add(event.job, "asked")

    def take_kept(self, current: bool = False) -> str | None:
        """The news kept while he was out, for the hello (then it's told). `current` (the lite
        Appy, who has no other way to say it and may keep it for hours): what's no longer so is
        dropped (`_over`), a pause or failure too fresh to know waits, and so does a start or
        finish in focus mode, for banter."""
        focus = current and self._mode() != "banter"
        with self._lock:
            now, kept = self._clock(), []
            for e in list(self._kept.values()):
                if current:
                    if focus and e.kind not in FOCUS_KINDS:
                        continue
                    if e.kind in ("paused", "failed") and now - self._seen.get(e.job, now) < SETTLE_S:
                        continue
                    if self._over(e):
                        del self._kept[e.job]
                        continue
                del self._kept[e.job]
                kept.append(e)
            if not kept:
                return None
            self._hello, self._hello_at = self._hello + kept, self._clock()
        return "; ".join(kept_line(e) for e in kept)

    def _hush(self, events) -> None:
        """Caller holds the lock."""
        self._hushed.update((e.job, self._clock() + HUSHED_S) for e in events)

    def hello_result(self, said: bool, hushed: bool = False) -> None:
        """What main.py did with the hello that took the kept news: said (told), or dropped
        (kept again: said on its own if no other hello takes it). Final review I-1."""
        with self._lock:
            taken, self._hello = self._hello, []
            if not said:
                self._hush(taken if hushed else ())
                for e in taken:
                    self._kept.setdefault(e.job, e)
                return
        for e in taken:
            self._mark(e.job, e.kind, e.reason)

    def _mark(self, job: str, kind: str, reason: str | None = None) -> str:
        if kind == "paused":
            self._pause_said[job] = (self._clock(), reason)
            kind = f"{PAUSED_AT}{self._wall():.0f}"
        self._told.add(job, kind)
        return kind

    def told(self, job: str, kind: str) -> None:
        """Said elsewhere (the corner remark, the board's lite Appy): told, and not said again,
        a queued line for it included (`waiting`)."""
        until = _told_until(self._mark(job, kind))

        def same(e) -> bool:
            if until is not None:  # rounded to the second
                return e.job == job and e.kind == "paused" and self._seen_at.get(job, 0) <= until + 1
            return (e.job, e.kind) == (job, kind)
        with self._lock:
            for box in (self._pending, self._kept):
                if job in box and same(box[job]):
                    del box[job]
            self._also = [e for e in self._also if not same(e)]
            if self._in_flight and same(self._in_flight[0]):  # the line goes; the others in it stay due
                for e in self._also:
                    self._pending.setdefault(e.job, e)
                self._in_flight, self._also = None, []
            self._hello = [e for e in self._hello if not same(e)]

    def recheck(self) -> str | None:
        """Just before main says the queued line: its prompt again, without what was told elsewhere
        meanwhile, or None when it's all told (main drops it)."""
        with self._lock:
            if self._in_flight is None:
                return None
            (event, _, asked), also = self._in_flight, [e.file for e in self._also]
            self._trying = True
        return printer_turn(event, datetime.now().hour, self._line_projects, asked, also)

    def waiting(self) -> bool:
        """Whether the last queued printer line is still to be said: not once it was told
        elsewhere, or given up on (it's queued again then)."""
        with self._lock:
            return self._in_flight is not None
