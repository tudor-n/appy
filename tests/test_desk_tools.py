import json
import unittest

import tools
from agent import SKIPPED_FORCED_REPLY
from tools import ForcedCall


class FakeView:
    def __init__(self, open_=False):
        self.calls = []
        self.open_ = open_

    def add(self, **fields):
        self.calls.append(("add", fields))
        return json.dumps({"ok": True})

    def run(self, action, **args):
        self.calls.append(("run", action, args))
        return json.dumps({"ok": True})

    def is_open(self):
        return self.open_

    def projects(self):
        return []

    spec = None  # (slug, keys) of the project whose spec the card shows

    def open_spec(self):
        return self.spec


PROJECTS = [{"slug": "dummy", "title": "Dummy robot arm"}, {"slug": "fifi", "title": "Fifi"}]


class DeskToolTests(unittest.TestCase):
    def setUp(self):
        self.view = FakeView()
        tools.set_desk(self.view)
        tools.set_desk_projects(PROJECTS)
        tools.new_turn("remind me to call the dentist")

    def tearDown(self):
        tools.set_desk(None)
        tools.set_desk_projects([])
        tools.new_turn("")

    def forced(self, text):
        return tools.forced_call(text, frozenset())

    def test_forced_add(self):
        for text in ("remind me to call the dentist friday at 10", "Appy, remember to buy milk",
                     "don't let me forget the lab report", "add a task: reprint the wrist sleeve",
                     "put networks homework on my list", "add servos to my to-do list"):
            with self.subTest(text):
                self.assertEqual(self.forced(text), ForcedCall("desk_add", None))

    def test_named_part(self):
        for text, part in (("read the fifi journal", "journal"),
                           ("what's in his notes", "notes"),
                           ("open tasks on fifi", "tasks"),
                           ("her specs", "spec"),
                           ("the journal, yes, the fifi journal", "journal"),
                           ("read the journal and the tasks", None),
                           ("how's fifi", None),
                           ("note that fifi multitasks, respectfully", None),
                           ("", None)):
            with self.subTest(text):
                self.assertEqual(tools.named_part(text), part)

    def test_a_read_without_a_part_takes_the_one_he_named(self):
        tools.new_turn("read the fifi journal")
        tools.desk("read", project="fifi")
        self.assertEqual(self.view.calls[-1][2]["part"], "journal")
        for given in ("spec", "overview"):  # a given part is never replaced
            with self.subTest(given):
                tools.desk("read", project="fifi", part=given)
                self.assertEqual(self.view.calls[-1][2]["part"], given)

    def test_only_a_read_takes_the_named_part(self):
        tools.new_turn("read the fifi journal")
        for action in ("open", "search", "agenda"):
            with self.subTest(action):
                tools.desk(action, project="fifi")
                self.assertIsNone(self.view.calls[-1][2]["part"])
        tools.new_turn("how's fifi")
        tools.desk("read", project="fifi")
        self.assertIsNone(self.view.calls[-1][2]["part"])

    def test_forced_agenda_and_projects(self):
        for text in ("show my tasks", "what do I need to look into?", "what's on my plate",
                     "bring up my to-do list", "what do I need to do today?",
                     "What do I have to do this week, please?", "what do I need to do next?",
                     "what do I need to look into right now", "show my list"):
            with self.subTest(text):
                self.assertEqual(self.forced(text), ForcedCall("desk", {"action": "agenda"}))
        for text in ("bring up the projects", "show me my projects"):
            with self.subTest(text):
                self.assertEqual(self.forced(text), ForcedCall("desk", {"action": "projects"}))

    def test_forced_open(self):
        self.assertEqual(self.forced("bring up dummy"),
                         ForcedCall("desk", {"action": "open", "project": "dummy"}))
        self.assertEqual(self.forced("open Dummy's journal"),
                         ForcedCall("desk", {"action": "open", "project": "dummy",
                                             "part": "journal"}))
        self.assertEqual(self.forced("show me fifi's specs"),
                         ForcedCall("desk", {"action": "open", "project": "fifi", "part": "spec"}))

    def test_forced_open_general_and_open_up(self):
        # live 11 Dec: "open up general tasks" twice; the second got "It's already open.
        # There are no tasks" with no call
        for text, part in (("open up general tasks", "tasks"), ("show me the general tasks", "tasks"),
                           ("bring up general", None), ("open general notes", "notes")):
            with self.subTest(text):
                self.assertEqual(self.forced(text), ForcedCall(
                    "desk", {"action": "open", "project": "general", **({"part": part} if part else {})}))
        self.assertEqual(self.forced("open up dummy"),
                         ForcedCall("desk", {"action": "open", "project": "dummy"}))
        self.assertEqual(self.forced("open up my tasks"), ForcedCall("desk", {"action": "agenda"}))
        for text in ("open up general relativity", "show me general knowledge"):
            with self.subTest(text):
                self.assertIsNone(self.forced(text))

    def test_forced_close_only_when_open(self):
        for text in ("close it", "hide the list", "put it away"):
            with self.subTest(text):
                self.assertIsNone(self.forced(text))
                self.view.open_ = True
                self.assertEqual(self.forced(text), ForcedCall("desk", {"action": "close"}))
                self.view.open_ = False

    def test_remember_project_fact(self):
        self.assertEqual(self.forced("remember that Dummy's wrist servo is an MG996R now"),
                         ForcedCall("desk_add", None))

    def test_remember_a_fact_about_appy_goes_to_the_desk(self):
        # appy has no keywords: it counts as the subject, as for a spec statement
        tools.set_desk_projects(PROJECTS + [{"slug": "appy", "title": "Appy"}])
        tools.set_memory(object())
        try:
            for text in ("remember that Appy is on 4.2", "Appy, remember that Appy is on 4.2",
                         "remember Appy runs on the Mac mini"):
                with self.subTest(text):
                    self.assertEqual(self.forced(text), ForcedCall("desk_add", None))
            for text in ("Appy, remember that I like jazz", "Hey Appy, remember that I like jazz",
                         "remember that I told Appy about jazz"):
                with self.subTest(text):
                    self.assertEqual(self.forced(text).name, "memory_remember")
        finally:
            tools.set_memory(None)

    def test_agenda_needs_the_question_to_end_there(self):
        tools.set_desk_projects(PROJECTS + [{"slug": "appy", "title": "Appy"}])
        for text in ("what do I need to do to get Dummy's wrist working?",
                     "What do I have to do to flash the ESP32 on dummy",
                     "show me the list of songs you played", "show my list of songs",
                     "what do I need to look into for the gripper?"):
            with self.subTest(text):
                call = self.forced(text)
                self.assertNotEqual(call and (call.name, call.fallback_args),
                                    ("desk", {"action": "agenda"}))

    def test_music_is_not_a_desk_add(self):
        for text in ("add this song to my list", "remind me of that song",
                     "put this track on my list", "add the album to my to-do list",
                     "remind me about that artist", "add a task for the playlist"):
            with self.subTest(text):
                self.assertNotEqual(getattr(self.forced(text), "name", None), "desk_add")

    def test_runs_and_weighs_are_fact_verbs(self):
        tools.set_desk_projects(PROJECTS + [{"slug": "workbench", "title": "Workbench"}])
        for text in ("Fifi runs v2 firmware", "the workbench weighs 12 kg"):
            with self.subTest(text):
                self.assertEqual(self.forced(text), ForcedCall("desk_add", None))
        tools.set_memory(object())
        try:
            self.assertEqual(self.forced("remember my cat weighs a ton"),
                             ForcedCall("memory_remember", {"text": "my cat weighs a ton"}))
        finally:
            tools.set_memory(None)

    def test_projects_are_swapped_in_not_changed_in_place(self):
        # forced_call may be iterating the old ones on another thread
        matcher, slugs = tools._desk_matcher, tools._desk_slugs
        tools.set_desk_projects([{"slug": "workbench", "title": "Workbench"}])
        self.assertIn("dummy", matcher)
        self.assertIn("dummy", slugs)
        self.assertEqual(set(tools._desk_slugs), {"workbench"})
        self.assertEqual(tools.known_project("the workbench"), "workbench")

    def test_never_forced(self):
        self.view.open_ = False
        for text in ("bring up the weather", "open the window", "show me how",
                     "I can't remember to eat", "remind me what my PSU is?",
                     "what do I need for the gripper?"):
            with self.subTest(text):
                call = self.forced(text)
                self.assertNotIn(call and call.name, ("desk", "desk_add"))
        self.assertIsNone(self.forced("remember that I like jazz"))

    def test_memory_still_forced_without_project(self):
        tools.set_memory(object())
        try:
            self.assertEqual(self.forced("remember that I like jazz"),
                             ForcedCall("memory_remember", {"text": "I like jazz"}))
        finally:
            tools.set_memory(None)

    def test_desk_off(self):
        tools.set_desk(None)
        self.assertIsNone(self.forced("remind me to call the dentist"))
        for out in (tools.desk_add("task", "x"), tools.desk("agenda")):
            self.assertEqual(json.loads(out), {"error": "the desk isn't set up"})

    def test_known_project_prefers_most_keywords(self):
        tools.set_desk_projects([{"slug": "robot-arm", "title": "Robot arm"},
                                 {"slug": "arm-tracker", "title": "Arm tracker"}])
        self.assertEqual(tools.known_project("the arm tracker"), "arm-tracker")
        self.assertEqual(tools.known_project("ARM"), "robot-arm")  # a tie: the first
        self.assertIsNone(tools.known_project("nothing"))

    def test_schemas(self):
        names = [t["function"]["name"] for t in tools.DESK_TOOL_SCHEMAS]
        self.assertEqual(names, ["desk_add", "desk"])
        by = {t["function"]["name"]: t["function"]["parameters"] for t in tools.DESK_TOOL_SCHEMAS}
        self.assertEqual(by["desk_add"]["properties"]["kind"]["enum"],
                         ["task", "reminder", "note", "spec", "journal"])
        self.assertEqual(by["desk_add"]["required"], ["kind", "text"])
        self.assertEqual(by["desk"]["properties"]["action"]["enum"],
                         ["agenda", "projects", "open", "close", "search", "read", "done",
                          "change", "delete", "rename", "delete_project", "remove_spec"])
        self.assertEqual(by["desk"]["properties"]["part"]["enum"],
                         ["overview", "spec", "tasks", "journal", "notes"])
        self.assertNotIn("said", by["desk_add"]["properties"])
        self.assertEqual(len(tools.TOOL_SCHEMAS + tools.DESK_TOOL_SCHEMAS),
                         len(tools.TOOL_SCHEMAS) + 2)
        remember = next(t for t in tools.MEMORY_TOOL_SCHEMAS
                        if t["function"]["name"] == "memory_remember")
        self.assertIn(" Not for tasks, reminders or project specs: use desk_add.",
                      remember["function"]["description"])

    def test_desk_add_passes_said(self):
        out = tools.run_tool("desk_add", json.dumps({"kind": "reminder", "text": "call", "due": "2026-12-04"}))
        self.assertEqual(json.loads(out), {"ok": True})
        self.assertEqual(self.view.calls,
                         [("add", {"kind": "reminder", "text": "call", "due": "2026-12-04",
                                   "said": "remind me to call the dentist"})])

    def test_desk_routes(self):
        tools.run_tool("desk", json.dumps({"action": "open", "project": "dummy"}))
        action, args = self.view.calls[0][1], self.view.calls[0][2]
        self.assertEqual((action, args["project"], args["part"]), ("open", "dummy", None))

    def test_open_needs_only_a_project_reference(self):
        self.assertEqual(self.forced("show me the weather in Dummy").name, "get_weather")
        self.assertIsNone(self.forced("show me how Dummy's servo works"))
        self.assertEqual(self.forced("bring up dummy"),
                         ForcedCall("desk", {"action": "open", "project": "dummy"}))
        self.assertEqual(self.forced("open Dummy's journal, please"),
                         ForcedCall("desk", {"action": "open", "project": "dummy",
                                             "part": "journal"}))
        self.assertEqual(self.forced("open the dummy project"),
                         ForcedCall("desk", {"action": "open", "project": "dummy"}))

    def test_desk_does_not_shadow_other_forced_calls(self):
        class DJ:
            def riff_state(self):
                return "playing"

            def names_playlist(self, words):
                return False

        tools.set_memory(object())
        tools.set_dj(DJ())
        self.view.open_ = True
        try:
            self.assertEqual(self.forced("forget that I like jazz").name, "memory_forget")
            self.assertEqual(self.forced("play some jazz").name, "play_music")
            self.assertEqual(self.forced("relax, show my tasks"),
                             ForcedCall("desk", {"action": "agenda"}))
            self.assertEqual(self.forced("bring up the weather").name, "get_weather")
        finally:
            tools.set_memory(None)
            tools.set_dj(None)

    def test_a_statement_with_an_exact_value_about_a_project_forces_desk_add(self):
        tools.set_desk_projects(PROJECTS + [{"slug": "appy", "title": "Appy"},
                                            {"slug": "workbench", "title": "Workbench"}])
        for text in ("Dummy's wrist servo is an MG996R now", "Appy is on 4.2",
                     "the workbench uses v2 clamps", "the workbench clamp is printed in PETG",
                     "Dummy's frame is aluminium", "Fifi uses a PCA servo driver"):
            with self.subTest(text):
                self.assertEqual(self.forced(text), ForcedCall("desk_add", None))

    def test_appy_told_his_own_build_forces_desk_add(self):
        # live 11 Dec: "update. you are running on jv4.3.4 now." went to desk change x4,
        # all failing, then "I've updated the version" with no call at all
        tools.set_desk_projects(PROJECTS + [{"slug": "appy", "title": "Appy"}])
        for text in ("update. you are running on jv4.3.4 now.", "you're on jv4.3.4 now",
                     "Hey Appy, you are now running on 4.3.4", "you're running jv4.3.4",
                     "your version is jv4.3.4 now", "btw your model is Gemma 4 26B now",
                     "you're at v4.3.4"):
            with self.subTest(text):
                self.assertEqual(self.forced(text), ForcedCall("desk_add", None))
        for text in ("you're 2 minutes late", "you are on fire today", "you're at 50 percent",
                     "are you on jv4.3.4", "you're on jv4.3.4?", "you are running late",
                     "your joke is 10 out of 10", "your build is broken", "your model is weird"):
            with self.subTest(text):
                self.assertNotEqual(getattr(self.forced(text), "name", None), "desk_add")
        tools.set_desk_projects(PROJECTS)  # no appy project: nothing to file it under
        self.assertIsNone(self.forced("you're on jv4.3.4 now"))

    def test_a_line_of_the_open_spec_forces_desk_add(self):
        # live 11 Dec, with Appy's spec open: "Version  jv4.3.3" got "I've updated the
        # version to jv4.3.4" and no call
        tools.set_desk_projects(PROJECTS + [{"slug": "appy", "title": "Appy"}])
        self.view.spec = ("appy", ["Version", "Model", "Context window"])
        for text in ("Version  jv4.3.3", "version: jv4.3.4", "context window 24k",
                     "Model Gemma 4 26B-A4B"):
            with self.subTest(text):
                self.assertEqual(self.forced(text), ForcedCall("desk_add", None))
        for text in ("version?", "what's the version", "versions are confusing",
                     "the version is wrong, look at it", "Model looks good",
                     "version jv4.3.4 is out, by the way, I tested it all evening long"):
            with self.subTest(text):
                self.assertNotEqual(getattr(self.forced(text), "name", None), "desk_add")
        self.view.spec = None  # the card shows no spec: an ordinary message
        self.assertIsNone(self.forced("Version  jv4.3.3"))

    def test_talk_about_a_projects_progress_isnt_a_spec(self):
        # live 16 Dec: "have" (have to) + "is" (from the next sentence) + "v1" (the milestone)
        # forced desk_add; Gemma rightly skipped it twice, and he heard "That didn't get filed"
        for text in ("hm, i only have to wire the speaker and amp to fifi and then the display when "
                     "it comes in and v1 will be finished. waiting on parts is such a drag though",
                     "v1 of fifi is almost done", "fifi v1 is done", "fifi v1 needs a display",
                     "i have to wire the amp to fifi before v2 ships",
                     "fifi has to be done by v1", "Fifi's on v2 now",
                     "fifi got her PCA board. waiting on the rest is a drag"):
            with self.subTest(text):
                self.assertNotEqual(getattr(self.forced(text), "name", None), "desk_add")

    def test_a_spec_said_among_chat_is_still_filed(self):
        for text in ("Fifi runs v2 firmware", "fifi v1 uses a MAX98357 amp",
                     "fifi's on v2 firmware now, the old one kept dropping the ToF sensors",
                     "fifi's amp is a MAX98357. waiting on parts is such a drag though",
                     "the v2 board on fifi is 12x12 cm", "fifi needs a 2S BMS"):
            with self.subTest(text):
                self.assertEqual(self.forced(text), ForcedCall("desk_add", None))

    def test_asking_to_add_specs_is_no_guess(self):
        for text in ("add specs to fifi: v1 has a speaker and amp",
                     "add a spec to fifi, the display is a 2.8 inch TFT"):
            with self.subTest(text):
                call = self.forced(text)
                self.assertEqual(call, ForcedCall("desk_add", None))
                self.assertFalse(call.guess)
        for text in ("put that in the spec", "update dummy's specs: the wrist is an MG996R",
                     "add to fifi spec that v1 uses a MAX98357 amp", "also add a spec to fifi: speaker is 3W",
                     "can you add the amp to fifi's specs", "add specs to fifi please"):
            with self.subTest(text):
                call = self.forced(text)
                self.assertEqual(call, ForcedCall("desk_add", None))
                self.assertFalse(call.guess)
        for text in ("i'll add specs to fifi later", "should i add specs to fifi?",
                     "i need to update the spec sometime", "we should put that in the spec eventually",
                     "gonna add specs once the parts come"):
            with self.subTest(text):
                self.assertNotEqual(getattr(self.forced(text), "name", None), "desk_add")
        self.assertTrue(self.forced("Fifi runs v2 firmware").guess)  # read as one: a guess

    def test_with_a_spec_open_a_spec_line_files_there_without_the_projects_name(self):
        self.view.spec = ("fifi", ["Motors", "Microcontroller"])
        for text in ("the display is a 2.8 inch TFT", "the amp is a MAX98357", "v1 uses an SG90 servo"):
            with self.subTest(text):
                call = self.forced(text)
                self.assertEqual(call, ForcedCall("desk_add", None))
                self.assertTrue(call.guess)
        for text in ("waiting on parts is such a drag", "is the display a 2.8 inch TFT?",
                     "what's the display, a 2.8 inch TFT", "v1 is almost done"):
            with self.subTest(text):
                self.assertNotEqual(getattr(self.forced(text), "name", None), "desk_add")
        self.view.spec = None  # nothing open: no project, no spec
        self.assertIsNone(self.forced("the display is a 2.8 inch TFT"))

    def test_other_sentences_do_not_force_a_spec(self):
        tools.set_desk_projects(PROJECTS + [{"slug": "appy", "title": "Appy"}])
        for text in ("Hey Appy, I have 2 exams tomorrow.",
                     "Hey Appy, it's 5 degrees outside, should I take a coat.",
                     "Hey Appy, my laptop has 32 GB of RAM.",
                     "Hey Appy, it's my birthday on the 12th.",
                     "Appy, I was up until 3 last night.", "Dummy fell 3 times today",
                     "what's the controller on Dummy?", "is Dummy's servo an MG996R?",
                     "the clamp is printed in PETG", "my laptop has 32 GB of RAM",
                     "Dummy is cute", "hello Appy", "Dummy is OK now", "Fifi is ASAP for me",
                     "my keyboard is aluminium", "fifi is HUGE now", "I love dummy, he's GREAT",
                     "dummy is my BEST project", "Fifi has been running all day, I'm so happy LMAO",
                     "I'm going to work on dummy, the NASA video was cool"):
            with self.subTest(text):  # (the weather word may still force get_weather)
                self.assertNotEqual(getattr(self.forced(text), "name", None), "desk_add")

    def test_a_question_without_a_question_mark_does_not_force_a_spec(self):
        # Speech-to-text often drops the "?": a how-to question is not a spec to file
        tools.set_desk_projects(PROJECTS + [{"slug": "appy", "title": "Appy"}])
        for text in ("What do I have to do to flash the ESP32 on dummy",
                     "how do I wire the MG996R on Dummy",
                     "Hey Appy, can Dummy's servo run at 6 V",
                     "is Dummy's servo an MG996R", "should Appy be on 4.2 by now",
                     "tell me why Dummy's ESP32 has 2 cores",
                     "So what do I have to do to flash the ESP32 on dummy",
                     "And what voltage does Dummy's servo need, 6 V or 5 V",
                     "Um what's the servo on Dummy, an MG996R", "Okay, what's Dummy's servo, MG996R",
                     "Isn't Dummy's servo an MG996R", "Doesn't Dummy run at 6 V",
                     "Has Dummy got an MG996R", "I wonder if Dummy's servo is an MG996R",
                     "any idea if Dummy's servo is an MG996R"):
            with self.subTest(text):
                self.assertIsNone(self.forced(text))

    def test_a_note_for_a_project_goes_to_the_desk_even_a_new_one(self):
        # seen live: with an empty desk, "note for fifi: ..." went to memory as a fact
        tools.set_memory(object())
        try:
            for projects in (PROJECTS, []):
                tools.set_desk_projects(projects)
                for text in ("note for fifi: figure out what's causing the voltage drop",
                             "Appy, note for lumen: try a warmer LED", "note on Dummy: oil the base",
                             "make a note for fifi: bigger wheels"):
                    with self.subTest(text=text, projects=len(projects)):
                        self.assertEqual(self.forced(text).name, "desk_add")
            self.assertEqual(self.forced("note that I like jazz").name, "memory_remember")
            # review: facts about him or people stay memory's
            tools.set_desk_projects(PROJECTS)
            self.assertEqual(self.forced("note on Dummy: oil the base").fallback_args,
                             {"kind": "note", "project": "dummy", "text": "oil the base"})
            for text in ("note about my sister: she's allergic to nuts",
                         "note about Mia: she likes jazz", "note for the record: I hate mushrooms",
                         "note for future reference: my PSU is a Riden",
                         "note on my health: I'm allergic to penicillin",
                         "take a note on Tudor: likes jazz"):
                with self.subTest(text):
                    self.assertNotEqual(getattr(self.forced(text), "name", None), "desk_add")
            self.assertEqual(self.forced("note about fifi: bigger wheels"), ForcedCall(
                "desk_add", {"kind": "note", "project": "fifi", "text": "bigger wheels"}))
            # live: forced, Gemma still said "I've added that" without calling: the args
            # are plain here, so they're the fallback
            # re-review N1: an unknown name may not be a project ("note for Monday: ..."):
            # forced, but the model names the project
            self.assertEqual(self.forced("note for Lumen: brighter LEDs"), ForcedCall("desk_add", None))
            self.assertEqual(self.forced("note for fifi: bigger wheels please").fallback_args["text"],
                             "bigger wheels")
            self.assertEqual(self.forced("note for fifi: oil it now").fallback_args["text"],
                             "oil it now")
            # re-review R2
            for text in ("note for you: I hate mushrooms", "note for yourself: I like jazz",
                         "note for real: I'm tired", "note on this: it's broken",
                         "note for Mia: she likes jazz", "note for Mia: her birthday is in May"):
                with self.subTest(text):
                    self.assertNotEqual(getattr(self.forced(text), "name", None), "desk_add")
        finally:
            tools.set_memory(None)

    def test_marking_something_done(self):
        for text, query in (("mark the servo order as done", "servo order"),
                            ("mark the servo order done", "servo order"),
                            ("Appy, tick off the dentist", "dentist"),
                            ("cross the filament task off", "filament"),
                            ("cross the filament task off my list", "filament"),
                            ("check off networks homework", "networks homework"),
                            ("mark the dentist reminder as complete", "dentist")):
            with self.subTest(text):
                self.assertEqual(self.forced(text),
                                 ForcedCall("desk", {"action": "done", "query": query}))
        self.assertEqual(self.forced("mark it as done"), ForcedCall("desk", None))
        self.assertIsNone(self.forced("did I mark the servo order as done?"))
        self.assertIsNone(tools.desk_call("check the weather"))
        # re-review R1: real requests the first fix stopped forcing
        for text, query in (("mark the servo order as done please", "servo order"),
                            ("mark the servo order as done, thanks", "servo order"),
                            ("mark the servo order as done bud", "servo order"),
                            ("tick off the dentist please", "dentist"),
                            ("mark the call with mom as done", "call with mom"),
                            ("mark the order for servos as done", "order for servos")):
            with self.subTest(text):
                self.assertEqual(self.forced(text),
                                 ForcedCall("desk", {"action": "done", "query": query}))
        for text in ("tick that off", "cross that off", "mark that as done",
                     "mark the first one as done", "mark both as done"):
            with self.subTest(text):
                self.assertEqual(self.forced(text), ForcedCall("desk", None))
        self.assertEqual(self.forced("mark #t-1a2b as done"),
                         ForcedCall("desk", {"action": "done", "id": "t-1a2b"}))
        # review: everyday sentences that matched, one ticking "dent-is-t" off
        for text in ("set a timer for when the pasta is done",
                     "set a reminder for when the laundry is done",
                     "check if the LED strip is off", "check whether the lamp is off",
                     "can you check if the lights are off",
                     "set the volume to 30 when this song is finished",
                     "set focus mode, I'm done chatting", "Mark is done with his exam",
                     "check out this song, it kicks off", "tick tock, my time is off",
                     "mark my words, this is done", "mark the time I'm completely done",
                     # re-review N2
                     "check the LED strip and turn it off", "check the printer and switch it off",
                     "check for updates and turn it off", "check with mom and call her off",
                     "Mark has finished", "Mark just finished", "Mark had finished his exam"):
            with self.subTest(text):
                self.assertIsNone(tools.desk_call(text))

    def test_bud_is_a_lead_in(self):
        # Tudor says "yo bud ..." / "bud, ..." all the time
        for text in ("yo bud remind me to buy solder", "bud, add a task: buy solder"):
            with self.subTest(text):
                self.assertEqual(self.forced(text), ForcedCall("desk_add", None))

    def test_delete_a_project(self):
        for text, slug in (("delete the fifi project", "fifi"), ("remove project fifi", "fifi"),
                           ("yo bud get rid of the dummy arm project please", "dummy"),
                           ("Appy, can you delete the Fifi project?", "fifi"),
                           ("scrap my dummy project", "dummy")):
            with self.subTest(text):
                self.assertEqual(self.forced(text), ForcedCall(
                    "desk", {"action": "delete_project", "project": slug}))
        # an item in a project, a project the desk hasn't got, no "project": not this
        for text in ("delete the servo task from the dummy project", "delete the lumen project",
                     "delete fifi", "remove the power line from the fifi project",
                     "delete the fifi project's tasks"):
            with self.subTest(text):
                call = tools.desk_call(text)
                self.assertFalse(call and (call.fallback_args or {}).get("action") == "delete_project")

    def test_rename_a_project(self):
        tools.set_desk_projects(PROJECTS + [{"slug": "dummy-tech", "title": "Dummy tech"}])
        for text in ("rename dummy tech to dummy", "rename the dummy tech project to Dummy",
                     "yo bud rename the dummy tech project into dummy",
                     "Appy, can you rename dummy tech to dummy?", "change dummy tech's name to dummy"):
            with self.subTest(text):
                self.assertEqual(self.forced(text), ForcedCall(
                    "desk", {"action": "rename", "project": "dummy-tech",
                             "text": text.rstrip("?").split()[-1]}))
        self.assertEqual(self.forced("rename fifi to Fifi Mk2"), ForcedCall(
            "desk", {"action": "rename", "project": "fifi", "text": "Fifi Mk2"}))
        # review: the end of the sentence isn't part of the name
        for text, name in (("rename dummy tech to dummy please", "dummy"),
                           ("can you rename dummy tech to dummy, please?", "dummy"),
                           ("rename the dummy tech project to dummy bud", "dummy"),
                           ("rename dummy tech to just dummy", "dummy"),
                           ("rename dummy tech to Dummy for me", "Dummy")):
            with self.subTest(text):
                self.assertEqual(self.forced(text).fallback_args["text"], name)
        self.assertIsNone(tools.desk_call(
            "rename dummy tech to dummy and add a task to print the base"))
        # re-review R4
        for end in ("now", "instead", "then", "thanks", "okay", "please, thanks"):
            with self.subTest(end):
                self.assertEqual(self.forced(f"rename dummy tech to dummy {end}").fallback_args["text"],
                                 "dummy")
        self.assertEqual(self.forced("rename dummy tech to Dummy Appy").fallback_args["text"],
                         "Dummy Appy")
        for text in ("rename this playlist to chill", "rename lumen to lamp"):
            with self.subTest(text):  # names no desk project
                self.assertIsNone(self.forced(text))

    def test_weather_with_appy_and_a_number_stays_weather(self):
        tools.set_desk_projects(PROJECTS + [{"slug": "appy", "title": "Appy"}])
        self.assertEqual(self.forced("Appy, what's the weather in 3 hours").name, "get_weather")

    def test_units_count_as_exact_values(self):
        for text in ("Dummy's gripper runs at 6 V", "the workbench clamp is 40 mm wide"):
            with self.subTest(text):
                tools.set_desk_projects(PROJECTS + [{"slug": "workbench", "title": "Workbench"}])
                self.assertEqual(self.forced(text), ForcedCall("desk_add", None))

    def test_a_music_request_with_a_number_still_goes_to_music(self):
        class DJ:
            def riff_state(self):
                return "playing"

            def names_playlist(self, words):
                return False

        tools.set_dj(DJ())
        try:
            self.assertEqual(self.forced("play some 80s music").name, "play_music")
            self.assertEqual(self.forced("play something 80s for dummy").name, "play_music")
        finally:
            tools.set_dj(None)

    def test_skipped_reply(self):
        self.assertEqual(SKIPPED_FORCED_REPLY["desk_add"], "That didn't get filed. Tell me again?")



