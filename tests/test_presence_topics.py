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



class LooseEndTopicsTests(unittest.TestCase):
    """Appy 4.4 PR 4: the Mac's loose ends (GET /desk/threads) as opener topics."""

    THREADS = [
        {"id": "aaa", "project": "fifi", "source": "journal", "date": "2026-12-06",
         "line": "Tends to drive a bit to the side; need to look into a software fix.",
         "status": "open", "evidence": None, "asked_at": None},
        {"id": "bbb", "project": "dummy", "source": "task:t-9c5e", "date": None,
         "line": "Look into Dummy's hearing and glare issues", "status": "maybe_done",
         "evidence": "Glare issues are mostly resolved after the two merged PRs.",
         "asked_at": None},
    ]

    class Client:
        def __init__(self, threads):
            self._threads = threads

        def threads(self):
            if isinstance(self._threads, Exception):
                raise self._threads
            return self._threads

    def test_threads_become_topics(self):
        found = {t.key: t for t in tp.loose_end_topics(self.Client(self.THREADS), TODAY)}
        drift, glare = found["thread:aaa"], found["thread:bbb"]
        self.assertEqual(drift.kind, "loose_end")
        self.assertEqual(drift.day, date(2026, 12, 6))
        self.assertIn("drive a bit to the side", drift.render(TODAY))
        self.assertIn("Fifi journal, 6 days ago", drift.render(TODAY))
        self.assertIn("open task", glare.text)
        self.assertIn("Glare issues are mostly resolved", glare.text)
        self.assertEqual(glare.data["source"], "task:t-9c5e")  # for loose_ends.LooseEnds

    def test_mac_down_or_old_service_is_nothing(self):
        self.assertEqual(tp.loose_end_topics(self.Client(None), TODAY), [])
        self.assertEqual(tp.loose_end_topics(self.Client([]), TODAY), [])

    def test_asked_on_the_mac_lately_is_left_alone(self):
        import time
        asked = [dict(self.THREADS[0], asked_at=time.time() - 3600)]
        self.assertEqual(tp.loose_end_topics(self.Client(asked), TODAY), [])

    def test_old_journal_loose_ends_still_count(self):
        # a 30-day window is for moments; an unfixed bug from two months ago is still open
        old = [dict(self.THREADS[0], date="2026-10-01")]
        topics = tp.OpenerTopics(None, {"loose_end": lambda: tp.loose_end_topics(
            self.Client(old), TODAY)}, today=lambda: TODAY)
        topics.refresh()
        self.assertEqual(topics.kinds(), ["loose_end"])

    def test_a_loose_end_said_lately_under_another_key_waits(self):
        # review: the greeting brought up task t-9c5e, then an opener asked about it again
        topics = tp.OpenerTopics(None, {"loose_end": lambda: tp.loose_end_topics(
            self.Client(self.THREADS), TODAY)}, today=lambda: TODAY)
        topics.refresh()
        topics._own_used["task:t-9c5e"] = topics._clock()
        topics._own_used["journal:fifi:tends to drive a bit to the side; need to look into a "
                         "software fix."] = topics._clock()
        self.assertEqual(topics.kinds(), [])

    def test_picking_a_loose_end_uses_its_aliases(self):
        topics = tp.OpenerTopics(None, {"loose_end": lambda: tp.loose_end_topics(
            self.Client(self.THREADS[1:]), TODAY)}, today=lambda: TODAY)
        topics.refresh()
        topics.pick("loose_end")
        self.assertIn("task:t-9c5e", topics._own_used)

    def test_too_new_loose_ends_wait(self):
        import time
        new = [dict(self.THREADS[1], first_seen=time.time() - 3600)]
        self.assertEqual(tp.loose_end_topics(self.Client(new), TODAY), [])
        old = [dict(self.THREADS[1], first_seen=time.time() - 3 * 86400)]
        self.assertEqual(len(tp.loose_end_topics(self.Client(old), TODAY)), 1)

    def test_maybe_done_names_where_the_evidence_is(self):
        note = [dict(self.THREADS[1], evidence_source="note")]
        topic = tp.loose_end_topics(self.Client(note), TODAY)[0]
        self.assertIn("his Dummy notes say", topic.text)

    def test_pick_prefers_when_asked(self):
        topics = tp.OpenerTopics(None, {"loose_end": lambda: tp.loose_end_topics(
            self.Client(self.THREADS), TODAY)}, today=lambda: TODAY, rng=random.Random(1))
        topics.refresh()
        picked = topics.pick("loose_end", prefer=lambda t: t.data["project"] == "dummy")
        self.assertEqual(picked.key, "thread:bbb")
        # nothing preferred left: any fresh one
        picked = topics.pick("loose_end", prefer=lambda t: t.data["project"] == "dummy")
        self.assertEqual(picked.key, "thread:aaa")


