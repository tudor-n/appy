"""Why a robot didn't do a line that named him, as the one short sentence Appy says (focus mode).

Ready-made, no model call. The results are his own: RobotArmControl's `/appy/say` (server.py), and
robots/link.py's when he doesn't answer. Said only in the log, he just didn't move (live, 23 Dec:
"refused: Live is off")."""
import re

SAID_MAX = 100  # characters of a reason of his that has no sentence of its own
# what comes before the reason
_LEAD = re.compile(r"^(?:refused|not done|didn't [^:]+):\s*")
# nothing he couldn't do: the other ear had it, or it's his answer to a question
_SILENT = re.compile(r"^(?:already done|nothing to confirm|nothing detected|the camera pose is not OK)")
# (what's in his reason, the sentence; {name} is the robot, \1 the pattern's group)
_SENTENCES = [(re.compile(pattern), line) for pattern, line in (
    (r"^Live is off", "{name}'s Live is off."),
    (r"^no page is open", "{name}'s app page isn't open."),
    (r"^the arm is relaxed", "{name}'s arm is relaxed, so wake him up first."),
    (r"^already holding (?:something\b)", "{name}'s already holding something."),
    (r"^already holding (.+?)(?: \(|$)", r"{name}'s already holding the \1."),
    (r"^a pick is running", "{name}'s busy with a pick."),
    (r"^busy relaxing", "{name}'s busy relaxing."),
    (r"^busy$", "{name}'s busy right now."),
    (r"^the arm is still moving", "{name}'s still moving."),
    (r"^personality is off", "{name}'s personality is off."),
    (r"^no camera|needs the camera", "{name} can't use his camera right now."),
    (r"^Detect is off", "{name}'s Detect is off."),
    (r"reach or a joint limit", "{name} can't go any further that way."),
    (r"the base limit", "{name}'s base can't turn any further."),
    (r"the roll limit", "{name}'s wrist can't roll any further."),
    (r"^no room to ", "{name} has no room for that here."),
    (r"^nothing to (undo|repeat|put back)", r"{name} has nothing to \1."),
    (r"voice is in dry run", "{name}'s voice is in dry run."),
    (r"voice module didn't load", "{name}'s voice module didn't load."),
    (r"isn't answering", "{name} isn't answering."),
    (r"isn't online yet", "{name} isn't online yet."),
    (r" answered \d+$", "{name}'s app ran into an error."),
)]


def sentence(name: str, answer: dict) -> str | None:
    """What Appy says about `answer`, `name`'s reply to a line that named him, or None: he did it,
    it was only his name or nothing he knows, or he was only busy with a gesture."""
    if answer.get("ok") or answer.get("kind") not in (None, "command", "error"):
        return None
    result = str(answer.get("error") or answer.get("result") or "").strip()
    reason = _LEAD.sub("", result)
    if not reason or _SILENT.match(reason) or (reason == "busy" and result.startswith("didn't ")):
        return None
    for pattern, line in _SENTENCES:
        if found := pattern.search(reason):
            return found.expand(line.replace("{name}", name))
    # any other: his reason, without the asides
    plain = " ".join(re.sub(r"\([^)]*\)", "", reason).replace("°", " degrees").split())
    if len(plain) > SAID_MAX:
        plain = plain[:SAID_MAX].rsplit(" ", 1)[0]
    return f"{name} says {plain.rstrip('.,:;')}." if plain else None
