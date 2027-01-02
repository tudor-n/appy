"""How Fifi is, for the board and the model (robots/fifi_watch.py, Robots.tool_robot_status)."""
import json
import time
import unittest
from datetime import datetime
from types import SimpleNamespace

import lab_hub
from robots import Robots
from robots.fifi import OFFLINE, Fifi
from robots.fifi_battery import Battery
from robots.fifi_watch import FifiWatch, when
from tests import test_lab_hub
from tests.test_fifi_load import FifiCase

NOON = datetime(2027, 1, 2, 12, 0).timestamp()
OFF = {"up": False, "doing": None, "battery_pct": None, "charging": False, "docked": None,
       "carrying": None, "last_said": None}


def no_answer(path, body):
    raise ConnectionError("off")


NO_SIGN = "unknown, so say neither yes nor no: she can't feel a charger. It shows once her % has climbed"


class WatchCase(FifiCase):
    def setUp(self):
        super().setUp()
        self.wall = NOON
        self.battery = Battery(None, wall=lambda: self.wall)
        self.watch = FifiWatch(self.fifi, self.battery)
        self.r = self.robots()
        self.r.fifi_watch = self.watch

    def poll(self, times=1, every=15.0):
        for _ in range(times):
            self.wall += every
            self.watch.poll()

    def off(self, off=True):
        self.robot.answers["/appy/state"] = no_answer if off else (lambda path, body: self.robot._state())

    def charge(self, to=60):
        self.robot.battery = 50
        self.poll(10)
        self.robot.battery = to
        self.poll()

    def status(self):
        return json.loads(self.r.tool_robot_status("fifi"))["fifi"]


class CardTests(WatchCase):
    def test_card(self):
        self.robot.put("Cola")
        self.robot.put("Tool")
        self.poll()
        self.assertEqual(self.watch.card(), {
            "up": True, "doing": "standing", "battery_pct": 82, "charging": False, "docked": None,
            "carrying": ["Cola", "Tool"], "last_said": None})

    def test_driving(self):
        self.robot.moving = True
        self.poll()
        self.assertEqual(self.watch.card()["doing"], "driving")

    def test_the_percent_isnt_shown_while_charging(self):
        self.charge()
        card = self.watch.card()
        self.assertEqual((card["charging"], card["battery_pct"], card["doing"]), (True, None, "standing"))

    def test_without_her_body(self):
        self.robot.arm = "lost"
        self.poll()
        card = self.watch.card()
        self.assertEqual((card["up"], card["doing"], card["battery_pct"]), (True, None, None))

    def test_without_her_body_she_isnt_charging(self):
        self.charge()
        self.robot.arm = "lost"
        self.poll()
        self.assertFalse(self.watch.card()["charging"])
        self.assertEqual(self.status()["battery"], "not known right now")

    def test_one_miss_isnt_off(self):
        self.robot.put("Cola")
        self.poll()
        before = self.watch.card()
        self.off()
        self.poll()
        self.assertEqual(self.watch.card(), before)
        self.poll()
        self.assertEqual(self.watch.card(), OFF)
        self.off(False)
        self.poll()
        self.assertEqual(self.watch.card(), before)

    def test_nothing_known_yet_is_no_card(self):
        self.assertRaises(RuntimeError, self.watch.card)
        self.off()
        self.poll()
        self.assertRaises(RuntimeError, self.watch.card)
        self.poll()
        self.assertEqual(self.watch.card(), OFF)

    def test_an_odd_state_doesnt_break_it(self):
        self.robot.answers["/appy/state"] = lambda path, body: {"carrying": "x", "arm": 3, "battery_pct": "y"}
        self.poll()
        self.assertEqual(self.watch.card()["carrying"], [])
        self.robot.answers["/appy/state"] = lambda path, body: ["not", "a", "state"]
        self.poll(2)
        self.assertEqual(self.watch.card(), OFF)

    def test_the_thread_asks_at_once_and_stops(self):
        watch = FifiWatch(self.fifi, self.battery, every_s=60)
        watch.start()
        self.addCleanup(watch.stop)
        for _ in range(100):
            if watch.up is not None:
                break
            time.sleep(0.02)
        self.assertTrue(watch.up)


