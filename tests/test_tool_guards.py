"""Guards in tools.py against what the model gets wrong in a measurable, fixed way
(QA 9 Dec 2026): an invented reminder time, a made-up music note slug, missing weather codes."""
import contextlib
import datetime
import io
import json
import unittest

import tools
from taste.note import parse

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
    his words, a remind at the turn's minute is dropped: the desk files it as a task."""

    def setUp(self):
        self.view = FakeView()
        tools.set_desk(self.view)
        tools._turn.update(text="", before="", before_at=None)  # no earlier message of his
        self.log = self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def tearDown(self):
        tools.set_desk(None)
        tools._turn.update(text="", before="", before_at=None)

    def add(self, said, remind, now=NOW, **extra):
        """Start a turn with `said` and file a reminder: (what reached the desk, the result)."""
        tools.new_turn(said, now=now)
        return self.file(remind, **extra)

    def file(self, remind, text="x", **extra):
        args = {"kind": "reminder", "text": text, "remind": remind, **extra}
        result = json.loads(tools.run_tool("desk_add", json.dumps(args)))
        return self.view.calls[-1], result

    def test_undated_reminder_at_the_turns_minute_loses_its_time(self):
        for said in ("remind me to look into the nas", "remind me to order more filament",
                     "remind me about the dentist", "remind me to look at the printer",
                     "Appy, remind me to order 2 spools of PETG"):
            for remind in ("2026-12-08 21:30", "2026-12-08T21:30"):
                with self.subTest(said=said, remind=remind):
                    sent, _ = self.add(said, remind)
                    self.assertNotIn("remind", sent)
                    self.assertEqual((sent["kind"], sent["said"]), ("reminder", said))
        self.assertIn("[desk] dropped remind '2026-12-08 21:30'", self.log.getvalue())

    def test_the_result_says_no_reminder_will_go_off(self):
        """Otherwise Appy says "I'll remind you", or files it again with a time."""
        _, result = self.add("remind me to look into the nas", "2026-12-08 21:30")
        self.assertEqual(result["ok"], True)
        self.assertIn("no reminder will go off", result["note"])
        self.assertIn("ask Tudor when", result["note"])
        _, result = self.add("remind me at 9 tomorrow", "2026-12-09 09:00")
        self.assertNotIn("note", result)  # a time he gave: the desk's answer as it is

    def test_filing_it_again_in_the_same_turn_makes_no_duplicate(self):
        _, first = self.add("remind me to look into the nas", "2026-12-08 21:30",
                            text="Look into the NAS")
        for again in ("2026-12-08 21:30", None):
            with self.subTest(again):
                _, result = self.file(again, text="look into the  nas")
                self.assertEqual(len(self.view.calls), 1)
                self.assertEqual(result, first)
        self.file("2026-12-08 21:30", text="order filament")  # something else: filed
        self.assertEqual(len(self.view.calls), 2)
        tools.new_turn("remind me to look into the nas", now=NOW)  # a new turn: filed again
        self.file("2026-12-08 21:30", text="Look into the NAS")
        self.assertEqual(len(self.view.calls), 3)

    def test_other_fields_survive_the_drop(self):
        sent, _ = self.add("remind me to look into the nas", "2026-12-08 21:30", project="nas",
                           due="2026-12-10")
        self.assertEqual(sent, {"kind": "reminder", "text": "x", "project": "nas",
                                "due": "2026-12-10", "said": "remind me to look into the nas"})

    def test_a_time_he_said_is_kept(self):
        cases = [
            ("remind me at 9 tomorrow to fuel the car", "2026-12-09 09:00", NOW),
            ("remind me in a minute to check the print", "2026-12-08 21:31", NOW),
            ("remind me in 1 min to stir the resin", "2026-12-08 21:31", NOW),
            ("remind me in 5 to stir the resin", "2026-12-08 21:30", NOW),
            ("remind me in 1m to check the print", "2026-12-08 21:30", NOW),
            ("remind me in 5m to stir the resin", "2026-12-08 21:30", NOW),
            ("in 10m remind me to stir the resin", "2026-12-08 21:30", NOW),
            ("remind me in 90s to flip it", "2026-12-08 21:30", NOW),
            ("remind me in 2h to eat", "2026-12-08 21:30", NOW),
            ("remind me in 1hr to eat", "2026-12-08 21:30", NOW),
            ("remind me in 1 min to stir the resin", "2026-12-08 21:30", NOW),
            ("remind me in a sec to stretch", "2026-12-08 21:30", NOW),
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
            ("remind me straight away to stretch", "2026-12-08 21:30", NOW),
            ("remind me asap to stretch", "2026-12-08 21:30", NOW),
        ]
        for said, remind, now in cases:
            with self.subTest(said):
                self.assertEqual(self.add(said, remind, now=now)[0]["remind"], remind)

    def test_a_time_he_gave_in_his_last_message_is_kept(self):
        tools.new_turn("can you remind me in a minute to check the print?", now=NOW)
        tools.new_turn("", now=NOW)  # a presence turn between doesn't count
        tools.new_turn("yes please", now=NOW.replace(minute=31, second=5))
        self.assertEqual(self.file("2026-12-08 21:31")[0]["remind"], "2026-12-08 21:31")

    def test_an_earlier_request_with_a_time_does_not_count(self):
        """Seen in the harness: "remind me at 9 tomorrow to fuel the car", then "remind me to
        look into the nas" kept its invented time."""
        tools.new_turn("remind me at 9 tomorrow to fuel the car", now=NOW.replace(minute=29))
        self.assertNotIn("remind", self.add("remind me to look into the nas",
                                            "2026-12-08 21:30")[0])
        tools.new_turn("can you remind me in a minute to check the print?",
                       now=NOW.replace(hour=20))
        tools.new_turn("yes please", now=NOW)  # an hour later: not a follow-up any more
        self.assertNotIn("remind", self.file("2026-12-08 21:30")[0])

    def test_only_the_turns_own_minute_is_dropped(self):
        """12/12 inventions were that minute exactly: a minute either side is kept."""
        for remind in ("2026-12-09 09:00", "2026-12-08 21:31", "2026-12-08 21:29",
                       "2026-12-07 21:30", "2026-12-08"):
            with self.subTest(remind):
                self.assertEqual(self.add("remind me to look into the nas", remind)[0]["remind"],
                                 remind)

    def test_unknown_turn_or_odd_value_is_passed_through(self):
        tools.new_turn("")  # no words of his (a presence turn): nothing to judge by
        tools.desk_add("reminder", "x", remind="2026-12-08 21:30")
        self.assertEqual(self.view.calls[-1]["remind"], "2026-12-08 21:30")
        # not a date: the desk's own check answers it
        self.assertEqual(self.add("remind me to look into the nas", "now")[0]["remind"], "now")

    def test_new_turn_records_its_time(self):
        before = datetime.datetime.now()
        tools.new_turn("hi")
        self.assertLessEqual(before, tools.turn_time())
        tools.new_turn("hi", now=NOW)
        self.assertEqual(tools.turn_time(), NOW)


