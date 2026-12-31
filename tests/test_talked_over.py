"""Appy talked over: what shows while he's paused, and who decides whether he goes on
(talked_over.py). Real threads and the real speaker, on made-up hardware."""
import contextlib
import io
import queue
import threading
import time
import unittest
from types import SimpleNamespace

from speech_text import Spoken
from status import StatusTracker


def quietly(case):
    ctx = contextlib.redirect_stdout(io.StringIO())
    out = ctx.__enter__()
    case.addCleanup(ctx.__exit__, None, None, None)
    return out


class StatusTests(unittest.TestCase):
    def setUp(self):
        self.shown = []
        self.status = StatusTracker(self.shown.append)
        self.status.begin_turn(queued=False)
        self.status.set_phase("replying")
        self.status.set_audio("queued")
        self.status.set_audio("playing")
        self.assertEqual(self.shown, ["thinking", "speaking"])
        self.shown.clear()

    def test_paused_he_listens_and_then_speaks_again(self):
        self.status.interrupted()  # the UI is sent a "wake" with it
        self.status.set_audio("paused")
        self.status.set_phase("idle")  # the model is done: he's only waiting to go on
        self.status.speech_discarded()  # another utterance was noise
        self.assertEqual(self.shown, [])  # nothing over the listening face
        self.status.carry_on()
        self.status.set_audio("playing")
        self.assertEqual(self.shown, ["speaking"])
        self.status.set_audio("silent")
        self.assertEqual(self.shown, ["speaking", "idle"])

    def test_paused_while_he_thinks(self):
        self.status.set_audio("silent")
        self.status.set_phase("thinking")
        self.shown.clear()
        self.status.interrupted()
        self.status.carry_on()
        self.assertEqual(self.shown, ["thinking"])

    def test_cut_off_for_his_next_line_never_shows_idle_or_speaking(self):
        self.status.interrupted()
        self.status.set_audio("paused")
        self.status.cut_off()
        self.status.set_audio("silent")
        self.status.set_phase("idle")
        self.assertEqual(self.shown, [])
        self.status.begin_turn(queued=False)
        self.assertEqual(self.shown, ["thinking"])
        self.status.set_phase("replying")
        self.status.set_audio("playing")
        self.assertEqual(self.shown, ["thinking", "speaking"])

    def test_cut_off_with_a_tool_running(self):
        self.status.set_phase("thinking")
        self.status.interrupted()
        self.status.set_audio("paused")
        self.shown.clear()
        self.status.cut_off()
        self.status.set_audio("silent")
        self.assertEqual(self.shown, ["thinking"])

    def test_hushed_he_ends_idle(self):
        self.status.interrupted()
        self.status.set_audio("paused")
        self.status.cut_off()
        self.status.set_audio("silent")
        self.status.set_phase("idle")
        self.status.speech_discarded()
        self.assertEqual(self.shown, ["idle"])
        self.status.set_audio("playing")  # a bye has no begin_turn
        self.assertEqual(self.shown, ["idle", "speaking"])


if __name__ == "__main__":
    unittest.main()
