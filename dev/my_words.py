"""Which recogniser gets Tudor's own words right? He reads out lines that were misheard live, and each
recogniser in asr.py is tried on the same recording.

    .venv/bin/python dev/my_words.py                # with Appy closed, about 3 minutes
    .venv/bin/python dev/my_words.py --again DIR    # no reading: try them on an earlier recording

It SAVES the recording, for this user only and never in the repo, in
~/.local/share/appy/datasets/my-words/. It changes no sound settings and plays nothing.
"""
import argparse
import contextlib
import io
import json
import os
import re
import sys
import time
import wave
from datetime import datetime
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "dev")]
os.chdir(ROOT)
RATE = 16000
OUT = Path.home() / ".local/share/appy/datasets/my-words"
FIRST_S, PER_WORD_S = 2.2, 0.38  # how long a line has: to begin it, and for each word

# 31 Dec, live: what he most likely said where the transcript read "disc", "At a journal entry",
# "I had a task", "Shake his", "Have you play", "Shot Dummy Off", "Happy to turn the project off"
LINES = """Appy, open the desk.
I meant the desk.
Close the desk, please.
What's on my desk?
Add a task to Shaky.
Add a task that I need to investigate that.
Add a journal entry that I found a loose connection in the ground.
Add another journal entry.
Add a note to Fifi.
Open Shaky.
Open Shaky's file.
Start a new project called Shaky.
What's left to do on Shaky?
Close the project.
Appy, turn the project off.
Appy, play something from the eighties.
Appy, play some Plini.
Skip this song.
Turn the volume down.
Shut Dummy off.
Turn Dummy on.
Dummy, stop!
Tell Dummy he's a good one.
Fifi, can you hear me?
Fifi, go back to the dock.
Turn the lamp off.
Turn the lamp on.
Turn the LEDs off.
Turn the USB ports off.
Hold up, what was that?
It's a six DOF robot arm that holds a camera.
The budget is a hundred euros.
How long until the print is done?
Ask Claude Code how it's going.
Never mind.
Good night, Appy.""".splitlines()


def words(text: str) -> list[str]:
    text = text.lower().replace("\u2019", "'")
    for a, b in (("eighties", "80s"), ("a hundred", "100"), ("100 euros", "100 euro"), ("goodnight", "good night"),
                 ("d.o.f", "dof"), ("6", "six")):
        text = text.replace(a, b)
    return re.findall(r"[a-z0-9']+", text)


def wrong(said: str, heard: str) -> int:
    """How many words are wrong, missing or too many."""
    a, b = words(said), words(heard)
    row = list(range(len(b) + 1))
    for i, word in enumerate(a, 1):
        before, row[0] = row[0], i
        for j, other in enumerate(b, 1):
            before, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, before + (word != other))
    return row[-1]


def record() -> Path:
    import mic
    from over_him import Tap, appy_runs
    if appy_runs():
        sys.exit("Appy is running: quit him first.")
    source = mic.pick(mic.list_sources(), None)
    if source.kind != "respeaker":
        sys.exit("The ReSpeaker isn't plugged in.")
    print(f"This records you for about 3 minutes and SAVES it on this laptop only:\n  {OUT}\n"
          "Sit where you usually do, and say each line as you'd say it to Appy. Ctrl+C: nothing is saved.")
    input("Press Enter to begin. ")
    tap = Tap(source.device, 2)
    spans = []
    try:
        time.sleep(1)
        for n, line in enumerate(LINES, 1):
            print(f"\n  {n:2}/{len(LINES)}   {line}", flush=True)
            began = time.monotonic()
            time.sleep(FIRST_S + PER_WORD_S * len(line.split()))
            spans.append({"text": line, "from": began - tap.t0, "until": time.monotonic() - tap.t0})
    finally:
        raw = tap.stop()
    folder = OUT / datetime.now().strftime("%Y-%m-%d_%H%M%S")
    folder.mkdir(parents=True, mode=0o700)
    with wave.open(str(folder / "mic.wav"), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(raw)
    (folder / "lines.json").write_text(json.dumps(spans, indent=1))
    for f in folder.iterdir():
        f.chmod(0o600)
    print(f"\nThank you. Saved in {folder}")
    return folder


def compare(folder: Path) -> None:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    import torch

    import asr
    import hearing
    with wave.open(str(folder / "mic.wav")) as w:
        audio = np.frombuffer(w.readframes(w.getnframes()), "<i2").reshape(-1, 2)[:, hearing.mic_channel()]
    audio = audio.astype(np.float32) / 32768
    spans = json.loads((folder / "lines.json").read_text())
    heard = {}
    for name in ("whisper", "cohere"):
        os.environ["APPY_ASR"] = name
        ear = hearing.Ear.__new__(hearing.Ear)
        ear.hotwords, ear._asr_failed, ear.asr = None, 0, asr.load()
        ear.set_projects(["Shaky"])  # as Appy does with his desk's
        if name == "cohere" and not isinstance(ear.asr, asr.Cohere):
            sys.exit("Cohere couldn't be loaded, so there's nothing to compare.")
        heard[name], took = [], []
        for span in spans:
            clip = audio[int(span["from"] * RATE):int(span["until"] * RATE)].copy()
            t0 = time.monotonic()
            with contextlib.redirect_stdout(io.StringIO()):
                heard[name].append(str(ear._recognize(clip) or ""))
            took.append(time.monotonic() - t0)
        bad = [wrong(s["text"], h) for s, h in zip(spans, heard[name])]
        total = sum(len(words(s["text"])) for s in spans)
        print(f"{name:8} {bad.count(0)} of {len(spans)} lines right, {100 * sum(bad) / total:.1f} % of the words "
              f"wrong, {1000 * np.median(took):.0f} ms a line")
        ear = None
        torch.cuda.empty_cache()
    print("\nThe lines one of them got wrong:")
    for i, span in enumerate(spans):
        if any(wrong(span["text"], heard[name][i]) for name in heard):
            print(f"\n  {span['text']}")
            for name in heard:
                mark = "x" if wrong(span["text"], heard[name][i]) else " "
                print(f"    {mark} {name:8} {heard[name][i]}")
    (folder / "heard.json").write_text(json.dumps(heard, indent=1))
    (folder / "heard.json").chmod(0o600)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--again", type=Path, metavar="DIR", help="try them on this earlier recording")
    folder = ap.parse_args().again or record()
    compare(folder)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped.")
