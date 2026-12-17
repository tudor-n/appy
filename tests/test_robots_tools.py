import json
import unittest

import tools
from robots import Robots
from robots.fifi import Fifi
from tests.test_robots_wiring import FakeDummy


class FakeStrip:
    def __init__(self):
        self.switched = []

    def switch(self, outlet, on):
        self.switched.append((outlet, on))
        return json.dumps({"outlets": {outlet: on}})


class RobotToolsTests(unittest.TestCase):
    def setUp(self):
        self.dummy = FakeDummy()
        self.robots = Robots(self.dummy, Fifi(None), tools.current_mode, lambda t: None,
                             run=lambda fn: fn())
        tools.set_robots(self.robots)
        self.addCleanup(tools.set_robots, None)
        tools.reset_mode()
        self.addCleanup(tools.reset_mode)

    def forced(self, text):
        return tools.forced_call(text, frozenset())

    def test_forced_wake_and_sleep(self):
        for text in ["wake up dummy", "Dummy, wake up", "turn on dummy please"]:
            f = self.forced(text)
            self.assertEqual((f.name, f.fallback_args, f.pinned), ("dummy_power", {"on": True}, ("on",)), text)
        f = self.forced("put dummy to sleep")
        self.assertEqual((f.name, f.fallback_args), ("dummy_power", {"on": False}))

    def test_forced_tell_dummy_is_pinned(self):
        f = self.forced("tell dummy to pick up the pliers")
        self.assertEqual((f.name, f.fallback_args), ("dummy", {"say": "pick up the pliers"}))
        self.assertTrue(f.pins({"say": "retrieve the pliers"}))

    def test_not_forced_in_focus_or_without_dummy(self):
        tools.set_mode("focus")
        self.assertIsNone(self.forced("wake up dummy"))
        tools.reset_mode()
        tools.set_robots(Robots(None, Fifi(None), tools.current_mode, lambda t: None))
        self.assertIsNone(self.forced("wake up dummy"))

    def test_other_forced_calls_still_win_first(self):
        f = self.forced("lock in, tell dummy to wave")
        self.assertEqual(f.name, "dummy")  # the rest after a mode switch is what's forced (as for music)

    def test_tools_run(self):
        out = json.loads(tools.run_tool("dummy", json.dumps({"say": "wave"})))
        self.assertTrue(out["ok"])
        self.assertIn("robot_status", tools.TOOL_MAP)
        self.assertIn("robot_status", tools.STALE_TOOLS)

    def test_schemas(self):
        names = [s["function"]["name"] for s in self.robots.schemas()]
        self.assertEqual(names, ["dummy", "dummy_power", "robot_status", "robot_chatty"])  # fifi once she's online

    def test_dummy_power_takes_tudors_word_that_hes_parked(self):
        power = next(s["function"] for s in self.robots.schemas() if s["function"]["name"] == "dummy_power")
        self.assertEqual(power["parameters"]["properties"]["tudor_says_parked"]["type"], "boolean")
        self.assertEqual(power["parameters"]["required"], ["on"])
        self.robots.turn_started("he's parked, cut his power", "voice")
        tools.run_tool("dummy_power", json.dumps({"on": False, "tudor_says_parked": True}))
        self.assertTrue(self.dummy.bed_word)

    def test_strip_guard_keeps_an_awake_arm_powered(self):
        strip = FakeStrip()
        tools.set_power_strip(strip)
        self.addCleanup(tools.set_power_strip, None)
        out = json.loads(tools.power_strip_switch("dummy", False))
        self.assertIn("drop the arm", out["error"])
        self.assertIn("drop the arm", json.loads(tools.power_strip_switch("all", False))["error"])
        self.assertEqual(strip.switched, [])
        tools.power_strip_switch("lamp", False)
        tools.power_strip_switch("dummy", True)
        self.dummy.st = {**self.dummy.st, "limp": True}
        tools.power_strip_switch("dummy", False)
        self.assertEqual(strip.switched, [("lamp", False), ("dummy", True), ("dummy", False)])

    def test_looking_at_dummy_is_his_status_not_a_screenshot(self):
        # QA 12 Dec (real Gemma): "look at Dummy" / "take a look at the arm" took a screenshot 6 of 6
        for text in ["look at Dummy", "take a look at the arm"]:
            f = self.forced(text)
            self.assertEqual((f.name, f.fallback_args), ("robot_status", {"robot": "dummy"}), text)

        class Looker:
            calls = []

            def look(self, at):
                self.calls.append(at)
                return "{}"
        tools.set_look(Looker())
        self.addCleanup(tools.set_look, None)
        tools.new_turn("look at Dummy")
        out = json.loads(tools.run_tool("look", "{}"))
        self.assertIn("robot_status", out["error"])
        self.assertEqual(Looker.calls, [])

    def test_dummys_app_is_closed_by_bedtime_not_apps(self):
        # QA 12 Dec (real Gemma): "Dummy's app froze, restart it" closed it with apps 2 of 3, then
        # said "it's back up and running"
        class Apps:
            ran = []
            watching = True

            def run(self, action, name):
                self.ran.append((action, name))
                return json.dumps({"closing": name})

            def is_open(self, name, strong=False):
                return True
        tools.set_apps(Apps())
        self.addCleanup(tools.set_apps, None)
        for name in ("dummy", "Dummy's app", "the robot arm", "arm"):
            out = json.loads(tools.run_tool("apps", json.dumps({"action": "close", "name": name})))
            self.assertIn("dummy_power", out["error"], name)
            self.assertIn("don't say it's back up", out["error"], name)
            self.assertTrue(out["error"].startswith("Nothing was closed"), name)  # live: "I've closed the window"
        self.assertEqual(Apps.ran, [])
        f = self.forced("close dummy")
        self.assertNotEqual(f and f.name, "apps")
        tools.run_tool("apps", json.dumps({"action": "close", "name": "firefox"}))
        tools.run_tool("apps", json.dumps({"action": "open", "name": "dummy"}))  # his window: fine
        self.assertEqual(Apps.ran, [("close", "firefox"), ("open", "dummy")])
        tools.set_robots(Robots(None, Fifi(None), tools.current_mode, lambda t: None))  # no robots
        tools.run_tool("apps", json.dumps({"action": "close", "name": "dummy"}))
        self.assertEqual(Apps.ran[-1], ("close", "dummy"))


if __name__ == "__main__":
    unittest.main()
