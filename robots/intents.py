"""Clear requests about the robots, found in code (Gemma skips tool calls the prompt asks for; QA
9 Dec): "wake up Dummy" / "turn Dummy off" / "tell Dummy to pick up the pliers" / "Dummy, up a bit".
tools.forced_call turns them into forced calls, in banter only (in focus Tudor talks to Dummy
himself)."""
import re

_DUMMY = r"(?:dummy|dummie|dumby|dumbie)"
_LEAD = r"^\W*(?:(?:ok(?:ay)?|so|and|hey|yo|alright|right|now|appy|please|can\s+you|could\s+you|would\s+you|go)[,.!]?\s+)*"
_TAIL = r"(?:\W+(?:please|now|appy|sir|boss|for\s+me|again|already|buddy|bud))*\W*$"

_WAKE = re.compile(
    _LEAD + rf"(?:(?:wake|get|fire|boot|start|power|switch|turn)\s+(?:up\s+|on\s+)?{_DUMMY}(?:\s+(?:up|on))?"
    rf"|{_DUMMY}\W+(?:wake\s+up|get\s+up|rise\s+and\s+shine|time\s+to\s+wake\s+up|turn\s+on|start\s+up)"
    rf"|(?:let'?s\s+)?get\s+{_DUMMY}\s+(?:up|going|started|running))" + _TAIL,
    re.IGNORECASE)
_SLEEP = re.compile(
    _LEAD + rf"(?:(?:turn|switch|power|shut)\s+(?:off|down)\s+{_DUMMY}|(?:turn|switch|power|shut)\s+{_DUMMY}\s+(?:off|down)"
    rf"|put\s+{_DUMMY}\s+to\s+(?:sleep|bed)|send\s+{_DUMMY}\s+to\s+(?:sleep|bed)"
    rf"|{_DUMMY}\W+(?:go\s+to\s+(?:sleep|bed)|bed\s*time|good\s*night|night\s+night|time\s+for\s+bed|power\s+down|shut\s+down))"
    + _TAIL,
    re.IGNORECASE)
_TELL = re.compile(_LEAD + rf"(?:tell|ask|have|get|make|order|let)\s+{_DUMMY}\s+(?:to\s+)?(?P<what>.+?)\W*$",
                   re.IGNORECASE)
# "Dummy, <command>": the comma, or a word that starts one of his commands
_VERBS = (r"pick|grab|bring|give|hand|put|place|set|drop|let|release|go|move|come|follow|up|down|left|right|"
          r"higher|lower|raise|lift|turn|rotate|swing|tilt|roll|twist|look|point|straighten|open|close|grip|"
          r"squeeze|clamp|wave|dance|nod|bow|shake|relax|rest|fold|tuck|stand|find|undo|again|repeat|slow|"
          r"faster|full|normal|stop|freeze|stay|hold|good|bad|hello|hi|thanks|thank|say|show|do|yes|no")
_ADDRESS = re.compile(_LEAD + rf"{_DUMMY}(?:\s*,\s*|\s+(?=(?:{_VERBS})\b))(?P<what>.+?)\W*$", re.IGNORECASE)


def robot_request(text: str) -> tuple[str, dict] | None:
    """(tool, args) for a clear request about Dummy, or None."""
    said = text.replace("’", "'").strip()
    if _SLEEP.match(said):
        return "dummy_power", {"on": False}
    if _WAKE.match(said):
        return "dummy_power", {"on": True}
    if m := (_TELL.match(said) or _ADDRESS.match(said)):
        what = m.group("what").strip(" ,.!?")
        if what:
            return "dummy", {"say": what}
    return None
