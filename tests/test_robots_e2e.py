"""End to end: Appy's robots package against Dummy's real server.py, simulated (no arm, no camera,
voice off), in a copy of the Dummy checkout. Skipped unless DUMMY_REPO points at a RobotArmControl
checkout with the /appy API (and DUMMY_PYTHON, default <repo>/.venv/bin/python, can run it).

    DUMMY_REPO=~/dev/RobotArmControl-appy .venv/bin/python -m unittest tests.test_robots_e2e
"""
import json
import random
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.request

from robots import Robots
from robots.dummy import Dummy
from robots.fifi import Fifi
from robots.link import RobotLink

REPO = os.path.expanduser(os.getenv("DUMMY_REPO", ""))
SKIP = not (REPO and os.path.exists(os.path.join(REPO, "appy_link.py")))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Strip:
    def __init__(self):
        self.switched = []

    def switch(self, outlet, on):
        self.switched.append((outlet, on))
        return json.dumps({"outlets": {outlet: on}})


def until(what, secs=30.0, step=0.1):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if r := what():
            return r
        time.sleep(step)
    return None


@unittest.skipIf(SKIP, "DUMMY_REPO isn't a RobotArmControl checkout with appy_link.py")
class DummyEndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="dummy-e2e-")
        app = os.path.join(cls.tmp, "app")
        shutil.copytree(REPO, app, symlinks=True, ignore=shutil.ignore_patterns(
            ".git", ".venv", "weights", "*.pt", "design_handoff*", "target", "node_modules", "*.log", "dist"))
        python = os.path.expanduser(os.getenv("DUMMY_PYTHON", os.path.join(REPO, ".venv/bin/python")))
        cls.port = free_port()
        cls.url = f"http://127.0.0.1:{cls.port}"
        cls.log = open(os.path.join(cls.tmp, "server.log"), "w")
        cls.proc = subprocess.Popen([python, "server.py", "--sim", "--no-camera", "--http", str(cls.port)],
                                    cwd=app, stdout=cls.log, stderr=subprocess.STDOUT)
        if not until(lambda: "error" not in RobotLink("Dummy", cls.url).state(), 60, 0.3):
            cls.tearDownClass()
            raise RuntimeError("Dummy's server didn't come up")
        # the page: the DUMMY app's window, with its STOP button (the long-poll transport)
        cls.page_on = threading.Event()
        cls.page_on.set()
        threading.Thread(target=cls._page, daemon=True).start()
        until(lambda: RobotLink("Dummy", cls.url).state().get("page_open"), 10)

    @classmethod
    def _page(cls):
        while True:
            if cls.page_on.is_set():
                try:
                    urllib.request.urlopen(f"{cls.url}/poll?id=e2e-page", timeout=8).read()
                except OSError:
                    pass
            else:
                time.sleep(0.2)

    @classmethod
    def page_send(cls, msg: dict):
        req = urllib.request.Request(f"{cls.url}/send?id=e2e-page", data=json.dumps(msg).encode(), method="POST")
        urllib.request.urlopen(req, timeout=5).read()

    @classmethod
    def tearDownClass(cls):
        if cls.proc.poll() is None:
            cls.proc.terminate()
            try:
                cls.proc.wait(10)
            except subprocess.TimeoutExpired:
                cls.proc.kill()
        cls.log.close()
        if os.getenv("DUMMY_E2E_KEEP"):  # to read Dummy's server.log after a failure
            print(f"\nDummy's log: {cls.tmp}/server.log")
        else:
            shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.mode = "banter"
        self.turns: list[str] = []
        self.strip = Strip()
        self.dummy = Dummy(RobotLink("Dummy", self.url), self.strip, launch=lambda: None,
                           close=self._close, arm_present=lambda: True)
        self.robots = Robots(self.dummy, Fifi(None), lambda: self.mode, self.turns.append)
        self.robots.start()
        self.addCleanup(self.robots.close)
        with open(os.devnull, "w") as quiet:
            self.quiet = quiet

    def _close(self):
        self.proc.terminate()

    def turn_with(self, words: str, secs=40.0) -> str | None:
        return until(lambda: next((t for t in self.turns if words in t), None), secs)

    def test_1_wake_drive_stop_live_gate_focus(self):
        # wake up: the app is open, so just Live on, the start pose and the stretch
        out = json.loads(self.robots.tool_dummy_power(True))
        self.assertIn("waking", out, out)
        self.assertTrue(self.turn_with("Dummy is awake"), self.turns)
        st = self.dummy.state()
        self.assertTrue(st["live"] and st["awake"], st)
        self.assertEqual(self.strip.switched, [])  # the server was up: no power steps
        self.assertIn("already", json.loads(self.robots.tool_dummy_power(True)))

        # Appy's own words: where Tudor is, and a dig with a command in it, which is never an order
        self.assertEqual(self.dummy.link.presence({"place": "workbench", "first_today": True,
                                                   "away_s": 60.0, "t": time.time()}), {"ok": True})
        self.assertIn("error", self.dummy.link.presence({"place": "bench"}))
        r = self.dummy.link.say("Dummy, up 2 cm, you puppy", intent="appy_tease")
        self.assertIsNone(r.get("id"), r)  # a newer Dummy hears the dig ("noted"), but no job, no move
        self.assertFalse(self.dummy.state().get("moving"))
        r = self.dummy.link.say("Dummy, up 2 cm", intent="appy_own")
        self.assertFalse(r.get("ok"), r)  # Appy's own orders are gestures only

        # a step: on it now, done once the arm got there; the next request waits for it
        out = json.loads(self.robots.tool_dummy("up 2 cm"))
        self.assertIn("moved up 20 mm", out.get("dummy", ""), out)

        # a gesture: on it now, reported when it's over
        out = json.loads(self.robots.tool_dummy("wave"))
        self.assertTrue(out.get("ok") and "note" in out, out)
        self.assertTrue(self.turn_with("finished what Tudor asked (wave)"), self.turns)
        self.assertTrue(self.turn_with("finished what Tudor asked (up 2 cm): moved up 20 mm"), self.turns)

        # a stop never waits: straight from the router to the robot
        self.robots.tool_dummy("start pose")  # room to dance (not right after "up 2 cm")
        out = json.loads(self.robots.tool_dummy("dance"))
        self.assertTrue(out.get("ok") and "note" in out, out)
        route = self.robots.route("Dummy, stop!", "voice")
        self.assertEqual(route.action, "drop")
        self.assertTrue(until(lambda: not self.dummy.state().get("busy"), 5), "still dancing after STOP")
        self.assertTrue(self.turn_with("couldn't finish what Tudor asked (dance)"), self.turns)

        # Tudor switches Live off by hand: Appy is locked out
        self.page_send({"type": "live", "on": False})
        self.assertEqual(json.loads(self.robots.tool_dummy("up")),
                         {"error": "Live is off on Dummy, so he isn't taking orders from me"})
        self.assertEqual(self.dummy.link.say("up")["result"], "refused: Live is off")
        st = json.loads(self.robots.tool_robot_status("dummy"))["dummy"]
        self.assertFalse(st["takes_orders"])

        # focus: the tools are off, and "Dummy, ..." goes to Dummy's own matcher with his name
        self.mode = "focus"
        self.assertIn("Focus mode", json.loads(self.robots.tool_dummy("up"))["error"])
        self.assertTrue(until(lambda: self.dummy.state().get("appy_mode") == "focus", 8))
        self.mode = "banter"

        # waking him again turns Live back on (Tudor asking is the ask)
        self.robots.tool_dummy_power(True)
        self.assertTrue(until(lambda: self.dummy.state().get("live"), 30))

    def test_1b_live_off_holds_lines_and_debug_with_max_chatty(self):
        # 14 Dec: Live off by hand is silent and holds Appy's lines; Dummy's page "No limits"
        # (debug) with Appy's chatty max gives back-to-back reactions, each one answered
        self.robots.tool_dummy_power(True)
        self.assertTrue(until(lambda: self.dummy.state().get("live") and not self.dummy.state().get("busy"), 40))
        self.assertTrue(until(lambda: self.dummy.link.live is True, 10))  # read on contact
        self.addCleanup(lambda: (self.page_send({"type": "debug", "timing": False}),
                                 self.robots.tool_dummy_power(True),
                                 until(lambda: self.dummy.state().get("live")
                                       and not self.dummy.state().get("busy"), 40)))
        sent, say = [], self.dummy.link.say
        self.dummy.link.say = lambda text, *a, **k: (sent.append((text, k.get("intent"))), say(text, *a, **k))[1]
        self.page_send({"type": "live", "on": False})
        self.assertTrue(until(lambda: self.dummy.link.live is False, 10), "no live event")
        self.robots.turn_started("how's dummy", "voice")
        self.robots.turn_done("Dummy? Still an overeager puppy, sir.")
        time.sleep(1.5)
        self.assertFalse([t for t in self.turns if "lost the link" in t], self.turns)  # by hand: silent
        self.assertEqual(sent, [])  # the dig waited: Live is off
        self.robots.tool_dummy_power(True)
        self.assertTrue(until(lambda: self.dummy.link.live is True, 30))
        if "debug" not in self.dummy.state():
            self.skipTest("this Dummy has no debug switch (feat/life-debug)")
        self.page_send({"type": "debug", "timing": True, "hand_check": False})
        self.assertTrue(until(lambda: self.dummy.state().get("debug") is True, 5))
        st = json.loads(self.robots.tool_robot_status("dummy"))["dummy"]
        self.assertEqual((st.get("debug"), st.get("hand_check")), (True, False), st)
        self.assertIn("max", self.robots.tool_robot_chatty("max"))
        until(lambda: not self.dummy.state().get("busy"), 20)
        before = len([t for t in self.turns if t.startswith("[robot] Dummy just")])
        for line in ("Dummy? Still an overeager puppy, sir.", "Dummy, you clumsy toaster, sir."):
            self.robots.turn_started("how's dummy", "voice")
            self.robots.turn_done(line)
            self.assertTrue(until(lambda: len([t for t in self.turns if t.startswith("[robot] Dummy just")])
                                  > before, 25), self.turns)
            before += 1
            until(lambda: not self.dummy.state().get("moving"), 20)
        answers = [t for t in self.turns if t.startswith("[robot] Dummy just")]
        self.assertFalse([t for t in answers if "didn't come off" in t], answers)  # ran to the end
        self.page_send({"type": "debug", "timing": False})
        self.assertTrue(until(lambda: self.dummy.state().get("debug") is False
                              and self.dummy.state().get("hand_check") is True, 5))
        self.robots.tool_robot_chatty("off")

    def test_1c_a_rally_goes_back_and_forth_until_he_ends_it(self):
        # Tudor, 14 Dec: Appy and Dummy keep going at it (reply_to, round, ended)
        self.robots.tool_dummy_power(True)
        self.assertTrue(until(lambda: self.dummy.state().get("live") and not self.dummy.state().get("busy"), 40))
        if "debug" not in self.dummy.state():
            self.skipTest("this Dummy has no debug switch (feat/life-debug)")
        self.page_send({"type": "debug", "timing": True, "hand_check": False})
        self.addCleanup(lambda: self.page_send({"type": "debug", "timing": False}))
        self.assertTrue(until(lambda: self.dummy.state().get("debug") is True, 5))
        self.robots.tool_robot_chatty("max")
        always = random.Random(1)
        self.robots.rng = type("R", (), {"random": lambda _: 0.0, "choice": lambda _, seq: always.choice(seq)})()
        sent, say = [], self.dummy.link.say
        self.dummy.link.say = lambda text, *a, **k: (sent.append(k.get("reply_to")), say(text, *a, **k))[1]
        self.robots.turn_started("how's dummy", "voice")
        self.robots.turn_done("Dummy? Still an overeager puppy, sir.")
        rally = lambda: [t for t in self.turns if "going at it" in t or "done with it" in t]
        if not until(lambda: rally() or [t for t in self.turns if t.startswith("[robot] Dummy just")], 25):
            self.fail(f"no answer from him: {self.turns}")
        if not rally():
            self.skipTest("this Dummy has no rallies (feat/life-rally): his report has no round")
        answered = 0
        while answered < 8:
            turn = until(lambda: next((t for t in rally()[answered:]), None), 30)
            self.assertTrue(turn, self.turns)
            answered += 1
            until(lambda: not self.dummy.state().get("moving"), 20)
            self.robots.turn_started(turn, "robot")
            self.robots.turn_done("Dummy, you clumsy toaster, sir." if answered % 2 else "Not bad, Dummy. I'll give him that.")
            if "done with it" in turn:
                break
        self.assertIn("done with it", rally()[-1], self.turns)  # he ended it (6 rounds at most)
        self.assertGreaterEqual(answered, 2, self.turns)
        self.assertEqual(sent[0], None)  # the dig that started it is a fresh line
        self.assertTrue(all(isinstance(x, int) for x in sent[1:-1]), sent)  # each answer names his report
        self.assertIsNone(sent[-1])  # the last word is a fresh line
        self.robots.tool_robot_chatty("off")

    def test_2_bedtime_parks_goes_limp_then_power_off(self):
        until(lambda: not self.dummy.state().get("busy"), 30)
        out = json.loads(self.robots.tool_dummy_power(False))
        self.assertIn("going", out, out)
        self.assertTrue(self.turn_with("Dummy is in bed", 60), self.turns)
        self.assertEqual(self.strip.switched, [("dummy", False)])
        self.assertIn("his power is off", self.turns[-1])


if __name__ == "__main__":
    unittest.main()
