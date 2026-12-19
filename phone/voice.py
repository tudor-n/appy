""""Pair the phone", said at the laptop (where he is when pairing): done in code, said as a
ready-made line, like the tablet's "pair the tablet" (tablet/voice.py)."""
from __future__ import annotations

import re

from tablet.voice import _END, _LEAD, spoken_code

# "phone" is always named: a bare "pairing code" stays the tablet's
_PAIR = re.compile(
    _LEAD + r"(?:(?:pair|connect|link)\s+(?:up\s+)?(?:the|my|a)\s+(?:new\s+)?phone"
    r"|(?:give\s+me\s+|what'?s\s+|i\s+need\s+)?(?:a|the|a\s+new)?\s*"
    r"(?:phone\s+pairing\s+code|pairing\s+code\s+for\s+(?:the|my|a)\s+(?:new\s+)?phone))"
    + _END, re.IGNORECASE)


def route(text: str, phone) -> tuple[str, str] | None:
    """(line, expression) when `text` asks for a phone pairing code, else None."""
    if _PAIR.match(text.replace("’", "'").strip()):
        code = phone.new_pairing_code()
        return (f"The phone code is {spoken_code(code)}. It works for five minutes.", "happy")
    return None
