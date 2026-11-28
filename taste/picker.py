"""Choosing songs from Tudor's library for a vibe, or to carry on from a seed song.

Candidates are tracks whose main (first) artist carries a requested vibe (ArtistTags; all
of its artists' vibes when the main one isn't tagged) or whose playlist names contain a
requested word. Each is weighted x4 if his music note lists the artist (or playlist) for
the vibe, x2 if he liked the song, else x1, divided by the square root of how many usable
songs its artist has in the pool (an artist's share grows with the root of their song
count, not with it), and drawn without replacement. Never picked: his dislikes, anything in
`exclude`, anything played in the last two hours; no artist more than twice in a row,
counting what was played just before (`played()`), so top-ups by the auto-DJ don't stack a
third; and while other artists are usable, no more than 2 songs by one artist in any 10 in a
row, counting what was played, what's lined up and the picks. Too few candidates widens to
neighbouring vibes (NEIGHBOURS: one at a time, closest first), then to songs that fit only
through a featured artist, then to liked songs; then the per-pick share and the spacing
give way, and the 2-hour rule is only dropped, as a last resort, when that would leave
nothing at all (both song by song: only where nothing else fits). When only the artist just heard twice is left, one of their songs
goes earlier in the pick if it fits there.

Songs outside the library that Appy lines up (discoveries) are `remember`ed, so when they
play or wait in the radio the 2-hour rule and the artist rules count them too; `fits` says
whether one of them may go next, and `is_disliked` whether his dislikes cover it.

`note` is a `MusicNote` or a zero-arg callable returning one (read afresh on each pick),
or None. Per-track vibes are computed once per (library build, tag contents), so a pick is
a few dictionary lookups plus the draw. Safe to call from several threads.
"""
import math
import random
import threading
import time

from taste.match import normalize
from taste.note import MusicNote
from taste.vibes import _words

NOT_READY = "I'm still learning your library, give me a minute."
NO_REPEAT_SECONDS = 2 * 3600
MAX_IN_A_ROW = 2
NOTE_WEIGHT, LIKED_WEIGHT, PLAIN_WEIGHT = 4, 2, 1
GENRE_FACTOR = 2  # with a seed: an artist sharing a genre with the seed's counts double
HISTORY_LIMIT = 500
OUTSIDE_LIMIT = 500  # songs outside the library remembered (discoveries lined up)
ARTIST_SHARE = 3  # at most ceil(n / 3) tracks by one artist per pick, while others exist
SPACING_MAX, SPACING_WINDOW = 2, 10  # at most 2 songs by one artist in any 10 in a row, while others exist

_NONE = frozenset()
# Where a vibe widens to when it runs short, closest first, each drawn as its own tier.
# Directed: focus widens to chill, but chill never to focus (in his library focus is prog
# and djent: Dream Theater, Animals As Leaders, Chon - wrong for chill, seen live).
NEIGHBOURS: dict[str, list[str]] = {
    "chill": ["mellow", "smooth"],
    "mellow": ["chill", "smooth", "sad", "nostalgic"],
    "smooth": ["mellow", "romantic"],
    "heavy": ["energetic"],
    "energetic": ["heavy", "dark", "party"],
    "dark": ["energetic"],
    "upbeat": ["party"],
    "party": ["upbeat", "energetic"],
    "sad": ["mellow"],
    "nostalgic": ["mellow"],
    "focus": ["chill"],
    "romantic": ["smooth"],
}


def _widened(requested: set[str]) -> list[str]:
    """The requested vibes' neighbours, in order: every vibe's closest first, then its next."""
    out: list[str] = []
    for rank in range(max((len(NEIGHBOURS.get(v, ())) for v in requested), default=0)):
        for v in sorted(requested):
            nb = NEIGHBOURS.get(v, [])
            if rank < len(nb) and nb[rank] not in requested and nb[rank] not in out:
                out.append(nb[rank])
    return out


def _key(track) -> tuple[str, str]:
    """(title, first artist), normalized: one song, whatever the version."""
    return normalize(track.title), normalize(track.artists[0]) if track.artists else ""


class TasteNotReady(Exception):
    """The library index or the artist tags aren't built yet; the message is speakable."""


