"""Clear requests about the robots, found in code (Gemma skips tool calls the prompt asks for; QA
9 Dec): "wake up Dummy" / "turn Dummy off" / "tell Dummy to pick up the pliers" / "Dummy, up a bit".
tools.forced_call turns them into forced calls, in banter only (in focus Tudor talks to Dummy
himself)."""
import re

_DUMMY = r"(?:dummy|dummie|dumby|dumbie)"
_LEAD = r"^\W*(?:(?:ok(?:ay)?|so|and|hey|yo|alright|right|now|appy|please|can\s+you|could\s+you|would\s+you|go)[,.!]?\s+)*"
_TAIL = r"(?:\W+(?:please|now|appy|sir|boss|for\s+me|again|already|buddy|bud))*\W*$"

_WAKE = re.compile(
    _LEAD + rf"(?:(?:wake|boot|start)\s+(?:up\s+)?{_DUMMY}(?:\s+up)?"
    rf"|(?:power|switch|turn)\s+(?:on|up)\s+{_DUMMY}|(?:power|switch|turn)\s+{_DUMMY}\s+(?:on|up)"
    rf"|{_DUMMY}\W+(?:wake\s+up|get\s+up|rise\s+and\s+shine|time\s+to\s+wake\s+up|turn\s+on|start\s+up)"
    rf"|(?:let'?s\s+)?get\s+{_DUMMY}\s+(?:up|going|started|running))" + _TAIL,
    re.IGNORECASE)
_SLEEP = re.compile(
    _LEAD + rf"(?:(?:turn|switch|power|shut)\s+(?:off|down)\s+{_DUMMY}|(?:turn|switch|power|shut)\s+{_DUMMY}\s+(?:off|down)"
    rf"|put\s+{_DUMMY}\s+to\s+(?:sleep|bed)|send\s+{_DUMMY}\s+to\s+(?:sleep|bed)"
    rf"|{_DUMMY}\W+(?:go\s+to\s+(?:sleep|bed)|bed\s*time|good\s*night|night\s+night|time\s+for\s+bed|power\s+down|shut\s+down))"
    + _TAIL,
    re.IGNORECASE)
_POLITE = r"(?:(?:please|now|just|can\s+you|could\s+you|would\s+you)\s+)*"
# "Dummy, <command>": the comma, or a word that starts one of his commands
_VERBS = (r"pick|grab|take|bring|give|hand|put|place|set|drop|let|release|go|move|come|follow|up|down|left|right|"
          r"higher|lower|raise|lift|turn|rotate|swing|tilt|roll|twist|look|point|straighten|open|close|grip|"
          r"squeeze|clamp|wave|dance|nod|bow|shake|relax|rest|fold|tuck|stand|find|undo|again|repeat|slow|"
          r"faster|full|normal|stop|freeze|stay|hold|good|bad|hello|hi|thanks|thank|say|show|do|yes|no")
# what follows must be one of his commands ("have Dummy and fifi met?", "Dummy, I'm off to lunch"
# are talk, for the model): "to ..." after tell/ask/order, or a command word
_TELL = re.compile(
    _LEAD + rf"(?:(?:tell|ask|order|get)\s+{_DUMMY}\s+to\s+(?P<what>.+?)"
    rf"|(?:tell|ask|order|have|get|make|let)\s+{_DUMMY}\s+{_POLITE}(?P<what2>(?:{_VERBS})\b.*?))\W*$",
    re.IGNORECASE)
_ADDRESS = re.compile(_LEAD + rf"{_DUMMY}\W*{_POLITE}(?P<what>(?:{_VERBS})\b.*?)\W*$", re.IGNORECASE)


# "look at Dummy", "take a look at the arm": how he is, from his own state (QA 12 Dec: Gemma took
# a screenshot 6 of 6 and described the arm from it). Not "look at Dummy's app on my screen"
_LOOK_AT = re.compile(
    _LEAD + r"(?:(?:take|have)\s+a\s+(?:quick\s+|little\s+)?look\s+at|look\s+at|check\s+(?:on|up\s+on))\s+"
    rf"(?:{_DUMMY}|the\s+(?:robot(?:ic)?\s+)?arm|the\s+robot)(?!'s|\w)(?P<rest>.*)$",
    re.IGNORECASE)