class AnsweredTests(unittest.TestCase):
    """An opener he answered: its topic rests for 30 days."""
    LINE = "Glued  the mast back on."
    KEYS = ("thread:m1", gs.line_key("journal", "rover", LINE))

    def setUp(self):
        self.wall, self.t = 1_000_000.0, 500.0
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.seeds = gs.GreetingSeeds([], Path(self.dir.name) / "seeds.json", clock=lambda: self.wall)
        self.answered = tp.Answered(self.seeds, clock=lambda: self.t)
        self.topic = tp.Topic(self.KEYS[0], "loose_end", "the mast", aliases=self.KEYS[1:])

    def rests(self):
        found = {not self.seeds.is_fresh(key) for key in self.KEYS}
        self.assertEqual(len(found), 1)  # all of its keys, or none
        return found.pop()

    def test_an_answer_rests_every_key_for_30_days(self):
        self.answered.said(self.topic)
        self.t += 100
        self.answered.turn_done("voice", ())
        self.wall += 29 * 86400
        self.assertTrue(self.rests())
        self.wall += 2 * 86400
        self.assertFalse(self.rests())

    def test_the_greeting_seed_of_the_same_line_rests_too(self):
        self.answered.said(self.topic)
        self.answered.turn_done("text", ())
        self.wall += 10 * 86400
        self.assertFalse(self.seeds.is_fresh(gs.line_key("journal", "rover", "glued the mast back on.")))

    def test_only_the_desks_tools_go_with_an_answer(self):
        for tools, rests in ((["play_music"], False), (["desk", "play_music"], False),
                             (["desk_add"], True), (["desk", "desk_add"], True)):
            self.setUp()
            self.answered.said(self.topic)
            self.answered.turn_done("voice", tools)
            self.assertEqual(self.rests(), rests, tools)

    def test_too_late_is_no_answer(self):
        self.answered.said(self.topic)
        self.t += 181
        self.answered.turn_done("voice", ())
        self.assertFalse(self.rests())

    def test_it_counts_when_he_spoke_not_when_the_reply_was_over(self):
        self.answered.said(self.topic)
        self.t += 200
        self.answered.turn_done("voice", (), at=self.t - 30)
        self.assertTrue(self.rests())

    def test_only_his_next_turn_can_answer(self):
        for between in (("proactive", ()), ("robot", ()), ("bye", ()), ("voice", ["play_music"])):
            self.setUp()
            self.answered.said(self.topic)
            self.answered.turn_done(*between)
            self.answered.turn_done("voice", ())
            self.assertFalse(self.rests(), between)
        self.setUp()
        self.answered.said(self.topic)
        self.answered.not_an_answer()  # a line done in code
        self.answered.turn_done("voice", ())
        self.assertFalse(self.rests())

    def test_a_line_that_came_in_before_the_opener_was_over_is_no_answer(self):
        self.answered.said(self.topic)
        self.answered.turn_done("text", (), at=self.t - 1)
        self.assertFalse(self.rests())
        self.answered.turn_done("text", ())  # the next one follows Appy's reply to that
        self.assertFalse(self.rests())

    def test_an_idea_and_the_loose_end_on_its_line_are_one_thing(self):
        for line in ("A second seat would be nice.", RoverClient.LONG):  # LONG is cut short when said
            class Client(RoverClient):
                PARTS = {"spec": "", "journal": "", "notes": f"- 2026-12-02 · {line}"}
            loose = [{"id": "l1", "project": "rover", "source": "note", "date": "2026-12-02", "line": line,
                      "status": "open", "evidence": None, "asked_at": None}]
            client = LooseEndTopicsTests.Client(loose)
            for first, other in (("idea", "loose_end"), ("loose_end", "idea")):
                self.setUp()
                topics = tp.OpenerTopics(self.seeds, {
                    "idea": lambda: tp.idea_topics(RoverDesk(Client()), TODAY),
                    "loose_end": lambda: tp.loose_end_topics(client, TODAY)}, today=lambda: TODAY)
                topics.refresh()
                self.assertEqual(sorted(topics.kinds()), ["idea", "loose_end"])
                topic = topics.pick(first)
                self.assertNotIn(other, topics.kinds())  # the 3 days
                self.answered.said(topic)
                self.answered.turn_done("voice", ())
                self.wall += 29 * 86400
                self.assertEqual(topics.kinds(), [])     # the 30
                self.wall += 2 * 86400
                self.assertEqual(sorted(topics.kinds()), ["idea", "loose_end"])

    def test_nothing_said_nothing_rests(self):
        self.answered.turn_done("voice", ())
        self.assertFalse(self.rests())
        tp.Answered(None).said(self.topic)


