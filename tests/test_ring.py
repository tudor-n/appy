"""The ReSpeaker's LED ring (ring.py). Every board is a fake: nothing here touches USB."""
import os
import struct
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import ring
from ring import BRIGHT, DIM, Ring, Spot, led_for
from tests.fakes import capture_stdout

EFFECT, DOA, RING = 12, 18, 19


def angle_of(led: int) -> int:
    """The board's angle that points at LED `led`."""
    return (352 + 180 - 15 - 30 * led) % 360


def colours(spot=None) -> list:
    lit = set() if spot is None else {(spot + d) % 12 for d in (-1, 0, 1)}
    return [BRIGHT if i in lit else DIM for i in range(12)]


def until(check, timeout=2.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.002)
    return check()


class FakeBoard:
    """The ReSpeaker's control transfers, as pyusb's device gives them."""

    def __init__(self, angle=0, speech=0):
        self.angle, self.speech = angle, speech
        self.writes: list[tuple[int, bytes]] = []
        self.transfers: list[tuple] = []
        self.looks = 0
        self.busy = 0  # this many reads answer "ask again" first
        self.error = None  # raised by every transfer
        self.hang = None  # an Event every transfer waits for
        self.released = 0

    def ctrl_transfer(self, kind, request, value, index, data_or_length, timeout):
        self.transfers.append((kind, request, value, index, timeout))
        assert ring.USB.locked()  # respeaker.py talks to the same board from another thread
        if self.hang:
            self.hang.wait()
        if self.error:
            raise self.error
        if kind == 0x40:
            self.writes.append((value, bytes(data_or_length)))
            return len(data_or_length)
        if self.busy:
            self.busy -= 1
            return bytes([64, 0, 0, 0, 0])
        self.looks += 1
        return bytes([0]) + struct.pack("<HH", self.angle, self.speech)

    def rings(self) -> list:
        return [list(struct.unpack("<12I", data)) for cmd, data in list(self.writes) if cmd == RING]


class LedForTests(unittest.TestCase):
    def test_the_usb_side_is_at_six(self):
        self.assertIn(led_for(352), (5, 6))

    def test_what_was_measured_at_the_desk(self):
        # live, 23 Dec: the board's degrees run counterclockwise (USB at 12, 3 o'clock read 260 and
        # 9 o'clock 40 to 80); here with the USB port at 6
        for angle, leds in ((352, {5, 6}), (260, {8, 9}), (80, {2, 3}), (172, {11, 0})):
            self.assertIn(led_for(angle), leds, angle)

    def test_no_jump_where_the_degrees_wrap(self):
        self.assertEqual((led_for(359), led_for(0), led_for(360)), (5, 5, 5))

    def test_the_four_sides(self):
        # 12, 3, 6 and 9 o'clock each fall between two LEDs
        for clock_degrees, leds in ((0, {11, 0}), (90, {2, 3}), (180, {5, 6}), (270, {8, 9})):
            self.assertIn(led_for((352 + 180 - clock_degrees) % 360), leds, clock_degrees)

    def test_each_led_from_its_own_angle(self):
        self.assertEqual([led_for(angle_of(led)) for led in range(12)], list(range(12)))


class SpotTests(unittest.TestCase):
    def setUp(self):
        self.spot, self.now = Spot(), 100.0

    def look(self, led, speech=True):
        self.now += 0.1
        return self.spot.look(angle_of(led), speech, self.now)

    def test_it_takes_three_looks_that_agree(self):
        self.assertEqual([self.look(3), self.look(3), self.look(3)], [None, None, 3])

    def test_one_led_apart_agrees_also_across_the_top(self):
        self.assertEqual([self.look(11), self.look(1), self.look(0)], [None, None, 0])

    def test_jumping_directions_do_not_move_it(self):
        self.assertEqual([self.look(n) for n in (1, 5, 9, 2, 7)], [None] * 5)
        for _ in range(3):
            self.look(3)
        self.assertEqual([self.look(n) for n in (8, 8, 3, 8)], [3, 3, 3, 3])
        self.assertEqual([self.look(8), self.look(8)], [3, 8])

    def test_it_holds_through_a_pause_and_then_goes(self):
        for _ in range(3):
            self.look(3)
        self.assertEqual([self.look(9, False) for _ in range(7)], [3] * 7)  # 0.7 s
        self.look(9, False)
        self.assertIsNone(self.look(9, False))  # 0.9 s

    def test_quiet_never_lights_it(self):
        self.assertEqual([self.look(3, False) for _ in range(5)], [None] * 5)

    def test_the_looks_are_forgotten_when_speech_ends(self):
        for _ in range(3):
            self.look(3)
        self.now += 1.0
        self.assertIsNone(self.look(3, False))
        self.assertEqual([self.look(3), self.look(3), self.look(3)], [None, None, 3])


