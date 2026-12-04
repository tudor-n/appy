import random
import unittest

import numpy as np

from presence.byes import BYES, Byes


class ByesTests(unittest.TestCase):
    def test_short_lines_no_questions(self):
        # said as he walks out: a few words, nothing to answer
        self.assertGreaterEqual(len(BYES), 15)
        for line, expression in BYES:
            self.assertLessEqual(len(line.split()), 7, line)
            self.assertNotIn("?", line)
            self.assertIn(expression, ("neutral", "happy", "skeptical"))

    def test_no_line_twice_until_all_are_used(self):
        byes = Byes(lambda text: None, rng=random.Random(1))
        first = [byes.next()[0] for _ in range(len(BYES))]
        self.assertEqual(len(set(first)), len(BYES))
        self.assertNotEqual(byes.next()[0], first[-1])   # nor back to back across rounds

    def test_audio_is_made_once_ahead_of_time(self):
        made = []

        def render(text):
            made.append(text)
            return np.zeros(10, np.float32)

        byes = Byes(render, rng=random.Random(1))
        byes.warm()
        self.assertEqual(sorted(made), sorted(line for line, _ in BYES))
        line, _ = byes.next()
        self.assertEqual(len(byes.audio(line)), 10)
        self.assertEqual(len(made), len(BYES))

    def test_no_audio_yet_is_none_and_a_broken_voice_is_survived(self):
        def render(text):
            raise RuntimeError("tts down")

        byes = Byes(render)
        byes.warm()
        self.assertIsNone(byes.audio(BYES[0][0]))
        self.assertIsNone(Byes(lambda t: None).audio("never made"))
