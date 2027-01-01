"""Makes pretend takes for dev/whose_eval.py, to try what the real ones lack.

    ONNX_PROVIDER=CPUExecutionProvider .venv/bin/python dev/whose_sim.py OUT_DIR [--seed 1]

A room, the ReSpeaker's canceller and its suppression, imitated from the levels measured with a song on
(docs/hearing-workaround.md). It plays and records nothing. **What does well here only works; whether it
works on the real board, only a real take can say.** Unlike here, the real right channel starts each of
Appy's lines loud (-18 dB) and is down in the room's noise 2 s later, and the real left one is nearly
silent for him. The voices are Kokoro's, the song is made here.

OUT_DIR gets mic.wav, played.wav and events.json, as the guided recorder writes them, plus in the
"tudor" events `voice_at`/`voice_until`: when the voice really was there.
"""
import argparse
import json
import os
import sys
import wave
from pathlib import Path

import numpy as np

os.environ.setdefault("ONNX_PROVIDER", "CPUExecutionProvider")
REPO = Path(__file__).resolve().parent.parent
RATE = 16000
WIN, HOP = 512, 128
BANDS = 32
APPY, TUDOR, SINGER = "am_puck", "am_michael", "af_bella"

APPY_LINES = [
    "It's four degrees outside, and it stays cloudy until the evening, so take a coat with you.",
    "The print is at sixty percent, with about forty minutes to go, and the bed is at temperature.",
    "I moved the second task to tomorrow. There are three left on the list, and one of them is late.",
    "That one is from their second album. Do you want me to play the rest of it, or something calmer?",
    "What's that one for? I don't think it was in the project notes the last time I looked at them.",
    "Good question. The short answer is that the motor needs more current than this driver can give it.",
]
TUDOR_LINES = ["Stop.", "Wait, wait.", "No, the other one.", "What about the day after?",
               "Can you turn that down a bit?", "That's not what I asked you.", "Okay, skip this song.",
               "How long until it's done?", "Dummy, stop!", "Hold on, say that again."]
SONG_LINES = ["Walking home in the silver rain, calling out your name again",
              "Hold me now and never let me go, all the lights are burning low",
              "We were young and the night was long, dancing to the same old song"]


def db(x) -> float:
    return 20 * np.log10(np.sqrt(np.mean(np.square(x))) + 1e-9)


def to_db(x, level):
    """`x` with its sounding parts (not the pauses) at `level` dB."""
    loud = x[np.abs(x) > 0.05 * np.abs(x).max()]
    return x * 10 ** ((level - db(loud)) / 20)


def resample(x, ratio):
    return np.interp(np.arange(0, len(x) - 1, ratio), np.arange(len(x)), x)


def convolve(x, h):
    n = 1 << int(np.ceil(np.log2(len(x) + len(h))))
    return np.fft.irfft(np.fft.rfft(x, n) * np.fft.rfft(h, n), n)[:len(x)]


def stft(x):
    x = np.pad(x, (WIN, WIN))
    n = (len(x) - WIN) // HOP + 1
    frames = np.lib.stride_tricks.sliding_window_view(x, WIN)[::HOP][:n]
    return np.fft.rfft(frames * np.hanning(WIN), axis=1)


def istft(X, length):
    w = np.hanning(WIN)
    frames = np.fft.irfft(X, WIN, axis=1) * w
    out, norm = np.zeros(WIN + HOP * len(X)), np.zeros(WIN + HOP * len(X))
    for i, frame in enumerate(frames):
        out[i * HOP:i * HOP + WIN] += frame
        norm[i * HOP:i * HOP + WIN] += w * w
    return (out / np.maximum(norm, 1e-3))[WIN:WIN + length]


