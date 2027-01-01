"""Pure helpers for turning a streamed LLM reply into UI text and TTS chunks.

Nothing in here does I/O, so it is all unit-testable (see tests/test_streaming.py).
"""
import re

# Speech is cut into whole sentences only. Kokoro voices each chunk as its own
# utterance, so a chunk ending at a comma got a sentence's falling tone ("That sounds
# like a plan, boss." came out as "...a plan. Boss."). Splitting the first sentence at
# a comma used to buy a head start while Kokoro ran on the CPU; on the GPU a whole
# sentence takes ~100ms, and a short opener ("Finally.") now starts on its own.
SENTENCE_END = re.compile(r"(?<=[.!?])\s+")

# What may sit in the brackets at the start of a reply and be taken off: one word (an
# expression, or a stray word the model put in its place: "[soft]" after setting soft
# white), or a copy of the turn stamp on Tudor's messages ("[12:29 AM \u00b7 BANTER]",
# tools.turn_stamp), which an expression tag may follow
TAG_WORD_RE = re.compile(r"[a-zA-Z]+")
TURN_STAMP_RE = re.compile(r"\d{1,2}:\d{2}[^\[\]]*")
VALID_EXPRESSIONS = frozenset({
    "neutral",
    "happy",
    "excited",
    "curious",
    "surprised",
    "focused",
    "skeptical",
    "irritated",
})


