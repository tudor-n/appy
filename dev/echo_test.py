"""Does the ReSpeaker still hear Tudor over the music, with and without a copy of it to cancel?

    .venv/bin/python dev/echo_test.py            # with Appy closed, at the desk

The same lines over a song: without the copy, with it, and with it and mono speakers (the board has
one channel to compare with). --quiet adds a round without music. Each line is shown, recorded for a
few seconds and given to Whisper the way Appy does it, from both of the board's channels.
Nothing is turned down while you talk, so it's harder than with Appy running. Recordings stay in
memory, and the sound settings are put back at the end.
"""
import argparse
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import mic  # noqa: E402
from echo import SETTLE_S, EchoCancel  # noqa: E402

LINES = ["Dummy, stop!", "Appy, turn the lamp on.", "Appy, what's the weather tomorrow?",
         "Stop!", "Appy, skip this song.", "Appy, how long until the print is done?"]
RATE, LINE_S = 16000, 4.0


def pactl(*args: str) -> str:
    return subprocess.run(["pactl", *args], capture_output=True, text=True, check=True, timeout=5,
                          env={**os.environ, "LC_ALL": "C"}).stdout.strip()


def board_card() -> str | None:
    for stream in Path("/proc/asound").glob("card*/stream0"):
        if "reSpeaker XVF3800" in stream.read_text():
            return stream.parent.name.removeprefix("card")
    return None


class Copy:
    """APPY_ECHO_CANCEL=copy while open, as Appy does it."""

    def __init__(self, mono: bool):
        os.environ["APPY_ECHO_STEREO"] = "" if mono else "1"
        self.echo = EchoCancel("copy", lambda: True)

    def __enter__(self):
        self.echo.check()

    def __exit__(self, *_):
        self.echo.stop()


class Recorder:
    """One recording all along, as Appy's is: starting another upsets the timing of the copy."""

    def __init__(self, device: str):
        self._chunks: list[bytes] = []
        self._proc = subprocess.Popen(["parec", f"--device={device}", f"--rate={RATE}", "--channels=2",
                                       "--format=float32le", "--latency-msec=30"], stdout=subprocess.PIPE)
        threading.Thread(target=self._pull, daemon=True).start()

    def _pull(self):
        while chunk := self._proc.stdout.read(3200):
            self._chunks.append(chunk)

    def take(self, seconds: float) -> np.ndarray:
        """The next seconds, (samples, 2)."""
        start = len(self._chunks)
        time.sleep(seconds)
        return np.frombuffer(b"".join(self._chunks[start:]), dtype="<f4").reshape(-1, 2)

    def stop(self):
        self._proc.terminate()
        self._proc.wait()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lines", type=int, default=len(LINES), help="only the first N lines")
    ap.add_argument("--quiet", action="store_true", help="a round without music first")
    args = ap.parse_args()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    source = mic.pick(mic.list_sources(), None)
    if source.kind != "respeaker":
        sys.exit("The ReSpeaker isn't plugged in.")
    print("Loading Whisper...", flush=True)
    from faster_whisper import WhisperModel

    from hearing import WHISPER_PROMPT, filter_transcript
    asr = WhisperModel(os.getenv("WHISPER_MODEL", "turbo"), device=os.getenv("WHISPER_DEVICE", "cuda"),
                       compute_type=os.getenv("WHISPER_COMPUTE", "float16"))

    def whisper(audio):
        segments, _ = asr.transcribe(np.ascontiguousarray(audio), language="en", beam_size=3,
                                     condition_on_previous_text=False, no_speech_threshold=0.6,
                                     log_prob_threshold=-1.0, initial_prompt=WHISPER_PROMPT)
        return filter_transcript(" ".join(s.text.strip() for s in segments)) or "(nothing)"

    ear = Recorder(source.device)

    def round_(title, settle=1.0):
        print(f"\n=== {title} ===", flush=True)
        if settle > 1:
            print(f"  Settling for {settle:.0f} s, nothing to say yet...", flush=True)
        time.sleep(settle)
        print("  In the mic before you talk, left/right: %.0f / %.0f dB" % tuple(
            20 * np.log10(np.sqrt((ear.take(2.0) ** 2).mean(0)) + 1e-9)))
        takes = []
        for line in LINES[:args.lines]:
            print(f"  Say:  {line}", flush=True)
            takes.append(ear.take(LINE_S))
            print("  ...", flush=True)
            time.sleep(0.8)
        print("  What Whisper heard (left | right):")
        for line, take in zip(LINES, takes):
            print(f"    {line:42} {whisper(take[:, 0])}  |  {whisper(take[:, 1])}", flush=True)

    try:
        if args.quiet:
            input("\nPause any music, then press Enter. Say each line when it shows up. ")
            round_("No music")
        input("\nPlay a song with singing, as loud as you'd normally have it, and press Enter. "
              "Say each line when it shows up. ")
        round_("1. Music, no copy")
        for title, mono in (("2. Music with the copy, mono speakers", True),
                            ("3. Music with the copy, stereo speakers", False)):
            input("\nKeep the music playing and press Enter. ")
            with Copy(mono):
                round_(title, SETTLE_S)
    finally:
        ear.stop()
    print("\nDone. The sound settings are back as they were.")

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped. The sound settings are back as they were.")