class RingCase(unittest.TestCase):
    def setUp(self):
        self.out = capture_stdout(self)
        for name, value in (("POLL_S", 0.002), ("RETRY_S", 0.01)):
            patch = mock.patch.object(ring, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("APPY_RING", None)
        self.board = FakeBoard()
        self.present = self.board  # what find() gives
        self.finds = 0

    def find(self):
        self.finds += 1
        return self.present

    def start(self, find=None, **kw) -> Ring:
        led_ring = Ring(find=find or self.find, **kw)
        led_ring._release = lambda dev: setattr(dev, "released", dev.released + 1)
        self.addCleanup(led_ring.stop)
        led_ring.start()
        return led_ring

    def lines(self) -> list:
        return [line for line in self.out.getvalue().splitlines() if line.startswith("[ring]")]


class RingTests(RingCase):
    def test_dim_white_then_the_ring_effect(self):
        self.start()
        self.assertTrue(until(lambda: self.board.looks > 3))
        self.assertEqual(self.board.writes, [(RING, struct.pack("<12I", *[DIM] * 12)), (EFFECT, bytes([5]))])
        self.assertEqual({t[:2] + t[3:4] for t in self.board.transfers}, {(0x40, 0, 20), (0xC0, 0, 20)})
        self.assertEqual({t[2] for t in self.board.transfers if t[0] == 0xC0}, {0x80 | DOA})
        self.assertTrue(all(0 < t[4] <= 500 for t in self.board.transfers))

    def test_it_lights_towards_the_voice_and_writes_only_on_change(self):
        self.start()
        self.board.angle, self.board.speech = angle_of(0), 1
        self.assertTrue(until(lambda: colours(0) in self.board.rings()))
        looks = self.board.looks
        self.assertTrue(until(lambda: self.board.looks > looks + 5))
        self.assertEqual(self.board.rings(), [colours(), colours(0)])
        self.assertEqual({cmd for cmd, _ in self.board.writes}, {RING, EFFECT})

    def test_typing_does_not_light_it(self):
        # live, 1 Jan: the board calls typing and knocks speech too; the ear knows a voice
        voice = []
        self.start(talking=lambda: bool(voice))
        self.board.angle, self.board.speech = angle_of(11), 1
        self.assertTrue(until(lambda: self.board.looks > 8))
        self.assertEqual(self.board.rings(), [colours()])
        self.board.angle = angle_of(4)
        voice.append(1)
        self.assertTrue(until(lambda: colours(4) in self.board.rings()))
        self.assertNotIn(colours(11), self.board.rings())

    def test_a_busy_board_is_asked_again(self):
        self.board.busy = 3
        self.start()
        self.assertTrue(until(lambda: self.board.looks > 1))
        self.assertEqual(len(self.lines()), 1)

    def test_stop_leaves_it_dim_and_releases_the_board(self):
        led_ring = self.start()
        self.board.angle, self.board.speech = angle_of(4), 1
        self.assertTrue(until(lambda: colours(4) in self.board.rings()))
        led_ring.stop()
        self.assertEqual(self.board.rings()[-1], colours())
        self.assertEqual(self.board.released, 1)
        count = len(self.board.transfers)
        time.sleep(0.02)
        led_ring.stop()  # again, as atexit does
        self.assertEqual(len(self.board.transfers), count)

    def test_unplugged_mid_speech_and_back(self):
        self.start()
        first = self.board
        first.angle, first.speech = angle_of(4), 1
        self.assertTrue(until(lambda: colours(4) in first.rings()))
        self.present, first.error = None, OSError(19, "No such device")
        finds = self.finds
        self.assertTrue(until(lambda: self.finds > finds + 4))
        self.assertEqual(first.released, 1)
        self.present = second = FakeBoard()
        self.assertTrue(until(lambda: second.looks > 3))
        self.assertEqual(second.writes[:2], [(RING, struct.pack("<12I", *[DIM] * 12)), (EFFECT, bytes([5]))])
        lines = self.lines()
        self.assertEqual(len(lines), 4, lines)  # on, lost, no board, on
        self.assertEqual(lines[0], lines[3])

    def test_missing_at_start_it_says_so_once_and_keeps_looking(self):
        self.present = None
        led_ring = self.start()
        self.assertTrue(until(lambda: self.finds > 4))
        self.assertEqual(len(self.lines()), 1)
        led_ring.stop()

    def test_no_permission_says_so_once(self):
        self.board.error = PermissionError(13, "Access denied (insufficient permissions)")
        led_ring = self.start()
        self.assertTrue(until(lambda: self.finds > 4))
        led_ring.stop()
        self.assertEqual(len(self.lines()), 1, self.lines())
        self.assertIn("Access denied", self.lines()[0])
        self.assertGreater(self.board.released, 3)

    def test_writes_that_work_and_reads_that_do_not_are_not_told_over_and_over(self):
        read = self.board.ctrl_transfer

        def no_reads(kind, *args):
            return bytes([5]) if kind == 0xC0 else read(kind, *args)
        self.board.ctrl_transfer = no_reads
        self.start()
        self.assertTrue(until(lambda: self.finds > 4))
        self.assertEqual(len(self.lines()), 1, self.lines())

    def test_a_dim_ring_after_an_error_left_it_lit(self):
        led_ring = self.start()
        self.board.angle, self.board.speech = angle_of(4), 1
        self.assertTrue(until(lambda: colours(4) in self.board.rings()))
        with mock.patch.object(ring, "RETRY_S", 30):
            self.board.error = OSError(5, "Input/output error")
            self.assertTrue(until(lambda: self.board.released == 1))
            self.board.error = None
            led_ring.stop()
        self.assertEqual(self.board.rings()[-1], colours())
        self.assertEqual(self.board.released, 2)

    def test_stop_does_not_wait_for_a_hung_board(self):
        led_ring = self.start()
        self.assertTrue(until(lambda: self.board.looks > 1))
        self.board.hang = hang = threading.Event()
        self.addCleanup(hang.set)
        count = len(self.board.transfers)
        self.assertTrue(until(lambda: len(self.board.transfers) > count))
        began = time.monotonic()
        led_ring.stop()
        self.assertLess(time.monotonic() - began, 1.5)
        self.assertTrue(led_ring._thread.daemon)

    def test_off_means_no_thread_and_no_usb(self):
        os.environ["APPY_RING"] = " OFF "
        led_ring = self.start()
        self.assertIsNone(led_ring._thread)
        led_ring.stop()
        self.assertEqual(self.finds, 0)

    def test_no_usb_module_is_one_line(self):
        with mock.patch.dict(sys.modules, {"usb": None, "usb.core": None, "usb.util": None}):
            led_ring = self.start(find=ring._find)
            self.assertTrue(until(lambda: self.lines()))
            time.sleep(0.05)
            led_ring.stop()
        self.assertEqual(len(self.lines()), 1, self.lines())
        self.assertIn("pyusb", self.lines()[0])


class ReleaseTests(unittest.TestCase):
    def test_release_disposes_of_the_device(self):
        usb = mock.MagicMock()
        with mock.patch.dict(sys.modules, {"usb": usb, "usb.util": usb.util}):
            Ring()._release("board")
        usb.util.dispose_resources.assert_called_once_with("board")


class WiringTests(unittest.TestCase):
    """main.py's side, read from its source: main() can't run in a test."""

    def test_started_after_the_ear_and_stopped_beside_echo(self):
        src = (Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")
        self.assertLess(src.index("ear.start()"), src.index("led_ring.start()"))
        self.assertIn("atexit.register(led_ring.stop)", src)
        self.assertIn("Ring(talking=lambda: ear.speaking)", src)
        final = src[src.rindex("    finally:\n"):]
        self.assertLess(final.index("led_ring.stop()"), final.index("log.end("))


if __name__ == "__main__":
    unittest.main()
