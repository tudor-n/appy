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


def _dislike_items(rest: str, library_names) -> list[str]:
    """"Hello by Adele and Creep by Radiohead" -> two items. Library names that hold an
    "and" or "&" ("Simon & Garfunkel") are kept whole."""
    rest = rest.replace("\u2019", "'")
    kept = {}
    for name in sorted({n for n in library_names if re.search(r"&|\band\b", n, re.I)},
                       key=len, reverse=True):
        hit = re.search(re.escape(name), rest, re.I)
        if hit:
            token = f"\x00{len(kept)}\x00"
            kept[token] = hit.group(0)
            rest = rest[:hit.start()] + token + rest[hit.end():]
    items = []
    for item in _SPLIT.split(rest):
        for token, name in kept.items():
            item = item.replace(token, name)
        if item := _LEAD.sub("", item.strip()):
            items.append(item)
    return items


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
                for item in _dislike_items(rest, artists + titles):
                    item = _LEAD.sub("", item)
                    if " by " in item.lower():
                        i = item.lower().rindex(" by ")
                        title, artist = _clean(item[:i]), _clean(item[i + 4:])
                        if title and artist:
                            note.dislike_songs.add((title, artist))
                    elif _clean(item):
                        note.dislike_artists.add(_clean(item))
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

    @property
    def note(self) -> MusicNote:
        with self._lock:
            return self._note

    def refresh(self) -> None:
        if self.memory is None:
            return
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
        print(f"[music] note read: {sum(map(len, note.vibe_artists.values()))} artists, "
              f"{len(note.dislike_songs) + len(note.dislike_artists)} dislikes")

    def __call__(self) -> MusicNote:
        return self.note
