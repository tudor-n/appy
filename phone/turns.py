"""What the phone hands to Appy's brain: a turn, the line a photo becomes, and how main.py runs
the turn (silently: the reply goes back to the phone)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Literal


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


_PHOTO_HEAD = "[Tudor sent a photo from his phone"

# Before what he sends from the phone, in the message the model sees: he's away from the laptop
# (not in the system prompt, and not his words: his_words, the bubble and the tools never see it)
PHONE_LEAD = "[from his phone] "


def photo_message(description: str | None, words: str) -> str:
    if description:
        head = f"{_PHOTO_HEAD}: {description}]"
    else:
        head = f"{_PHOTO_HEAD}, but it couldn't be made out]"
    return head + ("\n\n" + words if words.strip() else "")


def his_words(text: str) -> str:
    """His words in a turn of his from the phone, without a photo's description (the model's,
    not his); "(photo)" for a photo sent without any. The overlay's "from the phone" bubble shows
    them, and the tools' own checks (tools.new_turn) and forced calls read them."""
    if not text.startswith(_PHOTO_HEAD):
        return text
    _, _, words = text.partition("]\n\n")
    return words.strip() or "(photo)"


def run_phone_turn(turn: PhoneTurn, *, agent, stamp: str, hint: str, effort: str, force,
                   log_user: Callable[[str, str], None],
                   reply: Callable[[PhoneTurn, str], None]) -> None:
    """One turn from the phone, never said aloud: what he sent ("user") may use every tool, as a
    turn at the laptop does; a whiteboard result ("result") only talks, like the camera's. The
    phone always hears back: "" (its "couldn't answer") when the turn failed."""
    text = ""
    try:
        if turn.kind == "user":
            log_user(turn.text, "phone")
            agent.run_turn(turn.text, hint=hint, stamp=stamp, effort=effort, force=force,
                           act=True, speak_aloud=False, lead=PHONE_LEAD)
        else:
            log_user(turn.text, "presence")  # Appy's own prompt, not his words
            agent.run_turn(turn.text, hint=hint, stamp=stamp, effort=effort, force=None,
                           act=False, speak_aloud=False)
        text = agent.last_reply() if agent.last_turn_ok else ""
    except Exception as exc:  # the phone isn't left waiting, and Appy keeps running
        print(f"[phone] turn failed: {type(exc).__name__}: {exc}")
    reply(turn, text)
