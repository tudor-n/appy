"""What Appy says in code, with no second trip to the model: a question a tool asks (`say` in its
result), and the plain confirmation of a short command ("lamp on" -> "Lamp's on.").

A confirmation took the model 1.7 s (median, 17-27 Dec) to say about the same words. A question
worded by the model was sometimes turned into "opening it now" (24 and 26 Dec). Anything chatty,
long, asking for two things, or that failed stays the model's."""
from __future__ import annotations

import json
import random
import re

MAX_WORDS = 8
# "play it and loop it", "relax and turn the usbs on": more than one ask, or talk around it
_MORE = re.compile(r"\b(?:and|then|also|plus|but|because|cause|since)\b|[?,;]\s*\w+\s+\w+\s+\w+", re.I)
_TITLE = 0.25  # how often a banter confirmation ends in a title
_CONTROL = {
    "pause": ("Paused.", "Music's paused.", "Music's off."), "stop": ("Paused.", "Music's off."),
    "resume": ("Music's back on.", "Back on."), "repeat_song": ("It's on loop.", "Looping it."),
    "repeat_off": ("Loop's off.",), "shuffle_on": ("Shuffle's on.",), "shuffle_off": ("Shuffle's off.",),
}
_OUTLETS = {"soldering_iron": "The soldering iron", "usb": "The USB ports", "lamp": "The lamp"}


# Tools that keep him waiting: after how many seconds, what he hears meanwhile. Looking at the screen
# took 5.9 s (median, December); finding a song usually 2.6 s, one time in ten over 8
_SLOW = {
    "look": (0.0, ("Let me look.", "Having a look.", "Let's see.")),
    "play_music": (3.5, ("Looking for it.", "One moment.", "Finding it.")),
    "music_playlist": (3.5, ("One moment.", "Working on it.")),
    "send_screenshot": (2.5, ("Sending it.", "One moment.")),
    "power_strip_switch": (4.0, ("One moment.", "Working on it.")),
}


def meanwhile(name: str) -> tuple[float, str] | None:
    """(seconds, line): what to say if the tool isn't done by then; None: nothing."""
    after, lines = _SLOW.get(name, (0.0, ()))
    return (after, random.choice(lines)) if lines else None


def _names(result: dict) -> str:
    title = str(result.get("title") or "")
    title = re.split(r"\s+-\s+|\s+\(", title)[0].strip()  # "Hero - Live From Nashville"
    return title


def _confirm(name: str, args: dict, result: dict) -> tuple[str, ...]:
    if name == "led_strip_set" and set(args) == {"on"}:
        on = result.get("on")
        return () if on is None else (("LEDs are on.", "The LEDs are on.") if on else ("LEDs are off.", "The LEDs are off."))
    if name == "power_strip_switch":
        outlet, states = str(args.get("outlet") or ""), result.get("outlets")
        if outlet not in _OUTLETS or not isinstance(states, dict) or not isinstance(states.get(outlet), bool):
            return ()
        verb = "are" if outlet == "usb" else "is"
        return (f"{_OUTLETS[outlet]} {verb} {'on' if states[outlet] else 'off'}.",)
    if name == "music_control" and result.get("ok"):
        action = args.get("action")
        if action == "next":
            title = _names(result)
            return (f"Skipped. {title} is on.", f"{title} is on now.") if title else ()
        return _CONTROL.get(action, ())
    if name == "screenshots_panel" and isinstance(result.get("open"), bool) and result.get("count") != 0:
        return ("They're up.", "Your screenshots are up.") if result["open"] else ("Put away.",)
    if name == "desk" and args.get("action") == "close" and result.get("card") == "closed":
        return ("Closed.", "The desk's closed.")
    if name == "desk" and args.get("action") == "open" and result.get("card") == "open":
        return ("It's open.", "It's up.")
    if name == "apps" and args.get("action") == "open" and result.get("opening"):
        return (f"Opening {_spoken(result['opening'])}.",)
    if name == "set_colors":
        return {"dark": ("Dark it is.", "I'm dark now."), "light": ("Light it is.", "I'm light now."),
                "auto": ("Back to automatic.", "I'll go by what's behind me.")}.get(result.get("colors"), ())
    if name == "set_mode" and result.get("mode") == "focus":
        return ("Understood.",)
    return ()


def _spoken(app: str) -> str:
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", str(app))  # "BambuStudio"


def line(name: str, arguments: str, result: str, said: str, mode: str,
         rng: random.Random | None = None) -> str | None:
    """What to say after this one call of the turn, or None: the model says it."""
    try:
        args, got = json.loads(arguments or "{}"), json.loads(result)
    except ValueError:
        return None
    if not isinstance(args, dict) or not isinstance(got, dict):
        return None
    if isinstance(got.get("say"), str):
        return got["say"]
    if not said or "error" in got or len(said.split()) > MAX_WORDS or _MORE.search(said):
        return None
    options = _confirm(name, args, got)
    if not options:
        return None
    rng = rng or random
    text = rng.choice(options)
    if mode == "banter" and rng.random() < _TITLE:
        text = f"{text[:-1]}, {rng.choice(('sir', 'sir', 'boss'))}."
    return text


# After a turn whose every call failed: does the reply still say it worked?
_WORKED = re.compile(
    r"\b(?:i(?:'ve| have)|it(?:'s| is)|that(?:'s| is)|they(?:'re| are)|the\s+\w+(?:'s|\s+is|\s+are))\s+(?:\w+\s+)?"
    r"(?:already\s+)?(?:on|off|sent|done|there|open|closed|playing|added|saved|gone|set|filed|updated|removed|deleted|up)\b"
    r"|\b(?:\w+(?:'s|\s+is|\s+are)\s+(?:now\s+|already\s+)?(?:on|off|set|added|sent|saved|gone|updated)|reminder\s+set"
    r"|i\s+(?:just\s+|already\s+)?(?:turned|switched|added|sent|set|saved|deleted|removed|filed|updated|opened"
    r"|closed|paused|queued)\s+(?:it|that|this|them|the\s+\w+)(?:\s+(?:on|off|up|down))?)"
    r"(?=\s*(?:[,.!;]|$|now\b|sir\b|boss\b|for\b|to\b))"
    r"|\b\w+(?:'s|\s+is)\s+(?:now\s+)?playing(?=\s*(?:[,.!;]|$|now\b|sir\b|boss\b|for\b))|^\W*now\s+playing\b"
    r"|^\W*(?:turning|switching|adding|sending|opening|closing|setting)\s+(?:it|that|them|the\s+\w+)\s+(?:\w+\s+)?now\b"
    r"|^\W*(?:done|sent|added|removed|deleted|updated|noted|closed|opened|saved|filed|playing|queued|opening|skipped)\b", re.I)
_ADMITS = re.compile(
    r"n't\b|\bnot\b|\bcannot\b|\bno\b|\bnothing\b|\bfail|\bsorry\b|\bunable\b|\bwrong\b|\berror\b|\bproblem\b"
    r"|\btrouble\b|\bonly\b|\?", re.I)
FAILED = "That didn't go through. Nothing was changed."


def hides_failure(reply: str, errors: list[str] | tuple = ()) -> bool:
    """`errors`: what the calls answered. "The printer's off, sir." is no claim when that's the reason."""
    text = reply.replace("\u2019", "'")
    if _ADMITS.search(text):
        return False
    why = set(re.findall(r"[a-z]+", " ".join(errors).lower()))
    return any(m.group().split()[-1].lower() not in why for m in _WORKED.finditer(text))
