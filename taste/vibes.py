"""Turning what Tudor said ("something for soldering", "heavy") into vibe words.

Keywords first: the vibe names themselves, a table of synonyms, and the words of his
playlist names (kept as they are: "winter" asks for his winter playlist). Only when
nothing matched is the model asked, once, and never for longer than `LLM_TIMEOUT` seconds:
this runs on the turn's path, so a slow or failing model means {"chill"}.
"""
import re
import threading

from taste.tags import VIBES, VIBE_MEANINGS

LLM_TIMEOUT = 3.0
FALLBACK = {"chill"}

SYNONYMS = {
    "relaxing": "chill", "relax": "chill", "relaxed": "chill", "calm": "chill", "calming": "chill",
    "laidback": "chill", "easy": "chill", "hard": "heavy", "metal": "heavy",
    "aggressive": "heavy", "angry": "heavy", "loud": "heavy", "workout": "energetic", "gym": "energetic",
    "running": "energetic", "pump": "energetic", "hype": "energetic", "happy": "upbeat",
    "cheerful": "upbeat", "fun": "upbeat", "study": "focus", "studying": "focus",
    "coding": "focus", "work": "focus", "concentrate": "focus", "concentration": "focus",
    "melancholic": "sad", "melancholy": "sad", "cry": "sad", "crying": "sad",
    "dancing": "party", "dance": "party", "club": "party", "love": "romantic",
    "soft": "mellow", "gentle": "mellow", "moody": "dark", "retro": "nostalgic",
    "throwback": "nostalgic", "groovy": "smooth", "sexy": "smooth", "funky": "smooth",
    "funk": "smooth",
}
_STOP = {"the", "and", "for", "some", "music", "songs", "song", "with", "that", "this", "from",
         "of", "bro", "idk", "shit", "stuff", "playlist"}


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def playlist_words(names) -> set[str]:
    """The words of playlist names worth matching on ("60s cruising" -> 60s, cruising)."""
    return {w for n in names for w in _words(n) if len(w) >= 3 and w not in _STOP}


def _ask(llm, text: str, timeout: float) -> set[str]:
    meanings = "\n".join(f"- {v}: {m}" for v, m in VIBE_MEANINGS.items())
    prompt = (f"Which vibes fit this music request? Request: {text!r}\nVibes:\n{meanings}\n"
              "Answer with 1 to 3 vibes from the list.")
    schema = {"type": "object",
              "properties": {"vibes": {"type": "array", "minItems": 1, "maxItems": 3,
                                       "items": {"type": "string", "enum": list(VIBES)}}},
              "required": ["vibes"], "additionalProperties": False}
    box: dict = {}

    def call():
        try:
            box["answer"] = llm.complete_json(prompt, schema, timeout=timeout)
        except Exception as e:  # LLMError, or anything a client raises
            box["error"] = e

    worker = threading.Thread(target=call, daemon=True)
    worker.start()
    worker.join(timeout)  # the client's own timeout is the first line, this is the guarantee
    answer = box.get("answer")
    if worker.is_alive() or not isinstance(answer, dict):
        return set()
    items = answer.get("vibes")
    if not isinstance(items, list):
        return set()
    return {v for v in items if v in VIBES}


def keyword_vibes(text: str, playlist_words: set[str] | frozenset = frozenset()) -> set[str]:
    """The vibes the words themselves name (vibe names, synonyms, playlist words); no model."""
    found = set()
    for w in _words(re.sub(r"\bwork\s*out\b", "workout", text.lower())):
        if w in VIBES:
            found.add(w)
        elif w in SYNONYMS:
            found.add(SYNONYMS[w])
        elif w in playlist_words:
            found.add(w)
    return found


def other_words(text: str, playlist_words: set[str] | frozenset = frozenset()) -> list[str]:
    """The words of `text` that are no vibe word (name, synonym, playlist word) and no filler,
    in order: what's left to be a name ("funky prince jams" -> ["prince"])."""
    words = _words(re.sub(r"\bwork\s*out\b", "workout", text.lower()))
    return [w for w in words if w not in VIBES and w not in SYNONYMS and w not in playlist_words
            and w not in _STOP and w not in _VIBE_FILLER]


_VIBE_FILLER = {"and", "or", "really", "very", "super", "more", "bit", "little", "a", "nice", "good",
                "kinda", "pretty", "real"}


def only_vibes(text: str) -> set[str]:
    """The vibes, when every word of `text` is a vibe word (or a filler like "really"), so
    a name that merely contains one ("Dark Tranquillity") isn't taken for a vibe; else {}."""
    words = _words(re.sub(r"\bwork\s*out\b", "workout", text.lower()))
    if any(w not in VIBES and w not in SYNONYMS and w not in _VIBE_FILLER for w in words):
        return set()
    return keyword_vibes(text)


def map_words(text: str, llm=None, playlist_words: set[str] | frozenset = frozenset(),
              timeout: float = LLM_TIMEOUT) -> set[str]:
    if found := keyword_vibes(text, playlist_words):
        return found
    if llm is None:
        return set(FALLBACK)
    return _ask(llm, text, timeout) or set(FALLBACK)
