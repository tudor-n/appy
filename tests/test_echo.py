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
from echo import SPEAKERS, EchoCancel, Said, board_sink, own_voice

BOARD = "alsa_output.usb-Seeed_Studio_reSpeaker_XVF3800_4-Mic_Array_1-00.analog-stereo"
LAPTOP = "alsa_output.pci-0000_00_1f.3.analog-stereo"
PEBBLES = "alsa_output.usb-Creative_Pebble_V3-00.analog-stereo"
HDMI = "alsa_output.pci-0000_01_00.1.hdmi-stereo"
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
        self.muted = set()
        self.lost_load = False  # the next load works, but its answer never comes
        self.hidden = 40  # the board's second playback volume, of 60, which pactl doesn't show

    def amixer(self, args):
        assert args[:2] == ["-c", "3"] and args[3] == echo.HIDDEN_VOLUME, args
        if args[2] == "cset":
            self.hidden = int(args[4])
        return SimpleNamespace(returncode=0, stderr="", stdout=f"numid=6,iface=MIXER\n"
                               f"  ; type=INTEGER,access=rw---R--,values=1,min=0,max=60,step=0\n  : values={self.hidden}\n")

    def __call__(self, cmd, **kwargs):
        assert kwargs.get("timeout"), cmd
        if cmd[0] == "amixer":
            return self.amixer(cmd[1:])
        assert cmd[0] == "pactl", cmd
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
        elif args[0] == "get-sink-mute":
            assert kwargs["env"]["LC_ALL"] == "C"  # "Mute: yes" in any language
            out = f"Mute: {'yes' if args[1] in self.muted else 'no'}\n"
        elif args[0] == "set-default-sink":
            self.default = args[1]
        elif args[0] == "load-module":
            self.next += 1
            self.modules[self.next] = "\t".join([args[1], " ".join(args[2:])])
            if args[1] == "module-null-sink":
                self.sinks[SPEAKERS] = self.next + 1000
            if self.lost_load:
                self.lost_load = False
                raise subprocess.TimeoutExpired(cmd, 2)
            out = f"{self.next}\n"
        elif args[0] == "unload-module":
            gone = self.modules.pop(int(args[1]), None)
            code = 0 if gone else 1
            if gone and gone.startswith("module-null-sink"):
                del self.sinks[SPEAKERS]
                if self.default == SPEAKERS:
                    self.default = HDMI  # PipeWire's own pick, not his
        elif args[0] not in ("set-sink-volume", "set-source-volume"):
            raise AssertionError(args)
        return SimpleNamespace(stdout=out, stderr="", returncode=code)

    def did(self, what):
        return [c for c in self.calls if c[0] == what]

    @property
    def copies(self):
        """Every module of ours."""
        return {i: rest for i, rest in self.modules.items() if echo.MARKER in rest or SPEAKERS in rest}

    def loop_to(self, sink):
        """The one loopback into `sink`: its arguments."""
        (args,) = [rest.split() for rest in self.modules.values() if f"sink={sink}" in rest.split()]
        return args


