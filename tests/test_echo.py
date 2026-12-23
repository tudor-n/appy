"""Giving the ReSpeaker what the speakers play, with a fake pactl: no real sound server."""
import contextlib
import io
import subprocess
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import echo
from echo import EchoCancel, Said, board_sink, own_voice

BOARD = "alsa_output.usb-Seeed_Studio_reSpeaker_XVF3800_4-Mic_Array_1-00.analog-stereo"
LAPTOP = "alsa_output.pci-0000_00_1f.3.analog-stereo"
PEBBLES = "alsa_output.usb-Creative_Pebble_V3-00.analog-stereo"
OTHERS_MODULE = "module-loopback\tsource=x.monitor sink=y"


class FakePactl:
    """Sinks, modules and the default sink; `calls` is every command run."""

    def __init__(self, default=LAPTOP):
        self.sinks = {LAPTOP: 63, BOARD: 484}
        self.default = default
        self.modules = {1: "libpipewire-module-rt\t{\n    nice.level = -11\n}", 50: OTHERS_MODULE}
        self.next = 100
        self.calls = []
        self.broken = None  # an exception to raise instead of answering
        self.lost_load = False  # the next load works, but its answer never comes

    def __call__(self, cmd, **kwargs):
        assert cmd[0] == "pactl" and kwargs.get("timeout"), cmd
        args = cmd[1:]
        self.calls.append(args)
        if self.broken:
            raise self.broken
        out, code = "", 0
        if args == ["list", "sinks", "short"]:
            out = "".join(f"{i}\t{name}\tPipeWire\ts16le 2ch 16000Hz\tIDLE\n" for name, i in self.sinks.items())
        elif args == ["list", "modules", "short"]:
            out = "".join(f"{i}\t{rest}\n" for i, rest in self.modules.items())
        elif args == ["get-default-sink"]:
            out = self.default + "\n"
        elif args[0] == "set-default-sink":
            self.default = args[1]
        elif args[0] == "load-module":
            self.next += 1
            self.modules[self.next] = "\t".join([args[1], " ".join(args[2:])])
            if self.lost_load:
                self.lost_load = False
                raise subprocess.TimeoutExpired(cmd, 2)
            out = f"{self.next}\n"
        elif args[0] == "unload-module":
            code = 0 if self.modules.pop(int(args[1]), None) else 1
        elif args[0] not in ("set-sink-volume", "set-source-volume"):
            raise AssertionError(args)
        return SimpleNamespace(stdout=out, stderr="", returncode=code)

    def did(self, what):
        return [c for c in self.calls if c[0] == what]

    @property
    def copies(self):
        return {i: rest for i, rest in self.modules.items() if echo.MARKER in rest}


