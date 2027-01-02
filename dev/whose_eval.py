"""How well does the ear tell Tudor from what the speakers play? Runs recorded takes, real or pretend,
through the ear's own loop (hearing.Ear._listen_on, whose.Whose), chunk by chunk.

    .venv/bin/python dev/whose_eval.py TAKE_DIR [TAKE_DIR ...] [--set need=5 --set excess_db=2]
    .venv/bin/python dev/whose_eval.py TAKE_DIR ... --fit     # tries other limits, see below
    .venv/bin/python dev/whose_eval.py TAKE_DIR --trace OUT.npz   # what the judge saw, chunk by chunk

TAKE_DIR: mic.wav, played.wav, events.json (the guided recorder's, or dev/whose_sim.py's). It plays,
records and changes nothing, and needs no Whisper. The takes are private: it prints times and counts,
never what was said.

Per round: the live call (from when his voice begins until `sure`, the ones missed, and the false ones)
and what each line was labelled at its end. In a real take nobody wrote down when his voice began, so
that's found by its loudness, and marked "~"; over a loud echo that fails, and it's better to look, and
hand them in with --voices: [{"at": the span's start, "voices": [[from, until], ...]}, ...], in seconds
from the mic's first sample, one file a take. A span with none is left out.

--fit: every setting of GRID on every round; then, for each round, the setting that does best on all the
OTHERS, tried on that one (so no round sets its own numbers). It changes no file: the numbers go into
whose.Limits by hand.
"""
import argparse
import itertools
import json
import os
import sys
import time
import types
import wave
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import hearing  # noqa: E402
import mic  # noqa: E402
from whose import CHUNK, LIMITS, RATE, Whose  # noqa: E402

GRID = {"need": (5, 6, 7), "excess_db": (1.0, 1.5, 2.5), "like_reference": (0.2, 0.3, 0.4),
        "pitch": (0.4, 0.5, 0.6), "ceiling": (0.5, 0.7, 0.9), "echo_like_reference": (0.25, 0.33, 0.4)}
AFTER_S = 1.0  # a call this long after his voice still counts as for it
# what a mistake costs, for --fit: a line of his thrown away is the worst
COST = {"lost": 10.0, "false": 3.0, "missed": 1.0, "through": 0.3, "seconds": 0.5}


def read(path) -> np.ndarray:
    with wave.open(str(path)) as f:
        if f.getframerate() != RATE:
            sys.exit(f"{path} isn't 16 kHz")
        return np.frombuffer(f.readframes(f.getnframes()), "<i2").reshape(-1, f.getnchannels()).astype(np.float32) / 32768


class Take:
    def __init__(self, folder: Path, voices: Path | None = None):
        self.mic, self.played = read(folder / "mic.wav"), read(folder / "played.wav")[:, 0]
        about = json.loads((folder / "events.json").read_text())
        self.mic_t0, self.played_t0, self.events = about["mic_t0"], about["played_t0"], about["events"]
        self.simulated = about.get("simulated", False)
        self.voices, self.turns = [], []  # the detectors' answers: the same whatever the limits
        self.found = True
        self.more = []  # (round, from, until): what else he said in a span
        for known in json.loads(voices.read_text()) if voices else []:
            e = min(self.spans("tudor"), key=lambda e: abs(e["at"] - self.mic_t0 - known["at"]))
            spans = [[self.mic_t0 + t for t in span] for span in known["voices"]]
            e["looked"] = True
            if spans:
                e["voice_at"], e["voice_until"] = spans[0]
                self.more += [(e["round"], *span) for span in spans[1:]]

    def spans(self, who) -> list[dict]:
        return [e for e in self.events if e["who"] == who]

    def find_voices(self) -> None:
        """When his voice began in each span, unless the take says."""
        level = 20 * np.log10(np.sqrt((self.mic[:len(self.voices) * CHUNK, -1].reshape(-1, CHUNK) ** 2).mean(1)) + 1e-6)
        voices = np.array([v or 0.0 for v in self.voices])
        for e in self.spans("tudor"):
            if "voice_at" in e or "looked" in e:
                continue
            a, b = (int((e[k] - self.mic_t0) * RATE / CHUNK) for k in ("at", "until"))
            before = level[max(0, a - 47):a]
            over = level[a:b] > (np.percentile(before, 90) if len(before) else -60) + 3
            his = np.flatnonzero(np.convolve(over & (voices[a:b] >= 0.5), np.ones(5), "full")[:b - a] >= 3)
            self.found = False
            if len(his):
                e["voice_at"] = self.mic_t0 + (a + his[0] - 2) * CHUNK / RATE
                e["voice_until"] = self.mic_t0 + (a + his[-1]) * CHUNK / RATE


