"""Music players over MPRIS on the session bus: Riff (dev.diegovsky.Riff, Tudor's GTK
Spotify client) and spotifyd (Appy's own background player), plus ActivePlayer, which
follows whichever of them is playing.

Transport, volume and "what's playing" go through here: local, instant, and no Spotify
login needed. Searching and starting something specific goes through spotify.py.
"""
import re
import threading
import time
from typing import Callable

BUS_NAME = "org.mpris.MediaPlayer2.dev.diegovsky.Riff"
OBJECT_PATH = "/org/mpris/MediaPlayer2"
PLAYER = "org.mpris.MediaPlayer2.Player"
RIFF_IDLE_TITLE = "Not playing"
# spotifyd takes this name (+ its PID) once it is the playback device
SPOTIFYD_PREFIX = "org.mpris.MediaPlayer2.spotifyd."
# spotifyd's other name, held all along; it carries the same MPRIS object
SPOTIFYD_OWN_PREFIX = "rs.spotifyd."


class RiffError(Exception):
    """Something went wrong talking to Riff; the message is fit to say out loud."""


class RiffNotRunning(RiffError):
    def __init__(self, message: str = "Riff isn't open."):
        super().__init__(message)


def _variant(value):
    """jeepney hands a variant over as (signature, value); unwrap it, and the variants
    nested in an a{sv} (MPRIS Metadata) or av."""
    sig, inner = value
    if sig == "a{sv}":
        return {k: _variant(v) for k, v in inner.items()}
    if sig == "av":
        return [_variant(v) for v in inner]
    if sig == "v":
        return _variant(inner)
    return inner


class JeepneyBus:
    """The only code that touches D-Bus. One blocking connection, opened lazily. Every
    failure (an error reply, a timeout, a dropped bus) comes out as a RiffError, because
    callers include the mic and speaker threads, which must never die of one."""

    TIMEOUT_S = 0.5  # Riff answers in milliseconds; a stall must not hold up audio threads

    def __init__(self, bus_name: str = BUS_NAME, connect=None):
        self.bus_name = bus_name  # whose MPRIS interface call/get/set talk to
        self._connect = connect or self._open
        self._conn = None
        self._lock = threading.Lock()

    @staticmethod
    def _open():
        from jeepney.io.blocking import open_dbus_connection
        return open_dbus_connection(bus="SESSION")

    def _send(self, msg):
        from jeepney.wrappers import DBusErrorResponse, unwrap_msg
        with self._lock:
            try:
                if self._conn is None:
                    self._conn = self._connect()
                reply = self._conn.send_and_get_reply(msg, timeout=self.TIMEOUT_S)
                return unwrap_msg(reply)
            except DBusErrorResponse as e:
                raise RiffError("Riff didn't answer.") from e
            except (TimeoutError, OSError, ConnectionError, ValueError) as e:
                self._drop()  # reconnect next time
                raise RiffError("Riff didn't answer.") from e

    def _drop(self):
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
        self._conn = None

    def _address(self):
        from jeepney import DBusAddress
        return DBusAddress(OBJECT_PATH, bus_name=self.bus_name, interface=PLAYER)

    def has_owner(self, name: str) -> bool:
        from jeepney.bus_messages import message_bus
        return bool(self._send(message_bus.NameHasOwner(name))[0])

    def list_names(self) -> list[str]:
        from jeepney.bus_messages import message_bus
        return list(self._send(message_bus.ListNames())[0])

    def call(self, method: str, *args, signature: str = ""):
        from jeepney import new_method_call
        # jeepney needs a tuple body, also an empty one
        return self._send(new_method_call(self._address(), method, signature, tuple(args)))

    def get(self, prop: str):
        from jeepney import Properties
        return _variant(self._send(Properties(self._address()).get(prop))[0])

    def set(self, prop: str, signature: str, value):
        from jeepney import Properties
        self._send(Properties(self._address()).set(prop, signature, value))


def _track_uri(meta) -> str | None:
    """The Spotify URI in MPRIS metadata's track id, or None."""
    track = str((meta or {}).get("mpris:trackid") or "")
    if track.startswith("spotify:track:"):
        return track
    m = re.search(r"/track/([A-Za-z0-9]+)$", track, re.IGNORECASE)
    return f"spotify:track:{m.group(1)}" if m else None


