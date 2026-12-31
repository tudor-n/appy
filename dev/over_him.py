"""Record what the ReSpeaker hears while Appy talks, alone and with Tudor talking over him.

    .venv/bin/python dev/over_him.py             # with Appy closed, at the desk, about 6 minutes

He says lines, and the screen says when to keep quiet, when to talk over him and when to cough. The
second half is the same over a song. dev/whose_eval.py then tries the detector (whose.py) on it.
Unlike dev/echo_test.py this SAVES the recording: both mic channels and what the speakers played, in
~/.local/share/appy/datasets/over-him/, for this user only and never in the repo. The sound settings
are put back at the end.

--board tries the board's own setting for two voices at once instead (PP_DTSENSITIVE, for the left
channel: low suppresses his echo hardest, high keeps Tudor's voice better), the same lines with each
value. It isn't saved on the board, and is put back at the end; unplugging the board does that too.
"""
import argparse
import json
import os
import signal
import struct
import subprocess
import sys
import threading
import time
import wave
from datetime import datetime
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
import mic  # noqa: E402
from echo import SETTLE_S, SPEAKERS, EchoCancel  # noqa: E402

RATE = 16000
OUT = Path.home() / ".local/share/appy/datasets/over-him"
OVER_AFTER_S = 1.5  # he has been talking this long when the line to say comes up

ALONE = ["Fair enough. I'll stay out of the way while you work through that terminal.",
         "The printer just started on the dock. What's that one for?",
         "Yes, sir.",
         "It's nineteen degrees and clear now, with a bit of wind from the west later this afternoon.",
         "I moved the reminder to four, and the lamp on the bench is off. Anything else, boss?"]
LONG = ["The print has about forty minutes left, the bed is at seventy degrees, and the first layers look clean, so I'd leave it alone for now.",
        "Tomorrow starts cloudy, clears up around noon, and it should stay dry until the evening, with a high of about eleven degrees.",
        "There are three things open on the rover: the dock, the wiring for the display, and the last test drive on the carpet.",
        "I put the album on from the start, turned the volume down a little, and I'll keep similar songs coming once it's over.",
        "The arm is parked and the power is on, but Live is off, so he won't move until you switch it back on yourself.",
        "You were on the hearing code last, with two tests still failing, and there was a note about the microphone on the desk.",
        "The best way is to print it standing up, with a brim, at a slower speed, and to leave it on the bed until it's cold.",
        "I looked through the notes from last week, and the only thing that isn't done yet is the cable for the second camera."]
OVER = ["Stop.", "What about tomorrow?", "Appy, hold on a second.", "No, the other one.",
        "Dummy, stop!", "Okay, okay, that's enough.", "Wait, that's not what I asked for.",
        "Can you turn the lamp on?"]
OVER_MUSIC = ["Appy, stop.", "Skip this one.", "Never mind.", "Dummy, stop!", "Wait, what did you say?",
              "Turn it down a little.", "No, I meant the other project.", "Shh."]
DOUBLE_TALK = (0, 3, 5, 13, 15)  # 10 and up: with its extra detector of the near voice
OVER_BOARD = ["What about tomorrow?", "Turn the lamp off, please.", "No, I meant the other project."]
NOISES = ["Cough", "Type on the keyboard", "Knock on the desk twice", "Clear your throat",
          "Move your chair or put a cup down"]
TALK = ["Yeah, go ahead.", "What's next on the list?", "Turn the lamp off, please.", "It's for the new dock."]
TALK_MUSIC = ["Skip this one.", "What's this song called?", "Turn it up a bit.", "Stop.",
              "How long until the print is done?", "Dummy, stop!"]


class Tap:
    """One recording from start to end, and when its first sample was."""

    def __init__(self, device: str, channels: int):
        self.channels, self.t0, self._chunks = channels, None, []
        self._proc = subprocess.Popen(
            ["parec", f"--device={device}", f"--rate={RATE}", f"--channels={channels}",
             "--format=s16le", "--latency-msec=30", f"--client-name=appy-ear-{channels}"], stdout=subprocess.PIPE)
        self._thread = threading.Thread(target=self._pull, daemon=True)
        self._thread.start()

    def _pull(self):
        size = 512 * 2 * self.channels
        while chunk := self._proc.stdout.read(size):
            if self.t0 is None:
                self.t0 = time.monotonic() - len(chunk) / 2 / self.channels / RATE
            self._chunks.append(chunk)

    def level(self, seconds: float) -> list[float]:
        n = max(1, int(seconds * RATE / 512))
        a = np.frombuffer(b"".join(self._chunks[-n:]), "<i2").reshape(-1, self.channels) / 32768
        return [round(float(v)) for v in 20 * np.log10(np.sqrt((a ** 2).mean(0)) + 1e-9)]

    def stop(self) -> bytes:
        self._proc.terminate()
        self._proc.wait()
        self._thread.join(2)
        return b"".join(self._chunks)


