import collections
import os
import queue
import threading
import time
from dataclasses import dataclass

import numpy as np
import onnxruntime as ort
import sounddevice as sd
from kokoro_onnx import Kokoro

from appy_voice.engine import quick_phonemes
from status import SpeechActivity
from speech_text import Spoken, speakable, up_to

RATE = 24000
# Silent quickly when he's talked over (hold, cut): what the sound card already has can't be taken
# back, so it never has much, and it's given a little at a time
OUTPUT_LATENCY_S = 0.04  # asked of PortAudio, which keeps up to 4/3 of it; its own default is 0.035
BLOCK = RATE // 200  # 5 ms: how often he looks whether he's held, and how long he fades out and in
HOLD_TICK_S = 0.1  # how often on_held is asked
HOLD_MAX_S = 60.0  # should whoever held him never let go: he goes on by himself
LINES_KEPT = 400
CLOSE_WAIT_S = 2.0  # at the end, for a sentence that's being made or a sound card that's stuck
REOPEN_S = 0.5  # after the sound card failed, until it's tried again


@dataclass
class _Line(Spoken):
    clean: str = ""  # as the voice gets it (speech_text.speakable)
    reply: int = 0  # which cut() ends it
    at: int = 0  # how many of its samples have been played


def _guarded(told):
    """`told` (or None), whose errors never reach the voice's threads: a turn waits for them."""
    if told is None:
        return None

    def call(*args):
        try:
            told(*args)
        except Exception as e:
            print(f"[voice] {type(e).__name__}: {e}", flush=True)
    return call


def provider_warning(requested: str | None, active: list[str]) -> str | None:
    """A message if Kokoro asked for an ONNX provider but onnxruntime fell back.

    onnxruntime falls back to the CPU silently (we turn its logging down), which made
    every sentence 4x slower to synthesise without anyone noticing.
    """
    if not requested or requested in active:
        return None
    return (
        f"[voice] WARNING: ONNX_PROVIDER={requested} but Kokoro is running on {active}. "
        "The CPU-only onnxruntime has probably overwritten onnxruntime-gpu; fix with: "
        ".venv/bin/pip install --force-reinstall --no-deps onnxruntime-gpu"
    )


