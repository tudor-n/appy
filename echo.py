"""Gives the ReSpeaker what the speakers play (Appy's voice, the music, any app), so its own echo
canceller can take that out of what it hears. APPY_ECHO_CANCEL picks how:

- off (the default): nothing is done, and the ear shuts while Appy talks. Only what a killed Appy left
  of `copy` is cleared away, once;
- copy: the speakers are the computer's. Everything plays into an output of ours (SPEAKERS), which
  feeds the board a copy and, LEAD_MS later, the speakers: a sound the board hears before it's been
  given it can't be taken out (measured 28 Dec: 20 ms late, nothing was). The speakers are mono, as
  the board has one channel to compare with; APPY_ECHO_STEREO=1 leaves them stereo and cancels less;
- board: the speakers are on the board's own jack, so it's made the default output (16 kHz).

Also here: telling what's left of Appy's own voice in the mic from Tudor (own_voice, Said).
"""
import math
import os
import re
import subprocess
import threading
import time
from difflib import SequenceMatcher
from itertools import accumulate
from pathlib import Path
from typing import Callable

from speech_text import speakable

MODES = ("off", "copy", "board")
CHECK_S = 2.0  # how often to look whether it's still in place
PACTL_TIMEOUT_S = 2.0
LATENCY_MS = 20  # less makes the laptop's own output stumble
LEAD_MS = 20  # how much earlier than the speakers the board gets it
SETTLE_S = 25.0  # after a change, until PipeWire has the two devices' clocks running together
SPEAKERS = "appy_speakers"  # our output
MARKER = "appy-echo"  # our loopbacks' stream name: how a crashed Appy's are told from anybody else's
MONO = ("channels=1", "channel_map=mono")
# the board has a second playback volume, which pactl doesn't show: it was at -20 dB
HIDDEN_VOLUME = "name='PCM Playback Volume',index=1"

OWN_VOICE_MIN_WORDS = 3  # shorter ("stop", "Dummy, wave") is his only as a sentence he said
OWN_VOICE_AFTER_S = 0.5  # a line begun this soon after his last sound may still be him; one begun
# later is Tudor, answering an offer in its own words ("Stop the music.")
OVER_HIM_S = 0.2  # his last sound takes this long to reach the ear and be noticed: begun by then is over him
STOP_MAX_WORDS = 10  # a stop said among Appy's words is at most this long


def _sinks(sinks: str) -> dict[str, str]:
    """Name -> index, from `pactl list sinks short`."""
    return {fields[1]: fields[0] for line in sinks.splitlines() if len(fields := line.split()) > 1}


def board_sink(sinks: str) -> str | None:
    """The ReSpeaker's output in `pactl list sinks short`, or None."""
    return next((name for name in _sinks(sinks)
                 if name.startswith("alsa_output.") and "reSpeaker_XVF3800" in name), None)


def _ours(modules: str) -> dict[str, str]:
    """Id -> arguments of our output and loopbacks in `pactl list modules short`, oldest first."""
    return {fields[0]: fields[2] for line in modules.splitlines()
            if len(fields := line.split(None, 2)) == 3
            and (fields[1] == "module-loopback" and MARKER in fields[2]
                 or fields[1] == "module-null-sink" and f"sink_name={SPEAKERS}" in fields[2])}


def board_card() -> str | None:
    """The ReSpeaker's sound card number, for amixer."""
    for stream in Path("/proc/asound").glob("card*/stream0"):
        try:
            if "reSpeaker XVF3800" in stream.read_text():
                return stream.parent.name.removeprefix("card")
        except OSError:
            pass  # unplugged just now
    return None


def _latency_ms() -> int:
    value = os.getenv("APPY_ECHO_LATENCY_MS", "").strip()
    return int(value) if value.isdecimal() and int(value) else LATENCY_MS


class _PactlFailed(Exception):
    """pactl or amixer didn't do it."""


