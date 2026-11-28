"""Vibe tags: the model labels each artist in Tudor's library once (1-3 vibes from a fixed
list, up to 2 genre words) and the answers are cached, so picking music by vibe is a
lookup, never a model call on the turn's path.
"""
import json
import os
import tempfile
import threading
import unicodedata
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

def schema_for(names: list[str]) -> dict:
    """Exactly one entry per asked artist: without minItems the constrained model likes to
    answer `{"artists": []}` on longer prompts."""
    return {
        "type": "object",
        "properties": {"artists": {"type": "array", "minItems": len(names), "maxItems": len(names),
                                   "items": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "enum": list(names)},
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


def _fold(name: str) -> str:
    """Spelling-insensitive form, to match an echoed name ("Beyonce") to the asked one."""
    decomposed = unicodedata.normalize("NFKD", name)
    bare = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(bare.casefold().split())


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
        self._version = 0  # bumped whenever the tags change, so readers can cache cheaply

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

    @property
    def version(self) -> int:
        return self._version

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
        """One batch, retried once; {} if both attempts fail. Keyed like the cache, by the
        asked name; artists the model gave no valid vibes for are left out."""
        originals = {_fold(n): n for n in names}
        for _ in range(2):
            try:
                answer = self._llm.complete_json(_prompt(names), schema_for(names))
                found = {}
                for item in answer["artists"]:
                    name = originals.get(_fold(item["name"]))
                    if name is None:
                        continue
                    vibes = []
                    for v in item["vibes"]:
                        v = str(v).strip().lower()
                        if v in VIBES and v not in vibes:
                            vibes.append(v)
                    if not vibes:
                        continue
                    genres = [g for g in (str(g).strip().lower() for g in item["genres"]) if g]
                    found[_key(name)] = {"vibes": vibes[:3], "genres": genres[:2]}
                if found:
                    return found
            except (LLMError, KeyError, TypeError, AttributeError):
                continue
        return {}

    def tag_missing(self, artists: list[str], batch: int = 40) -> int:
        """Tag the artists not yet cached, `batch` per model call; returns how many got
        tagged. A batch that fails twice is skipped (tried again on the next run); after two
        such batches in a row the model is presumably down or refusing, so stop."""
        todo = self.missing(artists)
        done = failed_in_a_row = 0
        for i in range(0, len(todo), batch):
            found = self._ask(todo[i:i + batch])
            if not found:
                failed_in_a_row += 1
                if failed_in_a_row >= 2:
                    break
                continue
            failed_in_a_row = 0
            with self._lock:
                self._tags.update(found)
                self._version += 1
                self._save()
            done += len(found)
        return done