class EchoTests(unittest.TestCase):
    def setUp(self):
        self.pactl = FakePactl()
        self.hears = True  # the ReSpeaker is the mic, with audio arriving
        self.now = 1000.0
        self.two_voices = mock.Mock()  # the board's setting over USB: tests/test_respeaker.py
        self.out = io.StringIO()
        printed = contextlib.redirect_stdout(self.out)
        printed.__enter__()
        self.addCleanup(printed.__exit__, None, None, None)

    def make(self, mode="copy"):
        return EchoCancel(mode, lambda: self.hears, run=self.pactl, clock=lambda: self.now, card=lambda: "3",
                          two_voices=self.two_voices)

    def settled(self, e):
        """Is it active once the clocks have had their time?"""
        self.now += echo.SETTLE_S
        return e.active()

    @property
    def printed(self):
        return self.out.getvalue().splitlines()

    def test_board_sink(self):
        self.assertEqual(board_sink(f"63\t{LAPTOP}\tPipeWire\n484\t{BOARD}\tPipeWire\n"), BOARD)
        self.assertIsNone(board_sink(f"63\t{LAPTOP}\tPipeWire\n"))
        self.assertIsNone(board_sink(""))

    def test_the_boards_setting_goes_with_the_cancelling(self):
        for mode in ("copy", "board"):
            self.two_voices.reset_mock()
            e = self.make(mode)
            e.start()
            until = time.monotonic() + 3
            while not self.two_voices.keep.called and time.monotonic() < until:
                time.sleep(0.01)
            self.two_voices.keep.assert_called()
            self.two_voices.put_back.assert_not_called()
            e.stop()
            self.two_voices.put_back.assert_called_once()

    def test_the_boards_setting_is_left_alone_with_nothing_in_place(self):
        self.off()
        del self.pactl.sinks[BOARD]
        e = self.make()
        with mock.patch.object(echo, "CHECK_S", 0.01):
            e.start()
            time.sleep(0.1)
            e.stop()
        self.two_voices.keep.assert_not_called()

    def test_a_board_that_does_not_answer_costs_the_checks_nothing(self):
        self.two_voices.keep.side_effect = lambda: hang.wait(5)
        hang = threading.Event()
        self.addCleanup(hang.set)
        e = self.make()
        e.start()
        time.sleep(0.2)
        started = time.monotonic()
        e.check()
        e.stop()
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(self.pactl.copies, {})

    LOOK = [["list", "modules", "short"]]  # all that off asks: is any of ours left?

    def off(self, mode="off"):
        e = self.make(mode)
        e.start()
        e._thread.join(timeout=3)
        e.check()
        self.assertFalse(e.on or e.active())
        return e

    def test_off_changes_nothing(self):
        for mode in ("off", "", " OFF "):
            self.pactl.calls = []
            self.off(mode).stop()
            self.assertEqual((self.pactl.calls, self.printed), (self.LOOK, []))

    def test_off_clears_away_what_a_killed_appy_left(self):
        self.make().check()  # killed: no stop()
        self.assertEqual(self.pactl.default, SPEAKERS)
        self.pactl.calls = []
        self.off().stop()
        self.assertEqual(self.pactl.copies, {})
        self.assertEqual(self.pactl.default, LAPTOP)
        self.assertEqual(self.pactl.modules[50], OTHERS_MODULE)
        self.assertEqual(self.pactl.did("load-module"), [])

    def test_off_with_no_sound_server_is_no_trouble(self):
        self.pactl.broken = subprocess.TimeoutExpired("pactl", 2)
        self.off().stop()

    def test_an_unknown_mode_is_off(self):
        self.off("loud")
        self.assertEqual(self.pactl.calls, self.LOOK)
        self.assertEqual(len(self.printed), 1)
        self.assertIn("loud", self.printed[0])

    def test_everything_plays_into_our_output_and_from_there_to_both(self):
        e = self.make()
        self.assertFalse(e.active())
        with mock.patch.dict("os.environ", {"APPY_ECHO_LATENCY_MS": "", "APPY_ECHO_STEREO": ""}):
            e.check()
        self.assertEqual(self.pactl.default, SPEAKERS)
        # volume keys act on our output: without this they'd change neither
        (sink,) = [m for m in self.pactl.modules.values() if m.startswith("module-null-sink")]
        self.assertIn("monitor.channel-volumes=true", sink)
        for real in (BOARD, LAPTOP):
            for arg in ("module-loopback", f"source={SPEAKERS}.monitor", "source_dont_move=true",
                        "sink_dont_move=true", "channels=1", "channel_map=mono"):
                self.assertIn(arg, self.pactl.loop_to(real))
        self.assertIn(["set-sink-volume", BOARD, "100%"], self.pactl.calls)
        self.assertTrue(self.settled(e))

    def test_the_board_gets_it_before_the_speakers(self):
        for value, first in (("", 20), ("50", 50), ("soon", 20), ("-5", 20)):
            self.pactl = FakePactl()
            with mock.patch.dict("os.environ", {"APPY_ECHO_LATENCY_MS": value}):
                self.make().check()
            self.assertIn(f"latency_msec={first}", self.pactl.loop_to(BOARD))
            self.assertIn(f"latency_msec={first + 20}", self.pactl.loop_to(LAPTOP))

    def test_stereo_speakers_when_asked_for_and_the_board_still_gets_one_channel(self):
        with mock.patch.dict("os.environ", {"APPY_ECHO_STEREO": "1"}):
            self.make().check()
        self.assertNotIn("channels=1", self.pactl.loop_to(LAPTOP))
        self.assertIn("channels=1", self.pactl.loop_to(BOARD))

    def test_not_active_until_the_clocks_agree(self):
        e = self.make()
        e.check()
        self.now += echo.SETTLE_S - 1
        e.check()  # a check with nothing new doesn't start the wait again
        self.assertFalse(e.active())
        self.now += 1
        self.assertTrue(e.active())

    def test_the_hidden_volume_goes_up_and_back(self):
        e = self.make()
        e.check()
        self.assertEqual(self.pactl.hidden, 60)
        e.stop()
        self.assertEqual(self.pactl.hidden, 40)

    def test_no_amixer_means_not_cancelling(self):
        with mock.patch.object(self.pactl, "amixer", side_effect=FileNotFoundError("amixer")):
            e = self.make()
            e.check()
            self.assertFalse(self.settled(e))
        self.assertIn("amixer", self.printed[-1])
        self.assertEqual(self.pactl.default, LAPTOP)  # nothing half made is left in the way
        self.assertEqual(self.pactl.copies, {})

    def test_active_needs_the_respeaker_as_the_mic_and_runs_nothing(self):
        e = self.make()
        e.check()
        self.now += echo.SETTLE_S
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
        self.assertEqual(len(self.pactl.did("load-module")), 3)
        self.assertEqual(self.pactl.did("unload-module"), [])
        self.assertEqual(len(self.pactl.did("set-default-sink")), 1)
        self.assertEqual(len(self.printed), 1)

    def test_the_board_as_his_speakers_needs_no_copy(self):
        self.pactl.default = BOARD
        e = self.make()
        e.check()
        self.assertEqual(self.pactl.copies, {})
        self.assertTrue(self.settled(e))
        self.pactl.default = LAPTOP
        e.check()
        self.assertEqual(self.pactl.default, SPEAKERS)
        self.pactl.default = BOARD  # he picks it
        e.check()
        self.assertEqual((self.pactl.copies, self.pactl.default), ({}, BOARD))
        self.assertTrue(self.settled(e))

    def test_speakers_he_picks_himself_become_the_real_ones(self):
        e = self.make()
        e.check()
        self.settled(e)
        self.pactl.sinks[PEBBLES] = 500
        self.pactl.default = PEBBLES
        e.check()
        self.assertEqual(self.pactl.default, SPEAKERS)
        self.assertTrue(self.pactl.loop_to(PEBBLES))
        self.assertEqual(len(self.pactl.copies), 3)
        self.assertFalse(e.active())  # new clocks to agree
        self.assertTrue(self.settled(e))
        e.stop()
        self.assertEqual(self.pactl.default, PEBBLES)

    def test_picking_the_same_speakers_again_makes_nothing_new(self):
        e = self.make()
        e.check()
        self.pactl.default = LAPTOP
        e.check()
        self.assertEqual(self.pactl.default, SPEAKERS)
        self.assertEqual(self.pactl.did("unload-module"), [])

    def test_the_real_speakers_gone(self):
        self.pactl.sinks[HDMI] = 61
        self.pactl.sinks[PEBBLES] = 500
        self.pactl.default = PEBBLES
        e = self.make()
        e.check()
        del self.pactl.sinks[PEBBLES]
        e.check()  # our output would play to nobody: gone, and PipeWire picks
        self.assertFalse(self.settled(e))
        self.assertEqual((self.pactl.copies, self.pactl.default), ({}, HDMI))
        e.check()
        self.assertTrue(self.pactl.loop_to(HDMI))

    def without_the_pebbles(self):
        """They were the speakers, and went: he plays on the ones PipeWire picked."""
        self.pactl.sinks[HDMI] = 61
        self.pactl.sinks[PEBBLES] = 500
        self.pactl.default = PEBBLES
        e = self.make()
        e.check()
        del self.pactl.sinks[PEBBLES]
        e.check()
        return e

    def test_the_real_speakers_back(self):
        for checks in (0, 2):  # at once, or when others have stood in for a while
            self.pactl = FakePactl()
            e = self.without_the_pebbles()
            for _ in range(checks):
                e.check()
            self.pactl.sinks[PEBBLES] = 501
            e.check()
            self.assertTrue(self.pactl.loop_to(PEBBLES))
            self.assertEqual((len(self.pactl.copies), self.pactl.default), (3, SPEAKERS))
            e.stop()
            self.assertEqual(self.pactl.default, PEBBLES)

    def test_the_real_speakers_back_when_he_has_picked_others(self):
        e = self.without_the_pebbles()
        e.check()
        self.pactl.default = LAPTOP
        e.check()
        self.pactl.sinks[PEBBLES] = 501
        e.check()
        self.assertTrue(self.pactl.loop_to(LAPTOP))

    def test_the_board_unplugged_and_back(self):
        e = self.make()
        e.check()
        self.settled(e)
        self.hears = False
        del self.pactl.sinks[BOARD]
        self.assertFalse(e.active())
        e.check()
        self.assertEqual((self.pactl.copies, self.pactl.default), ({}, LAPTOP))  # sound goes on
        self.hears = True
        self.pactl.sinks[BOARD] = 600
        self.pactl.hidden = 40  # plugged in anew
        self.assertFalse(e.active())
        e.check()
        self.assertTrue(self.settled(e))
        self.assertEqual((len(self.pactl.copies), self.pactl.default, self.pactl.hidden), (3, SPEAKERS, 60))

    def test_replugged_between_two_checks(self):
        e = self.make()
        e.check()
        old = set(self.pactl.copies)
        self.pactl.sinks[BOARD] = 600  # the same name, a new device: the old copy goes nowhere
        e.check()
        self.assertEqual(len(self.pactl.copies), 3)
        self.assertFalse(old & set(self.pactl.copies))
        self.assertEqual(self.pactl.default, SPEAKERS)

    def test_what_vanished_is_made_again(self):
        e = self.make()
        e.check()
        self.pactl.modules.clear()  # PipeWire was restarted
        del self.pactl.sinks[SPEAKERS]
        self.pactl.default = LAPTOP
        e.check()
        self.assertEqual(len(self.pactl.copies), 3)
        self.assertEqual(self.pactl.did("unload-module"), [])
        self.assertTrue(self.settled(e))

    def test_one_loopback_gone_makes_them_all_again(self):
        e = self.make()
        e.check()
        gone = next(i for i, m in self.pactl.modules.items() if f"sink={LAPTOP}" in m.split())
        del self.pactl.modules[gone]  # his speakers are silent
        e.check()
        self.assertEqual(len(self.pactl.copies), 3)
        self.assertTrue(self.pactl.loop_to(LAPTOP))
        self.assertEqual(self.pactl.default, SPEAKERS)

    def test_a_crashed_appys_are_unloaded_and_nothing_else(self):
        self.make().check()  # and then it's killed
        old = set(self.pactl.copies)
        e = self.make()
        e.check()
        self.assertFalse(old & set(self.pactl.copies))
        self.assertEqual(len(self.pactl.copies), 3)
        self.assertIn(50, self.pactl.modules)
        self.assertTrue(self.pactl.loop_to(LAPTOP))  # his speakers, not PipeWire's pick
        e.stop()
        self.assertEqual((self.pactl.copies, self.pactl.default), ({}, LAPTOP))

    def test_a_load_whose_answer_never_came_isnt_left_behind(self):
        e = self.make()
        self.pactl.lost_load = True
        e.check()
        self.assertFalse(self.settled(e))
        e.check()
        self.assertTrue(self.settled(e))
        self.assertEqual(len(self.pactl.copies), 3)
        self.pactl.lost_load = True
        self.pactl.sinks[BOARD] = 600
        e.check()
        e.stop()
        self.assertEqual((self.pactl.copies, self.pactl.default), ({}, LAPTOP))

    def test_pactl_failing_is_said_once_and_recovers(self):
        e = self.make()
        e.check()
        for broken in (subprocess.TimeoutExpired("pactl", 2), FileNotFoundError("pactl")):
            self.pactl.broken = broken
            before = len(self.pactl.calls)
            e.check()
            self.assertEqual(len(self.pactl.calls), before + 1)  # gave up at the first
            self.assertFalse(self.settled(e))
        self.assertEqual(len(self.printed), 2)
        self.pactl.broken = None
        e.check()
        self.assertTrue(e.active())
        self.assertEqual(len(self.pactl.did("load-module")), 3)  # they were there all along
        self.assertEqual(len(self.printed), 3)
        self.pactl.broken = OSError()
        e.stop()  # doesn't raise

    def test_stop_takes_away_only_its_own_and_gives_the_speakers_back(self):
        e = self.make()
        e.check()
        e.stop()
        self.assertEqual((self.pactl.copies, self.pactl.default), ({}, LAPTOP))
        self.assertIn(50, self.pactl.modules)
        self.assertFalse(self.settled(e))
        e.check()  # a check that was still to come
        e.stop()
        self.assertEqual(self.pactl.copies, {})
        self.assertEqual(len(self.pactl.did("unload-module")), 3)

    def test_stop_leaves_a_module_that_only_has_its_number(self):
        e = self.make()
        e.check()
        for own in self.pactl.copies:
            self.pactl.modules[own] = OTHERS_MODULE  # PipeWire was restarted and counts from the start
        e.stop()
        self.assertEqual(self.pactl.did("unload-module"), [])

    def test_stop_leaves_speakers_he_has_just_picked(self):
        e = self.make()
        e.check()
        self.pactl.sinks[PEBBLES] = 500
        self.pactl.default = PEBBLES
        e.stop()
        self.assertEqual(self.pactl.default, PEBBLES)

    def test_the_thread_checks_and_stop_ends_it(self):
        with mock.patch("echo.CHECK_S", 0.01), mock.patch("echo.SETTLE_S", 0):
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

    def test_a_muted_board_cancels_nothing_and_stays_muted(self):
        for mode, default in (("copy", LAPTOP), ("copy", BOARD), ("board", LAPTOP)):
            with self.subTest(mode=mode, default=default):
                self.pactl = FakePactl(default)
                self.pactl.muted.add(BOARD)
                e = self.make(mode)
                e.check()
                self.assertFalse(e.active())
                self.assertIn("muted", self.printed[-1])
                self.pactl.muted.clear()  # he unmutes it
                e.check()
                self.assertTrue(self.settled(e))
                self.assertNotIn("muted", self.printed[-1])
                self.assertEqual(self.pactl.did("set-sink-mute"), [])

    def test_another_mic_in_use_is_said(self):
        for mode in ("copy", "board"):
            self.pactl = FakePactl()
            self.hears = False
            e = self.make(mode)
            e.check()
            e.check()
            self.assertFalse(e.active())
            self.assertIn("isn't the mic in use", self.printed[-1])
            self.hears = True
            e.check()
            self.assertTrue(self.settled(e))
            self.assertNotIn("isn't the mic in use", self.printed[-1])
        self.assertEqual(len(self.printed), 4)  # each said once

    # ---------- where what's played can be recorded (whose.py) ----------
    def test_what_is_played_in_copy_mode(self):
        e = self.make()
        self.assertIsNone(e.playing)
        e.check()
        monitor, first = e.playing
        self.assertEqual(monitor, f"{SPEAKERS}.monitor")  # also while the clocks still settle
        self.hears = False  # the mic is opened again: the recording goes on
        self.assertFalse(e.active())
        self.hears = True
        e.check()
        self.assertEqual(e.playing, (monitor, first))
        self.pactl.sinks[PEBBLES] = 70
        self.pactl.default = PEBBLES  # other speakers: our output is made anew
        e.check()
        self.assertEqual(e.playing[0], monitor)
        self.assertNotEqual(e.playing, (monitor, first))
        self.pactl.broken = subprocess.TimeoutExpired("pactl", 2)  # slow once: nothing has changed
        e.check()
        self.assertEqual(e.playing[0], monitor)
        self.pactl.broken = None
        e.stop()
        self.assertIsNone(e.playing)

    def test_what_is_played_without_a_copy(self):
        for mode in ("board", "copy"):
            self.pactl.default = BOARD
            e = self.make(mode)
            e.check()
            self.assertEqual(e.playing, (f"{BOARD}.monitor", "484"), mode)
            self.pactl.muted = {BOARD}
            e.check()
            self.assertIsNone(e.playing)
            self.pactl.muted = set()
        self.assertIsNone(self.make("off").playing)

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

    def test_a_long_run_of_his_words_with_another_end(self):
        reply = "Let me know if she actually hits the target or if it's just a bumpy ride."
        self.assertTrue(own_voice("Let me know if she actually hits this argument.", reply))
        for real in ["Let me know if she needs anything else from the shop today", "Let me know when it's done",
                     "Tell me if she actually hits it", "No, she actually hits the wall every time I try it"]:
            self.assertFalse(own_voice(real, reply), real)

    def test_only_one_run_of_it_in_order(self):
        reply = "I can play some jazz. It rains tomorrow, so take the umbrella with you to work."
        self.assertFalse(own_voice("can you play the umbrella tomorrow", reply))
        self.assertFalse(own_voice("umbrella the take", reply))
        self.assertTrue(own_voice("it rains tomorrow so take umbrella with you", reply))
        self.assertFalse(own_voice("so take the umbrella no wait play some jazz", reply))
        self.assertFalse(own_voice("play some jazz", ""))
        self.assertFalse(own_voice("", reply))

    def test_times_and_numbers_however_whisper_writes_them(self):
        from speech_text import speakable
        for reply, heard in [
                ("It's 4:10 PM, sir.", ["It's 4.10pm, sir.", "It's 4:10 p.m., sir.", "It's 4:10 PM sir",
                                        "It's 4.10 p.m. sir.", "It's four ten pm, sir."]),
                ("It's ten past four, sir.", ["It's 10 past 4, sir.", "It's ten past four sir"]),
                ("It's 16:05, sir.", ["It's 16:05, sir.", "It's 16.05, sir."]),
                ("It's 21\u00b0C outside.", ["It's 21 degrees Celsius outside.", "It's 21\u00b0C outside",
                                         "It's twenty-one degrees Celsius outside"]),
                ("The print is at 45%.", ["The print is at 45 percent.", "The print is at forty-five per cent",
                                          "Print is at 45%"]),
                ("It's 2.5 cm.", ["It's 2.5 centimeters.", "It's two point five centimeters"]),
                ("Fifi is asleep, Tudor.", ["Fifi is asleep, Tudor."])]:
            for line in heard:
                self.assertTrue(own_voice(line, speakable(reply)), line)

    def test_a_version_in_one_piece(self):
        # live, 1 Jan: he answered his own version number
        from speech_text import speakable
        for reply, heard in [("I'm running jv4.8.1.", ["I'm running JV481.", "I'm running JV 4.8.1.", "I'm running jv4.81."]),
                             ("It's 4:10 PM, sir.", ["It's 410 PM, sir."])]:
            for line in heard:
                self.assertTrue(own_voice(line, speakable(reply)), line)
        for tudor in ["I'm running JV480.", "Are you running JV481?", "What about 481?"]:
            self.assertFalse(own_voice(tudor, speakable("I'm running jv4.8.1.")), tudor)

    def test_a_short_sentence_with_a_word_that_sounds_like_his(self):
        reply = "The floor is yours. Loud and clear. Turn the light off? Stop the print."
        self.assertTrue(own_voice("Cloud and Clear.", reply))  # live, 31 Dec
        for tudor in ["Loud and boring.", "Turn the light on.", "Start the print.", "Cloud and clean.", "Clouds.",
                      "Cloud and clear, right?"]:
            self.assertFalse(own_voice(tudor, reply), tudor)

    def test_short_is_by_the_words_as_heard(self):
        for line in ["4.10pm", "4:10 p.m.", "21\u00b0C, sir", "forty-five percent"]:
            self.assertFalse(own_voice(line, "It's 4 10 pm, sir, 21 degrees Celsius, sir, and 45%."), line)

    def test_sentence_by_sentence(self):
        reply = "Yes, sir. The print is done in ten minutes, and the bed is cooling."
        self.assertTrue(own_voice("Yes, sir. The print is done in ten minutes.", reply))
        self.assertTrue(own_voice("The print is done. In ten minutes. Yes, sir.", reply))
        self.assertTrue(own_voice("Yes, sir.", reply))
        for tudor in ["Stop the music.", "Don't stop.", "Yes, please.", "What about the bed tomorrow?"]:
            self.assertFalse(own_voice(f"The print is done in ten minutes, and the bed is cooling. {tudor}", reply),
                             tudor)

    def test_a_short_sentence_of_his(self):
        # live, 31 Dec: he took his own "Fair enough." for Tudor's, and answered it
        reply = "Fair enough. I'll stay out of the way while you work. Ready, boss, whenever you are."
        for his in ["Fair enough.", "fair enough", "Fair enough. Ready, boss.", "Ready."]:
            self.assertTrue(own_voice(his, reply), his)
        for tudor in ["Enough.", "Work.", "Fair.", "The way.", "Boss.", "Fair enough. Thanks.", "Whenever."]:
            self.assertFalse(own_voice(tudor, reply), tudor)

    def test_a_sentence_of_his_one_word_off(self):
        for heard, reply in [
                ("Okay. The music was off.", "Okay. The music is off."),
                ("Dummy was awake. He is looking at you, sir.", "Dummy is awake. He is looking at you, sir."),
                ("It's raining, sir. Takes an umbrella. The bus leaves at nine.",
                 "It's raining, sir. Take an umbrella. The bus leaves at nine.")]:
            self.assertTrue(own_voice(heard, reply), heard)
        reply = "The arm is parked. The lights are off."
        for tudor in ["Stop the music. The arm is parked. The lights are off.",
                      "The arm is parked. Stop the music. The lights are off.",
                      "The arm is parked. The lights are off. Stop the music."]:
            self.assertFalse(own_voice(tudor, reply), tudor)
        self.assertFalse(own_voice("Shall I stop the arm? Stop the music.", "Shall I stop the arm?"))
        self.assertFalse(own_voice("Okay. Stop the music.", "Okay. The music is off."))

    def test_a_stop_among_his_own_words(self):
        from robots.router import stop_target
        reply = "The print is done in ten minutes, and the bed is cooling. I can make Dummy stop, sir."
        for heard, stop in [
                ("The print is done in ten minutes, and the bed is cooling. Dummy, stop!", "Dummy, stop!"),
                ("The print is done. Dummy, stop!", "Dummy, stop!"),
                ("Stop! The print is done in 10 minutes", "Stop!"),
                ("Bed is cooling. I can make Dummy stop, sir. Dummy, stop!", "Dummy, stop!"),
                # Appy's own "stop", not Tudor's
                ("and the bed is cooling. I can make Dummy stop, sir.", None),
                ("The bed is cooling. I can make Dummy stop it, sir.", None),
                ("The print is done in ten minutes", None),
                ("The print is done. Stop the music.", None),  # not a stop for the robots
                ("what about the bus stop tomorrow", None)]:
            self.assertEqual(echo.stop_in(heard, reply, stop_target), stop, heard)
        self.assertIsNone(echo.stop_in("the print is done dummy stop", "", stop_target))
        # he goes on to say it himself, but hasn't yet
        self.assertEqual(echo.stop_in("the arm is parked by the window dummy stop now please",
                                      "The arm is parked by the window. I can make Dummy stop.", stop_target),
                         "dummy stop now please")

    def test_only_a_line_begun_while_he_was_heard(self):
        now, open_ear = [100.0], [True]
        said = Said(lambda: open_ear[0], lambda: now[0])
        said.add("Shall I stop the music?")
        said.audio("queued")
        self.assertEqual(said.near(100.0), "")  # nothing out of the speakers yet
        now[0] = 101.0
        said.audio("playing")
        now[0] = 103.0
        said.add("Or just skip it?")
        self.assertEqual(said.near(102.0), "Shall I stop the music? Or just skip it?")
        self.assertEqual(said.near(None), "Shall I stop the music? Or just skip it?")
        said.audio("silent")
        now[0] = 110.0  # transcribed late: it counts from when it was begun
        self.assertIn("skip it", said.near(103.4))
        self.assertEqual(said.near(104.0), "")
        self.assertEqual(said.near(100.5), "")
        self.assertEqual(said.near(None), "")
        said.add("Next one.")
        said.audio("playing")
        self.assertEqual(said.near(110.0), "Next one.")
        now[0] = 1000.0
        said.audio("silent")
        self.assertEqual(said.near(103.0), "")  # forgotten

    def test_with_the_ear_shut_nothing_is_his(self):
        now, open_ear = [100.0], [False]
        said = Said(lambda: open_ear[0], lambda: now[0])
        said.add("Shall I stop the music?")
        said.audio("playing")
        now[0] = 102.0
        said.audio("silent")
        self.assertEqual((said.near(101.0), said.near(102.4)), ("", ""))
        open_ear[0] = True  # shut halfway: what was heard before that counts, and no tail
        said.add("Or skip the music?")
        said.audio("playing")
        now[0] = 104.0
        open_ear[0] = False
        said.audio("silent")
        self.assertIn("music", said.near(103.0))
        self.assertEqual(said.near(104.2), "")

    def test_the_speaker_tells_it_what_he_says(self):
        from tests.fakes import FakeStream, make_speaker
        given = []
        with contextlib.redirect_stdout(io.StringIO()):
            speaker = make_speaker(FakeStream(), on_text=given.append)
            speaker.speak("Hello, sir.")
            speaker.speak("  ")
            speaker.wait()
            speaker.play([0.0], "Bye, sir.")
            speaker.wait()
            speaker.close()
        self.assertEqual(given, ["Hello, sir.", "Bye, sir."])

    def test_paused_only_what_was_heard_is_his(self):
        now = [100.0]
        said = Said(lambda: True, lambda: now[0])
        said.add("Shall I stop the music?")
        said.audio("playing")
        now[0] = 101.0
        said.part("Shall I stop")
        said.audio("paused")
        # begun as he talked: his words so far, not the ones he never got to
        self.assertEqual(said.near(100.9), "Shall I stop")
        self.assertFalse(own_voice("Stop the music.", said.near(100.9)))
        self.assertEqual(said.near(101.4), "Shall I stop")  # the room's echo
        self.assertEqual(said.near(102.0), "")  # he's quiet: it's Tudor, whatever it repeats
        now[0] = 104.0
        said.part("Shall I stop the music?")
        said.audio("playing")
        self.assertEqual(said.near(103.0), "")
        self.assertEqual(said.near(104.1), "Shall I stop the music?")
        self.assertTrue(own_voice("Stop the music.", said.near(104.1)))
        said.audio("silent")
        self.assertEqual(said.near(100.9), "Shall I stop the music?")

    def test_the_word_he_was_cut_off_in_is_his(self):
        # live, 1 Jan: paused in "Spotify" by his own voice, he answered "Darvis was a glorified spot."
        import main
        from hearing import Heard
        reply = "Jarvis was a glorified Spotify widget with a task list."

        def sort(text, part="Jarvis was a glorified", more=()):
            now = [100.0]
            said = Said(lambda: True, lambda: now[0])
            said.add(reply)
            said.audio("playing")
            now[0] = 101.5
            said.part(part)
            said.audio("paused")
            for line in more:
                said.add(line)
            with contextlib.redirect_stdout(io.StringIO()):
                return main.sort_heard(Heard(text, 100.1, 7, "tudor"), said, lambda *_: False)
        for heard in ("Darvis was a glorified spot.", "Jarvis was a glorified Spotify.", "Jarvis was a glorified spot"):
            self.assertIsNone(sort(heard), heard)
        self.assertIsNone(sort("Darvis was a glorified spot.", more=["Anyway."]))  # he has gone on to another line
        for tudor in ("Spot.", "Spotify.", "Play it on Spotify.", "Darvis was a glorified mess.",
                      "Jarvis was a great app, stop.", "Was it a glorified widget?"):
            self.assertEqual(sort(tudor), tudor)
        whole = sort("Jarvis was a glorified Spotify widget. What about the task list?")
        self.assertTrue(whole.endswith("What about the task list?"))

    def test_the_start_of_what_he_was_stopped_in_is_his(self):
        # live, 1 Jan: his own "Sounds like" paused him, and he answered it
        import main
        from hearing import Heard
        reply = "Sounds like the mechanical keyboard is putting in some work. What's on the menu for tonight?"

        def sort(text, part="Sounds like the", began=100.1, reply=reply, goes_on=False):
            now = [100.0]
            said = Said(lambda: True, lambda: now[0])
            said.add(reply)
            said.audio("playing")
            now[0] = 101.5
            said.part(part)
            said.audio("paused")
            if goes_on:
                said.part(reply)
                said.audio("playing")
            with contextlib.redirect_stdout(io.StringIO()):
                return main.sort_heard(Heard(text, began, 7, "tudor"), said, lambda *_: False)
        first = "Sounds like the mechanical keyboard is putting in some work."
        for text, part in [("Sounds like.", "Sounds like the"), ("Sounds.", "Sounds like the"),
                           ("Sounds like.", "Sounds"),  # with the word he was stopped in
                           ("Sounds.", ""), ("What's on.", f"{first} What's on the"),
                           ("What's.", first)]:  # stopped as the next one began
            self.assertIsNone(sort(text, part), (text, part))
        for text, part in [("Like the.", "Sounds like the"), ("Sounds good.", "Sounds like the"),
                           ("Sounds like.", f"{first} What's on the")]:  # he was long past that
            self.assertEqual(sort(text, part), text)
        self.assertEqual(sort("Sounds like.", began=103.0), "Sounds like.")  # he was quiet by then
        self.assertEqual(sort("Sounds like.", goes_on=True), "Sounds like.")  # not stopped any more
        for text, part, reply_ in [("No.", "No worries", "No worries, sir."), ("Okay.", "Okay I", "Okay I see it."),
                                   ("Stop.", "Stop the", "Stop the print first."),
                                   ("Wait.", "Wait for", "Wait for the bed to cool.")]:
            self.assertEqual(sort(text, part, reply=reply_), text)  # an answer or a hush may be Tudor's

    def test_a_part_of_nothing(self):
        said = Said(lambda: True)
        said.part("Hello")
        self.assertEqual(said.near(None), "")


