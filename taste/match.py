"""How close a spoken name is to the songs and artists in Tudor's library.

Whisper mishears names over music ("call my bullies" for Karma Police), so a name is
scored on its words and on how it sounds: Metaphone codes per word, with voiced and
unvoiced consonants (B/P, D/T, G/K, V/F, Z/S) treated alike, compared with the word
breaks taken out ("car my" sounds like "karma"). The score is 0-100; dj.py decides
what to trust.

Sound alone is weak evidence: it never scores above PHONETIC_CAP, so only near-exact
words can skip Spotify's search, and names shorter than MIN_PHONETIC sounds aren't
compared by sound at all ("keys" and "kiss" are both just K-S).
"""
import re
import threading
import unicodedata

import jellyfish
import numpy as np
from rapidfuzz import fuzz, process

from taste.library import Library, Track

PHONETIC_CAP = 94  # below dj.LIBRARY_SURE: a sound-alike always gets checked on Spotify
MIN_PHONETIC = 4  # sounds in the query before sounding alike counts for anything

# What a " - ..." suffix or a bracket is when it's not part of the name
_VERSION = (r"\b(remaster(ed)?|live|version|mix|remix|edit|mono|stereo|demo|instrumental|"
            r"acoustic|single|extended|radio|deluxe|bonus|sessions?|original|from|feat|ft|"
            r"featuring|\d{4})\b")
_VERSION_SUFFIX = re.compile(r"\s+-\s+(?=.*" + _VERSION + r").*$")
_VERSION_BRACKET = re.compile(r"[(\[{][^)\]}]*" + _VERSION + r"[^)\]}]*[)\]}]")
_FEATURING = re.compile(r"\s(feat|ft|featuring)\b\.?\s+\S.*$")  # not "Little Feat"
_BRACKET = re.compile(r"[(\[{][^)\]}]*[)\]}]")
_TRAILING_BRACKET = re.compile(r"[(\[{]([^)\]}]*)[)\]}]\s*$")
_APOSTROPHES = re.compile(r"[’‘`´']")
_VOICED = str.maketrans("BDGVZ", "PTKFS")


def _fold(text: str) -> str:
    """Lowercase, no accents or apostrophes ("Flâneur" -> "flaneur", "don't" -> "dont")."""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return _APOSTROPHES.sub("", text)


def _words(text: str) -> str:
    text = text.replace("&", " and ").replace("+", " and ")
    text = re.sub(r"\bn\b", "and", re.sub(r"[\W_]+", " ", text))  # rock 'n' roll
    return " ".join(text.split())


def _unversioned(text: str) -> str:
    text = _VERSION_SUFFIX.sub("", _fold(text))
    return _FEATURING.sub("", _VERSION_BRACKET.sub(" ", text))


def normalize(text: str, keep_brackets: bool = False) -> str:
    """Just the words of a name: no "feat.", " - Remastered 2011", "(Live)", "[Deluxe]",
    other brackets (unless `keep_brackets`), accents or punctuation; "&" is "and"."""
    text = _unversioned(text)
    return _words(text if keep_brackets else _BRACKET.sub(" ", text))


def _code(word: str) -> str:
    if word.isdigit():
        return word  # "1612" sounds like itself; Metaphone drops digits
    return jellyfish.metaphone(word).translate(_VOICED) if word.isascii() else ""


def phonetic(text: str) -> str:
    """How a name sounds: a Metaphone code per word, joined with spaces."""
    return " ".join(c for c in map(_code, normalize(text).split()) if c)


def _title_forms(title: str) -> set[str]:
    """A title, with and without its brackets, plus a trailing bracket on its own:
    "Don't You (Forget About Me)" is also called "Forget About Me"."""
    forms = {normalize(title), normalize(title, keep_brackets=True)}
    alt = _TRAILING_BRACKET.search(_unversioned(title))
    if alt:
        forms.add(_words(alt.group(1)))
    return {f for f in forms if f}


def names(title: str, artists=()) -> set[str]:
    """Everything a song might be asked for by: its title forms, alone and with each of
    its artists ("kiss", "kiss by prince", "kiss prince")."""
    forms = _title_forms(title)
    out = set(forms)
    for a in filter(None, (normalize(a) for a in artists)):
        out |= {f"{f} by {a}" for f in forms} | {f"{f} {a}" for f in forms}
    return out


def text_score(query: str, title: str, artists=()) -> float:
    """How well the words of `query` match a song (or, with no artists, an artist)."""
    q = normalize(query)
    if not q:
        return 0.0
    return max((max(fuzz.ratio(q, n), fuzz.token_sort_ratio(q, n)) for n in names(title, artists)),
               default=0.0)


class _Index:
    def __init__(self, items: list, keys: list[set[str]]):
        self.items, self.owners, self.texts, self.codes = items, [], [], []
        for i, item_names in enumerate(keys):
            for n in sorted(item_names):
                self.owners.append(i)
                self.texts.append(n)
                self.codes.append(phonetic(n).replace(" ", ""))
        self.owners = np.array(self.owners, dtype=np.int64)

    def best(self, query: str) -> tuple[object, float] | None:
        q = normalize(query)
        if not q or not self.texts:
            return None
        scores = np.maximum(process.cdist([q], self.texts, scorer=fuzz.ratio)[0],
                            process.cdist([q], self.texts, scorer=fuzz.token_sort_ratio)[0])
        code = phonetic(q).replace(" ", "")
        if len(code) >= MIN_PHONETIC:
            sound = process.cdist([code], self.codes, scorer=fuzz.ratio)[0]
            scores = np.maximum(scores, np.minimum(sound, PHONETIC_CAP))
        i = int(np.argmax(scores))  # first of equals: items are in preference order
        return self.items[self.owners[i]], round(float(scores[i]), 1)


class Matcher:
    """The library's closest track or artist to a spoken name. Indexes lazily and again
    whenever the library is rebuilt or reloaded."""

    def __init__(self, library: Library):
        self.library = library
        self._lock = threading.Lock()
        self._built_at: float | None = None
        self._tracks: _Index | None = None
        self._artists: _Index | None = None

    def refresh(self) -> None:
        """Index the library now (e.g. right after it's built, off the turn's thread)."""
        built_at = self.library.built_at
        # Equal scores go to his liked songs, then the plainest version ("Whiplash -
        # Remastered" over "Whiplash - Live At The Espace Balard, ...")
        tracks = sorted(self.library.tracks(), key=lambda t: (not t.liked, len(t.title)))
        artists = self.library.artists()
        index = (_Index(tracks, [names(t.title, t.artists) for t in tracks]),
                 _Index(artists, [{normalize(a)} for a in artists]))
        with self._lock:
            self._built_at, (self._tracks, self._artists) = built_at, index

    def best(self, query: str, kind: str) -> tuple[Track | str, float] | None:
        """(the closest Track for kind "track", artist name for "artist", its score) or
        None: the library isn't indexed yet, or it's empty."""
        if kind not in ("track", "artist") or not self.library.ready:
            return None
        if self.library.built_at != self._built_at:
            self.refresh()
        with self._lock:
            index = self._tracks if kind == "track" else self._artists
        return index.best(query) if index else None
