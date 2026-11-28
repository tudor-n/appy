"""Keeps what the DJ knows fresh, in the background, and heals a bad boot.

One daemon thread (`run`) wakes every TICK_S and does what's due (`step`):
- the library index (taste.library) is loaded from its cache, then rebuilt from Spotify when
  there's none, it's older than MAX_AGE_S, or Appy edited a playlist since (`mark_stale`);
- whenever the index in memory changes (a build or a load), the name matcher re-indexes
  it, the music note is read again (its lines are matched against the library) and the
  artists not tagged yet get tagged;
- the music note is read again every NOTE_EVERY_S (made first, if it's missing).
A job that fails (Spotify unreachable at boot, the model down while tagging, the Mac down
for the note) is tried again RETRY_S later, then twice as long each time up to
MAX_BACKOFF_S; the others carry on. A build Spotify rate-limited (SpotifyRateLimited) waits
at least until that block ends. Never on a turn's path, never raises, and quiet: it
prints what changed, and a failure once (not every retry), nothing on a pass with nothing
to do.
"""
import threading
import time

from spotify import SpotifyRateLimited
from taste.note import ensure_note

TICK_S = 120.0
MAX_AGE_S = 24 * 3600
NOTE_EVERY_S = 10 * 60
RETRY_S = 120.0
MAX_BACKOFF_S = 30 * 60


class _Job:
    """When a job is next due, with a backoff after failures."""

    def __init__(self):
        self.next_at = 0.0
        self.fails = 0

    def due(self, now: float) -> bool:
        return now >= self.next_at

    def worked(self, now: float, again_in: float = 0.0) -> None:
        self.fails, self.next_at = 0, now + again_in

    def failed(self, now: float, at_least: float = 0.0) -> float:
        """Back off (for at least `at_least` seconds); returns the wait."""
        self.fails += 1
        wait = max(min(RETRY_S * 2 ** (self.fails - 1), MAX_BACKOFF_S), at_least)
        self.next_at = now + wait
        return wait


def _minutes(seconds: float) -> str:
    if seconds >= 2 * 3600:  # a rate limit's wait
        return f"{seconds / 3600:.1f} hours"
    m = max(1, round(seconds / 60))
    return f"{m} minute{'s' if m != 1 else ''}"


class Maintenance:
    def __init__(self, library, matcher, tags, note_reader, clock=time.monotonic,
                 tick: float = TICK_S, max_age: float = MAX_AGE_S):
        """`tags`: ArtistTags (None: no tagging); `note_reader`: taste.note.NoteReader
        (its `memory` may be set later: the note waits until it is)."""
        self._library = library
        self._matcher = matcher
        self._tags = tags
        self._reader = note_reader
        self._clock = clock
        self._tick = tick
        self._max_age = max_age
        self._build, self._tagging, self._note = _Job(), _Job(), _Job()
        self._seen_version = None  # the library contents the matcher, tags and note are for
        self._note_made = False
        self._wake = threading.Event()
        self._stopped = False

    # the thread

    def start(self) -> None:
        threading.Thread(target=self.run, daemon=True, name="taste-maintenance").start()

    def run(self) -> None:
        while not self._stopped:
            self.step()
            self._wake.wait(self._tick)
            self._wake.clear()

    def wake(self) -> None:
        """Do a pass now (e.g. the memory client just joined)."""
        self._wake.set()

    def stop(self) -> None:
        self._stopped = True
        self._wake.set()

    # one pass

    def step(self) -> None:
        for job in (self._library_job, self._tags_job, self._note_job):
            try:
                job(self._clock())
            except Exception as e:  # a bug in one job mustn't stop the others, or the loop
                print(f"[music] maintenance: {type(e).__name__}: {e}", flush=True)

    def _library_job(self, now: float) -> None:
        lib = self._library
        if not lib.ready:
            lib.load()
        if lib.due(self._max_age) and self._build.due(now):
            try:
                lib.build()
            except Exception as e:
                limited = isinstance(e, SpotifyRateLimited)
                wait = self._build.failed(now, e.retry_in if limited else 0.0)
                if self._build.fails == 1:
                    print(f"[music] couldn't index the library ({type(e).__name__}: {e}); "
                          f"trying again in {_minutes(wait)}", flush=True)
            else:
                self._build.worked(now)
                print(f"[music] library: {len(lib.tracks())} tracks, {len(lib.artists())} artists",
                      flush=True)
        version = lib.version if lib.ready else None
        if version is not None and version != self._seen_version:
            self._seen_version = version
            self._tagging.worked(now)  # new artists: tag them now
            self._note.worked(now)  # and read the note against what's there now
            try:
                self._matcher.refresh()  # so the next play doesn't pay for it
            except Exception as e:
                print(f"[music] couldn't index the names: {type(e).__name__}: {e}", flush=True)

    def _tags_job(self, now: float) -> None:
        if self._tags is None or not self._library.ready or not self._tagging.due(now):
            return
        artists = self._library.artists()
        if not self._tags.missing(artists):
            return
        why = ""
        try:
            done = self._tags.tag_missing(artists)
        except Exception as e:
            why, done = f" ({type(e).__name__}: {e})", 0
        left = len(self._tags.missing(artists))
        if done or not left:
            self._tagging.worked(now, 0.0 if not left else self._tick)
            print(f"[music] tagged {len(artists) - left} artists ({left} left)", flush=True)
        else:
            wait = self._tagging.failed(now)
            if self._tagging.fails == 1:
                print(f"[music] couldn't tag artists{why} ({left} left); trying again in "
                      f"{_minutes(wait)}", flush=True)

    def _note_job(self, now: float) -> None:
        memory = self._reader.memory
        if memory is None or not self._note.due(now):
            return
        if not self._note_made:
            self._note_made = ensure_note(memory)
        if self._reader.refresh(report_failure=self._note.fails == 0):
            self._note.worked(now, NOTE_EVERY_S)
        else:
            self._note.failed(now)