class WiringTests(unittest.TestCase):
    """main.py's side, read from its source: main() can't run in a test."""

    def setUp(self):
        from pathlib import Path
        self.src = (Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")

    def test_made_after_the_ear_and_stopped_before_the_slow_parts(self):
        src = self.src
        self.assertLess(src.index("ear.start()"), src.index("echo_cancel.start()"))
        self.assertIn("ear.open_while = echo_cancel.active", src)
        # the music rules stay on: nothing on the board says whether it really cancels (28 Dec)
        self.assertNotIn("hearing_workaround.cancelling", src)
        final = src[src.rindex("    finally:\n"):]
        self.assertLess(final.index("echo_cancel.stop()"), final.index("log.end("))

    def test_what_is_played_is_recorded_from_the_start_and_let_go_first(self):
        src = self.src
        self.assertLess(src.index("whose.listen_in(ear, echo_cancel)"), src.index("echo_cancel.start()"))
        final = src[src.rindex("    finally:\n"):]  # before its output goes
        self.assertLess(final.index("reference.stop()"), final.index("echo_cancel.stop()"))

    def test_every_turn_ending_and_his_voice_starting_mind_tudor(self):
        src = self.src
        self.assertEqual(src.count("over_him.turn_over()"), 4)
        self.assertEqual(src.count("ear.resume(grace="), 5)  # and a turn that failed: recover()
        # and before each ending his hold on the music goes: a turn of Appy's own that failed kept it down
        self.assertEqual(src.count("over_him.release_user()"), 5)  # those four, and on_audio
        for ending in src.split("over_him.turn_over()")[:-1]:
            self.assertIn("over_him.release_user()", ending[ending.rindex("ear.resume(grace="):])
        self.assertEqual(src.count("over_him.settled(count)"), 2)  # taken off the queue, or a hush


class ForwarderTests(unittest.TestCase):
    """main.sort_heard: what the ear's line becomes before it's queued."""

    def sort(self, text, reply, began=102.0, spoke=(100.0, 105.0), open_ear=True, whose=None, ended=None, **how):
        import main
        from hearing import Heard
        from robots.router import stop_target
        now = [spoke[0]]
        said = Said(lambda: open_ear, lambda: now[0])
        said.add(reply)
        said.audio("playing")
        now[0] = spoke[1]
        said.audio("silent")
        now[0] = began + 2
        self.stops = []

        def heard_now(line, source):
            self.assertEqual(source, "voice")
            self.assertEqual(line.began, began)  # what the stop is dated by
            if stop_target(line):
                self.stops.append(line)
            return bool(stop_target(line))
        with contextlib.redirect_stdout(io.StringIO()):
            return main.sort_heard(Heard(text, began, 7, whose, ended), said, heard_now, **how)

    def test_only_stop_words_count_while_he_talks(self):
        # live, 2 Jan: the sound was sure each of these was Tudor, and he answered himself in a loop
        reply = "I'll keep the terminal clean for you, sir."
        for text in ("I'll keep the terminal clean for you.", "I'll keep the terminal key.", "Back to our...",
                     "One just started on Prince Spoil.", "Yeah.", "Not that one. Play Hemorrhage by Fuel."):
            for whose in ("tudor", None, "appy?"):
                self.assertIsNone(self.sort(text, reply, whose=whose, only_stop=True), text)
        for text, want in [("Stop.", "Stop."), ("Wait, wait, wait.", "Wait, wait, wait."), ("Hold up.", "Hold up."),
                           ("I'll keep the terminal clean. Shut up.", "Shut up."),
                           ("All keep determine all clean. Hold up, hold up.", "Hold up, hold up."),
                           ("Actually, never mind. Can you play Reflection?", "never mind."),
                           ("Dummy, stop!", "Dummy, stop!")]:
            line = self.sort(text, reply, whose="tudor", only_stop=True)
            self.assertEqual((line, line.began, line.utterance), (want, 102.0, 7))

    def test_a_stop_word_of_his_own_doesnt_stop_him(self):
        for text in ("One moment.", "One moment. I'm looking."):
            self.assertIsNone(self.sort(text, "One moment. I'm looking for it.", whose="tudor", only_stop=True), text)

    def test_what_tudor_says_before_or_after_his_voice_still_counts(self):
        for began in (99.0, 105.4):
            self.assertEqual(self.sort("Play some music.", "Hello there, sir.", began=began, whose="tudor", only_stop=True),
                             "Play some music.")
        self.assertIsNone(self.sort("Hell of a stair.", "Hello there, sir.", began=105.1, only_stop=True))  # the room's echo

    def test_tudors_answer_in_one_line_with_the_end_of_his_voice(self):
        # live, 1 Jan: no pause between the two, so the line began while he was talking (until 105)
        reply = "Just let me know when you're ready to continue."
        line = f"{reply} Tell me that long sentence again."
        for ended, want in [(107.0, "Tell me that long sentence again."), (105.4, None), (104.0, None), (None, None)]:
            self.assertEqual(self.sort(line, reply, whose="tudor", ended=ended, only_stop=True), want, ended)
        self.assertIsNone(self.sort("Tell me that long sentence again.", reply, whose="tudor", ended=107.0, only_stop=True))

    def test_the_rest_of_a_dropped_line_is_his_too(self):
        import main
        from hearing import Heard
        now = [100.0]
        said = Said(lambda: True, lambda: now[0])
        said.add("Journal entry added to the Feefee project.")
        said.audio("playing")
        now[0] = 103.0
        said.audio("silent")
        with contextlib.redirect_stdout(io.StringIO()):
            got = [main.sort_heard(Heard(text, began, n, "tudor"), said, lambda *_: False, only_stop=True)
                   for n, (text, began) in enumerate([("journal entry added to the", 101.0), ("project.", 103.4)])]
        self.assertEqual(got, [None, None])

    def test_only_the_speakers_by_the_sound_is_dropped_whatever_the_words(self):
        # live, 31 Dec: his "What's that one for?" came back like this
        for whose in ("appy", "speakers"):
            self.assertIsNone(self.sort("We're stopping for it.", "What's that one for?", whose=whose))
        self.assertIsNone(self.sort("Hold me now.", "", spoke=(10.0, 11.0), whose="speakers"))  # a song
        for whose in (None, "tudor"):
            self.assertEqual(self.sort("We're stopping for it.", "What's that one for?", whose=whose),
                             "We're stopping for it.")

    def test_nobody_else_in_it_while_he_talks_is_his(self):
        # live, 1 Jan, all over music: he answered each of these, and skipped a song
        tonight = [("I have 10 and a low around zero.", "It's looking foggy tomorrow with a high of 10 and a low around zero."),
                   ("Music's on.", "Music's off."), ("Skip.", "It's skipped. I've added it to your dislikes."),
                   ("Keep the observation.", "I'll keep the observations to a minimum then."),
                   ("specific.", "You're going to have to be a bit more specific than that, boss."),
                   ("Another job.", "Take Me is on now, sir.")]
        for text, reply in tonight:
            self.assertIsNone(self.sort(text, reply, whose="appy?"), text)
            for whose in (None, "tudor"):  # somebody else may be in it, or is
                self.assertEqual(self.sort(text, reply, whose=whose), text)
            self.assertEqual(self.sort(text, reply, spoke=(90.0, 95.0), whose="appy?"), text)  # he was long done

    def test_what_is_kept_though_it_may_be_his(self):
        reply = "The print is done in ten minutes, and the bed is cooling."
        for hush in ("Stop.", "Shh.", "Wait, wait, wait."):
            self.assertEqual(self.sort(hush, reply, whose="appy?"), hush)
        self.assertEqual(self.sort("Dummy, stop!", reply, whose="appy?"), "Dummy, stop!")
        self.assertEqual(self.sort(f"{reply} Both of them.", reply, whose="appy?"), "Both of them.")

    def test_a_stop_goes_out_whoever_it_sounds_like(self):
        for whose in ("appy", "speakers", "tudor", None):
            self.assertEqual(self.sort("Dummy, stop!", "Hello there.", whose=whose), "Dummy, stop!")
            self.assertEqual(self.stops, ["Dummy, stop!"])
            line = self.sort("The print is done in ten minutes, and the bed is cooling. Dummy, stop!",
                             "The print is done in ten minutes, and the bed is cooling.", whose=whose)
            self.assertEqual((line, line.whose), ("Dummy, stop!", whose))
            self.assertEqual(self.stops, ["Dummy, stop!"])

    def test_a_line_that_begins_with_his_voice_is_tudors_part_of_it(self):
        # the ear had opened on what was left of his voice; so "Shut up." wasn't a hush, and was answered
        reply = "There are three things open on the rover, the dock, the wiring and the last test drive. Yes, sir."
        his = "There are three things open on the rover, the dock"
        for text, want in [
                (f"{his}. Okay, that's enough.", "Okay, that's enough."), (f"{his}... No, I meant the other project.", "No, I meant the other project."),
                (f"{his}, the- No, I meant the other project.", "No, I meant the other project."),  # cut off in a word
                ("Three things open on the rover. The wiring and the last test drive. What about the lamp?",
                 "What about the lamp?"),
                ("Yes, sir. That's enough.",) * 2,  # too short to tell
                ("No, not the dock. There are three things open on the rover.",) * 2,  # Tudor began it
                ("What's wrong with the dock? That's enough.",) * 2]:
            line = self.sort(text, reply, whose="tudor")
            self.assertEqual((line, line.began, line.utterance, line.whose), (want, 102.0, 7, "tudor"))
        self.assertEqual(self.sort(f"{his}. Shut up.", reply, spoke=(90.0, 95.0)), f"{his}. Shut up.")  # he was long done

    def test_his_words_are_still_his_when_the_sound_cant_say(self):
        reply = "The print is done in ten minutes."
        for whose in (None, "tudor"):  # until the sound has proved itself on the real board
            self.assertIsNone(self.sort(reply, reply, whose=whose))

    def test_a_stop_is_never_his_own_voice(self):
        for text, reply in [("Dummy, stop moving.", "Shall I make Dummy stop moving?"),
                            ("Stop the arm.", "I can stop the arm if you like.")]:
            self.assertEqual(self.sort(text, reply), text)
            self.assertEqual(self.stops, [text])

    def test_the_rest_of_a_sentence_of_his_heard_in_two_pieces(self):
        # live, 1 Jan: "journal entry added to the" was known as his, and he answered "project."
        import main
        from hearing import Heard
        reply = "Journal entry added to the Feefee project. Want the lamp on? Just say yes."
        first = "journal entry added to the"

        def sort(*lines):
            said = Said(lambda: True, lambda: 100.0)
            said.add(reply)
            said.audio("playing")
            with contextlib.redirect_stdout(io.StringIO()):
                return [main.sort_heard(Heard(text, 101.0 + n, n, whose), said, lambda *_: False)
                        for n, (text, whose) in enumerate(lines)]
        for whose in ("appy", None):  # known by the sound, or by the words
            for rest in ("project.", "Feefee project."):
                self.assertEqual(sort((first, whose), (rest, None)), [None, None])
        for lines in [[("project.", None)],  # nothing of his before it
                      [(first, None), ("What's that?", "tudor"), ("project.", None)],  # not right after it
                      [(first, None), ("Which project?", None)], [(first, None), ("lamp", None)],
                      [("Just say", "appy"), ("Yes.", None)]]:  # a yes may be an answer
            self.assertEqual(sort(*lines)[-1], lines[-1][0])

    def test_an_error_in_the_sorting_loses_nothing(self):
        with mock.patch("main.own_voice", side_effect=RuntimeError("bad")), \
                mock.patch("main.stop_in", side_effect=RuntimeError("bad")):
            self.assertEqual(self.sort("Dummy, wave", "Hello there."), "Dummy, wave")
            self.assertEqual(self.sort("Dummy, stop!", "Hello there."), "Dummy, stop!")
        self.assertEqual(self.stops, ["Dummy, stop!"])

    def test_a_stop_after_his_words_goes_out_and_on_alone(self):
        line = self.sort("The print is done in ten minutes, and the bed is cooling. Dummy, stop!",
                         "The print is done in ten minutes, and the bed is cooling.")
        self.assertEqual((line, line.began, line.utterance), ("Dummy, stop!", 102.0, 7))
        self.assertEqual(self.stops, ["Dummy, stop!"])

    def test_a_stop_in_the_words_of_his_offer(self):
        done = "The print is done in ten minutes, and the bed is cooling. "
        for offer, stop in [("I can stop the arm if you like.", "Stop the arm."),
                            ("Shall I stop the arm?", "Yes, stop the arm!"),
                            ("Shall I tell Dummy to stop?", "Tell Dummy to stop."),
                            ("Shall I make Dummy stop?", "Make Dummy stop!"),
                            ("I can stop the robot arm if you like.", "Stop the robot arm now!")]:
            line = self.sort(f"{done}{offer} {stop}", done + offer)
            self.assertEqual(self.stops, [stop.removeprefix("Yes, ")], offer)
            self.assertEqual(line, self.stops[0])
        offer = "I can stop the arm if you like."
        self.assertEqual(self.sort(offer + " Stop the arm.", offer), "Stop the arm.")
        self.assertEqual(self.stops, ["Stop the arm."])
        # he goes on after it: his next "stop the" isn't the one that was heard
        self.sort(done + "Shall I stop the arm? Yes, stop the arm!",
                  done + "Shall I stop the arm? Or stop the music?")
        self.assertEqual(len(self.stops), 1)

    DONE = "The print is done in ten minutes, and the bed is cooling. "

    def test_tudors_stop_among_his_words_goes_out(self):
        from robots.router import stop_target
        done = self.DONE
        arm, tell, make = "Shall I stop the arm?", "Shall I tell Dummy to stop?", "Shall I make Dummy stop?"
        like, robot = "I can stop the arm if you like.", "I can stop the robot arm if you like."
        for_you = "Do you want me to stop the robot arm for you?"
        for heard, reply, stop in [
                # a sentence of its own after his words
                (done + like + " Stop the arm.", done + like, "Stop the arm."),
                (like + " Stop the arm.", like, "Stop the arm."),
                (done + arm + " Yes, stop the arm!", done + arm, "stop the arm!"),
                (done + tell + " Tell Dummy to stop.", done + tell, "Tell Dummy to stop."),
                (done + make + " Make Dummy stop!", done + make, "Make Dummy stop!"),
                (done + robot + " Stop the robot arm now!", done + robot, "Stop the robot arm now!"),
                (done + "Dummy, stop!", done, "Dummy, stop!"),
                # a word of his offer misheard
                (done + "Shall I stop the farm? Stop the arm.", done + arm, "Stop the arm."),
                ("Shall I stop the farm? Stop the arm.", arm, "Stop the arm."),
                (done + "Shall I stop the farm? Yes, stop the arm!", done + arm, "stop the arm!"),
                ("Shall I stop the farm? Yes, stop the arm!", arm, "stop the arm!"),
                (done + "Do you want me to stop the robot farm for you? Stop the robot arm.", done + for_you,
                 "Stop the robot arm."),
                ("Shall I tell Tommy to stop? Tell Dummy to stop.", tell, "Tell Dummy to stop."),
                ("Shall I make Tommy stop? Make Dummy stop!", make, "Make Dummy stop!"),
                # only his last words
                ("if you like. Stop the robot arm now!", robot, "Stop the robot arm now!"),
                ("if you want. Tell Dummy to stop now!", "I can tell Dummy to stop if you want.",
                 "Tell Dummy to stop now!"),
                # breaking in on his offer: nothing between his words and the stop
                (done + "Shall I tell Dummy Tell Dummy to stop now!", done + tell, "Tell Dummy to stop now!"),
                ("Shall I tell Dummy to Tell Dummy to stop.", tell, "Tell Dummy to stop."),
                # the stop first; "the" may be either's
                ("Dummy, stop the sprint is done in ten minutes, and the bed is cooling.", done, "Dummy, stop the"),
                ("Stop the arm the sprint is done in ten minutes, and the bed is cooling.", done,
                 "Stop the arm the"),
                # the robot he names, not the one Appy was talking about
                ("Shall I tell Dummy Fifi, stop!", tell, "Fifi, stop!"),
                (done + "I can tell Fifi Dummy, stop!", done + "I can tell Fifi to stop.", "Dummy, stop!"),
                ("The arm is parked by Dummy Stop everyone!", "The arm is parked by Dummy and the bed is cooling.",
                 "Stop everyone!"),
                ("The bed is still warm. Fifi Stop!", "The bed is still warm. Fifi is asleep.", "Stop!")]:
            line = self.sort(heard, reply)
            self.assertEqual(self.stops, [stop], heard)
            self.assertEqual(line, stop)
        self.assertEqual([stop_target(s) for s in ("Fifi, stop!", "Dummy, stop!", "Stop everyone!")],
                         ["fifi", "dummy", "all"])

    def test_a_stop_that_only_looks_like_his_next_words(self):
        for heard, reply, stop in [
                ("Stop! The print is", self.DONE + "Shall I stop the arm?", "Stop!"),  # not his "stop the"
                ("Dummy is dancing. Stop.", "Dummy is dancing. Stop him?", "Stop."),
                (self.DONE + "Shall I tell Dummy to Stop the robot arm now!", self.DONE + "Shall I tell Dummy to stop?",
                 "Stop the robot arm now!"),
                ("Shall I Please stop the robot arm right now!", "Shall I stop the arm?",
                 "Please stop the robot arm right now!"),
                ("I can stop Yes, stop the arm!", "I can stop the arm if you like.", "stop the arm!")]:
            self.assertEqual(self.sort(heard, reply), stop)
            self.assertEqual(self.stops, [stop], heard)
        self.assertIsNone(self.sort("Dummy is dancing. Stop", "Dummy is dancing. Stop him?"))  # cut off: his
        self.assertEqual(self.stops, [])

    def test_what_tudor_asks_that_isnt_a_stop_is_kept(self):
        for offer in ["Shall I stop the arm?", "Shall I tell Dummy to stop?", "I'll make Dummy stop moving."]:
            for reply in (offer, self.DONE + offer):
                for his in ["Stop the music.", "Stop the timer.", "Stop the print.", "Can you stop talking?",
                            "No, stop the music.", "Don't stop.", "Please don't ever stop."]:
                    heard = f"{reply} {his}"
                    self.assertEqual(self.sort(heard, reply), his)  # queued, not taken for Appy's voice
                    self.assertEqual(self.stops, [], heard)
        for his in ["Stop the music.", "Don't stop.", "Please don't ever stop."]:
            self.assertEqual(self.sort(self.DONE + his, self.DONE), his)
            self.assertEqual(self.stops, [], his)
        self.assertEqual(self.sort("the bed is cooling don't stop", self.DONE), "the bed is cooling don't stop")
        self.assertEqual(self.stops, [])

    def test_any_part_of_his_words_stops_nothing(self):
        from robots.router import stop_target
        for reply in ["The bed is cooling. I can stop the arm if you like.", "Shall I tell Dummy to stop?",
                      "Do you want me to stop the robot arm for you?",
                      "It will stop on its own. Say stop if you want it to hold.",
                      "Okay, I'll stop the arm. Tell me when to go on.",
                      "You can say stop, and the arm stops. Stop is all it takes.",
                      "The bus stop is near the shop. Stop the arm, stop the robot: both work."]:
            words = reply.split()
            for i in range(len(words)):
                for j in range(i + 1, len(words) + 1):
                    if not stop_target(part := " ".join(words[i:j])):  # those go out, his or not
                        self.sort(part, reply)
                        self.assertEqual(self.stops, [], part)

    def test_what_isnt_a_stop_stops_nothing_after_his_words(self):
        done = "The print is done in ten minutes, and the bed is cooling. "
        for more in ["", "The music is loud.", "Shall I play the music?"]:
            for line in ["Stop the music.", "Stop music.", "Don't stop.", "Please stop the music now."]:
                self.sort(done + more + " " + line, done + more)
                self.assertEqual(self.stops, [], (more, line))

    def test_what_he_goes_on_to_say_isnt_taken_from_tudors_words(self):
        offer = "I can stop the arm if you like. "
        for more in ["The print is done.", "The arm is parked.", "The music is loud."]:
            self.sort(offer + "Stop the arm.", offer + more)
            self.assertEqual(self.stops, ["Stop the arm."], more)
            line = offer + "Stop the music."
            self.sort(line, offer + more)
            self.assertEqual(self.stops, [], more)

    def test_his_offer_alone_stops_nothing(self):
        done = "The print is done in ten minutes, and the bed is cooling. "
        for offer in ["I can stop the arm if you like.", "Shall I stop the arm?",
                      "Shall I tell Dummy to stop?", "Shall I make Dummy stop?"]:
            for said in (offer, done + offer):
                self.assertIsNone(self.sort(said, done + offer), said)
                self.assertEqual(self.stops, [], said)

    def test_his_own_words_go_nowhere(self):
        self.assertIsNone(self.sort("It's 4.10pm, sir.", "It's 4 10 pm, sir."))
        self.assertEqual(self.sort("what about tomorrow", "It's 4 10 pm, sir."), "what about tomorrow")

    def test_a_short_answer_after_his_words_gets_through(self):
        self.assertIsNone(self.sort("Fair enough.", "Fair enough. I'll wait."))  # begun as he said it
        self.assertEqual(self.sort("Fair enough.", "Fair enough. I'll wait.", began=106.0), "Fair enough.")
        self.assertEqual(self.sort("Yes.", "Shall I turn the lamp on, yes or no?"), "Yes.")

    def test_answering_with_his_words_gets_through(self):
        offer = "Shall I stop the music?"
        self.assertIsNone(self.sort("Stop the music.", offer))  # begun as he said it
        for open_ear in (True, False):  # False: the board is missing
            self.assertEqual(self.sort("Stop the music.", offer, began=106.0, open_ear=open_ear),
                             "Stop the music.")


class OverHimTests(unittest.TestCase):
    """main.OverHim: a turn of Appy's ends while Tudor is mid-sentence."""

    def setUp(self):
        import main
        self.calls = []
        self.ear = SimpleNamespace(stayed_open=True, utterance=3)
        self.over = main.OverHim(self.ear, lambda: self.calls.append("music"),
                                 lambda: self.calls.append("quiet"))
        self.over.settled(3)

    def test_nobody_talking(self):
        self.over.release_user()
        self.over.turn_over()
        self.assertEqual(self.calls, ["music", "quiet"])

    def test_held_until_what_he_says_is_taken(self):
        self.ear.utterance = 4
        self.over.release_user()
        self.over.turn_over()
        self.assertEqual(self.calls, [])
        self.over.settled(3)  # an older line taken: he's still on the newer one
        self.over.release_user()
        self.assertEqual(self.calls, [])
        self.over.settled(4)
        self.over.settled(2)
        self.over.settled(None)
        self.over.release_user()
        self.over.turn_over()
        self.assertEqual(self.calls, ["music", "quiet"])

    def test_settled_never_goes_back(self):
        # the ear's thread and the main loop both settle: an older one read `done` first
        class Slow(int):
            def __gt__(self, other):  # what max() asks
                if threading.current_thread() is late:
                    reading.set()
                    go.wait(0.3)
                return int(self) > other
        reading, go = threading.Event(), threading.Event()
        late = threading.Thread(target=lambda: self.over.settled(Slow(4)))
        late.start()
        self.assertTrue(reading.wait(5))
        newer = threading.Thread(target=lambda: (self.over.settled(9), go.set()))
        newer.start()
        late.join(5)
        newer.join(5)
        self.assertEqual(self.over.done, 9)

    def test_with_the_ear_shut_as_always(self):
        self.ear.stayed_open, self.ear.utterance = False, 4  # the turn cut him off
        self.over.release_user()
        self.over.turn_over()
        self.assertEqual(self.calls, ["music", "quiet"])
        self.ear.stayed_open = True  # the next turn: that cut sentence never comes
        self.over.turn_over()
        self.assertEqual(self.calls, ["music", "quiet", "quiet"])


if __name__ == "__main__":
    unittest.main()
