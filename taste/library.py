"""A cached index of Tudor's Spotify music: his liked songs plus the tracks of every
playlist in his library, merged by track URI. Playlists Appy made (`Made by Appy`: Appy
Radio, generated ones) are listed by name but add no tracks: they're Appy's picks. Later features (mishearing fixes, vibe
picks, auto-DJ, playlists) read it instead of calling Spotify per turn.

`ensure_fresh()` is meant for a background thread; the in-memory state is swapped in
whole under a lock so a turn thread calling `tracks()` never sees a half-built index.
"""
import json
import os
import tempfile
import threading
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from spotify import SpotifyError

MADE_BY_APPY = "Made by Appy"
DEFAULT_PATH = Path.home() / ".cache" / "appy" / "library.json"


@dataclass(frozen=True)
class Track:
    uri: str
    title: str
    artists: tuple[str, ...]
    album: str
    album_uri: str
    liked: bool
    playlists: tuple[str, ...]

    @property
    def artist(self) -> str:
        return self.artists[0] if self.artists else ""

    @property
    def label(self) -> str:
        return f"{self.title} by {self.artist}" if self.artist else self.title


class Library:
    def __init__(self, path: Path = DEFAULT_PATH, spotify=None, clock=time.time):
        self.path = Path(path)
        self._spotify = spotify
        self._clock = clock
        self._lock = threading.Lock()
        self._built_at: float | None = None
        self._tracks: list[Track] = []
        self._playlists: list[dict] = []
        self._by_uri: dict[str, Track] = {}

    @property
    def ready(self) -> bool:
        with self._lock:
            return self._built_at is not None

    @property
    def built_at(self) -> float | None:
        """When the index in memory was built (changes on every build or load)."""
        with self._lock:
            return self._built_at

    def tracks(self) -> list[Track]:
        with self._lock:
            return list(self._tracks)

    def playlists(self) -> list[dict]:
        with self._lock:
            return [dict(p) for p in self._playlists]

    def by_uri(self, uri: str) -> Track | None:
        with self._lock:
            return self._by_uri.get(uri)

    def artists(self) -> list[str]:
        """Distinct artists, most tracks first (ties keep library order)."""
        counts = Counter(a for t in self.tracks() for a in t.artists)
        return sorted(counts, key=lambda a: -counts[a])

    def _swap(self, built_at: float, tracks: list[Track], playlists: list[dict]) -> None:
        with self._lock:
            self._built_at, self._tracks, self._playlists = built_at, tracks, playlists
            self._by_uri = {t.uri: t for t in tracks}

    def load(self) -> bool:
        """Read the cache; False if it's missing or unreadable."""
        try:
            data = json.loads(self.path.read_text())
            tracks = [Track(uri=t["uri"], title=t["title"], artists=tuple(t["artists"]),
                            album=t["album"], album_uri=t["album_uri"], liked=bool(t["liked"]),
                            playlists=tuple(t["playlists"])) for t in data["tracks"]]
            playlists = [dict(p) for p in data["playlists"]]
            built_at = float(data["built_at"])
        except (OSError, ValueError, KeyError, TypeError):
            return False
        self._swap(built_at, tracks, playlists)
        return True

    def _save(self, built_at: float, tracks: list[Track], playlists: list[dict]) -> None:
        data = {"built_at": built_at, "playlists": playlists,
                "tracks": [{"uri": t.uri, "title": t.title, "artists": list(t.artists),
                            "album": t.album, "album_uri": t.album_uri, "liked": t.liked,
                            "playlists": list(t.playlists)} for t in tracks]}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".library-")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(data, f)
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def build(self) -> None:
        """Fetch liked songs and every playlist from Spotify, then cache the merge."""
        sp = self._spotify
        me = sp.user_id()
        merged: dict[str, dict] = {}

        def add(summary: dict, liked: bool, playlist: str | None) -> None:
            entry = merged.setdefault(summary["uri"], {**summary, "liked": False, "playlists": []})
            entry["liked"] = entry["liked"] or liked
            if playlist and playlist not in entry["playlists"]:
                entry["playlists"].append(playlist)

        for s in sp.saved_tracks_full():
            add(s, True, None)
        playlists = []
        for p in sp.my_playlists_full():
            appys = p["description"] == MADE_BY_APPY
            playlists.append({"name": p["name"], "uri": p["uri"], "id": p["id"],
                              "owner_is_tudor": p["owner_id"] == me, "made_by_appy": appys})
            if appys:  # Appy Radio and the playlists Appy made: his picks, not Tudor's taste
                continue
            try:
                found = sp.playlist_tracks(p["id"])
            except SpotifyError as e:  # others' playlists 403; one bad list mustn't sink the index
                print(f"[music] library: skipped {p['name']} ({e})")
                continue
            for s in found:
                add(s, False, p["name"])
        tracks = [Track(uri=e["uri"], title=e["title"], artists=tuple(e["artists"]),
                        album=e["album"], album_uri=e["album_uri"], liked=e["liked"],
                        playlists=tuple(e["playlists"])) for e in merged.values()]
        built_at = self._clock()
        self._save(built_at, tracks, playlists)
        self._swap(built_at, tracks, playlists)

    def ensure_fresh(self, max_age: float = 86400) -> None:
        """Build when there's no usable cache or it's older than `max_age` seconds."""
        if not self.ready:
            self.load()
        with self._lock:
            built_at = self._built_at
        if built_at is None or self._clock() - built_at > max_age:
            self.build()

    def mark_stale(self) -> None:
        """Make the next ensure_fresh() rebuild (a playlist was just made or changed)."""
        with self._lock:
            if self._built_at is None:
                return
            self._built_at = 0.0
            tracks, playlists = self._tracks, self._playlists
        try:
            self._save(0.0, tracks, playlists)
        except OSError:
            pass
