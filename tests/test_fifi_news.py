"""When Appy says something about Fifi's battery by himself (robots/fifi_news.py)."""
import unittest

import main
from robots.fifi_battery import Battery
from robots.fifi_news import LINES, FifiNews


class NewsTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.queued = []
        self.mode, self.here, self.place = "banter", True, "workbench"
        self.battery = Battery(None, wall=lambda: self.now)
        self.news = FifiNews(lambda source, text: self.queued.append((source, text)), lambda: self.mode,
                             lambda: self.here, lambda: self.place, self.battery,
                             clock=lambda: self.now, wall=lambda: self.now)
        self.wait(10)

    def wait(self, seconds):
        for _ in range(int(seconds)):
            self.now += 1
            self.news.tick()

    def pct(self, pct, **more):
        self.battery.take({"battery_pct": pct, **more})

    def test_low_is_queued_once(self):
        self.pct(22)
        self.wait(30)
        self.assertEqual(self.queued, [("fifi", LINES["low"].format(pct=22))])
        self.assertIn("at 22 %", self.queued[0][1])

    def test_said_is_told(self):
        self.pct(22)
        self.wait(1)
        self.news.result(True)
        self.wait(200)
        self.assertEqual(len(self.queued), 1)
        self.pct(9)
        self.wait(1)
        self.assertEqual(self.queued[1:], [("fifi", LINES["very_low"].format(pct=9))])

    def test_not_said_comes_again_after_a_minute(self):
        self.pct(22)
        self.wait(1)
        self.news.result(False)
        self.wait(58)
        self.assertEqual(len(self.queued), 1)
        self.wait(3)
        self.assertEqual(len(self.queued), 2)

    def test_never_reported_back_is_free_again(self):
        self.pct(22)
        self.wait(115)
        self.assertEqual(len(self.queued), 1)
        self.wait(10)
        self.assertEqual(len(self.queued), 2)

    def test_quiet_first(self):
        self.news.turn_started()
        self.pct(22)
        self.wait(30)
        self.assertEqual(self.queued, [])
        self.news.turn_done()
        self.wait(4)
        self.assertEqual(self.queued, [])
        self.wait(2)
        self.assertEqual(len(self.queued), 1)

    def test_a_turn_that_never_ends_stops_blocking(self):
        self.news.turn_started()
        self.pct(22)
        self.wait(121)
        self.assertEqual(len(self.queued), 1)

    def test_focus(self):
        self.mode = "focus"
        self.pct(22)
        self.wait(10)
        self.assertEqual(self.queued, [])
        self.pct(10)
        self.wait(1)
        self.assertEqual(len(self.queued), 1)

    def test_recheck_gives_the_line_as_it_is_now(self):
        self.pct(22)
        self.wait(1)
        self.pct(21)
        self.assertEqual(self.news.recheck(), LINES["low"].format(pct=21))
        self.pct(9)
        self.assertEqual(self.news.recheck(), LINES["very_low"].format(pct=9))
        self.news.result(True)
        self.wait(100)
        self.assertEqual(len(self.queued), 1)  # that was the 10 % line, and it covers the other

    def test_recheck_drops_what_changed(self):
        self.pct(22)
        self.wait(1)
        self.pct(22, moving=True)
        self.assertIsNone(self.news.recheck())
        self.pct(22)
        self.wait(70)
        self.assertEqual(len(self.queued), 2)  # not told: due again once she stands

    def test_was_low_waits_for_a_settled_desk(self):
        self.place = "desk"
        self.wait(5)
        self.pct(18)
        self.news.result(True)
        self.battery.told("low")
        self.battery.take(None)
        self.wait(300)
        self.assertEqual(self.queued, [])  # he's been at the desk since before she went
        self.place = "workbench"
        self.wait(5)
        self.place = "desk"
        self.wait(58)
        self.assertEqual(self.queued, [])
        self.wait(4)
        self.assertEqual(self.queued, [("fifi", LINES["was_low"].format(pct=18))])

    def test_main_knows_the_source(self):
        for group in (main.SELF_STARTED, main.TALK_ONLY, main.LOGGED_AS_PRESENCE):
            self.assertIn("fifi", group)


if __name__ == "__main__":
    unittest.main()
