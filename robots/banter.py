"""Appy and Dummy: what Appy's own lines mean to Dummy (agreed with Dummy's personality session,
12 Dec; Dummy: life.py, docs/APPY.md).

After Appy has said a line in banter, `Banter.tag(reply)` says whether Dummy should hear it as Appy's
own, and how (sent with POST /appy/say and its intent; the text is the line as said, but an order
goes as Dummy's own phrase for it):
- "appy_own": Appy orders Dummy about, as a joke ("Dummy, give us a wave, good boy"). Only a
  gesture (wave, nod, bow, shake, dance), never a pick, a carry or a move: Appy doesn't decide on
  its own to send the arm at something with Tudor's hands near it. Never for what Tudor asked
  (that went as "tudor_asked"). At most one per OWN_GAP_S.
- "appy_tease": a dig at Dummy (a puppy, a golden retriever). Every one he says goes (Tudor, 13 Dec:
  Dummy reacts to what Appy says about him, digs most of all), but none within
  NO_TEASE_AFTER_REPORT_S of a Dummy "report" (no bickering loop). TEASE_GAP_S only decides whether
  the hint invites a dig; Dummy keeps his own brake (one comeback a minute).
- "appy_praise": a grudging compliment. Every one goes (PRAISE_GAP_S is kept for the chatty values).
- "appy_about": anything else Appy says about him. Dummy only tilts his head at it, and only DUMMY
  builds that know the intent take it as talk: never send it to an older one (it would act on a
  command phrase in it).
A line is about him when it names him, or (on Tudor's own turn about Dummy) says "he". On a robot
turn (a job's result) plain talk isn't sent: a head tilt at every finished job is noise. A line
holding an order is never plain talk (Tudor's own request said back, or an order of Appy's too
soon): it goes as an order, a dig or praise, or not at all.

Found in code (Gemma doesn't tag its own lines). The wording is the model's; `hint()` is the
framing it gets on turns that are about Dummy.
"""
import re
import time
from typing import Callable

from robots.intents import robot_request

TEASE_GAP_S = 15 * 60.0
OWN_GAP_S = 30 * 60.0
PRAISE_GAP_S = 60 * 60.0
NO_TEASE_AFTER_REPORT_S = 120.0
# APPY_ROBOTS_CHATTY=1 (testing: watch Appy and Dummy interact without waiting an hour). Only the
# gaps shrink: what may be sent (gestures only as Appy's own orders, never in focus, never
# answering a report) is the same.
CHATTY_TEASE_GAP_S = 45.0
CHATTY_OWN_GAP_S = 60.0
CHATTY_PRAISE_GAP_S = 60.0
CHATTY_NO_TEASE_AFTER_REPORT_S = 10.0

_DUMMY = re.compile(r"\b(?:dummy|dummie|dumby|dumbie)\b", re.IGNORECASE)
_TEASE = re.compile(
    r"\b(?:pupp(?:y|ies)|pup|retriever|dog(?:gy|go)?|good\s+boy|fetch(?:ing)?|tail|woof|bark(?:ing)?|"
    r"leash|treats?|squirrel|stick|walkies|over-?eager|clumsy|goofball|dim|toaster|tin\s+can|"
    r"bucket\s+of\s+bolts|scrap|bless\s+him|sit|stay|roll\s+over)\b", re.IGNORECASE)
_PRAISE = re.compile(
    r"\b(?:not\s+bad|nice\s+(?:work|job|one)|good\s+(?:job|work)|well\s+done|impressive|nailed\s+it|"
    r"smooth|credit|proud|not\s+too\s+shabby|great\s+(?:job|work)|i'?ll\s+give\s+(?:him|you)\s+that|"
    r"show-?off|fair\s+play)\b", re.IGNORECASE)
_GESTURE = re.compile(r"^(?:give\s+(?:us|me|him|tudor)\s+a\s+|do\s+(?:a|your|the)\s+(?:little\s+)?|take\s+a\s+)?"
                      r"(?P<g>wave|bow|dance)\b", re.IGNORECASE)
