"""Reading his answer to a loose-end question (loose_ends.py, Appy 4.4 PR 4)."""
import unittest

from loose_ends import REPLY_S, LooseEnds

TASK = {"id": "a1b2c3d4e5", "project": "dummy", "source": "task:t-9c5e",
        "line": "Look into Dummy's hearing and glare issues", "status": "maybe_done",
        "evidence": "Glare issues are mostly resolved after the two merged PRs."}
NOTE = {"id": "f0e1d2c3b4", "project": "fifi", "source": "journal",
        "line": "Tends to drive a bit to the side; need to look into a software fix.",
        "status": "open", "evidence": None}


class FakeClient:
    def __init__(self, down=False):
        self.marks, self.down = [], down

    def thread(self, id, action):
        self.marks.append((id, action))
        return None if self.down else {"id": id}


class LooseEndsTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.client = FakeClient()
        self.loose = LooseEnds(self.client, clock=lambda: self.now)

    def test_said_marks_it_asked(self):
        self.loose.said(NOTE)
        self.assertEqual(self.client.marks, [(NOTE["id"], "asked")])

    def test_done_on_a_task_points_at_the_task(self):
        self.loose.said(TASK)
        hint = self.loose.replied("yeah, fixed it last week")
        self.assertIn("t-9c5e", hint)
        self.assertIn("Look into Dummy's hearing and glare issues", hint)
        self.assertIn("action done", hint)
        self.assertEqual(self.loose.replied("and another thing"), "")  # only his first answer

    def test_done_on_a_journal_line_asks_for_a_journal_line(self):
        self.loose.said(NOTE)
        hint = self.loose.replied("oh that, I sorted it in software")
        self.assertIn("Tends to drive a bit to the side", hint)
        self.assertIn("journal", hint)
        self.assertIn("desk_add", hint)

    def test_not_yet_is_no_hint(self):
        for text in ("not yet", "nope, still drifts", "haven't got to it", "not done yet"):
            self.loose.said(NOTE)
            self.assertEqual(self.loose.replied(text), "", text)
        self.assertNotIn((NOTE["id"], "dismiss"), self.client.marks)

    def test_drop_it_dismisses(self):
        self.loose.said(NOTE)
        hint = self.loose.replied("eh, forget about it")
        self.assertIn((NOTE["id"], "dismiss"), self.client.marks)
        self.assertIn("don't bring it up again", hint)

    def test_drop_a_task_asks_to_remove_it(self):
        self.loose.said(TASK)
        hint = self.loose.replied("drop it, doesn't matter anymore")
        self.assertIn((TASK["id"], "dismiss"), self.client.marks)
        self.assertIn("t-9c5e", hint)
        self.assertIn("action delete", hint)

    def test_yes_closes_only_a_maybe_done(self):
        self.loose.said(TASK)
        self.assertIn("action done", self.loose.replied("yep"))
        self.loose.said(NOTE)
        self.assertEqual(self.loose.replied("yep"), "")

    def test_unrelated_reply_changes_nothing(self):
        self.loose.said(NOTE)
        self.assertEqual(self.loose.replied("play some music"), "")
        self.assertEqual(self.client.marks, [(NOTE["id"], "asked")])

    def test_too_late_is_not_an_answer(self):
        self.loose.said(TASK)
        self.now += REPLY_S + 1
        self.assertEqual(self.loose.replied("done"), "")

    def test_nothing_asked_nothing_to_read(self):
        self.assertEqual(self.loose.replied("done"), "")

    def test_mac_down_doesnt_crash(self):
        loose = LooseEnds(FakeClient(down=True), clock=lambda: self.now)
        loose.said(NOTE)
        self.assertEqual(loose.replied("forget it"), "[He dropped it: don't bring it up again.]")

    # -- 4.4 PR 4 review --------------------------------------------------------------------

    def test_keeping_it_is_never_a_drop(self):
        for text in ("don't forget it, I'll get to it", "don't drop it", "keep it on the list",
                     "never mind that, what's the weather", "it doesn't matter right now",
                     "forget it, play music", "remove it from my head, what's for lunch"):
            self.loose.said(TASK)
            hint = self.loose.replied(text)
            self.assertNotIn("delete", hint, text)
            self.assertNotIn((TASK["id"], "dismiss"), self.client.marks, text)

    def test_unrelated_done_words_get_no_hint(self):
        for text in ("it's done for today", "I'm done with this for today", "Fixed? no way",
                     "yeah what time is it", "yeah, no", "mostly",
                     "yes please play some jazz"):
            self.loose.said(TASK)
            self.assertEqual(self.loose.replied(text), "", text)

    def test_hints_are_conditional_and_name_the_action(self):
        self.loose.said(TASK)
        hint = self.loose.replied("yeah, fixed it last week")
        self.assertIn("If it says the task is finished", hint)
        self.assertIn("action done, id t-9c5e", hint)
        self.assertIn("leave the desk alone", hint)
        self.loose.said(TASK)
        hint = self.loose.replied("drop it")
        self.assertIn("action delete, id t-9c5e", hint)
        self.assertIn("If he clearly wants", hint)

    def test_no_name_in_hints(self):
        for thread, text in ((TASK, "done"), (NOTE, "fixed"), (TASK, "drop it"), (NOTE, "drop it")):
            self.loose.said(thread)
            self.assertNotIn("Tudor", self.loose.replied(text))


if __name__ == "__main__":
    unittest.main()
