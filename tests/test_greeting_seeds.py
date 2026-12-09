import json
import random
import tempfile
import threading
import unittest
from datetime import date
from pathlib import Path

import greeting_seeds as gs
from presence.turns import hello_turn, hello_with_news
from tests.fakes import capture_stdout

TODAY = date(2026, 12, 9)

JOURNALS = {
    "fifi": "## 2026-12-08\n- Health check passed; no damage detected from the fall.\n"
            "- spec: Version jv4.2.0 → jv4.3.3\n"
            "- Need to look into a software fix for the drift.\n"
            "- Moved the sensor to the left arch.\n"
            "## 2026-11-20\n- Wired the first motor.",
    "appy": "## 2026-12-06\n- Improved compaction efficiency and bumped context window to 24k.",
}
TASKS = {"fifi": "# Fifi\n- [x] Charge Fifi · id t-1 · done 2026-12-06\n"
                 "- [ ] Cable management and microcontroller shelf assembly. · id t-5b8e\n"
                 "- [ ] Look into the glare. · remind 2026-12-05 13:38 · id r-a4e2"}


class Client:
    def __init__(self, agenda=None):
        self._agenda = agenda

    def read(self, project, part):
        text = (JOURNALS if part == "journal" else TASKS).get(project)
        return json.dumps({"project": project, "part": part, "text": text} if text
                          else {"error": "no such project"})

    def agenda(self, project=None):
        if self._agenda is None:
            raise AttributeError("agenda")
        return self._agenda


class Desk:
    def __init__(self, client=None):
        self.client = client or Client()

    def projects(self):
        return [{"slug": "fifi", "title": "Fifi", "changed": "2026-12-08"},
                {"slug": "appy", "title": "Appy", "changed": "2026-12-06"},
                {"slug": "workbench", "title": "Workbench", "changed": "2026-10-01"}]


CONTEXT = {
    "core": "- Tudor is not a heavy coffee drinker.\n"
            "- Tudor's assistant, Appy, is on version jv4.2.0.\n"
            "- Tudor asked Appy to remind him to look into the NAS.\n"
            "- Tudor likes the song 'Call My Name' by Prince.",
    "index": "fifi | Fifi Project | Fifi's hardware: drivetrain powerboard and optical sensor | 2026-12-06\n"
             "appy-tech | Appy tech | Appy's tech stack is Rust and Python. | 2026-12-05\n"
             "music | Music | Lines labelled with a vibe list what Tudor plays for it. | 2026-12-05",
}

SNOWY = {"city": "Sibiu", "day": 0,
         "current": {"temp_c": -0.0, "feels_like_c": -6.2, "condition": "overcast", "wind_kmh": 23.7},
         "today": {"condition": "code 85", "high_c": 0, "low_c": -3.6, "rain_chance_pct": 8},
         "next_12_hours": [{"time": "23:00", "condition": "overcast"},
                           {"time": "00:00", "condition": "light snow"}]}
CALM = {"city": "Sibiu", "day": 0,
        "current": {"temp_c": 12.0, "feels_like_c": 11.0, "condition": "partly cloudy", "wind_kmh": 8},
        "today": {"condition": "partly cloudy"},
        "next_12_hours": [{"time": "15:00", "condition": "mainly clear"}]}


def texts(seeds):
    return [s.text for s in seeds]