def _params(name):
    return next(t["function"]["parameters"] for t in tools.DESK_TOOL_SCHEMAS
                if t["function"]["name"] == name)


class LooseWrittenCallTests(unittest.TestCase):
    """Calls Gemma wrote as loose text, not name(...): all seen live in dev/check_desk.py."""

    def test_loose_forms_of_a_desk_call(self):
        for text, want in (
                ("desk agenda", {"action": "agenda"}),
                ("desk search project:dummy part:spec query:controller",
                 {"action": "search", "project": "dummy", "part": "spec", "query": "controller"}),
                ("desk call: action:done, query: servo order", {"action": "done", "query": "servo order"}),
                ("desk action:projects", {"action": "projects"}),
                ('desk_done(query="servo order")', {"action": "done", "query": "servo order"}),
                ("desk_read(project='dummy', part='journal')",
                 {"action": "read", "project": "dummy", "part": "journal"}),
                ("desk open project=fifi part=tasks", {"action": "open", "project": "fifi", "part": "tasks"})):
            with self.subTest(text):
                self.assertEqual(tools.parse_written_call(text, "desk", _params("desk")), want)

    def test_a_line_break_inside_a_written_string(self):
        # review: a multi-line spec written as text didn't parse
        self.assertEqual(tools.parse_written_call(
            "desk_add(kind='spec', project='dummy', text='Servos: 5x MG996R\nFrame: aluminium')",
            "desk_add", _params("desk_add")),
            {"kind": "spec", "project": "dummy", "text": "Servos: 5x MG996R\nFrame: aluminium"})
        self.assertEqual(tools.parse_written_call(  # re-review R7: CRLF
            "desk_add(kind='spec', project='dummy', text='Servos: 5x MG996R\r\nFrame: aluminium')",
            "desk_add", _params("desk_add"))["text"], "Servos: 5x MG996R\r\nFrame: aluminium")
        self.assertEqual(tools.parse_written_call("desk:agenda", "desk", _params("desk")),
                         {"action": "agenda"})

    def test_not_a_call(self):
        for text in ("desk is clear today", "desk agenda for the week is light, nothing due",
                     "desk_frobnicate(x='1')", "desk search part:shelf query:x",
                     "desk open project:", "desk action:explode"):
            with self.subTest(text):
                self.assertIsNone(tools.parse_written_call(text, "desk", _params("desk")))

    def test_values_outside_an_enum_are_refused(self):
        # seen live: desk_add(kind='done', ...) for "mark the servo order as done"
        self.assertIsNone(tools.parse_written_call(
            "desk_add(kind='done', text='servo order')", "desk_add", _params("desk_add")))
        self.assertIsNone(tools.parse_written_call(
            "desk(action='open', part='shelf')", "desk", _params("desk")))

    def test_where_a_reply_starts_a_written_call(self):
        start = lambda head: tools.written_call_start(head, tools.DESK_TOOL_SCHEMAS)
        for head, want in (("desk_add(kind", "desk_add"), ("desk(", "desk"),
                           ("desk_done(", "desk"), ("desk agenda\n", "desk"),
                           ("desk search ", "desk"), ("desk call: ", "desk"), ("desk: ", None),
                           ("desk project:dummy ", "desk"),
                           # still could be either
                           ("de", None), ("desk", None), ("desk_", None), ("desk_do", None),
                           ("desk ag", None),
                           ("desk:agenda\n", "desk"),
                           # plain replies
                           ("Desk's clear", False), ("desk is clear", False), ("deskwork", False),
                           ("desk: all clear today", False), ("desk done, nothing left", False),
                           # re-review R3: a comma after a key:value or before one is a call
                           ("desk: action:done, query: servo order", "desk"),
                           ("desk action:done, query: servo order", "desk"),
                           ("desk done, query: servo order", "desk"),
                           ("desk: project=dummy, action=open", "desk"), ("desk done, qu", None),
                           ("desk_frob(", False), ("hello", False), ("desk, then", False)):
            with self.subTest(head):
                self.assertEqual(start(head), want)


