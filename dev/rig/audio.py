"""What came out of the speakers against what his voice had made: is all of it there, in order, without
holes or clicks; and when it went quiet."""
from dataclasses import dataclass, field

import numpy as np

RATE = 24000  # his voice's; the recording is brought down to it
BLOCK = RATE * 4 // 100  # 40 ms
QUIET = 10 ** (-55 / 20)  # below this there's nothing to hear


def down(x: np.ndarray, by: int = 2) -> np.ndarray:
    return x[:len(x) // by * by].reshape(-1, by).mean(1)


def level(x: np.ndarray) -> float:
    """How loud its sounding parts are, dB."""
    loud = x[np.abs(x) > 0.05 * np.abs(x).max()]
    return 20 * float(np.log10(np.sqrt((loud ** 2).mean()) + 1e-9))


def lag(spk48: np.ndarray, played24: np.ndarray, mic48: np.ndarray, mic16: np.ndarray) -> float:
    """How far the mic's recording is behind the speakers' here, in ms, from where each of them is."""
    def place(tape: np.ndarray, rate: int, piece: np.ndarray) -> float:
        n = 1 << int(np.ceil(np.log2(len(tape) + len(piece))))
        return int(np.argmax(np.fft.irfft(np.fft.rfft(tape, n) * np.conj(np.fft.rfft(piece, n)), n)[:len(tape)])) / rate
    return 1000 * (place(down(mic48, 3), 16000, mic16[:3 * 16000]) - place(down(spk48), 24000, played24[:3 * 24000]))


def onset(x: np.ndarray, rate: int, level: float = 0.01) -> float | None:
    """When the first sound in `x` is, in seconds."""
    at = np.flatnonzero(np.abs(x) > level)
    return at[0] / rate if len(at) else None


def silent_from(x: np.ndarray, rate: int, after: float, lasting: float = 0.4) -> float | None:
    """The first moment from `after` on (seconds) from which nothing is heard for `lasting`."""
    loud = np.flatnonzero(np.abs(x) > QUIET) / rate
    loud = np.concatenate([[after], loud[loud >= after], [len(x) / rate + (0 if lasting > 1 else lasting)]])
    gaps = np.flatnonzero(np.diff(loud) >= lasting)
    return float(loud[gaps[0]]) if len(gaps) else None


@dataclass
class Played:
    lines: int
    made_s: float  # how much his voice had made
    heard_s: float  # how much of its sound was found in the recording
    lost_ms: int  # sound that's nowhere in it
    lost_at: list[str]
    holes: list[tuple[int, int, float]] = field(default_factory=list)  # in a line: (line, ms, at what second of it)
    between: list[int] = field(default_factory=list)  # ms from one line's last sound to the next one's first, beyond its own silence
    clicks: int = 0
    slips: int = 0  # jumps of a few ms (at most 25 left out, 10 put in): the sound card ran dry
    first: float | None = None  # seconds into the recording
    last: float | None = None

    def whole(self, holes: int = 0) -> bool:
        return self.lost_ms == 0 and len(self.holes) <= holes and self.clicks == 0

    def __str__(self) -> str:
        said = f"{self.lines} lines, {self.heard_s:.1f} of {self.made_s:.1f} s of sound heard"
        if self.lost_ms:
            said += f", {self.lost_ms} ms LOST ({'; '.join(self.lost_at[:4])})"
        if self.holes:
            said += ", held in them " + ", ".join(f"{ms} ms (line {n + 1} at {at:.1f} s)" for n, ms, at in self.holes)
        if self.between and max(self.between) > 60:
            said += f", waits between lines up to {max(self.between)} ms"
        if self.slips:
            said += f", {self.slips} slips of a few ms"
        return said + (f", {self.clicks} CLICKS" if self.clicks else "")


def _find(block: np.ndarray, tape: np.ndarray, energy: np.ndarray, a: int, b: int) -> tuple[int, float]:
    """Where in tape[a:b] `block` is, and how alike the two are there (1: the same)."""
    a, b = max(0, a), min(len(tape), b)
    if b - a < len(block):
        return a, 0.0
    size = 1 << int(np.ceil(np.log2(b - a + len(block))))
    fit = np.fft.irfft(np.fft.rfft(tape[a:b], size) * np.conj(np.fft.rfft(block, size)), size)[:b - a - len(block) + 1]
    power = np.sqrt(np.maximum(energy[a + len(block):b + 1] - energy[a:b - len(block) + 1], 1e-12))
    like = fit / (power * np.sqrt((block ** 2).sum()) + 1e-9)
    like[power < QUIET] = 0
    at = int(np.argmax(like))
    return a + at, float(like[at])


def compare(tape48: np.ndarray, made: list[np.ndarray], start: float = 0.0) -> Played:
    """`tape48`: the recording at 48 kHz; `made`: his lines at 24 kHz in the order they were said."""
    heard = down(tape48).astype(np.float64)
    tape = _low(heard)
    energy = np.concatenate([[0.0], np.cumsum(tape ** 2)])
    out = Played(len(made), sum(map(len, made)) / RATE, 0.0, 0, [])
    steep = max((float(np.abs(np.diff(m, 2)).max()) for m in made if len(m) > 2), default=1.0)

    def like(piece: np.ndarray, at: int) -> float:
        return _find(piece, tape, energy, at - 12, at + len(piece) + 12)[1]

    def ahead(line: np.ndarray, at: int, guess: int, reach: tuple) -> int | None:
        """Where the block at `at` is from `guess` on, the nearest place first. Speech repeats itself,
        so what comes after it must be there too."""
        block = line[at:at + BLOCK]
        after = [k for k in range(at + BLOCK, min(at + 6 * BLOCK, len(line) - BLOCK), BLOCK) if not _quiet(line[k:k + BLOCK])]
        for seconds in reach:
            found, fit = _find(block, tape, energy, guess - RATE // 20, guess + BLOCK + int(seconds * RATE))
            if fit > 0.93:
                fits = [like(line[k:k + BLOCK], found + k - at) > 0.85 for k in after]
                if sum(fits) >= 0.6 * len(fits):
                    return found
        return None

    where, last_end = int(start * RATE), None  # where the next line is expected; the last one's end
    for n, line in enumerate(made):
        line = _low(line.astype(np.float64))
        shift, missing = None, []  # shift: place in the recording minus place in the line

        def settle(new: int | None) -> None:
            """What of the blocks that weren't found is where it was going, or from `new` on?"""
            gone = [part for at in missing for part in range(at, at + BLOCK, BLOCK // 8)
                    if not _quiet(line[part:part + BLOCK // 8]) and not any(
                        s is not None and like(line[part:part + BLOCK // 8], part + s) > 0.7 for s in (shift, new))]
            lost, run = 0, []
            for part, following in zip(gone, gone[1:] + [None]):
                run.append(part)
                if following == part + BLOCK // 8:
                    continue
                # a moment of sound between two holds has a place of its own
                piece = line[run[0]:run[-1] + BLOCK // 8]
                a = where if shift is None else run[0] + shift
                if len(run) < 4 or _find(piece, tape, energy, a - RATE // 20, a + 4 * RATE)[1] < 0.9:
                    lost += len(piece)
                run = []
            ms = lost * 1000 // RATE
            if ms <= (30 if new is not None and shift is not None else 10):  # a fade at a hold, or the card ran dry
                out.slips += ms > 10
            elif ms:
                out.lost_ms += ms
                out.lost_at.append(f"{ms} ms of line {n + 1} at {missing[0] / RATE:.2f} s")
            missing.clear()
        for at in range(0, len(line) - BLOCK + 1, BLOCK):
            block = line[at:at + BLOCK]
            if _quiet(block):
                continue
            found = None
            if shift is not None:
                near, fit = _find(block, tape, energy, at + shift - RATE // 200, at + shift + BLOCK + RATE // 200)
                found = near if fit > 0.9 else None
            if found is None:
                # held for long only when it stays away: one bad block is a slip in the sound
                reach = (0.3, 1, 3, 10, 45) if shift is None or len(missing) >= 2 else (0.3,)
                found = ahead(line, at, where if shift is None else at + shift, reach)
            if found is None:
                missing.append(at)
                continue
            new = found - at
            if shift is None:
                if last_end is not None:
                    out.between.append((new - last_end) * 1000 // RATE)
                if out.first is None:
                    out.first = found / RATE
            elif not -RATE // 40 <= new - shift <= RATE // 100:
                out.holes.append((n, (new - shift) * 1000 // RATE, at / RATE))
            elif abs(new - shift) > RATE // 1000:
                out.slips += 1
            settle(new)
            shift = new
            out.heard_s += BLOCK / RATE
            out.last = (found + BLOCK) / RATE
        settle(None)
        if shift is not None:
            where = last_end = shift + len(line)
    if out.first is not None:
        heard = heard[int(out.first * RATE):int(out.last * RATE)]
        out.clicks = int((np.abs(np.diff(heard, 2)) > max(3 * steep, 0.05)).sum())
    return out


_FIR = np.sinc(2 * 4000 / RATE * np.arange(-32, 33)) * np.hamming(65)
_FIR /= _FIR.sum()


def _low(x: np.ndarray) -> np.ndarray:
    """Without what's above 4 kHz: an s that's half a sample off looks like another sound."""
    n = len(x) + 64
    return np.fft.irfft(np.fft.rfft(x, n) * np.fft.rfft(_FIR, n), n)[32:32 + len(x)] if len(x) else x


def _quiet(x: np.ndarray) -> bool:
    return len(x) == 0 or bool(np.sqrt((x ** 2).mean()) < QUIET * 4)