class MprisPlayer:
    """One MPRIS player. Every call raises RiffNotRunning if it isn't on the bus."""

    BUS_NAME: str | None = None
    NOT_RUNNING = "My music player isn't open."
    # Not to be given many volumes in a row (dj.Ducker): both send Spotify a request at each one
    # (librespot's Spirc), and after a few fades it refuses them all
    fades = False

    def __init__(self, bus=None):
        self._bus = bus if bus is not None else JeepneyBus(self.BUS_NAME or "")

    def _resolve(self) -> str | None:
        return self.BUS_NAME

    def is_running(self) -> bool:
        try:
            name = self._resolve()
            if not name or not self._bus.has_owner(name):
                return False
            self._bus.bus_name = name
            return True
        except Exception:
            return False

    def _require(self):
        if not self.is_running():
            raise RiffNotRunning(self.NOT_RUNNING)

    def _call(self, method: str, *args, signature: str = ""):
        self._require()
        self._bus.call(method, *args, signature=signature)

    def _get(self, prop: str):
        self._require()
        return self._bus.get(prop)

    def status(self) -> str:
        return str(self._get("PlaybackStatus"))

    def is_playing(self) -> bool:
        try:
            return self.status() == "Playing"
        except Exception:
            return False

    def play(self):
        self._call("Play")

    def pause(self):
        self._call("Pause")

    def next(self):
        self._call("Next")

    def previous(self):
        self._call("Previous")

    def restart(self):
        """The song playing from its start, playing. SetPosition needs the track's id;
        without one, seek back by the position."""
        track = (self._get("Metadata") or {}).get("mpris:trackid")
        if track:
            self._call("SetPosition", str(track), 0, signature="ox")
        else:
            self._call("Seek", -int(self._get("Position") or 0), signature="x")
        self._call("Play")

    def volume(self) -> float:
        return float(self._get("Volume"))

    def set_volume(self, v: float):
        self._require()
        self._bus.set("Volume", "d", min(1.0, max(0.0, float(v))))

    def shuffle(self, on: bool):
        self._require()
        self._bus.set("Shuffle", "b", bool(on))

    def loop(self) -> str:
        """"None", "Track" or "Playlist"."""
        return str(self._get("LoopStatus"))

    def set_loop(self, mode: str):
        self._require()
        self._bus.set("LoopStatus", "s", mode)

    def track_uri(self) -> str | None:
        """The Spotify URI of the song loaded ("spotify:track:…", from its MPRIS track id:
        spotifyd's is "/spotify/track/<id>"), or None if it has no Spotify track id."""
        return _track_uri(self._get("Metadata"))

    def loaded(self) -> dict | None:
        """The song loaded, for the other Appy (song_carry.py): {uri (None: it has no Spotify id),
        title, artist, position_s (None: it can't say), length_s (0: unknown), playing}, or None."""
        now = self.now_playing()
        if now is None:
            return None
        meta = self._get("Metadata") or {}
        try:
            position = max(0, int(self._get("Position") or 0)) / 1e6
        except RiffError:
            position = None
        return {"uri": _track_uri(meta), "title": now["title"], "artist": now["artist"],
                "position_s": position,
                "length_s": max(0, int(meta.get("mpris:length") or 0)) / 1e6, "playing": self.is_playing()}

    def now_playing(self) -> dict | None:
        meta = self._get("Metadata") or {}
        title = meta.get("xesam:title")
        artists = meta.get("xesam:artist") or []
        # Riff's placeholder while nothing is loaded: "Not playing", no artist
        if not title or (title == RIFF_IDLE_TITLE and not artists):
            return None
        return {
            "title": str(title),
            "artist": str(artists[0]) if artists else "",
            "album": str(meta.get("xesam:album") or ""),
        }


class Riff(MprisPlayer):
    """Tudor's Riff. It can't be told to play a specific song (its MPRIS OpenUri isn't
    implemented), so it's only ever controlled, never started or launched, by Appy."""

    BUS_NAME = BUS_NAME
    NOT_RUNNING = "Riff isn't open."


