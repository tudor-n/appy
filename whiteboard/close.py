""""Close the whiteboard" by voice: the whiteboard result card (ui_bridge.whiteboard_card) is
sticky, so Tudor needs a way to put it away without a click. Done in code, said as a ready-made
line (main's say_ready), no model turn: the model used to close the desk card instead and claim
the whiteboard was closed (live test, 19 Dec)."""
from __future__ import annotations

import re

from claude_usage import _END, _LEAD  # the same leads/ends as "close the usage card"

LINE = "Put away."  # same as the usage card's close line

_BOARD = r"(?:the|my)\s+white\s?board(?:\s+card)?"
_CLOSE = re.compile(
    _LEAD + r"(?:(?:close|hide|dismiss)\s+" + _BOARD +
    r"|put\s+(?:away\s+" + _BOARD + r"|" + _BOARD + r"\s+away)"
    r"|get\s+rid\s+of\s+" + _BOARD + r")" + _END, re.IGNORECASE)


def route(text: str, ui, expression: str = "neutral") -> tuple[str, str] | None:
    """("Put away.", expression) after closing the whiteboard card, for "close the whiteboard",
    "hide the whiteboard card", "put the whiteboard away", "get rid of the whiteboard" (with
    "can you", "please", "appy"...), only while the card is up (`ui.whiteboard_card_open()`).
    None for anything else, so it goes to the model as before. A bare "close it" isn't ours."""
    text = text.replace("’", "'").strip()
    if ui.whiteboard_card_open() and _CLOSE.match(text):
        ui.whiteboard_card_close()
        return LINE, expression
    return None
