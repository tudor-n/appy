"""Tudor's goodbye to Appy, and the lab board told of it so it can go to sleep.

`is_farewell` is pure: the whole line must be a goodbye, give or take Appy's name and small words.
Anything left over means no ("bye bye old spool", "say goodbye to Dan"), and so does an ask in the
same line ("good night, and set an alarm for seven": he'll look for the answer) or a question mark.
When unsure it's no: a board that stays on is better than one that goes dark on him.
"""
from __future__ import annotations

import re
import time
from typing import Callable

MAX_WORDS = 16  # longer is no plain goodbye (and keeps the pattern's backtracking short)

_DAY = r"(?:mon|tues|wednes|thurs|fri|satur|sun)day"
_WHEN = (rf"(?:later|soon|around|then|tonight|tomorrow(?: morning| night| evening| afternoon)?"
         rf"|in a (?:bit|while|few)|in the morning|next (?:week|time)|(?:on )?{_DAY})")
_PLACE = r"(?:bed|sleep|work|school|class|uni|university|the gym|the shops?|the store)"
_FOR = r"(?: for (?:a bit|a while|now|today|tonight|the night|the day|the evening|lunch|dinner|a walk))?"
_IM = r"(?:(?:i think |i guess )?i'm )"

# What makes it a goodbye
_CORE = "|".join((
    r"bye(?: ?bye)*", r"good ?bye", r"farewell", r"ciao", r"cya", r"ttyl", r"laters", r"peace out",
    r"(?:have a )?good ?night", r"have a good (?:one|evening|day)", r"g'night", r"nighty? night",
    r"night (?:appy|sir|boss)",
    rf"(?:i'll )?(?:see|catch) (?:you|ya)(?: {_WHEN})?", rf"(?:i'll )?talk to (?:you|ya) {_WHEN}",
    r"(?:until|till) (?:tomorrow|next time)", r"take care",
    rf"{_IM}off(?: home)?{_FOR}", rf"{_IM}?off to {_PLACE}",
    rf"{_IM}?heading (?:out|off|home|to {_PLACE}){_FOR}", rf"{_IM}leaving{_FOR}",
    rf"{_IM}(?:going|gonna go) (?:home|out|to (?:bed|sleep)){_FOR}", r"(?:i think |i guess )?i'll go to (?:bed|sleep)",
    r"(?:i've |i )?(?:gotta|got to) (?:go|run)", r"i (?:have|need) to (?:go|run)",
    r"(?:i'm calling|i'll call|let's call) it a (?:night|day)",
))
# What may stand around it: Appy's name (as the ear hears it too) and small words
_SMALL = "|".join((
    r"appy|apple|happy|abby|sir|boss|bud|buddy|mate|man|dude|pal|bro|friend|my friend",
    r"ok|okay|k|alright|all right|right|well|so|oh|and|then|now|um|uh|hmm|hey|anyway|yeah|yes|no|nope|cool|great|perfect",
    r"thanks(?: a lot)?|thank you(?: very much| so much)?|too|you too|to you(?: too)?|for (?:now|today|tonight)|later",
    r"that's (?:it|all)(?: for (?:now|today|tonight))?|sleep (?:well|tight)|sweet dreams",
    r"i'll be back(?: later| soon| tomorrow| in a (?:bit|while))?",
))
_WHOLE = re.compile(rf"(?:(?:{_SMALL}) )*(?:{_CORE}) (?:(?:{_CORE}|{_SMALL}) )*")


def is_farewell(text: str | None) -> bool:
    """Whether the whole line, typed or as speech-to-text wrote it, is Tudor saying goodbye."""
    text = (text or "").lower().replace("\u2019", "'")
    if "?" in text:
        return False
    words = re.sub(r"[-\s.,!;:\u2026\u2013\u2014\"()]+", " ", text).split()
    if not words or len(words) > MAX_WORDS:
        return False
    line = " ".join(words) + " "
    line = re.sub(r"\bi am\b|\bim\b", "i'm", line)
    line = re.sub(r"\bi will\b", "i'll", line)
    line = re.sub(r"\bi have got\b", "i've got", line)
    return _WHOLE.fullmatch(line) is not None


def tell_board(hub, why: str, clock: Callable[[], float] = time.time) -> None:
    """The board's own message (PROTOCOL.md, `goodbye`): `why` is "left" (he walked out) or "said".
    Nothing with the hub off, and a failure never reaches the turn it follows."""
    try:
        if hub is not None and hub.feed is not None:
            hub.feed.push({"type": "goodbye", "why": why, "at": clock()})
    except Exception as exc:
        print(f"[hub] goodbye: {type(exc).__name__}: {exc}")