class SpotifydPlayer(MprisPlayer):
    """Appy's background player. Its MPRIS name carries spotifyd's PID and only exists
    while it is the playback device. With `pid()` (BackgroundPlayer.pid) only Appy's own
    instance counts, never a leftover or hand-started spotifyd."""

    NOT_RUNNING = "My music player isn't playing anything."

    def __init__(self, bus=None, pid: Callable[[], int | None] | None = None):
        super().__init__(bus)
        self._pid = pid

    def _resolve(self, prefix: str = SPOTIFYD_PREFIX) -> str | None:
        if self._pid is not None:
            pid = self._pid()
            return f"{prefix}instance{pid}" if pid else None
        return next((n for n in self._bus.list_names() if n.startswith(prefix)), None)

    def track_uri(self) -> str | None:
        """As MprisPlayer.track_uri, also when spotifyd lost its MPRIS name: seen live
        after a network drop, it reconnected and played on without taking the name back,
        so the start check (dj._own_shows) couldn't see a play that didn't take. Its
        other name carries the same player. Only here: controls and "is it playing"
        stay on the MPRIS name, which is spotifyd's way of saying it's the device."""
        try:
            return super().track_uri()
        except RiffNotRunning:
            name = self._resolve(SPOTIFYD_OWN_PREFIX)
            if not name or not self._bus.has_owner(name):
                raise
            self._bus.bus_name = name
            return _track_uri(self._bus.get("Metadata"))


class ActivePlayer:
    """Whichever player Tudor means: the one playing; else the one that played last (so
    "resume" goes back to it); else the first one that's open."""

    def __init__(self, players: list):
        self.players = players
        self._last = None
        self._songs: dict[int, dict] = {}  # id(player) -> the song it last played (watch)

    def observe(self) -> None:
        """Note which player is playing right now (called every few seconds by `watch`),
        so "resume" goes back to the one Tudor last played, even by hand in Riff."""
        for p in self.players:
            try:
                playing = p.is_playing()
            except Exception:
                playing = False
            if playing:
                self._last = p
                return

    def tick(self, on_track_change: Callable | None = None,
             on_tick: Callable[[], None] | None = None) -> None:
        """One look: `observe`, then `on_track_change(player, now)` for each player that is
        playing a different song than the last one it was seen playing (a song changed
        while paused counts once it plays), then `on_tick()`. Errors in the callbacks are
        logged, never raised: this runs on the watcher thread."""
        self.observe()
        for p in self.players:
            try:
                now = p.now_playing() if p.is_playing() else None
            except Exception:
                now = None
            if now is None or self._songs.get(id(p)) == now:
                continue
            self._songs[id(p)] = now
            if on_track_change is not None:
                try:
                    on_track_change(p, now)
                except Exception as e:
                    print(f"[music] track change: {type(e).__name__}: {e}", flush=True)
        if on_tick is not None:
            try:
                on_tick()
            except Exception as e:
                print(f"[music] player watch: {type(e).__name__}: {e}", flush=True)

    def watch(self, interval: float = 3.0, on_track_change: Callable | None = None,
              on_tick: Callable[[], None] | None = None) -> None:
        """Run `tick` in the background for the rest of the run."""
        def loop():
            while True:
                time.sleep(interval)
                try:
                    self.tick(on_track_change, on_tick)
                except Exception as e:  # the watch never dies
                    print(f"[music] player watch: {type(e).__name__}: {e}", flush=True)
        threading.Thread(target=loop, daemon=True, name="player-watch").start()

    def current(self):
        for p in self.players:
            if p.is_playing():
                self._last = p
                return p
        if self._last is not None and self._last.is_running():
            return self._last
        for p in self.players:
            if p.is_running():
                return p
        raise RiffNotRunning("No music player is open.")

    def is_running(self) -> bool:
        return any(p.is_running() for p in self.players)

    def is_playing(self) -> bool:
        return any(p.is_playing() for p in self.players)

    def status(self) -> str:
        return self.current().status()

    def play(self):
        self.current().play()

    def pause(self):
        self.current().pause()

    def next(self):
        self.current().next()

    def previous(self):
        self.current().previous()

    def restart(self):
        self.current().restart()

    def volume(self) -> float:
        return self.current().volume()

    def set_volume(self, v: float):
        self.current().set_volume(v)

    def shuffle(self, on: bool):
        self.current().shuffle(on)

    def loop(self) -> str:
        return self.current().loop()

    def set_loop(self, mode: str):
        self.current().set_loop(mode)

    def now_playing(self) -> dict | None:
        return self.current().now_playing()