class EchoCancel:
    def __init__(self, mode: str, on_respeaker: Callable[[], bool], run=subprocess.run,
                 clock: Callable[[], float] = time.monotonic, card: Callable[[], str | None] = board_card,
                 two_voices=None):
        """`on_respeaker()`: is the ReSpeaker the mic, with audio arriving? `two_voices`: the board's
        setting for two voices at once (respeaker.TwoVoices), kept while it cancels."""
        self.mode = mode.strip().lower() or "off"
        if self.mode not in MODES:
            print(f"[echo] APPY_ECHO_CANCEL={mode!r} isn't one of {', '.join(MODES)}: off", flush=True)
            self.mode = "off"
        self.on_respeaker = on_respeaker
        self._run = run
        self._clock = clock
        self._card = card
        self._two_voices = two_voices
        self._lock = threading.Lock()  # one check or stop at a time
        self._stopped = threading.Event()
        self._thread: threading.Thread | None = None
        self._in_place = False  # at the last check
        # The source that records what's played, for whose.py, and a mark that changes when it's made
        # anew; None: nothing is cancelled. Also while the clocks settle: a recording begun later
        # could upset them
        self.playing: tuple[str, str] | None = None
        self._told = None  # the state last printed
        # copy
        self._modules: list[str] = []  # our output and its two loopbacks
        self._route = None  # the speakers and the board they go to, each with its index
        self._missed: str | None = None  # the speakers that went away: used again once they're back
        self._strays = True  # there may be some of ours that aren't in _modules
        self._settled = 0.0  # when the clocks agree
        self._hidden: str | None = None  # the board's hidden volume before us
        self._played_on: tuple[str, str] | None = None  # `playing`, once it's in place
        # board
        self._previous: str | None = None  # the default output before us
        self._taken: str | None = None  # the board (its index) we made the default

    @property
    def on(self) -> bool:
        return self.mode != "off"

    def active(self) -> bool:
        """Is the board cancelling what the speakers play? Runs nothing; from any thread."""
        if not self._in_place:
            return False
        if not self.on_respeaker():
            self._in_place = False  # the board may have gone: wait for a check to find it again
            return False
        return self._clock() >= self._settled

    def start(self) -> None:
        """Set it up and keep it so, on a thread of its own (pactl may hang). Off: only clear away what
        an Appy that was killed left, or the sound keeps going through an output nobody looks after."""
        self._thread = threading.Thread(target=self._loop if self.on else self._clear_away, daemon=True)
        self._thread.start()

    def _clear_away(self) -> None:
        with self._lock:
            try:
                self._take_away(self._pactl)
            except _PactlFailed as e:
                if not self._stopped.is_set():
                    print(f"[echo] couldn't look for what an earlier Appy left: {e}", flush=True)

    def _loop(self) -> None:
        while not self._stopped.is_set():
            self.check()
            if self._two_voices and self._in_place:
                self._two_voices.keep()  # outside the lock: stop() doesn't wait for USB then
            self._stopped.wait(CHECK_S)

    def check(self) -> None:
        """Put it (back) in place if it isn't."""
        if not self.on:
            return
        with self._lock:
            if self._stopped.is_set():
                return
            try:
                self._in_place, state = self._check_copy() if self.mode == "copy" else self._check_board()
                self.playing = self._played_on if self._in_place else None
                detail = ""
                if self._in_place and not self.on_respeaker():  # active() says no then
                    state += ", but not cancelling: the ReSpeaker isn't the mic in use"
            except _PactlFailed as e:
                self._in_place, state, detail = False, "not cancelling: the sound settings don't answer", f" ({e})"
            if state != self._told and not self._stopped.is_set():
                self._told = state
                print(f"[echo] {state}{detail}", flush=True)

    def stop(self) -> None:
        """Take away what we made, and nothing else. No check does anything after this."""
        self._stopped.set()
        self._in_place, self.playing = False, None
        if not self.on:
            return
        if self._two_voices:
            self._two_voices.put_back()
        if not self._lock.acquire(timeout=PACTL_TIMEOUT_S + 1):
            return
        try:
            if self.mode == "copy" and (self._modules or self._strays):
                self._take_away(self._ask)
            elif self.mode == "board" and self._previous:
                sinks = self._ask("list", "sinks", "short")
                # not if he has picked other speakers himself since
                if board_sink(sinks) in (None, self._ask("get-default-sink").strip()):
                    self._ask("set-default-sink", self._previous)
        except _PactlFailed as e:
            print(f"[echo] couldn't clean up: {e}", flush=True)
        finally:
            self._modules, self._previous, self._strays = [], None, False
            self._lock.release()

    # ---------- the two modes: (in place, what to print) ----------
    def _unless_muted(self, board: str, state: str) -> tuple[bool, str]:
        """In place, unless the board's output is muted: it gets only silence then."""
        if self._pactl("get-sink-mute", board).strip().lower().endswith("yes"):
            return False, "not cancelling: the ReSpeaker's output is muted"
        return True, state

    def _check_copy(self) -> tuple[bool, str]:
        if self._strays:
            self._take_away(self._pactl)
        sinks = self._pactl("list", "sinks", "short")
        default = self._pactl("get-default-sink").strip()
        index, board = _sinks(sinks), board_sink(sinks)
        # what he picks himself while ours is the default are his new speakers
        speakers = self._route[0] if self._modules and default == SPEAKERS else default
        if self._modules and default != SPEAKERS:
            self._missed = None
        elif self._modules and speakers not in index:
            self._missed = speakers
        elif self._missed in index:  # PipeWire's own pick stood in for them
            speakers, self._missed = self._missed, None
        route = None
        if board and speakers in index and speakers not in (board, SPEAKERS):
            # by index too: replugged, the same name is a new device the old loopback doesn't reach
            route = (speakers, index[speakers], board, index[board])
        if self._modules:
            there = _ours(self._pactl("list", "modules", "short"))
            if route != self._route or SPEAKERS not in index or not there.keys() >= set(self._modules):
                self._take_away(self._pactl)
        if not board:
            return False, "not cancelling: the ReSpeaker's output isn't there"
        if speakers == board:  # it plays everything itself already
            self._played_on = (f"{board}.monitor", index[board])
            return self._unless_muted(board, "the ReSpeaker is the default output: no copy needed")
        if not route:
            return False, "not cancelling: there's no default output to copy"
        if not self._modules:
            self._build(speakers, board)
            self._route = route
        elif default != SPEAKERS:
            self._pactl("set-default-sink", SPEAKERS)
        self._played_on = (f"{SPEAKERS}.monitor", self._modules[0])
        return self._unless_muted(board, f"the ReSpeaker gets a copy of what {speakers} plays"
                                         f" (it needs {SETTLE_S:.0f} s to settle)")

    def _build(self, speakers: str, board: str) -> None:
        self._raise_hidden_volume()
        self._pactl("set-sink-volume", board, "100%")
        self._strays = True  # until all of it is there: a load may work and its answer not come
        first = _latency_ms()
        stereo = os.getenv("APPY_ECHO_STEREO", "").strip() == "1"
        modules = [self._pactl("load-module", "module-null-sink", f"sink_name={SPEAKERS}", "rate=48000",
                               # else the volume keys, which act on this output, change nothing
                               "channels=2", "sink_properties=monitor.channel-volumes=true").strip()]
        for sink, latency, channels in ((board, first, MONO),
                                        (speakers, first + LEAD_MS, () if stereo else MONO)):
            # dont_move: if either end goes, the loopback must end, not play somewhere else
            modules.append(self._pactl(
                "load-module", "module-loopback", f"source={SPEAKERS}.monitor", f"sink={sink}",
                f"latency_msec={latency}", "source_dont_move=true", "sink_dont_move=true", *channels,
                f"sink_input_properties=node.name={MARKER}").strip())
        self._pactl("set-default-sink", SPEAKERS)
        self._modules, self._strays = modules, False
        self._settled = self._clock() + SETTLE_S

    def _take_away(self, pactl: Callable[..., str]) -> None:
        """Unload ours (a crashed Appy's too while there may be strays) and give his speakers back."""
        there = _ours(pactl("list", "modules", "short"))
        ours = [m for m in there if self._strays or m in self._modules]
        if ours and pactl("get-default-sink").strip() == SPEAKERS:
            sinks = pactl("list", "sinks", "short")
            fed = [arg.removeprefix("sink=") for m in ours for arg in there[m].split() if arg.startswith("sink=")]
            real = next((sink for sink in fed if sink in _sinks(sinks) and sink != board_sink(sinks)), None)
            if real:  # else PipeWire picks, once ours is gone
                pactl("set-default-sink", real)
        for module in reversed(ours):
            pactl("unload-module", module)
        self._modules, self._route, self._strays = [], None, False
        if self._hidden is not None:
            hidden, self._hidden = self._hidden, None
            if self._card() is not None:
                self._amixer("cset", hidden)

    def _raise_hidden_volume(self) -> None:
        out = self._amixer("cget")
        now, top = re.search(r": values=(\d+)", out), re.search(r"max=(\d+)", out)
        if not now or not top:
            raise _PactlFailed("amixer: no volume in its answer")
        if now[1] != top[1]:
            self._amixer("cset", top[1])
            self._hidden = now[1]

    def _check_board(self) -> tuple[bool, str]:
        sinks = self._pactl("list", "sinks", "short")
        default = self._pactl("get-default-sink").strip()
        board = board_sink(sinks)
        if not board:
            self._taken = None
            return False, "not cancelling: the ReSpeaker's output isn't there"
        index = _sinks(sinks)[board]
        if default != board and self._taken != index:  # once per plug-in: after that he may choose
            self._previous = self._previous or default
            self._pactl("set-default-sink", board)
            default = board
        self._taken = index
        if default != board:
            return False, f"not cancelling: the default output is {default}"
        self._played_on = (f"{board}.monitor", index)
        return self._unless_muted(board, "the ReSpeaker is the default output")

    # ---------- pactl ----------
    def _pactl(self, *args: str) -> str:
        """For a check: ends it once stop() has been called."""
        if self._stopped.is_set():
            raise _PactlFailed("stopped")
        return self._ask(*args)

    def _ask(self, *args: str) -> str:
        return self._command("pactl", *args)

    def _amixer(self, what: str, *value: str) -> str:
        card = self._card()
        if card is None:
            raise _PactlFailed("amixer: no card for the ReSpeaker")
        return self._command("amixer", "-c", card, what, HIDDEN_VOLUME, *value)

    def _command(self, *cmd: str) -> str:
        try:
            done = self._run([*cmd], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             text=True, timeout=PACTL_TIMEOUT_S,
                             env={**os.environ, "LC_ALL": "C"})  # "Mute: yes" in English
        except Exception as e:
            raise _PactlFailed(f"{cmd[0]}: {type(e).__name__}") from None
        if done.returncode:
            raise _PactlFailed(f"{' '.join(cmd[:2])} failed")
        return done.stdout


