import json
import unittest
from unittest import mock

import desk_names
import tools
from tests.test_desk_tools import FakeView

NINURTA = {"slug": "mark-2---ninurta", "title": "Mark 2 - Ninurta"}
ALL = [NINURTA, {"slug": "appy", "title": "Appy"}, {"slug": "dummy", "title": "Dummy"},
       {"slug": "fifi", "title": "Fifi"}, {"slug": "smart-board", "title": "Smart board"}]


class ResolveTests(unittest.TestCase):
    def test_every_way_the_project_was_named_live(self):
        for name in ("mark-2-ninurta", "mark-2---ninurta", "Mark 2 Ninurta", "Mark II", "mark 2",
                     "ninurta", "the Ninurta project", "Mark 2 - Ninurta", "mark-2-ninurtta"):
            with self.subTest(name):
                self.assertEqual(desk_names.resolve(name, ALL), ("mark-2---ninurta", []))

    def test_other_names(self):
        for name, slug in (("dummy arm", "dummy"), ("Fifi's", "fifi"), ("smartboard", "smart-board"),
                           ("APPY", "appy"), ("board", "smart-board")):
            with self.subTest(name):
                self.assertEqual(desk_names.resolve(name, ALL)[0], slug)

    def test_a_version_or_another_thing_is_not_that_project(self):
        for name in ("fifi-v2", "garage", "mark 3", "2", "", None):
            with self.subTest(name):
                self.assertEqual(desk_names.resolve(name, ALL), (None, []))

    def test_an_old_name_is_offered_not_taken(self):
        self.assertEqual(desk_names.resolve("mark-2-concept", ALL), (None, [NINURTA]))

    def test_two_that_fit_are_both_offered(self):
        two = ALL + [{"slug": "mark-3", "title": "Mark 3"}]
        slug, maybe = desk_names.resolve("mark", two)
        self.assertEqual((slug, len(maybe)), (None, 2))

    def test_an_exact_slug_wins_over_a_twin(self):
        twin = ALL + [{"slug": "mark-2-ninurta", "title": "Mark 2 ninurta"}]
        self.assertEqual(desk_names.resolve("mark-2-ninurta", twin)[0], "mark-2-ninurta")
        self.assertEqual(desk_names.resolve("mark-2---ninurta", twin)[0], "mark-2---ninurta")


