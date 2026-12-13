import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from claude_usage import UsageStore, card, route, usage_hint, usage_line, usage_result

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


class ResultTests(unittest.TestCase):
    """The claude_usage tool's result: the numbers for the model to say in its own words."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = Clock()
        self.store = UsageStore(Path(self.tmp.name) / "u.json", now=self.clock)

    def tearDown(self):
        self.tmp.cleanup()

    def test_no_numbers_yet_says_why(self):
        out = json.loads(usage_result(self.store))
        self.assertIn("status line", out["no_numbers_yet"])
        self.assertNotIn("five_hour_window", out)

    def test_both_windows(self):
        self.store.update(limits(81, 43))
        out = json.loads(usage_result(self.store))
        self.assertEqual(out["five_hour_window"], {"used": "81%", "resets": "at 16:40"})
        self.assertEqual(out["weekly_window"], {"used": "43%", "resets": "Monday at 09:00"})
        self.assertNotIn("old_numbers", out)
        self.assertEqual(out["card"], "shown to him")

    def test_old_numbers_say_so_in_each_window(self):
        # QA 13 Dec: with the age in a field of its own, Gemma said 3-hour-old numbers as live 4/4
        self.store.update(limits(81, 43))
        self.clock.t = NOW + 3 * 3600
        out = json.loads(usage_result(self.store))
        self.assertEqual(out["weekly_window"]["used"], "43%, as of about 3 hours ago")
        self.assertIn("about 3 hours ago", out["old_numbers"])
        self.assertIn("session", out["old_numbers"])

    def test_a_reset_says_when(self):
        # QA 13 Dec: {"reset_since": true} next to "numbers_from" came out as "the five-hour window
        # reset about five hours ago" (it reset 10 minutes ago)
        self.store.update(limits(81, 43))
        self.clock.t = FIVE_RESET + 10 * 60
        out = json.loads(usage_result(self.store))
        self.assertEqual(out["five_hour_window"],
                         {"used": "no reading since it reset", "reset": "at 16:40, 10 minutes ago"})
        self.assertIn("43%, as of", out["weekly_window"]["used"])
        self.assertIn("ago", out["old_numbers"])

    def test_a_missing_window_says_so(self):
        # QA 13 Dec: with the weekly one left out, "and the weekly?" got a made-up figure 4/4
        self.store.update(limits(seven=12))
        out = json.loads(usage_result(self.store))
        self.assertIn("hasn't sent the five-hour numbers yet", out["five_hour_window"])
        self.assertEqual(out["weekly_window"]["used"], "12%")

    def test_the_hint_for_old_numbers(self):
        # QA 13 Dec: the age in the result alone was dropped from every live reply (0 of ~30
        # across wordings); in the turn's hint it was said 4/4
        self.assertEqual(usage_hint(self.store), "")  # no numbers: the result says why
        self.store.update(limits(81, 43))
        self.assertEqual(usage_hint(self.store), "")
        self.clock.t = NOW + 3 * 3600
        self.assertIn("about 3 hours ago", usage_hint(self.store))
        self.assertIn("say how old", usage_hint(self.store))


class RouteTests(unittest.TestCase):
    SHOW = ("show my usage", "How's my Claude usage?", "what's my claude usage",
            "Appy, show me my Claude usage please", "how much Claude have I got left?",
            "pull up my claude code usage", "how's my usage", "show the usage card",
            "am I close to my Claude limit?", "what are my Claude limits?",
            "what's the claude rate limit", "check my claude usage", "claude usage",
            "show my plan usage", "what's my plan usage", "how much claude usage do I have left",
            "bring up the usage card", "how are my claude code limits",
            # 13 Dec: these two fell through to Gemma with no numbers ("I can't see your limits")
            "what's the claude usage like?", "show me the usage limits",
            "how's the usage looking", "what are my limits at", "how close am I to the limit",
            "what's the usage like?", "how's my usage looking", "where's my usage at",
            "what's my claude usage at right now", "usage limits?", "what are the usage limits",
            "how much usage do I have left", "how much of my limit have I used",
            "have I hit my claude limit", "am I near the limit", "how are my limits looking",
            "and my claude usage?", "what's the claude code usage looking like",
            "how's claude usage", "show me claude usage", "how much of my claude usage is left",
            "how’s the usage looking appy",
            # QA 13 Dec: Whisper writes "Claude" as "clawed" / "claw" (17 of 24 spoken asks), or
            # "cloud", which took the turn to the weather
            "How's my clawed usage?", "Check my clawed usage.", "Am I close to my clawed limit?",
            "What's my claw usage like?", "Show me my clawed limits.", "how's my cloud usage",
            "what's my cloud usage", "how's my cloud code usage looking", "how's my claud usage",
            "how's my clod usage",
            # "this week" after "used", and the window named
            "how much claude have i used this week", "How much Claude have I used this week?",
            "how much claude have i used today", "how much claude have i used so far",
            "what's my weekly claude usage", "how's my five hour claude usage",
            # filler and thanks around the ask (Whisper keeps the "Um,")
            "Um, how's my Claude usage?", "uh so how's my claude usage", "thanks, how's my claude usage",
            "how's my claude usage, thanks")
    # review: these don't name Claude (or "my usage"), so they're the model's, not the card's
    NOT_SHOW = ("what's the limit?", "what are the limits?", "what's the rate limit",
                "check the limits", "what is my limit now",
                "what's my limit", "show the limits", "how's my usage of the printer",
                "show my tasks", "show me the usage of grep", "claude's a good model",
                "what's the CPU usage", "what's the speed limit here",
                "the data usage on my phone", "what's the data usage on my phone",
                "what's the data usage like", "how's the cpu usage looking", "am I over the limit",
                "what's the usage of this function", "how's the memory usage", "is the usage high",
                "what's the limit like", "have I hit the limit", "how close am I to the speed limit",
                "how's my usage of the printer looking",
                # the weather's clouds stay the weather's
                "is it cloudy", "how cloudy will it be", "any clouds today", "cloud cover tomorrow",
                "is it cloudy this week", "how much cloud is there today", "what's the cloud cover like",
                "is the cloud limit high", "show me the cloud", "how's my cloud storage")
    # no Claude in it: the card's only while it's up or was just talked about
    SHOW_IN_CONTEXT = ("how's the usage", "what's the usage", "and the usage?", "usage?",
                       "check the usage", "how's the usage now")
    CLOSE_ANY_TIME = ("hide the usage card", "close the usage", "put the usage card away",
                      "close my usage card", "dismiss the usage card", "put away the usage card",
                      "close the claude usage")
    CLOSE_JUST_AFTER = ("put it away", "Close it.", "put that away please", "close that",
                        "hide this", "close the card",
                        # QA 13 Dec: the model said "I've closed the usage card" and it stayed
                        "thanks, close it", "you can close it now", "got it, put it away",
                        "um close it", "close it, thanks", "thank you, put it away")
    # the window follow-ups after an answer ("and the weekly one?"): the exchange is dropped from
    # the history (STALE_TOOLS), so they need the tool again, else Gemma makes the number up
    FOLLOW_UPS = ("and the weekly one?", "and the weekly?", "what about the weekly",
                  "and the week?", "what about the five hour one", "and the 5 hour window?",
                  "how about the weekly limit", "when does it reset?", "and when does it reset",
                  "when does the five hour one reset", "when does the weekly reset",
                  "what about the session one")

    def test_show(self):
        for text in self.SHOW:
            self.assertEqual(route(text, card_open=False), "show", text)
            self.assertEqual(route(text, card_open=True, recent=True), "show", text)

    def test_not_show(self):
        for text in self.NOT_SHOW:
            self.assertIsNone(route(text, card_open=False), text)
            self.assertIsNone(route(text, card_open=True, recent=True), text)

    def test_bare_usage_only_with_the_card_up_or_just_after(self):
        for text in self.SHOW_IN_CONTEXT:
            self.assertIsNone(route(text, card_open=False, recent=False), text)
            self.assertEqual(route(text, card_open=True, recent=False), "show", text)
            self.assertEqual(route(text, card_open=False, recent=True), "show", text)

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

    def test_window_follow_ups_only_with_the_card_up_or_just_after(self):
        for text in self.FOLLOW_UPS:
            self.assertIsNone(route(text, card_open=False, recent=False), text)
            self.assertEqual(route(text, card_open=True, recent=False), "show", text)
            self.assertEqual(route(text, card_open=False, recent=True), "show", text)
        for text in ("and the weekend?", "when does the shop reset", "what about the week after",
                     "and the weekly meeting?", "when does it open",
                     # verify 13 Dec: a window word alone isn't the usage
                     "how's my week", "how's the session", "how's my week going", "what's the week like",
                     "and how's my week", "how's the session going", "and the session?"):
            self.assertIsNone(route(text, card_open=True, recent=True), text)

    def test_not_ours(self):
        for text in ("put it away in the drawer", "close the window", "close it later",
                     "hide the terminal"):
            self.assertIsNone(route(text, card_open=True, recent=True), text)


if __name__ == "__main__":
    unittest.main()