class EarOnTake(hearing.Ear):
    """The ear with its mic a file, its clock the file's, and Whisper left out."""

    def __init__(self, take: Take, limits, trace=None):
        self.take, self.now, self.at, self.trace = take, take.mic_t0, 0, trace
        self.whose = Whose(limits)
        self.on_speech_start = self.on_speech_discarded = self.utterance_cap = None
        self.open_while = lambda: True
        self.on_over_him = lambda utterance: self.calls.append(self.now)
        self.running, self._deaf_until, self._utterance = True, 0.0, 0
        self._starts, self._labels, self._ends, self.queue = {}, {}, {}, None
        self.calls, self.sure_at, self.lines, self.spent = [], [], [], 0.0
        self._was_sure, self._ref_at = False, 0
        self._first = not take.voices  # else the detectors' answers are known
        self._turn = 0
        if self._first:
            from silero_vad import load_silero_vad
            self._vad, self._smart = load_silero_vad(onnx=True), hearing.SmartTurnDetector()
        self.vad, self.turn_detector, self.stdout = self._voice, self, self
        self._appy = [(e["at"], e["until"] + 0.5) for e in take.spans("appy")]

    # the detectors
    def _voice(self, audio, rate):
        if self._first:
            self.take.voices.append(self._vad(audio, rate).item())
        answer = self.take.voices[self.at - 1]
        return types.SimpleNamespace(item=lambda: answer)

    def is_complete(self, audio):
        if self._first:
            self.take.turns.append(self._smart.is_complete(audio)[0])
        self._turn += 1
        return self.take.turns[self._turn - 1], 0.0

    # parec
    def read(self, size):
        self._look()
        part = self.take.mic[self.at * CHUNK:(self.at + 1) * CHUNK]
        if len(part) < CHUNK:
            return b""
        self.at += 1
        self.now = self.take.mic_t0 + self.at * CHUNK / RATE
        while self.take.played_t0 + (self._ref_at + 1) * CHUNK / RATE <= self.now:
            piece = self.take.played[self._ref_at * CHUNK:(self._ref_at + 1) * CHUNK]
            self._ref_at += 1
            if len(piece) == CHUNK:
                self.whose.played(piece, self.take.played_t0 + self._ref_at * CHUNK / RATE)
        self.left_open = self.stayed_open = any(a <= self.now <= b for a, b in self._appy)
        return part.tobytes()

    def terminate(self):
        pass

    def wait(self, timeout=None):
        return 0

    # what it did
    def _ask_whose(self, what, *args):
        began = time.perf_counter()
        answer = getattr(self.whose, what)(*args)  # an error isn't hidden here
        self.spent += time.perf_counter() - began
        return answer

    def _look(self):
        if self.whose.sure and not self._was_sure:
            self.sure_at.append(self.now)
        self._was_sure = self.whose.sure
        if self.trace is not None:
            self.trace.append((self.now, *self.whose.seen, self.whose.sure, self.speaking))

    def _label_line(self):
        super()._label_line()
        self.lines.append((self._starts[self._utterance], self.now, self._labels[self._utterance]))

    def _transcribe(self, audio, utterance):
        pass


def run(take: Take, limits, trace=None) -> EarOnTake:
    ear = EarOnTake(take, limits, trace)
    fake = types.SimpleNamespace(Popen=lambda *a, **k: ear, run=lambda *a, **k: None, PIPE=None, DEVNULL=None,
                                 TimeoutExpired=TimeoutError)
    clock = types.SimpleNamespace(monotonic=lambda: ear.now, sleep=lambda s: None)
    was = hearing.subprocess, hearing.time, os.environ.get("MIC_CHANNEL")
    hearing.subprocess, hearing.time, os.environ["MIC_CHANNEL"] = fake, clock, ""
    out, sys.stdout = sys.stdout, open(os.devnull, "w")
    try:
        ear._listen_on(mic.Mic("a take", "respeaker" if take.mic.shape[1] > 1 else "fixed"))
    finally:
        sys.stdout.close()
        sys.stdout = out
        hearing.subprocess, hearing.time = was[:2]
        os.environ.pop("MIC_CHANNEL") if was[2] is None else os.environ.update(MIC_CHANNEL=was[2])
    if not take.simulated or any("voice_at" not in e for e in take.spans("tudor")):
        take.find_voices()
    return ear