class RoverClient:
    """An invented desk whose Mac says which lines are settled."""

    LONG = "The charging dock should sit by the window " + "so the cable reaches the outlet " * 8 + "."
    PARTS = {
        "journal": "## 2026-12-10\n- Swapped the left wheel and the first lap worked.\n"
                   "- Installed the bumper.",
        "notes": "- 2026-12-05 · A camera mast would be nice.\n- 2026-12-04 · Glued the  antenna on.\n"
                 f"- 2026-12-03 · {LONG}\n- 2026-12-02 · A second seat would be nice.",
        "spec": "# Rover\n- Wheels: TPU\n- Arm: will be aluminium\n- Lidar: planned\n"
                "- Later: a trailer\n## Roadmap\n- Mast: carbon"}
    WIN = "Swapped the left wheel and the first lap worked."

    def __init__(self, settled=None, threads=()):
        self.answer, self.loose, self.asked = settled, list(threads), 0

    def read(self, project, part):
        return json.dumps({"text": self.PARTS[part]})

    def settled(self):
        self.asked += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def threads(self):
        return self.loose


class RoverDesk:
    def __init__(self, client):
        self.client = client

    def projects(self):
        return [{"slug": "rover", "title": "Rover", "changed": "2026-12-10"}]


def settled(source, line, project="rover"):
    return {"project": project, "source": source, "line": line, "evidence": "Done.",
            "evidence_source": "journal"}


