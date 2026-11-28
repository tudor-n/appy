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
_LEAD = re.compile(r"^(?:never\s+(?:play|wants?)|don'?t\s+play|no|skip|hates?|dislikes?)\s+", re.I)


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


def parse(text: str, library) -> MusicNote:
    """The note's lines against his library. Anything unreadable is skipped, never fatal."""
    note = MusicNote()
    try:
        artists, playlists = library.artists(), [p["name"] for p in library.playlists()]
    except Exception:
        artists, playlists = [], []
    for raw in (text or "").splitlines():
        try:
            line = raw.strip().lstrip("-*• ").strip()
            label, sep, rest = line.partition(":")
            if not sep:
                continue
            label = label.strip().strip("*_ ").lower()
            if label == "dislike":
                rest = _LEAD.sub("", rest.strip())
                if " by " in rest.lower():
                    i = rest.lower().rindex(" by ")
                    title, artist = _clean(rest[:i]), _clean(rest[i + 4:])
                    if title and artist:
                        note.dislike_songs.add((title, artist))
                elif _clean(rest):
                    note.dislike_artists.add(_clean(rest))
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