class DeskToolProjectTests(unittest.TestCase):
    def setUp(self):
        self.view = FakeView()
        tools.set_desk(self.view)
        tools.set_desk_projects(ALL)
        tools.new_turn("journal in the mark 2 project: the helmet works")

    def tearDown(self):
        tools.set_desk(None)
        tools.set_desk_projects([])
        tools.new_turn("")
        tools.new_turn("")

    def run_tool(self, name, **args):
        return json.loads(tools.run_tool(name, json.dumps(args)))

    def test_the_lost_journal_entry_lands_in_the_real_project(self):
        self.run_tool("desk_add", kind="journal", text="The helmet works.", project="mark-2-ninurta")
        self.assertEqual(self.view.calls[0][1]["project"], "mark-2---ninurta")

    def test_a_new_project_is_asked_about_first_and_a_yes_makes_it(self):
        args = {"kind": "note", "text": "Needs a heater.", "project": "garage"}
        out = self.run_tool("desk_add", **args)
        self.assertEqual(self.view.calls, [])
        self.assertIn("garage", out["say"].lower())
        tools.new_turn("yeah")
        call = tools.forced_call("yeah", frozenset())
        self.assertEqual((call.name, call.fallback_args), ("desk_add", args))
        self.run_tool("desk_add", **args)
        self.assertEqual(self.view.calls[0][1]["project"], "garage")

    def test_a_project_he_asks_to_make_is_made_at_once(self):
        tools.new_turn("make a new project called garage")
        self.run_tool("desk_add", kind="note", text="About: the garage.", project="garage")
        self.assertEqual(self.view.calls[0][1]["project"], "garage")

    def test_no_to_a_new_project_makes_none(self):
        self.run_tool("desk_add", kind="note", text="x", project="garage")
        tools.new_turn("no, leave it")
        self.assertIsNone(tools.forced_call("no, leave it", frozenset()))
        out = self.run_tool("desk_add", kind="note", text="x", project="garage")
        self.assertIn("say", out)
        self.assertEqual(self.view.calls, [])

    def test_the_yes_is_only_for_what_was_asked(self):
        self.run_tool("desk_add", kind="note", text="x", project="garage")
        tools.new_turn("yes")
        self.assertIn("say", self.run_tool("desk_add", kind="note", text="x", project="attic"))

    def test_deleting_a_project_needs_a_yes(self):
        tools.new_turn("delete the ninurta project")
        out = self.run_tool("desk", action="delete_project", project="mark-2-ninurta")
        self.assertIn("Mark 2 - Ninurta", out["say"])
        self.assertEqual(self.view.calls, [])
        tools.new_turn("yes, delete it")
        call = tools.forced_call("yes, delete it", frozenset())
        self.assertEqual(call.fallback_args, {"action": "delete_project", "project": "mark-2---ninurta"})
        self.run_tool("desk", **call.fallback_args)
        self.assertEqual(self.view.calls[0][1], "delete_project")

    def test_the_model_cannot_answer_its_own_question(self):
        for _ in range(2):
            out = self.run_tool("desk", action="delete_project", project="fifi")
        self.assertIn("say", out)
        self.assertEqual(self.view.calls, [])

    def test_a_late_yes_answers_nothing(self):
        self.run_tool("desk", action="delete_project", project="fifi")
        tools.new_turn("play some music")
        tools.new_turn("yes")
        self.assertIsNone(tools.forced_call("yes", frozenset()))

    def test_open_with_an_old_name_asks_and_yes_opens_it(self):
        out = self.run_tool("desk", action="open", project="mark-2-concept")
        self.assertIn("Mark 2 - Ninurta", out["say"])
        tools.new_turn("yep that one")
        self.assertEqual(tools.forced_call("yep that one", frozenset()).fallback_args,
                         {"action": "open", "project": "mark-2---ninurta"})

    def test_new_name_is_taken_as_the_text_of_a_rename(self):
        self.run_tool("desk", action="rename", project="ninurta", new_name="Ninurta")
        self.assertEqual((self.view.calls[0][2]["project"], self.view.calls[0][2]["text"]),
                         ("mark-2---ninurta", "Ninurta"))

    def test_an_unknown_project_list_changes_nothing(self):
        tools.set_desk_projects([])
        self.run_tool("desk_add", kind="note", text="x", project="garage")
        self.assertEqual(self.view.calls[0][1]["project"], "garage")


class RenameTests(DeskToolProjectTests):
    def rename(self, said, project="appy", text="Mark 2 Ninurta", open_=None):
        tools._desk.open_project = lambda: open_
        tools.new_turn(said)
        return self.run_tool("desk", action="rename", project=project, new_name=text)

    def test_this_project_is_the_open_one_or_a_question(self):
        said = "rename this project into mark 2 ninurta"
        self.assertIn("Rename Appy", self.rename(said)["say"])
        self.assertNotIn("say", self.rename(said, open_="appy"))
        self.assertNotIn("say", self.rename("rename the appy project to Mark 2 Ninurta"))
        self.assertIn("say", self.rename("Appy, rename this project to Mark 2"))  # he's talking to him


class FakeApps:
    def run(self, action, name):
        return json.dumps({"opening": name} if name == "Spectacle" else {"did_you_mean": "Spectacle"})


class AppYesTests(unittest.TestCase):
    def tearDown(self):
        tools.set_apps(None)
        tools.new_turn("x")
        tools.new_turn("")

    def test_yes_opens_the_app_asked_about_even_if_the_model_repeats_the_name(self):
        tools.set_apps(FakeApps())
        tools.new_turn("open the spec thing")
        self.assertIn("Spectacle", json.loads(tools.apps("open", "spec"))["say"])
        said = "Appy, what the fuck do you think I meant?"
        tools.new_turn(said)
        call = tools.forced_call(said, frozenset())
        self.assertEqual((call.name, call.fallback_args), ("apps", {"action": "open", "name": "Spectacle"}))
        self.assertEqual(json.loads(tools.apps("open", "spec")), {"opening": "Spectacle"})


