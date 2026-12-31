"""An hour of the mic's clock and the speakers' running apart, for whose.py, in about ten minutes a clock: no
sound is played, the pretend take of dev/whose_sim.py is given to it again and again.

    ONNX_PROVIDER=CPUExecutionProvider .venv/bin/python dev/rig/drift.py CACHE_DIR [--ppm 200] [--hours 1]

It compares the first ten minutes with the last ten: how many of the owner's lines it was sure of,
how often it was sure without one, and how far behind it takes the mic to be. CACHE_DIR keeps the voices.
"""
import argparse
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path[0:0] = [str(ROOT), str(ROOT / "dev")]
import whose_sim  # noqa: E402
from whose import CHUNK, RATE, Whose  # noqa: E402


def run(left, right, played, events, ppm: float, hours: float, seed: int = 3) -> bool:
    rng, judge = np.random.default_rng(seed), Whose()
    n = len(right) // CHUNK * CHUNK
    slow = 1 + ppm / 1e6  # the reference's clock: this much more of its samples in a second
    loops = int(hours * 3600 * RATE / n) + 1
    theirs = [(int((e["voice_at"]) * RATE), int(e["voice_until"] * RATE)) for e in events if e["who"] == "tudor"]
    loud = np.array([np.abs(right[i:i + CHUNK]).mean() > 0.004 for i in range(0, n, CHUNK)])
    out, began, given = [], time.monotonic(), 0
    total = loops * n
    for start in range(0, total, CHUNK):
        now, at = (start + CHUNK) / RATE, start % n
        # what's been played by now, by a clock of its own; each piece comes in up to 20 ms late
        while (given + CHUNK) / (RATE * slow) <= now:
            where = (given + np.arange(CHUNK)) / slow
            piece = np.interp(where % n, np.arange(n), played[:n]).astype(np.float32)
            given += CHUNK
            judge.played(piece, given / (RATE * slow) + rng.exponential(0.004))
        k = at // CHUNK
        judge.heard(right[at:at + CHUNK], left[at:at + CHUNK], 0.9 if loud[k] else 0.02, now + rng.exponential(0.004))
        if at == 0:
            hits, false = set(), 0
            was = False
        inside = next((i for i, (a, b) in enumerate(theirs) if a <= at < b + RATE // 2), None)
        if k and not loud[k - 1] and loud[k]:
            judge.begin()
        if inside is not None and judge.sure:
            hits.add(inside)
        elif inside is None and judge.sure and not was:
            false += 1
        was = judge.sure
        if at == n - CHUNK:
            out.append((len(hits), false, judge.lag_ms))
    each = max(1, int(600 * RATE / n))
    first, last = out[1:1 + each], out[-each:]

    def said(part):
        return (f"{sum(o[0] for o in part)} of {len(part) * len(theirs)} lines, {sum(o[1] for o in part)} without one, "
                f"{np.mean([o[2] for o in part]):.0f} ms behind")
    print(f"{ppm:+.0f} ppm, {total / RATE / 60:.0f} minutes ({ppm / 1e6 * total / RATE * 1000:+.0f} ms apart at the end), "
          f"in {time.monotonic() - began:.0f} s\n  the first ten: {said(first)}\n  the last ten:  {said(last)}", flush=True)
    return sum(o[0] for o in last) >= 0.9 * sum(o[0] for o in first) and sum(o[1] for o in last) <= sum(o[1] for o in first) + 3


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cache", type=Path)
    ap.add_argument("--ppm", type=float, nargs="*", default=[0, 200, -200])
    ap.add_argument("--hours", type=float, default=1)
    args = ap.parse_args()
    take = whose_sim.Take(5, whose_sim.Voices(args.cache))
    take.round("appy alone", 60, appy=True)
    take.round("tudor over appy", 90, appy=True, tudor=True)
    left, right, played = (x.astype(np.float32) for x in take.record())
    good = [run(left, right, played, take.events, ppm, args.hours) for ppm in args.ppm]
    print("ok" if all(good) else "FAIL: it gets worse with time")
    return 0 if all(good) else 1


if __name__ == "__main__":
    sys.exit(main())
