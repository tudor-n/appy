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
    return [s.render(TODAY) for s in seeds]


class SourceTests(unittest.TestCase):
    def test_journal_days_are_counted_when_picked(self):
        seed = next(s for s in gs.journal_seeds(Desk(), TODAY) if "Health check" in s.text)
        self.assertIn("yesterday", seed.render(TODAY))
        self.assertIn("3 days ago", seed.render(date(2026, 12, 11)))  # a hello days later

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
        weights = {s.render(TODAY).split(": ", 1)[1]: s.weight for s in seeds}
        self.assertGreater(weights["Health check passed; no damage detected from the fall"],
                           weights["Moved the sensor to the left arch"])  # wins first

    def test_a_settled_journal_line_is_no_seed(self):
        key = "journal:fifi:moved the sensor to the left arch."
        everything = gs.journal_seeds(Desk(), TODAY)
        self.assertIn(key, [s.key for s in everything])
        self.assertEqual(gs.journal_seeds(Desk(), TODAY, frozenset({key})),
                         [s for s in everything if s.key != key])
        self.assertEqual(gs.journal_seeds(Desk(), TODAY, frozenset()), everything)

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

    def test_his_private_life_is_never_small_talk(self):
        found = gs.memory_seeds({"core": "- Tudor's girlfriend, Maria, has been with him for two years.\n"
                                         "- Maria likes sushi.\n- He drives a W124.\n- His father had surgery.",
                                 "index": "maria | Maria | birthday ideas | 2026\ncar | Car | a W124 | 2026"})
        self.assertEqual([s.key for s in found], ["memory:he drives a w124.", "note:car"])

    def test_whoever_he_loves_is_private_on_every_line(self):
        for line in ("Maria is Tudor's girlfriend.", "Girlfriend: Maria", "His girlfriend's name is Maria"):
            found = gs.memory_seeds({"core": f"- {line}\n- maria likes sushi.\n- He drives a W124.", "index": ""})
            self.assertEqual([s.key for s in found], ["memory:he drives a w124."], line)
        found = gs.memory_seeds({"core": "- He is in love.\n- Went to the hospital.\n- His grandpa passed away.", "index": ""})
        self.assertEqual(found, [])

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
        self.assertIn("already checked", seeds[0].text)  # so the model doesn't call get_weather
        self.assertIsNotNone(seeds[0].fresh_s)  # weather goes stale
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
        self.day = TODAY

    def seeds(self, *sources, refresh=True):
        s = gs.GreetingSeeds(list(sources), self.state, clock=lambda: self.t, rng=random.Random(1),
                             today=lambda: self.day)
        if refresh:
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

    def test_the_state_file_keeps_no_text(self):
        secret = gs.Seed("memory:tudor's girlfriend maria", "Maria, 2.5 years", 1)
        self.seeds(static(secret)).pick()
        saved = self.state.read_text()
        self.assertNotIn("maria", saved.lower())
        self.assertEqual(len(json.loads(saved)), 1)
        self.assertEqual([p.name for p in self.dir.iterdir()], ["greeting_seeds.json"])  # no temp left

    def test_fails_silently(self):
        def broken():
            raise RuntimeError("desk down")
        self.assertEqual(self.seeds(broken, static(A)).pick(), A.text)
        self.assertIsNone(self.seeds(broken).pick())
        self.assertEqual(gs.note(None), "")
        self.state.parent.chmod(0o500)  # can't save: still a seed
        self.addCleanup(self.state.parent.chmod, 0o700)
        self.assertEqual(self.seeds(static(B)).pick(), B.text)

    def test_a_broken_state_file_is_ignored(self):
        self.state.write_text("{not json")
        self.assertEqual(self.seeds(static(A)).pick(), A.text)

    def test_a_rest_is_30_days_for_greetings_and_openers(self):
        s = self.seeds(static(A))
        s.rest("a")
        self.t += 29 * 86400
        self.assertFalse(s.is_fresh("a"))
        self.assertIsNone(s.pick())
        self.assertTrue(s.is_fresh("b"))
        self.t += 2 * 86400
        self.assertTrue(s.is_fresh("a"))
        self.assertEqual(s.pick(), A.text)

    def test_a_rest_survives_a_restart_and_the_3_day_pruning(self):
        s = self.seeds(static(A, B))
        s.rest("a")
        self.t += 5 * 86400
        s.use("c")
        self.assertEqual(s.pick(), B.text)
        self.t += 86400
        again = self.seeds(static(A))
        self.assertFalse(again.is_fresh("a"))
        self.assertIsNone(again.pick())
        self.assertFalse(again.is_fresh("b"))  # the cooldown is kept beside it
        self.t += 25 * 86400
        again.use("c")
        self.assertNotIn("rest", json.loads(self.state.read_text()))  # over: not kept for ever

    def test_an_old_state_file_has_no_rest(self):
        self.state.write_text(json.dumps({gs._hash("a"): self.t - 86400}))
        s = self.seeds(static(A, B))
        self.assertFalse(s.is_fresh("a"))
        self.assertTrue(s.is_fresh("b"))
        s.rest("b")
        self.assertFalse(self.seeds().is_fresh("a"))
        self.assertFalse(self.seeds().is_fresh("b"))

    def test_a_broken_rest_costs_only_itself(self):
        a, b, c = (gs._hash(k) for k in "abc")
        for rest in ({a: "soon", b: None, c: self.t}, {a: [1], b: float("nan"), c: self.t}):
            self.state.write_text(json.dumps({c: self.t, "rest": rest}))
            s = self.seeds()
            self.assertEqual([s.is_fresh(k) for k in "abc"], [True, True, False])
        for rest in (None, [], "x", 5):
            self.state.write_text(json.dumps({c: self.t, "rest": rest}))
            s = self.seeds()
            self.assertEqual([s.is_fresh(k) for k in "abc"], [True, True, False])

    def test_a_clock_set_back_never_rests_for_ever(self):
        s = self.seeds()
        s.rest("a")
        self.t -= 3600
        self.assertFalse(s.is_fresh("a"))  # a small step back loses nothing
        self.t -= 365 * 86400              # it was a year ahead when he answered
        self.assertTrue(s.is_fresh("a"))
        s.use("b")
        self.t -= 365 * 86400
        self.assertTrue(s.is_fresh("b"))

    def test_rests_from_many_threads_are_all_saved(self):
        s = self.seeds()
        threads = [threading.Thread(target=(s.rest if n % 2 else s.use), args=(f"k{n}",))
                   for n in range(40)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        again = self.seeds()
        self.assertEqual([n for n in range(40) if again.is_fresh(f"k{n}")], [])

    def test_a_pick_never_waits_for_the_sources(self):
        gate = threading.Event()

        def slow():
            gate.wait(5)
            return [A]
        s = self.seeds(slow, refresh=False)
        self.assertIsNone(s.pick())  # nothing gathered yet: no seed now, gathering starts
        gate.set()
        s.wait_refreshed(5)
        self.assertEqual(s.pick(), A.text)

    def test_stale_gathering_drops_what_goes_stale_and_gathers_again(self):
        weather = gs.Seed("weather:2026-12-09", "the weather, already checked: -2 °C, light snow",
                          1, fresh_s=gs.WEATHER_FRESH_S)
        calls = []

        def source():
            calls.append(self.t)
            return [weather]
        s = self.seeds(source)
        self.t += gs.WEATHER_FRESH_S + 60  # hours later, the gathering wasn't redone (Mac down…)
        self.assertIsNone(s.pick())  # not an old forecast
        s.wait_refreshed(5)
        self.assertEqual(len(calls), 2)  # and it gathers again in the background

    def test_keeps_gathering_in_the_background(self):
        n = []
        s = self.seeds(lambda: n.append(1) or [A], refresh=False)
        s.start(every_s=0.01)
        self.addCleanup(s.stop)
        for _ in range(200):
            if len(n) >= 3:
                break
            threading.Event().wait(0.01)
        self.assertGreaterEqual(len(n), 3)

    def test_a_forgotten_fact_is_gone_after_the_next_gathering(self):
        current = {"core": "- Tudor likes apples."}
        s = self.seeds(lambda: gs.memory_seeds(current))
        current["core"] = ""  # memory_forget
        s.refresh()
        self.assertIsNone(s.pick())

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

    def test_note_and_split(self):
        note = gs.note(A.text)
        self.assertEqual(note, "[For your greeting, a real thing you could mention, or not: "
                               "Fifi passed her health check]")
        self.assertEqual(gs.split_note("[presence] Greet him.\n\n" + note), ("[presence] Greet him.", note))
        self.assertEqual(gs.split_note("[presence] Greet him."), ("[presence] Greet him.", ""))

    def test_first_turn_only_and_only_a_greeting(self):
        s = self.seeds(static(A, B))
        self.assertIn("For your greeting", s.first_turn("hi there bud"))
        self.assertEqual(s.first_turn("hey bud"), "")  # once a session
        s = self.seeds(static(A, B))
        self.assertEqual(s.first_turn("turn on the lamp"), "")
        self.assertEqual(s.first_turn("hey"), "")  # the first turn has passed

    def test_only_a_whole_greeting_gets_a_seed(self):
        for said in ("morning", "Good evening, Appy.", "hey appy", "Hello?", "yo", "evening bud",
                     "hi there bud", "hey, what's up?", "Morning, Appy! How's it going?", "I'm back"):
            self.assertTrue(gs.is_greeting(said), said)
        for said in ("Hey Appy, turn off the lights", "hey, what's the weather?", "morning, play some jazz",
                     "turn on the lamp", "", "good", "hey what time is it", "evening plans?"):
            self.assertFalse(gs.is_greeting(said), said)


class StartTests(unittest.TestCase):
    """What main.py starts asks which lines are settled once per gathering."""

    def gather(self, desk, settled):
        capture_stdout(self)
        self.addCleanup(gs.install, None)
        s = gs.start(desk, None, lambda: json.dumps(CALM), Path(tempfile.mkdtemp()) / "s.json",
                     today=lambda: TODAY, settled=settled)
        self.addCleanup(s.stop)
        self.assertTrue(s.wait_refreshed(5))
        return {x.key for x in s._seeds}

    def test_settled_lines_are_left_out(self):
        key, asked = "journal:fifi:moved the sensor to the left arch.", []
        self.assertIn(key, self.gather(Desk(), None))
        got = self.gather(Desk(), lambda: asked.append(1) or frozenset({key}))
        self.assertNotIn(key, got)
        self.assertIn("journal:fifi:health check passed; no damage detected from the fall.", got)
        self.assertEqual(len(asked), 1)

    def test_no_desk_or_no_projects_yet_asks_nothing(self):
        # the Mac's away: his first hello doesn't wait for one more call to time out
        empty, asked = Desk(), []
        empty.projects = lambda: []
        for desk in (None, empty):
            self.gather(desk, lambda: asked.append(1) or frozenset())
        self.assertEqual(asked, [])


class HelloTests(unittest.TestCase):
    def setUp(self):
        capture_stdout(self)
        self.s = gs.GreetingSeeds([static(A, B)], Path(tempfile.mkdtemp()) / "s.json",
                                  rng=random.Random(3))
        self.s.refresh()
        gs.install(self.s)
        self.addCleanup(gs.install, None)

    def test_hello_gets_a_seed_as_a_separate_note(self):
        text = hello_turn(600, "desk", "banter", 21)
        body, note = gs.split_note(text)
        self.assertRegex(note, r"^\[For your greeting, a real thing you could mention, or not: "
                               r"(Fifi passed her health check|he likes apples)\]$")
        self.assertTrue(body.endswith("Don't call him by name."))

    def test_no_seed_for_a_quick_trip_or_off_banter(self):
        self.assertNotIn("could mention", hello_turn(40, "desk", "banter", 15))
        self.assertIsNone(hello_turn(600, "desk", "focus", 15))

    def test_hello_with_news_uses_one_seed(self):
        text = hello_with_news(600, "desk", "banter", 15, lambda: "the print finished")
        self.assertIn("Also tell him: the print finished.", text)
        self.assertIn("could mention", text)
        self.assertIsNotNone(self.s.pick("text"))  # the other seed is still there

    def test_without_seeds_the_hello_is_unchanged(self):
        gs.install(None)
        self.assertTrue(hello_turn(600, "desk", "banter", 21).endswith("Don't call him by name."))
        self.assertEqual(gs.fill_later("[presence] Greet him."), "[presence] Greet him.")


class EarlyHelloTests(unittest.TestCase):
    """Seen live 11 Dec: the camera saw Tudor in Appy's first second, before main.py had
    made the seeds, so the first hello of the day had none ("Still at the desk after all
    this time?"). A hello built before the seeds are in is filled at its turn."""

    def setUp(self):
        capture_stdout(self)
        self.addCleanup(gs.install, None)
        self.addCleanup(gs.expect, False)
        self.gathered = threading.Event()

    def seeds(self):
        def slow():  # the first gathering: desk, memory and the weather over the network
            self.gathered.wait(5)
            return [A]
        return gs.GreetingSeeds([slow], Path(tempfile.mkdtemp()) / "s.json", rng=random.Random(3))

    def test_a_hello_before_the_seeds_exist_gets_one_at_its_turn(self):
        gs.expect()  # main.py, before presence starts
        text = hello_turn(600, "desk", "banter", 15)
        self.assertNotIn("could mention", text)
        s = self.seeds()
        gs.install(s)
        s.refresh_async()
        threading.Timer(0.05, self.gathered.set).start()
        body, note = gs.split_note(gs.fill_later(text, wait_s=2))
        self.assertTrue(body.endswith("Don't call him by name."))
        self.assertIn("Fifi passed her health check", note)

    def test_a_hello_while_the_first_gathering_runs_waits_for_it_at_its_turn(self):
        gs.expect()
        s = self.seeds()
        gs.install(s)
        s.refresh_async()
        text = hello_turn(600, "desk", "banter", 15)  # the camera's thread: no waiting
        self.gathered.set()
        self.assertIn("Fifi passed her health check", gs.fill_later(text, wait_s=2))

    def test_a_gathering_that_takes_too_long_leaves_the_hello_without_a_seed(self):
        gs.expect()
        text = hello_turn(600, "desk", "banter", 15)
        gs.install(self.seeds())  # never gathered
        filled = gs.fill_later(text, wait_s=0.01)
        self.assertTrue(filled.endswith("Don't call him by name."), filled)
        self.gathered.set()

    def test_other_turns_are_left_alone(self):
        gs.expect()
        for text in ("[presence] Tudor just came back.", "turn on the lamp", ""):
            self.assertEqual(gs.fill_later(text, wait_s=0), text)


class AgentHintTests(unittest.TestCase):
    """The seed rides along after the message, where the note and spec attachers don't see it
    (a journal seed naming Fifi attached her whole spec, ~600 tokens)."""

    def test_hint_is_seen_by_the_model_not_the_attachers(self):
        from tests.test_agent import make_agent, run_quietly
        from tests.fakes import text_chunk

        class Attacher:
            seen = []

            def attach(self, text):
                self.seen.append(text)
                return "", []

            def release(self, slugs):
                pass

        att = Attacher()
        agent, client, _, _ = make_agent([[text_chunk("ok")]], note_attacher=att)
        hint = gs.note("from his Fifi journal, yesterday: Health check passed")
        run_quietly(agent, "hey bud", stamp="[9:10 PM]", hint=hint)
        self.assertEqual(att.seen, ["hey bud"])
        sent = [m for m in client.calls[0]["messages"] if m["role"] == "user"][-1]["content"]
        self.assertEqual(sent, "[9:10 PM] hey bud\n\n" + hint)

    def test_the_hint_leaves_the_history_after_its_turn(self):
        # mock-main QA run: kept in the history, a journal seed ("from his Fifi journal, 3 days
        # ago: ...") made Gemma answer the later "journal for fifi: reflowed two joints" with
        # "I've added that to the Fifi journal" and no call: filed 3/8 with the seed, 8/8 without
        from tests.test_agent import make_agent, run_quietly
        from tests.fakes import text_chunk

        agent, client, _, _ = make_agent([[text_chunk("Evening.")], [text_chunk("Sure.")]])
        hint = gs.note("from his Fifi journal, 3 days ago: Reprinting the encoder discs")
        run_quietly(agent, "hey bud", stamp="[9:10 PM]", hint=hint)
        users = [m["content"] for m in agent.messages if m["role"] == "user"]
        self.assertEqual(users, ["[9:10 PM] hey bud"])
        run_quietly(agent, "journal for fifi: reflowed two joints")
        sent = [m["content"] for m in client.calls[1]["messages"] if m["role"] == "user"]
        self.assertFalse(any("Fifi journal" in c for c in sent))

    def test_a_question_back_after_a_weather_greeting_calls_get_weather(self):
        import tools
        from tests.test_agent import make_agent, run_quietly
        from tests.fakes import text_chunk

        for said, calls in (("what's it reading?", ["get_weather"]), ("pretty good, you?", [])):
            ran = []
            agent, _, _, _ = make_agent([[text_chunk("Evening, sir. Light snow out there.")]]
                                        + [[text_chunk("Two degrees.")] for _ in range(3)],
                                        run_tool=lambda name, args: ran.append(name) or "{}")
            seed = gs.weather_seeds(lambda: json.dumps(SNOWY), TODAY)[0]
            run_quietly(agent, "hey bud", hint=gs.note(seed.render(TODAY)))
            run_quietly(agent, said, force=tools.forced_call(said, agent.recent_tools,
                                                             last_reply=agent.last_reply()))
            self.assertEqual(ran, calls, said)

    def test_a_rolled_back_turn_with_a_hint_leaves_nothing(self):
        from tests.test_agent import make_agent, run_quietly

        agent, _, _, _ = make_agent([ConnectionError("down")])
        run_quietly(agent, "hey bud", hint=gs.note("something you know: x"))
        self.assertEqual([m for m in agent.messages if m["role"] == "user"], [])


if __name__ == "__main__":
    unittest.main()
