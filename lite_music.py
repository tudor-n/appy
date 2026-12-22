"""The lite Appy's music (lite.py): the workstation's DJ on the lab laptop, playing through the TV.

The same tools and taste as there (dj.py, taste/), with its own spotifyd as the Spotify device
"Appy lab". What's different here:
- It runs only while the board is his: on standby there's no spotifyd, no Spotify call and no
  tagging, and the workstation's Appy taking over ends the song.
- The laptop has no desktop session of its own to rely on, so spotifyd and the MPRIS side
  (riff.py) meet on a private D-Bus daemon started here.
- No sound server either: spotifyd plays straight to ALSA, the TV's HDMI output (or
  LITE_AUDIO_DEVICE). Its switch starts muted on a machine without alsa-utils, so it's opened here.
- The screensaver means Tudor isn't in the room: the song pauses, and goes on if he's back soon.

The logins are the laptop's own (`spotify_login.py` run there; lab-hub's lite-spotify.sh): Spotify
gives a new refresh token with each refresh, so a login shared with the workstation would log one of
the two out.

Everything is handed in, so tests reach no Spotify, D-Bus or sound card.
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

from dj import DJ, Ducker
from player import BackgroundPlayer, _die_with_parent
from riff import SPOTIFYD_OWN_PREFIX, SPOTIFYD_PREFIX, ActivePlayer, RiffError, SpotifydPlayer
from spotify import Spotify, SpotifyError
from spotify_auth import TokenStore
from song_carry import SongCarry
from taste.autodj import AutoDJ
from taste.discovery import Discovery
from taste.history import History
from taste.library import Library
from taste.llm import JsonLLM, LLMError
from taste.maintenance import TICK_S as MAINTAIN_S, Maintenance
from taste.match import Matcher
from taste.note import NoteReader
from taste.picker import Picker
from taste.playlists import Playlists
from taste.radio import AppyRadio
from taste.tags import ArtistTags

DEVICE_NAME = "Appy lab"   # not "Appy": Spotify knows a device by its name
VOLUME = 100               # % at his start: Tudor sets it with the TV's own buttons
WATCH_S = 3.0
AWAY_S = 3.0               # the screensaver on this long before the song pauses (hub-server restarting
                           # reads as "on" for a moment)
RESUME_S = 30 * 60.0       # away longer than this: the song stays paused
ASOUND = Path("/proc/asound")
SHARED = "labhub"          # the board's own mixed output (lab-hub laptop/sound.py writes ~/.asoundrc)


def tv_output(root: Path = ASOUND) -> tuple[str, int] | None:
    """(ALSA device, card number) of the first HDMI output, the one with a screen on it first."""
    found = []
    for card in root.glob("card[0-9]*"):
        devices = sorted(int(re.match(r"pcm(\d+)p", info.parent.name)[1]) for info in card.glob("pcm*p/info")
                         if re.search(r"^id: HDMI", info.read_text(errors="replace"), re.MULTILINE))
        screens = [bool(re.search(r"^monitor_present\s+1", eld.read_text(errors="replace"), re.MULTILINE))
                   for eld in sorted(card.glob("eld*"), key=lambda e: [int(n) for n in re.findall(r"\d+", e.name)])]
        for i, device in enumerate(devices):  # the driver lists both in the same order, as a rule
            found.append((not (i < len(screens) and screens[i]), int(card.name[4:]), device))
    if not found:
        return None
    _, number, device = min(found)
    return f"plughw:{number},{device}", number


def unmute_tv(card: int) -> bool:
    """Opens the HDMI output's switch ("IEC958"), closed until something does. Never raises."""
    try:
        alsa = ctypes.CDLL("libasound.so.2")
        for name in ("snd_mixer_first_elem", "snd_mixer_elem_next"):
            getattr(alsa, name).restype = ctypes.c_void_p
            getattr(alsa, name).argtypes = [ctypes.c_void_p]
        alsa.snd_mixer_selem_get_name.restype = ctypes.c_char_p
        alsa.snd_mixer_selem_get_name.argtypes = [ctypes.c_void_p]
        alsa.snd_mixer_selem_has_playback_switch.argtypes = [ctypes.c_void_p]
        alsa.snd_mixer_selem_set_playback_switch_all.argtypes = [ctypes.c_void_p, ctypes.c_int]
        mixer = ctypes.c_void_p()
        if alsa.snd_mixer_open(ctypes.byref(mixer), 0) < 0:
            return False
        try:
            if (alsa.snd_mixer_attach(mixer, f"hw:{card}".encode()) < 0
                    or alsa.snd_mixer_selem_register(mixer, None, None) < 0 or alsa.snd_mixer_load(mixer) < 0):
                return False
            done, elem = False, alsa.snd_mixer_first_elem(mixer)
            while elem:
                if (alsa.snd_mixer_selem_get_name(elem) or b"").startswith(b"IEC958") and \
                        alsa.snd_mixer_selem_has_playback_switch(elem):
                    done = alsa.snd_mixer_selem_set_playback_switch_all(elem, 1) >= 0 or done
                elem = alsa.snd_mixer_elem_next(elem)
            return done
        finally:
            alsa.snd_mixer_close(mixer)
    except (OSError, AttributeError) as exc:
        print(f"[music] couldn't unmute the TV: {type(exc).__name__}: {exc}", flush=True)
        return False


