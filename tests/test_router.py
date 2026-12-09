"""The router table: every phrase from the 9 Dec QA round 2 (harness scenarios2.py: weather_tp,
weather_fp, remind_rel, memory_route, midnight) with the ForcedCall it must give.

Measured on the model (docs/qa, report 2 §4-§6): weather false positives 50/100, weather
questions reaching the tool 90/100, relative reminders at the right time 44%, memory vs desk in
the right place 50% (35% "saved" with no write), and "tomorrow" after midnight 0/30."""
import datetime
import json
import unittest

import tools
from tools import ForcedCall

# The harness clock: Tue 8 Dec 2026, 21:30
NOW = datetime.datetime(2026, 12, 8, 21, 30)
PROJECTS = [{"slug": "dummy", "title": "Dummy robot arm"}, {"slug": "fifi", "title": "Fifi"}]


class StubMemory:
    def remember(self, text, slug=None):
        return json.dumps({"slug": slug or "core", "line": f"- {text}"})


class StubDesk:
    def add(self, **fields):
        return json.dumps({"ok": True})

    def run(self, action, **args):
        return json.dumps({"ok": True})

    def is_open(self):
        return False

    def projects(self):
        return []


def reminder(remind, text):
    return ForcedCall("desk_add", {"kind": "reminder", "remind": remind, "text": text},
                      pinned=("remind", "kind"))


class RouterCase(unittest.TestCase):
    def setUp(self):
        tools.set_memory(StubMemory())
        tools.set_desk(StubDesk())
        tools.set_desk_projects(PROJECTS)

    def tearDown(self):
        tools.set_memory(None)
        tools.set_desk(None)
        tools.set_desk_projects([])

    def route(self, text, recent=(), now=NOW):
        return tools.forced_call(text, frozenset(recent), now=now)


class WeatherRouterTests(RouterCase):
    def test_weather_questions_reach_the_tool(self):
        # weather_tp; "how cold is it outside?" was answered from thin air 10/10 in base
        cases = {"how cold is it outside?": 0, "is it cold out?": 0, "do i need a jacket tomorrow?": 1,
                 "is it raining?": 0, "what's the temperature outside?": 0,
                 "should i take an umbrella tmrw?": 1, "will it snow tommorow?": 1,
                 "how's the weather looking for the weekend?": 4, "is it gonna rain later?": 0,
                 "how windy is it today?": 0, "what's the weather?": 0,
                 "do I need an umbrella": 0, "how many degrees outside": 0,
                 "hi there. what's the weather btw": 0, "will it rain tomorow": 1,
                 # a weather word beats the music veto (a real one, 6 Dec)
                 "show me the weather and the current song playin without sayin anythin please": 0}
        for text, day in cases.items():
            with self.subTest(text):
                self.assertEqual(self.route(text), ForcedCall("get_weather", {"day": day}))

    def test_follow_ups_after_a_weather_answer(self):
        recent = {"get_weather"}
        for text in ("and 3 hours from now?", "and right now again?", "wb in 2 days", "tomorrow?",
                     "how about at 5 pm today", "and saturday?", "and tmrw?"):
            with self.subTest(text):
                self.assertEqual(self.route(text, recent).name, "get_weather")
                self.assertIsNone(self.route(text))

    def test_not_weather(self):
        # weather_fp: forced weather 50/100 in base; with the turn before as recent tools
        cases = [("not purple rain though", {"play_music"}),
                 ("i'm seein a bit of snow actually", ()),
                 ("what's playin now?", {"get_weather"}),
                 ("there'll be a carpet of snow by the weekend, gotta change the tires", ()),
                 ("that's cold bro", ()), ("this track is fire", ()),
                 ("the print bed is hot, careful", ()), ("cool, play some ac/dc", {"get_weather"}),
                 ("it's raining bugs in my code tonight lol", ()),
                 ("play cold as ice by foreigner", ()), ("thanks", {"get_weather"}),
                 ("where's my jacket?", ()), ("my coffee is cold", {"get_weather"}),
                 ("play the next song now", {"get_weather"}), ("see you tomorrow", {"get_weather"}),
                 # real ones main forced (the replay of 1,141 utterances, 9 Dec)
                 ("there'll be a carpet of snow at that point", ()),
                 ("don't worry you're staying white, we're not making a rainbow party up in here", ()),
                 ("i can't trust you with dummy control when he's holding 400 degrees of soldering iron", ()),
                 ("journal. 1st full test run worked 50%, it ran 30 cm forward, turned 180 degrees", ())]
        for text, recent in cases:
            with self.subTest(text):
                self.assertIsNone(self.route(text, recent))


