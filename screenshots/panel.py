"""The overlay's screenshots panel, as the brain sees it: open or closed, what's selected.

Open: the overlay is sent the library's list (`screenshots`), and while it stays open the library
is checked every PANEL_POLL_S (and on the thumbnailer's word) and the list sent again only when
something changed. A click selects a listed item (the overlay copies the image itself); "send it
over to the smartboard" then means that one. Closing (by voice or the card's ✕) forgets the
selection: an old one never stands in for the screen later."""
from __future__ import annotations

import threading

PANEL_POLL_S = 2.0


class Panel:
    def __init__(self, ui, library, poll_s: float = PANEL_POLL_S):
        self.ui, self.library, self.poll_s = ui, library, poll_s
        self._lock = threading.RLock()
        self._open = False
        self._selected: str | None = None
        self._ids: set[str] = set()
        self._version = None
        self._stop: threading.Event | None = None

    @property
    def is_open(self) -> bool:
        return self._open

    def _emit(self, items: list[dict]) -> None:  # with the lock held
        self._ids = {i["id"] for i in items}
        if self._selected not in self._ids:
            self._selected = None
        self.ui.screenshots(items, self._selected)

    def open(self) -> int:
        """Show the panel (or show it again); how many screenshots it lists."""
        with self._lock:
            self._version = self.library.version()
            items = self.library.items()
            self._open = True
            self._emit(items)
            if self._stop is None:
                self._stop = threading.Event()
                threading.Thread(target=self._poll, args=(self._stop,), daemon=True,
                                 name="screenshots-panel").start()
            return len(items)

    def _poll(self, stop: threading.Event) -> None:
        while not stop.wait(self.poll_s):
            try:
                self.refresh()
            except Exception as exc:
                print(f"[screenshots] refresh failed: {type(exc).__name__}: {exc}")

    def closed(self) -> None:
        """It's closed (its ✕, or close()): the selection is forgotten, the polling stops."""
        with self._lock:
            self._open, self._selected, self._ids = False, None, set()
            if self._stop is not None:
                self._stop.set()
                self._stop = None

    def close(self) -> None:
        """Hide it (by voice)."""
        self.closed()
        self.ui.screenshots_close()

    def select(self, item_id: str) -> None:
        """A click on a thumbnail: only a listed item, only while the panel is open."""
        with self._lock:
            if self._open and item_id in self._ids:
                self._selected = item_id

    def selected(self) -> dict | None:
        """The selected item, None when nothing is (or the panel is closed, or it's gone)."""
        with self._lock:
            item_id = self._selected if self._open else None
        return self.library.get(item_id) if item_id else None

    def refresh(self) -> None:
        """Send the list again while open, only when the library changed."""
        with self._lock:
            if not self._open:
                return
            version = self.library.version()
            if version == self._version:
                return
            self._version = version
            self._emit(self.library.items())

    def sent(self, item_id: str, to: str, error: str | None = None) -> None:
        """A drop onto a target landed (or why not): the overlay says so on the card."""
        self.ui.screenshot_sent(item_id, to, error)
