"""Choosing songs from Tudor's library for a vibe, or to carry on from a seed song.

Candidates are tracks whose artists carry a requested vibe (ArtistTags) or whose playlist
names contain a requested word. Each is weighted x4 if his music note lists the artist
(or playlist) for the vibe, x2 if he liked the song, else x1, and drawn without
replacement. Never picked: his dislikes, anything in `exclude`, anything played in the
last two hours; no artist more than twice in a row, counting what was played just before
(`played()`), so top-ups by the auto-DJ don't stack a third. Too few candidates widens to
neighbouring vibes, then to liked songs; the 2-hour rule is only dropped, as a last resort,
when that would leave nothing at all.

`note` is a `MusicNote` or a zero-arg callable returning one (read afresh on each pick),
or None. Per-track vibes are computed once per (library build, tag contents), so a pick is
a few dictionary lookups plus the draw. Safe to call from several threads.
"""
import random
import threading
import time

from taste.match import normalize
from taste.note import MusicNote

NOT_READY = "I'm still learning your library, give me a minute."
NO_REPEAT_SECONDS = 2 * 3600
MAX_IN_A_ROW = 2
NOTE_WEIGHT, LIKED_WEIGHT, PLAIN_WEIGHT = 4, 2, 1
HISTORY_LIMIT = 500

_NONE = frozenset()
_EDGES = [("chill", "mellow"), ("mellow", "smooth"), ("heavy", "energetic"), ("energetic", "dark"),
          ("upbeat", "party"), ("party", "energetic"), ("sad", "mellow"), ("mellow", "nostalgic"),
          ("focus", "chill"), ("romantic", "smooth"), ("smooth", "mellow")]
NEIGHBOURS: dict[str, set[str]] = {}
for _a, _b in _EDGES:
    NEIGHBOURS.setdefault(_a, set()).add(_b)
    NEIGHBOURS.setdefault(_b, set()).add(_a)


class TasteNotReady(Exception):
    """The library index or the artist tags aren't built yet; the message is speakable."""


class _Index:
    """Everything about the library the picker needs, derived once."""

    def __init__(self, tracks, tags):
        self.tracks = tracks
        self.norm_artists = [tuple(normalize(a) for a in t.artists) for t in tracks]
        self.norm_title = [normalize(t.title) for t in tracks]
        self.vibes = []
        self.by_vibe: dict[str, list[int]] = {}
        self.by_playlist: dict[str, list[int]] = {}  # lowercased playlist name
        cache: dict[str, set[str]] = {}
        for i, t in enumerate(tracks):
            v: set[str] = set()
            for a in t.artists:
                if a not in cache:
                    cache[a] = tags.vibes(a)
                v |= cache[a]
            self.vibes.append(v)
            for name in v:
                self.by_vibe.setdefault(name, []).append(i)
            for p in t.playlists:
                self.by_playlist.setdefault(p.lower(), []).append(i)
        self.by_artist: dict[str, list[int]] = {}
        for i, arts in enumerate(self.norm_artists):
            for a in arts:
                self.by_artist.setdefault(a, []).append(i)
        self.by_uri = {t.uri: i for i, t in enumerate(tracks)}
        self.liked = [i for i, t in enumerate(tracks) if t.liked]


