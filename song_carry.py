"""The song goes along when the lab board switches between the two Appys (handover.py).

`watch()`, from the player watcher every few seconds, notes what's playing and how far it is; the
handover document carries it (`export`), so it's there even when this Appy dies without a word. The
other one plays it on from about there (`receive`): the workstation's at once, unless something plays
there already; the lite one when the board becomes his (`take_over`), and with the screensaver on once
Tudor is back (`there`). A song he paused isn't started: it's what "resume" plays (`resume`).

Spotify plays on one device at a time, so the one before goes quiet by itself.
"""
from __future__ import annotations

import math
import re
import threading
import time
from typing import Callable

from riff import RiffError
from spotify import SpotifyError
from spotify_auth import SpotifyAuthError

LOST_S = 12.0          # a workstation that died is noticed this late: that long played to nobody
OVER_S = 60.0          # the song should have ended this long ago: the document is an old one
UNKNOWN_LENGTH_S = 600.0
END_S = 5.0            # never started closer to its end than this
JUMP_S = 5.0           # off by more than this: he jumped in the song, the document is due again
WAIT_S = 30 * 60.0     # for him to be back (as lite_music.RESUME_S)
ONCE_S = 120.0         # the same song isn't taken again this soon
CONTEXT_TRIES = 3
WEB_TIMEOUT_S = 2.0
URI = re.compile(r"spotify:track:[A-Za-z0-9]{1,40}")
CONTEXT = re.compile(r"spotify:[A-Za-z0-9:_.%-]{1,200}")


def checked(raw) -> dict | None:
    """The other Appy's song, or None when it isn't one."""
    if not isinstance(raw, dict) or not isinstance(raw.get("playing"), bool):
        return None
    uri, context = raw.get("uri"), raw.get("context")
    numbers = [raw.get("position_s"), raw.get("length_s"), raw.get("at")]
    if not (isinstance(uri, str) and URI.fullmatch(uri)) or not all(
            isinstance(n, (int, float)) and not isinstance(n, bool) and math.isfinite(n) and n >= 0 for n in numbers):
        return None
    return {"uri": uri, "context": context if isinstance(context, str) and CONTEXT.fullmatch(context) else None,
            "title": str(raw.get("title") or "")[:200], "artist": str(raw.get("artist") or "")[:200],
            "radio": raw.get("radio") is True, "playing": raw["playing"],
            "position_s": numbers[0], "length_s": numbers[1], "at": numbers[2]}


def start_at(song: dict, now: float) -> float | None:
    """How far into the song to start, or None: too long ago."""
    gone = max(0.0, now - song["at"]) if song["playing"] else 0.0
    length = song["length_s"]
    if gone > (length - song["position_s"] + OVER_S if length else UNKNOWN_LENGTH_S):
        return None
    at = song["position_s"] + max(0.0, gone - LOST_S)
    return max(0.0, min(at, length - END_S)) if length else at