_edges = np.unique(np.concatenate([[0], np.round(np.geomspace(2, WIN // 2 + 1, BANDS)).astype(int)]))


def in_bands(power):
    return np.stack([power[:, a:b].mean(1) for a, b in zip(_edges, _edges[1:])], 1)


def to_bins(bands):
    return np.repeat(bands, np.diff(_edges), axis=1)


def wander(rng, n, size, spread, seconds):
    """n slow random walks of `size` steps, `spread` dB wide, changing over about `seconds`."""
    knots = max(2, int(size * HOP / RATE / seconds) + 2)
    points = rng.normal(0, spread, (knots, n))
    at = np.linspace(0, knots - 1, size)
    return np.stack([np.interp(at, np.arange(knots), points[:, i]) for i in range(n)], 1)


class Voices:
    def __init__(self, cache: Path):
        self.cache, self.kokoro = cache, None

    def say(self, text, voice, speed=1.08):
        name = self.cache / ("%s-%.2f-%s.npy" % (voice, speed, "".join(c for c in text if c.isalnum())[:60]))
        if not name.exists():
            if self.kokoro is None:
                from kokoro_onnx import Kokoro
                self.kokoro = Kokoro(str(REPO / "kokoro-v1.0.onnx"), str(REPO / "voices-v1.0.bin"))
            audio, rate = self.kokoro.create(text, voice=voice, speed=speed, lang="en-us")
            self.cache.mkdir(parents=True, exist_ok=True)
            np.save(name, resample(audio, rate / RATE))
        audio = np.load(name)
        there = np.flatnonzero(np.abs(audio) > 0.02 * np.abs(audio).max())
        return audio[there[0]:there[-1]]


def song(seconds, rng, voices):
    """Chords, a bass, drums and a singer (a voice, slowed and doubled an octave up)."""
    n = int(seconds * RATE)
    t = np.arange(n) / RATE
    beat = 60 / rng.uniform(80, 130)
    root = 110 * 2 ** (rng.integers(0, 8) / 12)
    out = np.zeros(n)
    chords = [[0, 4, 7], [9, 12, 16], [5, 9, 12], [7, 11, 14]]
    bar = int(4 * beat * RATE)
    for i, start in enumerate(range(0, n, bar)):
        part = t[start:start + bar]
        for note in chords[i % 4]:
            f = root * 2 * 2 ** (note / 12)
            for h in range(1, 9):
                out[start:start + bar] += np.sin(2 * np.pi * f * h * part + h) / h ** 1.3 * 0.12
        f = root / 2 * 2 ** (chords[i % 4][0] / 12)
        for h in range(1, 6):
            out[start:start + bar] += np.sin(2 * np.pi * f * h * part) / h * 0.25
    for i, start in enumerate(range(0, n, int(beat * RATE / 2))):
        long = min(int(0.12 * RATE), n - start)
        decay = np.exp(-np.arange(long) / RATE / 0.03)
        hit = np.diff(rng.normal(0, 1, long + 1)) * 0.15 if i % 2 else (
            np.sin(2 * np.pi * 60 * np.arange(long) / RATE) * 0.9 + rng.normal(0, 0.25, long) * (i % 4 == 2))
        out[start:start + long] += hit * decay
    at = int(rng.uniform(1, 3) * RATE)
    while at < n:
        line = voices.say(SONG_LINES[rng.integers(len(SONG_LINES))], SINGER, 0.8)
        line = to_db(resample(line, rng.uniform(0.85, 1.05)), -13)[:n - at]
        out[at:at + len(line)] += line
        at += len(line) + int(rng.uniform(1, 4) * RATE)
    return out


def noise(kind, rng):
    if kind == "knock":
        n = int(0.15 * RATE)
        t = np.arange(n) / RATE
        return (np.sin(2 * np.pi * rng.uniform(90, 250) * t) + rng.normal(0, 0.3, n)) * np.exp(-t / 0.025)
    if kind == "key":
        n = int(0.03 * RATE)
        return np.diff(rng.normal(0, 1, n + 1)) * np.exp(-np.arange(n) / RATE / 0.006)
    n = int(rng.uniform(0.25, 0.4) * RATE)  # a cough: a burst through a throat
    t = np.arange(n) / RATE
    X = np.fft.rfft(rng.normal(0, 1, n))
    f = np.fft.rfftfreq(n, 1 / RATE)
    throat = sum(np.exp(-((f - c) / w) ** 2) for c, w in ((500, 250), (1400, 400), (2600, 600))) + 0.05
    return np.fft.irfft(X * throat, n) * np.minimum(t / 0.01, 1) * np.exp(-t / 0.12)


class Take:
    """The tracks of one take as they're made: what plays, who talks in the room, what's asked."""

    def __init__(self, seed, voices):
        self.rng, self.voices = np.random.default_rng(seed), voices
        self.played, self.room, self.leaks, self.events = [], [], [], []
        self.knob = []  # the speakers' own volume, which the reference doesn't show
        self.at = 0.0

    def round(self, name, seconds, music=None, appy=False, tudor=False, noises=(), leak=0.0, knob=0.0,
              tudor_db=-24.0):
        """`music`: its level in what's played, dB. `leak`: how often the canceller loses one of
        Appy's lines, 0 to 1. `knob`: the speakers turned up by hand, dB."""
        rng, n = self.rng, int(seconds * RATE)
        his, songs, room, lost = np.zeros(n), np.zeros(n), np.zeros(n), np.zeros(n)
        if music is not None:
            songs = to_db(song(seconds, rng, self.voices), music)
        spans = []
        if appy:
            t = 1.0
            while True:
                line = to_db(self.voices.say(APPY_LINES[rng.integers(len(APPY_LINES))], APPY), -19)
                a, b = int(t * RATE), int(t * RATE) + len(line)
                if b > n - RATE // 2:
                    break
                his[a:b] = line
                spans.append((t, b / RATE))
                self.add(t, b / RATE, "appy", name, music, "line")
                if rng.random() < leak:
                    lost[a:min(b, a + int(rng.uniform(1.5, 3.0) * RATE))] = 1
                t = b / RATE + rng.uniform(1.0, 2.5)
            if music is not None:  # ducked to a quarter while he talks
                duck = np.ones(n)
                for a, b in spans:
                    duck[int(a * RATE):int(b * RATE)] = 0.25
                songs *= convolve(duck, np.ones(1600) / 1600)
        if tudor:
            asked = [a + rng.uniform(0.3, 1.2) for a, _ in spans] if appy else list(
                np.arange(2.0, seconds - 5, 5.0))
            for t in asked:
                line = to_db(self.voices.say(TUDOR_LINES[rng.integers(len(TUDOR_LINES))], TUDOR),
                             tudor_db + rng.uniform(-3, 3))
                began = t + rng.uniform(0.3, 0.9)
                a = int(began * RATE)
                if a + len(line) > n:
                    continue
                room[a:a + len(line)] += line
                self.add(t, a / RATE + len(line) / RATE + 0.5, "tudor", name, music, "line",
                         voice_at=self.at + began, voice_until=self.at + began + len(line) / RATE)
        for kind in noises:
            for t in np.arange(1.5, seconds - 1.5, 2.5):
                for k in range(rng.integers(4, 12) if kind == "key" else rng.integers(1, 4)):
                    sound = to_db(noise(kind, rng), rng.uniform(-32, -20))
                    a = int((t + k * rng.uniform(0.12, 0.3)) * RATE)
                    sound = sound[:max(0, n - a)]
                    room[a:a + len(sound)] += sound
                self.add(t, t + 2, "noise", name, music, kind)
        if not appy and not tudor and not noises:
            self.add(0.0, seconds, "nobody", name, music, "")
        self.played.append(his + songs)
        self.room.append(room)
        self.leaks.append(lost)
        self.knob.append(np.full(n, 10 ** (knob / 20)))
        self.at += seconds

    def add(self, at, until, who, name, music, text, **more):
        self.events.append({"at": self.at + at, "until": self.at + until, "who": who, "text": text,
                            "round": name, "music": music is not None, **more})

    def tail(self, seconds, first):
        """A room's echo: the direct sound after `first` s, then a decaying hiss."""
        rng, n = self.rng, int(seconds * RATE)
        h = rng.normal(0, 1, n) * 10 ** (-3 * np.arange(n) / RATE / seconds) * 0.12
        h[0] = 1.0
        return np.concatenate([np.zeros(int(first * RATE)), h])

    def record(self):
        """What the board makes of it: (left, right), one long recording each."""
        rng = self.rng
        played, room = np.concatenate(self.played), np.concatenate(self.room)
        n = len(played)
        lost = np.concatenate(self.leaks)
        echo = convolve(played * np.concatenate(self.knob), self.tail(0.3, 0.045))
        echo += 0.1 * np.abs(echo) * echo / 0.1  # small speakers aren't quite linear
        voice = convolve(room, self.tail(0.25, 0.004))
        E = stft(echo)
        lost = np.interp(np.arange(len(E)) * HOP - WIN / 2, np.arange(n), lost)[:, None]
        bands = in_bands(np.abs(E) ** 2).shape[1]
        # what the canceller takes out: most of it, by an amount that changes, little while it's lost
        out = -10 + wander(rng, bands, len(E), 2.5, 2.0)
        out = out * (1 - lost) + (-2) * lost
        turn = np.exp(1j * rng.uniform(0, 2 * np.pi, E.shape[1]))
        channels = []
        for strength, floor, duck, level in ((9.0, -20.0, -14.0, -1.0), (1.6, -13.0, 0.0, 0.0)):
            hiss = rng.normal(0, 10 ** (-66 / 20), n)
            clean = stft(voice + hiss)
            left_over = E * turn * to_bins(10 ** (out / 20))
            Y = clean + left_over
            guess = in_bands(np.abs(left_over) ** 2) * 10 ** ((wander(rng, bands, len(E), 3.0, 0.7) - 14 * lost) / 10)
            power = in_bands(np.abs(Y) ** 2)
            for i in range(1, len(power)):  # what it goes by is a little behind
                power[i] = 0.6 * power[i - 1] + 0.4 * power[i]
                guess[i] = np.maximum(guess[i], 0.8 * guess[i - 1])
            gain = np.clip(1 - strength * guess / (power + 1e-12), 10 ** (floor / 10), 1) ** 0.5
            busy = np.clip(guess.sum(1, keepdims=True) / (power.sum(1, keepdims=True) + 1e-9), 0, 1)
            channels.append(istft(Y * to_bins(gain) * 10 ** ((level + duck * busy ** 0.3) / 20), n))
        return channels[0], channels[1], played


def make(seed, out: Path, voices: Voices, drift_ppm=60.0) -> Path:
    take = Take(seed, voices)
    take.round("settling: a song", 12, music=-18)
    take.round("nobody, nothing on", 8)
    take.round("tudor, nothing on", 30, tudor=True)
    take.round("appy alone", 60, appy=True)
    take.round("appy alone, cancelling lost", 40, appy=True, leak=1.0)
    take.round("tudor over appy", 90, appy=True, tudor=True)
    take.round("tudor over appy, cancelling lost", 60, appy=True, tudor=True, leak=0.6)
    take.round("a song", 60, music=-18)
    take.round("another song, louder", 60, music=-11)
    take.round("tudor over a song", 50, music=-18, tudor=True)
    take.round("tudor over a louder song", 50, music=-11, tudor=True)
    take.round("appy over a song", 50, music=-16, appy=True, leak=0.3)
    take.round("tudor over appy over a song", 80, music=-16, appy=True, tudor=True, leak=0.2)
    take.round("the knob turned up, a song", 40, music=-18, knob=6)
    take.round("the knob turned up, appy", 40, appy=True, knob=6)
    take.round("noises, nothing on", 25, noises=("knock", "key", "cough"))
    take.round("noises over appy", 50, appy=True, noises=("knock", "key", "cough"))
    take.round("noises over a song", 40, music=-18, noises=("knock", "key", "cough"))
    take.round("a quieter tudor over appy", 60, appy=True, tudor=True, tudor_db=-29)
    left, right, played = take.record()
    played = resample(played, 1 + drift_ppm / 1e6)  # the two recordings' clocks aren't the same
    mic_t0, late = 1000.0, take.rng.uniform(-0.05, 0.05)
    skip = int(max(late, 0) * RATE)  # one recording started a moment after the other
    lead = np.zeros(int(max(-late, 0) * RATE))
    out.mkdir(parents=True, exist_ok=True)
    write(out / "mic.wav", np.stack([left, right], 1))
    write(out / "played.wav", np.concatenate([lead, played])[skip:, None])
    for e in take.events:
        for key in ("at", "until", "voice_at", "voice_until"):
            if key in e:
                e[key] += mic_t0
    (out / "events.json").write_text(json.dumps(
        {"rate": RATE, "mic_t0": mic_t0, "played_t0": mic_t0 + late, "simulated": True, "events": take.events}, indent=1))
    return out


def write(path, audio):
    with wave.open(str(path), "wb") as f:
        f.setnchannels(audio.shape[1])
        f.setsampwidth(2)
        f.setframerate(RATE)
        f.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--tudor", default=TUDOR, help="the Kokoro voice that plays Tudor")
    args = ap.parse_args()
    if args.out.exists() and any(args.out.iterdir()) and not (args.out / "events.json").exists():
        sys.exit(f"{args.out} has something else in it.")
    globals()["TUDOR"] = args.tudor
    make(args.seed, args.out, Voices(args.out.parent / "voices"))
    print(f"A pretend take in {args.out}")


if __name__ == "__main__":
    main()