def shared_output(rc: Path | None = None, opens: Callable[[str], bool] | None = None) -> str | None:
    """The output the board shares with him, so its sounds and his music play at once, under one
    volume; None when it isn't set up or doesn't open: then straight to the TV."""
    try:
        if f"pcm.{SHARED} " not in (rc or Path.home() / ".asoundrc").read_text(errors="replace"):
            return None
    except OSError:
        return None
    return SHARED if (opens or pcm_opens)(SHARED) else None


def pcm_opens(name: str) -> bool:
    try:
        alsa, handle = ctypes.CDLL("libasound.so.2"), ctypes.c_void_p()
        alsa.snd_pcm_open.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_int]
        alsa.snd_pcm_close.argtypes = [ctypes.c_void_p]
        if alsa.snd_pcm_open(ctypes.byref(handle), name.encode(), 0, 1) < 0:  # to play, without waiting
            return False
        alsa.snd_pcm_close(handle)
        return True
    except (OSError, AttributeError) as exc:
        print(f"[music] couldn't try {name}: {type(exc).__name__}: {exc}", flush=True)
        return False


def find_output(chosen: str = "", asound: Path = ASOUND) -> str:
    """The ALSA output to play to now, unmuted: `chosen` (LITE_AUDIO_DEVICE), the shared one, or the TV's
    own. Looked for at each start: the TV may have been off, or the card late, before."""
    device, card = (chosen, None) if chosen else tv_output(asound) or ("default", None)
    if card is not None:
        unmute_tv(card)
        device = shared_output() or device
    return device


