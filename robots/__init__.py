"""The robots in the lab, through Appy: Dummy (the arm, RobotArmControl) and fifi (the desk robot).

- `link.py`: the HTTP link to a robot's /appy API, and the event pump.
- `dummy.py`: waking Dummy up (power, app, Live) and putting him to bed.
- `fifi.py`: fifi, offline until her head serves the same API (FIFI_URL).
- `router.py`: what happens to a heard line before the model (stop, focus names, two ears).
- `intents.py`: clear requests about Dummy, for tools.forced_call.

`Robots` ties them together for main.py: routing, stopping, the tools the model calls, and the
lines Appy says when a robot's job finishes (a self-started "robot" turn; in banter only, except
a wake-up or bedtime, which he always reports since he did it himself).
Design: docs/superpowers/specs/2026-12-12-robots-design.md.
"""
import json
import os
import queue
import threading
import time
from typing import Callable

from robots.dummy import Dummy
from robots.fifi import Fifi
from robots.intents import robot_request
from robots.link import EventPump
from robots.router import Route, Router, stop_target

QUICK_ANSWER_S = 2.5  # a wake-up or bedtime that fails at once is answered in the tool result
UNCLAIMED_S = 30.0  # a "done" that beat its job's registration waits this long to be claimed
JOB_KEEP_S = 600.0  # a job not reported in this long is forgotten (a pick takes ~1 min)
REPORT_GAP_S = 60.0  # Dummy's own remarks ("report" events) get at most one line a minute
FOCUS_ERROR = "Focus mode: Tudor talks to Dummy himself (\"Dummy, ...\"); don't drive him now."


def _json(d: dict) -> str:
    return json.dumps(d, separators=(",", ":"))


def _schema(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties, "required": required}}}


def report_text(kind: str, what: str, ev: dict) -> str:
    """The self-started turn's text for a finished robot job (main queues it as "robot")."""
    result = ev.get("result") or ""
    if kind == "wake":
        if ev.get("ok"):
            how = result or "Live is on, at his start pose"  # his own words: a stretch only if he did one
            return (f"[robot] Dummy is awake: {how}. Tell Tudor in one short line; you may tease Dummy "
                    "a little (a puppy, a golden retriever). No greeting.")
        return (f"[robot] Waking Dummy up didn't work: {result}. Tell Tudor in one short line what "
                f"stalled, in plain words. No greeting.")
    if kind == "bed":
        if ev.get("ok"):
            return f"[robot] Dummy is in bed: {result}. Tell Tudor in one short line. No greeting."
        return (f"[robot] Putting Dummy to bed didn't finish: {result}. Tell Tudor in one short line "
                f"what happened, in plain words. No greeting.")
    if kind == "report":
        why = f" ({ev['why']})" if ev.get("why") else ""
        return (f"[robot] Dummy just {ev.get('did', 'reacted')}{why}. You may answer him in one short "
                f"line; don't give him another order or tease him again.")
    held = f" He's holding the {ev['held']}." if ev.get("held") else ""
    if ev.get("ok"):
        return (f"[robot] Dummy finished what Tudor asked ({what}): {result}.{held} Tell Tudor in one "
                f"short line that it's done; you may tease Dummy a little (a puppy, a golden "
                f"retriever). No greeting.")
    return (f"[robot] Dummy couldn't finish what Tudor asked ({what}): {result}.{held} Tell Tudor in "
            f"one short line what went wrong, in plain words. No greeting.")