class LooseCallWithoutActionTests(unittest.TestCase):
    """`name key:value ...` for a tool with no action enum (live 20 Dec: Gemma wrote
    "play_music kind:vibe query:chill" after a line of talk, and it was shown as is)."""

    def parse(self, text, name="play_music"):
        return tools.parse_written_call(text, name, _all_params(name))

    def test_the_loose_form_seen_live(self):
        self.assertEqual(self.parse("play_music kind:vibe query:chill"), {"kind": "vibe", "query": "chill"})
        self.assertEqual(self.parse("play_music: query=Karma Police, kind=track"),
                         {"query": "Karma Police", "kind": "track"})

    def test_after_a_line_of_talk(self):
        # review: a forced round is parsed whole, and the call was on the third line
        self.assertEqual(self.parse("I'll get something going for you, sir.\n\nplay_music kind:vibe query:chill"),
                         {"kind": "vibe", "query": "chill"})
        self.assertEqual(self.parse("On it.\n[neutral] play_music kind:vibe query:chill"),
                         {"kind": "vibe", "query": "chill"})
        self.assertIsNone(self.parse("On it.\nplay_music is what I do"))

    def test_not_a_call(self):
        for text in ("play_music is what I do", "play_music kind:noise query:x",
                     "play_music colour:red", "play_music chill kind:vibe", "play_music"):
            with self.subTest(text):
                self.assertIsNone(self.parse(text))

    def test_where_a_reply_starts_one(self):
        start = lambda head: tools.written_call_start(head, tools.TOOL_SCHEMAS)
        for head, want in (("play_music kind:vibe query:chill\n", "play_music"),
                           ("play_music: kind=vibe ", "play_music"), ("play_music query: ", "play_music"),
                           ("play_music ", None), ("play_music: ", None), ("play_music kind", None),
                           ("play_music is fun", False), ("play_music, then", False)):
            with self.subTest(head):
                self.assertEqual(start(head), want)


