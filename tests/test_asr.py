"""Which speech recogniser the ear gets, and that both answer the same way (asr.py)."""
import contextlib
import io
import os
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import asr


def quiet():
    return contextlib.redirect_stdout(io.StringIO())


class PickTests(unittest.TestCase):
    def load(self, env, cohere=None, whisper=None):
        cohere = cohere or mock.Mock(return_value="cohere")
        whisper = whisper or mock.Mock(return_value="whisper")
        out = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(out):
            got = asr.load(cohere=cohere, whisper=whisper)
        return got, out.getvalue(), cohere, whisper

    def test_cohere_by_default(self):
        got, _, _, whisper = self.load({})
        self.assertEqual(got, "cohere")
        whisper.assert_not_called()

    def test_whisper_when_asked_for(self):
        got, _, cohere, _ = self.load({"APPY_ASR": " Whisper "})
        self.assertEqual(got, "whisper")
        cohere.assert_not_called()

    def test_an_unknown_name_is_said_and_gives_the_default(self):
        got, said, _, _ = self.load({"APPY_ASR": "wisper"})
        self.assertEqual(got, "cohere")
        self.assertIn("wisper", said)

    def test_he_isnt_deaf_when_cohere_cant_load(self):
        got, said, _, _ = self.load({}, cohere=mock.Mock(side_effect=RuntimeError("out of memory")))
        self.assertEqual(got, "whisper")
        self.assertIn("out of memory", said)


class CohereTests(unittest.TestCase):
    def make(self, text="Turn the lamp off.", generate=None):
        made = asr.Cohere.__new__(asr.Cohere)
        made._lock = threading.Lock()
        made._hear = generate or (lambda audio, phrases: text)
        return made

    def test_answers_as_whisper_does_and_takes_its_settings(self):
        segments, _ = self.make(" Turn the lamp off. ").transcribe(
            np.zeros(16000, np.float32), language="en", beam_size=3, initial_prompt="x", hotwords="Kiss")
        self.assertEqual([s.text for s in segments], ["Turn the lamp off."])

    def test_the_names_it_is_given_join_his_own(self):
        given = []
        made = self.make(generate=lambda audio, phrases: given.extend(phrases) or "")
        made.transcribe(np.zeros(9, np.float32), hotwords="Plini, Gary Moore,, Shaky")
        self.assertEqual(given[-3:], ["Plini", "Gary Moore", "Shaky"])
        self.assertIn("Appy", given)

    def test_nothing_heard_is_no_segments(self):
        self.assertEqual(list(self.make("").transcribe(np.zeros(16000, np.float32))[0]), [])

    def test_one_line_at_a_time(self):
        inside, most = 0, 0

        def generate(audio, phrases):
            nonlocal inside, most
            inside += 1
            most = max(most, inside)
            threading.Event().wait(0.02)
            inside -= 1
            return "hi"
        made = self.make(generate=generate)
        threads = [threading.Thread(target=made.transcribe, args=(np.zeros(9, np.float32),)) for _ in range(4)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(most, 1)


class NudgeTests(unittest.TestCase):
    """Pieces: 1 2 = "Appy", 1 2 3 = "Appy, play", 5 = "desk". 9 is the prompt."""

    def scores(self, line, given, phrases=((1, 2), (1, 2, 3), (5,))):
        import torch
        nudge = asr.Nudge(list, phrases, start=1)
        return nudge(torch.tensor([[9, *line]]), torch.tensor([given], dtype=torch.float32))[0].tolist()

    def test_a_plausible_first_piece_gains_and_an_unlikely_one_doesnt(self):
        got = self.scores([], [-1, -2, -2, -2, -1, -9])
        self.assertEqual(got, [-1, -2 + asr.NUDGE, -2, -2, -1, -9])

    def test_an_unfinished_word_gives_its_bonus_back(self):
        got = self.scores([1], [-1, -1, -2, -1, -1, -9])
        self.assertEqual(got[2], -2 + asr.NUDGE)
        self.assertEqual(got[4], -1 - asr.NUDGE)

    def test_a_finished_word_keeps_it(self):
        got = self.scores([1, 2], [-1, -9, -9, -2, -1, -9])
        self.assertEqual((got[0], got[3]), (-1, -2 + asr.NUDGE))

    def test_a_word_is_nudged_once_a_line(self):
        self.assertEqual(self.scores([5], [-1, -9, -9, -9, -1, -1])[5], -1)


def restarts_waits(sig) -> bool:
    """Is the signal's handler set so that it doesn't wake a thread that waits (SA_RESTART)?"""
    import ctypes
    about = (ctypes.c_ulong * 40)()
    ctypes.CDLL(None).sigaction(int(sig), None, about)
    return bool(about[17] & 0x10000000)


@unittest.skipUnless(os.getenv("APPY_TEST_GPU") and sys.platform == "linux", "APPY_TEST_GPU=1 loads the real model")
class RealTests(unittest.TestCase):
    def test_ctrl_c_still_wakes_the_main_loop_and_silence_is_nothing(self):
        import signal
        real = asr.Cohere()
        self.assertFalse(restarts_waits(signal.SIGINT))
        self.assertEqual(real.transcribe(np.zeros(3 * 16000, np.float32))[0], [])


class EarTests(unittest.TestCase):
    def ear(self, text, **about):
        from hearing import Ear
        ear = Ear.__new__(Ear)
        ear.hotwords, ear._asr_failed = None, 0
        ear.asr = SimpleNamespace(transcribe=lambda audio, **_: ([SimpleNamespace(text=text)], None), **about)
        return ear

    def test_projects_go_to_cohere_and_not_to_whisper(self):
        audio, asked = np.full(16000, 0.1, np.float32), []
        for about in ({}, {"prompted": False}):
            ear = self.ear("hi there", **about)
            ear.asr.transcribe = lambda audio, **given: asked.append(given["hotwords"]) or ([], None)
            ear.set_hotwords("Plini")
            ear.set_projects(["Shaky: the robot arm", ""])
            with quiet():
                ear._recognize(audio)
        self.assertEqual(asked, ["Plini", "Plini, Shaky"])

    def test_a_misheard_appy_play_leaves_the_ear_put_right(self):
        with quiet():
            heard = self.ear("Happy place, some Plini.", prompted=False)._recognize(np.full(16000, 0.1, np.float32))
        self.assertEqual(heard, "Appy, play some Plini.")

    def test_words_of_whispers_prompt_are_his_when_there_is_no_prompt(self):
        audio = np.full(16000, 0.1, np.float32)
        with quiet():
            self.assertIsNone(self.ear("talking about Dummy")._recognize(audio))
            self.assertEqual(self.ear("talking about Dummy", prompted=False)._recognize(audio),
                             "talking about Dummy")


if __name__ == "__main__":
    unittest.main()