class _Index:
    """Everything about the library the picker needs, derived once."""

    def __init__(self, tracks, tags):
        self.tracks = tracks
        self.keys = []  # (title, first artist), normalized: one song, whatever the version
        self.norm_artists = [tuple(normalize(a) for a in t.artists) for t in tracks]
        self.norm_title = [normalize(t.title) for t in tracks]
        self.keys = [(self.norm_title[i], (self.norm_artists[i] or ('',))[0]) for i in range(len(tracks))]
        self.by_genre: dict[str, list[int]] = {}
        self.vibes = []
        self.main_vibes = []  # its first artist's alone: what a seeded pick compares
        # a song fits a vibe by its main (first) artist's vibes, or, when that artist isn't
        # tagged, by all of its artists'; a vibe only a featured artist brings is weaker
        # (Owl Nest's metalcore feat. a chill artist is no chill song)
        self.by_vibe: dict[str, list[int]] = {}
        self.by_featured: dict[str, list[int]] = {}
        self.by_playlist: dict[str, list[int]] = {}  # lowercased playlist name
        self.by_word: dict[str, list[int]] = {}  # whole words of playlist names
        cache: dict[str, set[str]] = {}
        for i, t in enumerate(tracks):
            v: set[str] = set()
            for a in t.artists:
                if a not in cache:
                    cache[a] = tags.vibes(a)
                v |= cache[a]
            self.vibes.append(v)
            main = cache[t.artists[0]] if t.artists else set()
            self.main_vibes.append(main)
            fits = main or v
            for name in fits:
                self.by_vibe.setdefault(name, []).append(i)
            for name in v - fits:
                self.by_featured.setdefault(name, []).append(i)
            for p in t.playlists:
                self.by_playlist.setdefault(p.lower(), []).append(i)
                for w in set(_words(p)):
                    self.by_word.setdefault(w, []).append(i)
            for a in t.artists:
                for g in tags.genres(a):
                    self.by_genre.setdefault(g, []).append(i)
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
        # dislikes said this session: apply at once, before the note is re-read
        # (value -> sequence number): `clear_dislikes` drops those a note read has caught up with
        self._extra_songs: dict[tuple[str, str], int] = {}
        self._extra_artists: dict[str, int] = {}
        self._extra_seq = 0
        # songs outside the library Appy lined up: uri -> (title, first artist), normalized
        self._outside: dict[str, tuple[str, str]] = {}

    def add_dislike(self, song: tuple[str, str] | None, artist: str | None) -> None:
        """Never pick this (title, artist) song, or this artist, from now on."""
        with self._lock:
            self._extra_seq += 1
            if song:
                self._extra_songs[(normalize(song[0]), normalize(song[1]))] = self._extra_seq
            if artist:
                self._extra_artists[normalize(artist)] = self._extra_seq

    def dislike_mark(self) -> int:
        """A marker for `clear_dislikes`: taken before the note is read."""
        with self._lock:
            return self._extra_seq

    def clear_dislikes(self, upto: int | None = None) -> None:
        """Forget the session's extra dislikes added up to `upto` (all if None): the note,
        just read, is the truth now. Ones added after `upto` (while it was being read) stay."""
        with self._lock:
            self._extra_songs = {k: n for k, n in self._extra_songs.items()
                                 if upto is not None and n > upto}
            self._extra_artists = {k: n for k, n in self._extra_artists.items()
                                   if upto is not None and n > upto}

    def remember(self, tracks) -> None:
        """Songs outside his library that Appy lines up (discoveries): who they're by, for
        the 2-hour rule and the artist rules once they're lined up or played."""
        with self._lock:
            for t in tracks:
                self._outside[t.uri] = _key(t)
            while len(self._outside) > OUTSIDE_LIMIT:
                del self._outside[next(iter(self._outside))]

    def _dislikes(self) -> tuple[set[str], set[tuple[str, str]]]:
        """(artists, (title, artist) songs) he dislikes, normalized: the note's and this session's."""
        note = self._read_note()
        artists = {normalize(a) for a in note.dislike_artists}
        songs = {(normalize(t), normalize(a)) for t, a in note.dislike_songs}
        with self._lock:
            return artists | set(self._extra_artists), songs | set(self._extra_songs)

    def is_disliked(self, title: str, artists) -> bool:
        """Whether his dislikes cover this song, for songs outside the library (discoveries).
        Looser than a pick's check: a disliked name also covers an artist it contains as
        whole words (a merged note line "Nickelback and Creed" covers Nickelback), and a bare
        name no library or tagged artist goes by covers a song of that title (a Dislike line
        can name a song alone; "Player" the band never blocks songs called "Player")."""
        dis_artists, dis_songs = self._dislikes()
        name = normalize(title)
        arts = [a for a in (normalize(x) for x in artists) if a]

        def covers(entry: str, artist: str) -> bool:
            return entry == artist or f" {artist} " in f" {entry} "
        if any(covers(d, a) for a in arts for d in dis_artists) or \
                any(t == name and covers(d, a) for a in arts for t, d in dis_songs):
            return True
        return bool(name) and name in dis_artists and not self._known_artist(name)

    def _known_artist(self, name: str) -> bool:
        """A normalized name is one of his library's artists, or one the tags know."""
        try:
            if self._library.ready and name in self._current_index().by_artist:
                return True
            return not self._tags.missing([name])
        except Exception:
            return True  # unsure: then it's an artist, and titles stay open

    @property
    def ready(self) -> bool:
        """Whether it can pick: the library is indexed and its artists (mostly) tagged."""
        return bool(self._library.ready and self._tags.ready)

    def fits(self, track, after=(), exclude=()) -> bool:
        """Whether `track` (any song, in his library or not) may play right after what was
        played and `after` (URIs lined up, in order): it's none of those, nor in `exclude`
        (any version of them counts), it wasn't played in the last 2 hours, and it is neither
        a third song by its artist in a row nor a third in any 10 in a row. Strict: none of
        a pick's give-way when short. False until the library is ready."""
        if not self._library.ready or not self._tags.ready:
            return False
        idx = self._current_index()
        now = self._clock()
        with self._lock:
            history = sorted((h for h in self._history if now - h[1] < NO_REPEAT_SECONDS),
                             key=lambda h: h[1])
            outside = dict(self._outside)

        def key_of(u):
            return idx.keys[idx.by_uri[u]] if u in idx.by_uri else outside.get(u)
        line = [u for u, _ in history] + list(after)
        taken = set(line) | set(exclude)
        if track.uri in taken or _key(track) in {key_of(u) for u in taken}:
            return False
        run = [k[1] for k in map(key_of, line) if k][-(SPACING_WINDOW - 1):]
        artist = _key(track)[1]
        if run[-MAX_IN_A_ROW:] == [artist] * MAX_IN_A_ROW:
            return False
        return run.count(artist) < SPACING_MAX

    def played(self, uri: str, at: float) -> None:
        with self._lock:
            self._history.append((uri, at))
            if len(self._history) > HISTORY_LIMIT:
                del self._history[:-HISTORY_LIMIT]

    # -- index --------------------------------------------------------------------------

    def _current_index(self) -> _Index:
        built_at = self._library.built_at  # read first: a swap in between only costs a rebuild
        tracks = self._library.tracks()
        key = (built_at, len(tracks), self._tags.version)
        with self._lock:
            if self._index is not None and key == self._index_key:
                return self._index
        built = _Index(tracks, self._tags)  # outside the lock: a turn and the DJ thread don't wait on it
        with self._lock:
            self._index, self._index_key = built, key
        return built

    def _read_note(self) -> MusicNote:
        note = self._note() if callable(self._note) else self._note
        return note if note is not None else MusicNote()

    # -- picking ------------------------------------------------------------------------

    def pick(self, vibes, n: int, seed=None, exclude=(), after=None) -> list:
        """Up to `n` tracks; fewer only when the library (after dislikes and `exclude`) runs
        out, and [] when nothing at all is pickable: callers must handle []. The picks follow
        what was played, then `after` (URIs already lined up to play, e.g. Appy Radio's songs
        ahead) if given, else the seed: the in-a-row rule counts from there. With `after`
        the seed still gives the vibe and the weights."""
        if not self._library.ready or not self._tags.ready:
            raise TasteNotReady(NOT_READY)
        if n <= 0:
            return []
        idx = self._current_index()
        note = self._read_note()
        now = self._clock()
        exclude = set(exclude)

        requested = {str(v).lower() for v in (vibes or ())}
        seed_artists: set[str] = set()
        seed_genres: set[str] = set()
        if seed is not None:
            exclude.add(seed.uri)
            seed_artists = {normalize(a) for a in seed.artists}
            for a in seed.artists:
                requested |= self._tags.vibes(a)
                seed_genres |= self._tags.genres(a)
        exclude_keys = {idx.keys[idx.by_uri[u]] for u in exclude if u in idx.by_uri}
        with self._lock:
            exclude_keys |= {self._outside[u] for u in exclude if u in self._outside}

        n_artists = {v: {normalize(a) for a in names} for v, names in note.vibe_artists.items()}
        n_lists = {v: {p.lower() for p in names} for v, names in note.vibe_playlists.items()}
        dis_artists = {normalize(a) for a in note.dislike_artists}
        dis_songs = {(normalize(t), normalize(a)) for t, a in note.dislike_songs}
        with self._lock:
            dis_artists |= set(self._extra_artists)
            dis_songs |= set(self._extra_songs)

        with self._lock:
            history = sorted((h for h in self._history if now - h[1] < NO_REPEAT_SECONDS),
                             key=lambda h: h[1])
            draw_rng = self._rng
            outside = dict(self._outside)

        def key_of(u):  # (title, first artist) of a library song or a remembered one
            return idx.keys[idx.by_uri[u]] if u in idx.by_uri else outside.get(u)
        recent_uris = {u for u, _ in history}
        recent_keys = {k for k in map(key_of, recent_uris) if k}
        run = [k[1] for k in (key_of(u) for u, _ in history) if k]
        if after is not None:
            run += [k[1] for k in map(key_of, after) if k]
        elif seed is not None:
            run.append(normalize(seed.artist))
        run = run[-max(MAX_IN_A_ROW, SPACING_WINDOW - 1):]

        def banned(i) -> bool:
            if idx.tracks[i].uri in exclude or idx.keys[i] in exclude_keys:
                return True
            arts = idx.norm_artists[i]
            if dis_artists.intersection(arts):
                return True
            title = idx.norm_title[i]
            return any((title, a) in dis_songs for a in arts)

        def is_recent(i) -> bool:
            return idx.tracks[i].uri in recent_uris or idx.keys[i] in recent_keys

        genre_mates = set()  # songs by artists sharing a genre with the seed's
        for g in seed_genres:
            genre_mates.update(idx.by_genre.get(g, ()))

        def weight(i) -> int:
            arts = idx.norm_artists[i]
            if seed_artists.intersection(arts):
                return PLAIN_WEIGHT
            return base_weight(i, arts) * (GENRE_FACTOR if i in genre_mates else 1)

        def base_weight(i, arts) -> int:
            lists = {p.lower() for p in idx.tracks[i].playlists}
            for v in requested:
                if n_artists.get(v, _NONE).intersection(arts) or n_lists.get(v, _NONE) & lists:
                    return NOTE_WEIGHT
            return LIKED_WEIGHT if idx.tracks[i].liked else PLAIN_WEIGHT

        def tier(vs: set[str]) -> list[int]:
            found = set()
            for v in vs:
                found.update(idx.by_vibe.get(v, ()))
                found.update(idx.by_word.get(v, ()))
                for name in n_lists.get(v, ()):
                    found.update(idx.by_playlist.get(name, ()))
                for a in n_artists.get(v, ()):
                    found.update(idx.by_artist.get(a, ()))
            return sorted(found)

        def featured(vs: set[str]) -> list[int]:  # fits only through a featured artist
            return sorted({i for v in vs for i in idx.by_featured.get(v, ())})

        widened = _widened(requested)
        near = set(widened)
        neighbour_tiers = [tier({v}) for v in widened]  # one at a time, closest first
        if requested and seed is not None:
            # carrying on from a song: first other artists with all its vibes, then ones
            # sharing one with nothing foreign (dark+sad -> mellow+sad, never Slayer's heavy)
            # along with the seed's own artist (kept out of the first tier, or an artist alone
            # with his vibe would play every other song); only then any shared vibe, its
            # neighbours, his liked songs
            close = requested | near

            def by_seed_artist(i) -> bool:
                return bool(seed_artists.intersection(idx.norm_artists[i]))
            # by the song's own artist: a featured one doesn't make it close (Fort Minor feat. ...)
            same = [i for i, v in enumerate(idx.main_vibes) if v and requested <= v and not by_seed_artist(i)]
            similar = [i for i, v in enumerate(idx.main_vibes)
                       if (v & requested and v <= close) or by_seed_artist(i)]
            tiers = [same, similar, tier(requested), *neighbour_tiers, featured(requested), idx.liked]
        elif requested:
            tiers = [tier(requested), *neighbour_tiers, featured(requested), idx.liked]
        else:  # nothing known about the vibe (an untagged seed): its artist, then its genres
            same = set()
            for a in seed_artists:
                same.update(idx.by_artist.get(a, ()))
            for g in seed_genres:
                same.update(idx.by_genre.get(g, ()))
            tiers = [sorted(same), idx.liked]

        cap_n = max(1, math.ceil(n / ARTIST_SHARE))

        def first(i) -> str:
            return idx.keys[i][1]

        def spaced(a, at, seq) -> bool:
            """Artist `a` at seq[at] keeps the spacing: no 10 in a row around it with more than 2 of `a`."""
            return all(seq[s:s + SPACING_WINDOW].count(a) <= SPACING_MAX
                       for s in range(max(0, at - SPACING_WINDOW + 1), at + 1))

        def slot(a, tail, strict):
            """Where in this pick's songs `a` can go earlier (it can't go last: a third in a row), or None."""
            for p in range(len(tail) - 1, len(run) - 1, -1):  # the latest place first
                seq = tail[:p] + [a] + tail[p:]
                if any(seq[j] == seq[j + 1] == seq[j + 2] for j in range(max(0, p - 2), min(p + 1, len(seq) - 2))):
                    continue
                if not strict or spaced(a, p, seq):
                    return p - len(run)
            return None

        def draw(pool, chosen, honour_recent, cap) -> None:
            taken = {idx.tracks[i].uri for i in chosen}
            songs = {idx.keys[i] for i in chosen}
            usable = [i for i in pool if not banned(i) and idx.tracks[i].uri not in taken
                      and idx.keys[i] not in songs and not (honour_recent and is_recent(i))]
            per_artist: dict[str, int] = {}
            for i in usable:
                per_artist[first(i)] = per_artist.get(first(i), 0) + 1
            weights = {i: weight(i) / math.sqrt(per_artist[first(i)]) for i in usable}
            counts: dict[str, int] = {}
            for i in chosen:
                counts[first(i)] = counts.get(first(i), 0) + 1

            while len(chosen) < n and usable:
                tail = run + [first(i) for i in chosen]
                blocked = tail[-1] if len(tail) >= MAX_IN_A_ROW and len(set(tail[-MAX_IN_A_ROW:])) == 1 else None
                window: dict[str, int] = {}  # the 9 before the next: with it, any 10 in a row
                for a in tail[-(SPACING_WINDOW - 1):]:
                    window[a] = window.get(a, 0) + 1

                def within(i) -> bool:  # the per-pick share and the spacing, for a song added last
                    return counts.get(first(i), 0) < cap_n and window.get(first(i), 0) < SPACING_MAX
                ok = [i for i in usable if first(i) != blocked]
                # relaxed only as far as needed, song by song: fresh and within, fresh, then within
                levels = [[i for i in ok if within(i) and not is_recent(i)]]
                if not cap:
                    levels += [[i for i in ok if not is_recent(i)], [i for i in ok if within(i)], ok]
                ok = next((lv for lv in levels if lv), [])
                at = len(chosen)
                if not ok and blocked is not None:
                    # only the artist just heard twice is left: one of theirs earlier in this pick, if it fits
                    ok = [i for i in usable if first(i) == blocked]
                    if cap and counts.get(blocked, 0) >= cap_n:
                        ok = []
                    ok = [i for i in ok if not is_recent(i)] or ok
                    at = slot(blocked, tail, cap) if ok else None
                    if at is None:
                        return
                if not ok:
                    return
                with self._lock:
                    i = draw_rng.choices(ok, [weights[j] for j in ok])[0]
                chosen.insert(at, i)
                counts[first(i)] = counts.get(first(i), 0) + 1
                usable = [j for j in usable if idx.keys[j] != idx.keys[i] and j != i]

        chosen: list[int] = []
        pool: list[int] = []
        for t in tiers:  # widen only while short
            pool = sorted(set(pool) | set(t))
            draw(pool, chosen, True, True)
            if len(chosen) >= n:
                break
        # still short: first let one artist run past its share and its spacing; only as the very last resort
        # repeat recent songs, and only from the pool the vibe widened to (dislikes and exclude always hold)
        for honour_recent, cap in ((True, False), (False, False)):
            if len(chosen) >= n:
                break
            draw(pool, chosen, honour_recent, cap)
        return [idx.tracks[i] for i in chosen]
