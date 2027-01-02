"""How Fifi is: one thread asks her display for /appy/state every 15 s and everything else reads
what it brought (the board's card, her battery's rules, fifi_news.py), so her little web server,
which answers one request at a time and also has the phone's Stop, gets no more than that.
The lite Appy (lite.py) has one too, for the card only, that asks while the board is his (`active`).
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta
from typing import Callable

from robots.fifi import Fifi, carried
from robots.fifi_battery import CHARGE_UP, Battery, drives

EVERY_S = 15.0
STANDBY_S = 1.0  # on standby: how soon it notices that the board is his
NO_SIGN = "unknown, so say neither yes nor no: she can't feel a charger. It shows once her % has climbed"
TOO_FULL = "can't be told when she's this full"
MISSES = 2  # no answer this many times running: she's off. One is the WiFi


def when(at: float, now: float) -> str:
    """"today 14:05", "yesterday 22:40", "31 Dec 22:40"."""
    then, today = datetime.fromtimestamp(at), datetime.fromtimestamp(now).date()
    day = ("today" if then.date() == today else "yesterday" if then.date() == today - timedelta(days=1)
           else f"{then.day} {then:%b}")
    return f"{day} {then:%H:%M}"


def _doing(state: dict) -> str | None:
    if state.get("arm") != "up":  # her display is on, her body (the Pico) doesn't answer it
        return None
    return "driving" if drives(state) else "standing"


class FifiWatch:
    def __init__(self, fifi: Fifi, battery: Battery, every_s: float = EVERY_S,
                 active: Callable[[], bool] = lambda: True):
        self.fifi, self.battery, self.every_s, self.active = fifi, battery, every_s, active
        self.up: bool | None = None  # None: not known yet
        self._state: dict = {}
        self._missed = 0
        self._lock = threading.Lock()
        self._stop = threading.Event()

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True, name="fifi-watch").start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll()
            except Exception as exc:
                print(f"[fifi] watch: {type(exc).__name__}: {exc}")
            self._stop.wait(self.every_s if self.active() else STANDBY_S)

    def poll(self) -> None:
        if not self.active():
            with self._lock:
                if self.up is not None:  # what she was isn't what she is by the time it's his again
                    self.up, self._state, self._missed = None, {}, 0
                    self.battery.take(None)
            return
        if self._heard(self.fifi.state()):
            return
        with self._lock:
            self._missed += 1
            if self._missed >= MISSES:
                self.up, self._state = False, {}
                self.battery.take(None)

    def _heard(self, state) -> bool:
        """Take in an answer of hers; False when it isn't one."""
        if not isinstance(state, dict) or "error" in state:
            return False
        with self._lock:
            self.up, self._state, self._missed = True, state, 0
            self.battery.take(state)
        return True

    def loaded(self, things: list) -> None:
        """What's in her after a load, from her own answer: no need to wait for the next round."""
        with self._lock:
            if self.up:
                self._state = {**self._state, "carrying": things}

    def card(self) -> dict:
        """The board's FIFI card (`cards.fifi`). Whether she's in her dock, and what she last said,
        she doesn't tell yet: null."""
        with self._lock:
            if self.up is None:
                raise RuntimeError("she hasn't been asked yet")
            up, state = self.up, self._state
            charging = self.battery.charging and self.battery.pct is not None  # no body, no telling
            return {"up": up, "doing": _doing(state) if up else None,
                    "battery_pct": None if charging or not up else self.battery.pct, "charging": charging,
                    "docked": None, "carrying": carried(state) if up else None, "last_said": None}

    def status(self) -> dict:
        """For the model: asked of her now, never from memory."""
        state = self.fifi.state()
        return self._words(state if self._heard(state) else None)

    def glance(self) -> dict | None:
        """The same from the last round, at most `every_s` old; she isn't asked. None: not known yet."""
        with self._lock:
            up, state = self.up, self._state
        return None if up is None else self._words(state if up else None)

    def _words(self, state: dict | None) -> dict:
        if state is None:
            out = {"on": False, "note": "She's off or out of reach."}
            if last := self.battery.last:
                seen = "on the charger" if last["charging"] else f"{last['pct']} %"
                out["battery_last_seen"] = f"{seen}, {when(last['at'], self.battery.now())}"
            return out
        out = {"on": True}
        if doing := _doing(state):
            out["doing"] = doing
        else:
            out["note"] = "Her display answers, but her body doesn't: she can't move."
        return {**out, "carrying": carried(state), "battery": self._battery_words()}

    def charging_words(self) -> str:
        """For the note of one turn only: in a tool's result it would stay in the history, and "can't be
        told" from ten minutes ago won over "she's charging" now."""
        b = self.battery
        if b.pct is None:
            return "can't be told right now"
        return "yes" if b.charging else TOO_FULL if b.pct > 100 - CHARGE_UP else NO_SIGN

    def _battery_words(self) -> str:
        b = self.battery
        if b.pct is None:
            return "not known right now"
        if b.charging:
            return "she's charging (how full she is can't be read until she's unplugged)"
        if b.pct == 0:
            return "0 %, too empty to drive"
        return f"{b.pct} %, she has been charged" if b.charged else f"{b.pct} %"