class EchoTests(unittest.TestCase):
    def setUp(self):
        self.pactl = FakePactl()
        self.hears = True  # the ReSpeaker is the mic, with audio arriving
        self.out = io.StringIO()
        printed = contextlib.redirect_stdout(self.out)
        printed.__enter__()
        self.addCleanup(printed.__exit__, None, None, None)

    def make(self, mode="copy"):
        return EchoCancel(mode, lambda: self.hears, run=self.pactl)

    @property
    def printed(self):
        return self.out.getvalue().splitlines()

    def test_board_sink(self):
        self.assertEqual(board_sink(f"63\t{LAPTOP}\tPipeWire\n484\t{BOARD}\tPipeWire\n"), BOARD)
        self.assertIsNone(board_sink(f"63\t{LAPTOP}\tPipeWire\n"))
        self.assertIsNone(board_sink(""))

    def test_off_runs_nothing(self):
        for mode in ("off", "", " OFF "):
            e = self.make(mode)
            e.start()
            e.check()
            self.assertFalse(e.on or e.active())
            e.stop()
        self.assertEqual((self.pactl.calls, self.printed), ([], []))

    def test_an_unknown_mode_is_off(self):
        e = self.make("loud")
        e.start()
        e.check()
        self.assertFalse(e.active())
        self.assertEqual(self.pactl.calls, [])
        self.assertEqual(len(self.printed), 1)
        self.assertIn("loud", self.printed[0])

    def test_copy_goes_from_the_speakers_to_the_board(self):
        e = self.make()
        self.assertFalse(e.active())
        with mock.patch.dict("os.environ", {"APPY_ECHO_LATENCY_MS": ""}):
            e.check()
        (load,) = self.pactl.did("load-module")
        self.assertEqual(load[1], "module-loopback")
        for arg in (f"source={LAPTOP}.monitor", f"sink={BOARD}", "latency_msec=20",
                    # else the copy would move to the speakers when the board goes
                    "source_dont_move=true", "sink_dont_move=true"):
            self.assertIn(arg, load)
        self.assertIn(["set-source-volume", f"{LAPTOP}.monitor", "100%"], self.pactl.calls)
        self.assertIn(["set-sink-volume", BOARD, "100%"], self.pactl.calls)
        self.assertEqual(self.pactl.did("set-default-sink"), [])
        self.assertTrue(e.active())

    def test_the_latency_setting(self):
        for value, used in (("50", 50), ("soon", 20), ("-5", 20)):
            self.pactl = FakePactl()
            with mock.patch.dict("os.environ", {"APPY_ECHO_LATENCY_MS": value}):
                self.make().check()
            self.assertIn(f"latency_msec={used}", self.pactl.did("load-module")[0])

    def test_active_needs_the_respeaker_as_the_mic_and_runs_nothing(self):
        e = self.make()
        e.check()
        calls = len(self.pactl.calls)
        self.hears = False
        self.assertFalse(e.active())
        self.hears = True
        self.assertFalse(e.active())  # it was away: only a check can tell the copy still works
        self.assertEqual(len(self.pactl.calls), calls)
        e.check()
        self.assertTrue(e.active())

    def test_a_check_with_nothing_new_changes_nothing(self):
        e = self.make()
        for _ in range(3):
            e.check()
        self.assertEqual(len(self.pactl.did("load-module")), 1)
        self.assertEqual(self.pactl.did("unload-module"), [])
        self.assertEqual(len(self.pactl.did("set-sink-volume")), 1)
        self.assertEqual(len(self.printed), 1)

    def test_copy_never_feeds_the_board_to_itself(self):
        self.pactl.default = BOARD
        e = self.make()
        e.check()
        self.assertEqual(self.pactl.copies, {})
        self.assertTrue(e.active())
        self.pactl.default = LAPTOP
        e.check()
        self.assertEqual(len(self.pactl.copies), 1)
        self.pactl.default = BOARD
        e.check()
        self.assertEqual(self.pactl.copies, {})
        self.assertTrue(e.active())

    def test_new_speakers_rebuild_the_copy(self):
        e = self.make()
        e.check()
        (old,) = self.pactl.copies
        self.pactl.sinks[PEBBLES] = 500
        self.pactl.default = PEBBLES
        e.check()
        self.assertEqual(self.pactl.did("unload-module"), [["unload-module", str(old)]])
        ((_, args),) = self.pactl.copies.items()
        self.assertIn(f"source={PEBBLES}.monitor", args)
        self.assertTrue(e.active())

    def test_the_board_unplugged_and_back(self):
        e = self.make()
        e.check()
        self.hears = False
        del self.pactl.sinks[BOARD]
        self.assertFalse(e.active())
        e.check()
        self.assertEqual(self.pactl.copies, {})
        self.hears = True
        self.assertFalse(e.active())
        self.pactl.sinks[BOARD] = 600
        self.assertFalse(e.active())
        e.check()
        self.assertTrue(e.active())
        self.assertEqual(len(self.pactl.copies), 1)

    def test_replugged_between_two_checks(self):
        e = self.make()
        e.check()
        (old,) = self.pactl.copies
        self.pactl.sinks[BOARD] = 600  # the same name, a new device: the old copy goes nowhere
        e.check()
        self.assertEqual(len(self.pactl.copies), 1)
        self.assertNotIn(old, self.pactl.copies)

    def test_a_copy_that_vanished_is_made_again(self):
        e = self.make()
        e.check()
        self.pactl.modules.clear()  # PipeWire was restarted
        e.check()
        self.assertEqual(len(self.pactl.copies), 1)
        self.assertEqual(self.pactl.did("unload-module"), [])
        self.assertTrue(e.active())

    def test_a_crashed_appys_copy_is_unloaded_and_nothing_else(self):
        self.pactl.modules[70] = f"module-loopback\tsource=a.monitor sink=b sink_input_properties=node.name={echo.MARKER}"
        self.make().check()
        self.assertEqual(self.pactl.did("unload-module"), [["unload-module", "70"]])
        self.assertIn(50, self.pactl.modules)
        self.assertEqual(len(self.pactl.copies), 1)

    def test_a_copy_whose_answer_never_came_isnt_left_behind(self):
        e = self.make()
        self.pactl.lost_load = True
        e.check()
        self.assertFalse(e.active())
        e.check()
        self.assertTrue(e.active())
        self.assertEqual(len(self.pactl.copies), 1)
        self.pactl.lost_load = True
        self.pactl.sinks[BOARD] = 600
        e.check()
        e.stop()
        self.assertEqual(self.pactl.copies, {})

    def test_pactl_failing_is_said_once_and_recovers(self):
        e = self.make()
        e.check()
        for broken in (subprocess.TimeoutExpired("pactl", 2), FileNotFoundError("pactl")):
            self.pactl.broken = broken
            before = len(self.pactl.calls)
            e.check()
            self.assertEqual(len(self.pactl.calls), before + 1)  # gave up at the first
            self.assertFalse(e.active())
        self.assertEqual(len(self.printed), 2)
        self.pactl.broken = None
        e.check()
        self.assertTrue(e.active())
        self.assertEqual(len(self.pactl.did("load-module")), 1)  # the copy was there all along
        self.assertEqual(len(self.printed), 3)
        self.pactl.broken = OSError()
        e.stop()  # doesn't raise

    def test_stop_unloads_only_its_own_module(self):
        e = self.make()
        e.check()
        (own,) = self.pactl.copies
        e.stop()
        self.assertEqual(self.pactl.did("unload-module"), [["unload-module", str(own)]])
        self.assertIn(50, self.pactl.modules)
        self.assertEqual(self.pactl.did("set-default-sink"), [])
        self.assertFalse(e.active())
        e.check()  # a check that was still to come
        e.stop()
        self.assertEqual(self.pactl.copies, {})
        self.assertEqual(len(self.pactl.did("unload-module")), 1)

    def test_stop_leaves_a_module_that_only_has_its_number(self):
        e = self.make()
        e.check()
        (own,) = self.pactl.copies
        self.pactl.modules[own] = OTHERS_MODULE  # PipeWire was restarted and counts from the start
        e.stop()
        self.assertEqual(self.pactl.did("unload-module"), [])

    def test_the_thread_checks_and_stop_ends_it(self):
        with mock.patch("echo.CHECK_S", 0.01):
            e = self.make()
            e.start()
            deadline = time.monotonic() + 5
            while not e.active() and time.monotonic() < deadline:
                time.sleep(0.005)
            self.assertTrue(e.active())
            e.stop()
            e._thread.join(5)
            self.assertFalse(e._thread.is_alive())
        self.assertEqual(self.pactl.copies, {})

    def test_a_hanging_pactl_doesnt_hold_up_start(self):
        held = threading.Event()
        self.addCleanup(held.set)

        def hang(cmd, **kwargs):
            held.wait(5)
            raise subprocess.TimeoutExpired(cmd, 2)
        e = EchoCancel("copy", lambda: True, run=hang)
        began = time.monotonic()
        e.start()
        self.assertFalse(e.active())
        self.assertLess(time.monotonic() - began, 1)
        held.set()
        e.stop()

    # ---------- board mode ----------
    def test_board_mode_restores_the_old_default(self):
        e = self.make("board")
        e.check()
        self.assertEqual(self.pactl.default, BOARD)
        self.assertTrue(e.active())
        self.assertEqual(self.pactl.copies, {})
        self.assertEqual(self.pactl.did("set-sink-volume"), [])  # his speakers' volume is his
        e.stop()
        self.assertEqual(self.pactl.default, LAPTOP)

    def test_board_mode_unplugged_and_back(self):
        e = self.make("board")
        e.check()
        del self.pactl.sinks[BOARD]
        self.pactl.default = PEBBLES  # where PipeWire goes meanwhile
        e.check()
        self.assertFalse(e.active())
        self.pactl.sinks[BOARD] = 600
        e.check()
        self.assertEqual(self.pactl.default, BOARD)
        self.assertTrue(e.active())
        e.stop()
        self.assertEqual(self.pactl.default, LAPTOP)  # from before Appy

    def test_board_mode_leaves_speakers_he_picks_himself(self):
        e = self.make("board")
        e.check()
        self.pactl.default = PEBBLES
        e.check()
        self.assertEqual(self.pactl.default, PEBBLES)
        self.assertFalse(e.active())
        e.stop()
        self.assertEqual(self.pactl.default, PEBBLES)

    def test_board_mode_that_was_the_default_already(self):
        self.pactl.default = BOARD
        e = self.make("board")
        e.check()
        self.assertTrue(e.active())
        e.stop()
        self.assertEqual(self.pactl.did("set-default-sink"), [])