_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def _sentence_key(sentence: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", "", sentence.lower()).split())


def drop_repeats(text: str, said: str) -> str:
    """`text` without the sentences already in `said` (case and punctuation aside): the
    model, back from a tool, was seen saying its pre-tool sentence again."""
    if not said:
        return text
    seen = {_sentence_key(s) for s in _SENTENCE_END.split(said)} - {""}
    parts = _SENTENCE_END.split(text.strip())
    kept = [s for s in parts if _sentence_key(s) not in seen]
    if len(kept) == len(parts):
        return text  # nothing repeated: as it was, spacing and all
    return " ".join(s for s in kept if s.strip())


# (not "Keep an eye on the first layer.": that's for him to do)
# "Task added. I'll keep an eye on those bugs.": nothing does (49 of December's 3,895 lines)
_WATCHING = re.compile(
    r"^\W*(?:(?:and|but|so|for\s+now|meanwhile|don't\s+worry)\W+)*(?=i'|i\s+will|will\b|just\s+(?:keep|monitor)ing|keeping|monitoring)"
    r"(?:(?:i(?:'ll|\s+will|'m)|will)\s+)?(?:just\s+)?(?:be\s+)?"
    r"(?:(?:make\s+sure\s+to\s+)?keep(?:ing)?\s+(?:an|my)\s+(?:close\s+)?eyes?\s+on"
    r"|keep(?:ing)?\s+(?:tabs|watch)\s+on|monitor(?:ing)?)\b[^?]*$", re.IGNORECASE)


def is_empty_promise(sentence: str) -> bool:
    return bool(_WATCHING.match(sentence.replace("\u2019", "'")))


def drop_promises(text: str) -> str:
    """`text` without the sentences that promise to keep an eye on something, but the first: a
    reply that is only that is small talk ("I'll keep an eye on things. See you.")."""
    parts = _SENTENCE_END.split(text.strip())
    kept = parts[:1] + [s for s in parts[1:] if not is_empty_promise(s)]
    return text if len(kept) == len(parts) else " ".join(s for s in kept if s.strip())


def pop_ready_chunk(buf: str) -> tuple[str | None, str]:
    """Split the first complete sentence off `buf`, returning (sentence, rest).

    Returns (None, buf) when no complete sentence is available yet.
    """
    parts = SENTENCE_END.split(buf, maxsplit=1)
    if len(parts) == 1:
        return None, buf
    return parts[0].strip(), parts[1]


class SpeechChunker:
    """Accumulates streamed text and hands back sentences ready for TTS."""

    def __init__(self):
        self._buf = ""

    def feed(self, text: str) -> list[str]:
        self._buf += text
        ready = []
        while True:
            chunk, self._buf = pop_ready_chunk(self._buf)
            if chunk is None:
                return ready
            if chunk:
                ready.append(chunk)

    def flush(self) -> str:
        """Return whatever is left over (possibly empty) and reset the buffer."""
        rest, self._buf = self._buf.strip(), ""
        return rest


class HiddenChannelFilter:
    """Drops Gemma's hidden channel (`<|channel>` … `<channel|>`) from streamed content.

    With reasoning off, Gemma still opens it now and then, and LM Studio passes it through
    as plain content. Seen live: "<|channel>[happy] Playing Kenny Loggins. way back in the
    80s, right? way back. (Wait, I'll just play it.)" was shown and kept in the history,
    and the [happy] tag after the marker wasn't recognised. A channel that never closes
    runs to the end of the reply. Feed it before ExpressionTagParser."""

    OPEN, CLOSE = "<|channel>", "<channel|>"

    def __init__(self):
        self._hidden = False
        self._buf = ""

    def feed(self, piece: str) -> str:
        self._buf += piece
        out = ""
        while True:
            marker = self.CLOSE if self._hidden else self.OPEN
            at = self._buf.find(marker)
            if at < 0:
                break
            if not self._hidden:
                out += self._buf[:at]
            self._buf = self._buf[at + len(marker):]
            self._hidden = not self._hidden
        # Hold back a tail that could be the start of the next marker
        marker = self.CLOSE if self._hidden else self.OPEN
        keep = next((n for n in range(min(len(marker) - 1, len(self._buf)), 0, -1)
                     if self._buf.endswith(marker[:n])), 0)
        ready, self._buf = self._buf[:len(self._buf) - keep], self._buf[len(self._buf) - keep:]
        return out if self._hidden else out + ready

    def flush(self) -> str:
        rest, self._buf = self._buf, ""
        return "" if self._hidden else rest


class ExpressionTagParser:
    """Peels an optional leading `[expression]` tag off a streamed reply.

    A leading one-word tag that isn't an expression is dropped too, and so is an echoed
    turn stamp before the tag (see TAG_WORD_RE). Any other leading bracket is kept as text.

    Feed it the raw content deltas in order; it returns the text that should be shown
    and spoken (holding back anything that might still turn out to be the tag).
    Call `flush()` once the stream ends to release text held back from a very short
    reply. `expression` holds the parsed expression, defaulting to "neutral".
    """

    # Held back at most this long waiting for a "]": a dated turn stamp ("[10:32 PM \u00b7 Thu
    # 3 Dec 2026 \u00b7 BANTER]", 37 chars) plus a little whitespace slack
    MAX_TAG_LEN = 48

    def __init__(self):
        self.expression = "neutral"
        self._resolved = False
        self._buf = ""

    def feed(self, piece: str) -> str:
        if self._resolved:
            return piece
        self._buf += piece
        return self._parse(final=False)

    def flush(self) -> str:
        if self._resolved:
            return ""
        return self._parse(final=True)

    def _parse(self, final: bool) -> str:
        """The text to show once the start is known, or "" while it may still be a tag."""
        text = self._buf
        while True:
            stripped = text.lstrip()
            if not stripped.startswith("["):
                if not stripped and not final:
                    self._buf = text  # whitespace only so far
                    return ""
                return self._release(text)
            close = stripped.find("]")
            if close == -1:
                if final or len(stripped) > self.MAX_TAG_LEN:
                    return self._release(text)
                self._buf = text
                return ""
            inner, rest = stripped[1:close], stripped[close + 1:]
            if TURN_STAMP_RE.fullmatch(inner):
                text = rest.lstrip()  # an echoed turn stamp: the expression tag may follow
                continue
            if TAG_WORD_RE.fullmatch(inner):
                if inner.lower() in VALID_EXPRESSIONS:
                    self.expression = inner.lower()
                return self._release(rest.lstrip())
            return self._release(text)

    def _release(self, text: str) -> str:
        self._resolved = True
        self._buf = ""
        return text
