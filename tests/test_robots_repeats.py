"""Appy repeats himself to Dummy (Tudor, 19 Dec: "it seems like appy repeats a lot of lines"). Live:
a rally's prompt is a template, and at grudge 1.0 Dummy has a handful of reactions, so the prompts
came out the same and Gemma copied its earlier answer from the history ("If you're trying to be sassy,
you might want to check your voltage first." to reports 11 and 22, the same compliment three times).
Now the hint on every turn about him lists what Appy last said to him: not these again."""
import unittest

from robots import SAID_KEEP
from robots.banter import HINT
from tests.test_robots_rally import report
from tests.test_robots_spar import answer, make, quiet

NOT_THESE = "not these"


class SaidToDummyTests(unittest.TestCase):
    def test_nothing_listed_before_he_has_said_anything(self):
        r, _, turns, _, _ = make(level="max")
        r.on_dummy_event(report(3, 1))
        self.assertNotIn(NOT_THESE, r.hint(turns[0], "robot"))

    def test_a_rally_answer_is_listed_on_the_next_rally(self):
        r, _, turns, _, _ = make(level="max")
        r.on_dummy_event(report(3, 1))
        answer(r, turns[-1], "If you're trying to be sassy, check your voltage first.")
        r.on_dummy_event(report(5, 2))
        h = r.hint(turns[-1], "robot")
        self.assertIn(NOT_THESE, h)
        self.assertIn("If you're trying to be sassy, check your voltage first.", h)
        self.assertIn("don't open the same way", h)

    def test_listed_on_a_spar_and_on_tudors_turn_about_him(self):
        r, _, turns, _, now = make(level="max")
        r.on_dummy_event(report(3, 1))
        answer(r, turns[-1], "I'll give him credit, he has more personality than most hardware.")
        quiet(r, now)
        r.spar_tick()
        self.assertIn("more personality than most hardware", r.hint(turns[-1], "robot"))
        self.assertIn("more personality than most hardware", r.hint("what do you think of dummy?", "voice"))

    def test_what_he_says_to_tudor_about_him_counts_too(self):
        r, _, _, _, _ = make(level="max")
        r.turn_started("what do you think of dummy?", "voice")
        r.turn_done("He's a high-torque golden retriever with an attitude problem.")
        self.assertIn("high-torque golden retriever", r.hint("dummy, say hi", "voice"))

    def test_only_turns_about_him_count(self):
        r, _, _, _, _ = make(level="max")
        r.turn_started("what's the weather?", "voice")
        r.turn_done("Sunny, twelve degrees, sir.")
        self.assertNotIn("Sunny", r.hint("what do you think of dummy?", "voice"))

    def test_only_the_last_few_once_each(self):
        r, _, _, _, _ = make(level="max")
        for i in range(SAID_KEEP + 2):
            r.turn_started("tell dummy something", "voice")
            r.turn_done(f"Line number {i}, Dummy.")
        r.turn_started("tell dummy something", "voice")
        r.turn_done(f"Line number {SAID_KEEP + 1}, Dummy.")  # again: listed once
        h = r.hint("dummy?", "voice")
        self.assertNotIn("Line number 0,", h)
        self.assertNotIn("Line number 1,", h)
        self.assertIn("Line number 2,", h)
        self.assertEqual(h.count(f"Line number {SAID_KEEP + 1},"), 1)

    def test_the_framing_comes_first(self):
        r, _, _, _, _ = make(level="max")
        r.turn_started("dummy?", "voice")
        r.turn_done("Dummy, you clumsy goofball.")
        self.assertTrue(r.hint("dummy?", "voice").startswith(HINT))

    def test_no_list_off_banter(self):
        r, _, _, box, _ = make(level="max")
        r.turn_started("dummy?", "voice")
        r.turn_done("Dummy, you clumsy goofball.")
        box["mode"] = "focus"
        self.assertEqual(r.hint("dummy?", "voice"), "")


if __name__ == "__main__":
    unittest.main()
