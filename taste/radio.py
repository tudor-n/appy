"""Appy Radio: the private playlist the auto-DJ plays from, so Spotify (and Riff, and
Tudor's phone) show a real context with what's coming next.

It is the playlist among Tudor's own named exactly `Appy Radio` with the description
`Made by Appy`. Its id is kept in memory once found or made, and trusted for TRUST_S after
the last find or create: listing all his playlists on every auto-DJ start helped get Appy
rate-limited (seen live). Tudor may delete or rename it in Spotify at any time (Review
Focus 3):
- `ensure()` looks it up again in his playlist list once that window is over, or when
  asked (`refresh`: every `start` does, since it replaces the contents; appends and trims
  trust the window): a deleted one is gone from that list even though, as its
  owner, writes to it still work; a renamed one is his now and left alone. Either way a new
  one is made. Within the window, appends to a deleted one that still takes writes go on.
- When the list can't be read (rate-limited, Spotify down), a known id is used on.
- a 404 on the remembered id (`append`, `trim`) finds it again by name, or makes it, and
  retries once. A 403 is an error, not a deletion: never a new playlist for it.
- With several `Appy Radio`s (made elsewhere, or by an older version), the remembered one
  is kept, else the first in his list, every time and after a restart; none is made
  while one exists.

All methods may be called from a turn and from the auto-DJ's watcher at once: one lock
keeps their reads and writes of the playlist in order. Errors are SpotifyError /
SpotifyAuthError, for the caller to turn into a sentence.
"""
import html
import threading
import time

from spotify import SpotifyError
from taste.library import MADE_BY_APPY

NAME = "Appy Radio"
KEEP = 50  # songs already played that stay in it
# A playlist made a moment ago may not be in Spotify's list of his playlists yet: trust
# the one just made for this long rather than make a second
LIST_LAG_S = 60.0
TRUST_S = 10 * 60.0


def _gone(e: SpotifyError) -> bool:
    """The remembered playlist was deleted: look again. Only a 404 says so; a 403 (a
    missing permission, or Spotify refusing for its own reasons) leaves the playlist as it
    is, so making another each time would only pile up Appy Radios."""
    return e.status == 404


class AppyRadio:
    def __init__(self, spotify, library, clock=time.monotonic):
        self._spotify = spotify
        self._library = library  # marked stale when a new playlist is made
        self._clock = clock
        self._lock = threading.RLock()
        self._id: str | None = None
        self._uri: str | None = None
        self._made_at: float | None = None
        self._trusted_at: float | None = None  # last find or create of the id in use
        self._dead: set[str] = set()  # ids that 404'd: never picked again this run

    @property
    def context_uri(self) -> str | None:
        """Appy Radio's URI once found or made (what `currently_playing` reports while
        it plays), else None."""
        with self._lock:
            return self._uri

    def _current(self) -> dict:
        return {"id": self._id, "uri": self._uri}

    def _find(self) -> dict | None:
        me = self._spotify.user_id()
        found = [p for p in self._spotify.my_playlists_full()
                 if p.get("owner_id") == me and p.get("name") == NAME and p.get("id")
                 and html.unescape(p.get("description") or "").strip() == MADE_BY_APPY
                 and p["id"] not in self._dead]
        # the one in use, else the first listed: the same choice every time
        return next((p for p in found if p["id"] == self._id), found[0] if found else None)

    def ensure(self, refresh: bool = False) -> dict:
        """{id, uri} of Appy Radio: the one in use if found or made in the last TRUST_S
        (unless `refresh`), else found among Tudor's playlists or made now."""
        with self._lock:
            if self._id and not refresh and self._trusted_at is not None \
                    and self._clock() - self._trusted_at < TRUST_S:
                return self._current()
            try:
                found = self._find()
            except SpotifyError:
                if self._id:  # can't look: the one we know is the best bet
                    return self._current()
                raise
            if found:
                self._id, self._uri = found["id"], found["uri"]
                self._trusted_at = self._clock()
                return self._current()
            just_made = self._made_at is not None and self._clock() - self._made_at < LIST_LAG_S
            if self._id and just_made:
                return self._current()
            made = self._spotify.create_playlist(NAME, MADE_BY_APPY, public=False)
            self._id, self._uri, self._made_at = made["id"], made["uri"], self._clock()
            self._trusted_at = self._made_at
            print("[music] made a new Appy Radio playlist", flush=True)
            self._library.mark_stale()
            return self._current()

    def _on_radio(self, write):
        """`write(playlist_id)`, again on a found-again or new Appy Radio if the
        remembered one is gone."""
        with self._lock:
            pid = self._id or self.ensure()["id"]
            try:
                return write(pid)
            except SpotifyError as e:
                if not _gone(e):
                    raise
                print(f"[music] Appy Radio went away ({e.status}); finding or making it again",
                      flush=True)
                self._dead.add(pid)
                self._id = self._uri = self._trusted_at = None
                return write(self.ensure()["id"])

    def start(self, seed, upcoming, device, position_ms: int = 0) -> None:
        """Make Appy Radio exactly `seed` then `upcoming` (Tracks) and play it from the
        seed on `device`. Always looks the radio up first (the client's list is at most a
        minute old): replacing a playlist Tudor renamed to keep would wipe his songs."""
        with self._lock:
            self.ensure(refresh=True)
            uris = list(dict.fromkeys([seed.uri] + [t.uri for t in upcoming]))
            self._on_radio(lambda pid: self._spotify.replace_playlist(pid, uris))
            self._spotify.play(device, context_uri=self._uri, offset_uri=seed.uri,
                               **({"position_ms": position_ms} if position_ms else {}))

    def append(self, tracks) -> None:
        uris = [t.uri for t in tracks]
        if uris:
            self._on_radio(lambda pid: self._spotify.add_to_playlist(pid, uris))

    def remove(self, uris) -> None:
        """Take these songs out of Appy Radio (every copy)."""
        uris = list(dict.fromkeys(uris))
        if uris:
            self._on_radio(lambda pid: self._spotify.remove_from_playlist(pid, uris))

    def trim(self, keep: int = KEEP) -> int:
        """Drop the oldest songs so at most `keep` played ones stay before the one
        playing (all of it counts as played when the radio isn't what's playing).
        Removing goes by URI, every copy, so a song that's also still ahead stays.
        Returns how many entries went."""
        with self._lock:
            contents = [t["uri"] for t in self._on_radio(self._spotify.playlist_tracks)]
            try:
                now = self._spotify.currently_playing()
            except Exception:  # no position known: the newest `keep` stay
                now = None
            pos = len(contents)
            if now and now.get("context_uri") == self._uri and now.get("uri") in contents:
                pos = contents.index(now["uri"])
            drop = contents[:max(0, pos - keep)]
            ahead = set(contents[len(drop):])
            gone = list(dict.fromkeys(u for u in drop if u not in ahead))
            if not gone:
                return 0
            self._on_radio(lambda pid: self._spotify.remove_from_playlist(pid, gone))
            return sum(1 for u in contents if u in set(gone))