def tally(take: Take, ear: EarOnTake) -> dict[str, dict]:
    """Per round: how long each call took, those missed, the false ones by what was on, the lines."""
    rounds = defaultdict(lambda: {"took": [], "missed": 0, "unfound": 0, "false": Counter(), "seconds": Counter(),
                                  "lines": Counter()})
    talk = take.more + [(e["round"], e.get("voice_at", e["at"]), e.get("voice_until", e["until"]))
                        for e in take.spans("tudor")]  # not found: anywhere in it
    for e in take.events:
        here = rounds[e["round"]]
        if e["who"] != "tudor":
            here["seconds"][e["who"]] += e["until"] - e["at"]
        elif "voice_at" not in e:
            here["unfound"] += 1
        else:
            when = [t for t in ear.sure_at if e["voice_at"] <= t <= e["voice_until"] + AFTER_S]
            if when:
                here["took"].append(when[0] - e["voice_at"])
            else:
                here["missed"] += 1

    def on(a, b, after):
        """(round, who) of a moment: Tudor (or up to `after` s later), else a noise, else Appy, else
        nobody's (a song)."""
        for round_, began, ended in talk:
            if a <= ended + after and b >= began:
                return round_, "tudor"
        near = [e for e in take.events if e["who"] != "tudor" and a <= e["until"] + 0.7 and b >= e["at"]]
        for who in ("noise", "appy", "nobody"):
            for e in near:
                if e["who"] == who:
                    return e["round"], who
        before = [e for e in take.events if e["at"] <= a] or take.events
        return max(before, key=lambda e: e["at"])["round"], "nobody"
    for t in ear.sure_at:
        round_, who = on(t, t, AFTER_S)
        if who != "tudor":
            rounds[round_]["false"][who] += 1
    for began, ended, label in ear.lines:
        round_, who = on(began - 0.1, ended - 0.2, 0.0)
        rounds[round_]["lines"][who, label] += 1
    return dict(rounds)


def cost(tallies) -> float:
    total = 0.0
    for t in tallies:
        total += COST["missed"] * t["missed"] + COST["false"] * sum(t["false"].values()) + COST["seconds"] * sum(t["took"])
        for (who, label), n in t["lines"].items():
            if label in ("appy", "speakers", "appy?"):
                total += COST["lost"] * n * (who == "tudor")
            else:
                total += COST["through"] * n * (who in ("appy", "nobody"))
    return total


def show(rounds: dict[str, dict], found: bool) -> None:
    about = "" if found else "~"
    print(f"\n{'round':36}{'calls':>7}{'missed':>7}{'median':>8}{'slowest':>8}   false calls (per minute of it)")
    everything = {"took": [], "missed": 0, "false": Counter(), "seconds": Counter()}
    for name, t in [*rounds.items(), ("ALL", everything)]:
        if name != "ALL":
            everything["took"] += t["took"]
            everything["missed"] += t["missed"]
            everything["false"] += t["false"]
            everything["seconds"] += t["seconds"]
        took = [f"{about}{np.median(t['took']):.2f} s", f"{about}{max(t['took']):.2f} s"] if t["took"] else ["", ""]
        false = ", ".join(f"{who} {t['false'][who]} ({t['false'][who] / s * 60:.1f})" for who, s in t["seconds"].items() if s)
        more = f"   [{t['unfound']} voice(s) not found]" if t.get("unfound") else ""
        print(f"{name[:35]:36}{len(t['took']) or '':>7}{t['missed'] or '':>7}{took[0]:>8}{took[1]:>8}   {false}{more}")
    print(f"\n{'the lines, at their end':36}{'was':9}{'tudor':>7}{'appy':>7}{'speakers':>9}{'appy?':>7}{'unknown':>8}")
    total = Counter()
    for name, t in [*rounds.items(), ("ALL", {"lines": total})]:
        if name != "ALL":
            total += t["lines"]
        for who in ("tudor", "appy", "nobody", "noise"):
            n = {label: t["lines"][who, label] for label in ("tudor", "appy", "speakers", "appy?", None)}
            if any(n.values()):
                wrong = "   <- LOST" if who == "tudor" and n["appy"] + n["speakers"] + n["appy?"] else ""
                print(f"{name[:35]:36}{who:9}{n['tudor'] or '':>7}{n['appy'] or '':>7}{n['speakers'] or '':>9}{n['appy?'] or '':>7}{n[None] or '':>8}{wrong}")


