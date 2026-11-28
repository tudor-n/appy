"""Vibe tags: the model labels each artist in Tudor's library once (1-3 vibes from a fixed
list, up to 2 genre words) and the answers are cached, so picking music by vibe is a
lookup, never a model call on the turn's path.
"""
import json
import os
import tempfile
import threading
from pathlib import Path

from taste.llm import LLMError

DEFAULT_PATH = Path.home() / ".cache" / "appy" / "artist_tags.json"

VIBE_MEANINGS = {
    "heavy": "loud, distorted, aggressive (metal, hardcore, heavy rock)",
    "energetic": "high energy, driving, makes you move",
    "upbeat": "bright, happy, feel-good",
    "chill": "relaxed, laid-back, easy background",
    "smooth": "silky, polished, groovy (soul, smooth jazz, R&B)",
    "mellow": "soft, gentle, low-key",
    "sad": "melancholic, heartbroken, tearful",
    "dark": "brooding, moody, ominous",
    "focus": "steady, mostly instrumental, good for concentrating",
    "party": "danceable, club or festival music",
    "romantic": "love songs, intimate, tender",
    "nostalgic": "evokes the past, retro, throwback",
}
VIBES = tuple(VIBE_MEANINGS)
READY_FRACTION = 0.8

SCHEMA = {
    "type": "object",
    "properties": {"artists": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "vibes": {"type": "array", "items": {"type": "string", "enum": list(VIBES)},
                      "minItems": 1, "maxItems": 3},
            "genres": {"type": "array", "items": {"type": "string"}, "maxItems": 2},
        },
        "required": ["name", "vibes", "genres"],
        "additionalProperties": False,
    }}},
    "required": ["artists"],
    "additionalProperties": False,
}


def _key(name: str) -> str:
    return name.strip().lower()


def _prompt(names: list[str]) -> str:
    meanings = "\n".join(f"- {v}: {m}" for v, m in VIBE_MEANINGS.items())
    listing = "\n".join(f"- {n}" for n in names)
    return (
        "Tag each music artist below by the feel of their music.\n"
        f"Vibes (use only these words):\n{meanings}\n\n"
        "For every artist give 1 to 3 vibes from that list, and up to 2 lowercase genre "
        "words (for example: metal, city pop, jazz). Use the artist's name exactly as "
        f"written, and answer for every artist.\n\nArtists:\n{listing}"
    )


class ArtistTags:
    def __init__(self, path: Path = DEFAULT_PATH, llm=None, library=None):
        self.path = Path(path)
        self._llm = llm
        self._library = library  # only for `ready`: how many artists should be tagged
        self._lock = threading.Lock()
        self._tags: dict[str, dict] = self._load()

    def _load(self) -> dict[str, dict]:
        try:
            data = json.loads(self.path.read_text())
            return {k: {"vibes": [str(v) for v in e["vibes"]], "genres": [str(g) for g in e["genres"]]}
                    for k, e in data.items()}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return {}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".tags-")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(self._tags, f)
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def vibes(self, artist: str) -> set[str]:
        with self._lock:
            return set(self._tags.get(_key(artist), {}).get("vibes", ()))

    def genres(self, artist: str) -> set[str]:
        with self._lock:
            return set(self._tags.get(_key(artist), {}).get("genres", ()))

    def missing(self, artists: list[str]) -> list[str]:
        with self._lock:
            return [a for a in artists if _key(a) not in self._tags]

    @property
    def ready(self) -> bool:
        """True once at least 80% of the library's artists are tagged."""
        wanted = self._library.artists() if self._library else []
        if not wanted:
            return False
        return len(wanted) - len(self.missing(wanted)) >= READY_FRACTION * len(wanted)

    def _ask(self, names: list[str]) -> dict[str, dict]:
        """One batch, retried once; {} if both attempts fail."""
        for _ in range(2):
            try:
                answer = self._llm.complete_json(_prompt(names), SCHEMA)
                asked = {_key(n) for n in names}
                found = {}
                for item in answer["artists"]:
                    key = _key(item["name"])
                    if key not in asked:
                        continue
                    vibes = []
                    for v in item["vibes"]:
                        v = str(v).strip().lower()
                        if v in VIBES and v not in vibes:
                            vibes.append(v)
                    genres = [g for g in (str(g).strip().lower() for g in item["genres"]) if g]
                    found[key] = {"vibes": vibes[:3], "genres": genres[:2]}
                return found
            except (LLMError, KeyError, TypeError, AttributeError):
                continue
        return {}

    def tag_missing(self, artists: list[str], batch: int = 40) -> int:
        """Tag the artists not yet cached, `batch` per model call; returns how many got
        tagged. A batch that fails twice is skipped (tried again on the next run)."""
        todo = self.missing(artists)
        done = 0
        for i in range(0, len(todo), batch):
            found = self._ask(todo[i:i + batch])
            if not found:
                continue
            with self._lock:
                self._tags.update(found)
                self._save()
            done += len(found)
        return done
