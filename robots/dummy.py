"""Dummy, the arm on the workbench: waking him up and putting him to bed, around his /appy API.

Waking up: the power strip's `usb` and `dummy` outlets on, wait for the arm to show up (USB or
dummy.local), open the DUMMY desktop app (its window is the page with the STOP button, and it starts
his server), wait for the server and the page, then /appy/wake (Live on, the start pose, a stretch).
Steps that are already done are skipped. Each has a deadline, and a failure says which step.
His app open with the arm "lost" (his outlet cut under it) counts as no arm: power on, then
wait for the app to report the arm "up" again.

Going to bed: /appy/sleep (park on the desk, then limp); once its "done" event says he is limp, the
app is closed and the `dummy` outlet switched off. Power is never cut from an arm that still holds
itself up: it would drop. The `usb` outlet stays on (other things charge from it).
"""
import glob
import json
import os
import shlex
import socket
import subprocess
import threading
import time
from typing import Callable

from robots.link import RobotLink

ARM_WAIT_S = 20.0  # the ESP32 boots and shows up on USB or Wi-Fi
APP_WAIT_S = 90.0  # the app may update and rebuild itself first (~10 s), then start the server
GONE_WAIT_S = 10.0  # the app closing its server
LIMP_FRESH_S = 30.0  # with his server gone, a limp reading this recent still counts
IDLE_WAIT_S = 20.0  # a request waits this long for the one before it to finish
DEFAULT_APP_CMD = "/usr/bin/python3 -I -S ~/.local/share/dummy/app/desktop/launcher.py"
DEFAULT_CLOSE_CMD = "pkill -TERM -x dummy-desktop"  # the window quits like a close: it stops its server
OUTLETS_ON = ("usb", "dummy")
OUTLET_OFF = "dummy"
# 16 Dec: refused, the model said "I'll cut it now" and then "I did": say what's still true, and the way out
NO_APP_POWER_ON = ("Nothing was switched: his outlet is still on. Dummy's app isn't running, so I can't "
                   "park him or see whether he's limp. If Tudor says he's parked or limp, call "
                   "dummy_power again with on=false and tudor_says_parked=true; otherwise tell him "
                   "the outlet is still on.")
BED_CMD = "relax"  # the cmd of every /appy/sleep job (server.py appy_sleep)
BUSY = "I'm already waking him up or putting him to bed"  # one wake-up or bedtime at a time


def arm_present() -> bool:
    """The ESP32 is on USB, or answers to dummy.local on Wi-Fi."""
    if glob.glob("/dev/ttyUSB*") or glob.glob("/dev/ttyACM*"):
        return True
    # getaddrinfo has no timeout of its own (and setdefaulttimeout is process-wide): ask in a
    # thread and give it 1 s
    box: list[bool] = []

    def look():
        try:
            socket.getaddrinfo("dummy.local", 3333)
            box.append(True)
        except OSError:
            pass
    t = threading.Thread(target=look, daemon=True)
    t.start()
    t.join(1.0)
    return bool(box)


