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
        self.assertEqual(names, ["dummy", "dummy_power", "robot_status"])  # fifi once she's online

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


if __name__ == "__main__":
    unittest.main()
