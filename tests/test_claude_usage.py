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
    def test_show(self):
        for text in ("show my usage", "How's my Claude usage?", "what's my claude usage",
                     "Appy, show me my Claude usage please", "how much Claude have I got left?",
                     "pull up my claude code usage", "how's my usage", "show the usage card",
                     "am I close to my Claude limit?"):
            self.assertEqual(route(text, card_open=False), "show", text)

    def test_close_only_when_open(self):
        for text in ("put it away", "Close it.", "hide the usage card", "put that away please",
                     "close the usage"):
            self.assertEqual(route(text, card_open=True), "close", text)
            self.assertIsNone(route(text, card_open=False), text)

    def test_not_ours(self):
        for text in ("how's my usage of the printer", "show my tasks", "show me the usage of grep",
                     "put it away in the drawer", "claude's a good model", "close the window",
                     "what's the CPU usage"):
            self.assertIsNone(route(text, card_open=True), text)


if __name__ == "__main__":
    unittest.main()