class OwnVoiceTests(unittest.TestCase):
    def test_own_voice(self):
        reply = "Dummy waved at you, sir. The print is done in ten minutes."
        self.assertTrue(own_voice("the print is done in 10 minutes", reply))
        self.assertTrue(own_voice("Dummy waved at you", reply))
        for real in ["stop", "yes", "Dummy, stop", "Appy, what about tomorrow", "Dummy, wave"]:
            self.assertFalse(own_voice(real, reply), real)

    def test_only_one_run_of_it_in_order(self):
        reply = "I can play some jazz. It rains tomorrow, so take the umbrella with you to work."
        self.assertFalse(own_voice("can you play the umbrella tomorrow", reply))
        self.assertFalse(own_voice("umbrella the take", reply))
        self.assertTrue(own_voice("it rains tomorrow so take umbrella with you", reply))
        self.assertFalse(own_voice("so take the umbrella no wait play some jazz", reply))
        self.assertFalse(own_voice("play some jazz", ""))
        self.assertFalse(own_voice("", reply))

    def test_said_this_turn_or_just_before(self):
        now = [100.0]
        said = Said(lambda: now[0])
        self.assertEqual(said.near(None), "")
        said.add("It's ten past four.")
        said.add("Anything else, sir?")
        now[0] = 150.0  # a long turn: all of it counts
        self.assertEqual(said.near(None), "It's ten past four. Anything else, sir?")
        said.turn_done()
        now[0] = 160.0  # transcribed late: it counts from when it was begun
        self.assertIn("ten past four", said.near(152.9))
        self.assertEqual(said.near(153.1), "")
        self.assertEqual(said.near(None), "")
        said.add("Next one.")
        self.assertEqual(said.near(160.0), "Next one.")
        self.assertEqual(said.near(152.0), "It's ten past four. Anything else, sir? Next one.")
        now[0] = 1000.0
        said.turn_done()
        self.assertEqual(said.near(152.0), "Next one.")  # the old ones are forgotten

    def test_the_speaker_says_what_its_given(self):
        import queue
        from voice import Speaker
        given = []
        speaker = Speaker.__new__(Speaker)
        speaker.on_text = given.append
        speaker._activity = mock.Mock()
        speaker.speech_queue, speaker.audio_queue = queue.Queue(), queue.Queue()
        speaker.speak("Hello, sir.")
        speaker.speak("  ")
        speaker.play([0.0], "Bye, sir.")
        self.assertEqual(given, ["Hello, sir.", "Bye, sir."])


class WiringTests(unittest.TestCase):
    """main.py's side, read from its source: main() can't run in a test."""

    def setUp(self):
        from pathlib import Path
        self.src = (Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")

    def test_made_after_the_ear_and_stopped_before_the_slow_parts(self):
        src = self.src
        self.assertLess(src.index("ear.start()"), src.index("echo_cancel.start()"))
        self.assertIn("ear.open_while = echo_cancel.active", src)
        self.assertIn("hearing_workaround.cancelling = echo_cancel.active", src)
        final = src[src.rindex("    finally:\n"):]
        self.assertLess(final.index("echo_cancel.stop()"), final.index("log.end("))

    def test_his_own_voice_goes_nowhere(self):
        body = self.src[self.src.index("def _voice_forwarder"):self.src.index("def say_ready")]
        self.assertLess(body.index("own_voice("), body.index("robots.heard_now("))
        self.assertIn("echo_cancel.on and", body)


if __name__ == "__main__":
    unittest.main()
