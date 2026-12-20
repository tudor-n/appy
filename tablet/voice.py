"""What Appy says and hears about the tablet: the code routes for "pair the tablet" (or "pair
the hub": the Lab Hub pairs the same way) and "copy that" (done in code, said as a ready-made
line: no model round, no tool schema), the line the model gets about a note typed on the tablet,
and the self-started turn for a measurement request."""
from __future__ import annotations

import re

from tablet.clipboard import RECENT_S

NOTE_CHARS = 600
# a bare "copy that" is also how one says "understood": it copies only something that just
# arrived. "copy it to the clipboard", "copy the whiteboard" keep RECENT_S (15 minutes)
BARE_COPY_S = 2 * 60

_LEAD = (r"^\W*(?:(?:hey|ok(?:ay)?|so|alright|thanks|thank\s+you)\W+)?(?:appy\W+)?"
         r"(?:(?:can|could|would)\s+you\s+|please\s+)?")
_END = r"(?:[\s,]+(?:please|pls|thanks|for\s+me|appy|now))*[\s.!?]*$"
_PAIR = re.compile(
    _LEAD + r"(?:(?:pair|connect|link)\s+(?:up\s+)?(?:the|my|a)\s+(?:new\s+)?(?P<what>tablet|(?:lab\s+)?hub)"
    r"|(?:give\s+me\s+|what'?s\s+|i\s+need\s+)?(?:a|the|a\s+new)?\s*(?:(?P<what2>tablet|(?:lab\s+)?hub)\s+)?"
    r"pairing\s+code(?:\s+for\s+(?:the|my)\s+(?P<what3>tablet|(?:lab\s+)?hub))?)" + _END, re.IGNORECASE)
_COPY_THAT = re.compile(
    _LEAD + r"copy\s+(?:that|it|this)(?P<clip>\s+(?:to|onto)\s+(?:the|my)\s+clipboard)?" + _END,
    re.IGNORECASE)
_COPY_WHITEBOARD = re.compile(
    _LEAD + r"copy\s+(?:the|my)\s+(?:last\s+|latest\s+)?whiteboard(?:\s+notes)?"
    r"(?:\s+(?:to|onto)\s+(?:the|my)\s+clipboard)?" + _END, re.IGNORECASE)
_COPY_NOTE = re.compile(
    _LEAD + r"copy\s+(?:my|the)\s+(?:last\s+|latest\s+|newest\s+)?(?:tablet\s+)?note"
    r"(?:\s+(?:from|off)\s+(?:the|my)\s+tablet)?(?:\s+(?:to|onto)\s+(?:the|my)\s+clipboard)?" + _END,
    re.IGNORECASE)


def spoken_code(code: str) -> str:
    """"482913" -> "4 8 2, 9 1 3": read as digits, in two halves."""
    return " ".join(code[:3]) + ", " + " ".join(code[3:])


def route(text: str, tablet, copyable, clipboard) -> tuple[str, str] | None:
    """(line, expression) when `text` is a tablet request handled in code, else None."""
    said = text.replace("’", "'").strip()
    if m := _PAIR.match(said):
        code = tablet.new_pairing_code()
        named = (m.group("what") or m.group("what2") or m.group("what3") or "tablet").lower()
        thing = "hub" if "hub" in named else "tablet"  # one pairing serves both screens
        return (f"The {thing} code is {spoken_code(code)}. It works for five minutes.", "happy")
    if _COPY_NOTE.match(said):
        note = tablet.notes.last()
        if note is None:
            return "There's no tablet note to copy.", "neutral"
        return _copy(clipboard, note["text"], "note")
    if _COPY_WHITEBOARD.match(said):
        last = copyable.recent(RECENT_S)
        if last is None or "whiteboard" not in last[1]:
            return "There's no recent whiteboard to copy.", "neutral"
        return _copy(clipboard, *last)
    if m := _COPY_THAT.match(said):
        last = copyable.recent(RECENT_S if m.group("clip") else BARE_COPY_S)
        if last is None:  # "copy that" as a plain "OK": the model answers it
            return None
        return _copy(clipboard, *last)
    return None


def _copy(clipboard, text: str, what: str) -> tuple[str, str]:
    if not clipboard.copy(text):
        return "Couldn't reach the clipboard, sorry.", "skeptical"
    return (f"Copied your {what}." if what == "note" else f"Copied the {what}."), "happy"


def note_line(note: dict) -> str:
    """How a note typed on the tablet reaches the model, on the next turn."""
    at = (note.get("at") or "")[11:16]
    text = note["text"].strip()
    if len(text) > NOTE_CHARS:
        text = text[:NOTE_CHARS - 1] + "…"
    what = "answered a measurement request" if note.get("answer_to") else "typed"
    return f"[Tudor {what} on the tablet at {at}: \"{text}\"]"


def request_turn(req: dict) -> str:
    """The self-started turn for a measurement request (its title and items come from an agent,
    so only the count and the project go in)."""
    n = len(req["items"])
    count = {1: "a measurement", 2: "a couple of measurements"}.get(n, f"{n} measurements")
    project = f" (working on {req['project']})" if req.get("project") else ""
    return (f"[tablet] A Claude Code session{project} just asked for {count} on the tablet. "
            f"Tell him in one short, casual line that Claude's asking for {count} on the tablet; "
            f"no greeting.")
