"""Whose voice is that: Tudor's, or only what the speakers play (Appy's own voice, a song)?

The ReSpeaker cancels most of what the speakers play, but what's left of it sometimes reads as speech:
"What's that one for?" came back as "We're stopping for it.". Words can't tell that from Tudor; the
sound can, next to a recording of what was played (the reference). Every 32 ms, three questions:

- is there more in the mic than the speakers account for? How much of the reference gets through, per
  band and channel, is learned while nobody talks (the ceiling); what's above it is the excess;
- is the excess the reference anyway? The canceller loses it now and then, and then Appy is as loud as
  Tudor. But his pitch lines come through whatever the board's suppression does to the loudness: if
  the excess has the reference's lines, it's him;
- is the excess a voice, with a pitch of its own? A knock isn't. (A cough over
  him can be: it's Tudor's.)

A voice that is louder than the ceiling, and not the reference's, for long enough is a person: `sure`.
At the end of a line, `label` says whose it was, or None when it can't tell: no reference, nothing
learned yet, too short, or in between. A line of Tudor's lost is worse than an echo let through, so
"it's the speakers'" needs the reference's lines in it, not just little excess. While Appy talks there's
one more answer, "appy?": too little of the reference's lines to say it's him, but hardly a moment of
anybody else. On 31 Dec no line of Tudor's over him was one; on 1 Jan he answered himself six times in
two hours, each time when this couldn't tell.

Both channels are asked, each with a ceiling of its own. The right one (the canceller's own output,
which Whisper gets) finds most of it: alone 49 of the 55 lines recorded on 31 Dec, the left one (echo
and noise suppressed: nearly silent for the speakers, but for much of Tudor too) 24. The left's
loudness against the right's isn't used: over a song it's about the same for Tudor as for the song.

The canceller learns for some 15 s of sound after a start. Until then Appy is as loud as Tudor in both
channels, and it takes more to be sure (`need_new`).

`Whose` is the judge, numpy only; it runs in the ear's loop. `Reference` records what's played.
Every number that decides something is in `Limits`; dev/whose_eval.py tries them on recordings.
"""
import collections
import os
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Callable

import numpy as np