_ON_SCREEN = re.compile(r"\b(?:screens?|monitor|window|display|app|tab|laptop|video|photo|picture)\b",
                        re.IGNORECASE)


# Praise, thanks and scolding meant for him (live 13 Dec: "tell dummy i said thank you" and "Dummy,
# you're a good boy" got "I'll tell him" from the model and no call). Not a command word, so _TELL
# and _ADDRESS don't take them; these forms do, and pass on the phrase as his hearing.py knows it.
# Talk about him to Appy ("dummy's a good boy", "is dummy a good boy?") stays talk.
_KIND = (r"(?P<kind>who'?s\s+(?:a|the)\s+good\s+boy|good\s+(?:boy|job|robot)|well\s+done|(?:great|nice)\s+(?:job|work)"
         r"|thank\s+you|thanks(?:\s+a\s+lot)?|bad\s+(?:boy|robot)|naughty|shame\s+on\s+you)")
_FILL = (r"(?:(?:that|i\s+said|i\s+say|we\s+said)\s+)*"
         r"(?:(?:he'?s|he\s+is|you'?re|you\s+are|he\s+did|you\s+did)\s+)?(?:(?:a|such\s+a|really|very|so)\s+)*")
_MINE = r"(?:\s+(?:from|for)\s+me)?"
# "thank you for the pliers", "thanks for bringing it": still a cheer. Never past a clause break or
# an "and/now/then" + a command word: an order may follow ("thanks for the help, now wave": _without_cheer)
_FOR = rf"(?:\W+for\s+(?!me\b)\w(?:(?!\s+(?:and|now|then)\s+(?:to\s+)?(?:{_VERBS})\b)[^,.;:!?])*)?"
# "he did great", "you're stupid" (QA 13 Dec): his hearing knows no such words, so they go as his
# own (praise "good job"; his "no" reaction's insults: a head shake)
_ADV = r"(?:(?:so|really|very|just|totally|such\s+a|a|an)\s+)*"
_WORDS = (rf"(?:(?:he|you)\s+(?:did|was|were)\s+{_ADV}(?P<great>great|amazing|brilliant|awesome|fantastic)"
          rf"|(?:he'?s|he\s+is|you'?re|you\s+are)\s+{_ADV}(?P<rude>stupid|dumb|useless|idiot)|you\s+(?P<rude2>idiot|stupid|dumb))")
_RUDE = {"stupid": "you're stupid", "dumb": "you're dumb", "idiot": "you idiot", "useless": "are you useless"}
_GREAT = ("great", "amazing", "brilliant", "awesome", "fantastic")
_CHEER = [
    re.compile(_LEAD + rf"(?:tell|let)\s+{_DUMMY}(?:\s+know)?\s+{_FILL}{_KIND}{_MINE}{_FOR}" + _TAIL, re.IGNORECASE),
    re.compile(_LEAD + rf"say\s+{_KIND}\s+to\s+{_DUMMY}{_MINE}{_FOR}" + _TAIL, re.IGNORECASE),
    re.compile(_LEAD + rf"{_DUMMY}\W+{_FILL}{_KIND}{_FOR}" + _TAIL, re.IGNORECASE),
    re.compile(_LEAD + rf"{_KIND}\W+{_DUMMY}{_FOR}" + _TAIL, re.IGNORECASE),
    re.compile(_LEAD + rf"(?:tell|let)\s+{_DUMMY}(?:\s+know)?\s+(?:(?:that|i\s+said)\s+)*{_WORDS}{_MINE}" + _TAIL,
               re.IGNORECASE),
    re.compile(_LEAD + rf"{_DUMMY}\W+{_WORDS}" + _TAIL, re.IGNORECASE),
    re.compile(_LEAD + rf"{_WORDS}\W+{_DUMMY}" + _TAIL, re.IGNORECASE),
]
_THANK = re.compile(_LEAD + rf"thank\s+{_DUMMY}{_MINE}{_FOR}" + _TAIL, re.IGNORECASE)
# "tell him 'Dummy, who's a good boy'": only when the quote itself is for Dummy ("him" could be anyone)
_QUOTED = re.compile(_LEAD + r"tell\s+(?:him|it)\s+[\"'](?P<quote>.+)[\"']\W*$", re.IGNORECASE)
# What goes out for a cheer (his hearing.py praise, thanks, scold and "no" lists): his reaction, not a
# job of Tudor's (robots.Robots.tool_dummy)
CHEERS = {"who's a good boy", "good boy", "good job", "good robot", "well done", "thank you", "thanks",
          "thanks a lot", "bad boy", "bad robot", "naughty", "shame on you", *_RUDE.values()}