class StubMemory:
    def __init__(self, forget_misses=()):
        self.calls = []
        self.forget_misses = forget_misses  # slugs with no line matching

    def remember(self, text, slug=None):
        self.calls.append(("remember", text, slug))
        return json.dumps({"slug": slug or "core", "line": f"- {text}", "commit": "abc"})

    def forget(self, slug, text):
        self.calls.append(("forget", slug, text))
        if slug in self.forget_misses:
            return json.dumps({"error": f"no line in '{slug}' matches that", "lines": []})
        return json.dumps({"slug": slug, "line": f"- {text}", "commit": "def"})


class NoLibrary:
    def artists(self):
        return ["Nickelback", "Adele"]

    def playlists(self):
        return []

    def tracks(self):
        return []


class MusicSlugTests(unittest.TestCase):
    """The DJ reads only the note `music`, and of it only `Dislike:` and vibe lines
    (taste/note.py parse). The model filed music taste under music-preferences,
    music-dislikes, music-likes... (0/40 in `music`), as plain sentences."""

    def setUp(self):
        self.memory = StubMemory()
        tools.set_memory(self.memory)

    def tearDown(self):
        tools.set_memory(None)

    def remember(self, text, slug):
        out = json.loads(tools.run_tool("memory_remember", json.dumps({"text": text, "slug": slug})))
        return out, self.memory.calls[-1]

    def test_a_dislike_goes_to_the_music_note_as_a_line_the_dj_reads(self):
        for slug in ("music-preferences", "music-dislikes", "music-likes", "music_tastes",
                     "Music-Dislike", " music-likes ", "music"):
            with self.subTest(slug):
                out, call = self.remember("Tudor hates Nickelback.", slug)
                self.assertEqual(out["slug"], "music")
                self.assertEqual(call, ("remember", "Dislike: Tudor hates Nickelback.", "music"))
        for text, artist in (("Tudor dislikes Nickelback.", "Nickelback"),
                             ("Tudor doesn't like Adele", "Adele"),
                             ("never play Nickelback", "Nickelback")):
            with self.subTest(text):
                _, (_, line, _) = self.remember(text, "music")
                self.assertEqual(parse(line, NoLibrary()).dislike_artists, {artist})
        _, (_, line, _) = self.remember("Tudor doesn't like Hello by Adele.", "music-dislikes")
        self.assertEqual(parse(line, NoLibrary()).dislike_songs, {("Hello", "Adele")})

    def test_a_line_already_in_the_djs_form_is_kept(self):
        for text in ("Dislike: Nickelback.", "- Dislike: Tudor doesn't like \"Hello\" by \"Adele\".",
                     "Heavy: Metallica and Megadeth"):
            with self.subTest(text):
                self.assertEqual(self.remember(text, "music")[1], ("remember", text, "music"))

    def test_a_like_goes_to_core_not_the_djs_note(self):
        """The DJ has no form for a plain like, and the music note's budget is its own."""
        for text in ("Tudor likes Radiohead.", "Tudor loves AC/DC.",
                     "Tudor likes the song 'Call My Name' by Prince.",
                     "Jazz puts Tudor to sleep."):
            for slug in ("music", "music-likes"):
                with self.subTest(text=text, slug=slug):
                    out, call = self.remember(text, slug)
                    self.assertEqual((call, out["slug"]), (("remember", text, None), "core"))

    def test_a_title_starting_with_no_or_skip_isnt_a_dislike(self):
        """Live 9 Dec: "remember that no one like you is my favorite song from scorpions" was
        filed as "Dislike: No One Like You by Scorpions is a favorite song...": the note's
        shorthand "no X" (in a Dislike line) read the title's "No" as one. A sentence is a
        dislike only by its verb."""
        for text in ("No One Like You by Scorpions is a favorite song for hardware work.",
                     "No Woman, No Cry is one Tudor loves.",
                     "Skip James is Tudor's favourite bluesman.",
                     "No Surprises by Radiohead calms Tudor down."):
            with self.subTest(text):
                out, call = self.remember(text, "music")
                self.assertEqual((call, out["slug"]), (("remember", text, None), "core"))
        _, (_, line, _) = self.remember("Tudor never wants Skillet.", "music")
        self.assertEqual(parse(line, NoLibrary()).dislike_artists, {"Skillet"})

    def test_other_slugs_are_left_alone(self):
        for slug in ("lab", "musician-friends", "musicals", "core", None):
            with self.subTest(slug):
                tools.memory_remember("Tudor hates Nickelback.", slug)
                self.assertEqual(self.memory.calls[-1],
                                 ("remember", "Tudor hates Nickelback.", slug))

    def test_forget_maps_music_slugs_too(self):
        out = json.loads(tools.run_tool("memory_forget", json.dumps(
            {"slug": "music-dislikes", "text": "Nickelback"})))
        self.assertEqual((out["slug"], self.memory.calls), ("music", [("forget", "music", "Nickelback")]))
        tools.memory_forget("lab", "x")
        self.assertEqual(self.memory.calls[-1], ("forget", "lab", "x"))

    def test_forgetting_a_music_like_looks_in_core(self):
        """Likes are saved in core, so "forget that I like Radiohead" with slug music finds it."""
        self.memory.forget_misses = ("music",)
        out = json.loads(tools.memory_forget("music-likes", "Radiohead"))
        self.assertEqual(out["slug"], "core")
        self.assertEqual(self.memory.calls, [("forget", "music", "Radiohead"),
                                             ("forget", "core", "Radiohead")])
        self.memory.forget_misses = ("music", "core")  # in neither: music's answer
        out = json.loads(tools.memory_forget("music", "Coldplay"))
        self.assertEqual(out["error"], "no line in 'music' matches that")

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
