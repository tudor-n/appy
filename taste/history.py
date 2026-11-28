"""What played this session, in order (Controller Ruling 2). The auto-DJ's track-change
watcher feeds it (Task 6); `music_playlist save_session` reads `unique()`. Thread-safe:
the watcher adds while a turn reads."""
import threading

LIMIT = 5000  # a very long session; the oldest plays go first


class History:
    def __init__(self, limit: int = LIMIT):
        self._limit = limit
        self._lock = threading.Lock()
        self._plays: list[tuple[str, float]] = []

    def add(self, uri: str, at: float) -> None:
        with self._lock:
            self._plays.append((uri, float(at)))
            if len(self._plays) > self._limit:
                del self._plays[:-self._limit]

    def tracks(self, since: float | None = None) -> list[str]:
        """Every play's URI, oldest first (repeats included); only from `since` on if given."""
        with self._lock:
            return [u for u, at in self._plays if since is None or at >= since]

    def unique(self, since: float | None = None) -> list[str]:
        """Each song once, where it first played."""
        return list(dict.fromkeys(self.tracks(since)))