# Their words, which a stop may come with and still be one ("Dummy, stop, you idiot": robots.router)
CHEER_WORDS = frozenset(w for p in (*CHEERS, "great nice job work such", *_GREAT)
                        for w in re.findall(r"[a-z']+", p)) - {"are", "who's"}

# A cheer said with an order (QA 13 Dec: "dummy wave, good boy" went out whole, unknown to him;
# "dummy pick up the pliers, thanks" picked "pliers thanks"): the order goes alone
_CHEER_AFTER = re.compile(rf"^(?P<order>.*?\w)(?P<sep>\W*)\s+(?:(?:and|now)\s+)?{_FILL}{_KIND}(?:\W+{_DUMMY})?{_FOR}"
                          + _TAIL, re.IGNORECASE)
_ANY_KIND = _KIND.replace("?P<kind>", "?:")
_CHEER_BEFORE = re.compile(_LEAD + rf"(?:{_DUMMY}\W+{_FILL}{_ANY_KIND}|{_ANY_KIND}\W+{_DUMMY})\W+"
                           rf"(?:(?:and|now|then|so)\W+)*(?P<order>\w.*)$", re.IGNORECASE)
# Where a cheer may end and an order start: a clause break, or "and/now/then" ("tell dummy thanks for
# the pliers and to put them back")
_BREAK = re.compile(r"[,.;:!?]+\s*|\s+(?=(?:and|now|then)\b)", re.IGNORECASE)
_JOIN = re.compile(r"^(?:(?:and|now|then|so|also|to|please)\W+)*", re.IGNORECASE)
# Talk after a thanks, not an order (verify 13 Dec: "thanks dummy, no need" went as dummy("no need"))
_JUST_TALK = re.compile(r"^(?:no|nope|yes|yeah|ok(?:ay)?|let'?s|let\s+(?:me|us)|that'?s\s+(?:all|it|enough)"
                        r"|never\s*mind|not\s+now)\b", re.IGNORECASE)
# ...but not one the order is about ("dummy, say thank you", "dummy, do a good job"), unless a comma
# or a full stop parts them
_TAKES_IT = {"say", "said", "do", "show", "a", "an", "the", "such", "so", "very", "really", "being", "be",
             "is", "are", "was", "he's", "you're", "how", "what", "tell"}


def _cheer(said: str) -> str | None:
    """The phrase Dummy knows for praise, thanks or scolding meant for him, or None."""
    if _THANK.match(said):
        return "thank you"
    for form in _CHEER:
        if m := form.match(said):
            if words := m.groupdict():
                if words.get("great"):
                    return "good job"
                if rude := (words.get("rude") or words.get("rude2")):
                    return _RUDE[rude.lower()]
            kind = " ".join(m["kind"].lower().split())
            if kind.startswith("who"):
                return "who's a good boy"
            return "good job" if kind in ("great job", "nice job", "great work", "nice work") else kind
    return None


def _without_cheer(said: str) -> tuple[str, dict] | None:
    """The order in a line that also cheers him ("dummy wave, good boy"), or None. A cheer with
    talk after it ("thanks dummy, no need") is the cheer alone."""
    for b in _BREAK.finditer(said):  # "<cheer>, <order>": "thank you dummy for the help, now wave"
        if not (cheer := _cheer(said[:b.start()])) or not (rest := _JOIN.sub("", said[b.end():]).strip()):
            continue
        if _JUST_TALK.match(rest):
            return "dummy", {"say": cheer}
        if req := robot_request(f"Dummy, {rest}", cheers=False):
            return req
    if (m := _CHEER_AFTER.match(said)) and (m["sep"].strip() or m["order"].lower().split()[-1] not in _TAKES_IT):
        if req := robot_request(m["order"], cheers=False):
            return req
    if (m := _CHEER_BEFORE.match(said)) and not _JUST_TALK.match(m["order"]):
        return robot_request(f"Dummy, {m['order']}", cheers=False)
    return None


