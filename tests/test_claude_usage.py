import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from claude_usage import UsageStore, card, route, usage_line

NOW = datetime(2026, 12, 12, 14, 0).timestamp()
FIVE_RESET = int(datetime(2026, 12, 12, 16, 40).timestamp())
WEEK_RESET = int(datetime(2026, 12, 14, 9, 0).timestamp())


class Clock:
    def __init__(self, t=NOW):
        self.t = t

    def __call__(self):
        return self.t


def limits(five=None, seven=None, five_reset=FIVE_RESET, seven_reset=WEEK_RESET):
    out = {}
    if five is not None:
        out["five_hour"] = {"used_percentage": five, "resets_at": five_reset}
    if seven is not None:
        out["seven_day"] = {"used_percentage": seven, "resets_at": seven_reset}
    return {"rate_limits": out, "session_id": "s1"}


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "sub" / "claude-usage.json"
        self.clock = Clock()
        self.store = UsageStore(self.path, now=self.clock)

    def tearDown(self):
        self.tmp.cleanup()

    def test_update_and_windows(self):
        self.assertFalse(self.store.has_data())
        self.assertTrue(self.store.update(limits(81, 43)))
        w = self.store.windows()
        self.assertEqual(w["five_hour"], {"pct": 81.0, "resets_at": FIVE_RESET})
        self.assertEqual(w["seven_day"], {"pct": 43.0, "resets_at": WEEK_RESET})
        self.assertEqual(self.store.updated_at, NOW)
        self.assertTrue(self.store.has_data())

    def test_lower_in_the_same_window_is_an_older_reading(self):
        self.store.update(limits(81))
        self.clock.t += 60
        self.assertFalse(self.store.update(limits(70, five_reset=FIVE_RESET + 1)))
        self.assertEqual(self.store.windows()["five_hour"]["pct"], 81.0)

    def test_a_newer_window_replaces_an_older_one(self):
        self.store.update(limits(81))
        self.assertTrue(self.store.update(limits(5, five_reset=FIVE_RESET + 5 * 3600)))
        self.assertEqual(self.store.windows()["five_hour"]["pct"], 5.0)
        self.assertFalse(self.store.update(limits(90)))  # the older window, late
        self.assertEqual(self.store.windows()["five_hour"]["pct"], 5.0)

    def test_junk_is_ignored(self):
        self.store.update(limits(140))
        self.store.update({"rate_limits": {"five_hour": {"used_percentage": "9", "resets_at": 5}}})
        self.store.update({"rate_limits": {"five_hour": {"used_percentage": True,
                                                         "resets_at": FIVE_RESET}}})
        self.assertIsNone(self.store.windows()["five_hour"])
        with self.assertRaises(ValueError):
            self.store.update({"rate_limits": []})
        with self.assertRaises(ValueError):
            self.store.update("x")

    def test_a_passed_window_shows_as_reset(self):
        self.store.update(limits(81))
        self.clock.t = FIVE_RESET + 1
        self.assertEqual(self.store.windows()["five_hour"], {"pct": None, "resets_at": FIVE_RESET})

    def test_saved_and_read_back(self):
        self.store.update(limits(81, 43))
        again = UsageStore(self.path, now=self.clock)
        self.assertEqual(again.windows(), self.store.windows())
        self.assertEqual(again.updated_at, NOW)

    def test_an_unreadable_file_starts_empty(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("{nope")
        self.assertFalse(UsageStore(self.path, now=self.clock).has_data())

    def test_hot(self):
        self.store.update(limits(79, 43))
        self.assertEqual(self.store.hot(), [])
        self.store.update(limits(82, 43))
        self.assertEqual(self.store.hot(), [("five_hour", 80, 82.0, FIVE_RESET)])
        self.store.warned("five_hour", 80, FIVE_RESET)
        self.assertEqual(self.store.hot(), [])
        self.store.update(limits(96, 43))
        self.assertEqual(self.store.hot(), [("five_hour", 95, 96.0, FIVE_RESET)])

    def test_straight_to_95_says_only_the_last(self):
        self.store.update(limits(96, 81))
        self.assertEqual(self.store.hot(), [("five_hour", 95, 96.0, FIVE_RESET),
                                            ("seven_day", 80, 81.0, WEEK_RESET)])
        self.store.warned("five_hour", 95, FIVE_RESET)
        self.assertEqual([h[0] for h in self.store.hot()], ["seven_day"])

    def test_warned_survives_a_restart_and_a_new_window_warns_again(self):
        self.store.update(limits(85))
        self.store.warned("five_hour", 80, FIVE_RESET)
        again = UsageStore(self.path, now=self.clock)
        self.assertEqual(again.hot(), [])
        later = FIVE_RESET + 5 * 3600
        again.update(limits(81, five_reset=later))
        self.assertEqual(again.hot(), [("five_hour", 80, 81.0, later)])

    def test_is_warned_is_public(self):
        store = self.store
        self.assertFalse(store.is_warned("five_hour", 80, FIVE_RESET))
        store.warned("five_hour", 95, FIVE_RESET)
        self.assertTrue(store.is_warned("five_hour", 80, FIVE_RESET))
        self.assertTrue(store.is_warned("five_hour", 95, FIVE_RESET))
        self.assertFalse(store.is_warned("seven_day", 80, FIVE_RESET))

    def test_a_reading_a_few_seconds_off_is_the_same_window(self):
        # resets_at moves a little between readings: still the window that was warned
        self.store.update(limits(85))
        self.store.warned("five_hour", 80, FIVE_RESET)
        self.store.update(limits(86, five_reset=FIVE_RESET + 7))
        self.assertTrue(self.store.is_warned("five_hour", 80, FIVE_RESET + 7))
        self.assertEqual(self.store.hot(), [])
        self.assertTrue(self.store.still_hot("five_hour", 80, FIVE_RESET))
        later = FIVE_RESET + 5 * 3600
        self.assertFalse(self.store.is_warned("five_hour", 80, later))

    def test_bad_warned_entries_are_dropped_on_load(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text(json.dumps({"warned": [
            "bad", "five_hour:x:80", "five_hour:123:80:9", 5, None, "hourly:1797000000:80",
            "five_hour:1797000000:7", f"seven_day:{WEEK_RESET}:95"]}))
        store = UsageStore(self.path, now=self.clock)
        self.assertTrue(store.is_warned("seven_day", 95, WEEK_RESET))
        store.update(limits(81))  # used to raise on "bad" (every post a 500)
        saved = json.loads(self.path.read_text())["warned"]
        self.assertEqual(saved, [f"seven_day:{WEEK_RESET}:95"])

    def test_still_hot(self):
        self.store.update(limits(85))
        self.assertTrue(self.store.still_hot("five_hour", 80, FIVE_RESET))
        self.clock.t = FIVE_RESET + 1
        self.assertFalse(self.store.still_hot("five_hour", 80, FIVE_RESET))
        self.assertFalse(self.store.still_hot("seven_day", 80, WEEK_RESET))


class CardTests(unittest.TestCase):
    def test_card(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = UsageStore(Path(tmp) / "u.json", now=Clock())
            store.update(limits(81))
            c = card(store, sticky=True)
        self.assertEqual(c, {"widget": "usage", "five_hour": {"pct": 81.0, "resets_at": FIVE_RESET},
                             "seven_day": None, "updated_at": int(NOW), "sticky": True})
        json.dumps(c)


class LineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = Clock()
        self.store = UsageStore(Path(self.tmp.name) / "u.json", now=self.clock)

    def tearDown(self):
        self.tmp.cleanup()

    def test_no_numbers(self):
        self.assertIn("status line", usage_line(self.store))

    def test_both_windows(self):
        self.store.update(limits(81, 43))
        line = usage_line(self.store)
        self.assertIn("81%", line)
        self.assertIn("16:40", line)
        self.assertIn("43%", line)
        self.assertIn("Monday", line)
        self.assertNotIn("ago", line)

    def test_reset_and_stale(self):
        self.store.update(limits(81, 43))
        self.clock.t = FIVE_RESET + 25 * 60
        line = usage_line(self.store)
        self.assertIn("reset", line)
        self.assertIn("ago", line)


class RouteTests(unittest.TestCase):
    SHOW = ("show my usage", "How's my Claude usage?", "what's my claude usage",
            "Appy, show me my Claude usage please", "how much Claude have I got left?",
            "pull up my claude code usage", "how's my usage", "show the usage card",
            "am I close to my Claude limit?", "what are my Claude limits?",
            "what's the claude rate limit", "check my claude usage", "claude usage",
            "show my plan usage", "what's my plan usage", "how much claude usage do I have left",
            "bring up the usage card", "how are my claude code limits")
    # review: these don't name Claude (or "my usage"), so they're the model's, not the card's
    NOT_SHOW = ("what's the limit?", "what are the limits?", "what's the rate limit",
                "check the limits", "how's the usage", "what is my limit now",
                "what's my limit", "show the limits", "how's my usage of the printer",
                "show my tasks", "show me the usage of grep", "claude's a good model",
                "what's the CPU usage", "what's the speed limit here")
    CLOSE_ANY_TIME = ("hide the usage card", "close the usage", "put the usage card away",
                      "close my usage card", "dismiss the usage card", "put away the usage card",
                      "close the claude usage")
    CLOSE_JUST_AFTER = ("put it away", "Close it.", "put that away please", "close that",
                        "hide this", "close the card")

    def test_show(self):
        for text in self.SHOW:
            self.assertEqual(route(text, card_open=False), "show", text)
            self.assertEqual(route(text, card_open=True, recent=True), "show", text)

    def test_not_show(self):
        for text in self.NOT_SHOW:
            self.assertIsNone(route(text, card_open=False), text)
            self.assertIsNone(route(text, card_open=True, recent=True), text)

    def test_close_naming_the_card_any_time_its_up(self):
        for text in self.CLOSE_ANY_TIME:
            self.assertEqual(route(text, card_open=True, recent=False), "close", text)
            self.assertEqual(route(text, card_open=True, recent=True), "close", text)
            self.assertIsNone(route(text, card_open=False, recent=True), text)

    def test_bare_close_only_just_after_it_came_up(self):
        for text in self.CLOSE_JUST_AFTER:
            self.assertEqual(route(text, card_open=True, recent=True), "close", text)
            self.assertIsNone(route(text, card_open=True, recent=False), text)
            self.assertIsNone(route(text, card_open=False, recent=True), text)

    def test_not_ours(self):
        for text in ("put it away in the drawer", "close the window", "close it later",
                     "hide the terminal"):
            self.assertIsNone(route(text, card_open=True, recent=True), text)


if __name__ == "__main__":
    unittest.main()
