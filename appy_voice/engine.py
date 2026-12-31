"""Kokoro in a process of its own, in memory only while someone holds it.

The lite Appy calls hold() again and again while he has the board; HOLD_S after the last call the
process ends, and with it every byte the voice took (unloading inside one process gives little
back). So it also goes when the laptop loses power and nobody says goodbye.

Gemma comes first: when macOS reports memory pressure the voice goes at once, and stays away for
COOLDOWN_S after the pressure is gone, so it doesn't bounce in and out.
"""
from __future__ import annotations

import multiprocessing
import subprocess
import threading
import time

RATE = 24000          # Kokoro's own: mono, 16 bit
HOLD_S = 60.0
COOLDOWN_S = 60.0
LOAD_TIMEOUT_S = 20.0
SPEAK_TIMEOUT_S = 20.0
THREADS = 4           # the M4's fast cores; on the CPU, so none of the model's GPU allowance


class Unavailable(Exception):
    """No voice now: the caller shows the text and carries on."""


def pressure() -> int:
    """macOS's memory pressure: 1 normal, 2 warning, 4 critical. 1 when it can't be read."""
    try:
        out = subprocess.run(["/usr/sbin/sysctl", "-n", "kern.memorystatus_vm_pressure_level"],
                             capture_output=True, text=True, timeout=3)
        return int(out.stdout.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return 1


def to_pcm(samples) -> bytes:
    import numpy as np
    return (np.clip(np.asarray(samples), -1.0, 1.0) * 32767).astype("<i2").tobytes()


def quick_phonemes(tokenizer):
    """The tokenizer's own `phonemize`, with one espeak kept for good. kokoro-onnx starts a new one for
    every line, 0.37 s each on the Mac mini: more than the model takes for a short sentence. None of
    them is ever let go either, 6 MB each. One at a time: espeak keeps its state in globals."""
    from phonemizer.backend import EspeakBackend
    backends: dict = {}
    lock = threading.Lock()

    def phonemize(text: str, lang: str = "en-us", norm: bool = True) -> str:
        lines = [line for line in (tokenizer.normalize_text(text) if norm else text).splitlines() if line.strip()]
        with lock:
            if lang not in backends:
                backends[lang] = EspeakBackend(lang, preserve_punctuation=True, with_stress=True)
            said = "\n".join(backends[lang].phonemize(lines))
        return "".join(c for c in said if c in tokenizer.vocab).strip()
    return phonemize


def _child(pipe, model: str, voices: str) -> None:
    """The voice's process: loads, says "ready", then answers (text, voice, speed) with audio."""
    try:
        import onnxruntime as ort
        from kokoro_onnx import Kokoro
        options = ort.SessionOptions()
        options.intra_op_num_threads = THREADS
        kokoro = Kokoro.from_session(
            ort.InferenceSession(model, options, providers=["CPUExecutionProvider"]), voices)
        kokoro.tokenizer.phonemize = quick_phonemes(kokoro.tokenizer)
        kokoro.tokenizer.phonemize("Ready.")  # espeak starts now, not with his first line
        pipe.send(("ready", None))
        while True:
            text, voice, speed = pipe.recv()
            try:
                samples, _ = kokoro.create(text, voice=voice, speed=speed, lang="en-us")
                pipe.send(("audio", to_pcm(samples)))
            except Exception as e:  # one bad line; the next may be fine
                pipe.send(("error", f"{type(e).__name__}: {e}"))
    except EOFError:
        pass  # the service is gone
    except Exception as e:
        try:
            pipe.send(("error", f"{type(e).__name__}: {e}"))
        except OSError:
            pass


class Worker:
    def __init__(self, model: str, voices: str, target=_child):
        ctx = multiprocessing.get_context("spawn")
        self._pipe, theirs = ctx.Pipe()
        self._process = ctx.Process(target=target, args=(theirs, model, voices), daemon=True)
        self._process.start()
        theirs.close()  # so a dead child reads as EOF here

    def _answer(self, timeout: float):
        try:
            if not self._pipe.poll(timeout):
                raise Unavailable("the voice took too long")
            return self._pipe.recv()
        except (EOFError, OSError) as e:
            raise Unavailable("the voice's process ended") from e

    def wait_ready(self) -> None:
        kind, what = self._answer(LOAD_TIMEOUT_S)
        if kind != "ready":
            raise Unavailable(f"the voice didn't load: {what}")

    def say(self, text: str, voice: str, speed: float) -> bytes:
        """The audio. ValueError: this line failed, the voice itself is fine."""
        try:
            self._pipe.send((text, voice, speed))
        except OSError as e:
            raise Unavailable("the voice's process ended") from e
        kind, what = self._answer(SPEAK_TIMEOUT_S)
        if kind != "audio":
            raise ValueError(what)
        return what

    def alive(self) -> bool:
        return self._process.is_alive()

    def stop(self) -> None:
        # the pipe stays open: another thread may be waiting on it, and reads EOF once the child ends
        self._process.kill()
        self._process.join(5)


class Engine:
    def __init__(self, make_worker, pressure=pressure, clock=time.monotonic, log=print):
        self._make, self._pressure, self._clock, self._log = make_worker, pressure, clock, log
        self._turn = threading.Lock()   # one load or line at a time
        self._state = threading.Lock()  # the fields below; never held while waiting
        self._worker = None
        self._until = 0.0
        self._barred_until = 0.0

    def loaded(self) -> bool:
        with self._state:
            return self._worker is not None

    def hold(self) -> None:
        """Keep the voice in memory for HOLD_S more; loads it if it isn't. Raises Unavailable."""
        self._renew()
        with self._turn:
            self._ready()

    def speak(self, text: str, voice: str, speed: float) -> bytes:
        self._renew()
        with self._turn:
            worker = self._ready()
            try:
                return worker.say(text, voice, speed)
            except Unavailable as e:
                self._drop(str(e), worker)
                raise
            finally:
                self._renew()

    def tick(self) -> None:
        """Once a second or so: lets go of the voice when it's time."""
        if self._tight():
            self._drop("memory is tight")
            return
        with self._state:
            worker = self._worker if self._clock() >= self._until else None
        if worker is not None:
            self._drop("nobody needs it", worker)

    def close(self) -> None:
        self._drop("the service is stopping")

    def _renew(self) -> None:
        with self._state:
            self._until = self._clock() + HOLD_S

    def _tight(self) -> bool:
        tight = self._pressure() > 1
        with self._state:
            if tight:
                self._barred_until = self._clock() + COOLDOWN_S
            return tight or self._clock() < self._barred_until

    def _ready(self):
        if self._tight():
            self._drop("memory is tight")
            raise Unavailable("memory is tight on the Mac")
        with self._state:
            worker = self._worker
        if worker is not None and worker.alive():
            return worker
        if worker is not None:
            self._drop("its process ended", worker)
        start = time.monotonic()
        worker = self._make()
        with self._state:
            self._worker = worker  # before it's ready, so tick() can end a load too
        try:
            worker.wait_ready()
        except Unavailable as e:
            self._drop(str(e), worker)
            raise
        self._log(f"loaded in {time.monotonic() - start:.1f} s")
        return worker

    def _drop(self, why: str, worker=None) -> None:
        """End the voice's process: `worker`, if it's still the one, or whichever there is."""
        with self._state:
            mine = self._worker
            if mine is None or (worker is not None and worker is not mine):
                return
            self._worker = None
        mine.stop()
        self._log(f"unloaded: {why}")
