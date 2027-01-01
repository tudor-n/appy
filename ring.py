"""The ReSpeaker XVF3800's ring of 12 LEDs: always dim white while Appy runs, and the 3 towards
whoever is talking bright. The board says where the sound is, the ear whether it's a voice (the
board's own flag is up for typing and knocks too); nothing is saved on the board. A thread of its
own talks to it over USB, so hearing never depends on it. APPY_RING=off leaves it alone.
"""
import os
import struct
import threading
import time

VENDOR, PRODUCT = 0x2886, 0x001A
RESID, EFFECT, DOA, RING = 20, 12, 18, 19  # the board's resource and its three commands
RING_EFFECT = 5  # the LEDs show the colours RING gives
DIM, BRIGHT = 0x606060, 0xFFFFFF
LEDS = 12
HOLD_S = 0.8  # it stays lit this long after the last speech
POLL_S = 0.1
RETRY_S = 3.0  # how often to look for a board that's gone
TIMEOUT_MS = 200  # one USB transfer
RETRY_BUSY = 64  # the board's answer when it has to be asked again
USB = threading.Lock()  # one question and its answer at a time: respeaker.py talks to the same board
STOP_S = 1.0  # how long stop() waits for the thread


def led_for(angle: int) -> int:
    """The LED towards the board's direction `angle`. With the USB port at 6 it reads 352 on the
    USB side, its degrees run counterclockwise (measured live, 23 Dec: the ring was mirrored), and
    LED i is at 15 + 30*i degrees clockwise from 12 o'clock."""
    return round((180 - (angle - 352) - 15) / 30) % LEDS


class Spot:
    """Which LED to light round, from one look at the board's direction after another."""

    def __init__(self):
        self.led: int | None = None
        self._seen: list[int] = []  # the last looks with speech
        self._heard = 0.0

    def look(self, angle: int, speech: bool, now: float) -> int | None:
        if speech:
            self._heard = now
            self._seen = (self._seen + [led_for(angle)])[-3:]
            # it moves only when the last 3 agree within one LED
            if len(self._seen) == 3 and all((led - self._seen[-1] + 1) % LEDS <= 2 for led in self._seen):
                self.led = self._seen[-1]
        elif self.led is None or now - self._heard >= HOLD_S:
            self.led, self._seen = None, []
        return self.led


def _find():
    """The board, or None."""
    import usb.core  # here: the lite Appy does without it
    return usb.core.find(idVendor=VENDOR, idProduct=PRODUCT)


def _colours(spot: int | None) -> bytes:
    lit = set() if spot is None else {(spot + d) % LEDS for d in (-1, 0, 1)}
    return struct.pack(f"<{LEDS}I", *(BRIGHT if i in lit else DIM for i in range(LEDS)))


class Ring:
    def __init__(self, find=_find, talking=lambda: True):
        """`find()`: the USB device, or None. `talking()`: does the ear hear a voice?"""
        self._find = find
        self._talking = talking
        self._stopped = threading.Event()
        self._thread: threading.Thread | None = None
        self._told = None  # the state last printed
        self._lit = False  # the ring may have bright LEDs

    def start(self) -> None:
        """Light it and follow the voice, on a thread of its own (USB may hang)."""
        if os.getenv("APPY_RING", "").strip().lower() != "off":
            self._thread = threading.Thread(target=self._loop, daemon=True)
            self._thread.start()

    def stop(self) -> None:
        """The thread leaves the ring dim and ends; a hung board isn't waited for."""
        self._stopped.set()
        if self._thread:
            self._thread.join(STOP_S)

    def _loop(self) -> None:
        dev = None
        while not self._stopped.is_set():
            try:
                dev = self._find()
                if dev is None:
                    self._say("no ReSpeaker: its ring is left alone")
                else:
                    self._follow(dev)
            except ImportError:
                self._say("no USB: pip install pyusb")
            except Exception as e:  # unplugged, no permission, a board that answers nonsense
                self._say(f"can't use the ReSpeaker's ring: {type(e).__name__}: {e}")
            if not self._stopped.is_set():
                if dev is not None:
                    self._let_go(dev)
                    dev = None
                self._stopped.wait(RETRY_S)
        self._leave_dim(dev)

    def _follow(self, dev) -> None:
        """Until stop(); raises when the board is lost."""
        spot, shown = Spot(), None
        self._show(dev, None)
        self._write(dev, EFFECT, bytes([RING_EFFECT]))
        while not self._stopped.is_set():
            look = self._look(dev)
            if look is None:
                return
            self._say("the ring follows your voice")  # only once a look works too
            led = spot.look(look[0], bool(look[1]) and self._talking(), time.monotonic())
            if led != shown:
                self._show(dev, led)
                shown = led
            self._stopped.wait(POLL_S)

    def _leave_dim(self, dev) -> None:
        try:
            if dev is None and self._lit:  # an error left it lit: try once more
                dev = self._find()
            if dev is not None:
                self._show(dev, None)
        except Exception as e:
            print(f"[ring] couldn't dim the ring: {type(e).__name__}: {e}", flush=True)
        if dev is not None:
            self._let_go(dev)

    def _show(self, dev, spot: int | None) -> None:
        self._lit = self._lit or spot is not None  # before the write: it may work and still raise
        self._write(dev, RING, _colours(spot))
        self._lit = spot is not None

    def _write(self, dev, cmd: int, data: bytes) -> None:
        with USB:
            dev.ctrl_transfer(0x40, 0, cmd, RESID, data, TIMEOUT_MS)

    def _look(self, dev) -> tuple[int, int] | None:
        """(degrees, speech 0/1), or None once stop() has been called."""
        with USB:
            for _ in range(20):
                answer = bytes(dev.ctrl_transfer(0xC0, 0, 0x80 | DOA, RESID, 5, TIMEOUT_MS))
                if answer[0] == 0:
                    return struct.unpack("<HH", answer[1:5])
                if answer[0] != RETRY_BUSY:
                    raise RuntimeError(f"status {answer[0]}")
                if self._stopped.wait(0.01):
                    return None
        raise RuntimeError("no answer")

    def _let_go(self, dev) -> None:
        try:
            self._release(dev)
        except Exception:
            pass  # it's gone already

    def _release(self, dev) -> None:
        import usb.util
        usb.util.dispose_resources(dev)

    def _say(self, state: str) -> None:
        if state != self._told and not self._stopped.is_set():
            self._told = state
            print(f"[ring] {state}", flush=True)
