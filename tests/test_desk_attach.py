import json
import unittest
from unittest import mock

from desk_attach import SpecAttacher
from note_attach import combine

PROJECTS = [{"slug": "dummy", "title": "Dummy arm"}, {"slug": "lumen", "title": "Lumen"},
            {"slug": "empty", "title": "Empty one"}]
SPECS = {"dummy": "# Dummy arm\n- wrist is a 20kg servo\n", "lumen": "# Lumen\n",
         "empty": ""}


class FakeClient:
    def __init__(self):
        self.specs = dict(SPECS)

    def read(self, slug, part):
        assert part == "spec"
        return json.dumps({"text": self.specs[slug]})


class FakeView:
    def __init__(self):
        self.client = FakeClient()
        self.list = list(PROJECTS)

    def projects(self):
        return list(self.list)


class SpecAttacherTests(unittest.TestCase):
    def setUp(self):
        self.view = FakeView()
        self.att = SpecAttacher(self.view)

    def test_attaches_once(self):
        block, slugs = self.att.attach("how's dummy's wrist?")
        self.assertEqual(slugs, ["dummy"])
        self.assertTrue(block.startswith(
            "[From the project notes (already read for you): spec 'dummy':\n# Dummy arm"))
        self.assertTrue(block.endswith("]"))
        self.assertEqual(self.att.attach("and dummy again?"), ("", []))

    def test_changed_attaches_again(self):
        self.att.attach("dummy?")
        self.att.changed("dummy")
        self.assertEqual(self.att.attach("dummy?")[1], ["dummy"])

    def test_release_attaches_again(self):
        _, slugs = self.att.attach("dummy?")
        self.att.release(slugs)
        self.assertEqual(self.att.attach("dummy?")[1], ["dummy"])

    def test_title_only_or_empty_spec_attaches_nothing(self):
        self.assertEqual(self.att.attach("lumen and empty?"), ("", []))

    def test_unrelated_message(self):
        self.assertEqual(self.att.attach("what's the weather"), ("", []))

    def test_long_spec_is_cut_at_a_line(self):
        self.view.client.specs["dummy"] = "\n".join(f"- line {i} " + "x" * 40 for i in range(100))
        block, _ = self.att.attach("dummy")
        body = block.split("spec 'dummy':\n", 1)[1][:-1]
        self.assertLessEqual(len(body), 1920)
        self.assertTrue(body.endswith("\n(more: desk read)"))
        self.assertTrue(body.splitlines()[-2].endswith("x" * 40))

    def test_a_stopword_slug_is_still_its_own_key(self):
        # "robot" is a note-matching stopword, but here it is the project's name
        self.view.list.append({"slug": "robot", "title": "Robot"})
        self.view.client.specs["robot"] = "# Robot\n- six legs\n"
        self.att.refresh()
        self.assertEqual(self.att.attach("how many legs does the robot have?")[1], ["robot"])

    def test_his_own_spec_attaches_when_named_as_a_project(self):
        self.view.list.append({"slug": "appy", "title": "Appy"})
        self.view.client.specs["appy"] = APPY_SPEC
        self.att.refresh()
        block, slugs = self.att.attach("what's on the appy spec?")
        self.assertEqual(slugs, ["appy"])
        self.assertIn("jv4.3.3", block)

    def test_refresh_picks_up_new_projects(self):
        self.view.list.append({"slug": "newone", "title": "Newone"})
        self.view.client.specs["newone"] = "# Newone\n- a fact\n"
        self.assertEqual(self.att.attach("newone?"), ("", []))
        self.att.refresh()
        self.assertEqual(self.att.attach("newone?")[1], ["newone"])


APPY_SPEC = "# Appy\n- version jv4.3.3\n- model Gemma 4 26B-A4B, 24k context\n"


