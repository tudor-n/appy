"""KWin scripting over D-Bus, and the D-Bus service Appy's KWin scripts talk to (4.5 piece 2).

`KWinScripts` loads, runs and unloads scripts through `org.kde.kwin.Scripting` (no prompts:
measured 12 Dec). `ActivityService` owns `org.appy.Activity` on the session bus; the scripts in
`kwin_scripts/` call its `Event(s)` method with one JSON string per event (callDBus types JS
numbers loosely; a string is unambiguous). Both use jeepney, like Riff and Klipper.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable

SERVICE = "org.appy.Activity"
PATH = "/Activity"
ACTIVITY_SCRIPT = "appy-activity"
SCRIPTS = Path(__file__).resolve().parent / "kwin_scripts"
KWIN = ("org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting")
TIMEOUT_S = 3.0


def _session_bus():
    from jeepney.io.blocking import open_dbus_connection
    return open_dbus_connection(bus="SESSION")


def script_text(name: str, **values) -> str:
    """kwin_scripts/<name>.js with each `__KEY__` replaced by `values[KEY]` as JSON."""
    text = (SCRIPTS / f"{name}.js").read_text(encoding="utf-8")
    for key, value in values.items():
        text = text.replace(f"__{key}__", json.dumps(value))
    return text

RECONNECT_S = 5.0  # after the bus is lost, how often to try again


class KWinScripts:
    """Load, run and unload KWin scripts. `connect` makes a session-bus connection (tests: a fake)."""

    def __init__(self, connect: Callable[[], object] | None = None):
        self._connect = connect or _session_bus
        self._lock = threading.Lock()

    def _call(self, path: str, interface: str, method: str, signature: str = "", body=()):
        from jeepney import DBusAddress, new_method_call
        from jeepney.wrappers import unwrap_msg
        msg = new_method_call(DBusAddress(path, bus_name=KWIN[0], interface=interface),
                              method, signature, tuple(body))
        conn = self._connect()
        try:
            return unwrap_msg(conn.send_and_get_reply(msg, timeout=TIMEOUT_S))
        finally:
            conn.close()

    def _scripting(self, method: str, signature: str = "", body=()):
        return self._call(KWIN[1], KWIN[2], method, signature, body)

    def is_loaded(self, name: str) -> bool:
        reply = self._scripting("isScriptLoaded", "s", (name,))
        return bool(reply and reply[0])

    def load(self, path: Path, name: str) -> int:
        """Load the script at `path` as `name` (a leftover of that name, from a run that didn't
        clean up, is unloaded first). Returns KWin's id for it."""
        with self._lock:
            if self.is_loaded(name):
                self._scripting("unloadScript", "s", (name,))
            reply = self._scripting("loadScript", "ss", (str(path), name))
        return int(reply[0]) if reply else -1

    def run(self, script_id: int) -> None:
        self._call(f"/Scripting/Script{script_id}", "org.kde.kwin.Script", "run")

    def unload(self, name: str) -> bool:
        with self._lock:
            reply = self._scripting("unloadScript", "s", (name,))
        return bool(reply and reply[0])

    def run_once(self, js: str, name: str, wait_s: float = 1.0) -> None:
        """Run a one-shot script, then unload it (its file is deleted)."""
        fd, path = tempfile.mkstemp(prefix=f"{name}-", suffix=".js")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(js)
            script_id = self.load(Path(path), name)
            try:
                self.run(script_id)
                if wait_s:
                    time.sleep(wait_s)
            finally:
                self.unload(name)
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass


class ActivityService:
    """Owns `org.appy.Activity` and hands each `Event(s)` to `handler(dict)` on its own thread."""

    def __init__(self, handler: Callable[[dict], None], connect: Callable[[], object] | None = None):
        self.handler = handler
        self._connect = connect or _session_bus
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._conn = None

    def start(self) -> bool:
        """Own the name and start listening. False when the bus can't be reached or another
        process (a second Appy) owns the name."""
        self._conn = self._claim()
        if self._conn is None:
            return False
        self._thread = threading.Thread(target=self._loop, name="activity-dbus", daemon=True)
        self._thread.start()
        return True

    def _claim(self):
        """A connection that owns the name, or None."""
        from jeepney.bus_messages import message_bus
        try:
            conn = self._connect()
            reply = conn.send_and_get_reply(message_bus.RequestName(SERVICE, 4), timeout=TIMEOUT_S)
        except Exception as exc:
            print(f"[activity] no session bus: {type(exc).__name__}: {exc}")
            return None
        if not reply.body or reply.body[0] != 1:  # 1: the primary owner
            print(f"[activity] {SERVICE} is taken (another Appy?): no window watcher")
            conn.close()
            return None
        return conn

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            conn = self._conn
            if conn is None:  # lost: the watcher script finds him again by the name
                if not self._stop.wait(RECONNECT_S):
                    self._conn = self._claim()
                continue
            try:
                self._handle(conn, conn.receive(timeout=0.5))
            except TimeoutError:
                continue
            except Exception as exc:
                if self._stop.is_set():
                    return
                print(f"[activity] D-Bus connection lost: {type(exc).__name__}: {exc}")
                self._conn = None
                try:
                    conn.close()
                except Exception:
                    pass

    def _handle(self, conn, msg) -> None:
        from jeepney import MessageType, new_error, new_method_return
        from jeepney.low_level import HeaderFields
        if msg.header.message_type != MessageType.method_call:
            return
        if msg.header.fields.get(HeaderFields.member) != "Event":
            conn.send(new_error(msg, "org.freedesktop.DBus.Error.UnknownMethod"))
            return
        conn.send(new_method_return(msg))  # first: KWin mustn't wait on Appy's handling
        try:
            event = json.loads(msg.body[0]) if msg.body else None
        except (ValueError, TypeError):
            event = None
        if not isinstance(event, dict):
            print("[activity] an event that isn't a JSON object: dropped")
            return
        try:
            self.handler(event)
        except Exception as exc:
            print(f"[activity] handling {event.get('kind')!r} failed: {type(exc).__name__}: {exc}")
