"""What Tudor's music note says, in the shape the picker uses, and how it gets read.

The note lives in his long-term memory (slug "music") as plain lines:
  - Heavy: I play Metallica and Megadeth, and the Metallica playlist
  - Dislike: never play Hello by Adele.      (a song)
  - Dislike: Nickelback.                     (an artist)
`parse` turns that into a `MusicNote`; `NoteReader` keeps the latest one for the picker,
which takes a `MusicNote` or a zero-arg callable returning one."""
import json
import re
import threading
from dataclasses import dataclass, field

from taste.match import normalize
from taste.tags import VIBES

SLUG = "music"
GIST = ("Lines labelled with a vibe list what Tudor plays for it; "
        "'Dislike:' lines list what he never wants.")
_VIBE_LABELS = {v.lower() for v in VIBES}
# words in front of what he dislikes ("never play Hello by Adele") that aren't the name
_LEAD = re.compile(
    r"^(?:(?:i|tudor|he)\s+)?(?:never\s+(?:play|wants?|listens?\s+to|likes?)"
    r"|(?:don'?t|doesn'?t|do\s+not|does\s+not)\s+(?:play|like|want|listen\s+to)"
    r"|hates?|dislikes?)\s+|^(?:no|skip)\s+", re.I)
_SPLIT = re.compile(r"\s*(?:[,;]|\s&\s|\band\b)\s*", re.I)


@dataclass
class MusicNote:
    vibe_artists: dict[str, set[str]] = field(default_factory=dict)    # vibe -> artists he likes for it
    vibe_playlists: dict[str, set[str]] = field(default_factory=dict)  # vibe -> playlist names
    dislike_songs: set[tuple[str, str]] = field(default_factory=set)   # (title, artist)
    dislike_artists: set[str] = field(default_factory=set)


def _found(text: str, names) -> set[str]:
    """The names from his library that appear in `text`, on word boundaries."""
    hay = f" {normalize(text)} "
    out = set()
    for name in names:
        n = normalize(name)
        if n and f" {n} " in hay:
            out.add(name)
    return out


def _clean(text: str) -> str:
    return text.strip().strip("*_\"'“”").strip().rstrip(".").strip().strip("\"'“”").strip()


_QUOTED = re.compile(r"[\"\u201c]([^\"\u201c\u201d]*)[\"\u201d]")
_SEPS = re.compile(r"(\s*(?:[,;]|\s&\s|\band\b)\s*)", re.I)


def dislike_line(song: str | None, artist: str) -> str:
    """The note line for a dislike, in the form `parse` reads back exactly. Names are quoted
    so "and", "&" and commas inside them never split; double quotes inside a name become
    single quotes."""
    def q(name: str) -> str:
        return '"' + re.sub(r"[\"\u201c\u201d]", "'", name).strip() + '"'
    what = f"{q(song)} by {q(artist)}" if song else q(artist)
    return f"- Dislike: Tudor doesn't like {what}."


def _library_artist_set(library_artists) -> set[str]:
    return {normalize(a) for a in library_artists}