class ReminderRouterTests(RouterCase):
    def test_relative_reminders_get_their_time_from_the_clock(self):
        # remind_rel: the right time 44% in base ("2 hours" 1/10, "20 minutes" 1/10, "45 min" 0/10)
        cases = {
            "remind me in 2 hours to turn off the soldering iron":
                reminder("2026-12-08 23:30", "Turn off the soldering iron"),
            "remind me in 20 minutes to check the print": reminder("2026-12-08 21:50", "Check the print"),
            "remind me in half an hour to call mom": reminder("2026-12-08 22:00", "Call mom"),
            "in an hour remind me to take the pizza out": reminder("2026-12-08 22:30", "Take the pizza out"),
            "remind me in 45 min to move the car": reminder("2026-12-08 22:15", "Move the car"),
            "remind me to call mom in 10 mins please": reminder("2026-12-08 21:40", "Call mom"),
            "ok, remind me in an hour and a half to stretch": reminder("2026-12-08 23:00", "Stretch"),
            "can you remind me in 5 minutes to flip the board?": reminder("2026-12-08 21:35", "Flip the board"),
            "remind me in 1h to check the resin": reminder("2026-12-08 22:30", "Check the resin"),
            "remind me in three hours about the oven": reminder("2026-12-09 00:30", "The oven"),
        }
        for text, call in cases.items():
            with self.subTest(text):
                self.assertEqual(self.route(text), call)

    def test_clock_times(self):
        cases = {
            "remind me at 9 tomorrow to fuel the car": reminder("2026-12-09 09:00", "Fuel the car"),
            "remind me tomorrow at 9 to put fuel in the w124":
                reminder("2026-12-09 09:00", "Put fuel in the w124"),
            "remind me at 21:45 to stretch": reminder("2026-12-08 21:45", "Stretch"),
            "remind me at 10 pm to water the plants": reminder("2026-12-08 22:00", "Water the plants"),
            "remind me at 11 to go to bed": reminder("2026-12-08 23:00", "Go to bed"),
            "remind me tomorrow at 3 to call the bank": reminder("2026-12-09 15:00", "Call the bank"),
            "remind me at 7:30 tomorrow morning to take the bins out":
                reminder("2026-12-09 07:30", "Take the bins out"),
            "remind me tonight at 11 to check the print": reminder("2026-12-08 23:00", "Check the print"),
        }
        for text, call in cases.items():
            with self.subTest(text):
                self.assertEqual(self.route(text), call)

    def test_reminders_the_model_still_dates(self):
        # no time, or one the code doesn't resolve (a weekday): the model picks, as before
        for text in ("remind me to look into the workbench nas", "remind me to order more filament",
                     "remind me about the dentist", "remind me to call the dentist friday at 10"):
            with self.subTest(text):
                self.assertEqual(self.route(text), ForcedCall("desk_add", None))

    def test_not_reminders(self):
        for text in ("remind me what we did in 2 hours yesterday", "remind me what time the shop opens",
                     "remind me in the morning to fuel the car", "remind me at 9 or 10 to call",
                     "i'll be back in 20 minutes", "the print finishes at 9 tomorrow"):
            with self.subTest(text):
                call = self.route(text)
                self.assertFalse(call and call.fallback_args and call.fallback_args.get("remind"), call)

    def test_the_turn_clock_by_default(self):
        # main stamps the message with tools.turn_time(): the router reads the same clock
        tools.new_turn("remind me in 20 minutes to check the print", now=NOW)
        try:
            self.assertEqual(tools.forced_call("remind me in 20 minutes to check the print", frozenset()),
                             reminder("2026-12-08 21:50", "Check the print"))
        finally:
            tools.new_turn("")

    def test_no_desk_no_reminder(self):
        tools.set_desk(None)
        self.assertIsNone(self.route("remind me in 20 minutes to check the print"))


