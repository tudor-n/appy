"""What happens to a line heard in the lab before the model sees it.

1. Stop: "stop", "Dummy stop", "everyone freeze"... goes to the robots at once, never behind a
   model reply. A named stop is only that (no turn); a bare "stop" stops the robots and still goes
   on as a normal line (it may be for the music).
2. Typed text is always for Appy.
3. Focus mode: each one answers to his own name. Appy takes what names him (or answers his last
   reply within FOLLOW_UP_S); a line naming Dummy goes to Dummy's own matcher (he decides, as his own
   ear does); fifi's go to fifi; the rest isn't for anyone here and is dropped.
4. Banter mode: Appy routes everything: every line is his turn.

Two ears: Dummy's webcam mic forwards what it hears (source "dummy_ear"). A line the other ear
already brought within DEDUPE_S is the same thing said, and is dropped; a line from Dummy's ear
while Appy is talking (or just after) is Appy's own voice, and is dropped too.
"""
import difflib
import re
import time
from dataclasses import dataclass, field
from typing import Callable

from hearing_workaround import _NAMED as _APPY_NAMED  # "Appy" and how Whisper spells it

FOLLOW_UP_S = 8.0  # focus: an answer to Appy's reply needs no name
DEDUPE_S = 4.0
SAME_TEXT = 0.6  # how alike two transcripts of one thing said are, at least
ECHO_S = 3.0  # after Appy stops talking, Dummy's ear may still be transcribing his voice

_ROBOT_NAMES = {
    "dummy": r"dummy|dummie|dumm(?:e|y)|dumby|dumbie|domi|dami",
    "fifi": r"fifi|fi\s?fi|fee\s?fee|phi\s?phi|fifis|fify",
}
_ROBOT = {name: re.compile(rf"\b(?:{words})\b", re.IGNORECASE) for name, words in _ROBOT_NAMES.items()}
_ANY_ROBOT = "|".join(_ROBOT_NAMES.values())
_STOP_WORD = r"(?:stop(?:\s+(?:it|that|now|moving))?|freeze|halt|hold\s+it|stay)"
_EVERYONE = r"(?:everyone|everybody|all\s+of\s+you|guys|robots|you\s+two)"
_WHO = rf"(?:{_ANY_ROBOT}|{_EVERYONE})"
_FILL = r"(?:hey|ok(?:ay)?|please|now|right\s+now|appy|and)"
_STOP = re.compile(
    rf"^\W*(?:{_FILL}\W+)*(?:(?P<who1>{_WHO})\W+(?:{_FILL}\W+)*)?{_STOP_WORD}"
    rf"(?:\W+{_STOP_WORD})*(?:\W+(?P<who2>{_WHO}))?(?:\W+{_FILL})*\W*$",
    re.IGNORECASE,
)


def stop_target(text: str) -> str | None:
    """Who a stop is for: "dummy", "fifi", "all" (everyone, or no name), or None: not a stop."""
    m = _STOP.match(text.replace("’", "'"))
    if not m:
        return None
    who = (m.group("who1") or m.group("who2") or "").lower()
    for name, rx in _ROBOT.items():
        if who and rx.fullmatch(who):
            return name
    return "all"


def stop_named(text: str) -> bool:
    m = _STOP.match(text.replace("’", "'"))
    return bool(m and (m.group("who1") or m.group("who2")))


def names_appy(text: str) -> bool:
    return bool(_APPY_NAMED.search(text.replace("’", "'")))


def names_robot(text: str) -> str | None:
    """The robot a line names ("Dummy, up a bit", "tell fifi to come here"), or None."""
    hits = [(rx.search(text).start(), name) for name, rx in _ROBOT.items() if rx.search(text)]
    return min(hits)[1] if hits else None


def _norm(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9']+", text.lower()))


@dataclass
class Route:
    action: str  # "turn": Appy's turn; "robot": hand to `robot`; "drop": not for anyone here
    robot: str | None = None
    stop: list[str] = field(default_factory=list)  # robots to stop at once ("dummy", "fifi", "all")
    note: str = ""


class Router:
    def __init__(self, mode: Callable[[], str], clock: Callable[[], float] = time.monotonic):
        self.mode = mode
        self.clock = clock
        self.recent: list[tuple[str, str, float]] = []  # (normalized text, source, when)
        self.replied_at: float | None = None  # focus: when Appy last finished a reply
        # Appy's last turn: from talk_from to quiet_from (its end + ECHO_S), Dummy's ear may be
        # hearing Appy himself
        self.talk_from = float("inf")
        self.quiet_from = float("-inf")

    # ---------- what main tells it ----------
    def turn_started(self) -> None:
        self.talk_from = self.clock()
        self.quiet_from = float("inf")

    def turn_done(self, replied: bool = True) -> None:
        now = self.clock()
        self.quiet_from = now + ECHO_S
        if replied:
            self.replied_at = now

    # ---------- the decision ----------
    def _duplicate(self, text: str, source: str, now: float) -> bool:
        self.recent = [r for r in self.recent if now - r[2] <= DEDUPE_S]
        norm = _norm(text)
        for i, (other, src, _) in enumerate(self.recent):
            if src != source and difflib.SequenceMatcher(None, norm, other).ratio() >= SAME_TEXT:
                del self.recent[i]  # matched once: a third saying of it is new
                return True
        self.recent.append((norm, source, now))
        return False

    def route(self, text: str, source: str, at: float | None = None) -> Route:
        """source: "voice" (Appy's mic), "text" (typed), "dummy_ear" (Dummy's mic, forwarded).
        `at`: when the line came in (on the router's clock), if it waited in a queue."""
        now = self.clock()
        at = now if at is None else at
        if source == "dummy_ear" and self.talk_from <= at < self.quiet_from:
            return Route("drop", note="Dummy's mic heard Appy talking")
        if source in ("voice", "dummy_ear") and self._duplicate(text, source, now):
            return Route("drop", note="the other mic already brought this")
        stop = stop_target(text) if source != "text" else None
        if stop and stop_named(text):
            return Route("drop", stop=[stop], note="a stop: straight to the robots")
        stops = [stop] if stop else []
        if source == "text":
            return Route("turn")
        if self.mode() != "focus":
            return Route("turn", stop=stops)
        # focus: everyone answers to his own name
        robot = names_robot(text)
        said = text.replace("\u2019", "'")
        appy_at = m.start() if (m := _APPY_NAMED.search(said)) else None
        robot_at = min(rx.search(said).start() for rx in _ROBOT.values() if rx.search(said)) if robot else None
        appy = appy_at is not None and (robot_at is None or appy_at <= robot_at)  # the first one named
        if appy or (not robot and self.replied_at is not None
                    and now - self.replied_at <= FOLLOW_UP_S):
            return Route("turn", stop=stops)
        if robot == "dummy" and source == "voice":
            return Route("robot", robot="dummy", stop=stops)
        if robot == "fifi":
            return Route("robot", robot="fifi", stop=stops)
        return Route("drop", stop=stops, note="focus: not addressed to Appy")
