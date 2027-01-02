"""When Appy says something about Fifi's battery by himself: a self-started "fifi" turn, never over
Tudor (a few quiet seconds after any turn), one at a time. What's due is the battery's own rule
(fifi_battery.py); said, it's told; dropped because he spoke, it comes again a minute later."""
from __future__ import annotations

import math
import threading
import time
from typing import Callable

from robots.fifi_battery import Battery

TICK_S = 1.0
QUIET_S = 5.0
RETRY_S = 60.0
IN_FLIGHT_S = 120.0  # a queued line never reported back is free again after this
BUSY_S = 120.0       # a turn that never ends (a thrown-away voice start) stops blocking
DESK_S = 60.0        # at the desk this long: settled (presence/remarks.py)
LINES = {
    "low": ("[fifi] Fifi's battery is at {pct} %. Tell Tudor in one short, warm line that she could do with "
            "a charge. He plugs her in himself. No greeting, no question."),
    "very_low": ("[fifi] Fifi's battery is at {pct} %: she needs the charger now. Tell Tudor in one short "
                 "line. No greeting, no question."),
    "was_low": ("[fifi] Fifi was at {pct} % when she was switched off. Remind Tudor in one short, warm line "
                "to charge her. No greeting, no question."),
}


class FifiNews:
    def __init__(self, queue: Callable[[str, str], None], mode: Callable[[], str], present: Callable[[], bool],
                 place: Callable[[], str | None], battery: Battery, quiet_s: float = QUIET_S,
                 clock: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time):
        self._queue, self._mode, self._present, self._place = queue, mode, present, place
        self._battery, self._quiet_s, self._clock, self._wall = battery, quiet_s, clock, wall
        self._lock = threading.Lock()
        self._in_flight: tuple[str, float] | None = None  # (step, when it was queued)
        self._quiet_from, self._busy_since = clock(), None
        self._retry_at = -math.inf
        self._desk: tuple[float, float] | None = None  # since when he's at the desk: (clock, epoch s)
        self._stop = threading.Event()

    def start(self) -> None:
        def loop():
            while not self._stop.wait(TICK_S):
                try:
                    self.tick()
                except Exception as exc:
                    print(f"[fifi] news: {type(exc).__name__}: {exc}")
        threading.Thread(target=loop, daemon=True, name="fifi-news").start()

    def stop(self) -> None:
        self._stop.set()

    def tick(self) -> None:
        now = self._clock()
        if self._place() != "desk":
            self._desk = None
        elif self._desk is None:
            self._desk = (now, self._wall())
        with self._lock:
            if self._in_flight and now - self._in_flight[1] < IN_FLIGHT_S:
                return
            self._in_flight = None
            busy = self._busy_since is not None and now - self._busy_since < BUSY_S
            if busy or now - self._quiet_from < self._quiet_s or now < self._retry_at:
                return
            step = self._due()
            if step is None:
                return
            self._in_flight = (step, now)
        self._queue("fifi", self._line(step))

    def _due(self) -> str | None:
        desk = self._desk
        settled = desk[1] if desk and self._clock() - desk[0] >= DESK_S else None
        return self._battery.due(self._present(), self._mode() == "banter", settled)

    def _line(self, step: str) -> str:
        return LINES[step].format(pct=self._battery.last["pct"])

    def turn_started(self) -> None:
        with self._lock:
            self._busy_since = self._clock()

    def turn_done(self) -> None:
        with self._lock:
            self._quiet_from, self._busy_since = self._clock(), None

    def recheck(self) -> str | None:
        """Just before main says the queued line: the line as it is now, or None when it no longer
        fits (she charges, or she drives): main drops it."""
        with self._lock:
            step = self._due() if self._in_flight else None
            if step is None:
                self._in_flight, self._retry_at = None, self._clock() + RETRY_S
                return None
            self._in_flight = (step, self._in_flight[1])
        return self._line(step)

    def result(self, said: bool) -> None:
        """What main did with the queued line: said, or dropped (he spoke)."""
        with self._lock:
            flight, self._in_flight = self._in_flight, None
            if not said:
                self._retry_at = self._clock() + RETRY_S
        if said and flight:
            self._battery.told(flight[0])
