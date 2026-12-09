"""QA 2026-12-09: remark lines came from one fixed example per place, and the model copied it
(78% near-copies in the harness; 46 real replies opened "Back to the desk?"). Code now picks an
angle per remark instead: rotated, never the same twice in a row, and true to the hour."""
import random
import unittest

from presence.turns import Angles, offer_keys, remark_turn

DESK = {"led": True, "music": True, "tasks": ["Fix the arm"], "projects": ["Appy"]}


class AngleTests(unittest.TestCase):
    def angles(self, seed=0):
        return Angles(random.Random(seed))

    def test_never_the_same_twice_in_a_row(self):
        for seed in range(20):
            a = self.angles(seed)
            picks = [a.pick(15, tasks=True, facts=True, back=False) for _ in range(60)]
            for one, two in zip(picks, picks[1:]):
                self.assertNotEqual(one, two)

    def test_it_goes_round_them_all(self):
        a = self.angles()
        fits = len(a.names()) - 1                   # all but the early start, at 22:00
        picks = [a.pick(22, tasks=True, facts=True, back=False) for _ in range(fits)]
        self.assertEqual(len(set(picks)), fits)

    def test_the_hour_angle_only_when_the_hour_is_worth_a_word(self):
        # the blind judge caught "It's getting dark" said at 15:00
        for hour in (11, 13, 15, 17):
            a = self.angles()
            texts = [a.pick(hour, tasks=True, facts=True, back=False) for _ in range(40)]
            self.assertFalse([t for t in texts if "late" in t or "early" in t], hour)
        late = self.angles()
        self.assertTrue([t for t in (late.pick(23, True, True, False) for _ in range(40)) if "late" in t])
        early = self.angles()
        self.assertTrue([t for t in (early.pick(7, True, True, False) for _ in range(40)) if "early" in t])

    def test_no_guess_without_something_real_to_guess_from(self):
        # harness 2026-12-09: "a dry guess at what he's up to" gave "troubleshooting a failed
        # print" with no print failed. A guess only from his tasks, and it says so
        for facts in (False, True):
            a = self.angles()
            texts = [a.pick(15, tasks=False, facts=facts, back=False) for _ in range(40)]
            self.assertFalse([t for t in texts if "guess" in t], facts)
        a = self.angles()
        guesses = [t for t in (a.pick(15, True, True, False) for _ in range(40)) if "guess" in t]
        self.assertTrue(guesses)
        self.assertTrue(all("today's tasks" in t for t in guesses))

    def test_tasks_and_whats_on_only_when_there_are_some(self):
        a = self.angles()
        texts = [a.pick(15, tasks=False, facts=False, back=False) for _ in range(40)]
        self.assertFalse([t for t in texts if "task" in t])
        self.assertFalse([t for t in texts if "what's on" in t])

    def test_one_angle_at_a_time_still_never_repeats(self):
        a = self.angles()
        first = a.pick(15, False, False, False)
        self.assertNotEqual(first, a.pick(15, False, False, False))


class RemarkTurnAngleTests(unittest.TestCase):
    def test_no_example_line_to_copy(self):
        texts = [remark_turn("desk", 15, DESK), remark_turn("workbench", 15, {"music": False}),
                 remark_turn("corner", 15, {"lamp": False}),
                 remark_turn("desk", 15, DESK, back=("corner", 12)),
                 remark_turn("corner", 15, {"printer": {"state": "idle", "file": None, "light": True}}),
                 remark_turn("corner", 15, {"printer": {"state": "printing", "file": "gripper",
                                                       "percent": 64, "minutes_left": 40,
                                                       "asked": True}})]
        for text in texts:
            self.assertNotIn('like: "', text)
            self.assertNotIn("sir?", text)
            self.assertNotIn("the tone, don't repeat it", text)

    def test_the_angle_is_in_the_turn(self):
        a = Angles(random.Random(3))
        b = Angles(random.Random(3))
        text = remark_turn("desk", 15, DESK, angles=a)
        self.assertIn(b.pick(15, tasks=True, facts=True, back=False), text)

    def test_the_lines_vary(self):
        a = Angles(random.Random(1))
        texts = [remark_turn("desk", 15, DESK, back=("corner", 12), angles=a) for _ in range(6)]
        self.assertGreaterEqual(len(set(texts)), 4)

    def test_back_lines_dont_open_with_back(self):
        # 81% still opened with "Back" once the example went (harness, report 2)
        self.assertIn("don't open with \"back\"",
                      remark_turn("desk", 15, DESK, back=("corner", 12)).lower())
        self.assertNotIn("don't open with", remark_turn("desk", 15, DESK))

    def test_short_and_spoken(self):
        self.assertIn("one short, spoken line", remark_turn("desk", 15, DESK))

    def test_without_an_offer_no_question(self):
        # QA 2026-12-09: 71/85 stress-day lines asked something, mostly offers
        for text in (remark_turn("desk", 15, {**DESK, "led": False}, offer=False),
                     remark_turn("workbench", 15, {"music": True})):        # nothing to offer
            self.assertIn("ask no question", text)
        self.assertNotIn("ask no question", remark_turn("desk", 15, {**DESK, "led": False}))

    def test_offers_left_out(self):
        text = remark_turn("corner", 15, {"lamp": False, "music": False}, skip={"lamp"})
        offers = text.split("only of")[1]
        self.assertIn("music", offers)
        self.assertNotIn("lamp", offers)
        self.assertIn("ask no question", remark_turn("corner", 15, {"lamp": False}, skip={"lamp"}))
        self.assertEqual(offer_keys("corner", {"lamp": False, "music": False, "led": False}),
                         ["lamp", "music"])
        self.assertEqual(offer_keys("corner", {"lamp": False, "music": False}, skip={"music"}),
                         ["lamp"])

    def test_no_offer_after_a_no(self):
        text = remark_turn("desk", 15, {**DESK, "led": False}, offer=False)
        self.assertIn("make no offer", text.lower())
        self.assertNotIn("only of", text)
        done = {"state": "finished", "file": "gripper", "news": True, "light": True}
        self.assertNotIn("note it", remark_turn("corner", 15, {"printer": done}, offer=False))


if __name__ == "__main__":
    unittest.main()
