"""address.py: code, not the prompt, decides when Appy says "sir" or "boss" (QA 9 Dec: the prompt's
"roughly 2 in 5" gave 54-68%, "sir about 1 in 4" gave 0%, "now and then" gave 0%)."""
import random
import unittest

import address


class AddressTests(unittest.TestCase):
    def test_about_one_reply_in_three_never_two_in_a_row(self):
        # Tudor (12 Dec): "less name calling, more sir/boss"; it was about 1 in 5
        a = address.Address(rng=random.Random(7))
        picks = [a.pick("banter") for _ in range(2000)]
        rate = sum(bool(p) for p in picks) / len(picks)
        self.assertGreater(rate, 0.28)
        self.assertLess(rate, 0.38)
        self.assertFalse(any(x and y for x, y in zip(picks, picks[1:])))

    def test_mostly_sir_sometimes_boss(self):
        a = address.Address(rng=random.Random(3))
        picks = [p for p in (a.pick("banter") for _ in range(4000)) if p]
        sir = sum('"sir"' in p for p in picks)
        boss = sum('"boss"' in p for p in picks)
        self.assertEqual(sir + boss, len(picks))
        self.assertGreater(sir, 2 * boss)
        self.assertGreater(boss, 0)

    def test_focus_mode_gets_none(self):
        a = address.Address(rate=1.0, rng=random.Random(1))
        self.assertEqual([a.pick("focus") for _ in range(20)], [""] * 20)

    def test_a_turn_without_one_after_focus(self):
        a = address.Address(rate=1.0, rng=random.Random(1))
        self.assertTrue(a.pick("banter"))
        self.assertEqual(a.pick("banter"), "")  # never two in a row
        self.assertTrue(a.pick("banter"))

    def test_a_greeting_always_gets_one(self):
        a = address.Address(rate=0.0, rng=random.Random(1))
        self.assertTrue(all(a.pick("banter", greeting=True) for _ in range(20)))  # even in a row

    def test_a_greeting_in_focus_gets_none(self):
        a = address.Address(rng=random.Random(1))
        self.assertEqual(a.pick("focus", greeting=True), "")

    def test_the_turn_after_a_greeting_has_none(self):
        a = address.Address(rate=1.0, rng=random.Random(1))
        a.pick("banter", greeting=True)
        self.assertEqual(a.pick("banter"), "")

    def test_the_note_is_a_bracketed_paragraph_the_model_reads(self):
        a = address.Address(rate=1.0, rng=random.Random(1))
        note = a.pick("banter")
        self.assertTrue(note.startswith("[") and note.endswith("]"))
        self.assertIn("once", note)

    def test_join_skips_empty_parts(self):
        self.assertEqual(address.join("", ""), "")
        self.assertEqual(address.join("[seed]", ""), "[seed]")
        self.assertEqual(address.join("", "[sir]"), "[sir]")
        self.assertEqual(address.join("[seed]", "[sir]"), "[seed]\n\n[sir]")


if __name__ == "__main__":
    unittest.main()