class StatusTests(WatchCase):
    def test_it_is_asked_now(self):
        self.poll()
        self.robot.put("Cola")
        asked = len(self.robot.sent("/appy/state"))
        self.assertEqual(self.status(), {"on": True, "doing": "standing", "carrying": ["Cola"], "battery": "82 %"})
        self.assertEqual(len(self.robot.sent("/appy/state")), asked + 1)

    def test_battery_words(self):
        self.robot.battery = 0
        self.assertEqual(self.status()["battery"], "0 %, too empty to drive")
        self.robot.battery = None
        self.assertEqual(self.status()["battery"], "not known right now")

    def test_charging(self):
        self.charge()
        self.assertEqual(self.status()["battery"], "she's charging (how full she is can't be read until she's unplugged)")

    def test_charged_while_off(self):
        self.robot.battery = 20
        self.poll()
        self.off()
        self.poll(2)
        self.off(False)
        self.robot.battery = 85
        self.wall += 7200
        self.assertEqual(self.status()["battery"], "85 %, she has been charged")

    def test_her_body_isnt_answering(self):
        self.robot.arm = "lost"
        got = self.status()
        self.assertEqual(got["note"], "Her display answers, but her body doesn't: she can't move.")
        self.assertNotIn("doing", got)

    def test_off(self):
        self.robot.battery = 18
        self.wall = datetime(2027, 1, 1, 22, 40).timestamp() - 15
        self.poll()
        self.off()
        self.wall = NOON
        self.assertEqual(self.status(), {"on": False, "note": "She's off or out of reach.",
                                         "battery_last_seen": "18 %, yesterday 22:40"})

    def test_off_after_charging(self):
        self.charge()
        self.off()
        self.assertTrue(self.status()["battery_last_seen"].startswith("on the charger, today 12:"))

    def test_off_and_never_seen(self):
        self.off()
        self.assertEqual(self.status(), {"on": False, "note": "She's off or out of reach."})

    def test_not_set_up(self):
        r = self.robots(fifi=Fifi(None))
        self.assertIsNone(r.fifi_watch)
        self.assertEqual(json.loads(r.tool_robot_status("fifi")), {"fifi": OFFLINE})

    def test_when(self):
        for at, want in ((datetime(2027, 1, 2, 9, 5), "today 09:05"), (datetime(2027, 1, 1, 22, 40), "yesterday 22:40"),
                         (datetime(2026, 12, 31, 22, 40), "31 Dec 22:40")):
            self.assertEqual(when(at.timestamp(), NOON), want)


class NoteTests(WatchCase):
    """What a turn about her gets along: live 2 Jan, he answered "75 percent" three times from his
    first look and "she isn't on the charger", while she was charging."""

    def note(self, text, source="voice"):
        return self.r.fifi_note(text, source)

    def test_the_live_case(self):
        self.robot.battery = 75
        self.poll(10)
        self.assertIn('"battery":"75 %"', self.note("how's fifi's battery?"))
        self.assertIn(NO_SIGN, self.note("is she charging?"))
        self.robot.battery = 96
        self.poll()
        self.clock.now += 110
        for text in ("check again", "is she charging?", "and now?"):
            self.assertIn("Is she charging: yes.", self.note(text), text)

    def test_it_asks_her_nothing(self):
        self.poll()
        asked = len(self.robot.requests)
        self.assertTrue(self.note("how's Fifi?"))
        self.assertEqual(len(self.robot.requests), asked)

    def test_only_about_her(self):
        self.poll()
        self.assertEqual(self.note("is she charging?"), "")  # who? Nobody talked about Fifi
        self.note("how's Fifi?")
        self.assertEqual(self.note("play some Sabbath"), "")
        self.assertEqual(self.note("how's Fifi?", "printer"), "")  # not a turn of his
        self.clock.now += 200
        self.assertEqual(self.note("check again"), "")

    def test_after_a_look_or_a_load(self):  # the model's own call starts the talk about her too
        self.poll()
        self.r.tool_fifi_load(["Cola"])
        self.assertIn("Cola", self.note("what is she carrying?"))

    def test_not_known_or_not_set_up(self):
        self.assertEqual(self.note("how's Fifi?"), "")
        self.r.fifi_watch = None
        self.assertEqual(self.note("how's Fifi?"), "")

    def test_off(self):
        self.poll()
        self.off()
        self.poll(2)
        self.assertIn('"on":false', self.note("how's Fifi?"))

    def test_nearly_full_it_cant_be_told(self):
        self.robot.battery = 95
        self.poll(10)
        self.assertIn("can't be told when she's this full", self.note("is Fifi charging?"))