class YesTests(unittest.TestCase):
    def test_yes_in_his_words(self):
        for text in ("yes", "Yeah.", "yep that one", "sure", "Appy, yes please", "ok do it",
                     "Of course I did, I'm not a panda", "Appy, what the fuck do you think I meant?",
                     "obviously", "go ahead", "yes, open it", "open it", "Happy, yeah"):
            with self.subTest(text):
                self.assertTrue(tools.says_yes(text, "open"))

    def test_not_a_yes(self):
        for text in ("no", "nah", "yes but not now", "yeah play some music", "wait", "of course not",
                     "what do you think of the helmet?", "yes or no?", "", "sure, turn the lamp on",
                     "yeah no", "ok so I was thinking about the arm"):
            with self.subTest(text):
                self.assertFalse(tools.says_yes(text, "open"))

    def test_only_a_plain_yes_deletes(self):
        for text in ("yes", "yeah, delete it", "go ahead", "of course", "remove it"):
            self.assertTrue(tools.says_yes(text, "delete_project"), text)
        for text in ("close it", "open it", "add it", "ok close that", "right now?", "of course I want to keep it",
                     "of course I did, I'm not a panda", "yeah?"):
            self.assertFalse(tools.says_yes(text, "delete_project"), text)

    def test_a_question_doesnt_wait_around(self):
        def ask():
            tools._ask_first("desk", {"action": "delete_project", "project": "nimbus"}, "Delete it?")

        def call(said):
            tools.new_turn(said)
            return tools.yes_call(said)
        ask()
        self.assertEqual(call("yeah").name, "desk")
        ask()
        tools.new_turn("")  # Appy said something of his own since: "want some music?"
        self.assertIsNone(call("yeah"))
        ask()
        tools.forget_question()  # he left
        self.assertIsNone(call("yeah"))
        ask()
        tools._asked["at"] -= tools.ASKED_S + 1
        self.assertIsNone(call("yeah"))
        ask()
        tools.new_turn("yeah", redo=True)  # his old words again, not an answer
        self.assertIsNone(tools._yes_to)


class NeverAskedTests(unittest.TestCase):
    """The model says the question when it has said something before the call. If that second round
    fails he hears an apology, and his "ok" to it deleted the project."""

    def call(self, said, last_reply):
        tools._ask_first("desk", {"action": "delete_project", "project": "led-strip"},
                         "Delete the whole LED strip project, with everything in it?")
        tools.new_turn(said)
        self.addCleanup(tools.new_turn, "x")
        return tools.forced_call(said, frozenset(), last_reply=last_reply)

    def test_only_a_question_he_was_asked_gets_a_yes(self):
        for heard in ("Delete the whole LED strip project, with everything in it?", "You want the LED strip one gone, sir?"):
            self.assertEqual(self.call("yes", heard).name, "desk", heard)
        for heard in ("What's next, sir?", "That's done.", "I'll sort out the LED strip project."):
            self.assertIsNone(self.call("ok", heard), heard)

    def test_yeah_right_is_no_yes(self):
        for text in ("yeah right", "Yeah, right.", "yeah right man"):
            self.assertFalse(tools.says_yes(text, "delete_project"), text)
        self.assertTrue(tools.says_yes("right, yeah", "delete_project"))


class WorkedLatelyTests(unittest.TestCase):
    def setUp(self):
        tools._worked.clear()
        self.addCleanup(tools._worked.clear)

    def run_as(self, answer):
        with mock.patch.dict(tools.TOOL_MAP, {"x": lambda: answer}):
            tools.run_tool("x", "{}")
        return tools.worked_lately("x")

    def test_only_what_went_through_counts(self):
        self.assertFalse(self.run_as('{"error":"no answer"}'))
        self.assertFalse(self.run_as(json.dumps({"say": "Delete it?", "note": tools.NOTHING_DONE})))
        self.assertTrue(self.run_as('{"ok":true}'))
        tools._worked[-1] = ("x", tools._worked[-1][1] - tools.WORKED_S - 1)
        self.assertFalse(tools.worked_lately("x"))


if __name__ == "__main__":
    unittest.main()
