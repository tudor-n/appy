"""What goes in and out of Fifi, through Appy (robots/fifi.py, robots/fifi_lines.py)."""
import json
import unittest

import tools
from robots import Robots
from robots.fifi import Fifi
from robots.fifi_lines import load_line, load_problem
from robots.link import RobotLink
from robots.router import Route
from tests.fake_fifi import FakeFifi
from tests.test_robots_link import free_port
from tests.test_robots_wiring import FakeDummy

NOT_NOTED = "Fifi is off or out of reach, so this is NOT noted. Tell Tudor."


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class FifiCase(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.robot = FakeFifi(self.clock)
        self.addCleanup(self.robot.close)
        self.fifi = Fifi(RobotLink("fifi", self.robot.url, monotonic=self.clock), sleep=self.clock.sleep)
        self.mode = "focus"

    def robots(self, dummy=None, fifi=None):
        return Robots(dummy, fifi or self.fifi, lambda: self.mode, lambda t: None, clock=self.clock,
                      run=lambda fn: fn())

    def names(self):
        return [t["name"] or t["kind"] for t in self.robot.things]


class LoadTests(FifiCase):
    def test_load_and_unload(self):
        self.fifi.load(["Cola"], [])
        got = self.fifi.load(["screwdriver"], ["cola", "hat"])
        self.assertEqual([t["name"] for t in got["carrying"]], ["screwdriver"])
        self.assertEqual((got["ok"], got["not_found"]), (False, ["hat"]))
        self.assertEqual(self.robot.sent("/appy/load")[-1], {"in": ["screwdriver"], "out": ["cola", "hat"]})

    def test_lost_answer_is_not_sent_twice(self):
        self.fifi.load(["Cola"], [])
        self.robot.lose_answer = True
        got = self.fifi.load(["Cola"], [])
        self.assertEqual(self.names(), ["Cola", "Cola"])
        self.assertTrue(got["ok"])
        self.assertEqual(len(got["carrying"]), 2)

    def test_lost_right_after_another_load(self):
        self.fifi.load(["Cola"], [])
        self.clock.now += 0.2
        self.robot.lose_request = True
        self.assertTrue(self.fifi.load(["chips"], [])["ok"])
        self.assertEqual(self.names(), ["Cola", "chips"])

    def test_lost_before_it_arrived_is_sent_once_more(self):
        self.robot.lose_request = True
        self.assertTrue(self.fifi.load(["Cola"], [])["ok"])
        self.assertEqual(self.names(), ["Cola"])
        self.assertEqual(len(self.robot.sent("/appy/load")), 2)

    def test_lost_answer_with_something_not_done(self):
        self.robot.lose_answer = True
        got = self.fifi.load(["Cola"], ["hat"])
        self.assertFalse(got["ok"])
        self.assertEqual(self.names(), ["Cola"])

    def test_her_own_screen_isnt_his_load(self):
        self.robot.put("Cola")  # Tudor, on her screen, as the request got lost
        self.robot.lose_request = True
        self.fifi.load(["Cola"], [])
        self.assertEqual(self.names(), ["Cola", "Cola"])

    def test_off(self):
        gone = Fifi(RobotLink("fifi", f"http://127.0.0.1:{free_port()}"))
        self.assertEqual(json.loads(self.robots(fifi=gone).tool_fifi_load(["Cola"], []))["error"], NOT_NOTED)

    def test_not_set_up(self):
        self.assertIn("isn't online yet", json.loads(self.robots(fifi=Fifi(None)).tool_fifi_load(["Cola"]))["error"])


class ToolTests(FifiCase):
    def setUp(self):
        super().setUp()
        self.r = self.robots()
        tools.set_robots(self.r)
        self.addCleanup(tools.set_robots, None)

    def test_the_model_can_call_it(self):
        out = json.loads(tools.run_tool("fifi_load", json.dumps({"put_in": ["Cola", "Tool"]})))
        self.assertEqual(out, {"ok": True, "carrying": ["Cola", "Tool"]})
        out = json.loads(tools.run_tool("fifi_load", json.dumps({"took_out": ["hat", "cola"]})))
        self.assertEqual(out, {"ok": False, "carrying": ["Tool"], "not_in_her": ["hat"]})

    def test_full(self):
        for i in range(8):
            self.robot.put(f"thing {i}")
        out = json.loads(tools.fifi_load(put_in=["water"]))
        self.assertEqual((out["ok"], out["no_room_for"]), (False, ["water"]))

    def test_one_name_as_plain_text(self):
        tools.fifi_load(put_in="Cola")  # a model may send a string for a list
        self.assertEqual(self.names(), ["Cola"])

    def test_empty_call_sends_nothing(self):
        for args in ({}, {"put_in": [], "took_out": []}, {"put_in": ["  ", None]}):
            self.assertIn("error", json.loads(tools.fifi_load(**args)))
        self.assertEqual(self.robot.requests, [])

    def test_schemas(self):
        names = [s["function"]["name"] for s in self.robots(FakeDummy()).schemas()]
        self.assertEqual(names, ["dummy", "dummy_power", "robot_status", "robot_chatty", "fifi_load"])
        self.assertEqual([s["function"]["name"] for s in self.r.schemas()], ["robot_status", "fifi_load"])


LINES = {
    "Fifi, I put my water in": (["water"], []),
    "I put my water and a screwdriver in Fifi": (["water", "screwdriver"], []),
    "Fifi, I put my water and a screwdriver in.": (["water", "screwdriver"], []),  # as the router passes it on
    "I took the cola out of Fifi": ([], ["cola"]),
    "Fifi, I took the cola out of": ([], ["cola"]),  # the same, by the router
    "Fifi, I've just put some chips in you": (["chips"], []),
    "Fifi, I took out the cola and put in a Fanta": (["Fanta"], ["cola"]),
    "I put a Cola, chips and the pliers in Fifi and took out my hat":
        (["Cola", "chips", "pliers"], ["hat"]),
    "I put a new battery in Fifi": None,
    "I put new wheels on Fifi": None,
    "I put the new firmware in Fifi": None,
    "I put my water in": None,  # doesn't name her
    "Fifi, did I put my water in?": None,
    "Fifi, I put my water in, right?": None,
    "Fifi, don't put the cola in": None,
    "Fifi, I didn't take the cola out": None,
    "Fifi, I'll put my water in later": None,
    "Fifi, I put it in": None,  # what?
    "Fifi, come here": None,
    "Fifi": None,
}


class FocusTests(FifiCase):
    def say(self, line, **kw):
        return self.robots().to_robot(Route("robot", robot="fifi", line=line), line, **kw)

    def test_lines(self):
        for text, want in LINES.items():
            with self.subTest(text):
                self.assertEqual(load_line(text), want)

    def test_a_load_is_silent(self):
        self.assertIsNone(self.say("Fifi, I put my water in"))
        self.assertEqual(self.names(), ["water"])

    def test_it_says_what_failed(self):
        self.assertEqual(self.say("Fifi, I took out the hat"), "The hat wasn't in Fifi.")
        self.assertEqual(self.say("Fifi, I took out the hat and the cola"), "The hat and the cola weren't in Fifi.")
        for i in range(8):
            self.robot.put(f"thing {i}")
        self.assertEqual(self.say("Fifi, I put my water in"), "Fifi is full, so the water isn't noted.")
        gone = self.robots(fifi=Fifi(RobotLink("fifi", f"http://127.0.0.1:{free_port()}")))
        line = "Fifi, I put my water in"
        self.assertEqual(gone.to_robot(Route("robot", robot="fifi", line=line), line),
                         "Fifi is off or out of reach, so that isn't noted.")

    def test_problem_after_a_lost_answer(self):
        self.assertEqual(load_problem({"ok": False, "carrying": []}),
                         "Fifi didn't note all of that, so have a look at her screen.")

    def test_a_stop_or_a_wait_doesnt_lose_a_load(self):  # a load moves nothing
        robots = self.robots()
        robots.stop(["fifi"], said_at=self.clock())
        line = "Fifi, I put my water in"
        robots.to_robot(Route("robot", robot="fifi", line=line), line, heard_at=self.clock() - 30)
        self.assertEqual(self.names(), ["water"])

    def test_an_order_isnt_sent(self):
        self.assertEqual(self.say("Fifi, come here"), "Fifi doesn't take orders by voice yet.")
        self.assertEqual(self.robot.sent("/appy/say"), [])

    def test_the_same_answer_not_again_at_once(self):
        robots, route = self.robots(), Route("robot", robot="fifi", line="Fifi, come here")
        robots.refusal_said(robots.to_robot(route, "Fifi, come here"))
        self.assertIsNone(robots.to_robot(route, "Fifi, come here"))

    def test_only_her_name_or_a_follow_up_is_nothing(self):
        self.assertIsNone(self.say("Fifi"))
        self.assertIsNone(self.robots().to_robot(
            Route("robot", robot="fifi", line="a bit more", follow_up=True), "a bit more"))
        self.assertEqual(self.robot.requests, [])


if __name__ == "__main__":
    unittest.main()
