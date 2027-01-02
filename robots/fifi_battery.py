"""Fifi's battery: what Appy says about it by himself, and whether she's charging.

Her % is a minute's average, and she can't tell that she's on the charger: it then reads the
charger's voltage. But a battery doesn't fill itself, so a clear rise while she stands is the
charger (Tudor, 2 Jan 2027). She's never said to be full: that can't be read.
Rules only, no thread and no talking: fifi_watch.py brings the readings, fifi_news.py says the lines.
"""
from __future__ import annotations

import json
import math
import os
import threading
import time
from pathlib import Path
from typing import Callable

LOW, VERY_LOW = 25, 10       # said once each
REARM = 40                   # ...and again only after a reading above this
CHARGE_UP = 10               # points above the lowest since she stands: charging
CHARGE_DOWN = 5              # points below the highest since: unplugged
CHARGE_JUMP = 20             # points above the drive she just made, more than a rest gives back: charging
REST_S = 120.0               # after a drive her battery recovers a little by itself
GONE_S = 60.0                # out of reach this long: switched off, not a hiccup
SAME_CHARGE_S = 600.0        # charging at the last reading, this recent: still the same charge
SAVE_S = 60.0                # only the time changed: saved at most this often
STEPS = ("low", "very_low", "was_low")


def reading(state: dict) -> int | None:
    pct = state.get("battery_pct")
    if isinstance(pct, bool) or not isinstance(pct, (int, float)) or not math.isfinite(pct) or not 0 <= pct <= 100:
        return None
    return round(pct)


def drives(state: dict) -> bool:
    return bool(state.get("moving") or state.get("busy"))


class Battery:
    def __init__(self, path: Path | None, wall: Callable[[], float] = time.time):
        self._path, self._wall = Path(path) if path else None, wall
        self._lock = threading.RLock()     # the watch, the news and a turn all use it
        self.pct: int | None = None        # right now; None: not known, or she's gone
        self.charging = False
        self.charged = False               # she came back fuller than she went, and hasn't driven since
        self.last: dict | None = None      # {"pct", "at" (epoch s), "charging"}: the last reading there was
        self._told: set[str] = set()
        self._driving = False
        self._here = False                 # the last thing heard was a state of hers
        self._still_since: float | None = None
        self._lowest: int | None = None    # since she stands
        self._highest = 0                  # since she charges
        self._drove: int | None = None     # the last reading of the drive before she stood still
        self._paused: int | None = None    # she charged and moves now: her highest then
        self._moves_since = -math.inf
        self._top: int | None = None       # the charger's reading before "unplugged": back there, she's on it again
        self._carried_at = -math.inf
        self._saved_at = -math.inf
        self._load()

    def take(self, state: dict | None) -> None:
        """Her /appy/state, or None: she's gone."""
        with self._lock:
            self._take(state)

    def carry_on_charging(self) -> None:
        """The other Appy just saw her charging (the board's switch): her next % is the charger's."""
        with self._lock:
            self._carried_at = self._wall()

    def now(self) -> float:
        return self._wall()

    def _take(self, state: dict | None) -> None:
        now = self._wall()
        if state is None:
            self.pct, self._here, self._driving, self.charging = None, False, False, False
            self._still_since = self._lowest = self._drove = self._paused = self._top = None
            return
        back, self._here = not self._here, True
        drove, self.pct, self._driving = self._driving, reading(state), drives(state)
        if self._driving:
            # taps and gestures on the cable count as moving too. Off the charger her % falls back to
            # the battery's own at once, so the next reading tells; a long drive ends it anyway
            if not drove:
                self._paused, self._moves_since = self._highest if self.charging else None, now
            elif now - self._moves_since >= REST_S:
                self._paused = None
            self._top = None
            self._drove = self.pct if self.pct is not None else self._drove
            self.charging = self.charged = False
            self._still_since = self._lowest = None
        elif self._still_since is None:
            self._still_since = now if not back else now - REST_S  # just switched on: nothing to recover from
        if self.pct is None:
            return
        before = self.last
        if self._paused is not None and not self._driving:
            self.charging, self._highest = self.pct > self._paused - CHARGE_DOWN, self._paused
            self._paused = None
        if back and not self._driving and now - self._carried_at < SAME_CHARGE_S:
            self.charging, self._highest = True, self.pct
        elif back and before and not self._driving:
            if before["charging"] and now - before["at"] < SAME_CHARGE_S and self.pct > before["pct"] - CHARGE_DOWN:
                self.charging, self._highest = True, before["pct"]
            elif self.pct >= before["pct"] + CHARGE_UP:
                self.charged = True
        if not self._driving:
            self._follow(now)
        if self.pct > REARM:
            self._told.clear()
        self.last = {"pct": self.pct, "at": now, "charging": self.charging}
        same = before and {**before, "at": now} == self.last
        if not same or now - self._saved_at >= SAVE_S:
            self._save()

    def _follow(self, now: float) -> None:
        if self.charging:
            self._highest = max(self._highest, self.pct)
            if self.pct <= self._highest - CHARGE_DOWN:
                self.charging, self._lowest, self._drove, self._top = False, self.pct, None, self._highest
        elif self._top is not None and self.pct >= self._top - 1:  # out for a moment: a battery doesn't climb back
            self.charging, self._top = True, None
        elif self._drove is not None and self.pct >= self._drove + CHARGE_JUMP:
            self.charging, self._highest = True, self.pct
        elif now - self._still_since >= REST_S:
            self._lowest = self.pct if self._lowest is None else min(self._lowest, self.pct)
            if self.pct >= self._lowest + CHARGE_UP:
                self.charging, self._highest = True, self.pct

    def due(self, here: bool, banter: bool, desk_since: float | None) -> str | None:
        """Which line is due: "very_low" (in focus too), "low", "was_low" (she was low when she was
        switched off; `desk_since`: since when he's been at the desk, epoch s), or None."""
        with self._lock:
            return self._due(here, banter, desk_since)

    def _due(self, here: bool, banter: bool, desk_since: float | None) -> str | None:
        if not here or self.charging or self._driving:
            return None
        if self._here:
            if self.pct is None or "very_low" in self._told:
                return None
            if self.pct <= VERY_LOW:
                return "very_low"
            return "low" if banter and self.pct <= LOW and "low" not in self._told else None
        last = self.last
        if (banter and last and not last["charging"] and last["pct"] <= LOW and "was_low" not in self._told
                and self._wall() - last["at"] >= GONE_S and desk_since is not None and desk_since > last["at"]):
            return "was_low"
        return None

    def told(self, step: str) -> None:
        with self._lock:
            self._told.add(step)
            self._save()

    def _load(self) -> None:
        try:
            data = json.loads(self._path.read_text()) if self._path else {}
            last, told = data.get("last"), data.get("told")
            if isinstance(last, dict) and reading({"battery_pct": last.get("pct")}) is not None \
                    and isinstance(last.get("at"), (int, float)):
                self.last = {"pct": round(last["pct"]), "at": last["at"], "charging": last.get("charging") is True}
            self._told = {s for s in told if s in STEPS} if isinstance(told, list) else set()
        except (OSError, ValueError, TypeError, AttributeError):
            pass

    def _save(self) -> None:
        self._saved_at = self._wall()
        if not self._path:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"last": self.last, "told": sorted(self._told)}))
            os.replace(tmp, self._path)
        except OSError as exc:
            print(f"[fifi] couldn't save her battery: {type(exc).__name__}")
