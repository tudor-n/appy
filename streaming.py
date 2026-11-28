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

TAG_RE = re.compile(r"^\s*\[([a-zA-Z]+)\]\s*(.*)$", re.DOTALL)
VALID_EXPRESSIONS = frozenset({
    "neutral",
    "happy",
    "excited",
    "curious",
    "surprised",
    "focused",
    "skeptical",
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


class ExpressionTagParser:
    """Peels an optional leading `[expression]` tag off a streamed reply.

    Feed it the raw content deltas in order; it returns the text that should be shown
    and spoken (holding back anything that might still turn out to be the tag).
    Call `flush()` once the stream ends to release text held back from a very short
    reply. `expression` holds the parsed expression, defaulting to "neutral".
    """

    # Longest valid tag is "[surprised]" / "[skeptical]" plus a little whitespace slack
    MAX_TAG_LEN = 14

    def __init__(self):
        self.expression = "neutral"
        self._resolved = False
        self._buf = ""

    def feed(self, piece: str) -> str:
        if self._resolved:
            return piece

        self._buf += piece
        stripped = self._buf.lstrip()
        if not stripped:
            return ""
        if not stripped.startswith("["):
            return self._release(self._buf)
        if "]" in self._buf:
            m = TAG_RE.match(self._buf)
            if m and m.group(1).lower() in VALID_EXPRESSIONS:
                self.expression = m.group(1).lower()
                return self._release(m.group(2))
            return self._release(self._buf)
        if len(self._buf) > self.MAX_TAG_LEN:
            return self._release(self._buf)
        return ""

    def flush(self) -> str:
        if self._resolved:
            return ""
        return self._release(self._buf)

    def _release(self, text: str) -> str:
        self._resolved = True
        self._buf = ""
        return text