def why(take, ear, trace) -> None:
    """The judge's three questions while he talked: in how many of the chunks was each a yes?"""
    print(f"\n{'his line at':>12}{'long':>6}{'call':>7}{'a line':>8}{'known':>7}{'voice':>7}{'excess':>8}{'not echo':>10}{'pitch':>7}")
    now, known, voice, excess, match, pitch, _, _, speaking = trace.T
    limits = ear.whose.limits
    for e in take.spans("tudor"):
        if "voice_at" not in e:
            continue
        a, b = e["voice_at"], e["voice_until"]
        k = (now >= a) & (now <= b + 0.1)
        called = [t - a for t in ear.sure_at if a <= t <= b + AFTER_S]
        parts = (speaking, known, voice >= limits.voice, excess >= limits.excess_db, match < limits.like_reference,
                 pitch >= limits.pitch)
        print(f"{a - take.mic_t0:>12.1f}{b - a:>6.1f}{f'{called[0]:.2f}' if called else '-':>7}"
              + "".join(f"{part[k].mean():>{w}.0%}" for part, w in zip(parts, (8, 7, 7, 8, 10, 7))))
    his = [e for e in take.spans("tudor") if "voice_at" in e]
    others = [t for t in ear.sure_at if not any(e["voice_at"] <= t <= e["voice_until"] + AFTER_S for e in his)]
    print("other calls at:", ", ".join(f"{t - take.mic_t0:.1f}" for t in others) or "none")


def _score(job):
    takes, setting = job
    return [tally(take, run(take, replace(LIMITS, **setting))) for take in takes]


def fit(takes: list[Take]) -> None:
    settings = [dict(zip(GRID, values)) for values in itertools.product(*GRID.values())]
    print(f"\nTrying {len(settings)} settings...", flush=True)
    with ProcessPoolExecutor(max(1, (os.cpu_count() or 2) - 4)) as pool:
        tallies = list(pool.map(_score, [(takes, s) for s in settings], chunksize=4))
    rounds = [(i, name) for i, t in enumerate(tallies[0]) for name in t]
    costs = np.array([[cost([t[i][name]]) if name in t[i] else 0.0 for i, name in rounds] for t in tallies])
    now = next((i for i, s in enumerate(settings) if all(getattr(LIMITS, k) == v for k, v in s.items())), None)
    print(f"{'left out':36}{'its cost now':>13}{'with the others best':>22}   which")
    total = 0.0
    for r, (i, name) in enumerate(rounds):
        best = int(np.delete(costs, r, 1).sum(1).argmin())
        total += costs[best, r]
        print(f"{name[:35]:36}{costs[now, r] if now is not None else float('nan'):>13.2f}{costs[best, r]:>22.2f}   "
              + ", ".join(f"{k}={v}" for k, v in settings[best].items()))
    print(f"{'ALL':36}{costs[now].sum() if now is not None else float('nan'):>13.2f}{total:>22.2f}")
    best = int(costs.sum(1).argmin())
    print(f"\nBest on all of them together ({costs[best].sum():.2f}; it has seen every round, so too good): "
          + ", ".join(f"{k}={v}" for k, v in settings[best].items()))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("takes", type=Path, nargs="+")
    ap.add_argument("--set", action="append", default=[], metavar="LIMIT=VALUE", help="another number of whose.Limits")
    ap.add_argument("--voices", type=Path, action="append", default=[], help="when he talked, one file a take")
    ap.add_argument("--fit", action="store_true")
    ap.add_argument("--trace", type=Path)
    ap.add_argument("--why", action="store_true", help="each of his lines in the last take: what held it up")
    args = ap.parse_args()
    changed = {k: type(getattr(LIMITS, k))(float(v)) for k, v in (s.split("=") for s in args.set)}
    takes, all_rounds = [], {}
    for i, folder in enumerate(args.takes):
        take, trace = Take(folder, args.voices[i] if i < len(args.voices) else None), [] if args.trace or args.why else None
        ear = run(take, replace(LIMITS, **changed), trace)
        takes.append(take)
        print(f"{'PRETEND' if take.simulated else 'Real'} take, {len(take.mic) / RATE / 60:.1f} min: "
              f"{ear.spent / max(1, ear.at) * 1000:.2f} ms a chunk, the mic {ear.whose.lag_ms:.0f} ms behind"
              f" (match {ear.whose.match_at_lag:.2f}), {len(ear.calls)} calls to on_over_him")
        for name, t in tally(take, ear).items():
            all_rounds[f"{len(takes)}: {name}" if len(args.takes) > 1 else name] = t
        if args.trace:
            np.savez(args.trace, seen=np.array(trace, float))
    show(all_rounds, all(t.found for t in takes))
    if args.why:
        why(takes[-1], ear, np.array(trace, float))
    if args.fit:
        fit(takes)


if __name__ == "__main__":
    main()