class SourceTests(unittest.TestCase):
    def test_journal_recent_progress_only(self):
        seeds = gs.journal_seeds(Desk(), TODAY)
        got = " | ".join(texts(seeds))
        self.assertIn("Health check passed", got)
        self.assertIn("Fifi", got)
        self.assertIn("yesterday", got)  # 8 Dec seen on 9 Dec
        self.assertIn("compaction efficiency", got)
        self.assertNotIn("spec:", got)  # the desk's own bookkeeping
        self.assertNotIn("software fix", got)  # a to-do, not progress
        self.assertNotIn("first motor", got)  # too old
        self.assertEqual(gs.journal_seeds(None, TODAY), [])
        weights = {s.text.split(": ", 1)[1]: s.weight for s in seeds}
        self.assertGreater(weights["Health check passed; no damage detected from the fall"],
                           weights["Moved the sensor to the left arch"])  # wins first

    def test_tasks_are_rare_and_never_reminders(self):
        seeds = gs.task_seeds(Desk())  # no agenda: read each project's tasks
        self.assertEqual(len(seeds), 1)
        self.assertIn("Cable management", seeds[0].text)
        self.assertIn("not a to-do", seeds[0].text)
        agenda = {"items": [{"id": "t-1", "kind": "task", "text": "Put fuel in the W124", "project": None},
                            {"id": "r-1", "kind": "reminder", "text": "Look into it", "overdue": True}]}
        from_agenda = texts(gs.task_seeds(Desk(Client(agenda))))  # the agenda has the loose tasks too
        self.assertEqual(len(from_agenda), 1)
        self.assertIn("Put fuel in the W124", from_agenda[0])
        journal = gs.journal_seeds(Desk(), TODAY)[0]
        self.assertGreater(journal.weight, seeds[0].weight)  # progress before open to-dos

    def test_memory_facts_not_about_appy(self):
        got = " | ".join(texts(gs.memory_seeds(CONTEXT)))
        self.assertIn("not a heavy coffee drinker", got)
        self.assertIn("Call My Name", got)
        self.assertIn("drivetrain powerboard", got)
        self.assertNotIn("jv4", got)
        self.assertNotIn("remind", got)
        self.assertNotIn("tech stack", got)
        self.assertNotIn("Lines labelled", got)  # the DJ's taste note says how it's kept, not a fact
        self.assertEqual(gs.memory_seeds(None), [])

    def test_weather_only_when_notable(self):
        seeds = gs.weather_seeds(lambda: json.dumps(SNOWY), TODAY)
        self.assertEqual(len(seeds), 1)
        self.assertIn("light snow", seeds[0].text)
        self.assertIn("00:00", seeds[0].text)
        self.assertIn("feels like -6", seeds[0].text)
        self.assertEqual(seeds[0].key, "weather:2026-12-09")  # once a day at most
        self.assertEqual(gs.weather_seeds(lambda: json.dumps(CALM), TODAY), [])
        self.assertEqual(gs.weather_seeds(lambda: json.dumps({"error": "offline"}), TODAY), [])


def static(*seeds):
    return lambda: list(seeds)


A = gs.Seed("a", "Fifi passed her health check", 1)
B = gs.Seed("b", "he likes apples", 1)


