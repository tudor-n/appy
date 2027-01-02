"""What Tudor says to Fifi by name in focus mode, as far as Appy can do it for her: what he put in
her or took out. No model call, so only whole lines that can't be anything else; in banter the
model reads them (the fifi_load tool)."""
import re

from names import ROBOT
from robots.fifi import UNSURE

# what he builds into her isn't something she carries: "I put a new battery in Fifi"
_PARTS = re.compile(r"\b(?:batter(?:y|ies)|motors?|wheels?|screens?|displays?|firmware|servos?|sensors?|"
                    r"code|cables?|wir(?:es?|ing)|parts?|speakers?|antennas?|tires?|chip)\b", re.IGNORECASE)
_NAME = ROBOT["fifi"].pattern
_GREETED = re.compile(rf"^\W*(?:(?:hey|hi|ok(?:ay)?|yo)[\s,.!]+)?{_NAME}[\s,.!:]+", re.IGNORECASE)
_LAST = re.compile(rf"[\s,]+{_NAME}\W*$", re.IGNORECASE)
_HER = rf"(?:{_NAME}|you|her)"
_IN = rf"(?:in|into|inside)(?:\s+{_HER})?"
_OUT = rf"(?:out(?:\s+of)?|from)(?:\s+{_HER})?"


def _clause(n: int) -> str:
    return (rf"(?:put\s+(?P<in{n}>.+?)\s+{_IN}|put\s+in\s+(?P<in{n}b>.+?)|"
            rf"(?:took|taken)\s+(?P<out{n}>.+?)\s+{_OUT}|(?:took|taken)\s+out\s+(?P<out{n}b>.+?))")


_I = r"I(?:\s+have|'ve)?(?:\s+(?:just|also))?"
_LINE = re.compile(rf"^{_I}\s+{_clause(1)}(?:\s*,?\s*and\s+(?:{_I}\s+)?{_clause(2)})?$", re.IGNORECASE)
_SPLIT = re.compile(r"\s*,\s*(?:and\s+)?|\s+and\s+", re.IGNORECASE)
_ARTICLE = re.compile(r"^(?:my|the|an?|some|another|one)\s+", re.IGNORECASE)
_WHAT = re.compile(r"^(?:it|this|that|them|these|those|something|stuff|things?)$", re.IGNORECASE)
# ...and neither is an amount, his work, a second thing that wasn't split off ("the pen in and the
# ruler in"), or "a new ...", which is built in
_NOT_A_THING = re.compile(r"^(?:both|all|everything|nothing|none|one|two|three|a few|(?:it|them) all|all of .+|no\s.+|"
                          r"a\s+new\s.+|.*\b(?:work|effort|hours?|minutes?|time|money|love|put|took|taken|in|on|into)\b.*)$",
                          re.IGNORECASE)
_ALL_OUT = re.compile(r"^(?:everything|(?:it|them) all|all of (?:it|them|that))$", re.IGNORECASE)
_BACK = re.compile(r"\s+back$", re.IGNORECASE)
_MAYBE = re.compile(r"\bI(?:'ve)?\b.*\b(?:put|took|taken)\b", re.IGNORECASE)
_OUT_OF_REACH = re.compile(r"isn't answering")


def load_line(text: str) -> tuple[list[str], list[str]] | None:
    """(put in, taken out) when `text` names Fifi and only says what he put in her or took out,
    else None: a question, a plan, a part of hers, "it"."""
    said = text.replace("’", "'").strip()
    if not ROBOT["fifi"].search(said) or "?" in said or _PARTS.search(said):
        return None
    said = _LAST.sub("", _GREETED.sub("", said)) if not re.search(
        rf"\b(?:in|into|inside|of|from)\s+{_NAME}\W*$", said, re.IGNORECASE) else _GREETED.sub("", said)
    if not (m := _LINE.match(said.strip(" .,!"))):
        return None
    got = {"in": [], "out": []}
    for group, things in m.groupdict().items():
        for thing in _SPLIT.split(things or ""):
            thing = _BACK.sub("", thing.strip())
            if group.startswith("out") and _ALL_OUT.match(thing):
                got["out"].append("everything")
                continue
            if _NOT_A_THING.match(thing):
                return None
            thing = _ARTICLE.sub("", thing)
            if _WHAT.match(thing) or ROBOT["fifi"].search(thing):
                return None
            if thing:
                got["in" if group.startswith("in") else "out"].append(thing)
    return (got["in"], got["out"]) if got["in"] or got["out"] else None


def built_in(text: str, names) -> bool:
    """He told of a new part of hers ("I put a new battery in Fifi"), and that's what `names` has."""
    names = names if isinstance(names, list) else [names]
    return bool(re.search(r"\bnew\b", text, re.IGNORECASE)) and any(_PARTS.search(str(n)) for n in names)


def maybe_load(text: str) -> bool:
    """A line that says he put in or took out something, which load_line may not have got."""
    return "?" not in text and bool(_MAYBE.search(text.replace("’", "'")))


def _listed(names: list) -> str:
    names = [f"the {n}" for n in names]
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def load_problem(answer: dict) -> str | None:
    """The one sentence Appy says when a load didn't (all) work, or None: it did."""
    if answer.get("ok"):
        return None
    if error := answer.get("error"):
        if error == UNSURE:
            return "I lost Fifi halfway, so check her screen before you say it again."
        return ("Fifi is off or out of reach, so that isn't noted." if _OUT_OF_REACH.search(str(error))
                else "Fifi couldn't note that.")
    said = []
    if gone := answer.get("not_found"):
        line = f"{_listed(gone)} {'was' if len(gone) == 1 else 'were'}n't in Fifi."
        said.append(line[0].upper() + line[1:])
    if left := answer.get("no_room"):
        said.append(f"Fifi is full, so {_listed(left)} {'is' if len(left) == 1 else 'are'}n't noted.")
    return " ".join(said) or "Fifi didn't note all of that, so have a look at her screen."
