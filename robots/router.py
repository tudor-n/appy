"""What happens to a line heard in the lab before the model sees it.

1. Stop: "stop", "Dummy stop", "everyone freeze"... goes to the robots at once, never behind a
   model reply. A named stop is only that (no turn); a bare "stop" stops the robots and still goes
   on as a normal line (it may be for the music), though never to a robot: he was just stopped.
2. Typed text is always for Appy.
3. Focus mode: Appy, Dummy and fifi each answer to their own name (names.py), and a line naming
   nobody is dropped. Appy's is his turn; a robot's goes to that robot's own matcher (he decides,
   as his own ear does). Within FOLLOW_UP_S of the last exchange no name is needed: the line is for
   whoever that was with ("yes please", "a bit more"); said over Appy, it's for him. Just "Appy" and he listens; just "Dummy" and
   the line right after it gets his name.
4. Banter mode: Appy routes everything: every line is his turn.

Two ears: Dummy's webcam mic forwards what it hears (source "dummy_ear"). A line the other ear
already brought within DEDUPE_S is the same thing said, and is dropped; a line from Dummy's ear
while Appy is talking (or just after) is Appy's own voice, and is dropped too.
"""
import copy
import difflib
import re
import time
from dataclasses import dataclass, field
from typing import Callable

from names import APPY as _APPY_NAMED  # "Appy" and how Whisper spells it
from names import CLEAN, DO_ME_FIRST, addressed, without_common_dummy
from names import ROBOT as _ROBOT
from robots.intents import CHEER_WORDS

FOLLOW_UP_S = 8.0  # focus: a line begun this soon after an exchange needs no name
FOLLOW_UP_GRACE_S = 1.0  # one begun just before the exchange was over still follows it
DEDUPE_S = 4.0
SAME_TEXT = 0.6  # how alike two transcripts of one thing said are, at least
KEEP_S = 120.0  # how long a heard line is kept for the other ear (it may wait behind a turn)
ECHO_S = 3.0  # after Appy stops talking, Dummy's ear may still be transcribing his voice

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
    # "do me stop" is a stop for him (live, 23 Dec): a line that starts so has his name in every
    # "do me" ("do me stop, do me stop"); anything else in it still makes it no stop
    if DO_ME_FIRST.match(said):
        said = re.sub(r"\bdo\s+me\b", "dummy", said)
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
    """Who a stop is for: "dummy", "fifi", "all" (no name, two different names, or "everyone"
    whoever else is named: one stop too many does no harm, one too few does), or None: not a stop."""
    if (words := _stop_words(text)) is None:
        return None
    hits = [next((name for name, rx in _ROBOT.items() if rx.fullmatch(w)), "all")
            for w in words if w in _EVERYONE_WORDS or any(rx.fullmatch(w) for rx in _ROBOT.values())]
    return hits[0] if len(set(hits)) == 1 else "all"


def stop_named(text: str) -> bool:
    words = _stop_words(text)
    return bool(words and any(w in _EVERYONE_WORDS or any(rx.fullmatch(w) for rx in _ROBOT.values())
                              for w in words))


def names_appy(text: str) -> bool:
    return bool(_APPY_NAMED.search(text.replace("’", "'")))


def names_robot(text: str) -> str | None:
    """The robot a line names ("Dummy, up a bit", "tell fifi to come here"), or None."""
    text = without_common_dummy(text)
    hits = [(rx.search(text).start(), name) for name, rx in _ROBOT.items() if rx.search(text)]
    return min(hits)[1] if hits else None


