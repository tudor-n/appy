"""The laptop clipboard, for "copy that": KDE's Klipper over D-Bus (wl-copy isn't installed),
and what "that" is (the newest copyable thing: a tablet note, later a whiteboard's Markdown)."""
from __future__ import annotations

import threading
import time
from typing import Callable

KLIPPER = ("org.kde.klipper", "/klipper", "org.kde.klipper.klipper")
TIMEOUT_S = 2.0
RECENT_S = 15 * 60  # "copy it to the clipboard": something from the last 15 minutes
# (a bare "copy that" only counts for 2 minutes: tablet/voice.py BARE_COPY_S)


class Klipper:
    """`copy(text) -> bool`: org.kde.klipper /klipper setClipboardContents(s). `connect` makes
    the session-bus connection (tests pass a fake)."""

    def __init__(self, connect: Callable[[], object] | None = None):
        self._connect = connect or self._session_bus
        self._lock = threading.Lock()

    @staticmethod
    def _session_bus():
        from jeepney.io.blocking import open_dbus_connection
        return open_dbus_connection(bus="SESSION")

    def copy(self, text: str) -> bool:
        from jeepney import DBusAddress, new_method_call
        from jeepney.wrappers import unwrap_msg
        name, path, interface = KLIPPER
        msg = new_method_call(DBusAddress(path, bus_name=name, interface=interface),
                              "setClipboardContents", "s", (text,))
        with self._lock:
            try:
                conn = self._connect()
                try:
                    unwrap_msg(conn.send_and_get_reply(msg, timeout=TIMEOUT_S))
                finally:
                    conn.close()
            except Exception as exc:
                print(f"[tablet] couldn't copy to the clipboard: {type(exc).__name__}: {exc}")
                return False
        return True


class Copyable:
    """The newest thing "copy that" means. PR 4 offers a whiteboard's Markdown here."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock = clock
        self._last: tuple[str, str, float] | None = None
        self._lock = threading.Lock()

    def offer(self, text: str, what: str) -> None:
        """`what`: "note", "whiteboard", ... (said back: "Copied the note.")."""
        if text and text.strip():
            with self._lock:
                self._last = (text, what, self.clock())

    def recent(self, window_s: float = RECENT_S) -> tuple[str, str] | None:
        with self._lock:
            if self._last and self.clock() - self._last[2] <= window_s:
                return self._last[0], self._last[1]
            return None