class Take:
    def __init__(self, voice, play):
        self.voice, self.play, self.events = voice, play, []

    def note(self, at: float, until: float, who: str, text: str, round_: str, music: bool) -> None:
        self.events.append({"at": at, "until": until, "who": who, "text": text, "round": round_,
                            "music": music})

    def line(self, text: str, round_: str, music: bool, over: tuple[str, str] | None = None) -> None:
        """He says `text`; with `over` = (who, what to do), that comes up while he talks."""
        audio = self.voice(text)
        began = time.monotonic()
        t = threading.Thread(target=self.play, args=(audio,))
        t.start()
        if over:
            time.sleep(OVER_AFTER_S)
            who, what = over
            print(f"     >>>  {what if who == 'noise' else 'Say:  ' + what}", flush=True)
            asked = time.monotonic()
        t.join()
        ended = time.monotonic()
        self.note(began, ended, "appy", text, round_, music)
        if over:
            time.sleep(max(1.2, asked + 3.5 - ended))
            self.note(asked, time.monotonic(), who, what, round_, music)
        else:
            time.sleep(1.2)

    def you(self, text: str, round_: str, music: bool) -> None:
        print(f"     >>>  Say:  {text}", flush=True)
        asked = time.monotonic()
        time.sleep(3.5)
        self.note(asked, time.monotonic(), "tudor", text, round_, music)
        print("          ...", flush=True)
        time.sleep(0.8)

    def quiet(self, seconds: float, round_: str, music: bool) -> None:
        began = time.monotonic()
        time.sleep(seconds)
        self.note(began, time.monotonic(), "nobody", "", round_, music)

    def half(self, music: bool) -> None:
        song = "song, " if music else ""
        self.head("Stay quiet. Nobody talks.")
        self.quiet(20 if music else 6, song + "nobody", music)
        self.head("Stay quiet while he talks.")
        for text in ALONE:
            self.line(text, song + "he alone", music)
        self.head("Talk over him: say each line as soon as it shows up, in your normal voice.")
        for text, over in zip(LONG, OVER_MUSIC if music else OVER):
            self.line(text, song + "over him", music, ("tudor", over))
        self.head("Don't talk. Make the noise that shows up.")
        for text, noise in zip(LONG[:2] if music else LONG, NOISES):
            self.line(text, song + "noise", music, ("noise", noise))
        self.head("Now he's quiet. Say each line when it shows up.")
        for text in TALK_MUSIC if music else TALK:
            self.you(text, song + "you alone", music)

    def board(self, music: bool, set_to) -> None:
        song = "song, " if music else ""
        self.head("Each time: stay quiet for his first line, then talk over the next three.")
        for value in DOUBLE_TALK:
            set_to(value)
            print(f"\n  Setting {value}. Stay quiet for this one...", flush=True)
            time.sleep(1)
            round_ = f"{song}setting {value}"
            self.line(LONG[-1], round_, music)
            for text, over in zip(LONG, OVER_BOARD):
                self.line(text, round_, music, ("tudor", over))

    @staticmethod
    def head(text: str) -> None:
        print(f"\n  {text}", flush=True)
        time.sleep(3)


def save(folder: Path, taps: dict, raw: dict, events: list[dict]) -> None:
    folder.mkdir(parents=True, mode=0o700)
    for name, tap in taps.items():
        with wave.open(str(folder / f"{name}.wav"), "wb") as w:
            w.setnchannels(tap.channels)
            w.setsampwidth(2)
            w.setframerate(RATE)
            w.writeframes(raw[name])
    (folder / "events.json").write_text(json.dumps(
        {"rate": RATE, **{f"{n}_t0": t.t0 for n, t in taps.items()}, "events": events}, indent=1))
    for f in folder.iterdir():
        f.chmod(0o600)


def pactl(*args: str) -> str:
    return subprocess.run(["pactl", *args], capture_output=True, text=True, timeout=5,
                          env={**os.environ, "LC_ALL": "C"}).stdout.strip()


