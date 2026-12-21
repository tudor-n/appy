"""Opening and closing the screenshots panel by voice: done in code, said as a ready-made line
(no model round), like the tablet's "pair the tablet" (tablet/voice.py)."""
from __future__ import annotations

import re

from tablet.voice import _END, _LEAD

_SHOTS = r"(?:my|the)\s+screen\s?shots(?:\s+panel)?"
_OPEN = re.compile(
    _LEAD + r"(?:(?:open(?:\s+up)?|show(?:\s+me)?|bring\s+up|pull\s+up)\s+" + _SHOTS
    + r"|where\s+are\s+my\s+screen\s?shots)" + _END, re.IGNORECASE)
_CLOSE = re.compile(
    _LEAD + r"(?:(?:close|hide|put\s+away)\s+" + _SHOTS + r"|put\s+" + _SHOTS + r"\s+away)" + _END,
    re.IGNORECASE)


def route(text: str, panel) -> tuple[str, str] | None:
    """(line, expression) for "open my screenshots" / "close the screenshots", else None."""
    said = text.replace("\u2019", "'").strip()
    if _OPEN.match(said):
        if panel.open():
            return "Here are your screenshots.", "happy"
        return "There aren't any screenshots yet.", "neutral"
    if _CLOSE.match(said):
        if not panel.is_open:
            return "They're already put away.", "neutral"
        panel.close()
        return "Put away.", "neutral"
    return None
