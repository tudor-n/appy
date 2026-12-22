"""The lite Appy's voice (lite.py): the Mac mini makes it (appy_voice/), this plays it on the TV.

The agent hands over a sentence at a time (`speak`). One thread asks the Mac for its audio, the next
sentence while this one still plays; another plays it, through the board's shared output where it can,
so the board's volume bar sets it too.

- Heard only while Tudor is there (`here`: the screensaver is off) and with the board's voice button on
  (`enabled`). `cut()` ends it mid-word: he typed something, left, or the workstation's Appy is back.
  What's left of that reply stays unsaid; `begin()` is the next one.
- The text never waits for it. No answer from the Mac, or no output: this reply is text only, and it's
  tried again RETRY_S later.
- While it may be heard, the Mac is told every HOLD_EVERY_S to keep the voice in memory; a minute after
  the last time it lets go of it.

Everything is handed in, so tests reach neither the Mac nor a sound card.
"""
from __future__ import annotations

import ctypes
import os
import queue
import threading
import time
from typing import Callable

import httpx

from lite_music import find_output
from speech_text import speakable
from status import SpeechActivity

HOLD_EVERY_S = 20.0
RETRY_S = 15.0
TIMEOUT = httpx.Timeout(12.0, connect=2.0)
MAX_CHARS = 900     # the service takes 1000
CHUNK_S = 0.05      # how soon a cut is noticed
LEAD_S = 0.25       # quiet first: a TV drops the first moment of sound after a silence
LATENCY_US = 200_000
TAIL_S = 0.3        # more than LATENCY_US


class NoOutput(Exception):
    pass


