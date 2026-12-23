"""Which microphone the ear listens to: MIC_DEVICE, else the ReSpeaker, else a Bluetooth mic,
else the system default."""
import subprocess
from typing import NamedTuple

import numpy as np


class Mic(NamedTuple):
    device: str | None  # PulseAudio source name; None is the system default
    kind: str  # "respeaker", "fixed" (MIC_DEVICE), "bluetooth" or "default"

    @property
    def channels(self) -> int:
        """How many to record: the ReSpeaker's two carry different audio, so never mixed."""
        return 2 if self.kind == "respeaker" else 1


def _is_respeaker(name: str) -> bool:
    # Its playback monitor has the name too, hence the prefix
    return name.startswith("alsa_input.") and "reSpeaker_XVF3800" in name


def _names(sources: str) -> list[str]:
    return [fields[1] for line in sources.splitlines() if len(fields := line.split()) > 1]


def list_sources() -> str:
    """`pactl list sources short`, or "" when it fails."""
    try:
        return subprocess.check_output(["pactl", "list", "sources", "short"], text=True,
                                       stderr=subprocess.DEVNULL, timeout=5)
    except Exception:
        return ""


def pick(sources: str, fixed: str | None) -> Mic:
    """The mic to open. With no list to check it against, MIC_DEVICE is taken at its word."""
    names = _names(sources)
    if fixed and (not names or fixed in names):
        return Mic(fixed, "respeaker" if _is_respeaker(fixed) else "fixed")
    for name in names:
        if _is_respeaker(name):
            return Mic(name, "respeaker")
    for name in names:
        if "bluez_input." in name:
            return Mic(name, "bluetooth")
    return Mic(None, "default")


def gone(current: Mic, sources: str) -> bool:
    """Has this mic left the list? (The system default never does.)"""
    return current.device is not None and current.device not in _names(sources)


def better(current: Mic, sources: str, fixed: str | None) -> Mic | None:
    """The mic to switch to, or None to stay: only when this one is gone, or MIC_DEVICE or the
    ReSpeaker has turned up."""
    if not _names(sources):
        return None  # pactl failed: nothing to go on
    new = pick(sources, fixed)
    if gone(current, sources):
        return new
    if new.kind in ("fixed", "respeaker") and new.device != current.device:
        return new
    return None


def one_channel(raw: bytes, channels: int, use: int) -> np.ndarray:
    """Channel `use` of interleaved float32 audio, as an array of its own."""
    audio = np.frombuffer(raw, dtype=np.float32)
    if channels > 1:
        audio = audio[use % channels::channels]
    return audio.copy()