class Picker:
    def __init__(self, library, tags, note=None, rng=None, clock=time.time):
        self._library, self._tags, self._note = library, tags, note
        self._rng = rng if rng is not None else random.Random()
        self._clock = clock
        self._lock = threading.Lock()  # guards the history, the index cache and the rng
        self._history: list[tuple[str, float]] = []
        self._index: _Index | None = None
        self._index_key = None

    def played(self, uri: str, at: float) -> None:
        with self._lock:
            self._history.append((uri, at))
            if len(self._history) > HISTORY_LIMIT:
                del self._history[:-HISTORY_LIMIT]

    # -- index --------------------------------------------------------------------------

    def _current_index(self) -> _Index:
        tracks = self._library.tracks()
        artists = sorted({a for t in tracks for a in t.artists})
        key = (self._library.built_at, len(tracks),
               tuple((a, tuple(sorted(self._tags.vibes(a)))) for a in artists))
        with self._lock:
            if self._index is None or key != self._index_key:
                self._index, self._index_key = _Index(tracks, self._tags), key
            return self._index

    def _read_note(self) -> MusicNote:
        note = self._note() if callable(self._note) else self._note
        return note if note is not None else MusicNote()

    # -- picking ------------------------------------------------------------------------

    def pick(self, vibes, n: int, seed=None, exclude=()) -> list:
        if not self._library.ready or not self._tags.ready:
            raise TasteNotReady(NOT_READY)
        if n <= 0:
            return []
        idx = self._current_index()
        note = self._read_note()
        now = self._clock()
        exclude = set(exclude)

        seed_artists: set[str] = set()
        requested = {str(v).lower() for v in vibes}
        if seed is not None:
            exclude.add(seed.uri)
            seed_artists = {normalize(a) for a in seed.artists}
            requested = set()
            for a in seed.artists:
                requested |= self._tags.vibes(a)

        n_artists = {v: {normalize(a) for a in names} for v, names in note.vibe_artists.items()}
        n_lists = {v: {p.lower() for p in names} for v, names in note.vibe_playlists.items()}
        dis_artists = {normalize(a) for a in note.dislike_artists}
        dis_songs = {(normalize(t), normalize(a)) for t, a in note.dislike_songs}

        with self._lock:
            recent = {u for u, at in self._history if now - at < NO_REPEAT_SECONDS}
            last = [u for u, at in sorted(self._history, key=lambda h: h[1])
                    if now - at < NO_REPEAT_SECONDS][-MAX_IN_A_ROW:]
            draw_rng = self._rng
        lead = [idx.by_uri[u] for u in last if u in idx.by_uri]
        run = [idx.norm_artists[i][0] if idx.norm_artists[i] else "" for i in lead]
        if seed is not None:
            run.append(normalize(seed.artist))
        run = run[-MAX_IN_A_ROW:]

        def banned(i) -> bool:
            if idx.tracks[i].uri in exclude:
                return True
            arts = idx.norm_artists[i]
            if dis_artists.intersection(arts):
                return True
            title = idx.norm_title[i]
            return any((title, a) in dis_songs for a in arts)

        def preferred(i) -> bool:
            t = idx.tracks[i]
            arts = set(idx.norm_artists[i])
            lists = {p.lower() for p in t.playlists}
            for v in requested:
                if arts & n_artists.get(v, _NONE) or lists & n_lists.get(v, _NONE):
                    return True
            return False

        def weight(i) -> int:
            if seed_artists.intersection(idx.norm_artists[i]):
                return PLAIN_WEIGHT
            if preferred(i):
                return NOTE_WEIGHT
            return LIKED_WEIGHT if idx.tracks[i].liked else PLAIN_WEIGHT

        def tier(vs: set[str]) -> list[int]:
            found = set()
            for v in vs:
                found.update(idx.by_vibe.get(v, ()))
                for name, members in idx.by_playlist.items():
                    if v in name if len(v) >= 4 else v in name.split():
                        found.update(members)
                for name in n_lists.get(v, _NONE):
                    found.update(idx.by_playlist.get(name, ()))
            for v in vs:
                for a in n_artists.get(v, _NONE):
                    found.update(idx.by_artist.get(a, ()))
            return sorted(found)

        near = set()
        for v in requested:
            near |= NEIGHBOURS.get(v, set())
        tiers = [tier(requested), tier(near - requested), idx.liked]

        def draw(pool: list[int], chosen: list[int], honour_recent: bool) -> None:
            seen_titles = {(idx.norm_title[i], idx.norm_artists[i][:1]) for i in chosen}
            taken = {idx.tracks[i].uri for i in chosen}
            usable = [i for i in pool if not banned(i) and idx.tracks[i].uri not in taken
                      and not (honour_recent and idx.tracks[i].uri in recent)
                      and (idx.norm_title[i], idx.norm_artists[i][:1]) not in seen_titles]
            weights = {i: weight(i) for i in usable}
            tail = list(run) + [idx.norm_artists[i][0] if idx.norm_artists[i] else "" for i in chosen]
            while len(chosen) < n and usable:
                blocked = tail[-1] if len(tail) >= MAX_IN_A_ROW and len(set(tail[-MAX_IN_A_ROW:])) == 1 else None
                ok = [i for i in usable
                      if blocked is None or (idx.norm_artists[i][:1] or ("",))[0] != blocked]
                if not ok:
                    return
                with self._lock:
                    i = draw_rng.choices(ok, [weights[j] for j in ok])[0]
                chosen.append(i)
                key = (idx.norm_title[i], idx.norm_artists[i][:1])
                usable = [j for j in usable if j != i and (idx.norm_title[j], idx.norm_artists[j][:1]) != key]
                tail.append(idx.norm_artists[i][0] if idx.norm_artists[i] else "")

        chosen: list[int] = []
        pool: list[int] = []
        for t in tiers:
            pool = sorted(set(pool) | set(t))
            draw(pool, chosen, True)
            if len(chosen) >= n:
                break
        if not chosen:  # nothing but recent songs left: repeating beats silence
            draw(sorted(set(range(len(idx.tracks)))), chosen, False)
        return [idx.tracks[i] for i in chosen]
