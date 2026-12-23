"""Gives the ReSpeaker what the speakers play (Appy's voice, the music, any app), so its own echo
canceller can take that out of what it hears. APPY_ECHO_CANCEL picks how:

- off (the default): nothing is done, and the ear shuts while Appy talks;
- copy: the speakers are the computer's, and the board gets a silent copy (a PipeWire loopback);
- board: the speakers are on the board's own jack, so it's made the default output (16 kHz).

Also here: telling what's left of Appy's own voice in the mic from Tudor (own_voice, Said).
"""
import math
import os
import re
import subprocess
import threading
import time
from typing import Callable

MODES = ("off", "copy", "board")
CHECK_S = 2.0  # how often to look whether it's still in place
PACTL_TIMEOUT_S = 2.0
LATENCY_MS = 20
MARKER = "appy-echo"  # the copy's stream name: how a crashed Appy's is told from anybody else's

OWN_VOICE_MIN_WORDS = 3  # shorter ("stop", "Dummy, wave") is never taken for his own voice
OWN_VOICE_AFTER_S = 3.0  # a line begun this soon after his turn may still be him


def _sinks(sinks: str) -> dict[str, str]:
    """Name -> index, from `pactl list sinks short`."""
    return {fields[1]: fields[0] for line in sinks.splitlines() if len(fields := line.split()) > 1}


def board_sink(sinks: str) -> str | None:
    """The ReSpeaker's output in `pactl list sinks short`, or None."""
    return next((name for name in _sinks(sinks)
                 if name.startswith("alsa_output.") and "reSpeaker_XVF3800" in name), None)


def _copies(modules: str) -> set[str]:
    """The ids of the loopbacks with our marker in `pactl list modules short`."""
    return {fields[0] for line in modules.splitlines()
            if len(fields := line.split(None, 2)) == 3 and fields[1] == "module-loopback"
            and MARKER in fields[2]}


def _latency_ms() -> int:
    value = os.getenv("APPY_ECHO_LATENCY_MS", "").strip()
    return int(value) if value.isdecimal() and int(value) else LATENCY_MS


class _PactlFailed(Exception):
    pass