class ParseWrittenCallTests(unittest.TestCase):
    """A call the model wrote out as text instead of making it (Gemma does, even forced)."""

    def test_keyword_arguments(self):
        self.assertEqual(
            tools.parse_written_call(
                "desk_add(kind='spec', project='dummy', text=\"wrist servo: MG996R\")", "desk_add"),
            {"kind": "spec", "project": "dummy", "text": "wrist servo: MG996R"})

    def test_text_around_the_call_and_brackets_inside_strings(self):
        self.assertEqual(
            tools.parse_written_call(
                "Filing it. desk_add(kind='note', text='try (bigger) wheels', prio=2) Done!",
                "desk_add"),
            {"kind": "note", "text": "try (bigger) wheels", "prio": 2})

    def test_one_dict_of_arguments(self):
        self.assertEqual(
            tools.parse_written_call('desk({"action": "agenda", "project": "fifi"})', "desk"),
            {"action": "agenda", "project": "fifi"})

    def test_json_style_literals(self):
        self.assertEqual(
            tools.parse_written_call('desk_add({"kind": "task", "done": true, "project": null})',
                                     "desk_add"),
            {"kind": "task", "done": True, "project": None})

    def test_arguments_must_fit_the_schema(self):
        params = {"type": "object", "required": ["kind", "text"],
                  "properties": {"kind": {}, "text": {}, "project": {}}}
        self.assertEqual(tools.parse_written_call("desk_add(kind='spec', text='x')", "desk_add", params),
                         {"kind": "spec", "text": "x"})
        for text in ("desk_add(kind='spec')", "desk_add(kind='spec', text='x', colour='red')"):
            with self.subTest(text):
                self.assertIsNone(tools.parse_written_call(text, "desk_add", params))

    def test_nothing_usable_is_none(self):
        for text in ("desk work is dull", "desk_add()", "desk_add(kind='spec', text='Dummy's servo')",
                     "desk_add(kind='spec', text=", "desk_add(kind=open('x'))", "desk_add('spec')",
                     "my_desk_add(kind='spec')", "desk_add(**extra)", "desk_add([1, 2])",
                     "desk_add(kind={1, 2})", "desk_add(kind=b'x')", "desk_add(text=...)"):
            with self.subTest(text):
                self.assertIsNone(tools.parse_written_call(text, "desk_add"))

    def test_another_tool_is_not_this_one(self):
        self.assertIsNone(tools.parse_written_call("desk(action='agenda')", "desk_add"))