class SelfQuestionTests(unittest.TestCase):
    """Questions about Appy himself get his spec, without naming him."""

    def setUp(self):
        self.view = FakeView()
        self.view.list = [{"slug": "appy", "title": "Appy"}, {"slug": "fifi", "title": "Fifi"},
                          {"slug": "dummy", "title": "Dummy"}]
        self.view.client.specs = {"appy": APPY_SPEC, "fifi": "# Fifi\n- firmware 1.2\n",
                                  "dummy": "# Dummy\n- wrist servo\n"}

    def slugs(self, text):
        return SpecAttacher(self.view).attach(text)[1]  # fresh: nothing attached yet

    def test_questions_about_him_attach_his_spec(self):
        for text in ("what model are you running on?", "how big is your context window?",
                     "how big is your context window now?", "what are your specs?",
                     "what's your brain?", "how much context can you hold?",
                     "what model are you?", "what llm are you?", "what's the context window?"):
            with self.subTest(text=text):
                self.assertEqual(self.slugs(text), ["appy"])

    def test_version_questions_do_not(self):
        # 4.4: his version is in the system prompt (VERSION); the desk's "Version" line went
        # stale (jv4.3.4 on 12 Dec) and sat right next to the question
        for text in ("what version are you on?", "which jv version are you running?",
                     "hey bud, which jv version are you running these days?",
                     "what's new in your latest version?", "are you on the latest?",
                     "Appy, what version are you on?", "did you get updated?",
                     "have you been upgraded?", "are you on jv4.3?", "which version are you?",
                     "when were you last updated?", "did you get an update?",
                     "what are your latest updates?", "are you up to date?",
                     "what will your future version entail?"):
            with self.subTest(text=text):
                self.assertNotIn("appy", self.slugs(text))

    def test_the_startup_announcement_does_not(self):
        import greeting_seeds
        import startup
        with mock.patch.object(greeting_seeds, "hello_note", return_value=""):
            text = startup.startup_turn(9, 4, True, "jv4.4.0:\n" + "\n".join(
                startup.whats_new().get("jv4.4.0", "").splitlines()), "jv4.4.0")
        self.assertIn("updated to jv4.4.0", text)
        self.assertNotIn("appy", self.slugs(text))

    def test_other_turns_do_not(self):
        for text in ("what's the weather?", "you're funny", "add a task for fifi to update the firmware",
                     "what version of the firmware is fifi on?", "your turn", "what's on my desk?",
                     "can you update the shopping list?", "are you running the lights?",
                     "you're running late", "hey appy, what's the weather?", "hi appy",
                     "what's the weather, appy?", "thanks appy!",
                     "can you check if fifi got updated?", "you updated the shopping list?",
                     # the name as an address, the way speech-to-text writes it (no comma)
                     "hi there appy", "yo there appy what's up", "good morning appy",
                     "appy can you play some music?", "Appy turn on the soldering iron",
                     "appy stop all music", "Appy I don't like this song.", "Appy?", "appy",
                     "how's fifi, appy?",
                     # "your"/"you" questions that aren't about him
                     "what's your favorite model of car?", "what's your update on the fifi print?",
                     "your model answer was wrong", "what's your build plan for dummy?",
                     "which model of printer are you using for dummy?",
                     "what version of python are you running the script on?",
                     "what model is the servo you're using?",
                     "did you get updated about the meeting?",
                     "did you get an update on the order?"):
            with self.subTest(text=text):
                self.assertNotIn("appy", self.slugs(text))

    def test_fifi_questions_still_get_fifis_spec(self):
        self.assertEqual(self.slugs("what version of the firmware is fifi on?"), ["fifi"])
        self.assertEqual(self.slugs("hey appy, how's fifi?"), ["fifi"])

    def test_naming_appy_as_a_project_still_attaches(self):
        for text in ("how's the appy project going?", "what's left on appy?",
                     "hey appy, what's in appy's spec?", "what are appy's tasks?",
                     "bring up the appy project", "appy project status?", "add a task for appy: wake word",
                     "add it to the journal for appy", "make a note for appy", "add a task on appy",
                     "add it to the appy journal", "what's in the appy spec?", "bring up appy",
                     "open the appy project", "Appy just added it under your project."):
            with self.subTest(text=text):
                self.assertEqual(self.slugs(text), ["appy"])
        self.assertEqual(sorted(self.slugs("open fifi, dummy, appy")), ["appy", "dummy", "fifi"])
        self.assertEqual(sorted(self.slugs("how are fifi and appy doing?")), ["appy", "fifi"])

    def test_no_appy_project_no_error(self):
        self.view.list = [{"slug": "fifi", "title": "Fifi"}]
        self.assertEqual(self.slugs("what model are you?"), [])


class Fake:
    def __init__(self, word):
        self.word, self.released = word, []

    def attach(self, text):
        return (f"[{self.word}]", [self.word])

    def release(self, ids):
        self.released.append(ids)

    def refresh(self):
        pass


class CombineTests(unittest.TestCase):
    def test_joins_and_releases_both(self):
        a, b = Fake("a"), Fake("b")
        both = combine(a, None, b)
        block, ids = both.attach("x")
        self.assertEqual(block, "[a]\n\n[b]")
        both.release(ids)
        self.assertEqual((a.released, b.released), ([["a"]], [["b"]]))

    def test_none_handling(self):
        a = Fake("a")
        self.assertIsNone(combine(None, None))
        self.assertIs(combine(None, a), a)


if __name__ == "__main__":
    unittest.main()
