"""The auto-DJ: after a single song or a vibe Tudor asked for, Appy keeps playing by
himself, in that vibe, from Tudor's music, inside Appy Radio (taste.radio) on his own
player. Silent: the card shows each new song.

- `start`: a song (the seed, then 2 picks in its artist's vibe) or a vibe (3 picks) fills
  Appy Radio and plays it. A seed whose artist isn't tagged yet is tagged on a thread of
  its own, BACKGROUND_DELAY_S later (a model call never runs on the turn, nor while Appy
  speaks its reply); meanwhile the picker widens from the seed's artist and genres.
- `on_track_change` (the player watcher, on every new song on Appy's player): the song goes
  into this session's history and the picker's 2-hour rule; while the radio plays, picks
  are added so 2 are always ahead (not while the song is on repeat: that catches up on the
  first change after repeat is off), then songs played long ago are trimmed.
- New songs (taste.discovery, when given): one in every DISCOVERY_EVERY songs lined up is
  one Tudor doesn't have yet, in the same vein, when one is ready: only from what discovery
  has already found (fetched in the background, BACKGROUND_DELAY_S after the start and
  whenever few are left, unless that auto-DJ is over by then), so a
  top-up never waits on the model or on Spotify's search. A new song keeps the artist rules
  over what played and what's lined up (Picker.fits) and his dislikes (Picker.is_disliked);
  when none fits, the picker's song goes there instead.
- It stops (the radio just plays out what's in it) when Tudor plays something that isn't a
  single song or a vibe (the DJ calls `stop`), when Appy's player has been paused for over
  30 minutes (also after "stop the music"), when playback moves to Riff (`tick`), or when
  something other than Appy Radio plays on Appy's player.

While Spotify has asked Appy to slow down (SpotifyRateLimited: on what's playing, or on
playlists), the watcher leaves Appy Radio as it is until that block ends, says so once, and
then catches up; a dislike meanwhile says so too (`drop_disliked`).

Turns call `start` and `stop`; the watcher thread calls `on_track_change` and `tick`. One
lock guards the state. A top-up picks outside it, then checks under it that no turn
restarted or stopped the radio meanwhile, and holds it for the one append, so a new song's
radio never gets the old one's picks.
"""
import threading
import time

from spotify import SpotifyError, SpotifyRateLimited, rate_limited
from taste.llm import run_later
from taste.match import normalize
from taste.vibes import keyword_vibes, map_words, other_words, playlist_words

AHEAD = 2  # picks always waiting after the song playing
PAUSE_STOP_S = 30 * 60
# Right after a start Riff may still be playing for a moment (the DJ pauses it next), and
# Appy's player takes a second to begin: not "moved to Riff"
RIFF_GRACE_S = 10.0
QUEUED_LIMIT = 200  # radio songs remembered (for "never twice"); the 2-hour rule does the rest
# Spotify's "what's playing" can lag the player by a moment after a change
CATCH_UP_TRIES, CATCH_UP_WAIT_S = 3, 1.0
LATE_TRIES = 5  # then on the ticks after it, every few seconds
DISCOVERY_EVERY = 5  # one new song in every 5 lined up, when one is ready
DISCOVERY_LOW = 2  # fewer new songs than this left to use: find more in the background