class AlsaOut:
    """16 bit mono to an ALSA output, through ctypes: no sound library on the laptop."""

    def __init__(self, name: str, rate: int):
        try:
            self._lib = lib = ctypes.CDLL("libasound.so.2")
        except OSError as exc:
            raise NoOutput(str(exc)) from exc
        self._rate, self._tail_s = rate, TAIL_S
        p, self._pcm = ctypes.c_void_p, ctypes.c_void_p()
        lib.snd_pcm_open.argtypes = [p, ctypes.c_char_p, ctypes.c_int, ctypes.c_int]
        lib.snd_pcm_hw_params_malloc.argtypes = [p]
        lib.snd_pcm_hw_params_free.argtypes = [p]
        lib.snd_pcm_hw_params_any.argtypes = lib.snd_pcm_hw_params.argtypes = [p, p]
        for fn in ("rate_resample", "access", "format", "channels"):
            getattr(lib, f"snd_pcm_hw_params_set_{fn}").argtypes = [p, p, ctypes.c_uint]
        lib.snd_pcm_hw_params_set_rate.argtypes = [p, p, ctypes.c_uint, ctypes.c_int]
        lib.snd_pcm_hw_params_set_buffer_time_near.argtypes = [p, p, p, p]
        lib.snd_pcm_hw_params_get_buffer_size.argtypes = [p, p]
        lib.snd_pcm_writei.argtypes, lib.snd_pcm_writei.restype = [p, ctypes.c_char_p, ctypes.c_ulong], ctypes.c_long
        lib.snd_pcm_recover.argtypes = [p, ctypes.c_int, ctypes.c_int]
        lib.snd_pcm_nonblock.argtypes = [p, ctypes.c_int]
        for fn in ("snd_pcm_drop", "snd_pcm_close"):
            getattr(lib, fn).argtypes = [p]
        # opened without waiting: something else may have the TV to itself
        if (err := lib.snd_pcm_open(ctypes.byref(self._pcm), name.encode(), 0, 1)) < 0:
            raise NoOutput(f"{name} doesn't open (error {err})")
        lib.snd_pcm_nonblock(self._pcm, 0)
        if (err := self._set_up(rate)) < 0:
            lib.snd_pcm_close(self._pcm)
            raise NoOutput(f"{name} doesn't take this sound (error {err})")

    def _set_up(self, rate: int) -> int:
        """Not snd_pcm_set_params: it wants a say in the period, and the shared output (dmix), whose
        period and buffer are fixed, refuses that ("Unable to get period size", on the lab's TV)."""
        lib, pcm, hw = self._lib, self._pcm, ctypes.c_void_p()
        if (err := lib.snd_pcm_hw_params_malloc(ctypes.byref(hw))) < 0:
            return err
        try:
            for step in (lambda: lib.snd_pcm_hw_params_any(pcm, hw),
                         lambda: lib.snd_pcm_hw_params_set_rate_resample(pcm, hw, 1),
                         lambda: lib.snd_pcm_hw_params_set_access(pcm, hw, 3),   # interleaved
                         lambda: lib.snd_pcm_hw_params_set_format(pcm, hw, 2),   # S16_LE
                         lambda: lib.snd_pcm_hw_params_set_channels(pcm, hw, 1),
                         lambda: lib.snd_pcm_hw_params_set_rate(pcm, hw, rate, 0)):
                if (err := step()) < 0:
                    return err
            want = ctypes.c_uint(LATENCY_US)  # a wish: an output with a fixed buffer keeps its own
            lib.snd_pcm_hw_params_set_buffer_time_near(pcm, hw, ctypes.byref(want), None)
            if (err := lib.snd_pcm_hw_params(pcm, hw)) < 0:  # makes it ready too
                return err
            size = ctypes.c_ulong()
            if lib.snd_pcm_hw_params_get_buffer_size(hw, ctypes.byref(size)) >= 0:
                self._tail_s = max(TAIL_S, 1.5 * size.value / rate)
            return 0
        finally:
            lib.snd_pcm_hw_params_free(hw)

    def write(self, pcm: bytes) -> None:
        while len(pcm) >= 2:
            n = self._lib.snd_pcm_writei(self._pcm, pcm, len(pcm) // 2)
            if n < 0:  # it ran dry between two sentences, as a rule
                if (err := self._lib.snd_pcm_recover(self._pcm, int(n), 1)) < 0:
                    raise NoOutput(f"the sound stopped (error {err})")
                continue
            pcm = pcm[n * 2:]

    def close(self, now: bool = False) -> None:
        """Once it has all been heard, or at once. Not snd_pcm_drain: that can hang when the TV
        goes away. With this much silence taken in, what came before it has been played."""
        try:
            if not now:
                self.write(b"\0\0" * int(self._rate * self._tail_s))
        finally:
            self._lib.snd_pcm_drop(self._pcm)
            self._lib.snd_pcm_close(self._pcm)


class NoVoice:
    """The agent's speaker without the Mac's voice: his lines are text on the board."""
    enabled = talking = False
    on_audio = here = None

    def speak(self, text: str) -> None: ...
    def begin(self) -> None: ...
    def cut(self) -> bool: return False
    def wait(self, timeout: float) -> None: ...
    def tick(self) -> None: ...
    def start(self) -> None: ...
    def stop(self) -> None: ...

    def __bool__(self) -> bool:
        return False


class LiteVoice:
    def __init__(self, url: str, token: str, *, voice: str = "am_puck", speed: float = 1.08, http=None,
                 output: Callable[[], str] = find_output, open_output: Callable = AlsaOut,
                 clock: Callable[[], float] = time.monotonic):
        self._http = http or httpx.Client(base_url=url, headers={"Authorization": f"Bearer {token}"}, timeout=TIMEOUT)
        self._voice, self._speed = voice, speed
        self._output, self._open, self._clock = output, open_output, clock
        self.enabled = True                                  # the board's voice button
        self.here: Callable[[], bool] = lambda: False        # set by lite
        self.on_audio: Callable[[str], None] = lambda state: None  # queued, playing, silent
        self._activity = SpeechActivity(lambda state: self.on_audio(state))
        self._lock = threading.Lock()
        self._reply = 0            # counts up at each cut: what was queued before it isn't said
        self._hushed = False       # until the next reply
        self._off_until = self._hold_at = float("-inf")
        self._holding = False
        self._lines: queue.Queue = queue.Queue()   # (reply, text), or (None, None): hold
        self._audio: queue.Queue = queue.Queue()   # (reply, pcm, rate)
        self._stop = threading.Event()
        self._out = None

    @classmethod
    def from_env(cls, env=os.environ) -> "LiteVoice | NoVoice":
        url, token = (env.get(k, "").strip() for k in ("LITE_VOICE_URL", "LITE_VOICE_TOKEN"))
        if not url or not token:
            print("[voice] off: not set up (appy_voice/deploy/deploy.sh, then lab-hub's lite-settings.sh)")
            return NoVoice()
        try:
            speed = float(env.get("SPEED") or 1.08)
        except ValueError:
            speed = 1.08
        print("[voice] on")
        chosen = env.get("LITE_AUDIO_DEVICE", "").strip()
        return cls(url, token, voice=env.get("VOICE", "").strip() or "am_puck", speed=speed,
                   output=lambda: find_output(chosen))

    # -- his side ----------------------------------------------------------------------------------
    @property
    def talking(self) -> bool:
        """Something is being said, or about to be."""
        return self._activity.active

    def _heard(self) -> bool:
        return self.enabled and self.here() and not self._stop.is_set()

    def begin(self) -> None:
        """A new reply: it may be said."""
        with self._lock:
            self._hushed = False

    def speak(self, text: str) -> None:
        text = speakable(text.strip())
        while text and self._heard():
            head = text if len(text) <= MAX_CHARS else (text[:MAX_CHARS].rpartition(" ")[0] or text[:MAX_CHARS])
            text = text[len(head):].strip()
            with self._lock:
                if self._hushed or self._clock() < self._off_until:
                    return
                self._activity.add()
                self._lines.put((self._reply, head))

    def cut(self) -> bool:
        """Silence now, and for the rest of this reply. Whether he was talking."""
        with self._lock:
            self._reply += 1
            self._hushed = True
            return self._activity.active

    def wait(self, timeout: float) -> None:
        """Until he has finished talking."""
        until = time.monotonic() + timeout
        while self.talking and time.monotonic() < until and not self._stop.is_set():
            time.sleep(0.05)

    def tick(self) -> None:
        """Now and then, from lite's ticker."""
        if not self._heard():
            if self.talking:
                self.cut()
            return
        now = self._clock()
        with self._lock:
            if self._holding or now < self._off_until or now - self._hold_at < HOLD_EVERY_S:
                return
            self._holding = True
        self._lines.put((None, None))

    def start(self) -> None:
        for step, name in ((self.fetch_once, "voice-ask"), (self.play_once, "voice-play")):
            threading.Thread(target=self._loop, args=(step,), daemon=True, name=name).start()

    def _loop(self, step: Callable[[], None]) -> None:
        while not self._stop.is_set():
            try:
                step(timeout=0.5)
            except Exception as exc:  # the thread must live: he'd be mute until the next start
                print(f"[voice] {type(exc).__name__}: {exc}", flush=True)

    def stop(self) -> None:
        self.cut()
        self._stop.set()

    # -- the two threads ---------------------------------------------------------------------------
    def _failed(self, reply: int | None, why: str) -> None:
        """Text only for the rest of this reply, and for RETRY_S."""
        print(f"[voice] {why}: text only for now", flush=True)
        with self._lock:
            self._off_until = self._clock() + RETRY_S
            if reply == self._reply:
                self._reply += 1
                self._hushed = True

    def fetch_once(self, timeout: float | None = None) -> None:
        try:
            reply, text = self._lines.get(timeout=timeout) if timeout else self._lines.get_nowait()
        except queue.Empty:
            return
        audio = None
        try:
            if text is None:
                self._hold_at = self._clock()
                self._http.post("/hold").raise_for_status()
            elif reply == self._reply:
                r = self._http.post("/speak", json={"text": text, "voice": self._voice, "speed": self._speed})
                if r.status_code == 422:
                    print(f"[voice] a line couldn't be said ({len(text)} characters)", flush=True)
                else:
                    r.raise_for_status()
                    audio = (reply, r.content, int(r.headers.get("X-Rate", "24000")))
                    self._hold_at = self._clock()  # speaking holds it too
        except (httpx.HTTPError, ValueError) as exc:
            code = getattr(getattr(exc, "response", None), "status_code", None)
            self._failed(reply, "no voice on the Mac now" if code == 503 else
                         f"the Mac's voice answered {code}" if code else
                         f"the Mac's voice doesn't answer ({type(exc).__name__})")
        finally:
            if text is None:
                self._holding = False
            elif audio:
                self._audio.put(audio)
            else:
                self._activity.done()

    def play_once(self, timeout: float | None = None) -> None:
        try:
            reply, pcm, rate = self._audio.get(timeout=timeout) if timeout else self._audio.get_nowait()
        except queue.Empty:
            return
        try:
            if reply == self._reply:
                if self._out is None:
                    self._out = self._open(self._output(), rate)
                    self._out.write(b"\0\0" * int(rate * LEAD_S))
                self._activity.playing()
                size = 2 * int(rate * CHUNK_S)
                for at in range(0, len(pcm), size):
                    if reply != self._reply:
                        break
                    self._out.write(pcm[at:at + size])
            if self._out and (reply != self._reply or self._audio.empty()):
                self._close(now=reply != self._reply)
        except NoOutput as exc:
            self._failed(reply, str(exc))
            self._close(now=True)
        finally:
            self._activity.done()

    def _close(self, now: bool) -> None:
        out, self._out = self._out, None
        if out:
            out.close(now=now)
