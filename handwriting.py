"""Handwriting from the lab board, read by Gemma in a side call: Tudor writes to Appy with the
Wacom pen, the board sends the ink as a PNG, and the text goes back for him to check and send.

Like look.py's: reasoning off, one try, a timeout, never in the chat history. The image isn't kept.
Tuned on Tudor's own writing with dev/check_handwriting.py (22 Dec: 10 of 11 lines, 2.5 s each).
What made the difference: an image no longer than 2:1 (the board pads it; long thin ones lost words),
a note on how he shapes letters, and the artists in his library. The chat's last lines as hints made
it copy them instead of reading. No OpenCV here: the lite Appy on the
board's laptop hasn't got it, so the PNG goes on as it came, checked by its header only.
"""
from __future__ import annotations

import base64
import struct
from typing import Callable

READ_MAX = 1024 * 1024  # the PNG, bytes
SIDE_MAX = 4096         # px
TIMEOUT_S = 20
MAX_TOKENS = 200
ARTISTS = 150           # of his library's, most tracks first, go along

PROMPT = (
    "This is a short handwritten message to a voice assistant, in English or Romanian. Transcribe it "
    "exactly, on one line. Reply with the text only. His handwriting: a b can look like 'lo' or 'le', "
    "an f like a p, and he often calls the assistant bud or apps. Leave out words that are struck out. "
    "If nothing is legible, reply NOTHING."
)
HINTS = "\n\nArtists he plays (use a name only if the writing matches):\n"
QUOTES = (('"', '"'), ("“", "”"))


class ReadError(Exception):
    """The model didn't answer, or not with a whole line."""


def check_png(png: bytes) -> None:
    """ValueError unless it's a PNG with sides of 1 to SIDE_MAX px (from its header)."""
    if len(png) < 33 or not png.startswith(b"\x89PNG\r\n\x1a\n") or png[12:16] != b"IHDR":
        raise ValueError("send a PNG")
    if not all(1 <= side <= SIDE_MAX for side in struct.unpack(">II", png[16:24])):
        raise ValueError("the image's size doesn't fit")


def artist_hints(library) -> str:
    """His library's first ARTISTS artists (taste.library.Library), or "" without one."""
    return ", ".join(library.artists()[:ARTISTS]) if library is not None else ""


def clean(text: str) -> str:
    """One line, without the quotes a model puts around the whole of it."""
    text = " ".join(text.split())
    for first, last in QUOTES:
        inner = text[1:-1]
        if len(text) > 2 and text[0] == first and text[-1] == last and first not in inner and last not in inner:
            return inner.strip()
    return text


class Reader:
    def __init__(self, client, model: str, hints: Callable[[], str] = lambda: ""):
        self.client, self.model, self.hints = client, model, hints

    def read(self, png: bytes) -> str:
        """The writing as text, "" when nothing is legible. ValueError: not a fitting PNG;
        ReadError: no answer."""
        check_png(png)
        try:
            hints = self.hints()
        except Exception as exc:  # they only help
            print(f"[handwriting] no hints: {type(exc).__name__}: {exc}")
            hints = ""
        prompt = PROMPT + (HINTS + hints if hints else "")
        url = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
        try:
            side = self.client.with_options(max_retries=0, timeout=TIMEOUT_S)
            choice = side.chat.completions.create(
                model=self.model,
                messages=[{"role": "user", "content": [{"type": "text", "text": prompt},
                                                       {"type": "image_url", "image_url": {"url": url}}]}],
                max_tokens=MAX_TOKENS, temperature=0, reasoning_effort="none").choices[0]
        except Exception as exc:  # transport, timeout: one type for the caller
            raise ReadError(f"the model didn't answer ({type(exc).__name__})") from exc
        text = clean(choice.message.content or "")
        if not text or choice.finish_reason == "length":
            raise ReadError("the model gave no whole line")
        return "" if text in ("NOTHING", "NOTHING.") else text