def _all_params(name):
    return next(t["function"]["parameters"] for t in tools.DESK_TOOL_SCHEMAS + tools.TOOL_SCHEMAS
                if t["function"]["name"] == name)


class BraceWrittenCallTests(unittest.TestCase):
    """Gemma's own call form, `name{key: value}`, written out as text when it isn't forced
    (QA 9 Dec, R15: spoken aloud and never run, 10/10 in report 1 and 9/50 in report 2)."""

    LEAK = "desk_add{kind: 'reminder', remind: '2026-12-09 00:30', text: 'Turn off the soldering iron'}"
    LEAK_ARGS = {"kind": "reminder", "remind": "2026-12-09 00:30", "text": "Turn off the soldering iron"}

    def parse(self, text, name="desk_add"):
        return tools.parse_written_call(text, name, _all_params(name))

    def test_the_leak_seen_live(self):
        self.assertEqual(self.parse(self.LEAK), self.LEAK_ARGS)

    def test_gemmas_quote_tokens(self):
        # seen live: desk_add{due:<|"|>2026-12-09 00:30<|"|>,kind:<|"|>reminder<|"|>,...}
        self.assertEqual(
            self.parse('desk_add{due:<|"|>2026-12-09 00:30<|"|>,kind:<|"|>reminder<|"|>,'
                       'text:<|"|>Turn off the soldering iron<|"|>}'),
            {"due": "2026-12-09 00:30", "kind": "reminder", "text": "Turn off the soldering iron"})

    def test_quotes_of_every_kind_and_none(self):
        for text in ("desk_add{kind: \"task\", text: \"order flux\"}",
                     "desk_add{kind: task, text: order flux}",
                     "desk_add{\"kind\": \"task\", \"text\": \"order flux\"}",
                     "desk_add{'kind': 'task', text: \"order flux\",}",
                     "desk_add{ kind : 'task' ,text:'order flux' }"):
            with self.subTest(text):
                self.assertEqual(self.parse(text), {"kind": "task", "text": "order flux"})

    def test_unquoted_values_follow_the_schema_types(self):
        self.assertEqual(self.parse("get_weather{day: 2}", "get_weather"), {"day": 2})
        self.assertEqual(self.parse("music_control{action: set_volume, value: 40.5}", "music_control"),
                         {"action": "set_volume", "value": 40.5})
        self.assertEqual(self.parse("play_music{query: 'Toto', kind: artist, queue: true}", "play_music"),
                         {"query": "Toto", "kind": "artist", "queue": True})
        # desk ids are strings, even when they look like numbers
        self.assertEqual(self.parse("desk{action: done, id: 12}", "desk"), {"action": "done", "id": "12"})

    def test_an_apostrophe_inside_a_quoted_value(self):
        self.assertEqual(self.parse("desk_add{kind: 'task', text: 'don't forget the flux'}"),
                         {"kind": "task", "text": "don't forget the flux"})
        self.assertEqual(self.parse("desk_add{text: 'Dummy's servo, the wrist one', kind: 'spec', "
                                    "project: 'dummy'}"),
                         {"text": "Dummy's servo, the wrist one", "kind": "spec", "project": "dummy"})
        self.assertEqual(self.parse("desk_add{kind: 'task', text: 'it\\'s \"done\"'}"),
                         {"kind": "task", "text": "it's \"done\""})

    def test_an_unknown_escape_keeps_its_backslash(self):
        # review: as in the paren form (Python's own string rules), "\d" stays "\d"
        self.assertEqual(self.parse("desk_add{kind: 'note', text: 'regex \\d+ and C:\\\\temp\\n'}"),
                         {"kind": "note", "text": "regex \\d+ and C:\\temp\n"})
        self.assertEqual(self.parse("desk_add{kind: 'note', text: 'regex \\d+'}"),
                         tools.parse_written_call("desk_add(kind='note', text='regex \\d+')",
                                                  "desk_add", _all_params("desk_add")))

    def test_text_around_the_call(self):
        self.assertEqual(self.parse("  " + self.LEAK + "\n\n[happy] I've added that to your desk."),
                         self.LEAK_ARGS)
        self.assertEqual(self.parse("Filing it. " + self.LEAK + " Done!"), self.LEAK_ARGS)

    def test_a_line_break_inside_a_value(self):
        self.assertEqual(self.parse("desk_add{kind: 'spec', text: 'Servos: 5x MG996R\nFrame: aluminium'}"),
                         {"kind": "spec", "text": "Servos: 5x MG996R\nFrame: aluminium"})

    def test_the_action_in_the_name(self):
        self.assertEqual(self.parse("desk_done{query: 'servo order'}", "desk"),
                         {"action": "done", "query": "servo order"})
        self.assertIsNone(self.parse("desk_done{action: 'open', query: 'x'}", "desk"))
        self.assertIsNone(self.parse("desk_frob{query: 'x'}", "desk"))

    def test_the_schema_still_decides(self):
        for text in ("desk_add{kind: 'task'}",  # text is required
                     "desk_add{kind: 'task', text: 'x', colour: 'red'}",
                     "desk_add{kind: 'done', text: 'servo order'}"):
            with self.subTest(text):
                self.assertIsNone(self.parse(text))

    def test_nothing_usable_is_none(self):
        for text in ("desk_add{}", "desk_add{kind: 'task', text: ", "desk_add{kind: 'task', text: 'x'",
                     "desk_add{kind: 'task' text: 'x'}", "desk_add{kind: ['task'], text: 'x'}",
                     "desk_add{kind: {a: 1}, text: 'x'}", "desk_add{kind: 'task', kind: 'note', text: 'x'}",
                     "desk_add{kind: 'task', text: buy milk, eggs}", "desk_add{kind: , text: 'x'}",
                     "desk_add{: 'task', text: 'x'}", "desk_add{kind: 'task', text: 'x}",
                     "my_desk_add{kind: 'task', text: 'x'}", "desk_add {kind: 'task', text: 'x'}",
                     "Desks file things like {kind: 'task', text: 'x'} for you.",
                     "desk_add is how {kind: 'task', text: 'x'} gets filed"):
            with self.subTest(text):
                self.assertIsNone(self.parse(text))

    def test_where_a_reply_starts_a_brace_call(self):
        start = lambda head: tools.written_call_start(head, tools.DESK_TOOL_SCHEMAS)
        for head, want in (("desk_add{", "desk_add"), ("desk_add{kind: 'rem", "desk_add"),
                           ("desk{", "desk"), ('desk{action:<|"|>agenda', "desk"),
                           ("desk_done{", "desk"),
                           ("desk_frob{", False), ("{kind: 'task'}", False), ("desk { kind", False),
                           ("deskwork{", False), ("Desk_add{", False)):
            with self.subTest(head):
                self.assertEqual(start(head), want)


if __name__ == "__main__":
    unittest.main()
