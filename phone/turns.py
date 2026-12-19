"""What the phone hands to Appy's brain: a turn, and the line a photo becomes."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass
class PhoneTurn:
    kind: Literal["user", "result"]
    text: str
    id: str
    thread: str
    voice: bool


# look.PROMPT's rules, for a photo Tudor took with his phone
PHOTO_PROMPT = (
    "This is a photo Tudor took with his phone. Describe it plainly and factually in at most "
    "80 words: what it shows, and the visible text that matters (quote short bits exactly). If "
    "something is too small or blurry to read, say so; never guess. No preamble and no opinions."
)


def photo_message(description: str | None, words: str) -> str:
    if description:
        head = f"[Tudor sent a photo from his phone: {description}]"
    else:
        head = "[Tudor sent a photo from his phone, but it couldn't be made out]"
    return head + ("\n\n" + words if words.strip() else "")