class Board:
    """Its setting for two voices at once, over USB, put back by restore()."""
    WHERE = 17, 31  # resource and command, from Seeed's xvf_host.py; one int32

    def __init__(self):
        from ring import _find
        self.dev = _find()
        self.was = self.read()

    def read(self) -> int:
        for _ in range(50):
            answer = bytes(self.dev.ctrl_transfer(0xC0, 0, 0x80 | self.WHERE[1], self.WHERE[0], 5, 500))
            if answer[0] == 0:
                return struct.unpack("<i", answer[1:5])[0]
            time.sleep(0.01)
        raise OSError("the board doesn't answer")

    def set(self, value: int) -> None:
        self.dev.ctrl_transfer(0x40, 0, self.WHERE[1], self.WHERE[0], struct.pack("<i", value), 500)
        time.sleep(0.05)
        if (now := self.read()) != value:
            raise OSError(f"the board kept {now} instead of {value}")

    def restore(self) -> None:
        self.set(self.was)


def appy_runs() -> bool:
    """Is an Appy open? He'd answer all this, and has the output himself."""
    for cmd in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            args = cmd.read_bytes().split(b"\0")
            if b"python" in args[0] and args[1:2] == [b"main.py"]:
                return True
        except (OSError, IndexError):
            continue
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--board", action="store_true", help="try the board's setting for two voices")
    args = ap.parse_args()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    if appy_runs():
        sys.exit("Appy is running: quit him first.")
    source = mic.pick(mic.list_sources(), None)
    if source.kind != "respeaker":
        sys.exit("The ReSpeaker isn't plugged in.")
    print(f"This records you and Appy for about 6 minutes and SAVES it on this laptop only:\n  {OUT}\n"
          "Delete that folder whenever you like. Ctrl+C stops it, and then nothing is saved.")
    input("Pause any music, then press Enter. ")

    from dotenv import load_dotenv
    load_dotenv()
    import sounddevice as sd
    from kokoro_onnx import Kokoro
    import onnxruntime
    onnxruntime.set_default_logger_severity(3)
    onnxruntime.preload_dlls()  # as voice.py: the graphics card's libraries
    print("Making his lines...", flush=True)
    kokoro = Kokoro(os.getenv("KOKORO_MODEL", "kokoro-v1.0.onnx"), os.getenv("KOKORO_VOICES", "voices-v1.0.bin"))
    made = {text: kokoro.create(text, voice=os.getenv("VOICE", "am_puck"), lang="en-us",
                                speed=float(os.getenv("SPEED", "1.08")))[0].astype(np.float32)
            for text in dict.fromkeys(ALONE + LONG)}

    board = Board() if args.board else None
    muted = pactl("get-source-mute", source.device).endswith("yes")
    if muted:
        print("The ReSpeaker is muted: on for the recording, muted again after it.")
        pactl("set-source-mute", source.device, "0")
    os.environ["APPY_ECHO_STEREO"] = ""
    echo = EchoCancel("copy", lambda: True)
    taps: dict[str, Tap] = {}
    try:
        taps["mic"] = Tap(source.device, 2)  # before the copy: another start upsets its timing
        echo.check()
        if pactl("get-default-sink") != SPEAKERS:
            sys.exit("The copy for the ReSpeaker couldn't be set up.")
        taps["played"] = Tap(f"{SPEAKERS}.monitor", 1)
        with sd.OutputStream(samplerate=24000, channels=1, dtype="float32") as stream:
            def play(audio):
                stream.write(audio)
                time.sleep(stream.latency)
            take = Take(made.__getitem__, play)
            half = (lambda music: take.board(music, board.set)) if board else take.half
            print(f"Settling for {SETTLE_S:.0f} s, nothing to do yet...", flush=True)
            time.sleep(SETTLE_S)
            print("\n=== 1 of 2: no music ===", flush=True)
            half(music=False)
            input("\nHalfway. Play a song with singing, as loud as you'd normally have it, and press Enter. ")
            print("\n=== 2 of 2: over a song ===", flush=True)
            time.sleep(8)  # the board gets used to it
            print("  Song in the mic, left/right: %s / %s dB" % tuple(taps["mic"].level(3)))
            half(music=True)
        folder = OUT / datetime.now().strftime("%Y-%m-%d_%H%M%S")
        save(folder, taps, {n: t.stop() for n, t in taps.items()}, take.events)
        print(f"\nDone, thank you. Saved in {folder}\nThe sound settings are back as they were.")
    finally:
        for tap in taps.values():
            tap.stop()
        echo.stop()
        if board:
            board.restore()
        if muted:
            pactl("set-source-mute", source.device, "1")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped. Nothing was saved, and the sound settings are back as they were.")
