"""Presence: whether Tudor is at the desk (Appy 4.2, PR 2).

The signal is the screen lock: KDE locks the screen after a few idle minutes, and Tudor locks
it himself when he leaves, so locked = away and unlocked = back. `ScreenLockWatcher` follows
`org.freedesktop.ScreenSaver.ActiveChanged` on the session bus (on Wayland there's no idle
time to read: `GetSessionIdleTime` is "not supported on this platform", and logind's IdleHint
is never set). Hearing his voice also means he's here.

`Presence` keeps the state and calls `on_leave()` / `on_arrive(seconds_away, by_voice)` on a
change (by_voice: he came back talking, so his own turn is next and needs no greeting);
`leave_turn` / `arrive_turn` are what Appy is told to say then (None: say nothing). Alarms and
proactivity (PRs 3 and 4) ask `is_present()` before speaking up.
"""
from __future__ import annotations

import threading
import time
from typing import Callable

# Away at least this long before Appy greets him back (shorter breaks get nothing)
GREET_AFTER_S = 10 * 60
# A lock this soon after a turn is him walking off mid-conversation, or locking right
# after asking something: no goodbye on top of the answer
BYE_QUIET_S = 60
SERVICE = "org.freedesktop.ScreenSaver"
PATH = "/ScreenSaver"


class Presence:
    def __init__(self, on_leave: Callable[[], None], on_arrive: Callable[[float, bool], None],
                 clock: Callable[[], float] = time.monotonic):
        self._on_leave, self._on_arrive, self._clock = on_leave, on_arrive, clock
        self._lock = threading.Lock()
        self._present = True
        self._left_at: float | None = None

    def is_present(self) -> bool:
        return self._present

    def away_for(self) -> float:
        """Seconds since he left (0 while he's here)."""
        with self._lock:
            return 0.0 if self._present or self._left_at is None else self._clock() - self._left_at

    def start_state(self, locked: bool) -> None:
        """The screen's state when Appy starts: not a change, so nothing is said."""
        with self._lock:
            self._present = not locked
            self._left_at = self._clock() if locked else None

    def locked_changed(self, locked: bool) -> None:
        self._set(not locked)

    def heard(self) -> None:
        """He spoke to Appy: he's here (even with the screen locked)."""
        self._set(True, by_voice=True)

    def _set(self, present: bool, by_voice: bool = False) -> None:
        with self._lock:
            if present == self._present:
                return
            self._present = present
            now = self._clock()
            away = 0.0 if self._left_at is None else now - self._left_at
            self._left_at = None if present else now
        try:
            self._on_arrive(away, by_voice) if present else self._on_leave()
        except Exception as exc:  # a callback must never break the watcher thread
            print(f"[presence] {'arrive' if present else 'leave'} handler failed: "
                  f"{type(exc).__name__}: {exc}")


def _duration(seconds: float) -> str:
    minutes = int(round(seconds / 60))
    hours, minutes = divmod(minutes, 60)
    if hours and minutes:
        return f"{hours} h {minutes} min"
    return f"{hours} h" if hours else f"{minutes} min"


def _part_of_day(hour: int) -> str:
    if 5 <= hour < 12:
        return "morning"
    if 12 <= hour < 18:
        return "afternoon"
    if 18 <= hour < 23:
        return "evening"
    return "night"


def leave_turn(mode: str, quiet_for: float) -> str | None:
    """What Appy is told when Tudor locks his screen, or None to say nothing: only in banter
    mode, and not right after a turn."""
    if mode != "banter" or quiet_for < BYE_QUIET_S:
        return None
    return ("[presence] Tudor just locked his screen and is stepping away from the desk. "
            "Say one short, casual bye (a few words), no question. No tool calls.")


def arrive_turn(away: float, mode: str, hour: int) -> str | None:
    """What Appy is told when Tudor is back, or None: only in banter mode, after a real
    break (GREET_AFTER_S)."""
    if mode != "banter" or away < GREET_AFTER_S:
        return None
    return (f"[presence] Tudor is back at the desk after {_duration(away)} away; it's "
            f"{_part_of_day(hour)}. Welcome him back in one short line, casual: something specific "
            f"(what you two were on before he left, or the time of day), not a stock line. No "
            f"question unless something is due soon. No tool calls.")


class ScreenLockWatcher:
    """Follows the screen lock on the session bus: `on_start(locked)` with the state when it
    connects, then `on_change(locked)` on each signal. Reconnects when the bus drops."""

    WAIT_S = 1.0  # how often the loop checks it should stop
    RETRY_S = 5.0

    def __init__(self, on_start: Callable[[bool], None], on_change: Callable[[bool], None],
                 connect: Callable | None = None, unwrap: Callable | None = None):
        self._on_start, self._on_change = on_start, on_change
        self._connect = connect or self._open
        self._unwrap = unwrap or self._unwrap_msg
        self._stop = threading.Event()

    @staticmethod
    def _open():
        from jeepney.io.blocking import open_dbus_connection
        return open_dbus_connection(bus="SESSION")

    @staticmethod
    def _unwrap_msg(msg):
        from jeepney.wrappers import unwrap_msg
        return unwrap_msg(msg)

    def start(self) -> None:
        threading.Thread(target=self._run, name="presence", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception as exc:
                print(f"[presence] screen lock watch failed ({type(exc).__name__}: {exc}); retrying")
            self._stop.wait(self.RETRY_S)

    def run_once(self, max_waits: int | None = None) -> None:
        """One connection: the state, then signals until the bus drops or stop()."""
        from jeepney import DBusAddress, MatchRule, new_method_call
        from jeepney.bus_messages import message_bus
        conn = self._connect()
        try:
            rule = MatchRule(type="signal", interface=SERVICE, member="ActiveChanged", path=PATH)
            conn.send_and_get_reply(message_bus.AddMatch(rule), timeout=2.0)
            with conn.filter(rule) as queue:
                address = DBusAddress(PATH, bus_name=SERVICE, interface=SERVICE)
                active = conn.send_and_get_reply(new_method_call(address, "GetActive"), timeout=2.0)
                self._on_start(bool(self._unwrap(active)[0]))
                waits = 0
                while not self._stop.is_set() and (max_waits is None or waits < max_waits):
                    waits += 1
                    try:
                        signal = conn.recv_until_filtered(queue, timeout=self.WAIT_S)
                    except TimeoutError:
                        continue
                    except (OSError, ConnectionError, EOFError):
                        return  # dropped: _run reconnects
                    self._on_change(bool(signal.body[0]))
        finally:
            try:
                conn.close()
            except Exception:
                pass