# ---------- his own voice ----------
_AMPM = re.compile(r"(?<![a-z])([ap])\.\s?m\b\.?", re.I)  # p.m. -> pm
_DOT_TIME = re.compile(r"\b(\d{1,2})\.([0-5]\d)(?=\s?[ap]m\b)", re.I)  # 4.10pm -> 4:10pm
_POINT = re.compile(r"(\d) point((?: \d)+)\b")  # speakable's "2 point 2 5" -> 2 25
_ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
         "fifteen sixteen seventeen eighteen nineteen").split()
_NUMBERS = {word: n for n, word in enumerate(_ONES)}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50}


def _words(text: str) -> list[str]:
    """The words to compare, the same for what the speaker was given (speech_text.speakable) and
    for how Whisper writes it: "4.10 p.m." and "four ten pm" are both 4, 10, pm."""
    text = _AMPM.sub(r"\1m", text.replace("\u2019", "'"))
    text = speakable(_DOT_TIME.sub(r"\1:\2", text)).lower()
    text = _POINT.sub(lambda m: f"{m[1]} {m[2].replace(' ', '')}", text)
    text = text.replace("%", " percent ").replace("per cent", "percent").replace("\u00b0", " degrees ")
    words: list[str] = []
    after_tens = False  # "twenty one" is one number
    for word in re.findall(r"\d+|[^\W\d](?:[^\W\d]|')*", text):
        number = int(word) if word.isdecimal() else _NUMBERS.get(word, _TENS.get(word))
        if number is None:
            words.append(word)
        elif after_tens and word in _ONES[1:10]:
            words[-1] = str(int(words[-1]) + number)
        else:
            words.append(str(number))
        after_tens = word in _TENS
    # "4 oh 5" is how speakable has 4:05 said; "2 point 5" when Whisper spells it out
    words = [w for i, w in enumerate(words)
             if not (w in ("oh", "point") and 0 < i < len(words) - 1
                     and words[i - 1].isdecimal() and words[i + 1].isdecimal())]
    # "jv4.8.1" comes back as "JV481": numbers in a row are one
    joined: list[str] = []
    for word in words:
        if joined and word.isdecimal() and joined[-1].isdecimal():
            joined[-1] += word
        else:
            joined.append(word)
    return joined


