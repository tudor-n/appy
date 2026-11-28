"""How close a spoken name is to the songs and artists in Tudor's library.

Whisper mishears names over music ("call my bullies" for Karma Police), so a name is
scored on its words and on how it sounds: Metaphone codes per word, with voiced and
unvoiced consonants (B/P, D/T, G/K, V/F, Z/S) treated alike, compared with the word
breaks taken out ("car my" sounds like "karma"). The score is 0-100; dj.py decides
what to trust.

Sound alone is weak evidence: it never scores above PHONETIC_CAP, so only near-exact
words can skip Spotify's search, and names shorter than MIN_PHONETIC sounds aren't
compared by sound at all ("keys" and "kiss" are both just K-S), nor ever called a
mishearing (see can_be_misheard).

Names are compared as said: with or without a leading "the" ("killers" is The Killers),
and with numbers as digits whether written 3, three or III (Whisper writes words).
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
_NUMBERS = {w: str(n) for n, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
    "fifteen sixteen seventeen eighteen nineteen twenty".split())}
_NUMBERS.update({r: str(n) for n, r in enumerate(
    "i ii iii iv v vi vii viii ix x xi xii xiii xiv xv xvi xvii xviii xix xx".split(), start=1)})


def _fold(text: str) -> str:
    """Lowercase, no accents or apostrophes ("Flâneur" -> "flaneur", "don't" -> "dont")."""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return _APOSTROPHES.sub("", text)


def _words(text: str) -> str:
    text = text.replace("&", " and ").replace("+", " and ")
    text = re.sub(r"\bn\b", "and", re.sub(r"[\W_]+", " ", text))  # rock 'n' roll
    return " ".join(_NUMBERS.get(w, w) for w in text.split())


def _unversioned(text: str) -> str:
    text = _VERSION_SUFFIX.sub("", _fold(text))
    return _FEATURING.sub("", _VERSION_BRACKET.sub(" ", text))


def normalize(text: str, keep_brackets: bool = False) -> str:
    """Just the words of a name: no "feat.", " - Remastered 2011", "(Live)", "[Deluxe]",
    other brackets (unless `keep_brackets`), accents or punctuation; "&" is "and";
    numbers are digits ("III", "three" -> "3")."""
    text = _unversioned(text)
    return _words(text if keep_brackets else _BRACKET.sub(" ", text))


def _code(word: str) -> str:
    if word.isdigit():
        return word  # "1612" sounds like itself; Metaphone drops digits
    return jellyfish.metaphone(word).translate(_VOICED) if word.isascii() else ""


def phonetic(text: str) -> str:
    """How a name sounds: a Metaphone code per word, joined with spaces."""
    return " ".join(c for c in map(_code, normalize(text).split()) if c)


def _sounds(normalized: str) -> str:
    return phonetic(normalized).replace(" ", "")


def _bare(normalized: str) -> str:
    return normalized[4:] if normalized.startswith("the ") else normalized


def _said(normalized: str) -> set[str]:
    """A normalized name with and without a leading "the"."""
    return {f for f in (normalized, _bare(normalized)) if f}


def can_be_misheard(query: str) -> bool:
    """Whether a name has enough sounds to call a near miss a mishearing: "sadie" is one
    letter off Sade, but at two sounds that's as likely another name."""
    return len(_sounds(_bare(normalize(query)))) >= MIN_PHONETIC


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
    its artists ("kiss", "kiss by prince", "kiss prince"), with or without "the"."""
    forms = {s for f in _title_forms(title) for s in _said(f)}
    out = set(forms)
    for a in {s for a in artists for s in _said(normalize(a))}:
        out |= {f"{f} by {a}" for f in forms} | {f"{f} {a}" for f in forms}
    return out


def text_score(query: str, title: str, artists=()) -> float:
    """How well the words of `query` match a song (or, with no artists, an artist)."""
    return max((max(fuzz.ratio(q, n), fuzz.token_sort_ratio(q, n))
                for q in _said(normalize(query)) for n in names(title, artists)), default=0.0)


class _Index:
    def __init__(self, items: list, keys: list[set[str]]):
        self.items, self.owners, self.texts, self.codes = items, [], [], []
        for i, item_names in enumerate(keys):
            for n in sorted(item_names):
                self.owners.append(i)
                self.texts.append(n)
                self.codes.append(_sounds(n))
        self.owners = np.array(self.owners, dtype=np.int64)

    def best(self, query: str) -> tuple[object, float] | None:
        said = _said(normalize(query))
        if not said or not self.texts:
            return None
        scores = np.zeros(len(self.texts))
        for q in said:
            scores = np.maximum(scores, process.cdist([q], self.texts, scorer=fuzz.ratio)[0])
            scores = np.maximum(scores, process.cdist([q], self.texts, scorer=fuzz.token_sort_ratio)[0])
            code = _sounds(q)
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
                 _Index(artists, [_said(normalize(a)) for a in artists]))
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