class StandbyTests(WatchCase):
    """The lite Appy's watch: it asks only while the board is his."""

    def setUp(self):
        super().setUp()
        self.his = False
        self.watch = FifiWatch(self.fifi, self.battery, active=lambda: self.his)

    def test_on_standby_she_isnt_asked(self):
        self.poll(3)
        self.assertEqual(self.robot.requests, [])
        self.his = True
        self.poll()
        self.assertEqual(self.watch.card()["battery_pct"], 82)

    def test_what_was_before_standby_isnt_now(self):
        self.his = True
        self.poll()
        self.his = False
        self.poll()
        self.assertRaises(RuntimeError, self.watch.card)
        self.his = True
        self.assertRaises(RuntimeError, self.watch.card)
        self.off()
        self.poll(2)
        self.assertEqual(self.watch.card(), OFF)

    def test_a_rise_over_a_standby_isnt_charging_now(self):
        self.his = True
        self.robot.battery = 30
        self.poll(10)
        self.his = False
        self.poll()
        self.his, self.robot.battery = True, 70
        self.wall += 7200
        self.poll()
        self.assertFalse(self.battery.charging)

    def test_charging_comes_along_from_the_other_appy(self):
        self.his, self.robot.battery = True, 95
        self.battery.carry_on_charging()
        self.poll()
        self.assertTrue(self.watch.card()["charging"])
        self.robot.battery = 90
        self.poll()
        self.assertEqual(self.watch.card()["battery_pct"], 90)

    def test_charging_that_came_along_too_long_ago(self):
        self.battery.carry_on_charging()
        self.his = True
        self.poll(every=7200)
        self.assertFalse(self.battery.charging)


class WiringTests(WatchCase):
    def test_a_stop_goes_to_her(self):
        for targets in (["fifi"], ["all"]):
            self.r.stop(targets)
        self.assertEqual(len(self.robot.sent("/appy/stop")), 2)

    def test_build(self):
        r = Robots.build(None, lambda: "banter", lambda t: None,
                         env={"DUMMY_URL": "", "FIFI_URL": self.robot.url}, fifi_battery=None)
        self.assertIsInstance(r.fifi_watch, FifiWatch)
        r.start()
        self.addCleanup(r.close)
        for _ in range(100):
            if r.fifi_watch.up:
                break
            time.sleep(0.02)
        self.assertTrue(r.fifi_watch.up)

    def hub(self, robots):
        h = lab_hub.build({}, version="jv", tablet=test_lab_hub.FakeTablet(), robots=robots,
                          parse=test_lab_hub.BuildTests.parse)
        h.refresh(force=True)
        return h.snapshot()["cards"]

    def test_the_board_gets_her_card_and_she_isnt_asked_again(self):
        self.poll()
        asked = len(self.robot.requests)
        self.assertEqual(self.hub(self.r)["fifi"], self.watch.card())
        self.assertEqual(len(self.robot.requests), asked)

    def test_no_card_when_she_isnt_set_up(self):
        for robots in (None, self.robots(fifi=Fifi(None)), SimpleNamespace(dummy=None)):
            self.assertNotIn("fifi", self.hub(robots))

    def test_no_card_before_her_first_answer(self):
        self.assertIsNone(self.hub(self.r).get("fifi"))


if __name__ == "__main__":
    unittest.main()