def _in_order(a: list[str], b: list[str]) -> int:
    """How many words of `a` are in `b` in the same order (longest common subsequence)."""
    row = [0] * (len(b) + 1)
    for word in a:
        above = row
        row = [0]
        for i, other in enumerate(b):
            row.append(above[i] + 1 if word == other else max(above[i + 1], row[i]))
    return row[-1]


def _in_one_run(heard: list[str], spoken: list[str]) -> bool:
    """Are 80 % of `heard` in one run of `spoken`, in order? Whisper gets a word or two of it
    differently, and some words of the run may be missing from `heard`."""
    width = len(heard) + len(heard) // 5
    known = set(heard)
    seen = list(accumulate((word in known for word in spoken), initial=0))
    return any(5 * _in_order(heard, spoken[i:i + width]) >= 4 * len(heard) > 0
               for i, word in enumerate(spoken)  # only a run that has enough of the words at all
               if word in known and 5 * (seen[min(i + width, len(spoken))] - seen[i]) >= 4 * len(heard))


_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def _sentences(text: str) -> list[str]:
    return [s for s in _SENTENCE_END.split(text.replace("\u2019", "'")) if any(c.isalnum() for c in s)]


def _long_enough(text: str) -> bool:
    return sum(any(c.isalnum() for c in word) for word in text.split()) >= OWN_VOICE_MIN_WORDS


