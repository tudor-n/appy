"""Fifi's evening, from her display to the board and Appy's own lines: everything real but her."""
import json
import tempfile
import unittest
from pathlib import Path

import lab_hub
import tools
from robots import Robots
from robots.fifi_news import LINES, FifiNews
from tests import test_lab_hub
from tests.fake_fifi import FakeFifi


class EveningTests(unittest.TestCase):
    def setUp(self):
        self.now = 1_798_880_000.0
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.fifi = FakeFifi()
        self.addCleanup(self.fifi.close)
        self.robots = Robots.build(None, lambda: "banter", lambda t: None,
                                   env={"DUMMY_URL": "", "FIFI_URL": self.fifi.url},
                                   fifi_battery=Path(folder.name) / "b.json")
        self.robots.fifi_watch.battery._wall = lambda: self.now
        tools.set_robots(self.robots)
        self.addCleanup(tools.set_robots, None)
        self.hub = lab_hub.build({}, version="jv", tablet=test_lab_hub.FakeTablet(), robots=self.robots,
                                 parse=test_lab_hub.BuildTests.parse)
        self.queued, self.place = [], "workbench"
        self.news = FifiNews(lambda source, text: self.queued.append(text), lambda: "banter", lambda: True,
                             lambda: self.place, self.robots.fifi_watch.battery,
                             clock=lambda: self.now, wall=lambda: self.now)

    def minutes(self, n):
        for _ in range(int(n * 4)):
            self.now += 15
            self.robots.fifi_watch.poll()
            self.news.tick()

    def card(self):
        self.hub.refresh(force=True)
        return self.hub.snapshot()["cards"]["fifi"]

    def test_an_evening(self):
        self.minutes(3)
        tools.run_tool("fifi_load", json.dumps({"put_in": ["Cola", "Tool"]}))
        self.minutes(0.25)
        self.assertEqual((self.card()["doing"], self.card()["carrying"]), ("standing", ["Cola", "Tool"]))

        self.fifi.moving, self.fifi.battery = True, 24
        self.minutes(1)
        self.assertEqual((self.card()["doing"], self.queued), ("driving", []))
        self.fifi.moving = False
        self.minutes(1)
        self.assertEqual(self.queued, [LINES["low"].format(pct=24)])
        self.assertEqual(self.news.recheck(), self.queued[0])
        self.news.result(True)

        self.minutes(3)
        self.fifi.battery = 60  # on the charger
        self.minutes(1)
        self.assertEqual((self.card()["charging"], self.card()["battery_pct"]), (True, None))
        self.fifi.battery = 52  # unplugged
        self.minutes(1)
        self.assertEqual((self.card()["charging"], self.card()["battery_pct"]), (False, 52))

        self.fifi.battery = 12
        self.minutes(0.25)
        self.assertEqual(len(self.queued), 2)  # she was above 40 in between
        self.news.result(True)
        answers = dict(self.fifi.answers)
        self.fifi.answers["/appy/state"] = (500, {})  # switched off
        self.minutes(2)
        self.assertFalse(self.card()["up"])
        self.place = "desk"
        self.minutes(2)
        self.assertEqual(self.queued[2:], [LINES["was_low"].format(pct=12)])
        self.news.result(True)
        self.fifi.answers = answers
        self.minutes(1)
        self.assertTrue(self.card()["up"])
        self.assertEqual(len(self.queued), 3)


if __name__ == "__main__":
    unittest.main()
