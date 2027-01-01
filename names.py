"""Who a heard line is addressed to: Appy, Dummy or fifi, each by his own name in the
transcript, and what's left of the line for them."""
import re
from typing import NamedTuple

_LEAD = r"^\W*(?:(?:hey|hi|ok(?:ay)?|yo)[,.!]?\s+)?"  # not "so": "so happy" is a lyric
# what a request to him starts with
_COMMANDS = (r"what|what's|whats|play|skip|pause|stop|next|resume|turn|put|can|could|would|"
             r"will|please|do|does|how|who|why|when|where|tell|make|add|remove|go\s+back|set|"
             r"repeat|shuffle|louder|quieter|volume|lock|switch|thanks|thank")
# "go to banter mode", also after "Happy" (live, 23 Dec: "Appy, go into banter mode" heard as
# "Happy going to banter mode."); not "Happy go lucky"
_GO = r"go(?:ing)?\s+(?:back\s+)?(?:in)?to"
# ...but sung, it may well be a lyric ("happy going to see you"): while the mic hears the music,
# "Happy go(ing) to" is Appy only when a mode follows ("go back" counted before, and still does)
HAPPY_GO_SUNG = re.compile(
    rf"{_LEAD}(?:happy|abby)[\s,.!:?]+(?:going\s+(?:back\s+)?|go\s+)(?:in)?to\b(?![^.!?]*\bmode\b)",
    re.IGNORECASE)
# "Appy" (and how Whisper spells it) anywhere; "Happy" (a common word in songs) and "Abby"
# only first, before what a request starts with (or "I", as in "I don't like this"), or
# last, after a comma, at the end of a request ("skip it, Happy")
APPY = re.compile(
    rf"\b(?:appy|appie|apy)\b|{_LEAD}(?:happy|abby)[\s,.!:?]+(?:{_COMMANDS}|{_GO}|i|i'm)\b|"
    rf"^\W*(?:{_COMMANDS})\b[^,]*,\s*(?:happy|abby)\W*$",
    re.IGNORECASE,
)

# "Appy, play something from the eighties" heard as "Happy place, something from the 80s." (1 Jan 2027,
# three times, each with the comma). Only first, with that comma and something after it: "happy place
# to be", "my happy place, really" and "Happy place." are English
_HAPPY_PLACE = re.compile(rf"(?P<lead>{_LEAD})happy\s+place,\s*(?=\w)", re.IGNORECASE)


def as_meant(text: str) -> str:
    """`text` with what's only ever a misheard "Appy, play" put right."""
    return _HAPPY_PLACE.sub(lambda m: f"{m['lead']}Appy, play ", text)


ROBOT_NAMES = {
    "dummy": r"dummy|dummie|dumm(?:e|y)|dumby|dumbie|domi|dami",
    "fifi": r"fifi|fi\s?fi|fee\s?fee|phi\s?phi|fifis|fify",
}
ROBOT = {name: re.compile(rf"\b(?:{words})\b", re.IGNORECASE) for name, words in ROBOT_NAMES.items()}
# "Do me" is Whisper's "Dummy" (live, 23 Dec: "Dummy, move up" heard as "Do me move up."), but it's
# plain English too: only first in a line, right before a command of his (robots/intents.py, his
# hearing.py). Not "right", "good", "a": "do me right", "do me good", "do me a favour"; nor "open",
# "find", "go", "come": "do me open the window", "do me find out what time it is", "do me, go on"
_DO_ME_BEFORE = (r"move|follow|turn|rotate|swing|tilt|roll|twist|straighten|up|down|left|higher|"
                 r"lower|raise|lift|close|grip|squeeze|clamp|release|pick|grab|bring|point|"
                 r"wave|nod|bow|shake|dance|stop|stay|freeze|halt|hold\s+it|home|relax|rest|wake|undo")
DO_ME = re.compile(rf"(?P<lead>{_LEAD})(?P<name>do\s+me)(?=[\s,.!:?]+(?:{_DO_ME_BEFORE})\b)",
                   re.IGNORECASE)
DO_ME_FIRST = re.compile(rf"{_LEAD}do\s+me\b", re.IGNORECASE)  # for stops, whatever follows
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


