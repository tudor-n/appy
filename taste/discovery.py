"""Discovery: a few songs Tudor doesn't have yet, in the same vein as a vibe or a song.

The model (a local one: its song knowledge is imperfect) names twice as many songs as are
wanted, by artists like the seed's or fitting the vibes, told a few artists he already plays
for them. Each is looked up on Spotify and kept only when a hit's title and artist both
score at least MATCH (0-100, on normalized names) against what the model said: invented
songs and wrong artists drop out. Never offered: a song in his library (any version: the
same title and first artist) or one his dislikes cover (`disliked(title, artists)`).

`suggest` waits at most `timeout` and returns what's verified by then ([] when the model is
slow or fails: it never raises). The work carries on in the background and lands in a cache
per (vibes, seed artist), each song kept CACHE_SECONDS, which the auto-DJ reads without
waiting (`cached`) and refills off the turn (`prefetch`). Safe to call from several threads.

While Spotify's search is rate-limited (spotify.SpotifyRateLimited) there's no model call
and no search: nothing could be verified. A block met mid-way is said once, not per song.
"""
import re
import threading
import time

from rapidfuzz import fuzz

from spotify import SpotifyRateLimited, rate_limited
from taste.library import Track
from taste.match import _said, normalize

MATCH = 90  # how close (0-100) a hit's title and artist must be to the model's
CACHE_SECONDS = 30 * 60
SUGGEST_TIMEOUT = 4.0
PREFETCH_N, PREFETCH_TIMEOUT = 4, 30.0  # off the turn: the model may take its time
REFILL_GAP_S = 5 * 60  # a prefetch for the same (vibes, seed artist) at most this often
CONTEXT_ARTISTS = 8  # artists he already plays for the vibe, named to the model
AVOID_AT_MOST = 20  # songs already offered, named so a refill finds others
SEARCHES_AT_ONCE = 4
CACHE_AT_MOST = 40  # songs kept per (vibes, seed artist)


def _schema(k: int) -> dict:
    """Exactly `k` songs (without a count the model stopped at 1 or 2 of 10, seen live),
    artist first: the model picks an artist before a title, so it heeds "other artists"
    (title first, it named the listed artists' best-known songs)."""
    song = {"type": "object",
            "properties": {"artist": {"type": "string"}, "title": {"type": "string"}},
            "required": ["artist", "title"], "additionalProperties": False}
    return {"type": "object",
            "properties": {"songs": {"type": "array", "items": song, "minItems": k, "maxItems": k}},
            "required": ["songs"], "additionalProperties": False}


_MORE_ARTISTS = re.compile(r"\s*,\s*|\s+\(?(?:&|x|with|feat\.?|ft\.?|featuring)\s+", re.IGNORECASE)
# a hit that isn't the studio song (unless the model asked for it by that word)
_MARKED = re.compile(r"\b(live|remix(ed)?|karaoke|acoustic|instrumental|demo|cover)\b", re.IGNORECASE)


def _named(artist: str) -> list[str]:
    """Each artist in the model's "Pitbull feat. Kesha" / "A, B & C"."""
    return [p for p in (x.strip(" ()") for x in _MORE_ARTISTS.split(artist)) if p]


def _marks(title: str) -> set[str]:
    return {m.group(0).lower() for m in _MARKED.finditer(title)}


def _other_version(said: str, found: str) -> bool:
    """A live, remix, karaoke, acoustic, instrumental, demo or cover version other than the
    one the model named ("X - Live" scores 100 against "X" on the normalized title)."""
    return _marks(found) != _marks(said)


def _spawn(fn) -> None:
    threading.Thread(target=fn, daemon=True, name="discovery").start()


def _key(title: str, artist: str) -> tuple[str, str]:
    return normalize(title), normalize(artist)


def _title_score(said: str, found: str) -> float:
    return max((fuzz.ratio(a, b) for a in _said(normalize(said)) for b in _said(normalize(found))),
               default=0.0)


def _artist_score(said: str, found: str) -> float:
    """The model may name several ("Daft Punk, Pharrell Williams"); a hit has its first.
    Word order is forgiven (Japanese names come either way round)."""
    names = {said, *_named(said)[:1]}
    return max((max(fuzz.ratio(a, b), fuzz.token_sort_ratio(a, b))
                for n in names for a in _said(normalize(n)) for b in _said(normalize(found))),
               default=0.0)