# Dummy's matcher takes only his own short phrases ("Dummy, wave at Tudor, good boy" is unknown to
# it), so an order goes as his phrase for that gesture. Nod and shake have none that is safe ("Dummy,
# nod" is heard as "cancel").
_PHRASE = {"wave": "Dummy, wave", "bow": "Dummy, take a bow", "dance": "Dummy, dance"}
_SENTENCE = re.compile(r"[^.!?]+[.!?]*")

HINT = ("About Dummy, the robot arm on the workbench: honestly, you'd rather have another robot. You "
        "find him an overeager puppy (a golden retriever with servos) and you underestimate him, but "
        "underneath you're fond of him: teasing friends.")


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE.findall(text.replace("’", "'")) if s.strip()]


def gesture_order(text: str) -> str | None:
    """Dummy's own phrase for the gesture `text` orders him to do ("Dummy, give us a wave, good boy"
    -> "Dummy, wave"), or None. A pick, a carry or a move is never one."""
    for s in _sentences(text):
        req = robot_request(s)
        if req and req[0] == "dummy" and (m := _GESTURE.match(req[1]["say"])):
            return _PHRASE[m.group("g").lower()]
    return None


class Banter:
    def __init__(self, clock: Callable[[], float] = time.monotonic, chatty: bool = False):
        self.clock = clock
        self.tease_gap, self.own_gap, self.praise_gap, self.after_report = (
            (CHATTY_TEASE_GAP_S, CHATTY_OWN_GAP_S, CHATTY_PRAISE_GAP_S, CHATTY_NO_TEASE_AFTER_REPORT_S)
            if chatty else (TEASE_GAP_S, OWN_GAP_S, PRAISE_GAP_S, NO_TEASE_AFTER_REPORT_S))
        never = float("-inf")
        self.last = {"appy_tease": never, "appy_own": never, "appy_praise": never}
        self.last_report = never

    def report_came(self) -> None:
        """Dummy sent a "report": no tease for NO_TEASE_AFTER_REPORT_S (said or not)."""
        self.last_report = self.clock()

    def tease_ok(self) -> bool:
        now = self.clock()
        return (now - self.last["appy_tease"] >= self.tease_gap
                and now - self.last_report >= self.after_report)

    def hint(self) -> str:
        """The framing for a turn about Dummy, with whether a dig is welcome right now."""
        return HINT + (" A light dig at him is fine." if self.tease_ok() else
                       " Don't tease him this time.")

    def tag(self, reply: str, tudor_asked: bool = False, about_turn: bool = False,
            robot_turn: bool = False) -> tuple[str, str] | None:
        """(intent, text) for Dummy, or None: what Appy's line `reply` is to him.
        `tudor_asked`: this turn passed on a request of Tudor's (no appy_own on top of it).
        `about_turn`: Tudor's line was about Dummy, so "he" in the reply is him.
        `robot_turn`: the turn answers a robot job's result (plain talk isn't sent)."""
        reply = (reply or "").strip()
        if not reply or not (_DUMMY.search(reply) or about_turn):
            return None
        now = self.clock()
        if (not tudor_asked and (order := gesture_order(reply))
                and now - self.last["appy_own"] >= self.own_gap):
            self.last["appy_own"] = now
            return "appy_own", order
        if _TEASE.search(reply):
            if now - self.last_report < self.after_report:
                return None  # a dig in reply to his report: no bickering loop
            self.last["appy_tease"] = now
            return "appy_tease", reply
        if _PRAISE.search(reply):
            self.last["appy_praise"] = now
            return "appy_praise", reply
        if robot_turn or any(robot_request(x) for x in _sentences(reply)):
            return None  # a job's result, or an order (Tudor's, or one of Appy's too soon): never plain talk
        return "appy_about", reply
