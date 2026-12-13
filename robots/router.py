"""What happens to a line heard in the lab before the model sees it.

1. Stop: "stop", "Dummy stop", "everyone freeze"... goes to the robots at once, never behind a
   model reply. A named stop is only that (no turn); a bare "stop" stops the robots and still goes
   on as a normal line (it may be for the music).
2. Typed text is always for Appy.
3. Focus mode: a line naming Dummy goes to Dummy's own matcher (he decides, as his own ear does);
   fifi's go to fifi; Appy takes what names him first. A line naming nobody is Appy's, as it is
   without the robots ("copy that", "put it away", "pause the music"), except within FOLLOW_UP_S
   of a line to a robot (and before Appy's answered anything since): "a bit more" is for Dummy.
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
from robots.intents import CHEER_WORDS

FOLLOW_UP_S = 8.0  # focus: an answer to Appy's reply needs no name
DEDUPE_S = 4.0
SAME_TEXT = 0.6  # how alike two transcripts of one thing said are, at least
KEEP_S = 120.0  # how long a heard line is kept for the other ear (it may wait behind a turn)
ECHO_S = 3.0  # after Appy stops talking, Dummy's ear may still be transcribing his voice

_ROBOT_NAMES = {
    "dummy": r"dummy|dummie|dumm(?:e|y)|dumby|dumbie|domi|dami",
    "fifi": r"fifi|fi\s?fi|fee\s?fee|phi\s?phi|fifis|fify",
}
_ROBOT = {name: re.compile(rf"\b(?:{words})\b", re.IGNORECASE) for name, words in _ROBOT_NAMES.items()}
_ANY_ROBOT = "|".join(_ROBOT_NAMES.values())
# "dummy" the common word isn't him (QA 13 Dec: "my regression needs a dummy variable" got the
# banter framing, and Appy's answer went to Dummy): a dummy variable / data / run..., a crash-test
# or ventriloquist's dummy, "a dummy" + a noun
_COMMON_DUMMY = re.compile(
    r"\b(?:crash[-\s]?test|ventriloquist'?s?|tailor'?s?|shop)\s+dumm(?:y|ie)\b"
    r"|\bdumm(?:y|ie)\s+(?:variables?|data|run|load|objects?|values?|text|files?|test|accounts?|inputs?|"
    r"functions?|class(?:es)?|entr(?:y|ies)|content|payloads?|images?)\b"
    r"|\ban?\s+dumm(?:y|ie)\s+(?!(?:and|or|but|with|who|that|which|is|was|has|had|if|when|at|in|on|to|for|of|"
    r"like|sometimes|again|too|really|though|now|sir|boss)\b)(?=[a-z])",
    re.IGNORECASE)
# A stop is a short line made only of stop words, names and filler ("Dummy, no, stop!", "stop
# please dummy", "whoa whoa stop", "tell Dummy to stop"), with at least one stop word. Anything
# else in it ("stop the music", "don't stop", "bus stop") and it isn't one.
_STOP_WORDS = {"stop", "freeze", "halt", "stay", "holdit"}
_FILLER = {"hey", "ok", "okay", "please", "now", "rightnow", "appy", "and", "no", "nope", "wait",
           "whoa", "woah", "hold", "on", "it", "that", "moving", "tell", "make", "to", "you", "just",
           "oh", "hang", "the", "robot", "arm", "both", "of",
           # a cheer, a scold or an insult with it is still a stop (QA 13 Dec: "dummy stop, bad boy"
           # wasn't one; verify: "dummy stop, you idiot" waited out his dance)
           *CHEER_WORDS}
_EVERYONE_WORDS = {"everyone", "everybody", "allofyou", "guys", "robots", "youtwo", "all"}
_JOIN = [(re.compile(r"\bhold\s+it\b"), "holdit"), (re.compile(r"\bright\s+now\b"), "rightnow"),
         (re.compile(r"\ball\s+of\s+you\b"), "allofyou"), (re.compile(r"\byou\s+two\b"), "youtwo")]
_STOP_MAX_WORDS = 10


def _stop_words(text: str) -> list[str] | None:
    said = text.replace("\u2019", "'").lower()
    for rx, word in _JOIN:
        said = rx.sub(word, said)
    words = re.findall(r"[a-z']+", said)
    if not words or len(words) > _STOP_MAX_WORDS or not any(w in _STOP_WORDS for w in words):
        return None
    for w in words:
        if not (w in _STOP_WORDS or w in _FILLER or w in _EVERYONE_WORDS
                or any(rx.fullmatch(w) for rx in _ROBOT.values())):
            return None
    return words


def stop_target(text: str) -> str | None:
    """Who a stop is for: "dummy", "fifi", "all" (everyone, or no name), or None: not a stop."""
    if (words := _stop_words(text)) is None:
        return None
    for w in words:
        for name, rx in _ROBOT.items():
            if rx.fullmatch(w):
                return name
        if w in _EVERYONE_WORDS:
            return "all"
    return "all"


def stop_named(text: str) -> bool:
    words = _stop_words(text)
    return bool(words and any(w in _EVERYONE_WORDS or any(rx.fullmatch(w) for rx in _ROBOT.values())
                              for w in words))


def names_appy(text: str) -> bool:
    return bool(_APPY_NAMED.search(text.replace("’", "'")))


def without_common_dummy(text: str) -> str:
    """`text` without "dummy" the common word ("a dummy variable", "crash-test dummy")."""
    return _COMMON_DUMMY.sub(" ", text)


def names_robot(text: str) -> str | None:
    """The robot a line names ("Dummy, up a bit", "tell fifi to come here"), or None."""
    text = without_common_dummy(text)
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
        self.robot_at: float | None = None  # focus: when Tudor last spoke to a robot by name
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

    def echo(self, at: float) -> bool:
        """Appy was talking (or had just stopped) at `at`: Dummy's mic was hearing him."""
        return self.talk_from <= at < self.quiet_from

    # ---------- the decision ----------
    def _duplicate(self, text: str, source: str, at: float, now: float) -> bool:
        """The other ear brought the same line within DEDUPE_S of this one, by when each was
        heard (one may have waited in the queue behind a long turn)."""
        self.recent = [r for r in self.recent if now - r[2] <= KEEP_S]
        norm = _norm(text)
        for i, (other, src, when) in enumerate(self.recent):
            if (src != source and abs(at - when) <= DEDUPE_S
                    and difflib.SequenceMatcher(None, norm, other).ratio() >= SAME_TEXT):
                del self.recent[i]  # matched once: a third saying of it is new
                return True
        self.recent.append((norm, source, at))
        return False

    def route(self, text: str, source: str, at: float | None = None) -> Route:
        """source: "voice" (Appy's mic), "text" (typed), "dummy_ear" (Dummy's mic, forwarded).
        `at`: when the line came in (on the router's clock), if it waited in a queue."""
        now = self.clock()
        at = now if at is None else at
        if source == "dummy_ear" and self.echo(at):
            return Route("drop", note="Dummy's mic heard Appy talking")
        if source in ("voice", "dummy_ear") and self._duplicate(text, source, at, now):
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
        said = without_common_dummy(text.replace("\u2019", "'"))
        appy_at = m.start() if (m := _APPY_NAMED.search(said)) else None
        robot_at = min(rx.search(said).start() for rx in _ROBOT.values() if rx.search(said)) if robot else None
        appy = appy_at is not None and (robot_at is None or appy_at <= robot_at)  # the first one named
        if appy:
            return Route("turn", stop=stops)
        if robot:
            self.robot_at = now
            if robot == "dummy" and source == "voice":
                return Route("robot", robot="dummy", stop=stops)
            if robot == "fifi":
                return Route("robot", robot="fifi", stop=stops)
            return Route("drop", stop=stops, note="focus: Dummy's own ear acts on his name")
        # nobody named: Appy's, as without the robots (QA 12 Dec: "copy that", "put it away", "show
        # my usage" were dropped in focus), unless it follows a line to a robot ("a bit more")
        if (self.robot_at is not None and now - self.robot_at <= FOLLOW_UP_S
                and (self.replied_at is None or self.replied_at < self.robot_at)):
            return Route("drop", stop=stops, note="focus: a follow-up to the robot he just spoke to")
        return Route("turn", stop=stops)