class SettledTests(unittest.TestCase):
    """What a later line or a release settled isn't brought up as if it were still to come."""

    THREADS = [{"id": "aaa", "project": "rover", "source": "note", "date": "2026-12-05",
                "line": "A camera mast would be nice.", "status": "open"}]

    def everything(self, client):
        desk, keys = RoverDesk(client), tp.settled_keys(client)
        return (tp.moment_topics(desk, TODAY) + tp.follow_up_topics(desk, TODAY, keys)
                + tp.idea_topics(desk, TODAY, keys) + tp.loose_end_topics(client, TODAY, keys))

    def found(self, *lines):
        return self.everything(RoverClient(list(lines), self.THREADS))

    def test_the_keys_are_the_topics_own(self):
        keys = tp.settled_keys(RoverClient([settled("journal", "Installed the bumper."),
                                            settled("note", "Glued the  antenna on.")]))
        self.assertLessEqual({"journal:rover:installed the bumper.", "note:rover:glued the antenna on."}, keys)
        topics = {t.key for t in tp.follow_up_topics(RoverDesk(RoverClient()), TODAY)}
        self.assertEqual(len(topics & keys), 2)

    def test_a_settled_note_is_no_idea_follow_up_or_loose_end(self):
        found = self.found(settled("note", "A camera mast would be nice."),
                           settled("note", "Glued the antenna on."))
        self.assertFalse(has(found, "camera mast"))
        self.assertFalse(has(found, "antenna"))
        self.assertTrue(has(found, "second seat"))
        self.assertEqual([t for t in found if t.kind == "loose_end"], [])

    def test_a_settled_win_is_still_a_moment(self):
        found = self.found(settled("journal", RoverClient.WIN))
        self.assertEqual([t.kind for t in found if "left wheel" in t.text], ["moment"])
        self.assertEqual([t.kind for t in self.found() if "left wheel" in t.text], ["moment", "follow_up"])

    def test_a_line_too_long_to_say_whole_is_known(self):
        self.assertTrue(has(self.found(), "charging dock"))
        self.assertFalse(has(self.found(settled("note", RoverClient.LONG)), "charging dock"))

    def test_a_line_written_twice_is_settled_in_both(self):
        # the Mac takes the same words in the notes and the journal, with or without the full
        # stop, as one line, and gives one of them
        for source, line in (("note", "Installed the bumper."), ("journal", "installed the bumper")):
            self.assertFalse(has(self.found(settled(source, line)), "bumper"), line)

    def test_another_projects_line_is_left_alone(self):
        self.assertTrue(has(self.found(settled("note", "A camera mast would be nice.", "boat")), "camera mast"))

    def test_mac_away_none_settled_or_broken_changes_nothing(self):
        capture_stdout(self)
        plain = RoverDesk(RoverClient())
        today = (tp.moment_topics(plain, TODAY) + tp.follow_up_topics(plain, TODAY)
                 + tp.idea_topics(plain, TODAY) + tp.loose_end_topics(RoverClient(None, self.THREADS), TODAY))
        self.assertEqual({t.kind for t in today}, {"moment", "follow_up", "idea", "loose_end"})
        for answer in (None, [], OSError("down"), ["odd"]):
            self.assertEqual(self.everything(RoverClient(answer, self.THREADS)), today, answer)
        self.assertEqual(tp.settled_keys(None), frozenset())

    def test_a_spec_line_is_how_it_is_today(self):
        ideas = texts(tp.idea_topics(RoverDesk(RoverClient()), TODAY))
        self.assertIn("from his Rover spec (how it is today, already in place): Wheels: TPU", ideas)
        for planned in ("Arm: will be aluminium", "Lidar: planned", "Later: a trailer",
                        "Mast: carbon"):  # its heading says so
            self.assertIn(f"from his Rover spec: {planned}", ideas)
        self.assertIn("from his Rover notes: A second seat would be nice", ideas)

    def spec_ideas(self, spec):
        client = RoverClient()
        client.PARTS = {**RoverClient.PARTS, "notes": "", "spec": spec}
        return texts(tp.idea_topics(RoverDesk(client), TODAY))

    def test_a_spec_line_that_isnt_there_yet_isnt_called_in_place(self):
        for line in ("Arm: not built yet", "Cover: not printed yet", "Dock: going to be printed",
                     "Battery: in progress", "Lidar: to be decided", "Mast: maybe carbon", "Next: a trailer",
                     "Arm: we'll use aluminium", "Arm: we\u2019ll use aluminium", "Arm: plans for aluminium",
                     "Speaker: would be nice", "Arm: upcoming", "Arm: yet to come", "Arm: eventually steel",
                     "Arm: might be steel", "Arm: could be steel", "Arm: should be steel", "Idea: a horn",
                     "Goal: 2 m/s", "Arm: TBD", "Arm: steel?", "Arm: pending", "Arm: waiting for parts",
                     "Arm: missing", "Arm: broken", "Arm: needs a motor", "Arm: isn't on",
                     "Camera: coming in v2", "Want: a bigger screen", "Arm: wants a cover"):
            self.assertEqual(self.spec_ideas(f"# Rover\n- {line}"), [f"from his Rover spec: {line}"])
        for line in ("Wheels: TPU", "Battery: 2S LiPo", "Chassis: printed in PETG"):
            self.assertEqual(self.spec_ideas(f"# Rover\n- {line}"),
                             [f"from his Rover spec (how it is today, already in place): {line}"])

    def test_a_planned_heading_covers_its_sub_headings(self):
        for heading in ("## Next steps", "## Plan", "### Future"):
            self.assertEqual(self.spec_ideas(f"# Rover\n{heading}\n- Mast: carbon"),
                             ["from his Rover spec: Mast: carbon"])
        ideas = self.spec_ideas("# Next rover\n- Wheels: TPU\n## Plan\n- Mast: carbon\n### Arm\n- Grip: foam\n"
                                "## Body\n- Lid: oak\n### Future\n- Horn: brass\n### Power\n- Cell: LiPo")
        self.assertEqual([("in place" in i, i.rsplit(": ", 2)[1]) for i in ideas],
                         [(True, "Wheels"), (False, "Mast"), (False, "Grip"), (True, "Lid"),
                          (False, "Horn"), (True, "Cell")])

    def test_a_refresh_asks_once_and_the_next_one_again(self):
        client = RoverClient([settled("note", "A camera mast would be nice.")], self.THREADS)
        topics = tp.build(None, RoverDesk(client), client, lambda: {"core": "- He likes tea."},
                          today=lambda: TODAY)
        self.assertEqual(client.asked, 0)
        topics.refresh()
        self.assertEqual(client.asked, 1)
        self.assertEqual(sorted(topics.kinds()), ["follow_up", "idea", "memory", "moment"])
        client.answer = None  # the Mac's away: as without settled lines
        topics.refresh()
        self.assertEqual(client.asked, 2)
        self.assertIn("loose_end", topics.kinds())

    def test_no_desk_and_no_memory_is_nothing(self):
        topics = tp.build(None, None, None, None, today=lambda: TODAY)
        topics.refresh()
        self.assertEqual(topics.kinds(), [])


if __name__ == "__main__":
    unittest.main()