class EchoCancel:
    def __init__(self, mode: str, on_respeaker: Callable[[], bool], run=subprocess.run):
        """`on_respeaker()`: is the ReSpeaker the mic, with audio arriving?"""
        self.mode = mode.strip().lower() or "off"
        if self.mode not in MODES:
            print(f"[echo] APPY_ECHO_CANCEL={mode!r} isn't one of {', '.join(MODES)}: off", flush=True)
            self.mode = "off"
        self.on_respeaker = on_respeaker
        self._run = run
        self._lock = threading.Lock()  # one check or stop at a time
        self._stopped = threading.Event()
        self._thread: threading.Thread | None = None
        self._in_place = False  # at the last check
        self._told = None  # the state last printed
        # copy
        self._module: str | None = None  # the loopback we loaded
        self._route = None  # what it goes from and to
        self._strays = True  # there may be a marked loopback that isn't _module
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
        return True

    def start(self) -> None:
        """Set it up and keep it so, on a thread of its own (pactl may hang)."""
        if self.on:
            self._thread = threading.Thread(target=self._loop, daemon=True)
            self._thread.start()

    def _loop(self) -> None:
        while not self._stopped.is_set():
            self.check()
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
                detail = ""
            except _PactlFailed as e:
                self._in_place, state, detail = False, "not cancelling: pactl doesn't work", f" ({e})"
            if state != self._told and not self._stopped.is_set():
                self._told = state
                print(f"[echo] {state}{detail}", flush=True)

    def stop(self) -> None:
        """Take away what we made, and nothing else. No check does anything after this."""
        self._stopped.set()
        self._in_place = False
        if not self.on or not self._lock.acquire(timeout=PACTL_TIMEOUT_S + 1):
            return
        try:
            if self.mode == "copy" and (self._module or self._strays):
                copies = _copies(self._ask("list", "modules", "short"))
                for module in copies if self._strays else copies & {self._module}:
                    self._ask("unload-module", module)
            elif self.mode == "board" and self._previous:
                sinks = self._ask("list", "sinks", "short")
                # not if he has picked other speakers himself since
                if board_sink(sinks) in (None, self._ask("get-default-sink").strip()):
                    self._ask("set-default-sink", self._previous)
        except _PactlFailed as e:
            print(f"[echo] couldn't clean up: {e}", flush=True)
        finally:
            self._module, self._previous, self._strays = None, None, False
            self._lock.release()

    # ---------- the two modes: (in place, what to print) ----------
    def _check_copy(self) -> tuple[bool, str]:
        sinks = self._pactl("list", "sinks", "short")
        default = self._pactl("get-default-sink").strip()
        copies = _copies(self._pactl("list", "modules", "short"))
        if self._module not in copies:
            self._module = None
        if self._strays:
            for module in copies - {self._module}:
                self._pactl("unload-module", module)
            self._strays = False
        index, board = _sinks(sinks), board_sink(sinks)
        route = None
        if board and default in index and default != board:
            # by index too: replugged, the same name is a new device the old copy doesn't reach
            route = (default, index[default], board, index[board])
        if self._module and route != self._route:
            self._pactl("unload-module", self._module)
            self._module = None
        if not board:
            return False, "not cancelling: the ReSpeaker's output isn't there"
        if default == board:  # it plays everything itself already
            return True, "the ReSpeaker is the default output: no copy needed"
        if not route:
            return False, "not cancelling: there's no default output to copy"
        if not self._module:
            self._load(default, board)
            self._route = route
        return True, f"the ReSpeaker gets a copy of {default}"

    def _load(self, default: str, board: str) -> None:
        self._pactl("set-source-volume", f"{default}.monitor", "100%")
        self._pactl("set-sink-volume", board, "100%")
        self._strays = True  # until we have its id: the load may work and its answer not come
        # dont_move: if either end goes, the copy must end, not play into the speakers
        self._module = self._pactl(
            "load-module", "module-loopback", f"source={default}.monitor", f"sink={board}",
            f"latency_msec={_latency_ms()}", "source_dont_move=true", "sink_dont_move=true",
            f"sink_input_properties=node.name={MARKER}").strip()
        self._strays = False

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
        return True, "the ReSpeaker is the default output"

    # ---------- pactl ----------
    def _pactl(self, *args: str) -> str:
        """For a check: ends it once stop() has been called."""
        if self._stopped.is_set():
            raise _PactlFailed("stopped")
        return self._ask(*args)

    def _ask(self, *args: str) -> str:
        try:
            done = self._run(["pactl", *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             text=True, timeout=PACTL_TIMEOUT_S)
        except Exception as e:
            raise _PactlFailed(f"pactl {args[0]}: {type(e).__name__}") from None
        if done.returncode:
            raise _PactlFailed(f"pactl {args[0]} failed")
        return done.stdout


# ---------- his own voice ----------
def _words(text: str) -> list[str]:
    return re.findall(r"[\w']+", text.replace("\u2019", "'").lower())


def _in_order(a: list[str], b: list[str]) -> int:
    """How many words of `a` are in `b` in the same order (longest common subsequence)."""
    row = [0] * (len(b) + 1)
    for word in a:
        above = row
        row = [0]
        for i, other in enumerate(b):
            row.append(above[i] + 1 if word == other else max(above[i + 1], row[i]))
    return row[-1]


def own_voice(heard: str, spoken: str) -> bool:
    """Is `heard` what Appy just said (`spoken`), and not Tudor? At least 3 words, 80 % of them
    in one run of it, in order: Whisper gets a word or two of it differently."""
    heard, spoken = _words(heard), _words(spoken)
    if len(heard) < OWN_VOICE_MIN_WORDS:
        return False
    slack = len(heard) // 5  # words that may be missing from either
    firsts = set(heard[:slack + 1])  # a run starts with one of these
    return any(5 * _in_order(heard, spoken[i:i + len(heard) + slack]) >= 4 * len(heard)
               for i, word in enumerate(spoken) if word in firsts)


class Said:
    """What Appy was given to say lately, for own_voice."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._lines: list[tuple[str, float]] = []  # (text, until when it may be heard)

    def add(self, text: str) -> None:
        with self._lock:
            self._lines.append((text, math.inf))  # while his turn runs

    def turn_done(self) -> None:
        now = self._clock()
        with self._lock:
            self._lines = [(text, min(until, now + OWN_VOICE_AFTER_S)) for text, until in self._lines
                           if until > now - 60]

    def near(self, at: float | None) -> str:
        """All that a line begun at `at` (None: just now) may be repeating."""
        at = self._clock() if at is None else at
        with self._lock:
            return " ".join(text for text, until in self._lines if until >= at)