class Speaker:
    def __init__(self, on_audio=None, on_text=None, on_part=None, quick=True, kokoro=None,
                 open_stream=None):
        """on_audio(state) reports "queued", "playing" (the audio has actually started), "paused"
        (hold) and "silent" (everything queued has played, failed or been cut); see SpeechActivity.
        on_text(text) gets every line he says as it begins to be heard; on_part(text) what has been
        heard of that line when he's held or cut off in it, and the whole of it when he goes on.
        `quick`: he can be silenced within a line (APPY_FALL_SILENT). `kokoro` and `open_stream`
        are for tests."""
        self._activity = SpeechActivity(_guarded(on_audio))
        self.on_text, self.on_part = _guarded(on_text), _guarded(on_part)
        self.on_held = None  # (): asked every HOLD_TICK_S while he's held, from his own thread
        self.hold_max_s = HOLD_MAX_S
        self._quick = quick
        self._open_stream = open_stream or self._sound_card
        self._retry_at = 0.0  # the sound card failed: not opened again before this
        self._cond = threading.Condition()
        self._held = False
        self._waiting = False  # he's in the middle of being held (for tests)
        self._hushed = False  # cut off: nothing more is taken until begin()
        self._reply = 0  # counts up at each cut: what was queued before it isn't said
        self._lines: collections.deque[_Line] = collections.deque(maxlen=LINES_KEPT)  # this turn's

        self.voice = os.getenv("VOICE", "am_puck")
        self.speed = float(os.getenv("SPEED", "1.08"))
        self.kokoro = kokoro or self._load()
        self.speech_queue = queue.Queue()
        self.audio_queue = queue.Queue()

        threading.Thread(target=self._synth_worker, daemon=True).start()
        self._player = threading.Thread(target=self._play_worker, daemon=True)
        self._player.start()
        if kokoro is None:  # the first line shouldn't wait for the model to warm up
            threading.Thread(
                target=lambda: self.kokoro.create(
                    "a", voice=self.voice, speed=self.speed, lang="en-us"
                ),
                daemon=True,
            ).start()

    @staticmethod
    def _load() -> Kokoro:
        ort.set_default_logger_severity(3)
        ort.preload_dlls()
        model = os.getenv("KOKORO_MODEL", "kokoro-v1.0.onnx")
        voices = os.getenv("KOKORO_VOICES", "voices-v1.0.bin")
        kokoro = Kokoro(model, voices)
        kokoro.tokenizer.phonemize = quick_phonemes(kokoro.tokenizer)
        warning = provider_warning(os.getenv("ONNX_PROVIDER"), kokoro.sess.get_providers())
        if warning:
            print(warning, flush=True)
        return kokoro

    def _sound_card(self):
        asked = {"latency": OUTPUT_LATENCY_S} if self._quick else {}
        try:
            stream = sd.OutputStream(samplerate=RATE, channels=1, dtype="float32", **asked)
            stream.start()
            return stream
        except Exception:  # PortAudio looks for sound cards only once: have it look again
            sd._terminate()
            sd._initialize()
            raise

    def _synth_worker(self):
        while True:
            line = self.speech_queue.get()
            if line is None:
                self.audio_queue.put(None)
                self.speech_queue.task_done()
                break
            try:
                if self._gone(line):
                    self._activity.done()
                    continue
                samples, _ = self.kokoro.create(
                    line.clean, voice=self.voice, speed=self.speed, lang="en-us"
                )
                self.audio_queue.put((line, samples.astype(np.float32)))
            except Exception as e:
                print(f"TTS synth error: {e}")
                self._activity.done()  # nothing will play for this sentence
            finally:
                self.speech_queue.task_done()

    def _opened(self):
        """The sound card, or None when it can't be opened (now, or a moment ago)."""
        if time.monotonic() < self._retry_at:
            return None
        try:
            stream = self._open_stream()
            print(f"[voice] the sound card keeps {stream.write_available * 1000 / RATE:.0f} ms "
                  f"(latency {stream.latency * 1000:.0f} ms)", flush=True)
            return stream
        except Exception as e:
            print(f"[voice] no sound: {type(e).__name__}: {e}", flush=True)
            self._retry_at = time.monotonic() + REOPEN_S
            return None

    def _play_worker(self):
        """Never ends on an error, and every line is marked done: wait() is waiting for that."""
        stream = self._opened()
        while True:
            item = self.audio_queue.get()
            try:
                if item is None:
                    if stream:
                        stream.close()
                    return
                for _ in range(2):  # once more, from where it was, if the sound card fails in it
                    if (stream := stream or self._opened()) is None:
                        break
                    try:
                        self._play(stream, *item)
                        break
                    except Exception as e:
                        print(f"[voice] the sound stopped: {type(e).__name__}: {e}", flush=True)
                        stream = self._closed(stream)
                        time.sleep(REOPEN_S)
            finally:
                if item is not None:
                    self._activity.done()
                self.audio_queue.task_done()

    @staticmethod
    def _closed(stream) -> None:
        try:
            stream.close()
        except Exception as e:
            print(f"[voice] closing it failed too: {e}", flush=True)

    def _play(self, stream, line: _Line, samples) -> None:
        """One line, until it's over or cut off. Held, he fades out within a block, and goes on from
        where that block began."""
        total = len(samples)
        size = BLOCK if self._quick else max(1, total)
        sounding, gaps = False, 0
        while line.at < total:
            at = line.at
            # read before `held`: he's only marked paused once held, so paused but not held is over
            was_paused = self._activity.is_paused
            with self._cond:
                held, gone = self._held, self._gone(line)
            piece = samples[at:at + size]
            ramp = np.linspace(0, 1, len(piece), dtype=np.float32)
            if held or gone:
                if sounding:
                    stream.write(piece * ramp[::-1])
                    sounding = False
                    if self.on_part:
                        self.on_part(up_to(line.clean, line.share))
                if gone:
                    return
                self._stay_held(line)
                continue
            if not sounding or was_paused:
                self._activity.playing()
                told = self.on_part if at else self.on_text
                if told and line.clean:
                    told(line.clean)
            ran_dry = stream.write(piece * ramp if at and not sounding else piece)
            gaps += bool(ran_dry and sounding)  # it always has before a line's first block
            sounding = True
            line.at = at + len(piece)
            line.share = line.at / total
        if gaps:  # often: OUTPUT_LATENCY_S is too short for this computer
            print(f"[voice] {gaps} gaps in that line", flush=True)

    def _stay_held(self, line: _Line) -> None:
        """Until he may go on, or this line is cut."""
        since, self._waiting = time.monotonic(), True
        while True:
            with self._cond:
                if self._cond.wait_for(lambda: not self._held or self._gone(line), HOLD_TICK_S):
                    self._waiting = False
                    return
            try:
                if self.on_held:
                    self.on_held()
            except Exception as e:
                print(f"[voice] held, and {type(e).__name__}: {e}: going on", flush=True)
                self.carry_on()
            if time.monotonic() - since > self.hold_max_s:
                print("[voice] held for too long: going on", flush=True)
                self.carry_on()

    def _gone(self, line: _Line) -> bool:
        return line.reply != self._reply

    # ---------- talked over ----------
    def hold(self) -> None:
        """Silent at once, mid-word, until carry_on() or cut(). What comes after waits too."""
        with self._cond:
            self._held = True
        self._activity.paused()

    def carry_on(self) -> None:
        """On from where he was held."""
        with self._cond:
            self._held = False
            self._cond.notify_all()

    def cut(self) -> None:
        """Silent, and the rest of this turn stays unsaid, also what is still to come of it."""
        with self._cond:
            self._reply += 1
            self._hushed, self._held = True, False
            self._cond.notify_all()

    def begin(self) -> None:
        """A new turn: he may speak (a hold stays)."""
        with self._cond:
            self._hushed = False
            self._lines.clear()

    def said(self) -> list[Spoken]:
        """This turn's lines, and how much of each has been heard."""
        with self._cond:
            return [Spoken(line.text, line.share) for line in self._lines]

    def _line(self, text: str, clean: str) -> _Line | None:
        """`text` as a line of this turn; None once he's been cut off."""
        with self._cond:
            if self._hushed:
                return None
            line = _Line(text, clean=clean, reply=self._reply)
            self._lines.append(line)
        self._activity.add()
        return line

    def render(self, text: str):
        """`text`'s audio, made now, for a line that must play in an instant later (presence's
        ready-made bye)."""
        clean = speakable(text.strip())
        if not clean:
            return None
        samples, _ = self.kokoro.create(clean, voice=self.voice, speed=self.speed, lang="en-us")
        return samples.astype(np.float32)

    def play(self, samples, text: str = "") -> None:
        """Audio from render() (of `text`), straight to the speakers."""
        if line := self._line(text, text):
            self.audio_queue.put((line, samples))

    def speak(self, text: str):
        text = text.strip()
        clean = speakable(text)
        if clean and (line := self._line(text, clean)):
            self.speech_queue.put(line)

    def wait(self):
        self.speech_queue.join()
        self.audio_queue.join()

    def close(self):
        """Silent, and done with the sound card: PortAudio is ended when Python exits, and a thread
        still writing to it then crashes the whole program."""
        self.cut()
        self.speech_queue.put(None)
        self._player.join(CLOSE_WAIT_S)