class SongCarry:
    """`players`: whose song goes along, the first one playing. `waiting()`: paused only because he
    left the room. `touch()`: the handover document changed."""

    def __init__(self, dj, players, *, waiting: Callable[[], bool] = lambda: False,
                 touch: Callable[[], None] = lambda: None, clock: Callable[[], float] = time.time,
                 spawn: Callable[[Callable], None] | None = None):
        self.dj, self.players, self.waiting, self.touch, self._clock = dj, list(players), waiting, touch, clock
        self._spawn = spawn or (lambda fn: threading.Thread(target=fn, daemon=True, name="song-carry").start())
        self._lock = threading.Lock()
        self._song: dict | None = None      # here, as last seen
        self._context: tuple = (None, None, 0)   # (song, its context, times asked)
        self._other: dict | None = None     # the other Appy's, not taken yet
        self._held: dict | None = None      # waits for him: {song, position, since, asked}
        self._taken: tuple = (None, -math.inf)
        dj.on_resume = self.resume

    # -- this Appy's song ------------------------------------------------------------------------
    def watch(self) -> None:
        song, now = None, self._clock()
        for player in self.players:
            try:
                seen = player.loaded() if player.is_running() else None
            except RiffError:
                seen = None
            if seen and seen["uri"] and (song is None or seen["playing"] and not song["playing"]):
                song = seen
        if song:
            if song["position_s"] is None:  # it can't say: counted from when the song was first seen
                was = self._song
                song["position_s"] = self._position(was, now) if was and was["uri"] == song["uri"] else 0.0
            song = {**song, "at": now, "context": self._context_of(song), "radio": self._on_radio()}
        with self._lock:
            was, self._song = self._song, song
        if (was is None) != (song is None) or song and (
                any(was[k] != song[k] for k in ("uri", "playing", "context", "radio"))
                or abs(self._position(was, now) - song["position_s"]) > JUMP_S):
            self.touch()

    def _on_radio(self) -> bool:
        return bool(getattr(self.dj, "_auto_dj", None) and self.dj._auto_dj.active)

    def _context_of(self, song: dict) -> str | None:
        """The album or playlist it's playing from: only the Web API says, and it can be late."""
        uri, context, tries = self._context
        if uri != song["uri"]:
            context, tries = None, 0
        if context is None and tries < CONTEXT_TRIES and song["playing"] and self.dj.spotify is not None:
            tries += 1
            try:
                web = self.dj.spotify.currently_playing(timeout=WEB_TIMEOUT_S, retry=False)
                if web and web.get("uri") == song["uri"]:
                    context, tries = web.get("context_uri"), CONTEXT_TRIES
            except (SpotifyError, SpotifyAuthError):
                pass
        self._context = (song["uri"], context, tries)
        return context

    @staticmethod
    def _position(song: dict, now: float) -> float:
        return song["position_s"] + (now - song["at"] if song["playing"] else 0.0)

    def export(self) -> dict | None:
        now = self._clock()
        with self._lock:
            song = self._song
        if song is None:
            return None
        return {**song, "position_s": round(self._position(song, now), 1), "at": round(now, 1),
                "playing": song["playing"] or self.waiting()}

    def stopped(self) -> None:
        """This Appy's player ended with his stint."""
        with self._lock:
            self._song = self._held = None

    # -- the other Appy's ------------------------------------------------------------------------
    def receive(self, raw, *, play: bool) -> None:
        """`play`: now; else it's kept for `take_over`."""
        song = checked(raw)
        with self._lock:
            self._other = song
        if play and song:
            self.take_over(here=True)

    def take_over(self, here: bool) -> None:
        with self._lock:
            song, self._other = self._other, None
            now = self._clock()
            if song is None or (song["uri"] == self._taken[0] and now - self._taken[1] < ONCE_S):
                return
            at = start_at(song, now)
            if at is None:
                return
            self._taken = (song["uri"], now)
            self._held = {"song": song, "position": at, "since": now, "asked": self.dj.asked}
        if here:
            self.there()

    def there(self) -> None:
        """He's in the room: the song that waited for him goes on."""
        with self._lock:
            held = self._held
            if held is None or not held["song"]["playing"]:
                return
            self._held = None
            if self._clock() - held["since"] > WAIT_S:
                return
        self._spawn(lambda: self._play(held))

    def resume(self) -> dict | None:
        """"Resume" with nothing loaded here: the song he left at the other Appy, once it plays."""
        with self._lock:
            held, self._held = self._held, None
        if held is None:
            return None
        return held["song"] if self._play({**held, "asked": self.dj.asked}) else None

    def _play(self, held: dict) -> bool:
        song = held["song"]

        def wanted() -> bool:  # nothing he asked for meanwhile, nor anything playing here
            return self.dj.asked == held["asked"] and not any(p.is_playing() for p in self.players)
        try:
            if not wanted():
                return False
            done = self.dj.play_on(song, held["position"], wanted)
        except Exception as exc:  # the switch matters more than its music
            print(f"[music] couldn't go on with {song['title']}: {type(exc).__name__}: {exc}", flush=True)
            return False
        if done:
            print(f"[music] going on with {song['title']} at {held['position']:.0f} s", flush=True)
        return done