def run_detached(command: str) -> Callable[[], None]:
    # Each word expanded on its own: expanduser only touches a leading ~, so the default command's
    # "~/.local/..." (after /usr/bin/python3) stayed literal and the launcher never ran (13 Dec)
    argv = [os.path.expanduser(word) for word in shlex.split(command)]

    def go():
        subprocess.Popen(argv, start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    return go


def _strip_error(result: str) -> str | None:
    try:
        answer = json.loads(result)
    except (TypeError, ValueError):
        return "the power strip gave no answer"
    return answer.get("error") if isinstance(answer, dict) else None


class Dummy:
    name = "Dummy"

    def __init__(self, link: RobotLink, strip=None, launch: Callable[[], None] | None = None,
                 close: Callable[[], None] | None = None,
                 arm_present: Callable[[], bool] = arm_present,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep,
                 on_bedtime: Callable[[bool, str], None] | None = None):
        self.link, self.strip = link, strip
        self.launch, self.close = launch, close
        self.arm_present, self.clock, self.sleep = arm_present, clock, sleep
        self.on_bedtime = on_bedtime  # (ok, what happened) once a bedtime has finished
        self.bed_job: int | None = None
        self.bed_break = 0  # breaks() when bed_job was sent
        self.breaks: Callable[[], int] = lambda: 0  # the event pump's lost contacts (Robots wires it)
        self.early_done: dict[int, dict] = {}  # "done" events that beat sleep()'s reply
        self.last_state: dict = {}
        self.last_state_at = float("-inf")
        self.cancelled = threading.Event()  # a stop during a wake-up: don't turn Live on
        # closing the app and cutting power takes ~10 s: off the event pump's thread, so Dummy
        # keeps hearing from Appy meanwhile (tests run it in place)
        self.background: Callable[[Callable[[], None]], None] = (
            lambda f: threading.Thread(target=f, daemon=True, name="dummy-bedtime").start())
        self.lock = threading.Lock()  # one wake-up or bedtime at a time

    @classmethod
    def from_env(cls, strip=None, env=os.environ, **kw) -> "Dummy | None":
        url = env.get("DUMMY_URL", "http://127.0.0.1:8080").strip()
        if not url:
            print("[dummy] off (DUMMY_URL is empty)")
            return None
        return cls(RobotLink("Dummy", url), strip,
                   launch=run_detached(env.get("DUMMY_APP_CMD", "").strip() or DEFAULT_APP_CMD),
                   close=run_detached(env.get("DUMMY_CLOSE_CMD", "").strip() or DEFAULT_CLOSE_CMD),
                   **kw)

    # ---------- reading him ----------
    def state(self) -> dict:
        st = self.link.state()
        if "error" not in st:
            self.last_state, self.last_state_at = st, self.clock()
        return st

    def can_drive(self, st: dict | None = None) -> str | None:
        """Why Appy can't drive him now, or None. Live is the gate (Tudor's hand on it)."""
        st = self.state() if st is None else st
        if "error" in st:
            return "Dummy's app isn't running (say \"wake up Dummy\")"
        if st.get("arm") == "lost":
            return ("Dummy's arm isn't connected (his app lost the link to it), so he can't move "
                    "(say \"wake up Dummy\")")
        if not st.get("live"):
            return "Live is off on Dummy, so he isn't taking orders from me"
        return None

    def say(self, text: str, need_wake: bool = False, follow_up: bool = False) -> dict:
        return self.link.say(text, need_wake=need_wake, follow_up=follow_up)

    def wait_idle(self, seconds: float = IDLE_WAIT_S) -> dict:
        """Wait (up to `seconds`) for what he's doing to finish, so a request chained after another
        ("up 2 cm, then wave") starts from where the first ended instead of cutting it off. His
        state at the end."""
        box: dict = {}

        def idle() -> bool:
            box["st"] = self.state()
            st = box["st"]
            return "error" in st or not (st.get("busy") or st.get("moving"))
        self._wait(idle, seconds, step=0.2)
        return box["st"]

    def stop(self) -> dict:
        return self.link.stop()

    # ---------- waking up ----------
    def _wait(self, what: Callable[[], bool], seconds: float, step: float = 0.5) -> bool:
        end = self.clock() + seconds
        while True:
            if what():
                return True
            if self.clock() >= end:
                return False
            self.sleep(step)

    def wake_up(self) -> dict:
        """The whole wake-up. {"ok": True, "job": id, "steps": [...]} once /appy/wake took it (the job's
        "done" event says when he has stretched), {"ok": True, "already": True} if he was awake, or
        {"error": what stalled, "steps": [...]}."""
        if not self.lock.acquire(blocking=False):
            return {"error": BUSY}
        self.cancelled.clear()
        try:
            return self._wake_up()
        finally:
            self.lock.release()

    def _wake_up(self) -> dict:
        steps: list[str] = []

        def fail(why: str) -> dict:
            return {"error": why, "steps": steps}

        st = self.state()
        down = "error" in st
        # his app open with its link to the arm lost (his outlet was cut, 13 Dec): live and awake
        # mean nothing then, so it's power and the arm as if the app weren't running
        lost = not down and st.get("arm") == "lost"
        if not down and not lost and st.get("live") and st.get("awake"):
            return {"ok": True, "already": True, "steps": steps}
        if down or lost:  # no server, or no arm behind it: power, the arm, the app
            if self.strip is not None:
                for outlet in OUTLETS_ON:
                    if err := _strip_error(self.strip.switch(outlet, True)):
                        return fail(f"I couldn't switch the {outlet} outlet on: {err}")
                steps.append("power on")
        if down:
            if not self._wait(lambda: self.arm_present() or self.cancelled.is_set(), ARM_WAIT_S):
                why = f"the arm didn't show up within {ARM_WAIT_S:.0f} s, on USB or Wi-Fi (is it plugged in?)"
                # nothing ever drove the motors, so his outlet can go off without dropping him (16 Dec:
                # left on, nothing would cut it later with no app to say he's limp); USB stays, as at bedtime
                if self.strip is not None:
                    if err := _strip_error(self.strip.switch(OUTLET_OFF, False)):
                        return fail(f"{why}; his outlet is still on: I couldn't switch it off: {err}")
                    return fail(f"{why}; I switched his outlet back off")
                return fail(why)
            steps.append("arm found")
        elif lost:  # on USB isn't enough: his app has to have reconnected to it
            if not self._wait(lambda: self.state().get("arm") == "up" or self.cancelled.is_set(),
                              ARM_WAIT_S):
                return fail(f"his app didn't get the arm back within {ARM_WAIT_S:.0f} s: his power "
                            "is on, but the link to the arm is still lost (is it plugged in?)")
            steps.append("arm reconnected")
        if "error" in st or not st.get("page_open"):
            if self.launch is None:
                return fail("I don't know how to open Dummy's app (DUMMY_APP_CMD)")
            self.launch()
            steps.append("app opened")

            def ready() -> bool:
                s = self.state()
                return "error" not in s and bool(s.get("page_open"))
            if not self._wait(lambda: ready() or self.cancelled.is_set(), APP_WAIT_S, step=1.0):
                return fail(f"Dummy's app didn't come up within {APP_WAIT_S:.0f} s")
        if self.cancelled.is_set():  # "Dummy, stop" while he was booting: Live stays off
            return fail("stopped before Live went on")
        r = self.link.wake()
        if "error" in r or not r.get("ok"):
            return fail(r.get("error") or r.get("result") or "he didn't take the wake-up")
        steps.append("live on")
        return {"ok": True, "job": r.get("id"), "steps": steps}

    # ---------- going to bed ----------
    def put_to_bed(self, tudor_says_parked: bool = False) -> dict:
        """Park, go limp, then (on the "done" event) close the app and cut his power.
        {"ok": True, "job": id} when the park has started; {"ok": True, "done": ...} when there was
        nothing to park; {"error": why} otherwise (power left on). `tudor_says_parked` only counts
        with his app closed, when nothing else can tell: an app that sees him holding outranks it."""
        if not self.lock.acquire(blocking=False):
            return {"error": BUSY}
        try:
            st = self.state()
            if "error" in st:  # no server: power off only if we just saw him limp, or on Tudor's word
                fresh = self.last_state.get("limp") and self.clock() - self.last_state_at <= LIMP_FRESH_S
                if fresh or tudor_says_parked:
                    return {"ok": True, "done": self._power_off()}
                return {"error": NO_APP_POWER_ON}
            if st.get("limp"):
                return {"ok": True, "done": self._finish_bed()}
            if not st.get("live"):
                return {"error": "Live is off and he isn't parked, so I left his power on. "
                                 "Park him (Rest pose, then Relax all) and ask again."}
            r = self.link.sleep()
            if "error" in r or not r.get("ok"):
                return {"error": r.get("error") or r.get("result") or "he didn't take the bedtime"}
            self.bed_job, self.bed_break = r.get("id"), self.breaks()
            if (early := self.early_done.pop(self.bed_job, None)) is not None:
                self.on_event(early)
            return {"ok": True, "job": self.bed_job}
        finally:
            self.lock.release()

    def on_event(self, ev: dict) -> None:
        """The robot's events: a bedtime's park finishing closes the app and cuts the power."""
        if ev.get("kind") != "done":
            return
        # its own command too: an id from before his app restarted may name another job of the
        # new run (no boot id to see a restart that collides), and that one mustn't cut his power
        if self.bed_job is None or ev.get("id") != self.bed_job or ev.get("cmd") != BED_CMD:
            if self.lock.locked():  # a bedtime may be waiting for sleep()'s reply
                self.early_done = {**dict(list(self.early_done.items())[-4:]), ev.get("id"): ev}
            return
        self.bed_job = None
        self.background(lambda: self._bed_done(ev))

    def forget_jobs(self, breaks: int) -> bool:
        """His app restarted: his job ids start over. A bedtime sent since the pump's last lost
        contact (`breaks`, 0: never lost) went to the new run and stays; True if an older one was
        forgotten (it never finishes now: his power stays on)."""
        self.early_done = {}
        if self.bed_job is None or (breaks and self.bed_break == breaks):
            return False
        self.bed_job = None
        return True

    def _bed_done(self, ev: dict) -> None:
        if not ev.get("ok"):
            self._bedtime(False, f"he didn't get parked ({ev.get('result')}), so his power stays on")
            return
        st = self.state()
        if "error" not in st and not st.get("limp"):
            self._bedtime(False, "he isn't limp, so his power stays on")
            return
        self._bedtime(True, self._finish_bed())

    def _bedtime(self, ok: bool, what: str) -> None:
        if self.on_bedtime:
            self.on_bedtime(ok, what)

    def _finish_bed(self) -> str:
        """He is limp at rest: close the app (it stops his server), then his outlet off."""
        if self.close is not None:
            self.close()
            self._wait(lambda: "error" in self.link.state(), GONE_WAIT_S)
        return self._power_off()

    def _power_off(self) -> str:
        if self.strip is None:
            return "parked and limp (no power strip to switch off)"
        if err := _strip_error(self.strip.switch(OUTLET_OFF, False)):
            return f"parked and limp, but I couldn't switch his outlet off: {err}"
        return "parked, limp, and his power is off"