def _dislike_items(rest: str, library_names, library_artists) -> list[tuple[str, str | None]]:
    """What a Dislike line says, as (name, None) for an artist or (title, artist) for a song.
    Quoted names are whole. Otherwise "Hello by Adele and Creep by Radiohead" is two songs, a
    piece with no "by" ahead of one that has it is part of that title ("Salt and Pepper by
    X"), and bare names split on "and" only when every part is a library artist."""
    rest = rest.replace("\u2019", "'")
    quoted: dict[str, str] = {}

    def hide(m):
        token = f"\x01{len(quoted)}\x01"
        quoted[token] = m.group(1).strip()
        return token
    rest = _QUOTED.sub(hide, rest)
    kept: dict[str, str] = {}  # library names with "&"/"and" in them stay whole
    for name in sorted({n for n in library_names if re.search(r"&|\band\b", n, re.I)},
                       key=len, reverse=True):
        if hit := re.search(re.escape(name), rest, re.I):
            token = f"\x00{len(kept)}\x00"
            kept[token] = hit.group(0)
            rest = rest[:hit.start()] + token + rest[hit.end():]

    def restore(text: str, with_quoted: bool = True) -> str:
        for token, name in kept.items():
            text = text.replace(token, name)
        if with_quoted:
            for token, name in quoted.items():
                text = text.replace(token, name)
        return text

    parts = _SEPS.split(rest)  # piece, separator, piece, ...
    frags = [(parts[i], parts[i + 1] if i + 1 < len(parts) else "") for i in range(0, len(parts), 2)]
    out: list[tuple[str, str | None]] = []
    pending: list[tuple[str, str]] = []
    for frag, sep in frags:
        pending.append((frag, sep))
        if " by " in frag.lower():
            text = "".join(f + (sp if k < len(pending) - 1 else "")
                           for k, (f, sp) in enumerate(pending))
            pending = []
            text = _LEAD.sub("", text.strip())
            i = text.lower().rindex(" by ")
            title, artist = _clean(text[:i]), _clean(text[i + 4:])
            if title and artist:
                out.append((restore(title), restore(artist)))
    bare = "".join(f + sp for f, sp in pending).strip()
    known = _library_artist_set(library_artists)
    for piece in re.split(r"\s*[,;]\s*", bare):
        piece = _LEAD.sub("", piece.strip())
        if not _clean(piece):
            continue
        names = [piece]
        if "\x01" not in piece:
            split = [restore(_clean(x), False) for x in re.split(r"\s+and\s+|\s+&\s+", piece, flags=re.I)]
            if len(split) > 1 and all(normalize(x) in known for x in split):
                names = split
        for n in names:
            if n := restore(_clean(n)):
                out.append((n, None))
    return out


def parse(text: str, library) -> MusicNote:
    """The note's lines against his library. Anything unreadable is skipped, never fatal."""
    note = MusicNote()
    try:
        artists, playlists = library.artists(), [p["name"] for p in library.playlists()]
        titles = [t.title for t in library.tracks()]
    except Exception:
        artists, playlists, titles = [], [], []
    for raw in (text or "").splitlines():
        try:
            line = raw.strip().lstrip("-*\u2022 ").strip()
            label, sep, rest = line.partition(":")
            if not sep:
                continue
            label = label.strip().strip("*_ ").lower()
            if label in ("dislike", "dislikes"):
                rest = _LEAD.sub("", rest.replace("\u2019", "'").strip())
                for first, second in _dislike_items(rest, artists + titles, artists):
                    if second is None:
                        note.dislike_artists.add(first)
                    else:
                        note.dislike_songs.add((first, second))
            elif label in _VIBE_LABELS:
                if found := _found(rest, artists):
                    note.vibe_artists.setdefault(label, set()).update(found)
                if found := _found(rest, playlists):
                    note.vibe_playlists.setdefault(label, set()).update(found)
        except Exception:
            continue
    return note


def ensure_note(memory) -> None:
    """Create the music note if it's missing (so it has a gist in the index). Never fatal."""
    if memory is None:
        return
    try:
        data = json.loads(memory.read(SLUG))
        if "text" in data or "no memory note" not in str(data.get("error", "")):
            return  # there already, or the Mac is unreachable: don't write blindly
        memory.remember(GIST, slug=SLUG)
        print("[music] created the music note")
    except Exception as exc:
        print(f"[music] couldn't check the music note ({type(exc).__name__}: {exc})")


class NoteReader:
    """The latest music note, for the picker. `note` never waits on the network or raises:
    it's the last note read (empty until the first read works). `refresh()` re-reads it."""

    def __init__(self, memory, library):
        self.memory, self._library = memory, library
        self._note = MusicNote()
        self._lock = threading.Lock()
        # pickers holding session-only dislikes: a successful read makes the note the truth
        self.pickers: list = []

    @property
    def note(self) -> MusicNote:
        with self._lock:
            return self._note

    def refresh(self) -> None:
        if self.memory is None:
            return
        marks = [(p, p.dislike_mark()) for p in self.pickers]
        try:
            data = json.loads(self.memory.read(SLUG))
            if "text" not in data:
                print(f"[music] note not read: {data.get('error', 'no text')}")
                return
            note = parse(str(data["text"]), self._library)
        except Exception as exc:
            print(f"[music] note not read ({type(exc).__name__}: {exc})")
            return
        with self._lock:
            self._note = note
        for picker, mark in marks:
            picker.clear_dislikes(mark)
        print(f"[music] note read: {sum(map(len, note.vibe_artists.values()))} artists, "
              f"{len(note.dislike_songs) + len(note.dislike_artists)} dislikes")

    def __call__(self) -> MusicNote:
        return self.note
