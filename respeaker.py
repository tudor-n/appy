"""The ReSpeaker's setting for two voices at once. As it comes, the board's left channel (echo and
noise suppressed) loses Tudor whenever Appy talks; with this it lets more of Tudor through, which
helps whose.py. It's set while echo.py cancels, looked at every few seconds (a board that was
unplugged is back at its own value) and put back at the end. Nothing is saved on the board.

APPY_ECHO_TWO_VOICES: another value, or off to leave it alone.
"""
import os
import struct
import threading
import time

from ring import RETRY_BUSY, TIMEOUT_MS, USB, _find

RESID, DTSENSITIVE = 17, 31  # Seeed's PP_DTSENSITIVE, one int32
VALUES = (*range(0, 6), *range(10, 16))
# 31 Dec, over a song: Tudor's loudest on the left was -17 to -26 dB more than Appy's alone with 5 and
# up, and no more than Appy's with 0. 15 wasn't clearly better than 13
TWO_VOICES = 13
WAIT_S = 0.5  # for the ring's thread to be done with the board
ANSWER_S = 0.5  # how long a busy board is asked again
STOP_S = 1.0  # how long quitting waits for the board


def _wanted() -> int | None:
    """The value to set; None: leave it alone."""
    value = os.getenv("APPY_ECHO_TWO_VOICES", "").strip().lower()
    if value == "off":
        return None
    if value and not (value.isdecimal() and int(value) in VALUES):
        print(f"[echo] APPY_ECHO_TWO_VOICES={value!r} isn't 0 to 5, 10 to 15 or off: {TWO_VOICES}", flush=True)
        return TWO_VOICES
    return int(value) if value else TWO_VOICES


class TwoVoices:
    def __init__(self, find=_find):
        """`find()`: the USB device, or None."""
        self._find = find
        self._wanted = _wanted()
        self._lock = threading.Lock()  # keep() and put_back() are on different threads
        self._dev = None
        self._was: int | None = None  # the board's own value, once it's been changed
        self._done = False
        self._told: str | None = None  # the last problem printed

    def keep(self) -> None:
        """Set it if it isn't. May take a second: not from the ear's thread."""
        if self._wanted is None:
            return
        with self._lock:
            if self._done:
                return
            try:
                self._dev = self._dev or self._find()
                if self._dev is None:
                    return  # echo.py says so already
                now = self._read()
                if now != self._wanted:
                    self._was = now  # before the write: it may work and still raise
                    self._write(self._wanted)
                    if (kept := self._read()) != self._wanted:
                        self._tell(f"the ReSpeaker kept {kept} for two voices, not {self._wanted}")
            except ImportError:
                self._tell("no USB for the ReSpeaker's setting for two voices: pip install pyusb")
            except Exception as e:  # unplugged, no permission, busy
                self._tell(f"can't set the ReSpeaker for two voices: {type(e).__name__}: {e}")
                self._let_go()

    def put_back(self) -> None:
        """The board's own value again; nothing is set after this. A hung board isn't waited for."""
        self._done = True
        last = threading.Thread(target=self._put_back, daemon=True)
        last.start()
        last.join(STOP_S)

    def _put_back(self) -> None:
        with self._lock:
            try:
                if self._was is not None:
                    self._dev = self._dev or self._find()
                    if self._dev is not None:
                        self._write(self._was)
                    self._was = None
            except Exception as e:
                self._tell(f"couldn't put the ReSpeaker's setting back: {type(e).__name__}: {e}")
            self._let_go()

    # ---------- USB ----------
    def _exchange(self, what):
        if not USB.acquire(timeout=WAIT_S):
            raise TimeoutError("the ring is using it")
        try:
            return what()
        finally:
            USB.release()

    def _write(self, value: int) -> None:
        self._exchange(lambda: self._dev.ctrl_transfer(
            0x40, 0, DTSENSITIVE, RESID, struct.pack("<i", value), TIMEOUT_MS))

    def _read(self) -> int:
        return self._exchange(self._ask)

    def _ask(self) -> int:
        until = time.monotonic() + ANSWER_S
        while time.monotonic() < until:
            answer = bytes(self._dev.ctrl_transfer(0xC0, 0, 0x80 | DTSENSITIVE, RESID, 5, TIMEOUT_MS))
            if answer[0] == 0:
                return struct.unpack("<i", answer[1:5])[0]
            if answer[0] != RETRY_BUSY:
                raise RuntimeError(f"status {answer[0]}")
            time.sleep(0.01)
        raise TimeoutError("no answer")

    def _let_go(self) -> None:
        dev, self._dev = self._dev, None
        if dev is not None:
            try:
                self._release(dev)
            except Exception:
                pass  # it's gone already

    def _release(self, dev) -> None:
        import usb.util
        usb.util.dispose_resources(dev)

    def _tell(self, problem: str) -> None:
        if problem != self._told:
            self._told = problem
            print(f"[echo] {problem}", flush=True)