def _said(raw: list[str], his: list[str]) -> bool:
    """Did Appy say these words, one after the other?"""
    return f" {' '.join(_words(' '.join(raw)))} " in f" {' '.join(his)} "


def _begins_as_his(heard: list[str], his: list[str]) -> bool:
    """Do 6 words or more of his, one after the other, begin `heard`, and make up 70 % of it? What's
    left of his voice gets less clear towards the end ("...actually hits this argument")."""
    n = max(6, -(-7 * len(heard) // 10))
    return len(heard) >= n and f" {' '.join(heard[:n])} " in f" {' '.join(his)} "


def _his(heard: str, his: list[str]) -> bool:
    """Is `heard` (a sentence, or a part of one) from Appy's words `his`? 80 % of it in one run
    of them, or a long beginning; under 3 words ("Yes, sir.") only word for word."""
    if not _long_enough(heard):
        return _said(heard.split(), his)
    words = _words(heard)
    return _in_one_run(words, his) or _begins_as_his(words, his)


_PAUSE = re.compile(r"(?<=[,;:\u2014])\s+|\s*\u2014\s*")


def _opens(heard: str, spoken: str) -> bool:
    """Is `heard` one of Appy's sentences word for word, or the start of one up to a pause
    ("Ready" of "Ready, boss.")?"""
    words = _words(heard)
    for sentence in _sentences(spoken):
        parts = _PAUSE.split(sentence)
        if any(words == _words(" ".join(parts[:n])) for n in range(1, len(parts) + 1)):
            return True
    return False


def _sounds_like(heard: list[str], his: list[str]) -> bool:
    """Is a sentence of 3 words or more his, but for one longer word that's nearly the same ("Cloud and
    clear." of "Loud and clear.")? "On" for "off", or "start" for "stop", is Tudor's."""
    if len(heard) != len(his) or len(heard) < OWN_VOICE_MIN_WORDS:
        return False
    other = [(a, b) for a, b in zip(heard, his) if a != b]
    return len(other) == 1 and min(map(len, other[0])) >= 4 and not any(w.isdecimal() for w in other[0]) and \
        SequenceMatcher(None, *other[0]).ratio() > 0.85


_ANSWERS = {"yes", "yeah", "yep", "no", "nope", "ok", "okay", "sure", "please"}


def rest_of_his(before: str, heard: str, spoken: str) -> bool:
    """Is `heard` the end of the sentence of Appy's that `before`, the line just before it, was the
    beginning of? At a pause the ear makes two lines of one ("Journal entry added to the", "project."), and
    the second is too short to tell by itself. Up to two words between them may be lost."""
    last, words = _words(before)[-3:], _words(heard)
    if len(last) < 2 or not words or _ANSWERS.issuperset(words):
        return False
    for sentence in map(_words, _sentences(spoken)):
        for i in range(len(last), len(sentence)):
            if sentence[i - len(last):i] == last and words in (sentence[i:], sentence[i + 1:], sentence[i + 2:]):
                return True
    return False


def own_voice(heard: str, spoken: str) -> bool:
    """Is `heard` what Appy just said (`spoken`), and not Tudor? Every sentence of it must be
    his, and one of them at least 3 words long: "Stop the music." after his words is Tudor's.
    Shorter ones only when each is a sentence of his or the start of one: "Fair enough.", which he
    answered as if Tudor had said it. A "yes" of his own could even confirm something.
    Or the line as a whole is, and what isn't is one word off a whole sentence of his that the
    line doesn't hold as he said it ("The music was off.")."""
    his, sentences = _words(spoken), _sentences(heard)
    if len(sentences) == 1 and any(_sounds_like(_words(heard), _words(s)) for s in _sentences(spoken)):
        return True
    if all(_his(s, his) for s in sentences):
        return any(map(_long_enough, sentences)) or (
            bool(sentences) and all(_opens(s, spoken) for s in sentences))
    lines = [_words(s) for s in sentences]
    others = [words for words in map(_words, _sentences(spoken)) if words not in lines]

    def one_off(words: list[str]) -> bool:
        return len(words) >= OWN_VOICE_MIN_WORDS and any(
            max(len(words), len(other)) - _in_order(words, other) <= 1 for other in others)
    return _in_one_run(_words(heard), his) and all(
        _his(sentence, his) or one_off(words) for sentence, words in zip(sentences, lines))


_YES = re.compile(r"^(?:(?:yes|yeah|yep|no|ok|okay|please|sure|right|well)\W+)+", re.I)
_NOT = re.compile(r"(?:n't|\bnot|\bnever)\W*$", re.I)


def stop_in(heard: str, spoken: str, is_stop: Callable[[str], object]) -> str | None:
    """Tudor's stop in a line that also holds Appy's own voice ("The print is done. Dummy,
    stop!"), or None. One stop too many does no harm, a lost one does."""
    his = _words(spoken)
    by_sentence = f" | {' | '.join(' '.join(_words(s)) for s in _sentences(spoken))} | "
    sentences = _sentences(heard) if his else []

    def stop(raw: list[str]) -> str | None:
        """`raw` as a stop, also after "Yes,"."""
        text = " ".join(raw)
        return next((said for said in (text, _YES.sub("", text)) if is_stop(said)), None)

    def as_sentences(*parts: str) -> bool:
        """Did Appy say these one after the other, each but the last ending a sentence?"""
        return f" {' | '.join(' '.join(_words(part)) for part in parts).strip()} " in by_sentence
    # A sentence that is a stop: Tudor's, unless Appy said it as a sentence, between the words on
    # either side (the line's first may be the end of one of his, its last, cut off, the start).
    for before, sentence, after in zip([""] + sentences, sentences, sentences[1:] + [""]):
        around = before.split()[-1:] + [sentence] + (after.split()[:1] or [""] * (sentence[-1] in ".!?"))
        if (found := stop(sentence.split())) and not as_sentences(*around):
            name, _, rest = found.partition(" ")  # "Fifi" + "Stop!": a name he began with isn't Tudor's
            return rest if is_stop(rest) and as_sentences((before.split() or [""])[-1], name) else found
    # Nothing between the two speakers: the stop words at a sentence's end, less those that go on
    # from Appy's ("Shall I tell Dummy" + "Fifi, stop!"), when the rest is his.
    for sentence in sentences:
        for step in (1, -1):  # -1: read backwards, for a stop at its start
            raw = sentence.split()[::step]
            sizes = [k for k in range(1, min(STOP_MAX_WORDS + 1, len(raw))) if stop(raw[-k:][::step])]
            first = i = len(raw) - max(sizes, default=0)
            while i < len(raw) and _said(raw[first - 1:i + 1][::step], his):
                i += 1
            if i == len(raw):  # no stop there, or all of it goes on from his words: he's saying it
                continue
            while not stop(raw[i:][::step]):  # "to" + "Stop the arm!": his "to stop" isn't all of it
                i -= 1
            rest = " ".join(raw[:i][::step])
            # not "don't" + "stop"; and a word or two after "Stop" may be what he wants stopped
            if (_long_enough(rest) if step < 0 else not _NOT.search(raw[i - 1])) and _his(rest, his):
                return stop(raw[i:][::step])
    return None


_CUT_OFF = re.compile(r"(?<=[^\W\d_][-\u2013\u2014])\s+")  # "the wi- No, not that one."


def without_his(heard: str, spoken: str) -> str:
    """`heard` from Tudor's first sentence on, when the ear had opened on what was left of Appy's voice
    ("The print is done. Shut up."): as it stands, that's no hush. A short one may be anybody's."""
    his, sentences = _words(spoken), [part for s in _sentences(heard) for part in _CUT_OFF.split(s)]
    for i, sentence in enumerate(sentences):
        if not (_long_enough(sentence) and _his(sentence, his)):
            return " ".join(sentences[i:]) if i else heard
    return heard


class Said:
    """What Appy says while his own mic is open, for own_voice."""

    def __init__(self, hearing: Callable[[], bool], clock: Callable[[], float] = time.monotonic):
        """`hearing()`: is the ear open right now, as he talks?"""
        self._hearing = hearing
        self._clock = clock
        self._lock = threading.Lock()
        # (text, until when it may be heard, the word he was stopped in or before)
        self._lines: list[tuple[str, float, str]] = []
        self._whole = ""  # the last of them, as it was to be said
        self._spans: list[tuple[float, float]] = []  # when he was talking with the ear open
        self.before = ""  # the line just before this one, if that was his own voice

    def add(self, text: str) -> None:
        """He begins to say `text` (Speaker's on_text)."""
        with self._lock:
            self._lines.append((text, math.inf, ""))
            self._whole = text

    def part(self, text: str) -> None:
        """What has been heard of that line: he's paused or cut off in it, or goes on with the whole
        of it (Speaker's on_part)."""
        with self._lock:
            if self._lines:
                rest = self._whole[len(text):].split() if self._whole.startswith(text) else []
                self._lines[-1] = (text, self._lines[-1][1], rest[0] if rest else "")

    def audio(self, state: str) -> None:
        """The speaker's state (Speaker's on_audio)."""
        now, hearing = self._clock(), self._hearing()
        with self._lock:
            if state == "playing" and hearing:
                self._spans.append((now, math.inf))
            elif state == "paused":  # he's quiet, though not done with that line
                end = now + (OWN_VOICE_AFTER_S if hearing else 0)
                self._spans = [(a, min(b, end)) for a, b in self._spans]
            elif state == "silent":
                end = now + (OWN_VOICE_AFTER_S if hearing else 0)
                self._spans = [(a, min(b, end)) for a, b in self._spans if b > now - 60]
                self._lines = [(text, min(until, end), cut) for text, until, cut in self._lines if until > now - 60]

    def talking(self, began: float | None) -> bool:
        """Was he talking, with the ear open, when a line began (None: just now)?"""
        began = self._clock() if began is None else began
        with self._lock:
            return any(a <= began <= b - OWN_VOICE_AFTER_S + OVER_HIM_S for a, b in self._spans)

    def near(self, began: float | None, heard: str = "") -> str:
        """All that a line begun at `began` (None: just now) may be repeating: "" if he wasn't
        talking then, or the ear was shut. `heard`, that line: if it ends in the beginning of the word he
        was stopped in ("spot" of "Spotify"), that's his too."""
        began = self._clock() if began is None else began
        with self._lock:
            if not any(a <= began <= b for a, b in self._spans):
                return ""
            last = (_words(heard) or [""])[-1]
            return " ".join(f"{text} {last}" if len(last) > 1 and "".join(_words(cut)).startswith(last) else text
                            for text, until, cut in self._lines if until >= began)

    def stopped_in(self, began: float | None, heard: str) -> bool:
        """Is `heard` the start of the sentence that he was stopped in, and begun while he was talking? His
        own voice may be what stopped him ("Sounds like", in "Sounds like the mechanical keyboard"). Not a
        yes or no: that may be an answer."""
        began, words = self._clock() if began is None else began, _words(heard)
        if not words or _ANSWERS.issuperset(words):
            return False
        with self._lock:
            if not any(a <= began <= b for a, b in self._spans):
                return False
            stopped = [f"{text} {cut}" for text, until, cut in self._lines if cut and until >= began]
        return any(_words(sentence)[:len(words)] == words for line in stopped for sentence in _sentences(line)[-1:])
