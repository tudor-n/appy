"""The ReSpeaker's setting for two voices at once (respeaker.py). Every board is a fake: nothing here
touches USB."""
import contextlib
import io
import struct
import threading
import time
import unittest
from unittest import mock

import respeaker
import ring
from respeaker import TwoVoices


class FakeBoard:
    """Its control transfers, as pyusb's device gives them."""

    def __init__(self, value=0):
        self.value, self.writes, self.busy, self.released = value, [], 0, 0
        self.error = None  # raised by every transfer
        self.hang = None  # an Event every transfer waits for
        self.keeps = None  # it takes no other value than this

    def ctrl_transfer(self, kind, request, value, index, data_or_length, timeout):
        assert timeout and index == 17 and value & 0x7F == 31, (value, index)
        assert ring.USB.locked()  # the ring talks to the same board from its own thread
        if self.hang:
            self.hang.wait(5)
        if self.error:
            raise self.error
        if kind == 0x40:
            (new,) = struct.unpack("<i", data_or_length)
            self.writes.append(new)
            self.value = new if self.keeps is None else self.keeps
            return 4
        if self.busy:
            self.busy -= 1
            return bytes([64, 0, 0, 0, 0])
        return bytes([0]) + struct.pack("<i", self.value)


class TwoVoicesTests(unittest.TestCase):
    def setUp(self):
        self.board = FakeBoard()
        self.out = io.StringIO()
        printed = contextlib.redirect_stdout(self.out)
        printed.__enter__()
        self.addCleanup(printed.__exit__, None, None, None)
        env = mock.patch.dict("os.environ")
        env.start()
        self.addCleanup(env.stop)
        respeaker.os.environ.pop("APPY_ECHO_TWO_VOICES", None)

    def make(self):
        two = TwoVoices(find=lambda: self.board)
        two._release = lambda dev: setattr(dev, "released", dev.released + 1)
        return two

    @property
    def printed(self):
        return self.out.getvalue().splitlines()

    def test_set_once_and_put_back(self):
        two = self.make()
        for _ in range(3):
            two.keep()
        self.assertEqual(self.board.writes, [respeaker.TWO_VOICES])
        two.put_back()
        two.put_back()  # atexit and the main loop's end both do
        self.assertEqual(self.board.writes, [respeaker.TWO_VOICES, 0])
        self.assertEqual(self.board.released, 1)

    def test_nothing_after_it_was_put_back(self):
        two = self.make()
        two.keep()
        two.put_back()
        two.keep()
        self.assertEqual(self.board.value, 0)

    def test_never_set_never_put_back(self):
        self.make().put_back()
        self.assertEqual(self.board.writes, [])

    def test_a_board_that_has_it_already_is_left_as_it_is(self):
        self.board.value = respeaker.TWO_VOICES
        two = self.make()
        two.keep()
        two.put_back()
        self.assertEqual(self.board.writes, [])

    def test_a_replugged_board_gets_it_again(self):
        two = self.make()
        two.keep()
        self.board.error = OSError("no such device")
        two.keep()
        self.board = FakeBoard(3)  # its saved value
        two.keep()
        self.assertEqual(self.board.value, respeaker.TWO_VOICES)
        two.put_back()
        self.assertEqual(self.board.value, 3)

    def test_a_board_that_restarted_unseen_gets_it_again(self):
        two = self.make()
        two.keep()
        self.board.value = 0
        two.keep()
        self.assertEqual(self.board.value, respeaker.TWO_VOICES)

    def test_a_busy_board_is_asked_again(self):
        self.board.busy = 3
        self.make().keep()
        self.assertEqual(self.board.value, respeaker.TWO_VOICES)

    def test_one_that_stays_busy_is_given_up_on_for_now(self):
        self.board.busy = 10 ** 6
        two = self.make()
        started = time.monotonic()
        two.keep()
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(self.board.writes, [])
        self.board.busy = 0
        two.keep()
        self.assertEqual(self.board.value, respeaker.TWO_VOICES)

    def test_problems_are_told_once(self):
        for problem in (PermissionError("Access denied"), OSError("pipe")):
            self.board.error = problem
            two = self.make()
            for _ in range(3):
                two.keep()
            two.put_back()
        self.assertEqual(len(self.printed), 2, self.printed)

    def test_no_board_and_no_usb_module(self):
        self.board = None
        two = self.make()
        two.keep()
        two.put_back()

        def no_module():
            raise ImportError
        two = TwoVoices(find=no_module)
        two.keep()
        two.put_back()

    def test_a_board_that_will_not_take_it_says_so(self):
        self.board.keeps = 1
        self.make().keep()
        self.assertIn("kept 1", self.printed[0])

    def test_another_value_or_off(self):
        respeaker.os.environ["APPY_ECHO_TWO_VOICES"] = "5"
        self.make().keep()
        self.assertEqual(self.board.value, 5)
        for wrong in ("7", "16", "-1", "loud"):  # the board knows 0 to 5 and 10 to 15
            respeaker.os.environ["APPY_ECHO_TWO_VOICES"] = wrong
            self.board = FakeBoard()
            self.make().keep()
            self.assertEqual(self.board.value, respeaker.TWO_VOICES, wrong)
        respeaker.os.environ["APPY_ECHO_TWO_VOICES"] = "off"
        self.board = FakeBoard()
        two = self.make()
        two.keep()
        two.put_back()
        self.assertEqual(self.board.writes, [])

    def test_quitting_does_not_wait_for_a_hung_board(self):
        two = self.make()
        two.keep()
        self.board.hang = hang = threading.Event()
        self.addCleanup(hang.set)
        threading.Thread(target=two.keep, daemon=True).start()
        time.sleep(0.05)
        started = time.monotonic()
        two.put_back()
        self.assertLess(time.monotonic() - started, respeaker.STOP_S + 0.5)

    def test_a_hung_ring_does_not_hold_it_up_for_ever(self):
        two = self.make()
        with ring.USB, mock.patch.object(respeaker, "WAIT_S", 0.05):
            two.keep()
        self.assertEqual(self.board.writes, [])


if __name__ == "__main__":
    unittest.main()
