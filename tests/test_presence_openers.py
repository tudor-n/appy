import random
import unittest

from presence.openers import KINDS, Kinds, OpenerClock


class ClockBase(unittest.TestCase):
    def setUp(self):
        self.t = 1000.0
        self.c = OpenerClock(clock=lambda: self.t, rng=random.Random(7))

    def wait_due(self, limit=100000.0, step=1.0):
        """Seconds until an opener comes due."""
        start = self.t
        while not self.c.opener_due():
            self.t += step
            if self.t - start > limit:
                self.fail("no opener came due")
        return self.t - start


class OpenerClockTests(ClockBase):
    def test_first_gap_is_within_4_to_15_min(self):
        for seed in range(30):
            self.t = 1000.0
            self.c = OpenerClock(clock=lambda: self.t, rng=random.Random(seed))
            waited = self.wait_due()
            self.assertGreaterEqual(waited, 240)
            self.assertLessEqual(waited, 901)

    def test_gap_grows_after_each_opener(self):
        gaps = []
        for _ in range(4):
            gaps.append(self.wait_due())
            self.c.said("opener")
        for before, after in zip(gaps, gaps[1:]):
            self.assertGreaterEqual(after, before * 1.5 - 1)
            self.assertLessEqual(after, before * 2.5 + 1)

    def test_his_turn_resets_to_a_fresh_first_gap(self):
        for _ in range(3):
            self.wait_due()
            self.c.said("opener")
        self.c.his_turn()
        waited = self.wait_due()
        self.assertGreaterEqual(waited, 240)
        self.assertLessEqual(waited, 901)

    def test_speech_resets_without_music_not_with_it(self):
        self.t += 200
        self.c.heard(music=True)   # lyrics: the quiet goes on
        self.assertLessEqual(self.wait_due(), 901 - 200)
        self.c.said("opener")
        self.c.his_turn()          # back to a first gap
        self.t += 200
        self.c.heard(music=False)  # someone talking (a call, a visitor): the quiet starts over
        self.assertGreaterEqual(self.wait_due(), 240)

    def test_two_ignored_make_backoff_due(self):
        self.wait_due()
        self.c.said("opener")
        self.t += 181
        self.assertFalse(self.c.backoff_due())
        self.c.said("event")
        self.t += 179
        self.assertFalse(self.c.backoff_due())  # not ignored yet: he has till 180 s
        self.t += 2
        self.assertTrue(self.c.backoff_due())

    def test_an_answer_resets_the_ignored_count(self):
        self.wait_due()
        self.c.said("opener")
        self.t += 200                           # one ignored
        self.wait_due()
        self.c.said("opener")
        self.t += 60
        self.c.his_turn()                       # answered
        self.t += 300
        self.assertFalse(self.c.backoff_due())
        self.wait_due()
        self.c.said("opener")
        self.t += 200                           # one ignored again, not two
        self.assertFalse(self.c.backoff_due())

    def test_a_turn_after_the_reply_window_is_not_an_answer(self):
        self.c.said("event")
        self.t += 200                           # ignored
        self.c.his_turn()                       # talks later: not an answer, but a fresh start
        self.c.said("event")
        self.t += 200
        self.assertFalse(self.c.backoff_due())  # his turn spoke first: the count starts over

    def test_backoff_silences_openers_and_events_for_an_hour(self):
        self.c.said("event")
        self.t += 181
        self.c.said("event")
        self.t += 181
        self.assertTrue(self.c.backoff_due())
        self.c.said("backoff")
        self.assertFalse(self.c.backoff_due())
        for _ in range(59):
            self.t += 60
            self.assertFalse(self.c.opener_due())
            self.assertFalse(self.c.event_ok())
        self.t += 61
        self.assertTrue(self.c.event_ok())
        self.wait_due()                         # openers come back, after a gap of their own

    def test_speaking_first_lifts_the_backoff(self):
        self.c.said("event")
        self.t += 181
        self.c.said("event")
        self.t += 181
        self.c.said("backoff")
        self.t += 600
        self.assertFalse(self.c.event_ok())
        self.c.his_turn()
        self.assertTrue(self.c.event_ok())
        waited = self.wait_due()
        self.assertGreaterEqual(waited, 240)
        self.assertLessEqual(waited, 901)

    def test_skip_opener_waits_the_grown_gap_without_awaiting(self):
        first = self.wait_due()
        self.c.skip_opener()
        self.assertFalse(self.c.opener_due())
        second = self.wait_due()
        self.assertGreaterEqual(second, first * 1.5 - 1)
        self.c.skip_opener()
        self.t += 10000
        self.assertFalse(self.c.backoff_due())  # nothing was said: nothing ignored

    def test_backoff_line_itself_isnt_awaited(self):
        self.c.said("event")
        self.t += 181
        self.c.said("event")
        self.t += 181
        self.c.said("backoff")
        self.t += 4000
        self.assertFalse(self.c.backoff_due())


class KindsTests(unittest.TestCase):
    def test_kinds_rotate_without_repeats(self):
        kinds = Kinds(random.Random(3))
        picks = [kinds.pick(list(KINDS)) for _ in range(50)]
        for start in range(0, 50, 5):  # every round of five has each kind once
            self.assertEqual(sorted(picks[start:start + 5]), sorted(KINDS))
        for a, b in zip(picks, picks[1:]):
            self.assertNotEqual(a, b)

    def test_kinds_skip_missing_material(self):
        kinds = Kinds(random.Random(1))
        picks = [kinds.pick(["room", "idea"]) for _ in range(10)]
        self.assertEqual(set(picks), {"room", "idea"})
        self.assertIsNone(kinds.pick([]))
        self.assertEqual(kinds.pick(["memory"]), "memory")  # one kind left: it comes again
        self.assertEqual(kinds.pick(["memory"]), "memory")


if __name__ == "__main__":
    unittest.main()