def without_common_dummy(text: str) -> str:
    """`text` without "dummy" the common word ("a dummy variable", "crash-test dummy")."""
    return _COMMON_DUMMY.sub(" ", text)


CLEAN = {"dummy": "Dummy", "fifi": "fifi"}
_GREETINGS = {"hey", "hi", "ok", "okay", "yo"}
# before a robot's name, these only pass the line on to him ("tell Dummy to", "can you")
_RELAY = _GREETINGS | {"so", "please", "tell", "ask", "make", "get", "let", "can", "could", "you"}
_APPY_WORD = re.compile(r"\b(?:appy|appie|apy)\b", re.IGNORECASE)
_HAPPY_WORD = re.compile(r"\b(?:happy|abby)\b", re.IGNORECASE)
_HAPPY_ALONE = re.compile(rf"{_LEAD}(?:happy|abby)\W*$", re.IGNORECASE)
_WORD = re.compile(r"[\w']+")
_EDGE = " \t\n,.!?;:-\u2026"  # what's left hanging where a name was taken out
# the same after the name, where a "-" or "." may be a number's ("-30", "- 30", ".5")
_LEFT = re.compile(r"(?:[\s,!?;:\u2026]|\.{2,}|(?!(?:-\s*)?\.?\d)[-.])*")
_HYPHEN_BEFORE = re.compile(r"[^\W\d]-$")
_HYPHEN_AFTER = re.compile(r"-[^\W\d]")


class Addressed(NamedTuple):
    who: str  # "appy", "dummy" or "fifi"
    line: str  # a robot's starts with his name; Appy's is without his
    bare: bool  # only the name was said, give or take a greeting


def _name_hits(said: str) -> list[tuple[int, int, str]]:
    """(start, end, who) of every name in `said`; one in a compound ("dummy-proof") isn't one."""
    hits = [(*m.span(), "appy") for m in _APPY_WORD.finditer(said)]
    # "Happy" and "Abby" only where APPY takes them (the last one in its match), or alone
    for found in [*APPY.finditer(said), *_HAPPY_ALONE.finditer(said)]:
        if words := list(_HAPPY_WORD.finditer(said, *found.span())):
            hits.append((*words[-1].span(), "appy"))
    if found := DO_ME.match(said):
        hits.append((*found.span("name"), "dummy"))
    common = [m.span() for m in _COMMON_DUMMY.finditer(said)]
    for name, rx in ROBOT.items():
        hits += [(*m.span(), name) for m in rx.finditer(said)
                 if not any(a <= m.start() < b for a, b in common)]
    return [(start, end, who) for start, end, who in hits
            if not (_HYPHEN_BEFORE.search(said, 0, start) or _HYPHEN_AFTER.match(said, end))]


def addressed(text: str) -> Addressed | None:
    """Who `text` is for: the earliest name that is one of its first three words or its last
    word, or None."""
    said = text.replace("\u2019", "'")  # same length: positions hold in `text`
    words = [m.span() for m in _WORD.finditer(said)]
    for start, end, who in sorted(_name_hits(said)):
        first = sum(e <= start for _, e in words) < 3
        last = not any(s >= end for s, _ in words)
        if first or last:
            break
    else:
        return None
    before, after = text[:start].strip().rstrip(_EDGE), text[end:].rstrip()
    others = (said[:start] + " " + said[end:]).lower()
    bare = all(w in _GREETINGS for w in _WORD.findall(others))
    # words before his name that go with it
    lead = _GREETINGS if who == "appy" else _RELAY
    if all(w in lead for w in _WORD.findall(said[:start].lower())):
        before = ""
    following = after[_LEFT.match(after).end():]
    if who == "appy":
        line = "" if bare else " ".join(part for part in (before, following) if part)
    else:
        name = CLEAN[who]
        rest = " ".join(part for part in (before, following) if part)
        if after.startswith(("'", "\u2019")):  # "Dummy's arm": the name can't be taken out of it
            line = f"{name}, {text.strip()}" if before else name + after
        else:
            line = f"{name}, {rest}" if _WORD.search(rest) else name
    return Addressed(who, line, bare)