class Robots:
    def __init__(self, dummy: Dummy | None, fifi: Fifi, mode: Callable[[], str],
                 queue_turn: Callable[[str], None], put_heard: Callable[[str], None] | None = None,
                 clock: Callable[[], float] = time.monotonic, run=None):
        self.dummy, self.fifi = dummy, fifi
        self.mode = mode
        self.queue_turn = queue_turn  # a "robot" self-started turn with this text
        self.put_heard = put_heard  # a line Dummy's mic heard, for the turn queue
        self.clock = clock
        self.run = run or (lambda fn: threading.Thread(target=fn, daemon=True).start())
        self.router = Router(mode, clock)
        self._talk_q = None  # Appy talking on/off, for Dummy's ear (_talking)
        self.jobs: dict = {}  # Dummy's job id -> (kind, what was asked, when)
        self.unclaimed: dict = {}  # job id -> (its "done" event, when it came)
        self.last_report = -REPORT_GAP_S
        self.lock = threading.Lock()
        self.pump = EventPump(dummy.link, mode, self.on_dummy_event) if dummy else None
        if dummy is not None:
            dummy.on_bedtime = self._bedtime

    @classmethod
    def build(cls, power_strip, mode, queue_turn, put_heard=None, env=os.environ) -> "Robots":
        dummy = Dummy.from_env(power_strip, env)
        fifi = Fifi.from_env(env)
        print(f"[robots] Dummy {'at ' + dummy.link.url if dummy else 'off'}; "
              f"fifi {'at ' + fifi.link.url if fifi.online else 'not online yet'}")
        return cls(dummy, fifi, mode, queue_turn, put_heard)

    def start(self) -> None:
        if self.pump:
            self.pump.start()

    def close(self) -> None:
        if self.pump:
            self.pump.stop()

    # ---------- what's heard ----------
    def route(self, text: str, source: str, at: float | None = None) -> Route:
        """Route a line (see router.py); stops go out at once, before anything else."""
        r = self.router.route(text, source, at)
        if r.stop:
            self.stop(r.stop)
        return r

    def turn_started(self) -> None:
        """Appy starts talking: the router's echo window, and Dummy's ear ignores what it hears
        (his voice) until turn_done, a stop apart."""
        self.router.turn_started()
        self._talking(True)

    def turn_done(self) -> None:
        self.router.turn_done()
        self._talking(False)

    def _talking(self, on: bool) -> None:
        """Told in order by one worker (two threads could deliver "on" after "off")."""
        if self.dummy is None or self.pump is None or not self.pump.up:  # only while he's there
            return
        if self._talk_q is None:
            self._talk_q = queue.SimpleQueue()

            def tell():
                while True:
                    self.dummy.link.talking(self._talk_q.get())
            threading.Thread(target=tell, daemon=True, name="dummy-talking").start()
        self._talk_q.put(on)

    def heard_now(self, text: str, source: str) -> bool:
        """The moment a line is heard (the ear's thread, before the turn queue, the music filter and
        any turn that's running): a stop goes out now. True if it was one. Dummy's mic hearing
        Appy say "stop" is Appy's voice, not a stop. A stop sent twice (here, then routed) is fine."""
        if not (who := stop_target(text)):
            return False
        if source == "dummy_ear" and self.router.echo(self.router.clock()):
            return False
        self.stop([who])
        return True

    def stop(self, targets: list[str]) -> None:
        robots = []
        if self.dummy and ("all" in targets or "dummy" in targets):
            robots.append(self.dummy)
        if self.fifi.online and ("all" in targets or "fifi" in targets):
            robots.append(self.fifi)
        if self.dummy in robots:
            self.dummy.cancelled.set()  # a wake-up still booting won't turn Live on
        for robot in robots:
            print(f"[robots] STOP -> {robot.name}")
            self.run(robot.stop)

    def to_robot(self, route: Route, text: str) -> None:
        """Focus mode: a line naming a robot goes to that robot, which answers it itself."""
        if route.robot == "dummy" and self.dummy:
            r = self.dummy.say(text, need_wake=True)
            print(f"[robots] Dummy <- {text!r}: {r.get('result') or r.get('error')}")
            if "error" in r and robot_request(text) == ("dummy_power", {"on": True}):
                self._start_wake()  # "Dummy, wake up" with his app not running: only Appy can
        elif route.robot == "fifi":
            r = self.fifi.say(text, need_wake=True)
            print(f"[robots] fifi <- {text!r}: {r.get('result') or r.get('error')}")

    # ---------- Dummy's events ----------
    def on_dummy_event(self, ev: dict) -> None:
        self.dummy.on_event(ev)  # a bedtime's park finishing
        kind = ev.get("kind")
        if kind == "heard" and self.put_heard and ev.get("text"):
            self.put_heard(ev["text"])
        elif kind == "done":
            with self.lock:
                job = self.jobs.pop(ev.get("id"), None)
                job = job and job[:2]
                if job is None:
                    self.unclaimed[ev.get("id")] = (ev, self.clock())
            if job is not None:
                self._job_done(job, ev)
        elif kind == "report" and self.mode() == "banter":
            now = self.clock()
            if now - self.last_report >= REPORT_GAP_S:
                self.last_report = now
                self.queue_turn(report_text("report", "", ev))

    def _register(self, job_id, kind: str, what: str) -> None:
        if job_id is None:
            return
        with self.lock:
            now = self.clock()
            self.unclaimed = {k: v for k, v in self.unclaimed.items() if now - v[1] <= UNCLAIMED_S}
            early = self.unclaimed.pop(job_id, None)
            # a job never reported (his app closed mid-job) mustn't wait forever: his ids start
            # over at 1 when the app restarts, and an old entry would claim a new job's "done"
            self.jobs = {k: v for k, v in self.jobs.items() if now - v[2] <= JOB_KEEP_S}
            if early is None:
                self.jobs[job_id] = (kind, what, now)
        if early is not None:
            self._job_done((kind, what), early[0])

    def _job_done(self, job: tuple, ev: dict) -> None:
        kind, what = job
        if kind == "bed":  # Dummy.on_event finishes it (app closed, power off), then _bedtime
            return
        if kind == "wake" or self.mode() == "banter":  # in focus, his own beep was the answer
            self.queue_turn(report_text(kind, what, ev))

    def _bedtime(self, ok: bool, what: str) -> None:
        self.queue_turn(report_text("bed", "", {"ok": ok, "result": what}))

    # ---------- waking up and bedtime, off the turn ----------
    def _in_background(self, work: Callable[[], dict], then: Callable[[dict], None]) -> dict | None:
        """Run `work` in the background. Its answer if it came within QUICK_ANSWER_S; else None,
        and `then` gets the answer whenever it comes."""
        lock = threading.Lock()
        box: dict = {"r": None, "late": False}
        ready = threading.Event()

        def go():
            try:
                r = work()
            except Exception as e:  # never leave a robot half-handled without a word
                r = {"error": f"{type(e).__name__}: {e}"}
            with lock:
                box["r"] = r
                late = box["late"]
            ready.set()
            if late:
                then(r)

        self.run(go)
        ready.wait(QUICK_ANSWER_S)
        with lock:
            if box["r"] is not None:
                return box["r"]
            box["late"] = True
            return None

    def _wake_then(self, r: dict) -> None:
        if "error" in r:
            self.queue_turn(report_text("wake", "", {"ok": False, "result": r["error"]}))
        elif r.get("already"):
            self.queue_turn(report_text("wake", "", {"ok": True}))
        else:
            self._register(r.get("job"), "wake", "wake up")

    def _start_wake(self) -> dict | None:
        r = self._in_background(self.dummy.wake_up, self._wake_then)
        if r is not None and "error" not in r and not r.get("already"):
            self._register(r.get("job"), "wake", "wake up")
        return r

    def _bed_then(self, r: dict) -> None:
        if "error" in r:
            self._bedtime(False, r["error"])
        elif "done" in r:
            self._bedtime(True, r["done"])
        else:
            self._register(r.get("job"), "bed", "bedtime")

    # ---------- the tools ----------
    def schemas(self) -> list[dict]:
        """The robot tools for the model: Dummy's when he's set up, fifi's once she's online."""
        out = []
        if self.dummy is not None:
            out += [
                _schema("dummy", (
                    "Pass on to Dummy (the robot arm on the workbench) what Tudor wants him to do, as a "
                    "short command in Tudor's words: 'pick up the pliers', 'bring it to me', 'put it "
                    "down', 'up 3 cm', 'turn left', 'open', 'wave', 'start pose'. Only when Tudor asks "
                    "for it. A pick or a gesture takes a while: you'll be told when he's done."),
                    {"say": {"type": "string", "description": "The command for Dummy."}}, ["say"]),
                _schema("dummy_power", (
                    "Wake Dummy up (on=true: power, his app, Live on, start pose) or put him to bed "
                    "(on=false: park, go limp, power off). Only when Tudor asks."),
                    {"on": {"type": "boolean"}}, ["on"]),
                _schema("robot_status", (
                    "Is Dummy (or fifi) on, awake, busy, holding something? Call it every time you're "
                    "asked: earlier answers are out of date."),
                    {"robot": {"type": "string", "enum": ["dummy", "fifi"]}}, ["robot"]),
            ]
        if self.fifi.online:
            out.append(_schema("fifi", (
                "Pass on to fifi (the small desk robot) what Tudor wants: 'bring it to desk 2', "
                "'come to desk 1', 'go home'. Only when Tudor asks."),
                {"say": {"type": "string"}}, ["say"]))
        return out

    def tool_dummy(self, say: str) -> str:
        if self.mode() == "focus":
            return _json({"error": FOCUS_ERROR})
        if self.dummy is None:
            return _json({"error": "Dummy isn't set up."})
        say = str(say or "").strip()
        if not say:
            return _json({"error": "Say what Dummy should do, like 'pick up the pliers' or 'up 3 cm'."})
        if stop_target(say):  # never behind the wait below: straight out
            self.stop(["dummy"])
            return _json({"ok": True, "done": "stopped"})
        st = self.dummy.wait_idle()
        if why := self.dummy.can_drive(st):
            return _json({"error": why})
        if st.get("busy"):  # still on the last job: a new command would cut it off (mid-carry)
            return _json({"error": "Dummy is still busy with the last thing. Say \"Dummy, stop\" "
                                   "first if he should drop it."})
        r = self.dummy.say(say)
        if "error" in r:
            return _json({"error": r["error"]})
        if not r.get("ok"):
            return _json({"error": f"Dummy: {r.get('result')}"})
        if r.get("pending"):
            self._register(r.get("id"), "do", say)
            return _json({"ok": True, "dummy": f"on it: {r.get('result')}",
                          "note": "He's doing it now: don't say it's done, you'll be told when he finishes."})
        return _json({"ok": True, "done": r.get("result")})

    def tool_dummy_power(self, on=True) -> str:
        if isinstance(on, str):
            on = on.strip().lower() in ("true", "on", "1", "yes")
        if self.mode() == "focus":
            return _json({"error": FOCUS_ERROR})
        if self.dummy is None:
            return _json({"error": "Dummy isn't set up."})
        if on:
            r = self._start_wake()
            if r is None or (r.get("ok") and not r.get("already")):
                return _json({"ok": True, "waking": "Waking Dummy up: power, his app, then Live. It takes "
                                                    "about 20 s; you'll be told when he's up, so don't "
                                                    "say he's awake yet."})
            if r.get("already"):
                return _json({"ok": True, "already": "Dummy is already awake and Live is on."})
            return _json({"error": r["error"]})
        r = self._in_background(self.dummy.put_to_bed, self._bed_then)
        if r is None:
            return _json({"ok": True, "going": "Putting Dummy to bed. You'll be told when it's done."})
        if "error" in r:
            return _json({"error": r["error"]})
        if "done" in r:
            return _json({"ok": True, "done": r["done"]})
        self._register(r.get("job"), "bed", "bedtime")
        return _json({"ok": True, "going": "Dummy is parking, then going limp; then his power goes "
                                           "off. You'll be told when it's done."})

    def outlet_guard(self, outlet: str, on) -> str | None:
        """Why the power strip mustn't cut this outlet now, or None: Dummy's outlet (or all of them)
        off while he holds himself up would drop the arm."""
        if isinstance(on, str):  # "false" is a non-empty string: read it as power_strip does
            from power_strip import _TRUE
            on = on.strip().lower() in _TRUE
        if self.dummy is None or on or str(outlet).strip().lower() not in ("dummy", "all"):
            return None
        st = self.dummy.state()
        if st.get("limp"):
            return None
        if "error" in st:  # his app closed: he may still hold himself up, and nobody can tell
            return ("Dummy's app isn't running, so I can't tell whether he's limp: cutting his power "
                    "could drop the arm. Use dummy_power with on=false, or Tudor switches it himself.")
        return ("Dummy is awake and holding himself up: cutting his power would drop the arm. "
                "Use dummy_power with on=false: he parks and goes limp first.")

    def tool_robot_status(self, robot: str = "dummy") -> str:
        robot = str(robot or "dummy").strip().lower()
        if robot == "fifi":
            st = self.fifi.state()
            return _json({"fifi": st.get("error") or st})
        if self.dummy is None:
            return _json({"error": "Dummy isn't set up."})
        st = self.dummy.state()
        if "error" in st:
            return _json({"dummy": "his app isn't running (he's off or asleep)"})
        arm = {"up": "connected", "sim": "simulated (no arm)", "lost": "not connected"}
        return _json({"dummy": {"live": st.get("live"), "awake": st.get("awake"),
                                "busy": st.get("busy"), "holding": st.get("held"),
                                "arm": arm.get(st.get("arm"), st.get("arm")),
                                "takes_orders": bool(st.get("live")) and self.mode() == "banter"}})

    def tool_fifi(self, say: str) -> str:
        if self.mode() == "focus":
            return _json({"error": "Focus mode: Tudor talks to fifi himself."})
        r = self.fifi.say(str(say or ""))
        if "error" in r:
            return _json({"error": r["error"]})
        return _json({"ok": bool(r.get("ok")), "fifi": r.get("result")})