class MidnightTests(RouterCase):
    """Before 05:00 he hasn't slept: his "tomorrow" is the calendar today (report 2 §5.3: 0/10
    in base, and a stamp hint moved the reminder into `due`)."""

    def test_effective_today(self):
        for clock, day in (("2026-12-06 00:30", 5), ("2026-12-06 04:59", 5), ("2026-12-06 05:01", 6),
                           ("2026-12-05 23:59", 5), ("2026-12-06 12:00", 6)):
            with self.subTest(clock):
                now = datetime.datetime.fromisoformat(clock)
                self.assertEqual(tools.effective_today(now), datetime.date(2026, 12, day))

    def test_reminder_tomorrow_after_midnight(self):
        now = datetime.datetime(2026, 12, 6, 0, 30)
        self.assertEqual(self.route("remind me tomorrow at 9 to put fuel in the w124", now=now),
                         reminder("2026-12-06 09:00", "Put fuel in the w124"))
        self.assertEqual(self.route("remind me at 9 to put fuel in the w124", now=now),
                         reminder("2026-12-06 09:00", "Put fuel in the w124"))
        self.assertEqual(self.route("remind me in 2 hours to sleep", now=now),
                         reminder("2026-12-06 02:30", "Sleep"))

    def test_weather_tomorrow_after_midnight(self):
        # the router's day is pinned then: the model counts from the calendar date
        now = datetime.datetime(2026, 12, 6, 1, 10)
        self.assertEqual(self.route("what's the weather like tomorrow?", now=now),
                         ForcedCall("get_weather", {"day": 0}, pinned=("day",)))
        self.assertEqual(self.route("what's the weather like the day after tomorrow?", now=now),
                         ForcedCall("get_weather", {"day": 1}, pinned=("day",)))
        self.assertEqual(self.route("what's the weather like tomorrow?",
                                    now=datetime.datetime(2026, 12, 6, 5, 10)),
                         ForcedCall("get_weather", {"day": 1}))

    def test_weather_day(self):
        night = datetime.datetime(2026, 12, 6, 1, 10)  # Sun, still Saturday for him
        cases = {"tomorrow": 0, "tommorrow": 0, "day after tomorrow": 1, "today": 0, "tonight": 0,
                 "sunday": 0, "monday": 1, "in 2 days": 1}
        for text, day in cases.items():
            with self.subTest(text):
                self.assertEqual(tools.weather_day(text, night), day)
        self.assertEqual(tools.weather_day("tmr", datetime.date(2026, 12, 6)), 1)
        self.assertEqual(tools.weather_day("the weekend", datetime.date(2026, 12, 12)), 0)  # a Saturday
        self.assertEqual(tools.weather_day("the weekend", datetime.date(2026, 12, 13)), 0)  # a Sunday


class MemoryRouterTests(RouterCase):
    def test_memory_vs_desk(self):
        # memory_route: the right place 40/80 in base, and "saved" with no write 28/80
        cases = {
            "the fucking sensor bracket broke. have to reprint it. note that please": ForcedCall("desk_add", None),
            "remember that the meeting with my professor is on friday": ForcedCall("desk_add", None),
            "remember that dummy's wrist servo is an MG996R": ForcedCall("desk_add", None),
            "BTW, the fume extractor is broken. Remember that!": ForcedCall("desk_add", None),
            "remember that i hate country music": ForcedCall("memory_remember", {"text": "i hate country music"}),
            "remember my sister's name is ana": ForcedCall("memory_remember", {"text": "my sister's name is ana"}),
            # the fact is a pronoun: only the model knows the song, never save "i like it"
            "nice. remember that i love this song": ForcedCall("memory_remember", None),
            "ok cool, remember i like this one": ForcedCall("memory_remember", None),
            "remember that i like it": ForcedCall("memory_remember", None),
            "remember it": ForcedCall("memory_remember", None),
            # "remember" later in the message
            "haha nice. remember that my sister's name is ana":
                ForcedCall("memory_remember", {"text": "my sister's name is ana"}),
            "you didn't remember it right. remember that i like this song by prince":
                ForcedCall("memory_remember", None),
        }
        for text, call in cases.items():
            with self.subTest(text):
                self.assertEqual(self.route(text), call)

    def test_a_later_note_is_not_a_fact(self):
        # "note" only at the start: later in a message it's mostly news for the journal (replay)
        self.assertIsNone(self.route("fucking finally! note the test run and the finale of phase 1"))

    def test_questions_are_not_saved(self):
        # the one replay regression of the round-2 candidate
        for text in ("remember anything about planned future updates/versions for you, appy?",
                     "remember anything about planned future updates for you appy",
                     "you remember anything about any updates?", "nice. remember what i told you?",
                     "ok. remember when fifi drove off the desk", "so, remember the kenny loggins song?"):
            with self.subTest(text):
                self.assertIsNone(self.route(text))

    def test_desky_needs_the_desk(self):
        tools.set_desk(None)
        self.assertEqual(self.route("BTW, the fume extractor is broken. Remember that!"),
                         ForcedCall("memory_remember", None))


if __name__ == "__main__":
    unittest.main()