class PrivateBus:
    """A D-Bus daemon of his own, for spotifyd and riff.py: both read its address from the
    environment. It ends with him."""

    def __init__(self, popen: Callable = subprocess.Popen):
        self._popen = popen
        self._proc = None

    def start(self) -> bool:
        if self._proc is not None and self._proc.poll() is None:
            return True
        self.stop()
        try:
            self._proc = self._popen(["dbus-daemon", "--session", "--nofork", "--nopidfile", "--print-address=1"],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     text=True, preexec_fn=_die_with_parent)
        except OSError as exc:
            print(f"[music] no D-Bus: {exc}", flush=True)
            return False
        address = self._proc.stdout.readline().strip()
        if not address:
            self.stop()
            return False
        os.environ["DBUS_SESSION_BUS_ADDRESS"] = address
        return True

    def stop(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        proc.stdout.close()


STANDBY = "The workstation's Appy has the board."


class LiteSpotify(Spotify):
    """Refuses while the board isn't his: a library build under way at the handover ends there."""
    allowed: Callable[[], bool] = staticmethod(lambda: True)

    def _request(self, *args, **kwargs):
        if not self.allowed():
            raise SpotifyError(STANDBY)
        return super()._request(*args, **kwargs)


class LiteLLM(JsonLLM):
    """The same for the model: tagging goes on for many calls."""
    allowed: Callable[[], bool] = staticmethod(lambda: True)

    def complete_json(self, *args, **kwargs):
        if not self.allowed():
            raise LLMError(STANDBY)
        return super().complete_json(*args, **kwargs)


class LitePlayer(SpotifydPlayer):
    """spotifyd, also when it plays on without its MPRIS name (after a network drop, seen live on the
    workstation; this laptop's Wi-Fi drops now and then): then by its other name, which it holds all
    along, so the screensaver and "pause" still reach it."""

    def __init__(self, bus=None, pid=None):
        super().__init__(bus, pid)
        self._by_other: str | None = None  # the name it was seen playing under without the first

    def _resolve(self, prefix: str = SPOTIFYD_PREFIX) -> str | None:
        name = super()._resolve(prefix)
        if prefix != SPOTIFYD_PREFIX or not name:
            return name
        if self._bus.has_owner(name):
            self._by_other = None
            return name
        other = super()._resolve(SPOTIFYD_OWN_PREFIX)
        if not other or not self._bus.has_owner(other):
            return name
        if self._by_other != other:
            self._bus.bus_name = other
            if str(self._bus.get("PlaybackStatus")) != "Playing":
                return name  # simply not the playback device
            self._by_other = other
        return other


class LiteMusic:
    """`wake()` and `sleep()` from lite's worker, `presence(here)` from its ticker."""

    def __init__(self, client, model: str, *, background: BackgroundPlayer, spotify, bus, own=None,
                 before_start: Callable[[], object] = lambda: None, paths: dict | None = None,
                 clock: Callable[[], float] = time.monotonic, threads: bool = True):
        self.background, self.bus, self._before_start, self._clock = background, bus, before_start, clock
        self._threads = threads
        self.on_card: Callable[[dict], None] = lambda card: None  # a song Appy Radio went on to
        self.active = False
        self._away_since: float | None = None
        self._paused_at: float | None = None  # when the screensaver paused it
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._lock = threading.Lock()         # waking, and going to sleep

        self.own = own if own is not None else LitePlayer(pid=background.pid)
        self.player = ActivePlayer([self.own])
        paths = paths or {}
        self.library = library = Library(spotify=spotify, **({"path": paths["library"]} if "library" in paths else {}))
        llm = LiteLLM(client, model)
        llm.allowed = lambda: self.active
        if isinstance(spotify, LiteSpotify):
            spotify.allowed = lambda: self.active
        tags = ArtistTags(llm=llm, library=library, **({"path": paths["tags"]} if "tags" in paths else {}))
        matcher, history = Matcher(library), History()
        self.note = NoteReader(None, library)
        self.pickers = [Picker(library, tags, note=self.note) for _ in range(2)]
        playlist_picker, radio_picker = self.pickers
        self.note.pickers = self.pickers
        discovery = Discovery(llm, spotify, library, tags=tags, disliked=radio_picker.is_disliked)
        self.auto_dj = AutoDJ(radio_picker, AppyRadio(spotify, library), spotify, history, tags=tags,
                              library=library, llm=llm, repeating=self._repeating, discovery=discovery)
        self.dj = DJ(self.player, spotify, player_running=background.running, own_player=self.own,
                     start_player=self._start_player, matcher=matcher, auto_dj=self.auto_dj,
                     playlists=Playlists(spotify, library, playlist_picker, history, llm=llm, discovery=discovery),
                     device_name=background.name)
        # quieter while he talks (lite_voice.py). A new spotifyd starts at VOLUME: nothing to recover
        self.ducker = Ducker(self.player, **({} if threads else {"run": lambda job: job()}))
        self.dj.set_volume_hook(self.ducker.on_volume_change, self.ducker.saved_volume)
        self.maintenance = Maintenance(library, matcher, tags, self.note)
        self.carry = SongCarry(self.dj, [self.own], waiting=self._waiting)  # from and to the workstation's Appy

    @classmethod
    def from_env(cls, client, model: str, env=os.environ, asound: Path = ASOUND) -> "LiteMusic | None":
        """None (said on the console) without spotifyd or the laptop's own logins."""
        client_id = env.get("SPOTIFY_CLIENT_ID", "").strip()
        tokens = TokenStore(client_id=client_id)
        background = BackgroundPlayer(name=DEVICE_NAME)
        if not client_id or not background.binary.is_file() or not background.logged_in() or not tokens.path.is_file():
            print("[music] off: not set up (lab-hub's lite-spotify.sh)")
            return None
        chosen = env.get("LITE_AUDIO_DEVICE", "").strip()

        def use_output() -> None:
            device = find_output(chosen, asound)
            background.output = ("--backend", "alsa", "--device", device, "--audio-format", "s16",
                                 "--volume-controller", "soft-volume", "--initial-volume", str(VOLUME))
            print(f"[music] playing through {device}", flush=True)
        print("[music] on")
        return cls(client, model, background=background, spotify=LiteSpotify(tokens), bus=PrivateBus(),
                   before_start=use_output)

    # -- his side ----------------------------------------------------------------------------------
    def set_memory(self, memory) -> None:
        self.note.memory = memory
        self.dj.set_taste(memory, self.pickers, refresh=self.note.refresh)

    def wake(self) -> None:
        """The board is his."""
        with self._lock:
            if self.active or self._stop.is_set():
                return
            self.active, self._away_since, self._paused_at = True, None, None
        self._start_player()
        self.carry.take_over(here=False)  # it plays once he's there: presence, within a moment
        self._wake.set()

    def _waiting(self) -> bool:
        return self._paused_at is not None and self._clock() - self._paused_at < RESUME_S

    def sleep(self) -> None:
        """The workstation's Appy has it: the song ends, and nothing runs."""
        with self._lock:
            if not self.active:
                return
            self.active = False
        self.carry.stopped()
        self.auto_dj.stop("the workstation is back")
        self.ducker.restore_now()
        self.background.stop()
        self.bus.stop()

    def _start_player(self) -> bool:
        if not self.active or not self.bus.start():
            return False
        self._before_start()
        started = self.background.start()
        if not started:
            print(f"[music] player off: {self.background.problem}", flush=True)
        return started

    def _repeating(self) -> bool:
        try:
            return self.own.loop() == "Track"
        except RiffError:
            return False

    def presence(self, here: bool) -> None:
        """The screensaver on: he isn't in the room, so the song waits for him."""
        if not self.active:
            return
        now = self._clock()
        try:
            if here:
                self._away_since = None
                self.carry.there()
                if self._paused_at is not None:
                    paused, self._paused_at = self._paused_at, None
                    if now - paused < RESUME_S and self.own.is_running() and not self.own.is_playing():
                        self.own.play()
            elif self._away_since is None:
                self._away_since = now
            elif now - self._away_since >= AWAY_S and self.own.is_playing():  # also one started since
                self._paused_at = now  # first: the pause can work and its answer still be late
                self.own.pause()
        except RiffError as exc:
            print(f"[music] screensaver: {exc}", flush=True)

    # -- in the background, only while the board is his --------------------------------------------
    def start(self) -> None:
        if not self._threads:
            return
        threading.Thread(target=self._watch, daemon=True, name="lite-music").start()
        threading.Thread(target=self._maintain, daemon=True, name="lite-taste").start()

    def _watch(self) -> None:
        while not self._stop.wait(WATCH_S):
            if self.active:
                self.watch_once()

    def watch_once(self) -> None:
        self.player.tick(self._song_changed,
                         lambda: self.auto_dj.tick(own_playing=self.own.is_playing(), riff_playing=False))
        self.carry.watch()

    def _maintain(self) -> None:
        while not self._stop.is_set():
            if self.active:
                self.maintenance.step()
            self._wake.wait(MAINTAIN_S)
            self._wake.clear()

    def _song_changed(self, player, now: dict) -> None:
        self.dj.saw_song(now, player)
        if self.active and (moved_on := self.auto_dj.on_track_change(now)):
            card = self.dj.music_card("play_music", json.dumps({"playing": moved_on["title"], "queued": False,
                                                                **moved_on}))
            if card:
                self.on_card(card)

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        self.sleep()