def is_cheer(say: str) -> bool:
    """Whether `say` (what goes to Dummy) is a cheer of Tudor's: his reaction, never a job."""
    return " ".join(say.replace("’", "'").lower().strip(" ,.!?").split()) in CHEERS


def said_to_dummy(say: str) -> str:
    """What the dummy tool passes on, as his hearing knows it: the model's "you did great" is "good
    job", its "pick up the pliers, thanks" the order alone. Anything else as it is."""
    req = robot_request(f"Dummy, {say}")
    return req[1]["say"] if req and req[0] == "dummy" else say


_CHATTY = re.compile(r"\bchatt(?:y|iness|er)\b", re.IGNORECASE)
_CHATTY_QUESTION = re.compile(r"^\s*(?:(?:appy|hey)\W+)?(?:are|is|was|were|what|why|how|do|does|did)\b|\?\s*$",
                              re.IGNORECASE)
_CHATTY_MAX = re.compile(r"\b(?:max(?:imum|ed)?|full|all\s+the\s+way|crank\w*|highest|turn\w*\s+(?:it\s+|the\s+\w+\s+)?up)\b",
                         re.IGNORECASE)
_CHATTY_OFF = re.compile(r"\b(?:off|normal|stop\w*|disable\w*|enough|no\s+more|quiet\w*|down)\b",
                         re.IGNORECASE)
_CHATTY_ON = re.compile(r"\b(?:on|enable\w*|start\w*|be|go|switch\w*|mode)\b", re.IGNORECASE)


def chatty_request(text: str) -> str | None:
    """The chatty level ("max", "test" or "off") Tudor asks Appy for, or None (a question about it,
    or chatty not as a mode: "you're chatty today")."""
    said = text.replace("’", "'").strip()
    if not _CHATTY.search(said) or _CHATTY_QUESTION.search(said):
        return None
    if _CHATTY_MAX.search(said):
        return "max"
    if _CHATTY_OFF.search(said):
        return "off"
    if _CHATTY_ON.search(said):
        return "test"
    return None


def robot_request(text: str, cheers: bool = True) -> tuple[str, dict] | None:
    """(tool, args) for a clear request about Dummy, or None. cheers=False: orders only (no praise,
    thanks or scolding)."""
    said = text.replace("’", "'").strip()
    if m := _QUOTED.match(said):
        return robot_request(m["quote"], cheers)
    if cheers and (req := _without_cheer(said)):
        return req
    if cheers and (cheer := _cheer(said)):
        return "dummy", {"say": cheer}
    if (m := _LOOK_AT.match(said)) and not _ON_SCREEN.search(m["rest"]):
        return "robot_status", {"robot": "dummy"}
    if _SLEEP.match(said):
        return "dummy_power", {"on": False}
    if _WAKE.match(said):
        return "dummy_power", {"on": True}
    if m := (_TELL.match(said) or _ADDRESS.match(said)):
        what = (m.group("what") or m.groupdict().get("what2") or "").strip(" ,.!?")
        if what:
            return "dummy", {"say": what}
    return None


# Tudor saying Dummy is at rest: the only thing that lets bedtime cut his power with his app closed
# (16 Dec replay: Gemma set tudor_says_parked on "you can turn him off for now", 3 runs of 4)
_AT_REST = r"(?:parked|limp|resting|at\s+rest|relaxed|lying\s+down|folded(?:\s+up)?)"
_SAYS_PARKED = re.compile(rf"\b{_AT_REST}\b", re.IGNORECASE)
_NOT_PARKED = re.compile(
    rf"(?:\bnot|n't|\bnever|\bno\s+longer)\s+(?:(?:yet|really|fully|quite|completely|properly)\s+)?{_AT_REST}\b",
    re.IGNORECASE)


def says_parked(text: str) -> bool:
    """Whether Tudor's line says Dummy is parked or limp ("he's parked", "he's limp"), and not
    the opposite ("he isn't parked yet")."""
    text = str(text or "").replace("’", "'")
    return bool(_SAYS_PARKED.search(text)) and not _NOT_PARKED.search(text)
