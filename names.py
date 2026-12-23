"""Who a heard line is addressed to: Appy, Dummy or fifi, each by his own name in the
transcript, and what's left of the line for them."""
import re
from typing import NamedTuple

_LEAD = r"^\W*(?:(?:hey|hi|ok(?:ay)?|yo)[,.!]?\s+)?"  # not "so": "so happy" is a lyric
# what a request to him starts with
_COMMANDS = (r"what|what's|whats|play|skip|pause|stop|next|resume|turn|put|can|could|would|"
             r"will|please|do|does|how|who|why|when|where|tell|make|add|remove|go\s+back|set|"
             r"repeat|shuffle|louder|quieter|volume|lock|switch|thanks|thank")
# "Appy" (and how Whisper spells it) anywhere; "Happy" (a common word in songs) and "Abby"
# only first, before what a request starts with (or "I", as in "I don't like this"), or
# last, after a comma, at the end of a request ("skip it, Happy")
APPY = re.compile(
    rf"\b(?:appy|appie|apy)\b|{_LEAD}(?:happy|abby)[\s,.!:?]+(?:{_COMMANDS}|i|i'm)\b|"
    rf"^\W*(?:{_COMMANDS})\b[^,]*,\s*(?:happy|abby)\W*$",
    re.IGNORECASE,
)


ROBOT_NAMES = {
    "dummy": r"dummy|dummie|dumm(?:e|y)|dumby|dumbie|domi|dami",
    "fifi": r"fifi|fi\s?fi|fee\s?fee|phi\s?phi|fifis|fify",
}
ROBOT = {name: re.compile(rf"\b(?:{words})\b", re.IGNORECASE) for name, words in ROBOT_NAMES.items()}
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


_CLEAN = {"dummy": "Dummy", "fifi": "fifi"}
_GREETINGS = {"hey", "hi", "ok", "okay", "yo"}
_APPY_WORD = re.compile(r"\b(?:appy|appie|apy)\b", re.IGNORECASE)
_HAPPY_WORD = re.compile(r"\b(?:happy|abby)\b", re.IGNORECASE)
_HAPPY_ALONE = re.compile(rf"{_LEAD}(?:happy|abby)\W*$", re.IGNORECASE)
_WORD = re.compile(r"[\w']+")
_EDGE = " \t\n,.!?;:-\u2026"  # what's left hanging where a name was taken out


class Addressed(NamedTuple):
    who: str  # "appy", "dummy" or "fifi"
    line: str  # a robot's starts with his name; Appy's is without his
    bare: bool  # only the name was said, give or take a greeting


def _name_hits(said: str) -> list[tuple[int, int, str]]:
    """(start, end, who) of every name in `said`."""
    hits = [(*m.span(), "appy") for m in _APPY_WORD.finditer(said)]
    # "Happy" and "Abby" only where APPY takes them (the last one in its match), or alone
    for found in [*APPY.finditer(said), *_HAPPY_ALONE.finditer(said)]:
        if words := list(_HAPPY_WORD.finditer(said, *found.span())):
            hits.append((*words[-1].span(), "appy"))
    common = [m.span() for m in _COMMON_DUMMY.finditer(said)]
    for name, rx in ROBOT.items():
        hits += [(*m.span(), name) for m in rx.finditer(said)
                 if not any(a <= m.start() < b for a, b in common)]
    return hits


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
    before, after = text[:start].strip(), text[end:]
    others = (said[:start] + " " + said[end:]).lower()
    bare = all(w in _GREETINGS for w in _WORD.findall(others))
    if who == "appy":
        rest = (before.rstrip(_EDGE), after.lstrip(_EDGE).rstrip())
        line = "" if bare else " ".join(part for part in rest if part)
    elif last and not bare:  # "wave, Dummy": his name moves to the front
        line = f"{_CLEAN[who]}, {before.rstrip(_EDGE)}"
    else:  # what came before his name is dropped
        line = _CLEAN[who] + (after.rstrip() if _WORD.search(after) else "")
    return Addressed(who, line, bare)