class Discovery:
    def __init__(self, llm, spotify, library, tags=None, disliked=None,
                 clock=time.monotonic, spawn=_spawn):
        """`tags`: ArtistTags, for the artists he plays for a vibe (context for the model);
        `disliked(title, artists)`: Picker.is_disliked."""
        self._llm = llm
        self._spotify = spotify
        self._library = library
        self._tags = tags
        self._disliked = disliked
        self._clock = clock
        self._spawn = spawn
        self._lock = threading.Lock()
        self._cache: dict[tuple, list[tuple[float, Track]]] = {}  # key -> (found at, song)
        self._refilled: dict[tuple, float] = {}  # key -> when a prefetch last started
        self._have_for = None  # the library build `_have` was made from
        self._have: set[tuple[str, str]] = set()
        self._said_until: float | None = None  # the rate limit last said (its `until`)

    @staticmethod
    def _cache_key(vibes, seed) -> tuple:
        artist = seed.artists[0] if seed is not None and seed.artists else ""
        return frozenset(str(v).lower() for v in vibes or ()), normalize(artist)

    # reading

    def cached(self, vibes, seed=None) -> list[Track]:
        """The songs found for these vibes (and seed artist) in the last CACHE_SECONDS,
        oldest first, still not in his library. Never waits."""
        key = self._cache_key(vibes, seed)
        now = self._clock()
        with self._lock:
            fresh = [(at, t) for at, t in self._cache.get(key, []) if now - at < CACHE_SECONDS]
            if key in self._cache:
                self._cache[key] = fresh
        have = self._library_songs()
        return [t for _, t in fresh if _key(t.title, t.artist) not in have
                and self._library.by_uri(t.uri) is None]

    def prefetch(self, vibes, seed=None, n: int = PREFETCH_N) -> bool:
        """Find more songs for these vibes in the background (at most once per REFILL_GAP_S
        for the same vibes and seed artist). True if a search started."""
        key = self._cache_key(vibes, seed)
        now = self._clock()
        with self._lock:
            last = self._refilled.get(key)
            if last is not None and now - last < REFILL_GAP_S:
                return False
            self._refilled[key] = now
        vibes = set(vibes or ())
        self._spawn(lambda: self._find(vibes, seed, n, PREFETCH_TIMEOUT, {}))
        return True

    def suggest(self, vibes, seed=None, n: int = 3, timeout: float = SUGGEST_TIMEOUT) -> list[Track]:
        """Up to `n` songs he doesn't have, in the vein of `vibes` or `seed` (a Track), each
        verified on Spotify: what's verified within `timeout` seconds. Never raises."""
        if n <= 0:
            return []
        found: dict[int, Track] = {}
        done = threading.Event()
        vibes = set(vibes or ())

        def work():
            try:
                self._find(vibes, seed, n, timeout, found)
            finally:
                done.set()
        threading.Thread(target=work, daemon=True, name="discovery").start()
        if not done.wait(max(0.0, timeout)):
            print(f"[music] discovery: {len(found)} new song(s) by the deadline", flush=True)
        with self._lock:
            return [found[i] for i in sorted(found)][:n]

    # finding

    def _library_songs(self) -> set[tuple[str, str]]:
        """(title, first artist) of every song in his library, normalized."""
        built_at = self._library.built_at
        with self._lock:
            if built_at is not None and self._have_for == built_at:
                return self._have
        have = {_key(t.title, t.artist) for t in self._library.tracks()}
        with self._lock:
            self._have_for, self._have = built_at, have
        return have

    def _context(self, vibes) -> list[str]:
        """A few artists he plays most for these vibes."""
        if self._tags is None or not vibes:
            return []
        out = []
        for a in self._library.artists():
            if self._tags.vibes(a) & vibes:
                out.append(a)
                if len(out) == CONTEXT_ARTISTS:
                    break
        return out

    def _prompt(self, vibes, seed, k: int, avoid: list[str]) -> str:
        """Songs by artists he doesn't have: asked for songs fitting a vibe with his own
        artists named as context, the model names those artists' best-known songs, which he
        has (seen live: 7 of 8 for heavy)."""
        have = self._context(vibes)
        if seed is not None:
            artist = seed.artists[0] if seed.artists else ""
            have = [artist] + [a for a in have if a != artist]
            ask = (f"Tudor is listening to \"{seed.title}\" by {artist}. Name {k} songs in the "
                   f"same vein by other artists similar to {artist}.")
        else:
            ask = f"Tudor wants {', '.join(sorted(vibes))} music. Name {k} songs that fit it."
        lines = [ask]
        if have:
            lines.append(f"He already has these artists, so no songs by them: {', '.join(have)}. "
                         "Name artists like them that he may not know yet.")
        if avoid:
            lines.append(f"He's been offered these already, so not these: {'; '.join(avoid)}.")
        lines.append(f"Give all {k}, by different artists where you can. Only real, released "
                     "songs you are sure of: the exact title and the main artist as they "
                     "appear on Spotify. Artist and title only.")
        return "\n".join(lines)

    def _limited(self, e: SpotifyRateLimited) -> None:
        """Say a search rate limit once per block."""
        with self._lock:
            if self._said_until == e.until:
                return
            self._said_until = e.until
        print(f"[music] discovery: {e} No new songs until then.", flush=True)

    def _find(self, vibes, seed, n: int, timeout: float, found: dict) -> None:
        """Ask the model, verify each song, add each one verified to `found` (index -> Track,
        as it comes) and, at the end, to the cache. Never raises."""
        key = self._cache_key(vibes, seed)
        label = ", ".join(sorted(vibes)) or (seed.title if seed is not None else "")
        if (blocked := rate_limited(self._spotify, "search")) is not None:
            self._limited(blocked)
            return
        try:
            with self._lock:
                avoid = [t.label for _, t in self._cache.get(key, [])][-AVOID_AT_MOST:]
            answer = self._llm.complete_json(self._prompt(vibes, seed, 2 * n, avoid),
                                             _schema(2 * n), timeout=timeout)
            have = self._library_songs()
            asked, seen = [], set()
            for song in (answer.get("songs") or [])[:2 * n]:
                if not isinstance(song, dict):
                    continue
                title = str(song.get("title") or "").strip()
                artist = str(song.get("artist") or "").strip()
                named = _named(artist)
                k = _key(title, named[0] if named else artist)
                if not title or not artist or k in seen or k in have or _key(title, artist) in have \
                        or self._dislikes(title, [artist] + named):
                    continue
                seen.add(k)
                asked.append((title, artist))
        except Exception as e:  # LLMError, or anything a client raises: nothing new this time
            print(f"[music] discovery ({label}) failed: {type(e).__name__}: {e}", flush=True)
            return
        gate = threading.Semaphore(SEARCHES_AT_ONCE)
        keys: set[tuple[str, str]] = set()

        def check(i, title, artist):
            with gate:
                track = None if rate_limited(self._spotify, "search") else \
                    self._verify(title, artist, have)
            if track is None:
                return
            with self._lock:
                if _key(track.title, track.artist) not in keys:
                    keys.add(_key(track.title, track.artist))
                    found[i] = track
        threads = [threading.Thread(target=check, args=(i, t, a), daemon=True,
                                    name="discovery-search") for i, (t, a) in enumerate(asked)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        with self._lock:
            new = [found[i] for i in sorted(found)]
            now = self._clock()
            old = [(at, t) for at, t in self._cache.get(key, []) if now - at < CACHE_SECONDS]
            uris = {t.uri for _, t in old}
            self._cache[key] = (old + [(now, t) for t in new if t.uri not in uris])[-CACHE_AT_MOST:]
        print(f"[music] discovery ({label}): {len(new)} of {len(asked)} suggested are real and new"
              + (f": {', '.join(t.label for t in new)}" if new else ""), flush=True)

    def _dislikes(self, title: str, artists) -> bool:
        return self._disliked is not None and self._disliked(title, artists)

    def _verify(self, title: str, artist: str, have) -> Track | None:
        """The Spotify song the model meant, or None: no hit close enough in title and
        artist, it's another version of one of his, or he dislikes it."""
        try:
            hits = self._spotify.search(f"{title} {artist}", kind="track", limit=5)
        except SpotifyRateLimited as e:
            self._limited(e)
            return None
        except Exception as e:  # SpotifyError, SpotifyAuthError: this one isn't checked
            print(f"[music] discovery: couldn't look up {title} by {artist}: "
                  f"{type(e).__name__}: {e}", flush=True)
            return None
        passing = []
        for h in hits or []:
            uri, name, by = h.get("uri") or "", h.get("name") or "", h.get("artist") or ""
            if uri.startswith("spotify:track:") and _title_score(title, name) >= MATCH \
                    and _artist_score(artist, by) >= MATCH:
                passing.append(h)
        # the studio song first (or the version named); another only when nothing else passes
        h = next((h for h in passing if not _other_version(title, h.get("name") or "")),
                 passing[0] if passing else None)
        if h is None:
            return None
        uri, name, by = h["uri"], h.get("name") or "", h.get("artist") or ""
        artists = tuple(a for a in h.get("artists") or () if a) or (by,)
        if _key(name, by) in have or self._library.by_uri(uri) is not None \
                or self._dislikes(name, artists):
            return None
        return Track(uri=uri, title=name, artists=artists, album="",
                     album_uri=h.get("album_uri") or "", liked=False, playlists=())