def _norm(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9']+", text.lower()))


@dataclass
class Route:
    # "turn": Appy's turn; "robot": hand `line` to `robot`; "listen": just "Appy", he waits for
    # the rest; "drop": not for anyone here
    action: str
    robot: str | None = None
    stop: list[str] = field(default_factory=list)  # robots to stop at once ("dummy", "fifi", "all")
    note: str = ""
    line: str = ""  # what the robot is sent
    follow_up: bool = False  # `line` has no name: the robot takes only a few commands from it


class Router:
    def __init__(self, mode: Callable[[], str], clock: Callable[[], float] = time.monotonic):
        self.mode = mode
        self.clock = clock
        self.recent: list[tuple[str, str, float]] = []  # (normalized text, source, when)
        # focus: (when, "appy" or a robot, only his name was said)
        self.exchanges: list[tuple[float, str, bool]] = []
        # Appy's last turn: from talk_from to quiet_from (its end + ECHO_S), Dummy's ear may be
        # hearing Appy himself
        self.talk_from = float("inf")
        self.quiet_from = float("-inf")
        self.turns: list[tuple[float, float]] = []  # when Appy's turns began and really ended

    # ---------- what main tells it ----------
    def turn_started(self, follow: bool = True) -> None:
        """`follow` False: nothing said over this one follows it (a line about a robot)."""
        self.talk_from = self.clock()
        self.quiet_from = float("inf")
        self.turns = [t for t in self.turns if self.talk_from - t[1] <= KEEP_S]
        if follow:
            self.turns.append((self.talk_from, float("inf")))

    def turn_done(self, replied: bool = True) -> None:
        now = self.clock()
        self.quiet_from = now + ECHO_S
        if self.turns and self.turns[-1][1] == float("inf"):
            self.turns[-1] = (self.turns[-1][0], now)
        if replied:
            self.exchanged("appy", now)

    def exchanged(self, who: str, at: float | None = None, bare: bool = False) -> None:
        """Tudor and `who` just had to do with each other: he named him (`bare`: and said nothing
        else), Appy finished a reply, or a robot took a follow-up."""
        now = self.clock()
        self.exchanges = [e for e in self.exchanges if now - e[0] <= KEEP_S]
        self.exchanges.append((now if at is None else at, who, bare))

    def echo(self, at: float) -> bool:
        """Appy was talking (or had just stopped) at `at`: Dummy's mic was hearing him."""
        return self.talk_from <= at < self.quiet_from

    # ---------- the decision ----------
    def _last_exchange(self, began: float, source: str) -> tuple[str, bool] | None:
        """(who, bare) of the exchange a line begun at `began` follows, or None. Said over Appy
        (his own mic stays open while his voice is cancelled), it follows one with him, unless
        Tudor has named somebody since that turn began."""
        over = max((start for start, end in self.turns if source == "voice" and start <= began <= end),
                   default=None)
        before = [e for e in self.exchanges if e[0] <= began + FOLLOW_UP_GRACE_S]
        if before:
            when, who, bare = max(reversed(before), key=lambda e: e[0])  # the later one of a tie
            if began - when <= FOLLOW_UP_S and (over is None or when >= over):
                return who, bare
        return None if over is None else ("appy", False)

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

    def peek(self, text: str, source: str, at: float | None = None,
             began: float | None = None) -> Route:
        """What route() would say of a line now. Nothing is noted, and nobody is stopped."""
        other = copy.copy(self)
        other.recent, other.exchanges, other.turns = list(self.recent), list(self.exchanges), list(self.turns)
        return other.route(text, source, at, began)

    def route(self, text: str, source: str, at: float | None = None,
              began: float | None = None) -> Route:
        """source: "voice" (Appy's mic), "text" (typed), "dummy_ear" (Dummy's mic, forwarded).
        `at`: when the line came in (on the router's clock), if it waited in a queue. `began`: when
        he began saying it, if known."""
        now = self.clock()
        at = now if at is None else at
        if source == "dummy_ear" and self.echo(at):
            return Route("drop", note="Dummy's mic heard Appy talking")
        if source in ("voice", "dummy_ear") and self._duplicate(text, source, at, now):
            return Route("drop", note="the other mic already brought this")
        if source == "text":
            return Route("turn")
        last = self._last_exchange(at if began is None else began, source)
        # only the line right after just a robot's name gets it put in front
        self.exchanges = [(when, who, False) for when, who, _ in self.exchanges]
        stop = stop_target(text)
        if stop and stop_named(text):
            return Route("drop", stop=[stop], note="a stop: straight to the robots")
        stops = [stop] if stop else []
        if self.mode() != "focus":
            return Route("turn", stop=stops)
        # focus: everyone answers to his own name
        if to := addressed(text):
            self.exchanged(to.who, at, to.bare)
            if to.who == "appy":
                return Route("listen" if to.bare else "turn", stop=stops)
            if to.who == "dummy" and source == "dummy_ear":
                return Route("drop", note="focus: Dummy's own ear acts on his name")
            return Route("robot", robot=to.who, line=to.line)
        # nobody named: for whoever the last exchange was with, if that was just now
        who, bare = last or (None, False)
        if who == "appy":
            return Route("turn", stop=stops)
        if stop:  # it went out already: never sent on to a robot as well
            return Route("drop", stop=stops, note="a stop: straight to the robots")
        if who is None:
            return Route("drop", note="focus: nobody named")
        if bare:
            return Route("robot", robot=who, line=f"{CLEAN[who]}, {text}")
        return Route("robot", robot=who, line=text, follow_up=True)
