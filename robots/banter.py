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
- "appy_praise": a grudging compliment, or his thanks. Every one goes (PRAISE_GAP_S is kept for the
  chatty values).
- "appy_about": anything else Appy says about him. Dummy only tilts his head at it, and only DUMMY
  builds that know the intent take it as talk: it goes only to one whose /appy/state lists it in
  "talk_intents" (robots.Robots._after_reply); an older one would act on a command phrase in it.
A line is about him when it names him ("dummy" the common word doesn't: robots.router), or (on
Tudor's own turn about Dummy) says "he", or is a dig. On a robot turn (a job's result) plain talk
isn't sent: a head tilt at every finished job is noise. A line holding an order is never plain talk
(an order of Appy's too soon): it goes as an order, a dig or praise, or not at all. Nothing goes on
a turn that passed a request of Tudor's on: what Appy says then is about Tudor's request.

Found in code (Gemma doesn't tag its own lines). The wording is the model's; `hint()` is the
framing it gets on turns that are about Dummy.
"""
import re
import time
from typing import Callable

from robots.intents import robot_request
from robots.router import without_common_dummy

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
# "max" (Tudor asks Appy for it, to debug Dummy's life): a dig invited on every turn about him, even
# right after his report; his own orders 10 s apart (Dummy's own brakes are his). The same rules.
MAX_TEASE_GAP_S = 0.0
MAX_OWN_GAP_S = 10.0
MAX_PRAISE_GAP_S = 0.0
MAX_NO_TEASE_AFTER_REPORT_S = 0.0
# the gaps by chatty level: (tease, own, praise, no tease after a report)
GAPS = {"off": (TEASE_GAP_S, OWN_GAP_S, PRAISE_GAP_S, NO_TEASE_AFTER_REPORT_S),
        "test": (CHATTY_TEASE_GAP_S, CHATTY_OWN_GAP_S, CHATTY_PRAISE_GAP_S, CHATTY_NO_TEASE_AFTER_REPORT_S),
        "max": (MAX_TEASE_GAP_S, MAX_OWN_GAP_S, MAX_PRAISE_GAP_S, MAX_NO_TEASE_AFTER_REPORT_S)}

_NAME = r"(?:dummy|dummie|dumby|dumbie)"
_DUMMY = re.compile(rf"\b{_NAME}\b", re.IGNORECASE)
_HE = re.compile(r"\b(?:he|him|his|himself)\b", re.IGNORECASE)
# A dig: the puppy words, or an everyday word only in a dig's frame (QA 13 Dec: "Dummy's fetching
# the pliers", "stay on his perch", "the stick of glue", "the dim corner" went as digs, and took his
# grudge from 0.2 to 1.0 in four plain lines)
_TEASE = re.compile(
    r"\b(?:pupp(?:y|ies)|pup|retriever|dog(?:gy|go)|good\s+(?:boy|dog|doggy|pup)|bad\s+(?:boy|robot)|naughty|shame\s+on\s+(?:you|him)|"
    r"woof|leash|squirrel|walkies|over-?eager|clumsy|goofball|dimwit|dim\s+bulb|toaster|tin\s+can|"
    r"bucket\s+of\s+bolts|scrap\s*(?:heap|yard|metal)|(?:pile|bag|lump|heap)\s+of\s+scrap|bless\s+him|roll\s+over|play\s+fetch|"
    r"(?:a\s+bit|bit|so|rather|pretty|quite|a\s+little)\s+dim|"
    r"(?:wag(?:s|ged|ging)?|chas(?:e|es|ed|ing))\s+(?:his|your|its)\s+(?:own\s+)?tail|"
    r"(?:expect|want|earn|deserve|get)\w*\s+(?:a\s+|some\s+|his\s+|more\s+)?treats?|"
    r"give\s+(?:him|you|dummy)\s+(?:a\s+|some\s+|his\s+)?treats?|"
    r"(?:throw|fetch|chase)\w*\s+(?:(?:him|you|dummy)\s+)?(?:a|the|his|new)\s+(?:new\s+)?stick|"
    r"stick\s+to\s+(?:chase|fetch)|"
    r"(?:like|such|what)\s+an?\s+(?:\w+\s+)?(?:dog|mutt|pet)|"
    # backhanded (live 14 Dec: these went as plain talk, so he only tilted his head): a "glorified"
    # thing, "nothing but a", "a lot of personality for something...", trading his zeal for
    # precision, "as if he understands", "not exactly a genius"
    r"glorified|(?:nothing\s+but|little\s+more\s+than|no\s+more\s+than|mostly\s+just)\s+an?\s+\w+|"
    r"(?:personality|attitude|confidence|ego)\s+for\s+(?:just\s+|only\s+)?(?:something|someone|five|5|"
    r"some\s+servos|an?\s+(?:pile|bunch|handful|few|robot|arm|machine|lamp))|"
    r"(?:trade|swap)\w*\s+(?:\w+\s+){0,5}for\s+(?:some|a\s+bit\s+of|a\s+little|more)\s+"
    r"(?:precision|accuracy|brains|sense|competence|skill)|"
    r"as\s+if\s+(?:he|you)\s+(?:actually\s+|really\s+)?(?:understands?|knows?|gets?|follows?|has\s+a\s+clue)|"
    r"pretend\w*\s+to\s+(?:understand|follow|listen|know)|"
    r"not\s+exactly\s+(?:a\s+)?(?:genius|brilliant|bright|subtle|graceful|precise)|"
    rf"{_NAME}\W+(?:sit|stay|fetch|heel|speak)(?=\W*(?:$|[.!?]))|(?:sit|stay|fetch|heel)\W+{_NAME})\b",
    re.IGNORECASE | re.MULTILINE)
_PRAISE = re.compile(
    r"\b(?:not\s+bad|nice\s+(?:work|job|one)|good\s+(?:job|work)|well\s+done|impressive|nailed\s+it|"
    r"smooth|credit|proud|not\s+too\s+shabby|great\s+(?:job|work)|i'?ll\s+give\s+(?:him|you)\s+that|"
    rf"show-?off|fair\s+play|(?:thanks|thank\s+you)(?:\s+a\s+lot)?\W+{_NAME}|{_NAME}\W+(?:thanks|thank\s+you))\b",
    re.IGNORECASE)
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
    def __init__(self, clock: Callable[[], float] = time.monotonic, chatty: bool | str = False):
        self.clock = clock
        self.set_level("test" if chatty is True else chatty or "off")
        never = float("-inf")
        self.last = {"appy_tease": never, "appy_own": never, "appy_praise": never}
        self.last_report = never

    def set_level(self, level: str) -> None:
        """The chatty level's gaps (GAPS): "off", "test" or "max"."""
        self.tease_gap, self.own_gap, self.praise_gap, self.after_report = GAPS[level]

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

    @staticmethod
    def kind_of(reply: str) -> str | None:
        """"appy_tease" or "appy_praise" for a line, else None; no gaps, nothing used up (a rally's
        answer: robots.Robots._after_reply)."""
        said = without_common_dummy((reply or "").replace("’", "'"))
        return "appy_tease" if _TEASE.search(said) else "appy_praise" if _PRAISE.search(said) else None

    def tag(self, reply: str, tudor_asked: bool = False, about_turn: bool = False,
            robot_turn: bool = False) -> tuple[str, str] | None:
        """(intent, text) for Dummy, or None: what Appy's line `reply` is to him.
        `tudor_asked`: this turn passed on a request of Tudor's: nothing (what Appy says of it is
        Tudor's request said back, "Told Dummy he's a good boy, sir.", not a dig of Appy's).
        `about_turn`: Tudor's line was about Dummy, so "he" in the reply is him.
        `robot_turn`: the turn answers a robot job's result (plain talk isn't sent)."""
        reply = (reply or "").strip()
        if not reply or tudor_asked:
            return None
        said = without_common_dummy(reply.replace("’", "'"))
        named = bool(_DUMMY.search(said))
        if not (named or about_turn):
            return None
        now = self.clock()
        if (order := gesture_order(said)) and now - self.last["appy_own"] >= self.own_gap:
            self.last["appy_own"] = now
            return "appy_own", order
        if _TEASE.search(said):  # on a turn about him, a dig is about him, "he" or not
            if now - self.last_report < self.after_report:
                return None  # a dig in reply to his report: no bickering loop
            self.last["appy_tease"] = now
            return "appy_tease", reply
        if not (named or _HE.search(said)):
            return None  # an answer to Tudor ("Yes.", "Sunny, 12 degrees, sir."), not about him
        if _PRAISE.search(said):
            self.last["appy_praise"] = now
            return "appy_praise", reply
        # a job's result, or an order (Tudor's, or one of Appy's too soon): never plain talk. His
        # praise, thanks or a scold from Appy ("Thanks, Dummy.") isn't an order
        if robot_turn or any(robot_request(x, cheers=False) for x in _sentences(said)):
            return None
        return "appy_about", reply