class PickTests(unittest.TestCase):
    def setUp(self):
        capture_stdout(self)
        self.dir = Path(tempfile.mkdtemp())
        self.state = self.dir / "greeting_seeds.json"
        self.t = 1_000_000.0

    def seeds(self, *sources):
        s = gs.GreetingSeeds(list(sources), self.state, clock=lambda: self.t, rng=random.Random(1))
        s.refresh()
        return s

    def test_no_reuse_within_cooldown_even_after_a_restart(self):
        s = self.seeds(static(A, B))
        first, second = s.pick(), s.pick()
        self.assertEqual({first, second}, {A.text, B.text})
        self.assertIsNone(s.pick())  # all said lately: no seed, today's behaviour
        self.t += 2 * 86400
        self.assertIsNone(self.seeds(static(A, B)).pick())  # a restart remembers (the file)
        self.t += 1.1 * 86400
        self.assertIn(self.seeds(static(A, B)).pick(), (A.text, B.text))

    def test_fails_silently(self):
        def broken():
            raise RuntimeError("desk down")
        self.assertEqual(self.seeds(broken, static(A)).pick(), A.text)
        self.assertIsNone(self.seeds(broken).pick())
        self.assertEqual(self.seeds().note(self.seeds().pick()), "")
        self.state.parent.chmod(0o500)  # can't save: still a seed
        self.addCleanup(self.state.parent.chmod, 0o700)
        self.assertEqual(self.seeds(static(B)).pick(), B.text)

    def test_a_broken_state_file_is_ignored(self):
        self.state.write_text("{not json")
        self.assertEqual(self.seeds(static(A)).pick(), A.text)

    def test_a_pick_never_waits_for_the_sources(self):
        gate = threading.Event()

        def slow():
            gate.wait(5)
            return [A]
        s = gs.GreetingSeeds([slow], self.state, clock=lambda: self.t)
        self.assertIsNone(s.pick())  # nothing gathered yet: no seed now, gathering starts
        gate.set()
        s.wait_refreshed(5)
        self.assertEqual(s.pick(), A.text)

    def test_weighted_toward_progress(self):
        task = gs.Seed("t", "a task", gs.TASK_WEIGHT)
        win = gs.Seed("j", "a win", gs.JOURNAL_WEIGHT)
        n = 0
        for i in range(200):
            s = gs.GreetingSeeds([static(task, win)], self.dir / f"s{i}.json", rng=random.Random(i))
            s.refresh()
            n += s.pick() == "a win"
        self.assertGreater(n, 140)

    def test_hello_built_twice_is_one_seed(self):
        s = self.seeds(static(A, B))
        once = s.pick("hello")
        self.assertEqual(s.pick("hello"), once)  # hello_with_news builds the hello twice
        self.assertNotEqual(s.pick("text"), once)
        self.t += 60
        self.assertIsNone(s.pick("hello"))  # a later hello takes a new one: none left

    def test_note(self):
        s = self.seeds(static(A))
        self.assertEqual(s.note(A.text),
                         "\n\n[For your greeting, a real thing you could mention, or not: "
                         "Fifi passed her health check]")
        self.assertEqual(s.note(None), "")

    def test_first_turn_only_and_only_a_greeting(self):
        s = self.seeds(static(A, B))
        self.assertIn("For your greeting", s.first_turn("hi there bud"))
        self.assertEqual(s.first_turn("hey bud"), "")  # once a session
        s = self.seeds(static(A, B))
        self.assertEqual(s.first_turn("turn on the lamp"), "")
        self.assertEqual(s.first_turn("hey"), "")  # the first turn has passed
        for said in ("morning", "Good evening, Appy.", "hey appy", "Hello?", "yo", "evening bud"):
            self.t += 4 * 86400  # A is free again
            self.assertIn("For your greeting", self.seeds(static(A)).first_turn(said), said)


class HelloTests(unittest.TestCase):
    def setUp(self):
        capture_stdout(self)
        self.s = gs.GreetingSeeds([static(A, B)], Path(tempfile.mkdtemp()) / "s.json",
                                  rng=random.Random(3))
        self.s.refresh()
        gs.install(self.s)
        self.addCleanup(gs.install, None)

    def test_hello_gets_a_seed(self):
        text = hello_turn(None, True, "desk", "banter", 21)
        self.assertRegex(text, r"Something real you could mention, or not: "
                               r"(Fifi passed her health check|he likes apples)\.$")
        self.assertIn("Greet him in one short line", text)

    def test_no_seed_for_a_quick_trip_or_off_banter(self):
        self.assertNotIn("could mention", hello_turn(40, False, "desk", "banter", 15))
        self.assertIsNone(hello_turn(600, False, "desk", "focus", 15))

    def test_hello_with_news_uses_one_seed(self):
        text = hello_with_news(600, False, "desk", "banter", 15, lambda: "the print finished")
        self.assertIn("Also tell him: the print finished.", text)
        self.assertIn("could mention", text)
        self.assertIsNotNone(self.s.pick("text"))  # the other seed is still there

    def test_without_seeds_the_hello_is_unchanged(self):
        gs.install(None)
        self.assertTrue(hello_turn(None, True, "desk", "banter", 21).endswith("something is due soon."))


if __name__ == "__main__":
    unittest.main()
