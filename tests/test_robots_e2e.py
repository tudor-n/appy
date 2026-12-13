"""End to end: Appy's robots package against Dummy's real server.py, simulated (no arm, no camera,
voice off), in a copy of the Dummy checkout. Skipped unless DUMMY_REPO points at a RobotArmControl
checkout with the /appy API (and DUMMY_PYTHON, default <repo>/.venv/bin/python, can run it).

    DUMMY_REPO=~/dev/RobotArmControl-appy .venv/bin/python -m unittest tests.test_robots_e2e
"""
import json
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

    def test_2_bedtime_parks_goes_limp_then_power_off(self):
        until(lambda: not self.dummy.state().get("busy"), 30)
        out = json.loads(self.robots.tool_dummy_power(False))
        self.assertIn("going", out, out)
        self.assertTrue(self.turn_with("Dummy is in bed", 60), self.turns)
        self.assertEqual(self.strip.switched, [("dummy", False)])
        self.assertIn("his power is off", self.turns[-1])


if __name__ == "__main__":
    unittest.main()
