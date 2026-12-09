"""Guards in tools.py against what the model gets wrong in a measurable, fixed way
(QA 9 Dec 2026): an invented reminder time, a made-up music note slug, missing weather codes."""
import contextlib
import datetime
import io
import json
import unittest

import tools

NOW = datetime.datetime(2026, 12, 8, 21, 30, 40)


class FakeView:
    def __init__(self):
        self.calls = []

    def add(self, **fields):
        self.calls.append(fields)
        return json.dumps({"ok": True})


class InventedRemindTimeTests(unittest.TestCase):
    """For "remind me to look into the nas" the model set remind to the turn's own minute
    (12/30 runs, all 12 exactly that minute), so the reminder fired at once. With no time in
    his words, a remind within a minute of the turn is dropped: the desk files it as a task."""

    def setUp(self):
        self.view = FakeView()
        tools.set_desk(self.view)
        self.log = self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def tearDown(self):
        tools.set_desk(None)
        tools.new_turn("")

    def add(self, said, remind, now=NOW, **extra):
        tools.new_turn(said, now=now)
        args = {"kind": "reminder", "text": "x", "remind": remind, **extra}
        self.assertEqual(json.loads(tools.run_tool("desk_add", json.dumps(args))), {"ok": True})
        return self.view.calls[-1]

    def test_undated_reminder_at_the_turns_minute_loses_its_time(self):
        for said in ("remind me to look into the nas", "remind me to order more filament",
                     "remind me about the dentist", "remind me to look at the printer",
                     "Appy, remind me to order 2 spools of PETG"):
            for remind in ("2026-12-08 21:30", "2026-12-08 21:29", "2026-12-08 21:31",
                           "2026-12-08T21:30"):
                with self.subTest(said=said, remind=remind):
                    sent = self.add(said, remind)
                    self.assertNotIn("remind", sent)
                    self.assertEqual((sent["kind"], sent["said"]), ("reminder", said))
        self.assertIn("[desk] dropped remind '2026-12-08 21:30'", self.log.getvalue())

    def test_other_fields_survive_the_drop(self):
        sent = self.add("remind me to look into the nas", "2026-12-08 21:30", project="nas",
                        due="2026-12-10")
        self.assertEqual(sent, {"kind": "reminder", "text": "x", "project": "nas",
                                "due": "2026-12-10", "said": "remind me to look into the nas"})

    def test_a_time_he_said_is_kept(self):
        cases = [
            ("remind me at 9 tomorrow to fuel the car", "2026-12-09 09:00", NOW),
            ("remind me in a minute to check the print", "2026-12-08 21:31", NOW),
            ("remind me in 1 min to stir the resin", "2026-12-08 21:31", NOW),
            # the right time, and also the turn's minute: still his
            ("remind me at 9:30 pm to call mom", "2026-12-08 21:30", NOW.replace(minute=29)),
            ("remind me at nine thirty to call mom", "2026-12-08 21:30", NOW),
            ("remind me tonight to take the pizza out", "2026-12-08 21:30", NOW),
            ("remind me this evening about the dentist", "2026-12-08 21:30", NOW),
            ("remind me on friday to pay rent", "2026-12-08 21:30", NOW),
            ("remind me on the 8th to pay rent", "2026-12-08 21:30", NOW),
            ("remind me on 8 december to pay rent", "2026-12-08 21:30", NOW),
            ("remind me today to pay rent", "2026-12-08 21:30", NOW),
            ("remind me now to stretch", "2026-12-08 21:30", NOW),
            ("remind me right away to stretch", "2026-12-08 21:30", NOW),
        ]
        for said, remind, now in cases:
            with self.subTest(said):
                self.assertEqual(self.add(said, remind, now=now)["remind"], remind)

    def test_a_time_away_from_now_is_kept(self):
        for remind in ("2026-12-09 09:00", "2026-12-08 21:32", "2026-12-08 21:28",
                       "2026-12-07 21:30", "2026-12-08"):
            with self.subTest(remind):
                self.assertEqual(self.add("remind me to look into the nas", remind)["remind"],
                                 remind)

    def test_unknown_turn_or_odd_value_is_passed_through(self):
        tools.new_turn("")  # no words of his (a presence turn): nothing to judge by
        tools.desk_add("reminder", "x", remind="2026-12-08 21:30")
        self.assertEqual(self.view.calls[-1]["remind"], "2026-12-08 21:30")
        # not a date: the desk's own check answers it
        self.assertEqual(self.add("remind me to look into the nas", "now")["remind"], "now")

    def test_new_turn_records_its_time(self):
        before = datetime.datetime.now()
        tools.new_turn("hi")
        self.assertLessEqual(before, tools.turn_time())
        tools.new_turn("hi", now=NOW)
        self.assertEqual(tools.turn_time(), NOW)


class StubMemory:
    def __init__(self):
        self.calls = []

    def remember(self, text, slug=None):
        self.calls.append((text, slug))
        return json.dumps({"slug": slug or "core", "line": f"- {text}", "commit": "abc"})


class MusicSlugTests(unittest.TestCase):
    """The DJ reads only the note `music`; the model filed music likes under music-preferences,
    music-dislikes, music-likes... (0/40 in `music`)."""

    def setUp(self):
        self.memory = StubMemory()
        tools.set_memory(self.memory)

    def tearDown(self):
        tools.set_memory(None)

    def test_music_slugs_go_to_the_music_note(self):
        for slug in ("music-preferences", "music-dislikes", "music-likes", "music_tastes",
                     "Music-Dislike", " music-likes ", "music"):
            with self.subTest(slug):
                out = tools.run_tool("memory_remember",
                                     json.dumps({"text": "Tudor hates country music.",
                                                 "slug": slug}))
                self.assertEqual(json.loads(out)["slug"], "music")
                self.assertEqual(self.memory.calls[-1], ("Tudor hates country music.", "music"))

    def test_other_slugs_are_left_alone(self):
        for slug in ("lab", "musician-friends", "musicals", "core", None):
            with self.subTest(slug):
                tools.memory_remember("x", slug)
                self.assertEqual(self.memory.calls[-1], ("x", slug))

    def test_the_schema_points_music_at_the_music_note(self):
        remember = next(t["function"] for t in tools.MEMORY_TOOL_SCHEMAS
                        if t["function"]["name"] == "memory_remember")
        slug = remember["parameters"]["properties"]["slug"]["description"]
        self.assertIn("music for songs, artists or genres he likes or dislikes", slug)
        self.assertIn("the DJ reads only that note", slug)


class WeatherCodeTests(unittest.TestCase):
    # every code in Open-Meteo's WMO table (https://open-meteo.com/en/docs)
    OPEN_METEO = (0, 1, 2, 3, 45, 48, 51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 71, 73, 75, 77,
                  80, 81, 82, 85, 86, 95, 96, 99)

    def test_every_code_has_words_and_an_icon(self):
        for code in self.OPEN_METEO:
            with self.subTest(code):
                self.assertNotIn("code", tools._condition(code))
                self.assertIn(code, tools.WMO_ICON)

    def test_new_codes(self):
        self.assertEqual(tools._condition(85), "snow showers")
        self.assertEqual(tools._condition(99), "thunderstorm with heavy hail")
        self.assertEqual(tools.WMO_ICON[85], ("snow", "snow"))
        self.assertEqual(tools.WMO_ICON[57], ("drizzle", "drizzle"))
        self.assertEqual(tools.WMO_ICON[96], ("thunder", "thunder"))


if __name__ == "__main__":
    unittest.main()
