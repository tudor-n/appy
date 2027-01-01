"""The sound stream of Appy's music player on this computer (pactl calls it a sink input), for the
ducker (dj.py). Lowering it is heard at once and stays here. The player's own volume is Spotify's:
each change is a request, and a fade of 50 had Spotify refusing them all (1 Jan, 429).

PipeWire remembers a stream's level after it closes, also when its player is killed, and the next one
opens at it: whoever lowers it has to put it back (Ducker.tick, Ducker.recover).
"""
import json
import math
import os
import subprocess
from typing import Callable

from riff import RiffError

TIMEOUT_S = 1.0
FULL = 65536  # pactl's 100 %, 0 dB


class StreamGone(RiffError):
    """The player has no stream open: it's stopped, or has only just started."""


class SoundStream:
    """Its volume goes from 0 to 1 over 60 dB, as the player's own does, so a step is as loud on both."""

    fades = True

    def __init__(self, pid: Callable[[], int | None], run=subprocess.run):
        """`pid()`: the player's process, or None."""
        self._pid = pid
        self._run = run
        self._index: str | None = None  # the stream, as last found

    def there(self) -> bool:
        try:
            self.volume()
            return True
        except RiffError:
            return False

    def volume(self) -> float:
        # pactl's scale is cubed: value = FULL * 10 ** (dB / 60)
        return max(0.0, 1 + math.log10(max(1, self._find()) / FULL))

    def set_volume(self, v: float) -> None:
        value = str(round(FULL * 10 ** (max(0.0, v) - 1)))
        if self._index is None or self._pactl("set-sink-input-volume", self._index, value) is None:
            self._find()  # the player opened a new one
            if self._pactl("set-sink-input-volume", self._index, value) is None:
                self._index = None
                raise StreamGone("the player's stream is gone")

    def _find(self) -> int:
        """Its level as pactl has it. Raises StreamGone without one."""
        self._index = None
        pid = self._pid()
        out = self._pactl("-f", "json", "list", "sink-inputs") if pid else None
        try:
            for stream in json.loads(out or "[]"):
                if stream.get("properties", {}).get("application.process.id") == str(pid) and stream.get("volume"):
                    self._index = str(stream["index"])
                    return max(channel["value"] for channel in stream["volume"].values())
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            raise RiffError(f"pactl's answer makes no sense: {type(e).__name__}") from None
        raise StreamGone("the player has no stream open")

    def _pactl(self, *args: str) -> str | None:
        """What it says; None when it couldn't."""
        try:
            done = self._run(["pactl", *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                             timeout=TIMEOUT_S, env={**os.environ, "LC_ALL": "C.UTF-8"})
        except (OSError, subprocess.SubprocessError) as e:
            raise RiffError(f"pactl: {type(e).__name__}") from None
        return None if done.returncode else done.stdout
