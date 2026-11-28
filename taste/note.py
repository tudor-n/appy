"""What Tudor's music note says, in the shape the picker uses. Parsing the note into this
(and reading it live) is added here later; the picker takes a `MusicNote` or a zero-arg
callable returning one."""
from dataclasses import dataclass, field


@dataclass
class MusicNote:
    vibe_artists: dict[str, set[str]] = field(default_factory=dict)    # vibe -> artists he likes for it
    vibe_playlists: dict[str, set[str]] = field(default_factory=dict)  # vibe -> playlist names
    dislike_songs: set[tuple[str, str]] = field(default_factory=set)   # (title, artist)
    dislike_artists: set[str] = field(default_factory=set)
