"""Fifi's "fi-fi" isn't a line for Appy (squeak.py)."""
import types
import unittest

import numpy as np

import squeak
from squeak import is_fifi

RATE = squeak.RATE


def voice(hz_from, hz_to, seconds, lowest=0, level=0.2):
    """A buzzing voice that glides, with nothing under `lowest` Hz."""
    t = np.arange(int(RATE * seconds)) / RATE
    hz = np.linspace(hz_from, hz_to, len(t))
    phase = 2 * np.pi * np.cumsum(hz) / RATE
    sound = sum(np.sin(n * phase) / n * (n * hz > lowest) * (n * hz < 7000) for n in range(1, 40))
    return (level * sound / np.abs(sound).max() * np.hanning(len(t)) ** 0.3).astype(np.float32)


def quiet(seconds):
    return np.random.default_rng(3).normal(0, 0.002, int(RATE * seconds)).astype(np.float32)


FIFI = np.concatenate([quiet(0.3), voice(430, 480, 0.13, 300), quiet(0.05), voice(540, 600, 0.28, 300), quiet(0.5)])
PERSON = np.concatenate([quiet(0.3), voice(130, 110, 0.6), quiet(0.1), voice(120, 95, 0.5), quiet(0.5)])


class IsFifiTests(unittest.TestCase):
    def test_her_and_a_person(self):
        self.assertTrue(is_fifi(FIFI))
        self.assertFalse(is_fifi(PERSON))
        self.assertFalse(is_fifi(np.concatenate([quiet(0.3), voice(230, 210, 0.8), quiet(0.5)])))  # a higher voice

    def test_a_line_said_together_with_her_stays(self):
        self.assertFalse(is_fifi(np.concatenate([PERSON * 0.3, FIFI])))
        self.assertFalse(is_fifi(np.concatenate([FIFI, PERSON * 0.3])))

    def test_nothing_much(self):
        for audio in (np.zeros(0, np.float32), np.zeros(500, np.float32), np.zeros(RATE, np.float32), quiet(1)):
            self.assertFalse(is_fifi(audio))


class HearingTests(unittest.TestCase):
    def ear(self, text):
        import hearing
        ear = object.__new__(hearing.Ear)
        ear.hotwords, ear._asr_failed = None, 0
        ear.asr = types.SimpleNamespace(transcribe=lambda audio, **_: ([types.SimpleNamespace(text=text)], None))
        return ear

    def test_what_whisper_makes_of_her_is_dropped(self):
        self.assertIsNone(self.ear("Tee Tee Tee Tee")._recognize(FIFI))
        self.assertEqual(self.ear("That was Fifi.")._recognize(PERSON), "That was Fifi.")

    def test_a_stop_never_is(self):
        self.assertEqual(self.ear("Dummy, stop!")._recognize(FIFI), "Dummy, stop!")


if __name__ == "__main__":
    unittest.main()