RATE = 16000
CHUNK = 512  # the ear's, 32 ms
FRAME = 1024  # 64 ms: long enough to see the lines of a low voice
HOP = 256  # the reference's frames, 16 ms apart: how finely it's lined up with the mic
LOW, HIGH = 8, 257  # the lines compared: 125 to 4000 Hz
AROUND = 8  # a line stands out from this many bins on either side (125 Hz)
EDGES = np.unique(np.round(np.geomspace(8, 400, 21)).astype(int))  # the bands: 125 to 6250 Hz
BANDS = len(EDGES) - 1
VOICED_TOP = 160  # bins looked at for a pitch: up to 2500 Hz
PITCH = slice(RATE // 400, RATE // 80)  # 80 to 400 Hz, as the lag of a repeat
LAGS = range(-3, 45)  # how far the mic may be behind the reference, in HOPs: -48 to 704 ms (a TV's speakers)
KEPT = 256  # reference frames kept: 4 s
FLOOR = 1e-9  # -90 dB

LATENCY_MS = 30  # as the ear's own recording
LOOK_S = 0.5  # how often the recording is looked after
STALL_S = 5.0  # with nothing from it for this long, it's started again
RETRY_S = 2.0


@dataclass(frozen=True)
class Limits:
    """Everything that decides. Set on two real recordings of Tudor over Appy and over a song, both of
    31 Dec, in one room at one loudness; `trace`, `need_new` and `echo_person_chunks` with both at hand, the
    others before the second was."""
    voice: float = 0.5  # the voice detector's answer, from which a chunk counts as a voice
    nobody: float = 0.3  # under this nobody talks, and the ceiling may be learned
    quiet_db: float = -62.0  # the reference's loudest band under this: nothing is playing
    # the ceiling
    ceiling: float = 0.7  # as loud as the echo gets in this part of the time: not in its worst
    # moments, which its lines give away; with those in it, Tudor would have to shout
    start_db: float = -15.0  # a band's ceiling until it's learned, against the reference
    learn_chunks: int = 600  # it's learned from the last this many (19 s of sound)
    enough_chunks: int = 60  # and not used before this many (2 s)
    hold_chunks: int = 10  # not learned from either, this close to a voice
    margin_db: float = 3.0  # above the ceiling by less is no excess
    most_db: float = 12.0  # a band counts for no more than this
    # one chunk that's a person's
    trace: float = 0.1  # the voice detector's answer: over a song it hardly notices Tudor, but it's 0 for
    # the song alone
    excess_db: float = 1.5  # the mean over the bands
    like_reference: float = 0.3  # the excess's lines match the reference's by this or more: it's an echo
    pitch: float = 0.5  # how much it repeats, 0 to 1
    window: int = 5  # the match is over this many chunks
    # a person, for sure: `need` of the last `span` chunks
    need: int = 6
    span: int = 9
    # until this much was played (15 s) the canceller is still learning, and Appy comes through as
    # loud as Tudor: a person takes more then
    new_chunks: int = 470
    need_new: int = 8
    # a line that's only the speakers'
    echo_like_reference: float = 0.33  # all of it matches by at least this
    echo_person_chunks: int = 1  # with never more than this many of a person's in `span`: one that's his
    # let through is text the word filter looks at, one of Tudor's dropped is gone
    least_chunks: int = 6  # of a voice; shorter is don't know
    maybe_person_chunks: int = 2  # "appy?" with never more than this many of a person's in `span`: of the 53
    # lines with Tudor in them on 31 Dec one had 3, one 5, all the others 6 or more
    known: float = 0.9  # this part of it with a reference and a ceiling
    # lining up
    late_chunks: int = 8  # a reference further behind than this isn't waited for
    aligned: float = 0.05  # how far the match at the best lag stands out from the others'


LIMITS = Limits()

_WINDOW = np.hanning(FRAME).astype(np.float32)
_SCALE = 1.0 / float(np.sum(_WINDOW) ** 2 / 2)  # a full-scale sine is about 0 dB
_REPEAT = np.fft.irfft(np.abs(np.fft.rfft(_WINDOW, 2 * FRAME)) ** 2)[:PITCH.stop]
_REPEAT = (_REPEAT / _REPEAT[0]).astype(np.float32)
_SIZES = np.diff(EDGES)
_BIN_BAND = np.clip(np.searchsorted(EDGES, np.arange(FRAME // 2 + 1), "right") - 1, 0, BANDS - 1)
_LINE_BAND = _BIN_BAND[LOW:HIGH]
_FADE = 0.5  # of the echo in the room, per HOP: 60 dB in 0.3 s


def _power(frames: np.ndarray) -> np.ndarray:
    return (np.abs(np.fft.rfft(frames * _WINDOW, axis=-1)) ** 2 * _SCALE).astype(np.float32)


def _bands(power: np.ndarray) -> np.ndarray:
    """dB per band."""
    return 10 * np.log10(np.add.reduceat(power[..., :EDGES[-1]], EDGES[:-1], axis=-1) / _SIZES + FLOOR)


def _lines(power: np.ndarray) -> np.ndarray:
    """How far each bin stands out from those around it, dB: the voice's lines, whatever the loudness
    and the tone are."""
    loud = 10 * np.log10(power[..., LOW - AROUND:HIGH + AROUND] + FLOOR)
    sums = np.cumsum(loud, axis=-1)
    width = 2 * AROUND + 1
    around = sums[..., width - 1:].copy()
    around[..., 1:] -= sums[..., :-width]
    return loud[..., AROUND:-AROUND] - around / width


class _Learned:
    """The level that a fraction `part` of the last `size` observations stays under, per channel and band."""

    def __init__(self, size: int, part: float):
        self._seen = None
        self._size, self._part, self._count = size, part, 0
        self.level: np.ndarray | None = None  # nan where too little was seen

    def add(self, values: np.ndarray, enough: int) -> None:
        """`values`: (channels, bands), -inf where there's nothing to learn."""
        if self._seen is None or self._seen.shape[1:] != values.shape:
            self._seen, self._count, self.level = np.full((self._size, *values.shape), -np.inf, np.float32), 0, None
        self._seen[self._count % self._size] = values
        self._count += 1
        if self._count % 16:  # sorting takes a moment, and it changes slowly
            return
        ordered = np.sort(self._seen, axis=0)
        there = np.isfinite(ordered).sum(0)
        at = np.clip(self._size - there + (self._part * there).astype(int), 0, self._size - 1)
        level = np.take_along_axis(ordered, at[None], 0)[0]
        self.level = np.where(there >= enough, level, np.nan)


class _Start:
    """When a stream's first sample was, by when its chunks come in: late now and then, never early."""

    def __init__(self):
        self._starts = collections.deque(maxlen=48)

    def seen(self, at: float, samples: int) -> None:
        self._starts.append(at - samples / RATE)

    @property
    def at(self) -> float:
        return min(self._starts)


@dataclass
class _Chunk:
    """The mic's side of one chunk, until the reference for it is there."""
    end: float  # when it ended
    voice: float | None
    power: np.ndarray  # (channels, bins)
    bands: np.ndarray
    lines: np.ndarray


class Whose:
    def __init__(self, limits: Limits = LIMITS):
        self.limits = limits
        self._lock = threading.Lock()  # around _came: the reference comes in on a thread of its own
        self._came: collections.deque = collections.deque(maxlen=128)  # (audio, when), None: it began anew
        self._ceiling = _Learned(limits.learn_chunks, limits.ceiling)
        self._noise = _Learned(limits.learn_chunks // 2, limits.ceiling)
        self._forget_reference()
        self.restart()
        self.begin()

    # ---------- what comes in ----------
    def played(self, audio: np.ndarray, at: float) -> None:
        """The next piece of what the speakers were given, there at `at`. From any thread."""
        with self._lock:
            self._came.append((audio, at))

    def lost(self) -> None:
        """The reference ended: the next piece is from a new recording. From any thread."""
        with self._lock:
            self._came.clear()
            self._came.append(None)

    def restart(self) -> None:
        """Another mic, or the same one opened again."""
        self._mic: np.ndarray | None = None  # the last FRAME samples, a row a channel
        self._mic_start, self._mic_samples = _Start(), 0
        self._waiting: collections.deque = collections.deque()  # chunks without their reference yet
        self._past: collections.deque = collections.deque(maxlen=len(LAGS))  # for lining up
        self._recent: collections.deque = collections.deque(maxlen=self.limits.window)
        self._persons: collections.deque = collections.deque(maxlen=self.limits.span)
        self._unlearned: collections.deque = collections.deque()
        self._since_voice = 0
        self.person = False  # the last chunk was a person's
        self.talking = False  # enough of the last ones were: also when no line has begun

    def begin(self) -> None:
        """A line begins: the last chunks count too, since the ear needs three to notice one."""
        self.sure = False  # it's a person, in this line
        self._voiced = self._known = self._most = 0
        self._chunks = self._compared = 0  # all of them, and those with a reference
        self._match = np.zeros(3)

    def heard(self, right: np.ndarray, left: np.ndarray | None, voice: float | None, at: float) -> None:
        """The mic's next chunk, there at `at`: the channel Appy listens to, the other one (None: there is
        none), and the voice detector's answer (None: it wasn't asked, the ear is shut)."""
        channels = np.nan_to_num(np.stack([right, left] if left is not None else [right]))
        if self._mic is None or len(self._mic) != len(channels):
            self.restart()
            self._mic = np.zeros((len(channels), FRAME), np.float32)
        self._mic = np.concatenate([self._mic[:, CHUNK:], channels], axis=1)
        self._mic_samples += CHUNK
        self._mic_start.seen(at, self._mic_samples)
        self._take_reference()
        power = _power(self._mic)
        self._waiting.append(_Chunk(self._mic_start.at + self._mic_samples / RATE, voice, power,
                                    _bands(power), _lines(power)))
        while self._waiting:
            frame = self._frame_at(self._waiting[0].end)
            there = frame is not None and self._has(frame - self._lag)
            if not there and len(self._waiting) <= self.limits.late_chunks:
                break  # it may still come
            chunk = self._waiting.popleft()
            self._judge(chunk, frame - self._lag if there else None)
            self._line_up(chunk, frame)

    # ---------- the reference ----------
    def _forget_reference(self) -> None:
        self._ref = np.zeros(0, np.float32)
        self._ref_start, self._ref_samples = _Start(), 0
        self._offset: float | None = None  # between the two clocks, s
        self._frames = 0  # how many so far; frame j ends at sample (j + 1) * HOP
        self._ref_bands = np.zeros((KEPT, BANDS), np.float32)
        self._ref_lines = np.zeros((KEPT, HIGH - LOW), np.float32)
        self._echo = np.zeros(FRAME // 2 + 1, np.float32)
        self._lag = 3  # 48 ms, until it's known
        self._lag_sums = np.zeros((3, len(LAGS)))
        self._lag_seen = 0
        self._played_chunks = 0  # with something playing
        self.aligned = False

    def _take_reference(self) -> None:
        with self._lock:
            came = list(self._came)
            self._came.clear()
        for piece in came:
            if piece is None:
                self._forget_reference()
                continue
            audio, at = piece
            audio = np.nan_to_num(audio)  # one would stay for ever
            self._ref_samples += len(audio)
            self._ref_start.seen(at, self._ref_samples)
            self._ref = np.concatenate([self._ref, audio])
        n = (len(self._ref) - FRAME) // HOP + 1
        if n <= 0:
            return
        if not self._frames:
            self._frames = FRAME // HOP - 1  # the first whole one
        power = _power(np.lib.stride_tricks.sliding_window_view(self._ref, FRAME)[::HOP][:n])
        for row in power:  # the room goes on for a while after a sound
            np.maximum(row, self._echo * _FADE, out=row)
            self._echo = row
        for row, bands, lines in zip(range(n), _bands(power), _lines(power)):
            self._ref_bands[(self._frames + row) % KEPT] = bands
            self._ref_lines[(self._frames + row) % KEPT] = lines
        self._frames += n
        self._ref = self._ref[n * HOP:]

    def _frame_at(self, when: float) -> int | None:
        """The reference's frame that ended at `when`."""
        if not self._ref_samples:
            return None
        offset = self._ref_start.at
        if self._offset is None or abs(offset - self._offset) > 0.004:
            self._offset = offset  # not at every wobble
        return round((when - self._offset) * RATE / HOP) - 1

    def _has(self, frame: int) -> bool:
        return max(0, self._frames - KEPT) <= frame < self._frames

    def _line_up(self, chunk: _Chunk, frame: int | None) -> None:
        """Find how far the mic is behind the reference: the lag at which their lines match best. It drifts,
        as the two clocks aren't the same."""
        self._past.append((chunk, frame))
        chunk, frame = self._past[0]  # a while ago, so that the reference is there for every lag
        if len(self._past) < self._past.maxlen or frame is None or not (
                self._has(frame - LAGS[0]) and self._has(frame - LAGS[-1])):
            return
        at = [(frame - lag) % KEPT for lag in LAGS]
        if self._ref_bands[at].max() < self.limits.quiet_db:
            return
        mic = (chunk.lines * self._heard_bins(chunk)).sum(0)
        lines = self._ref_lines[at]
        self._lag_sums *= 0.992  # over about 4 s
        self._lag_sums += lines @ mic, np.full(len(LAGS), mic @ mic), (lines * lines).sum(1)
        self._lag_seen += 1
        match = self._lag_sums[0] / np.sqrt(self._lag_sums[1] * self._lag_sums[2] + 1e-6)
        best = int(match.argmax())
        stands_out = match - np.median(match) >= self.limits.aligned
        if match[best] > match[self._lag - LAGS[0]] + 0.02 and (stands_out[best] or not self.aligned):
            self._lag = LAGS[best]  # once it's known, not for the best of nothing: a silent room's
        self.match_at_lag = float(match[self._lag - LAGS[0]])
        if self._lag_seen >= self.limits.enough_chunks and stands_out[self._lag - LAGS[0]]:
            self.aligned = True  # and stays so: with the canceller at its best there's nothing to go by

    match_at_lag = 0.0
    seen = (False, 0.0, 0.0, 0.0, 0.0, False)  # the last chunk, for dev/whose_eval.py --trace

    @property
    def lag_ms(self) -> float:
        return self._lag * HOP / RATE * 1000

    # ---------- one chunk ----------
    @property
    def ceiling(self) -> np.ndarray | None:
        """How much of the reference gets through at most, dB, per channel and band."""
        return self._ceiling.level

    @property
    def need(self) -> int:
        """How many of the last `span` chunks must be a person's."""
        limits = self.limits
        return limits.need_new if self._played_chunks < limits.new_chunks else limits.need

    @property
    def learned(self) -> bool:
        level = self._ceiling.level
        return level is not None and np.isfinite(level[0]).mean() >= 0.5

    def _floor(self, channels: int) -> np.ndarray:
        """The room with nothing playing, dB."""
        level = self._noise.level
        if level is None or len(level) != channels:
            return np.full((channels, BANDS), -80.0)
        return np.where(np.isfinite(level), level, -80.0)

    def _heard_bins(self, chunk: _Chunk) -> np.ndarray:
        """1 for the lines in bands that stand out from the room's own noise."""
        return (chunk.bands > self._floor(len(chunk.bands)) + 6)[:, _LINE_BAND]

    def _judge(self, chunk: _Chunk, frame: int | None) -> None:
        limits = self.limits
        voice = chunk.voice or 0.0
        person, known, excess, pitch = False, False, 0.0, 0.0
        near, all_of_it = np.zeros(3), np.zeros(3)
        if frame is not None:
            reference = self._ref_bands[frame % KEPT]
            quiet = reference.max() < limits.quiet_db
            self._learn(chunk, reference, quiet)
            self._played_chunks += not quiet
            known = quiet or self.aligned
            if known:
                floor = self._floor(len(chunk.bands))
                above = chunk.bands - self._top(reference, floor, quiet)
                above = np.clip(above - limits.margin_db, 0, limits.most_db)
                by_channel = above.mean(1)
                loudest = int(by_channel.argmax())
                excess = float(by_channel[loudest])
                lines = np.zeros(HIGH - LOW, np.float32) if quiet else self._ref_lines[frame % KEPT]
                near = self._compare(chunk.lines, lines, above[:, _LINE_BAND])
                all_of_it = self._compare(chunk.lines, lines, self._heard_bins(chunk))
        self._recent.append(near)
        match = _matched(sum(self._recent))
        if known and voice >= limits.trace and excess >= limits.excess_db:
            pitch = _repeats(chunk.power[loudest], above[loudest])
            person = match < limits.like_reference and pitch >= limits.pitch
        self.seen = (known, voice, excess, match, pitch, person)
        self.person = person
        self._persons.append(person)
        self._most = max(self._most, sum(self._persons))
        self._chunks += 1
        self._compared += known
        self.talking = sum(self._persons) >= self.need
        self.sure = self.sure or self.talking
        if voice >= limits.voice:
            self._voiced += 1
            self._known += known
            self._match += all_of_it

    @staticmethod
    def _compare(mic: np.ndarray, reference: np.ndarray, weight: np.ndarray) -> np.ndarray:
        weighted = mic * weight
        return np.array([(weighted @ reference).sum(), (weighted * mic).sum(), (weight @ (reference * reference)).sum()])

    def _top(self, reference: np.ndarray, floor: np.ndarray, quiet: bool) -> np.ndarray:
        """The loudest the mic should be in each band if nobody talks."""
        if quiet:
            return floor
        level = self._ceiling.level
        if level is None or len(level) != len(floor):
            level = np.full_like(floor, np.nan)
        level = np.where(np.isfinite(level), level, self.limits.start_db)
        return 10 * np.log10(10 ** ((reference + level) / 10) + 10 ** (floor / 10))

    def _learn(self, chunk: _Chunk, reference: np.ndarray, quiet: bool) -> None:
        """Only from chunks with no voice near them, before or after: an echo that reads as a voice may be
        Tudor's voice, and one learned as an echo would hide him from then on."""
        limits = self.limits
        nobody = chunk.voice is not None and chunk.voice < limits.nobody
        if not nobody:
            self._unlearned.clear()
            self._since_voice = 0
            return
        self._since_voice += 1
        if self._since_voice <= limits.hold_chunks:
            return
        self._unlearned.append((chunk.bands, reference.copy(), quiet))
        if len(self._unlearned) <= limits.hold_chunks:
            return
        bands, reference, quiet = self._unlearned.popleft()
        if quiet:
            self._noise.add(bands, limits.enough_chunks)
            return
        # only where the reference is louder than the room is in the mic: elsewhere it's the room that
        # would be learned, as an echo louder than what made it
        floor = self._floor(len(bands))
        without = 10 ** (bands / 10) - 10 ** (floor / 10)
        through = 10 * np.log10(np.maximum(without, 10 ** (bands / 10) * 0.05) + 1e-12) - reference
        self._ceiling.add(np.where(reference > np.maximum(floor, limits.quiet_db), through, -np.inf),
                          limits.enough_chunks)

    # ---------- the line ----------
    def label(self, talking: bool) -> str | None:
        """Whose the line since begin() was: "tudor", or, with nobody's but the speakers' in it, "appy"
        (`talking`: he was) or "speakers"; "appy?": while he was, with nothing to say it's anybody else;
        None: can't tell."""
        limits = self.limits
        if self.sure:
            return "tudor"
        if (self._voiced < limits.least_chunks or self._known < limits.known * self._voiced
                or self._most > limits.echo_person_chunks
                or _matched(self._match) < limits.echo_like_reference):
            nobody_else = self._most <= limits.maybe_person_chunks and \
                self._compared >= limits.known * self._chunks > 0
            return "appy?" if talking and nobody_else else None
        return "appy" if talking else "speakers"

    @property
    def why(self) -> str:
        """What label() went by, for the log."""
        return (f"{self._voiced} chunks of a voice, a person's in {self._most} of {self.limits.span} ({self.need} is "
                f"sure), like what's played {_matched(self._match):.2f}, "
                f"compared {100 * self._compared // max(1, self._chunks)} %")


def _matched(sums: np.ndarray) -> float:
    """-1 to 1: how alike the lines are."""
    return float(sums[0] / np.sqrt(sums[1] * sums[2] + 1e-6))


def _repeats(power: np.ndarray, above: np.ndarray) -> float:
    """0 to 1: how much of a pitch the excess has."""
    excess = power[:VOICED_TOP] * above[_BIN_BAND[:VOICED_TOP]]
    excess[:EDGES[0]] = 0
    repeat = np.fft.irfft(excess, FRAME)
    return float((repeat[PITCH] / _REPEAT[PITCH]).max() / (repeat[0] + 1e-12))


class Reference:
    """Records what the speakers play, while something is there to record: a parec of its own, looked
    after on a thread. None of it slows the ear: without it the judge just doesn't know."""

    def __init__(self, source: Callable[[], tuple[str, str] | None], played: Callable[[np.ndarray, float], None],
                 lost: Callable[[], None], popen=subprocess.Popen, clock: Callable[[], float] = time.monotonic,
                 look_s: float = LOOK_S):
        """`source()`: the source to record and a mark that changes when it's made anew
        (EchoCancel.playing); None: nothing now. `played(audio, when)` gets every piece, and `lost()` is
        called when a recording has ended."""
        self._source, self._played, self._lost = source, played, lost
        self._popen, self._clock, self._look_s = popen, clock, look_s
        self._stopped = threading.Event()
        self._thread: threading.Thread | None = None
        self._told: str | None = None  # the last problem printed
        self._heard_at = 0.0

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Ends the recording; returns once parec is gone."""
        self._stopped.set()
        if self._thread:
            self._thread.join(timeout=5)

    def _loop(self) -> None:
        while not self._stopped.is_set():
            try:
                source = self._source()
                if source:
                    self._record(source)
            except Exception as e:
                self._tell(f"can't record what's played: {type(e).__name__}")
            # a parec that keeps ending isn't started twice a second
            self._stopped.wait(min(RETRY_S, 4 * self._look_s))

    def _tell(self, problem: str) -> None:
        if problem != self._told:
            self._told = problem
            print(f"[whose] {problem}", flush=True)

    def _record(self, source: tuple[str, str]) -> None:
        """Until it ends or stalls, there's something else to record, or stop()."""
        proc = self._popen([
            "parec", f"--device={source[0]}", f"--rate={RATE}", "--channels=1", "--format=float32le",
            f"--latency-msec={LATENCY_MS}", "--client-name=appy-played",
            # with its output gone it must end: PipeWire would give it another source, maybe the mic
            "--property=node.dont-reconnect=true", "--property=node.dont-move=true"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        pull = threading.Thread(target=self._pull, args=(proc,), daemon=True)
        try:
            self._heard_at = self._clock()
            pull.start()
            while proc.poll() is None and not self._stopped.wait(self._look_s):
                if self._source() != source:
                    return
                if self._clock() - self._heard_at > STALL_S:
                    self._tell("no sound comes from what's played: recording it anew")
                    return
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)
            pull.join(timeout=2)  # its last piece comes before what's next
            self._lost()

    def _pull(self, proc) -> None:
        while len(raw := proc.stdout.read(CHUNK * 4)) == CHUNK * 4:
            self._heard_at = self._clock()
            self._played(np.frombuffer(raw, np.float32), self._heard_at)


def listen_in(ear, echo_cancel, **more) -> Reference:
    """Gives `ear` its judge and starts recording what's played for it, while `echo_cancel` cancels.
    APPY_WHOSE=0, or nothing cancelled at all: neither. The caller stops what this returns."""
    if os.getenv("APPY_WHOSE", "").strip() == "0" or not echo_cancel.on:
        return Reference(lambda: None, lambda audio, at: None, lambda: None)  # never started
    judge = ear.whose = Whose()
    # a judge that failed is gone from the ear: nothing to record for then
    reference = Reference(lambda: echo_cancel.playing if ear.whose else None, judge.played, judge.lost, **more)
    reference.start()
    return reference
