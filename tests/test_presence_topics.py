import json
import random
import tempfile
import unittest
from datetime import date
from pathlib import Path

import greeting_seeds as gs
from presence import topics as tp
from tests.fakes import capture_stdout

TODAY = date(2026, 12, 12)

# Real lines from the live desk (12 Dec, the spec's examples), plus a few around them
PARTS = {
    ("fifi", "journal"): "## 2026-12-10\n- Edge run on the table; she didn't fall this time.\n"
                         "## 2026-12-08\n- Fifi fell off the table; diagnostic and desk test run planned.\n"
                         "## 2026-12-06\n- Completed her first test.\n"
                         "- Tends to drive a bit to the side; need to look into a software fix.\n"
                         "- spec: Version jv4.2.0 → jv4.3.3\n"
                         "## 2026-10-01\n- Finally printed the first chassis.",
    ("fifi", "notes"): "- 2026-12-05 · Hot glue holding the sensor modules in place.",
    ("fifi", "spec"): "# Fifi\n- Power: 2S LiPo\n- Wheels: 3D printed TPU",
    ("dummy", "journal"): "## 2026-12-11\n- Voltage drop issue was caused by a cold joint.\n"
                          "- Glare issues are mostly resolved.",
    ("dummy", "notes"): "- 2026-12-04 · Control panel interface built for an old Samsung tablet.",
    ("dummy", "spec"): "# Dummy\n- Brain: Raspberry Pi 5",
}


class Client:
    def read(self, project, part):
        text = PARTS.get((project, part))
        return json.dumps({"project": project, "part": part, "text": text} if text is not None
                          else {"error": "no such project"})


class Desk:
    def __init__(self):
        self.client = Client()

    def projects(self):
        return [{"slug": "fifi", "title": "Fifi", "changed": "2026-12-10"},
                {"slug": "dummy", "title": "Dummy", "changed": "2026-12-11"}]


def texts(topics):
    return [t.render(TODAY) for t in topics]


def has(topics, words):
    return any(words in t.text for t in topics)


class SourceTests(unittest.TestCase):
    def test_a_first_test_is_a_moment(self):
        moments = tp.moment_topics(Desk(), TODAY)
        self.assertTrue(has(moments, "Completed her first test"))
        self.assertFalse(has(moments, "Fifi fell off the table"))  # "planned": a to-do
        self.assertFalse(has(moments, "spec: Version"))
        self.assertFalse(has(moments, "first chassis"))  # older than 30 days
        self.assertTrue(all(t.kind == "moment" for t in moments))
        first = next(t for t in moments if "first test" in t.text)
        self.assertEqual(first.key, "journal:fifi:completed her first test.")
        self.assertIn("6 days ago", first.render(TODAY))

    def test_a_cold_joint_is_a_follow_up(self):
        follow = tp.follow_up_topics(Desk(), TODAY)
        self.assertTrue(has(follow, "caused by a cold joint"))
        self.assertTrue(has(follow, "Hot glue holding"))
        self.assertFalse(has(follow, "software fix"))  # a to-do: nothing was done to ask about
        self.assertFalse(has(follow, "Completed her first test"))
        self.assertIn("note:fifi:hot glue holding the sensor modules in place.",
                      [t.key for t in follow])

    def test_a_samsung_tablet_is_an_idea(self):
        ideas = tp.idea_topics(Desk(), TODAY)
        self.assertTrue(has(ideas, "old Samsung tablet"))
        self.assertTrue(has(ideas, "Wheels: 3D printed TPU"))
        self.assertFalse(has(ideas, "Hot glue"))  # a change: that's a follow-up
        self.assertTrue(all(t.key.startswith("idea:") for t in ideas))
        self.assertFalse(has(tp.moment_topics(Desk(), TODAY), "Samsung"))

    def test_memory_topics_are_the_memory_seeds(self):
        got = tp.memory_topics({"core": "- Tudor lives in Sibiu.\n- Appy is on jv4.2.0.", "index": ""})
        self.assertEqual([(t.key, t.kind) for t in got], [("memory:tudor lives in sibiu.", "memory")])

    def test_no_desk_gives_nothing(self):
        self.assertEqual(tp.moment_topics(None, TODAY), [])
        self.assertEqual(tp.follow_up_topics(None, TODAY), [])
        self.assertEqual(tp.idea_topics(None, TODAY), [])


class OpenerTopicsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = 1_000_000.0
        self.seeds = gs.GreetingSeeds([lambda: gs.journal_seeds(Desk(), TODAY)],
                                      Path(self.tmp.name) / "used.json", clock=lambda: self.t,
                                      rng=random.Random(1), today=lambda: TODAY)

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, sources):
        topics = tp.OpenerTopics(self.seeds, sources, today=lambda: TODAY, rng=random.Random(2))
        topics.refresh()
        return topics

    def test_kinds_with_material(self):
        topics = self.make({"moment": lambda: tp.moment_topics(Desk(), TODAY),
                            "idea": lambda: tp.idea_topics(Desk(), TODAY),
                            "memory": lambda: []})
        self.assertEqual(sorted(topics.kinds()), ["idea", "moment"])

    def test_a_failing_source_adds_nothing(self):
        def broken():
            raise ValueError("Mac down")
        out = capture_stdout(self)
        topics = self.make({"moment": lambda: tp.moment_topics(Desk(), TODAY),
                            "follow_up": broken})
        self.assertIn("Mac down", out.getvalue())
        self.assertEqual(topics.kinds(), ["moment"])

    def test_pick_uses_it_up(self):
        topics = self.make({"idea": lambda: [tp.Topic("idea:x", "idea", "the one idea")]})
        got = topics.pick("idea")
        self.assertEqual(topics.render(got), "the one idea")
        self.assertIsNone(topics.pick("idea"))
        self.assertEqual(topics.kinds(), [])
        self.t += gs.COOLDOWN_S + 1
        self.assertEqual(topics.kinds(), ["idea"])

    def test_the_cooldown_is_shared_with_the_greeting(self):
        topics = self.make({"moment": lambda: tp.moment_topics(Desk(), TODAY)})
        key = "journal:fifi:completed her first test."
        self.assertTrue(self.seeds.is_fresh(key))
        while (t := topics.pick("moment")) is not None and t.key != key:
            pass
        self.assertFalse(self.seeds.is_fresh(key))          # an opener used it: no greeting
        self.seeds.refresh()
        self.assertNotIn("Completed her first test", " ".join(
            filter(None, (self.seeds.pick() for _ in range(10)))))

    def test_a_greeting_seed_is_no_opener(self):
        self.seeds.refresh()
        key = "journal:dummy:voltage drop issue was caused by a cold joint."
        self.seeds.use(key)
        topics = self.make({"follow_up": lambda: tp.follow_up_topics(Desk(), TODAY)})
        picked = [topics.pick("follow_up") for _ in range(5)]
        self.assertNotIn(key, [t.key for t in picked if t])

    def test_without_seeds_it_keeps_its_own_cooldown(self):
        topics = tp.OpenerTopics(None, {"idea": lambda: [tp.Topic("idea:x", "idea", "x")]},
                                 today=lambda: TODAY)
        topics.refresh()
        self.assertIsNotNone(topics.pick("idea"))
        self.assertIsNone(topics.pick("idea"))


if __name__ == "__main__":
    unittest.main()