class AutoDJ:
    def __init__(self, picker, radio, spotify, history, tags=None, library=None, llm=None,
                 repeating=lambda: False, clock=time.time, sleep=time.sleep, spawn=run_later,
                 discovery=None):
        """`repeating()`: whether Appy's player has the song on repeat; `tags`: ArtistTags
        (the seed's vibe); `library` and `llm`: for turning words into vibes; `discovery`:
        taste.discovery.Discovery, for a few new songs (None: his library only); `spawn(fn)`
        runs model work later, off the turn (default: BACKGROUND_DELAY_S from now)."""
        self._picker = picker
        self._radio = radio
        self._spotify = spotify
        self._history = history
        self._tags = tags
        self._library = library
        self._llm = llm
        self._repeating = repeating
        self._clock = clock
        self._sleep = sleep
        self._spawn = spawn
        self._lock = threading.Lock()
        self._active = False
        self._session = 0  # bumped by every start and stop: a top-up for an older one is dropped
        self._seed = None
        self._vibes: set[str] = set()
        self._queued: list[str] = []  # what's in Appy Radio since the start, in order
        self._started_at = 0.0
        self._paused_since: float | None = None
        self._late, self._late_tries = None, 0  # a song change Spotify did not show yet
        self._last_uri: str | None = None
        self._tagging: dict[str, int] = {}  # artist -> the session its tagging is for
        self._discovery = discovery
        self._found: dict[str, object] = {}  # uri -> Track: new songs lined up this session
        # family -> (until, on self._clock; what was raised): Spotify's rate limits, waited out
        self._holds: dict[str, tuple[float, SpotifyRateLimited]] = {}
        self._since_found = 0  # songs lined up since the last new one
        self._replay: tuple[str, str] | None = None  # the last start's (context, first song)

    @property
    def active(self) -> bool:
        with self._lock:
            return self._active

    @property
    def ready(self) -> bool:
        """Whether a start can pick yet (else it raises TasteNotReady). Never raises."""
        try:
            return bool(self._picker.ready)
        except Exception:
            return False

    def vibes_for(self, text: str) -> set[str]:
        """Tudor's words ("something for soldering") as vibes: keywords first, the model
        only when none match (at most a few seconds)."""
        return map_words(text, llm=self._llm, playlist_words=self._playlist_words())

    def keyword_vibes(self, text: str) -> set[str]:
        """The vibes Tudor's words name by keyword alone (no model): empty when only the
        model could make a vibe of them."""
        return keyword_vibes(text, self._playlist_words())

    def other_words(self, text: str) -> list[str]:
        """The words beside the vibe words ("funky prince jams" -> ["prince"]): maybe a name."""
        return other_words(text, self._playlist_words())

    def _playlist_words(self) -> set[str]:
        names = self._library.playlists() if self._library is not None else []
        return playlist_words(p.get("name", "") for p in names)

    # turns

    def start(self, seed, vibes, device, then=(), position_ms: int = 0):
        """Fill Appy Radio and play it on `device`: `seed` (a Track, or anything with its
        uri/title/artists), then the Tracks `then` (an artist play: more of theirs), then
        picks in its vibe up to 2 ahead; or with no seed 3 picks for `vibes`.
        Returns the Track it starts with, or None when nothing could be picked (nothing
        changed then). Raises TasteNotReady, and SpotifyError for a seed (a vibe's picks
        play on their own if the radio fails). Any earlier auto-DJ is over either way."""
        with self._lock:
            self._session += 1
            session = self._session
            self._active = False
        vibes = set(vibes or ())
        if seed is not None:
            seed = (self._library.by_uri(seed.uri) if self._library is not None else None) or seed
            vibes |= self._seed_vibes(seed, session)
            then = list(then)
            need = AHEAD - len(then)
            # the in-a-row rule counts from the seed, or from what's lined up after it
            after = [seed.uri] + [t.uri for t in then] if then else None
            picks = then + (self._picker.pick(vibes, need, seed=seed, exclude=[t.uri for t in then],
                                              after=after) if need > 0 else [])
            first, upcoming = seed, picks
        else:
            picks = self._picker.pick(vibes, AHEAD + 1)
            first, upcoming = (picks[0], picks[1:]) if picks else (None, [])
        if not picks:
            return None
        try:
            self._radio.start(first, upcoming, device, **({"position_ms": position_ms} if position_ms else {}))
        except SpotifyError as e:
            if seed is not None:
                raise
            print(f"[music] Appy Radio failed ({e}); playing the picks on their own", flush=True)
            first = self._play_on_their_own(picks, device)
            self._in_order(device)
            with self._lock:
                self._replay = (first.album_uri, first.uri)
            return first
        self._in_order(device)
        with self._lock:
            self._replay = (self._radio.context_uri, first.uri)
            if self._session == session:
                self._active = True
                self._seed, self._vibes = seed, vibes
                self._queued = [first.uri] + [t.uri for t in upcoming]
                self._started_at = self._clock()
                self._paused_since = None
                self._found, self._since_found = {}, len(self._queued)
        print(f"[music] auto-DJ on ({', '.join(sorted(vibes)) or 'like ' + first.label}): "
              f"{first.label}, then {', '.join(t.label for t in upcoming)}", flush=True)
        self._new_song(session, vibes, seed, [first.uri] + [t.uri for t in upcoming])  # finds some meanwhile
        return first

    def replay(self, device, timeout: float | None = None) -> None:
        """Send the last start's play once more, within `timeout` seconds and not retried
        (the DJ found it didn't take: spotifyd can resolve the first song against Appy
        Radio as it was before `start` replaced its songs, and play the old first song
        instead). Raises SpotifyError."""
        with self._lock:
            replay = self._replay
        if replay is None or not replay[0]:
            raise SpotifyError("Nothing to play again.")
        self._spotify.play(device, context_uri=replay[0], offset_uri=replay[1], timeout=timeout,
                           retry=False)

    def player_held(self) -> bool:
        """Whether Spotify's player calls are rate-limited now (waited out here)."""
        return self._held("player") is not None

    def _play_on_their_own(self, picks, device):
        """Appy Radio is down: spotifyd can't play bare tracks, so the first pick with an
        album plays in it (from its track) and that album plays on. Nothing is queued:
        Spotify can't take a song back out of its queue, so queued picks played ahead of
        whatever Tudor asked for next (seen live). Returns the Track playing. The auto-DJ
        stays off here (`_active` False, nothing for the watcher to do): without the radio
        there is nothing to top up. Raises SpotifyError when nothing could be played; a
        failed play leaves the old music alone."""
        for pick in picks:
            if not pick.album_uri:
                continue
            self._spotify.play(device, context_uri=pick.album_uri, offset_uri=pick.uri)
            return pick
        raise SpotifyError("None of those songs can be played on their own.")

    def _in_order(self, device) -> None:
        """Shuffle off: a shuffled radio would make "two ahead" and the trim meaningless.
        Best effort: the music is already playing."""
        try:
            self._spotify.shuffle(False, device)
        except Exception as e:
            print(f"[music] couldn't turn shuffle off: {type(e).__name__}: {e}", flush=True)

    def _seed_vibes(self, seed, session: int) -> set[str]:
        if self._tags is None or not seed.artists:
            return set()
        artist = seed.artists[0]
        vibes = self._tags.vibes(artist)
        if not vibes and self._tags.missing([artist]):
            with self._lock:
                if self._tagging.get(artist) == session:
                    return vibes
                self._tagging[artist] = session  # an older session's tagging won't run
            self._spawn(lambda: self._tag(artist, session))
        return vibes

    def _current(self, session: int) -> bool:
        with self._lock:
            return self._session == session

    def _tag(self, artist: str, session: int) -> None:
        """Later, off the turn; only if that auto-DJ session is still on."""
        try:
            with self._lock:
                if self._session != session or self._tagging.get(artist) != session:
                    return
            self._tags.tag_missing([artist])
        except Exception as e:
            print(f"[music] couldn't tag {artist}: {type(e).__name__}: {e}", flush=True)
        finally:
            with self._lock:
                if self._tagging.get(artist) == session:
                    del self._tagging[artist]

    def _prefetch(self, session: int, vibes, seed) -> None:
        """Later, off the turn: discovery looks for more new songs, if that session is
        still on. Never raises."""
        try:
            if self._current(session):
                self._discovery.prefetch(vibes, seed)
        except Exception as e:
            print(f"[music] auto-DJ: no new songs: {type(e).__name__}: {e}", flush=True)

    def stop(self, reason: str) -> None:
        with self._lock:
            self._stop(reason)

    def _stop(self, reason: str) -> None:
        """With the lock held."""
        if self._active:
            self._active = False
            self._session += 1
            print(f"[music] auto-DJ off: {reason}", flush=True)

    # the player watcher

    def tick(self, own_playing: bool, riff_playing: bool) -> None:
        """Every few seconds: the pause and Riff stop rules, and a song change Spotify was late for."""
        with self._lock:
            late, self._late = self._late, None
        if late and own_playing:
            self.on_track_change(late)
        with self._lock:
            if not self._active:
                return
            now = self._clock()
            if riff_playing and not own_playing and now - self._started_at > RIFF_GRACE_S:
                self._stop("playback moved to Riff")
            elif own_playing:
                self._paused_since = None
            elif self._paused_since is None:
                self._paused_since = now
            elif now - self._paused_since > PAUSE_STOP_S:
                self._stop("paused for over 30 minutes")

    # Spotify's rate limits

    def _hold(self, e: SpotifyRateLimited) -> None:
        """Wait out `e` on its family; said once per block."""
        now = self._clock()
        with self._lock:
            held = self._holds.get(e.family)
            new = held is None or now >= held[0]
            self._holds[e.family] = (max(now + e.retry_in, held[0] if held and not new else 0.0), e)
        if new:
            print(f"[music] auto-DJ: {e} Appy Radio stays as it is until then.", flush=True)

    def _held(self, family: str) -> SpotifyRateLimited | None:
        """What Spotify said if `family` is rate-limited now (the client knows, or a call
        of the watcher's met it), else None."""
        if (e := rate_limited(self._spotify, family)) is not None:
            self._hold(e)
        with self._lock:
            held = self._holds.get(family)
            if held is not None and self._clock() >= held[0]:
                del self._holds[family]
                held = None
        return held[1] if held else None

    def drop_disliked(self, song, artist) -> str | None:
        """Tudor just disliked `song` ((title, artist) or None) or `artist` (or None): take
        the songs it covers out of what Appy Radio has lined up (not the one playing: the
        skip handles it), then top up to 2 ahead. The picker already excludes them. Only
        while the auto-DJ is on. Never raises; returns the sentence to say when Spotify's
        rate limit kept Appy Radio as it was, else None."""
        try:
            return self._drop_disliked(song, artist)
        except SpotifyRateLimited as e:
            self._hold(e)
            return str(e)
        except Exception as e:
            print(f"[music] auto-DJ: couldn't drop disliked songs: {type(e).__name__}: {e}", flush=True)

    def _covers(self, uri: str, song, artist, found) -> bool:
        track = found.get(uri) or (self._library.by_uri(uri) if self._library is not None else None)
        if track is None:
            return False
        arts = {normalize(a) for a in track.artists}
        if artist and normalize(artist) in arts:
            return True
        return bool(song) and normalize(track.title) == normalize(song[0]) \
            and normalize(song[1]) in arts

    def _drop_disliked(self, song, artist) -> str | None:
        with self._lock:
            if not self._active:
                return None
            session, seed, vibes, queued = self._session, self._seed, set(self._vibes), list(self._queued)
            found = dict(self._found)
        for family in ("player", "playlists"):
            if (held := self._held(family)) is not None:
                return str(held)
        now = self._spotify.currently_playing()
        playing = now.get("uri") if now else None
        pos = len(queued) - 1 - queued[::-1].index(playing) if playing in queued else -1
        ahead = queued[pos + 1:]
        gone = [u for u in ahead if u != playing and self._covers(u, song, artist, found)]
        if not gone:
            return None
        keep = [u for u in ahead if u not in gone]
        need = AHEAD - len(keep)
        picks = []
        if need > 0 and not self._repeating():
            picks = self._picker.pick(vibes, need, seed=seed, exclude=queued, after=keep)
        with self._lock:
            if self._session != session:
                return None
            self._radio.remove(gone)
            self._queued = [u for u in self._queued if u not in gone]
            if picks:
                self._radio.append(picks)
                self._queued = (self._queued + [t.uri for t in picks])[-QUEUED_LIMIT:]
                self._since_found += len(picks)
        print(f"[music] auto-DJ dropped {len(gone)} disliked song(s)"
              + (f", added {', '.join(t.label for t in picks)}" if picks else ""), flush=True)
        return None

    def _new_song(self, session, vibes, seed, queued, before=None):
        """A new song (from what discovery already found) that may go right after `before`
        (URIs lined up ahead of it), or None; with `before` None, none is wanted yet. When
        fewer than DISCOVERY_LOW unused ones would be left, more are looked for in the
        background, BACKGROUND_DELAY_S later (dropped if `session` is over by then). Never
        waits on the model or on search, never raises."""
        if self._discovery is None:
            return None
        try:
            lined = set(queued)
            left = [t for t in self._discovery.cached(vibes, seed)
                    if t.uri not in lined and not self._picker.is_disliked(t.title, t.artists)]
            song = None
            if before is not None:
                song = next((t for t in left if self._picker.fits(t, after=before, exclude=queued)), None)
            if len(left) - (song is not None) < DISCOVERY_LOW:
                vibes = set(vibes)
                self._spawn(lambda: self._prefetch(session, vibes, seed))
            return song
        except Exception as e:
            print(f"[music] auto-DJ: no new song: {type(e).__name__}: {e}", flush=True)
            return None

    def on_track_change(self, expected: dict | None = None) -> dict | None:
        """A new song on Appy's player (`expected`: its MPRIS title/artist, to wait for
        Spotify to catch up). Returns {title, artist} when the radio moved on to one of its
        own next songs (for the card), else None. Never raises: it runs on the watcher."""
        try:
            return self._on_track_change(expected)
        except SpotifyRateLimited as e:
            self._hold(e)
            return None
        except Exception as e:
            print(f"[music] auto-DJ: {type(e).__name__}: {e}", flush=True)
            return None

    def _now_playing(self, expected: dict | None) -> dict | None:
        now = self._spotify.currently_playing()
        for _ in range(CATCH_UP_TRIES - 1):
            if self._is(now, expected):
                break
            self._sleep(CATCH_UP_WAIT_S)
            now = self._spotify.currently_playing()
        # still on the song before: taken as it is, the radio looked replaced and stopped itself.
        # tick() looks again; after LATE_TRIES it's what Spotify says it is
        with self._lock:
            late = not self._is(now, expected) and self._late_tries < LATE_TRIES
            self._late, self._late_tries = (expected, self._late_tries + 1) if late else (None, 0)
        return None if late else now

    @staticmethod
    def _is(now: dict | None, expected: dict | None) -> bool:
        return not expected or bool(now and now.get("title") == expected.get("title"))

    def _on_track_change(self, expected: dict | None) -> dict | None:
        if self._held("player") is not None:
            return None
        now = self._now_playing(expected)
        if not now or not now.get("uri"):
            return None
        uri, at = now["uri"], self._clock()
        with self._lock:
            new_song = uri != self._last_uri
            self._last_uri = uri
        if new_song:
            self._history.add(uri, at)
            self._picker.played(uri, at)
        with self._lock:
            if not self._active:
                return None
            context = now.get("context_uri")
            if uri not in self._queued and context in (None, self._radio.context_uri):
                return None  # a song Tudor queued, playing ahead of the radio
            if context != self._radio.context_uri:
                self._stop("something else is playing")
                return None
            session, seed, vibes, queued = self._session, self._seed, set(self._vibes), list(self._queued)
            since = self._since_found
        pos = len(queued) - 1 - queued[::-1].index(uri)
        card = {"title": now.get("title", ""), "artist": now.get("artist", "")} if pos else None
        if self._held("playlists") is not None:  # the first change after it ends catches up
            return card
        need = AHEAD - (len(queued) - 1 - pos)
        if need > 0 and not self._repeating():
            # after what's lined up: no third song by one artist in a row
            picks = self._picker.pick(vibes, need, seed=seed, exclude=queued, after=queued[pos + 1:])
            new = None
            if picks and since + len(picks) >= DISCOVERY_EVERY:
                new = self._new_song(session, vibes, seed, queued,
                                     queued[pos + 1:] + [t.uri for t in picks[:-1]])
                if new is not None:
                    picks = picks[:-1] + [new]
            with self._lock:
                if self._session != session:  # restarted or stopped while picking
                    return None
                if picks:
                    if new is not None:
                        self._picker.remember([new])
                        self._found = {u: t for u, t in self._found.items() if u in self._queued}
                        self._found[new.uri] = new
                        self._since_found = 0
                    else:
                        self._since_found += len(picks)
                    self._radio.append(picks)
                    self._queued = (self._queued + [t.uri for t in picks])[-QUEUED_LIMIT:]
                    print(f"[music] auto-DJ added "
                          f"{', '.join(t.label + (' (new)' if t is new else '') for t in picks)}",
                          flush=True)
        self._radio.trim()
        return card
