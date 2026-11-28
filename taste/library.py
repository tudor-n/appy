"""A cached index of Tudor's Spotify music: his liked songs plus the tracks of every
playlist in his library, merged by track URI. Playlists Appy made (`Made by Appy`: Appy
Radio, generated ones) are listed by name but add no tracks: they're Appy's picks. Later features (mishearing fixes, vibe
picks, auto-DJ, playlists) read it instead of calling Spotify per turn.

Building is for a background thread (taste.maintenance keeps it fresh: `due()`); the
in-memory state is swapped in whole under a lock so a turn thread calling `tracks()` never
sees a half-built index. `mark_stale()` (Appy edited a playlist) makes it due again, also
when it lands while a build is running: a generation counter says whether the index
in memory was built after the last mark.
"""
import html
import json
import os
import tempfile
import threading
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from spotify import SpotifyRateLimited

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
        self._generation = 0  # bumped by mark_stale()
        self._built_gen = -1  # the generation the index in memory was built at (none yet)
        self._version = 0  # bumped whenever new contents are swapped in (build or load)

    @property
    def ready(self) -> bool:
        with self._lock:
            return self._built_at is not None

    @property
    def built_at(self) -> float | None:
        """When the index in memory was built (changes on every build or load)."""
        with self._lock:
            return self._built_at

    @property
    def version(self) -> int:
        """Changes whenever the index in memory is replaced (a build or a load)."""
        with self._lock:
            return self._version

    def due(self, max_age: float = 86400) -> bool:
        """Whether it should be built: never built (nor loaded), older than `max_age`
        seconds, or marked stale since the index in memory was built."""
        with self._lock:
            built_at, stale = self._built_at, self._built_gen != self._generation
        return built_at is None or stale or self._clock() - built_at > max_age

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

    def _swap(self, built_at: float, tracks: list[Track], playlists: list[dict],
              generation: int | None = None) -> None:
        """`generation`: what a build started at (None for a load: the cache is as good as
        it says, its built_at tells its age)."""
        with self._lock:
            self._built_at, self._tracks, self._playlists = built_at, tracks, playlists
            self._by_uri = {t.uri: t for t in tracks}
            self._built_gen = self._generation if generation is None else generation
            self._version += 1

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
        """Fetch liked songs and every playlist from Spotify, then cache the merge. A
        playlist that can't be read is skipped; a rate limit stops the whole build
        (SpotifyRateLimited), keeping the index and cache as they were: calling on for the
        other playlists would only extend it."""
        sp = self._spotify
        with self._lock:
            generation = self._generation  # a mark_stale() from here on means build again
        me = sp.user_id()
        merged: dict[str, dict] = {}

        def add(summary: dict, liked: bool, playlist: str | None) -> None:
            entry = merged.setdefault(summary["uri"], {**summary, "liked": False, "playlists": []})
            entry["liked"] = entry["liked"] or liked
            if playlist and playlist not in entry["playlists"]:
                entry["playlists"].append(playlist)

        listed = sp.my_playlists_full()  # first: blocked, it fails before the liked songs
        for s in sp.saved_tracks_full():
            add(s, True, None)
        playlists = []
        for p in listed:
            # Spotify sends descriptions HTML-escaped (radio.py and playlists.py read it alike)
            appys = html.unescape(p.get("description") or "").strip() == MADE_BY_APPY
            playlists.append({"name": p["name"], "uri": p["uri"], "id": p["id"],
                              "owner_is_tudor": p["owner_id"] == me, "made_by_appy": appys})
            if appys:  # Appy Radio and the playlists Appy made: his picks, not Tudor's taste
                continue
            try:
                found = sp.playlist_tracks(p["id"])
            except SpotifyRateLimited:
                raise
            except Exception as e:  # others' playlists 403; one bad list mustn't sink the index
                print(f"[music] library: skipped {p['name']} ({type(e).__name__}: {e})")
                continue
            for s in found:
                add(s, False, p["name"])
        tracks = [Track(uri=e["uri"], title=e["title"], artists=tuple(e["artists"]),
                        album=e["album"], album_uri=e["album_uri"], liked=e["liked"],
                        playlists=tuple(e["playlists"])) for e in merged.values()]
        built_at = self._clock()
        with self._lock:
            stale = self._generation != generation
        self._save(0.0 if stale else built_at, tracks, playlists)  # a restart builds it again
        self._swap(built_at, tracks, playlists, generation)

    def ensure_fresh(self, max_age: float = 86400) -> None:
        """Load the cache if nothing is in memory, then build if it's due."""
        if not self.ready:
            self.load()
        if self.due(max_age):
            self.build()

    def mark_stale(self) -> None:
        """Make it due (a playlist was just made or changed), even mid-build; the index in
        memory keeps serving meanwhile. The cache on disk is marked too, so a restart
        rebuilds."""
        with self._lock:
            self._generation += 1
            if self._built_at is None:
                return
            tracks, playlists = self._tracks, self._playlists
        try:
            self._save(0.0, tracks, playlists)
        except OSError:
            pass
