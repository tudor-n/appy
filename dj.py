"""Appy's DJ: the play_music, music_control and music_playlist tools, and the
now-playing card.

Finding and starting music by name goes through the Spotify Web API (spotify.py), aimed
at Appy's own background player (spotifyd, player.py), the Spotify Connect device "Appy";
Riff can't be told to play a specific song. Transport, volume and "what's playing" go
over MPRIS (riff.py) to whichever player is playing, his or Tudor's Riff (ActivePlayer);
the song on Appy's own player is read from the Web API first (its MPRIS can lag).
A single song or a vibe plays inside Appy Radio, where the auto-DJ (taste.autodj) carries
on after it; anything else ends the auto-DJ. Tool results are JSON for the LLM and never
contain Spotify URIs or device IDs.
"""
import json
import random
import re
from collections import deque
import queue
import threading
import time
from typing import Callable

from player import DEVICE_NAME
from riff import Riff, RiffError, RiffNotRunning
from sound_stream import StreamGone
from spotify import Spotify, SpotifyError, rate_limited
from spotify_auth import NOT_LOGGED_IN, SpotifyAuthError
from taste.library import Track
from taste.note import dislike_line
from taste.match import Matcher, can_be_misheard, normalize, text_score
from taste.picker import NOT_READY, TasteNotReady
from taste.playlists import ACTIONS as PLAYLIST_ACTIONS
from taste.playlists import PlaylistError

PLAY_KINDS = ("track", "artist", "album", "playlist", "liked", "vibe", "same_album")
NO_QUERY_KINDS = ("liked", "same_album")
# What can be queued: a song, or one song of an artist's (a vibe's words naming one: the
# model sent "something else by prince" as the vibe "Prince", live 11 Dec)
QUEUE_KINDS = ("track", "artist", "vibe")
CONTROL_ACTIONS = ("pause", "resume", "next", "previous", "volume_up", "volume_down",
                   "set_volume", "shuffle_on", "shuffle_off", "now_playing",
                   "repeat_song", "repeat_all", "repeat_off", "restart")
# repeat action -> MPRIS LoopStatus, and LoopStatus -> the word in tool results
LOOP_MODES = {"repeat_song": "Track", "repeat_all": "Playlist", "repeat_off": "None"}
REPEAT_WORDS = {"Track": "song", "Playlist": "all", "None": "off"}
# Appy's background player, among Spotify's devices (exactly; "Happy Speaker" isn't it)
PLAYER_DEVICE_NAME = DEVICE_NAME
VOLUME_STEP = 0.15
DEVICE_POLLS = 5  # spotifyd may still be connecting: look this many times, 1 s apart
NOW_PLAYING_WAIT_S = 4.0  # a playlist can take >2 s to load on spotifyd (seen live)
PLAY_WAIT_S = 3.0  # how long a resume waits for the player to be playing
SKIP_WAIT_S = 3.0  # how long next/previous wait for the player to show the new song
WEB_NOW_TIMEOUT_S = 2.0  # asking the Web API what Appy's player plays; MPRIS is the fallback
# After an Appy Radio start: look for its first song on the Web API for CONFIRM_S, every
# CONFIRM_STEP_S (the Web API can lag the player, and spotifyd can take over 2 s to start:
# NOW_PLAYING_WAIT_S), before sending the play once more (within REPLAY_TIMEOUT_S), then
# look as long again. A start that shows takes one read or a few; one that never does holds
# the turn at most 2 x (CONFIRM_S + WEB_NOW_TIMEOUT_S) + REPLAY_TIMEOUT_S = 18 s
CONFIRM_S, CONFIRM_STEP_S = 5.0, 1.0
REPLAY_TIMEOUT_S = 4.0
LIKED_FALLBACK = 100
LIKED_CONTEXT = ":collection"  # how the Web API names the liked songs ends
ARTIST_SKIPS = 4  # disliking an artist: at most this many of their songs skipped in a row
SETTLE_STEP_S = 1.0
MPRIS_STALE_S = 15.0  # the Web API is hardly ever this late: the player may be stuck
ARTIST_SONGS = 3  # an artist play: this many of their songs first, then the auto-DJ
QUEUED_KEPT = 20  # songs Appy queued, remembered so an artist's next song isn't one of them
# Whisper mishears names over music; a track or artist is looked for in Tudor's library
# too (scores 0-100 from taste.match, which also say how a name sounds):
# A version of a song nobody asked for, in its suffix or brackets ("Hero - Live From Nashville")
_VERSIONS = re.compile(r"\b(live|remix|cover|karaoke|instrumental|acoustic|demo|tribute|made famous|sped up"
                       r"|slowed|nightcore|re-?recorded|unplugged)\b", re.IGNORECASE)
# What he calls an album besides its name
_ALBUM_WORDS = re.compile(r"\b(?:the|my|saved|movie|film|albums?|soundtrack|ost|from|in)\b", re.IGNORECASE)
LIBRARY_SURE = 95  # his library has (nearly) exactly this: play his, skip the search
SPOTIFY_SURE = 90  # else Spotify's top hit is what was asked for: a real request
LIBRARY_MISHEARD = 80  # else his closest-sounding song or artist: it was misheard
# A vibe that may be a misheard artist ("play some plenty" is Plini): its words without
# these, and close in letters as well as sound ("plenty"/Plini 55; "acoustic" sounds like
# AC/DC but is 46, "coffee shop"/CASIOPEA 42)
# ("Kenny Loggins hits", "more Kenny Loggins", "the best of ...": an artist all the same)
VIBE_FILLER = frozenset("something some music songs song for a an the me my play put on kind "
                        "of stuff vibes ish hit hits more best top greatest".split())
VIBE_NAME_LETTERS = 50
# A vibe that's exactly an artist's name on Spotify (not one of Tudor's): only their top hit,
# and only one people listen to (Spotify's 0-100 popularity, when it's given): "rainy
# day", "coffee shop", "night drive" are all some little-heard artist's name too
NAMED_ARTIST_POPULARITY = 40
CARD_STATES = ("playing", "paused")  # the `state` values of the music card
# How far the music goes down while someone talks. Riff and spotifyd map MPRIS volume
# logarithmically over ~60 dB, so a step (not a fraction) is a fixed loudness drop:
# 0.2 ~ 12 dB, a quarter as loud: behind the voice, and still there.
DUCK_STEP = 0.2
# While Tudor talks a mic that hears the music needs it almost gone (~45 dB down); it's only
# for the few seconds of his sentence, then Appy's reply uses DUCK_STEP. The ReSpeaker takes
# the music out by itself (Ducker's mic_is_clean): DUCK_STEP then too.
LISTEN_DUCK_STEP = 0.75
# It fades there and back; on the log scale even steps are an even fade to the ear
FADE_DOWN_S = 0.3
FADE_UP_S = 1.2
FADE_TICK_S = 0.03


def _same_title(a: str, b: str) -> bool:
    """The same song, as MPRIS and the Web API name it ("Enter Sandman" and "Enter Sandman -
    Remastered 2021" both count)."""
    a, b = normalize(a), normalize(b)
    return bool(a and b) and (a == b or a.startswith(b) or b.startswith(a))


def _track(hit: dict) -> Track:
    """A Spotify track hit as a Track, for Appy Radio."""
    return Track(uri=hit["uri"], title=hit["name"], artists=(hit["artist"],) if hit.get("artist") else (),
                 album="", album_uri=hit.get("album_uri") or "", liked=False, playlists=())


def _error(message: str) -> str:
    return json.dumps({"error": message})


class UnsureSong(Exception):
    """Appy's player and the Web API name different songs, and which one is on can't be told."""

    def __init__(self, own: dict, web: dict):
        super().__init__(" or ".join(f"{s['title']} by {s['artist']}" if s.get("artist") else s["title"]
                                     for s in (own, web)))


class DJ:
    def __init__(self, riff, spotify: Spotify | None,
                 sleep: Callable[[float], None] = time.sleep,
                 player_running: Callable[[], bool] = lambda: True,
                 pause_others: Callable[[], None] = lambda: None,
                 own_player=None,
                 start_player: Callable[[], bool] = lambda: False,
                 matcher: Matcher | None = None, playlists=None, auto_dj=None,
                 clock: Callable[[], float] = time.monotonic, device_name: str = PLAYER_DEVICE_NAME):
        """`riff`: the MPRIS side (an ActivePlayer in main); `player_running()`: whether
        the background player process is up (no point waiting for its device if not);
        `matcher`: Tudor's library, for names Whisper misheard (None: Spotify only);
        `playlists`: a taste.playlists.Playlists for music_playlist (None: not set up);
        `auto_dj`: a taste.autodj.AutoDJ (None: songs play the old way, no vibes);
        `device_name`: the background player's name in Spotify."""
        self._device_name = device_name.strip().lower()
        self.riff = riff
        self._player_running = player_running
        self._start_player = start_player  # brings spotifyd back if it died mid-session
        # Spotify doesn't stop Riff when Appy's player starts (seen live), so Appy does
        self._pause_others = pause_others
        # What "did the song change?" is judged on: Appy's own player, not whichever
        # player was active before (Riff's track differs from his stale one, too)
        self._own = own_player
        self.spotify = spotify
        self._matcher = matcher
        self._playlists = playlists
        self._auto_dj = auto_dj
        self._sleep = sleep
        self._clock = clock  # how long a Web API read took, for the start check's bound
        self.asked = 0  # plays asked for: a song carried over from the other Appy gives way (song_carry.py)
        self.on_resume: Callable[[], dict | None] = lambda: None
        self._memory = None  # for music_dislike (set_taste)
        self._pickers: list = []
        self._refresh_note: Callable[[], None] = lambda: None
        self._volume_hook: Callable[[float], bool] | None = None
        self._volume_source: Callable[[], float | None] | None = None
        self._shown: deque[tuple] = deque(maxlen=8)  # (player, title, when it was first seen on)
        self._seen: deque[tuple] = deque(maxlen=8)  # (player, title, artist), newest last
        self._queued: deque[str] = deque(maxlen=QUEUED_KEPT)  # titles Appy queued, newest last
        self._rng = random.Random()

    def set_volume_hook(self, fn: Callable[[float], bool],
                        current: Callable[[], float | None] | None = None) -> None:
        """`fn(level)` gets every volume change first and returns True if it handled it;
        `current()` is the real volume to step from, or None to read Riff's (the ducker,
        while the music is turned down for speech: Riff's own volume is the ducked one)."""
        self._volume_hook = fn
        self._volume_source = current

    def set_taste(self, memory, pickers, refresh: Callable[[], None] = lambda: None) -> None:
        """What music_dislike needs: the memory client (None: memory is off), every picker
        that must stop choosing a disliked song, and `refresh()`, which re-reads the music
        note (called off the turn's thread)."""
        self._memory, self._pickers, self._refresh_note = memory, list(pickers), refresh

    def names_artist(self, words: str) -> bool:
        """Whether `words` are (nearly exactly) one of Tudor's artists; for tools.forced_call,
        so "play something Nirvana" isn't taken for a vibe."""
        match = self._library_match(words, "artist")
        return bool(match) and match[1] >= LIBRARY_SURE

    def names_playlist(self, words: str) -> bool:
        """Whether `words` are (about) one of Tudor's playlists; for tools.forced_call, so
        "add this to my notes" isn't forced into a playlist edit."""
        return self._playlists is not None and self._playlists.names_playlist(words)

    def riff_state(self) -> str:
        """"closed", "paused" (open, not playing) or "playing"; for tools.forced_call."""
        if not self.riff.is_running():
            return "closed"
        return "playing" if self.riff.is_playing() else "paused"

    def hub_now(self) -> dict | None:
        """The Lab Hub's NOW PLAYING card: {title, artist, playing, player} from the active
        player's MPRIS, or None when nothing's loaded. Never the Web API: the hub reads it every
        few seconds, and MPRIS is local."""
        try:
            player = self._player()
            state = str(player.status()).lower()
            now = player.now_playing()
        except RiffError:
            return None
        if not now or state == "stopped":
            return None
        return {"title": now.get("title") or "", "artist": now.get("artist") or "",
                "playing": state == "playing",
                "player": "Appy's player" if player is self._own else "Riff"}

    def repeating_song(self) -> bool:
        try:
            return self.riff.loop() == "Track"
        except RiffError:
            return False

    def _repeat(self) -> str:
        try:
            return REPEAT_WORDS.get(self.riff.loop(), "off")
        except RiffError:  # a player without LoopStatus still reports its track
            return "off"

    # play_music

    def play_music(self, query: str = "", kind: str = "track", queue: bool = False) -> str:
        self.asked += 1
        query, kind = str(query or "").strip(), str(kind or "track").strip().lower()
        if kind not in PLAY_KINDS:
            return _error(f"Unknown kind {kind}; use one of {', '.join(PLAY_KINDS)}.")
        if kind not in NO_QUERY_KINDS and not query:
            return _error("What should I play?")
        if queue and kind not in QUEUE_KINDS:
            return _error("I can only queue songs: a song, or one of an artist's.")
        if self.spotify is None:
            return _error(NOT_LOGGED_IN)
        if not self._player_running() and not self._start_player():
            return _error("My music player isn't set up.")
        try:
            device = self._player_device()
            if device is None:
                return _error("My music player isn't running.")
            if kind == "liked":
                return self._play_liked(device)
            if kind == "same_album":
                return self._play_same_album(device)
            if kind == "vibe" and not queue and (album := self._saved_album(query, asked=False, with_artist=True)):
                return self._play_found("album", album, device)
            if kind == "vibe":
                return self._queue_vibe(query, device) if queue else self._play_vibe(query, device)
            target = self._find(query, kind)
            if kind == "track" and not queue and not self._is_what_he_said(query, target) \
                    and (album := self._saved_album(query, asked=False)):  # "iron man 2 by ac/dc", sent as a song
                kind, target = "album", album
            if target is None:
                return _error(f"I couldn't find {query} on Spotify.")
            return self._play_found(kind, target, device, queue)
        except (SpotifyError, SpotifyAuthError, RiffError) as e:
            return _error(str(e))

    def play_on(self, song: dict, position_s: float, wanted: Callable[[], bool] = lambda: True) -> bool:
        """Go on with `song` ({uri, context, title, artist, radio}) from the other Appy, `position_s`
        into it: Appy Radio with the auto-DJ after it, or the album or playlist it was playing from.
        False when it can't, or isn't `wanted` any more once the player is there."""
        if self.spotify is None or (not self._player_running() and not self._start_player()):
            return False
        device = self._player_device()
        if device is None or not wanted():
            return False
        track = Track(uri=song["uri"], title=song["title"], artists=(song["artist"],) if song["artist"] else (),
                      album="", album_uri="", liked=False, playlists=())
        ms = int(position_s * 1000)
        self._repeat_off()
        if song["context"] and not song["radio"]:
            try:
                self.spotify.play(device, context_uri=song["context"], offset_uri=song["uri"], position_ms=ms)
                return True
            except SpotifyError as e:  # an artist's or a made-up mix can't start at a song
                print(f"[music] can't go on in {song['context']} ({e})", flush=True)
        if self._auto_dj is not None:
            try:
                if self._auto_dj.start(track, set(), device, position_ms=ms) is not None:
                    return True
            except Exception as e:  # the taste isn't ready, or the radio failed: the song on its own
                print(f"[music] Appy Radio can't go on ({type(e).__name__}: {e})", flush=True)
        if song["context"] and song["radio"]:
            self.spotify.play(device, context_uri=song["context"], offset_uri=song["uri"], position_ms=ms)
        else:
            self.spotify.play(device, uris=[song["uri"]], position_ms=ms)
        return True

    def _play_found(self, kind: str, target, device: str, queue: bool = False) -> str:
        """Play (or queue) a _find result of `kind`."""
        label, uri, hit, name = target
        # what the card shows under the song: the playlist or album it's from
        context = name if kind in ("playlist", "album") else None
        if queue and kind == "artist":
            return self._queue_artist_song(name, device)
        if queue:
            self.spotify.queue(uri, device)
            self._queued.append((hit or {}).get("name") or label)
            result = {"playing": label, "queued": True}
            if not self.riff.is_playing():
                result["note"] = "Nothing's playing right now: it comes on once the music does."
            return json.dumps(result)
        before = self._now()
        self._repeat_off()
        if kind == "artist" and (first := self._artist_radio(name, device)) is not None:
            self._pause_others()
            return json.dumps(self._radio_result(first.label, first, self._radio_plays(first, device)))
        if kind == "track" and (first := self._on_radio(uri, hit, device)) is not None:
            self._pause_others()  # the auto-DJ carries on after it
            return json.dumps(self._radio_result(label, first, self._radio_plays(first, device)))
        web_before = self._web_before()
        if kind == "track" and hit.get("album_uri"):
            self.spotify.play(device, context_uri=hit["album_uri"], offset_uri=uri)
        elif kind == "track":
            self.spotify.play(device, uris=[uri])
        else:
            self.spotify.play(device, context_uri=uri)
            self._auto_dj_off(f"Tudor asked for the {kind} {name}")
        self._pause_others()
        return self._started(label, before, hit, context, artist=name if kind == "artist" else None,
                             web_before=web_before, context_uri=None if hit else uri)

    def _artist_songs(self, name: str) -> list[dict]:
        """Track hits by `name` for an artist play: up to ARTIST_SONGS of their most popular
        ones that aren't playing now, seen lately or queued by Appy (else just their top
        one); [] when the search finds none of theirs."""
        theirs, fresh = self._their_songs(name)
        return fresh[:ARTIST_SONGS] or theirs[:1]

    def _their_songs(self, name: str) -> tuple[list[dict], list[dict]]:
        """(`name`'s songs Spotify's track search finds, the ones of them not playing now,
        seen lately or queued by Appy), most popular first. Searched as `artist:"<name>"`
        and as the bare name: live (11 Dec) `artist:"Prince"` answered 5 hits, one of his
        and four of Prince Royce's and others', and the bare "Prince" three more of his."""
        theirs: list[dict] = []
        for query in (f'artist:"{name}"', name):
            for h in self.spotify.search(query, "track", limit=10):
                artists = {normalize(a) for a in (h.get("artists") or [h.get("artist") or ""])}
                if normalize(name) in artists and \
                        not any(_same_title(h["name"], t["name"]) for t in theirs):
                    theirs.append(h)
        lately = [title for _, title, _ in self._seen] + list(self._queued)
        if theirs and (now := self._song_now()) and now.get("title"):
            lately.append(now["title"])
        fresh = [h for h in theirs if not any(_same_title(h["name"], t) for t in lately)]
        return theirs, fresh

    def _queue_artist_song(self, name: str, device: str) -> str:
        """Queue one of `name`'s songs not playing, seen lately or queued already."""
        theirs, fresh = self._their_songs(name)
        if not fresh:
            return _error(f"I've lined up every song of {name}'s I could find." if theirs
                          else f"I couldn't find a song of {name}'s on Spotify.")
        hit = fresh[0]
        self.spotify.queue(hit["uri"], device)
        self._queued.append(hit["name"])
        return json.dumps({"playing": f"{hit['name']} by {name}", "queued": True})

    def _queue_vibe(self, query: str, device: str) -> str:
        """A vibe can't be queued, but its words can name an artist (one of their songs is
        queued) or one of his songs (queued as is)."""
        words = query
        if self._auto_dj is not None and self._auto_dj.keyword_vibes(query):
            words = " ".join(self._auto_dj.other_words(query))
        named = self._named_in_vibe(words, min_words=1) if words else None
        if named is None:
            return _error("I can only queue songs: a song, or one of an artist's.")
        kind, target = named
        return self._play_found(kind, target, device, queue=True)

    def _artist_radio(self, name: str, device: str) -> Track | None:
        """An artist play inside Appy Radio: their songs not played lately first, then
        the auto-DJ in their vibe. An artist's own context always starts at their top
        song (seen live: Footloose every time, so "a different one from Kenny" played it
        again) and can't be started anywhere else. Returns the Track it starts with; None
        (nothing played: the artist's context plays) without the auto-DJ, while taste isn't
        ready, when none of their songs is found, or when the radio fails."""
        if self._auto_dj is None or not self._auto_dj.ready:
            return None
        songs = [_track(h) for h in self._artist_songs(name)]
        if not songs:
            return None
        try:
            return self._auto_dj.start(songs[0], set(), device, then=songs[1:])
        except Exception as e:  # the artist's context still plays
            print(f"[music] Appy Radio for {name} failed ({type(e).__name__}: {e}); playing the artist",
                  flush=True)
            return None

    def _on_radio(self, uri: str, hit: dict, device: str) -> Track | None:
        """Start the song inside Appy Radio with the auto-DJ after it: the Track it
        starts with. None (nothing played) when that can't be done: no auto-DJ, the library
        or its tags aren't ready, nothing to pick, or the radio failed; then the song plays
        the old way."""
        if self._auto_dj is None:
            return None
        try:
            return self._auto_dj.start(_track({**hit, "uri": uri}), set(), device)
        except TasteNotReady:
            print("[music] taste not ready yet: playing the song on its own", flush=True)
        except Exception as e:  # never lose the song itself over the radio
            print(f"[music] Appy Radio failed ({type(e).__name__}: {e}); playing the song on its own",
                  flush=True)
        return None

    @staticmethod
    def _radio_result(label: str, first, started: bool = True) -> dict:
        """The play_music result for Appy Radio: the song it starts with is known, so it's
        named as is (Appy's player can still show the old song for seconds; seen live: a
        vibe play's card showed the song before it). Unless Spotify showed another song
        playing even after a second try (`started` False): then it's an error, with no
        `playing` at all (QA: Gemma read `playing` with a "didn't confirm" note beside it
        as a play that worked, 10/10; an `error` it reported honestly, 10/10)."""
        if not started:
            return {"error": f"Spotify hasn't confirmed {first.label} started: my player "
                             "showed another song instead."}
        return {"playing": label, "queued": False, "title": first.title, "artist": first.artist}

    def _radio_plays(self, first, device: str) -> bool:
        return self._radio_started(first, device) and self._own_plays()

    def _own_plays(self) -> bool:
        """After a play: a song that's loaded but paused is started (seen live after a skip, 22 Dec
        2026). False only when Appy's player says it still isn't playing."""
        try:
            if self._own is None or not self._own.is_running() or self._own.now_playing() is None:
                return True  # nothing here can say
            return self._plays(self._own)
        except RiffError:
            return True

    def _plays(self, player) -> bool:
        """`player` playing, told to if it isn't, within PLAY_WAIT_S (it says so a moment later)."""
        if player.is_playing():
            return True
        player.play()
        waited = 0.0
        while not player.is_playing():
            if waited >= PLAY_WAIT_S:
                return False
            self._sleep(0.25)
            waited += 0.25
        return True

    def _radio_started(self, first, device: str) -> bool:
        """Whether Appy Radio's start took: `first` shows on Appy's player within a few
        seconds (_shows), else the play is sent once more and looked for again. Seen
        live: spotifyd resolved the first song against Appy Radio as it was before its
        songs were replaced ("Failed to resolve index") and played the old first song on,
        while the result named the new one; the same play a little later worked. True
        too when nothing can tell (see _shows)."""
        for attempt in range(2):
            if self._shows(first) is not False:
                return True
            if attempt == 0:
                print(f"[music] {first.label} didn't start: sending the play again", flush=True)
                try:
                    self._auto_dj.replay(device, timeout=REPLAY_TIMEOUT_S)
                except (SpotifyError, SpotifyAuthError) as e:
                    print(f"[music] couldn't send the play again: {e}", flush=True)
                    return False
        return False

    def _shows(self, first) -> bool | None:
        """True once `first` shows playing on Appy's player (looked for over CONFIRM_S),
        on the Web API and on spotifyd's MPRIS, each one that can say. Both count: seen
        live, the Web API named the radio's new first song (spotifyd's Connect state had
        moved to it) while spotifyd's audio player still played the song before, which
        only its MPRIS showed. False if either showed something else all along; None if
        neither could say: the Web API couldn't be asked, is rate-limited (not asked
        again then, also while the auto-DJ waits one out) or reported nothing, and MPRIS
        has no song id."""
        web_out, other, waited = False, False, 0.0
        while True:
            started = self._clock()
            web = None
            if not web_out:
                web, web_out = self._web_shows(first)
            own = self._own_shows(first)
            waited += max(0.0, self._clock() - started)
            if web is not False and own is not False and (web or own):
                return True
            other = other or web is False or own is False
            if web_out and own is None:  # nothing left that can say
                return None
            if waited >= CONFIRM_S:
                return False if other else None
            self._sleep(CONFIRM_STEP_S)
            waited += CONFIRM_STEP_S

    def _web_shows(self, first) -> tuple[bool | None, bool]:
        """(Whether the Web API shows `first` playing on Appy's player, None if it
        reported nothing; whether it can't be asked again this time: rate-limited, or the
        call failed)."""
        if rate_limited(self.spotify, "player") is not None or self._auto_dj.player_held():
            return None, True
        try:
            now = self.spotify.currently_playing(timeout=WEB_NOW_TIMEOUT_S, retry=False)
        except Exception as e:  # never lose the play over the check
            print(f"[music] couldn't check the song started ({type(e).__name__}: {e})", flush=True)
            return None, True
        if not now:
            return None, False
        on_appy = str(now.get("device") or "").strip().lower() in ("", self._device_name)
        return on_appy and (now.get("uri") == first.uri or
                            _same_title(now.get("title") or "", first.title)), False

    def _own_shows(self, first) -> bool | None:
        """Whether spotifyd's MPRIS has `first` loaded (by its id, or by title: a relinked
        song has another id); None without Appy's player or a song id there."""
        track_uri = getattr(self._own, "track_uri", None)
        if track_uri is None:
            return None
        try:
            uri = track_uri()
        except RiffError:
            return None
        if not uri:
            return None
        if uri == first.uri:
            return True
        now = self._now()
        return bool(now and _same_title(now.get("title") or "", first.title))

    def _play_vibe(self, query: str, device: str) -> str:
        """"Something chill": 3 picks from Tudor's music start Appy Radio. Words that
        aren't vibe words but one of his artists or songs (the model sends a misheard name
        as a vibe: "play some plenty" is Plini) play that instead."""
        if self._auto_dj is None:
            return _error("I can't pick music by vibe yet.")
        if self._auto_dj.keyword_vibes(query):
            # Vibe words beside a name ("funky prince jams", live 11 Dec): the name plays.
            # One word is enough here: Spotify's top artist for a lone mood or genre word was
            # never exactly that word (11 Dec: rainy, summer, night, jazz, funk, acoustic...)
            rest = " ".join(self._auto_dj.other_words(query))
            if rest and (named := self._named_in_vibe(rest, min_words=1)):
                kind, target = named
                print(f'[music] vibe "{query}" names {target[0]}: playing that', flush=True)
                return self._played_instead(self._play_found(kind, target, device),
                                            f"{target[0]} is named in \"{query}\", so I played that.")
        else:
            if named := self._library_named(query):
                kind, target = named
                print(f'[music] vibe "{query}" is {target[0]} from the library: playing that', flush=True)
                return self._played_instead(self._play_found(kind, target, device),
                                            f"{query} isn't a vibe: it's {target[0]}, from your music, "
                                            "so I played that.")
            if target := self._spotify_artist_named(query):
                print(f'[music] vibe "{query}" is the artist {target[0]}: playing that', flush=True)
                return self._played_instead(self._play_found("artist", target, device),
                                            f"{query} isn't a vibe: it's the artist {target[0]}, "
                                            "so I played them.")
        if not self._auto_dj.ready:  # at once: no model call for the words, no repeat change
            return _error(NOT_READY)
        self._repeat_off()
        try:
            vibes = self._auto_dj.vibes_for(query)
            first = self._auto_dj.start(None, vibes, device)
        except TasteNotReady as e:
            return _error(str(e))
        except (SpotifyError, SpotifyAuthError):
            raise
        except Exception as e:  # never a traceback for the model to read out
            print(f"[music] vibe play failed: {type(e).__name__}: {e}", flush=True)
            return _error("Something went wrong picking that music.")
        if first is None:
            return _error("I couldn't find anything like that in your music.")
        self._pause_others()
        result = self._radio_result(first.label, first, self._radio_started(first, device))
        if "error" not in result:
            result["vibe"] = ", ".join(sorted(vibes))
        return json.dumps(result)

    @staticmethod
    def _played_instead(raw: str, note: str) -> str:
        """A play of what a vibe's words named, with `note` saying so; a failed one is
        passed on as is, never with a note that says it played."""
        result = json.loads(raw)
        if "error" in result:
            return raw
        result["note"] = note
        return json.dumps(result)

    def _auto_dj_off(self, reason: str) -> None:
        if self._auto_dj is not None:
            self._auto_dj.stop(reason)

    def _player_device(self) -> str | None:
        for attempt in range(DEVICE_POLLS):
            if attempt:
                self._sleep(1.0)
            for d in self.spotify.devices():
                if d["name"].strip().lower() == self._device_name and d.get("id"):
                    return d["id"]
        return None

    def _find(self, query: str, kind: str) -> tuple[str, str, dict | None, str] | None:
        """(what to call it, its URI, the track hit for a track, its bare name) or None."""
        if kind == "playlist":
            mine = self.spotify.my_playlists()
            q = query.lower()
            match = next((p for p in mine if p["name"].lower() == q), None) or \
                next((p for p in mine if q in p["name"].lower()), None)
            if match:
                return match["name"], match["uri"], None, match["name"]
        if kind == "album" and (saved := self._saved_album(query)):
            return saved
        mine = self._library_match(query, kind)
        if mine and mine[1] >= LIBRARY_SURE:
            if found := self._from_library(kind, mine[0]):
                return found
        hits = self.spotify.search(query, kind)
        asked_for = bool(hits) and self._hit_score(query, hits[0]) >= SPOTIFY_SURE
        if mine and mine[1] >= LIBRARY_MISHEARD and not asked_for and can_be_misheard(query):
            if found := self._from_library(kind, mine[0]):
                print(f'[music] heard "{query}": playing {found[0]} from the library '
                      f'({mine[1]:.0f})', flush=True)
                return found
        hit = hits[0] if hits else None
        if kind == "track" and not asked_for:
            hit = self._sure_hit(query, hits) or self._track_searched_again(query) or hit
        if kind == "track" and hit:
            hit = self._as_recorded(query, hit, hits)
        return self._from_hit(hit, kind) if hit else None

    def _saved_album(self, query: str, asked: bool = True, with_artist: bool = False) -> tuple | None:
        """His saved album of (nearly) exactly this name, as a _find result: his own come before
        Spotify's (21 Dec 2026: "Iron Man 2" played Iron Man 3, then a song by a band called Iron
        Man). `asked` False: he didn't say album, so an artist's name alone isn't their album of
        that name. `with_artist`: only if both were named, not a title mood words could make."""
        try:
            albums = self.spotify.my_albums()
        except (SpotifyError, SpotifyAuthError) as e:
            print(f"[music] no saved albums ({e})", flush=True)
            return None
        said = " ".join(_ALBUM_WORDS.sub(" ", query).split()) or query

        def score(a: dict) -> float:
            if not asked and normalize(said) == normalize(a["artist"]):
                return 0.0
            if with_artist and not set(normalize(a["artist"]).split()) <= set(normalize(said).split()):
                return 0.0
            return max(self._hit_score(query, a), self._hit_score(said, a))
        best = max(albums, key=score, default=None)
        return self._from_hit(best, "album") if best and score(best) >= LIBRARY_SURE else None

    def _is_what_he_said(self, query: str, target: tuple | None) -> bool:
        return bool(target and target[2]) and self._hit_score(query, target[2]) >= SPOTIFY_SURE

    @staticmethod
    def _as_recorded(query: str, hit: dict, hits: list[dict]) -> dict:
        """The song as it was recorded rather than live or remixed, if the search found that too
        and he didn't ask for the other one."""
        def other(name: str) -> bool:
            return bool(_VERSIONS.search(name)) and not _VERSIONS.search(normalize(name))
        if _VERSIONS.search(query) or not other(hit["name"]):
            return hit
        return next((h for h in hits if not other(h["name"]) and normalize(h["name"]) == normalize(hit["name"])
                     and normalize(h.get("artist") or "") == normalize(hit.get("artist") or "")), hit)

    def _sure_hit(self, query: str, hits: list[dict]) -> dict | None:
        """The first hit that is what was asked for (SPOTIFY_SURE), not always the top one:
        seen live, "Hero by Skillet" had Rise by Skillet on top and Hero by Skillet next."""
        return next((h for h in hits if self._hit_score(query, h) >= SPOTIFY_SURE), None)

    def _track_searched_again(self, query: str) -> dict | None:
        """A song no hit was sure of, looked for once more: without the "by" of "<song> by
        <artist>" (Spotify's search reads it as a word to find), then with the artist
        playing now (seen live: "play some more prince. i vote kiss" came as "Kiss", and
        Prince's Kiss isn't in Spotify's top 10 for it; Kissing a Fool by Michael Buble
        played). Only a hit sure for the song and, for the second, by that artist."""
        title, by, artist = query.rpartition(" by ")
        if by and title.strip() and artist.strip():
            again = f"{title.strip()} {artist.strip()}"
            if hit := self._sure_hit(query, self.spotify.search(again, "track")):
                return hit
            return None
        now = self._song_now()
        artist = (now or {}).get("artist") or ""
        if not artist or normalize(artist) in normalize(query):
            return None
        hits = self.spotify.search(f"{query} {artist}", "track")
        return next((h for h in hits if normalize(h.get("artist") or "") == normalize(artist)
                     and self._hit_score(query, h) >= SPOTIFY_SURE), None)

    def _named_in_vibe(self, words: str, min_words: int = 2) -> tuple[str, tuple] | None:
        """(kind, _find result) when a vibe's words name one of his artists or songs
        (_library_named) or exactly an artist on Spotify (_spotify_artist_named); else None."""
        if named := self._library_named(words):
            return named
        if target := self._spotify_artist_named(words, min_words):
            return "artist", target
        return None

    def _library_named(self, query: str) -> tuple[str, tuple] | None:
        """(kind, _find result) when a vibe's words, without the vibe filler ("something",
        "music", ...), are one of Tudor's artists: near exactly, or misheard (as _find's
        rules, and close in letters too, VIBE_NAME_LETTERS) with no sure Spotify hit for
        them. A song only by its (nearly) exact title: mood words sound like titles
        ("something rainy" ~ Something Right, "morning" ~ Mononokay). Else None: a vibe."""
        if not (words := self._name_words(query)):
            return None
        artist = self._library_match(words, "artist")
        if artist and artist[1] >= LIBRARY_SURE:
            if target := self._from_library("artist", artist[0]):
                return "artist", target
        track = self._library_match(words, "track")
        if track and track[1] >= LIBRARY_SURE:
            if target := self._from_library("track", track[0]):
                return "track", target
        if artist and LIBRARY_MISHEARD <= artist[1] < LIBRARY_SURE and can_be_misheard(words) \
                and text_score(words, artist[0]) >= VIBE_NAME_LETTERS:
            hits = self.spotify.search(words, "artist")
            if not (hits and self._hit_score(words, hits[0]) >= SPOTIFY_SURE):
                if target := self._from_library("artist", artist[0]):
                    return "artist", target
        return None

    @staticmethod
    def _name_words(query: str) -> str:
        """A vibe's words without the vibe filler: what may be a name."""
        return " ".join(w for w in query.split() if w.lower().strip(".,!?'\"") not in VIBE_FILLER)

    def _spotify_artist_named(self, query: str, min_words: int = 2) -> tuple[str, str, None, str] | None:
        """An artist _find result when a vibe's words, without the filler, are exactly an
        artist's name on Spotify (seen live: "play some more kenny hits" came as the vibe
        "Kenny Loggins hits", who isn't in Tudor's library, and Frank Sinatra played).
        Only for `min_words` words or more (by default two: a mood word alone can be some
        artist's name, "Funky"); and only Spotify's top hit, a popular one
        (NAMED_ARTIST_POPULARITY). None also when the search fails: the vibe plays then."""
        words = self._name_words(query)
        if not words or len(words.split()) < min_words:
            return None
        try:
            hits = self.spotify.search(words, "artist")
        except Exception as e:  # never lose the vibe over this lookup
            print(f"[music] couldn't look for an artist named {words!r} ({type(e).__name__}: {e})",
                  flush=True)
            return None
        hit = hits[0] if hits else None
        if hit is None or normalize(hit["name"]) != normalize(words) or \
                hit.get("popularity", NAMED_ARTIST_POPULARITY) < NAMED_ARTIST_POPULARITY:
            return None
        return self._from_hit(hit, "artist")

    def _library_match(self, query: str, kind: str):
        """The library's closest (track or artist, score), or None: no library, not
        indexed yet, a kind it doesn't cover, or it failed (then it's Spotify only)."""
        if self._matcher is None:
            return None
        try:
            return self._matcher.best(query, kind)
        except Exception as e:  # never lose the plain search over the library
            print(f"[music] library match failed: {type(e).__name__}: {e}", flush=True)
            return None

    @staticmethod
    def _hit_score(query: str, hit: dict) -> float:
        """How well a Spotify hit's words match the query (its title alone or with its
        artist, so "hello" and "hello by adele" both match Hello by Adele)."""
        return text_score(query, hit["name"], [hit["artist"]] if hit.get("artist") else [])

    @staticmethod
    def _from_hit(hit: dict, kind: str) -> tuple[str, str, dict | None, str]:
        if kind in ("track", "album") and hit.get("artist"):
            label = f"{hit['name']} by {hit['artist']}"
        else:
            label = hit["name"]
        return label, hit["uri"], hit if kind == "track" else None, hit["name"]

    def _from_library(self, kind: str, match) -> tuple[str, str, dict | None, str] | None:
        """A library match as a _find result: the Track itself, or that artist on
        Spotify. None if Spotify has no artist by exactly that name (its top hit for the
        name may be someone else: "Plínio Profeta" for Plini)."""
        if kind == "track":
            hit = {"name": match.title, "uri": match.uri, "artist": match.artist,
                   "album_uri": match.album_uri}
        else:
            hits = self.spotify.search(match, "artist")
            hit = next((h for h in hits if normalize(h["name"]) == normalize(match)), None)
            if hit is None:
                return None
        return self._from_hit(hit, kind)

    def _play_same_album(self, device: str) -> str:
        """Another song (at random) from the album of the song playing now, in that album."""
        # the album comes from Spotify, which covers every device (and lags): it must be
        # showing the song the active player plays, else it's some other device's
        try:
            heard = self._player().now_playing()
        except RiffError:
            heard = None
        now = self.spotify.currently_playing(timeout=WEB_NOW_TIMEOUT_S, retry=False)
        if not now or not now.get("album_uri"):
            return _error("Nothing from an album is playing right now.")
        if heard and heard.get("title") and not _same_title(heard["title"], now.get("title") or ""):
            return _error("I can't tell which album that song is from right now.")
        playing = normalize(now.get("title") or "")
        others = [t for t in self.spotify.album_tracks(now["album_uri"])
                  if t["uri"] != now.get("uri") and normalize(t["title"]) != playing]
        if not others:
            return _error(f"{now.get('album') or 'That album'} has no other songs.")
        pick = self._rng.choice(others)
        artist = pick["artists"][0] if pick["artists"] else ""
        before = self._now()
        self._repeat_off()
        self.spotify.play(device, context_uri=now["album_uri"], offset_uri=pick["uri"])
        self._auto_dj_off("Tudor asked for another song from the album")
        self._pause_others()
        label = f"{pick['title']} by {artist}" if artist else pick["title"]
        return self._started(label, before, {"name": pick["title"], "artist": artist},
                             now.get("album") or None, web_before=now)

    def _play_liked(self, device: str) -> str:
        before, web_before = self._now(), self._web_before()
        self._repeat_off()
        try:
            self.spotify.play(device, context_uri=f"spotify:user:{self.spotify.user_id()}:collection")
        except SpotifyError:
            uris = self.spotify.liked_tracks(LIKED_FALLBACK)
            if not uris:
                return _error("You don't have any liked songs yet.")
            self.spotify.play(device, uris=uris)
            self.spotify.shuffle(True, device)
        self._auto_dj_off("Tudor asked for his liked songs")
        self._pause_others()
        return self._started("your liked songs", before, None, "Liked Songs", context_uri=LIKED_CONTEXT)

    def _repeat_off(self) -> None:
        """A new song shouldn't inherit the last one's repeat. Best effort."""
        try:
            (self._own or self.riff).set_loop("None")
        except RiffError:
            pass

    def _web_before(self) -> dict | None:
        """Before a play: the Web API's song on Appy's own player (None: no own player, or
        it can't say), so `_started` never takes it, lagging, for the new one."""
        return self._web_now() if self._own is not None and self.spotify is not None else None

    def _now(self) -> dict | None:
        try:
            return (self._own or self.riff).now_playing()
        except RiffError:
            return None

    def _started(self, label: str, before: dict | None, hit: dict | None,
                 context: str | None = None, artist: str | None = None,
                 web_before: dict | None = None, context_uri: str | None = None) -> str:
        """The play_music result, naming the track the player actually started. A track
        that never changed from `before` is the old one still showing: left out, never
        reported as the new one (seen live: a playlist reported the previous song); for a
        single song (`hit`), neither is one with another title: then it's the hit itself;
        for an `artist`, neither is a song by someone else."""
        now = None
        waited = 0.0
        while waited < NOW_PLAYING_WAIT_S:
            now = self._now()
            if now and now != before:
                break
            self._sleep(0.25)
            waited += 0.25
        # On Appy's own player the Web API has the song once it's there; its MPRIS can
        # still show an older one (seen live after spotifyd reconnected: Marvin Gaye
        # reported for a Masayoshi Takanaka play that did start). It lags too, so only a
        # song it shows playing that's neither MPRIS's nor its own from before the play
        if self._own is not None and (web := self._web_now(with_state=True)) and \
                web.pop("state") == "playing" and \
                not any(old and _same_title(web["title"], old.get("title") or "")
                        for old in (before, web_before)):
            now = web
        changed = bool(now) and now != before
        if changed and hit and normalize(now.get("title") or "") != normalize(hit["name"]):
            changed = False  # another old song still showing, not the one asked for
        if changed and artist and normalize(now.get("artist") or "") != normalize(artist):
            changed = False  # someone else's song: an old one still showing
        if not changed and self._still_the_old(before, hit, context_uri):
            return _error(f"Spotify took it, but my player is still on {before['title']}: it didn't start.")
        if not self._own_plays():
            return _error("It's loaded, but my player isn't playing it.")
        if not changed:
            now = {"title": hit["name"], "artist": hit.get("artist", "")} if hit else None
        result = {"playing": label, "queued": False}
        if now:
            result.update(title=now["title"], artist=now.get("artist", ""))
        if context:
            result["context"] = context
        return json.dumps(result)

    def _still_the_old(self, before: dict | None, hit: dict | None, context_uri: str | None) -> bool:
        """Whether a play never took: Appy's player and the Web API both still on the song from
        before it. False when either can't say, for the very song asked for, and for a playlist or
        album (`context_uri`) the Web API says is on: it may start with that song."""
        if self._own is None or self.spotify is None or not before or not before.get("title") or \
                (hit and _same_title(hit["name"], before["title"])):
            return False
        try:
            web = self.spotify.currently_playing(timeout=WEB_NOW_TIMEOUT_S, retry=False)
        except Exception:
            return False
        if not web or str(web.get("device") or "").strip().lower() != self._device_name or \
                (context_uri and str(web.get("context_uri") or context_uri).endswith(context_uri)):
            return False
        return _same_title(web.get("title") or "", before["title"]) and self._now() == before

    # music_playlist

    def new_turn(self) -> None:
        """Tudor sent a message (voice or typed): a yes to a remove question only counts in a
        later turn than the question, never in the turn that asked it."""
        if self._playlists is not None:
            self._playlists.new_turn()

    def clear_pending(self) -> None:
        """Another tool ran: an unanswered "Remove X from Y?" is no longer what a yes means."""
        if self._playlists is not None:
            self._playlists.clear_pending()

    def music_playlist(self, action: str = "", name: str = "", vibe: str = "",
                       size=25, confirm=False) -> str:
        action = str(action or "").strip().lower()
        if action not in PLAYLIST_ACTIONS:
            return _error(f"Unknown action {action}; use one of {', '.join(PLAYLIST_ACTIONS)}.")
        if self.spotify is None:
            return _error(NOT_LOGGED_IN)
        if self._playlists is None:
            return _error("Playlists aren't set up yet.")
        yes = confirm is True or str(confirm).strip().lower() in ("true", "yes", "1")
        try:
            return json.dumps(self._playlists.run(action, name=name, vibe=vibe, size=size, confirm=yes))
        except (PlaylistError, SpotifyError, SpotifyAuthError, TasteNotReady) as e:
            return _error(str(e))
        except Exception as e:  # never a traceback for the model to read out
            print(f"[music] music_playlist {action} failed: {type(e).__name__}: {e}", flush=True)
            return _error("Something went wrong with that playlist.")

    # music_control

    def music_control(self, action: str = "", value: float | None = None) -> str:
        action = str(action or "").strip().lower()
        if action not in CONTROL_ACTIONS:
            return _error(f"Unknown action {action}; use one of {', '.join(CONTROL_ACTIONS)}.")
        try:
            if action == "now_playing":
                return self._now_playing()
            if action == "restart":
                return self._restart()
            if action == "pause":
                self.riff.pause()
            elif action == "resume":
                if not self.riff.is_running() and (song := self.on_resume()):
                    return json.dumps({"ok": True, "state": "playing", "title": song["title"], "artist": song["artist"]})
                if not self._plays(self._player()):
                    return _error("The player didn't start: nothing's playing. Name something to play.")
            elif action in ("next", "previous"):
                return self._skip(action)
            elif action in ("volume_up", "volume_down"):
                step = VOLUME_STEP if action == "volume_up" else -VOLUME_STEP
                base = self._volume_source() if self._volume_source else None
                self._set_volume((self.riff.volume() if base is None else base) + step)
            elif action == "set_volume":
                if value is None:
                    return _error("set_volume needs a value from 0 to 100.")
                self._set_volume(float(value) / 100.0)
            elif action in ("shuffle_on", "shuffle_off"):
                self.riff.shuffle(action == "shuffle_on")
            elif action in LOOP_MODES:
                self.riff.set_loop(LOOP_MODES[action])
            # The player reports a pause/resume a moment later; say what was just done
            state = {"pause": "paused", "resume": "playing"}.get(action) or self.riff.status().lower()
            result = {"ok": True, "state": state}
            if action in LOOP_MODES:
                result["repeat"] = REPEAT_WORDS[LOOP_MODES[action]]
                # the song it's about, so the card (and its loop mark) shows
                if state != "stopped" and (song := self._song_now()):
                    result.update(title=song["title"], artist=song.get("artist", ""))
            return json.dumps(result)
        except RiffNotRunning as e:
            if self._own is not None and self._player_running():  # up, with no song yet (just switched)
                return _error("Nothing's loaded on my player yet. Name a song, an artist or a mood, or "
                              "say your liked songs.")
            return _error(str(e))
        except (RiffError, ValueError, TypeError) as e:
            return _error(str(e) if isinstance(e, RiffError) else f"Bad value for {action}.")

    def music_dislike(self, target: str = "song") -> str:
        """Tudor doesn't like what's playing: save it to his music note, stop the pickers
        choosing it, skip it. Only a saved dislike changes anything else."""
        target = str(target or "song").strip().lower()
        if target not in ("song", "artist"):
            return _error("target is song or artist.")
        try:
            now = self._settled_song()
        except UnsureSong as e:
            return _error(f"The song just changed, and I can't tell yet if {e} is on. I saved and skipped "
                          "nothing: he can say it again in a few seconds.")
        title = str((now or {}).get("title") or "").strip()
        artist = str((now or {}).get("artist") or "").strip()
        if not title or (target == "artist" and not artist):
            return _error("Nothing's playing.")
        # a song with no known artist can't be told apart from another by its title alone
        if target == "song" and not artist:
            return _error("Nothing's playing.")
        failed = _error("I couldn't save that, so I'll leave the song on.")
        if self._memory is None:
            return failed
        line = dislike_line(title if target == "song" else None, artist).removeprefix("- ")
        try:
            saved = json.loads(self._memory.remember(line, slug="music"))
        except Exception:
            return failed
        if not isinstance(saved, dict) or "error" in saved or "line" not in saved:
            return failed
        for picker in self._pickers:
            picker.add_dislike((title, artist) if target == "song" else None,
                               artist if target == "artist" else None)
        threading.Thread(target=self._refresh_note, daemon=True).start()
        note = None
        if self._auto_dj is not None:  # what's lined up in Appy Radio must not hold it
            note = self._auto_dj.drop_disliked((title, artist) if target == "song" else None,
                                               artist if target == "artist" else None)
        # a rate limit kept Appy Radio as it was: said, so a lined-up song isn't a surprise
        extra = {"note": note} if isinstance(note, str) and note else {}
        try:
            skipped = json.loads(self._skip("next"))
            for _ in range(ARTIST_SKIPS - 1):  # an artist's album: the next one is theirs too
                if target != "artist" or normalize(skipped.get("artist") or "") != normalize(artist):
                    break
                skipped = json.loads(self._skip("next"))
        except RiffError as e:
            skipped = {"error": str(e)}
        if "error" in skipped:  # saved, so the line and commit stay for the memory chip
            return json.dumps({"error": f"I saved that you don't like it, but couldn't skip the song: "
                                        f"{skipped['error']}",
                               "slug": saved.get("slug"), "line": saved["line"],
                               "commit": saved.get("commit"), **extra})
        started = {k: skipped[k] for k in ("title", "artist", "state") if k in skipped}
        return json.dumps({"slug": saved.get("slug"), "line": saved["line"],
                           "commit": saved.get("commit"), "skipped": True, **started, **extra})

    def _settled_song(self) -> dict | None:
        """_song_now, sure which song it is, as a dislike is saved for good. Appy's player (MPRIS)
        and the Web API can each be behind right after a song change. When they differ:
        - the player only just changed, from the song the Web API still names: the player is right;
        - they're looked at again for SKIP_WAIT_S;
        - the player has shown its song for MPRIS_STALE_S and the Web API still names one it never
          showed: the player is stuck (seen live after spotifyd reconnected), the Web API is right.
        Otherwise UnsureSong."""
        now, waited = self._song_now(), 0.0
        while True:
            try:
                if self._own is None or self._player() is not self._own or not now:
                    return now
                own = self._own.now_playing()
            except RiffError:
                return now
            if not own or not own.get("title") or _same_title(own["title"], now.get("title") or ""):
                return now
            shown = [(title, at) for seen_on, title, at in list(self._shown) if seen_on is self._own]
            stuck = bool(shown) and _same_title(shown[-1][0], own["title"]) and \
                self._clock() - shown[-1][1] >= MPRIS_STALE_S
            played = any(_same_title(title, now["title"]) for title, _ in shown)
            if played and not stuck:
                return own
            if waited >= SKIP_WAIT_S:
                if stuck and not played:
                    return now
                raise UnsureSong(own, now)
            self._sleep(SETTLE_STEP_S)
            waited += SETTLE_STEP_S
            now = self._song_now()

    def _skip(self, action: str) -> str:
        """next / previous, naming the song that started once the player shows a new one
        (within SKIP_WAIT_S). A "next" the player (and, on Appy's own player, the Web API:
        its MPRIS can lag) still shows the same song for is an error: the old song is never
        reported as the new one (seen live: with no song named, the model made one up), nor
        the skip as done (QA: "you didn't skip it" was denied 7/10). A "previous" that left
        the song on is sent once more: a few seconds into a song, Spotify-style players
        start it over instead, and the second one goes back; if that leaves it on too, it's
        the first song, started over. Either way the song plays, also when it was paused. When the player can't say, or only the Web API moved
        on (it lags too), no song is named."""
        player = self._player()
        try:
            before = player.now_playing()
        except RiffError:
            before = None
        player.next() if action == "next" else player.previous()
        now = self._moved_to(player, before)
        if now is None and action == "previous" and self._still_on(player, before):
            player.previous()
            now = self._moved_to(player, before)
        result = {"ok": True}
        if now is not None:
            result.update(title=now["title"], artist=now.get("artist", ""))
        elif self._still_on(player, before):
            if action == "next" and player.status() == "Stopped":
                return _error("That was the last song: nothing's playing now.")
            if action == "next":
                song = f"{before['title']} by {before['artist']}" if before.get("artist") else before["title"]
                return _error(f"The player is still on {song}: the skip didn't go through.")
            result.update(restarted=True, title=before["title"], artist=before.get("artist", ""))
        if not player.is_playing():
            # a skip while paused loads the next song and keeps the pause (seen live, 22 Dec 2026:
            # "Lying from You is playing", and silence): asked for another song, he wants to hear it
            result["state"] = "playing" if self._plays(player) else player.status().lower()
        else:
            result["state"] = player.status().lower()
        return json.dumps(result)

    def _moved_to(self, player, before: dict | None) -> dict | None:
        """The song `player` shows once it's another than `before` (within SKIP_WAIT_S),
        or None."""
        waited = 0.0
        while waited < SKIP_WAIT_S:
            try:
                now = player.now_playing()
            except RiffError:
                now = None
            if now and now.get("title") and now != before:
                return now
            self._sleep(0.25)
            waited += 0.25
        return None

    def _still_on(self, player, before: dict | None) -> bool:
        """Whether `player` still plays `before`: the same title and artist (normalized,
        exactly: "Up" by Shania Twain isn't "Uprising" by Muse), on Appy's own player as
        the Web API says too. False when nothing can say."""
        if not before or not before.get("title"):
            return False
        now = self._song_now(player)  # the Web API, on Appy's own player
        return bool(now) and normalize(now.get("title") or "") == normalize(before["title"]) and \
            normalize(now.get("artist") or "") == normalize(before.get("artist") or "")

    def _restart(self) -> str:
        """The song playing from its start. On Appy's own player its play is sent again
        (in its playlist or album; an artist's context takes no song to start at, so then
        its album): that also loads it anew, which brings back a song spotifyd never got
        going (seen live: it lost the song's audio key and played silence). Elsewhere, and
        when the Web API can't say, MPRIS goes back to the start. Raises RiffError."""
        try:
            player = self._player()
        except RiffNotRunning:  # spotifyd's MPRIS name can be gone while it plays (seen live)
            player = None
            if self._own is None:
                raise
        if player is None or player is self._own:
            try:
                if (result := self._replay_own()) is not None:
                    return json.dumps(result)
            except (SpotifyError, SpotifyAuthError) as e:
                return _error(str(e))
        if player is None:
            raise RiffNotRunning("No music player is open.")
        player.restart()
        result = {"ok": True, "state": "playing"}
        if song := self._song_now(player):
            result.update(title=song["title"], artist=song.get("artist", ""))
        return json.dumps(result)

    def _replay_own(self) -> dict | None:
        """music_control's restart result after sending the play of the song on Appy's
        own player again, or None if the Web API doesn't show one there."""
        if self.spotify is None:
            return None
        try:
            now = self.spotify.currently_playing(timeout=WEB_NOW_TIMEOUT_S, retry=False)
        except Exception as e:  # MPRIS is the fallback
            print(f"[music] couldn't ask Spotify what's playing ({type(e).__name__}: {e})", flush=True)
            return None
        if not now or not now.get("uri") or \
                str(now.get("device") or "").strip().lower() != self._device_name:
            return None
        device = self._player_device() if self._player_running() else None
        if device is None:
            return None
        context = now.get("context_uri") or ""
        if not context.startswith(("spotify:playlist:", "spotify:album:")):
            context = now.get("album_uri") or ""
        if context:
            self.spotify.play(device, context_uri=context, offset_uri=now["uri"])
        else:
            self.spotify.play(device, uris=[now["uri"]])
        return {"ok": True, "state": "playing", "title": now.get("title") or "",
                "artist": now.get("artist") or ""}

    def _set_volume(self, level: float) -> None:
        level = min(1.0, max(0.0, level))
        if self._volume_hook and self._volume_hook(level):
            return
        self.riff.set_volume(level)

    def saw_song(self, now: dict | None, player=None) -> None:
        """The player watcher: `player` moved to `now` ({title, artist}), for the "before"
        of now_playing ("what was playing?"). Never raises."""
        try:
            song = ((now or {}).get("title") or "", (now or {}).get("artist") or "")
            last = next((s for p, *s in reversed(list(self._seen)) if p is player), None)
            if song[0] and (last is None or tuple(last) != song):
                self._seen.append((player, *song))
                self._shown.append((player, song[0], self._clock()))
        except Exception:
            pass

    def _before(self, now: dict, player=None) -> str | None:
        """The song that played before `now` on `player`, as "Title by Artist", or None."""
        playing = normalize(now.get("title") or "")
        for seen_on, title, artist in reversed(list(self._seen)):  # the watcher appends meanwhile
            if seen_on not in (player, None):
                continue
            if normalize(title) != playing:
                return f"{title} by {artist}" if artist else title
        return None

    def _now_playing(self) -> str:
        try:
            player = self._player()
        except RiffNotRunning:
            # Seen live: right after spotifyd's Spotify connection dropped and came back,
            # its MPRIS name was gone while it played; the Web API still knows
            if self._own is None or not (now := self._web_now(with_state=True)):
                raise
            state = now.pop("state")
            return json.dumps({**now, "state": state, "repeat": "off"})
        state = player.status().lower()
        now = self._song_now(player)
        if not now or state == "stopped":
            # seen live: "in Riff" said with Appy's own player (spotifyd) the one asked
            return _error("Nothing's playing on my player." if player is self._own else
                          "Nothing's playing in Riff.")
        result = {**now, "state": state, "repeat": self._repeat()}
        if before := self._before(now, player):
            result["before"] = before
        return json.dumps(result)

    def _player(self):
        """The player music_control and music_dislike act on (ActivePlayer.current: the
        one playing, else the one that played last). Raises RiffNotRunning."""
        current = getattr(self.riff, "current", None)
        return current() if current is not None else self.riff

    def _song_now(self, player=None) -> dict | None:
        """{title, artist, album} of what `player` (default: the active one) plays, or
        None. On Appy's own player from the Web API when it reports his device: exact and
        fresh (spotifyd's MPRIS was seen still on a song removed from a playlist after the
        next one had started). Otherwise, and always for Riff (its MPRIS was seen ahead of
        the Web API), from MPRIS."""
        try:
            player = player if player is not None else self._player()
        except RiffError:
            return None
        if player is self._own and self.spotify is not None and (now := self._web_now()):
            return now
        try:
            return player.now_playing()
        except RiffError:
            return None

    def _web_now(self, with_state: bool = False) -> dict | None:
        """What the Web API says Appy's own player plays ({title, artist, album}, and its
        `state` "playing"/"paused" if `with_state`); None if it's down or slow (over
        WEB_NOW_TIMEOUT_S, no retry), says nothing, or reports another device."""
        try:  # briefly and once: the turn waits on it, and MPRIS is right there
            now = self.spotify.currently_playing(timeout=WEB_NOW_TIMEOUT_S, retry=False)
        except Exception as e:  # MPRIS is the fallback, never an error
            print(f"[music] couldn't ask Spotify what's playing ({type(e).__name__}: {e}); "
                  "using the player's own", flush=True)
            return None
        if not now or not now.get("title") or \
                str(now.get("device") or "").strip().lower() != self._device_name:
            return None
        song = {"title": now["title"], "artist": now.get("artist") or "", "album": now.get("album") or ""}
        if with_state:
            song["state"] = "playing" if now.get("is_playing", True) else "paused"
        return song

    # the overlay's card

    def music_card(self, tool_name: str, result: str) -> dict | None:
        """The `music` widget for a tool result, or None if that result gets no card.
        `context` is the playlist/album it plays from; with no track known yet, that name
        is the card's title instead."""
        if tool_name not in ("play_music", "music_control"):
            return None
        try:
            data = json.loads(result)
        except (TypeError, ValueError):
            return None
        if not isinstance(data, dict) or "error" in data:
            return None
        title, context = data.get("title"), data.get("context")
        if not title and not context:
            return None
        if tool_name == "play_music":
            if data.get("queued"):
                return None
            state = "playing"
        else:
            state = data.get("state", "playing")
        return {"widget": "music", "title": title or context,
                "artist": data.get("artist", "") if title else "",
                "state": state if state in CARD_STATES else "paused",
                "context": context if title else None,
                "repeat": data.get("repeat") == "song"}


class _Fade:
    """One ducked player: the volume it goes back to, where it is, and where it's going."""

    def __init__(self, saved: float, owed: bool = False):
        self.saved = self.at = self.goal = saved
        self.owed = owed  # its stream went away while it was down: put back once there's one again
        self._by = 0.0  # each tick

    def go(self, goal: float) -> None:
        if goal != self.goal:
            self.goal = goal
            self._by = abs(goal - self.at) * FADE_TICK_S / (FADE_UP_S if goal > self.at else FADE_DOWN_S)

    def next(self) -> float:
        left = self.goal - self.at
        return self.goal if abs(left) <= self._by * 1.001 else self.at + (self._by if left > 0 else -self._by)


class Ducker:
    """Turns the music down while someone talks: Tudor (from the moment the mic hears
    him until his turn is over) or Appy (while his voice is queued or playing).

    Every player that's playing gets its volume saved and fades down by a step (at once where
    each volume is a request to Spotify: `fades` False, so Riff and spotifyd; deeper
    while Tudor talks, unless `mic_is_clean()`: the mic doesn't hear the music); once the
    last reason is gone, each saved volume fades back `restore_delay` seconds later,
    unless it was changed by hand meanwhile. Its record stays until it's all the way up,
    so talking again halfway never saves a level in between. A player
    that stops playing while ducked (playback moved to the other one) gets its volume
    back right away.

    `streams`: player -> its SoundStream. With one open, that's turned down instead of the
    player's volume, and Spotify hears nothing of it. The system remembers a stream's level,
    so one that closes while it's down is owed its own back: tick() sees to that.

    hold/release are called from the mic and speaker threads, so their D-Bus work runs
    on a worker thread (`run`), and no error ever escapes: a hiccup talking to a player
    must never make Appy deaf or mute. `fader(step)` calls step() until it says False, a
    tick apart, on a thread of its own. The saved volumes are also written to
    `state_file`, so a crash can't leave the music turned down (see `recover`).
    """

    TOLERANCE = 0.02  # MPRIS volumes come back rounded
    RESTORE_RETRIES = 3

    def __init__(self, riff: Riff, step: float = DUCK_STEP,
                 listen_step: float = LISTEN_DUCK_STEP, restore_delay: float = 0.5,
                 timer=threading.Timer, run: Callable[[Callable[[], None]], None] | None = None,
                 state_file=None, mic_is_clean: Callable[[], bool] = lambda: False,
                 fader: Callable[[Callable[[], bool]], None] | None = None,
                 streams: dict | None = None):
        self.riff = riff
        self.step = step  # while Appy talks
        self.listen_step = listen_step  # while Tudor talks
        self.restore_delay = restore_delay
        self.mic_is_clean = mic_is_clean
        self.streams = streams or {}
        self._timer_cls = timer
        self._state_file = state_file
        self._lock = threading.RLock()
        self._reasons: set[str] = set()
        self._ducked: dict[object, _Fade] = {}
        self._closed = False
        self._restore_retries = 0
        self._pending = None
        if run is None:
            self._jobs: queue.Queue = queue.Queue()
            threading.Thread(target=self._worker, daemon=True, name="ducker").start()
            run = self._jobs.put
        self._run = run
        if fader is None:
            self._moving = threading.Event()
            threading.Thread(target=self._fade_loop, daemon=True, name="fader").start()
            fader = lambda step: self._moving.set()  # noqa: E731
        self._fader = fader

    def _worker(self):
        while True:
            job = self._jobs.get()
            try:
                job()
            finally:
                self._jobs.task_done()

    def _fade_loop(self):
        while True:
            self._moving.wait()
            self._moving.clear()
            began = time.monotonic()
            while self._step():
                time.sleep(max(0.0, FADE_TICK_S - (time.monotonic() - began)))
                began = time.monotonic()

    def flush(self) -> None:
        """Wait for queued hold/release work (tests, shutdown)."""
        if hasattr(self, "_jobs"):
            self._jobs.join()

    def hold(self, reason: str) -> None:
        self._run(lambda: self._safely(self._hold, reason))

    def release(self, reason: str) -> None:
        self._run(lambda: self._safely(self._release, reason))

    @staticmethod
    def _safely(fn, *args):
        try:
            return fn(*args)
        except RiffNotRunning:
            return None  # the player was closed meanwhile; nothing to duck or restore
        except Exception as e:  # never kill the caller's thread over the music
            print(f"[music] ducking failed: {type(e).__name__}: {e}", flush=True)
            return None

    def _players(self) -> list:
        return list(getattr(self.riff, "players", [self.riff]))

    def _knob(self, player):
        """What to turn down for this player: its stream, or itself. The way back up is the
        way it went down."""
        stream = self.streams.get(player)
        if stream is None or player in self._ducked:
            return player
        return stream if stream in self._ducked or stream.there() else player

    def _is_playing(self, player) -> bool:
        try:
            return player.is_playing()
        except Exception:
            return False

    def _hold(self, reason: str) -> None:
        with self._lock:
            if self._closed:
                return
            self._cancel_pending()
            self._reasons.add(reason)
            for player in self._players():
                playing, knob = self._is_playing(player), self._knob(player)
                if knob in self._ducked:
                    if playing:
                        self._relevel(knob)
                    else:
                        # Playback moved off it (Appy started a song over Riff): give it
                        # its volume back now
                        self._restore_player(knob, forget_on_error=True)
                elif playing:
                    self._ducked[knob] = _Fade(knob.volume())
                    self._relevel(knob)
            self._save_state()  # before the first step down
            self._fader(self._step)

    def _release(self, reason: str) -> None:
        with self._lock:
            self._reasons.discard(reason)
            if self._ducked and self._reasons:
                for player in list(self._ducked):
                    self._relevel(player)  # e.g. Tudor done, Appy still talking: softer
                self._fader(self._step)
                return
            if self._reasons or not self._ducked or self._pending is not None:
                return
            self._schedule_restore()

    def _depth(self, volume: float) -> float:
        if not self._reasons:
            return volume
        if "user" in self._reasons and not self.mic_is_clean():
            return max(0.0, volume - self.listen_step)
        return max(volume / 2, volume - self.step)  # music that's quiet already never goes silent

    def _relevel(self, player) -> None:
        """Send a ducked player to the depth the current reasons call for."""
        fade = self._ducked[player]
        if fade.owed:
            try:
                fade.at = fade.goal = player.volume()
                fade.owed = False
            except RiffError:
                return
        fade.go(self._depth(fade.saved))

    def _step(self) -> bool:
        """Every fade one tick further. False: they're all where they should be."""
        with self._lock:
            for player, fade in list(self._ducked.items()):
                if fade.at == fade.goal:
                    continue
                try:
                    to = fade.next() if getattr(player, "fades", True) else fade.goal
                    player.set_volume(to)
                    fade.at = to
                except RiffNotRunning:  # closed meanwhile: nothing to give back
                    del self._ducked[player]
                    self._save_state()
                except StreamGone:
                    fade.goal, fade.owed = fade.at, True
                except Exception as e:
                    print(f"[music] fading failed: {type(e).__name__}: {e}", flush=True)
                    fade.goal = fade.at  # stays there until the next hold, release or retry
                    if not self._reasons and self._pending is None:
                        self._retry_restore()
            if not self._reasons and self._pending is None:
                self._let_go_restored()
            return any(fade.at != fade.goal for fade in self._ducked.values())

    def _let_go_restored(self) -> None:
        """Forget the players that are back at their own volume."""
        back = [p for p, fade in self._ducked.items() if fade.at == fade.goal == fade.saved and not fade.owed]
        for player in back:
            del self._ducked[player]
        if back:
            self._save_state()
        if not self._ducked:
            self._restore_retries = 0

    def _retry_restore(self) -> None:
        """A player didn't answer: keep its saved volume and try again shortly, so a hiccup
        never makes the ducked level the new normal."""
        if self._restore_retries < self.RESTORE_RETRIES and not self._closed:
            self._restore_retries += 1
            self._schedule_restore()

    def _volume_target(self):
        """The ducked player a volume command means: the one playing, else any."""
        ducked = [p for p in self._ducked if p not in self.streams.values()]  # a stream isn't its volume
        playing = [p for p in ducked if self._is_playing(p)]
        return (playing or ducked or [None])[0]

    def saved_volume(self) -> float | None:
        """The volume the playing player goes back to, while ducked; else None."""
        with self._lock:
            target = self._volume_target()
            return self._ducked[target].saved if target is not None else None

    def on_volume_change(self, level: float) -> bool:
        """A volume command while ducked: remember it for the restore. True = handled."""
        with self._lock:
            target = self._volume_target()
            if target is None:
                return False
            try:
                target.set_volume(self._depth(level))
            except Exception:  # it went away: nothing ducked there any more
                self._ducked.pop(target, None)
                self._save_state()
                return False
            fade = self._ducked[target] = _Fade(level)
            fade.at = fade.goal = self._depth(level)
            if not self._reasons and self._pending is None:
                self._let_go_restored()  # it was on its way back up: it's there
            self._save_state()
            return True

    def restore_now(self) -> None:
        with self._lock:
            self._cancel_pending()
            self._reasons.clear()
            self._safely(self._restore, True)

    def close(self) -> None:
        """Appy is quitting: put the music back and never duck again (a sentence still
        queued in the speaker could otherwise turn it down after this)."""
        with self._lock:
            self._closed = True
            self.restore_now()

    def _cancel_pending(self) -> None:
        if self._pending is not None:
            self._pending.cancel()
            self._pending = None

    def _schedule_restore(self) -> None:
        self._pending = self._timer_cls(self.restore_delay, self._timer_fired)
        self._pending.daemon = True
        self._pending.start()

    def _timer_fired(self) -> None:
        self._safely(self._restore)

    def _restore(self, at_once: bool = False) -> None:
        with self._lock:
            self._pending = None
            if self._reasons or not self._ducked:
                return
            for player in list(self._ducked):
                if at_once:
                    self._restore_player(player)
                elif not self._nothing_to_raise(player):
                    self._ducked[player].go(self._ducked[player].saved)
            self._save_state()
            if at_once and self._ducked:
                self._retry_restore()
            elif not at_once:
                self._fader(self._step)

    def tick(self) -> None:
        """Every few seconds: a stream that's owed its level gets it once it's open again."""
        if any(fade.owed for fade in list(self._ducked.values())):
            self._run(lambda: self._safely(self._give_back))

    def _give_back(self) -> None:
        with self._lock:
            if not self._reasons and self._pending is None:
                self._restore()

    def _nothing_to_raise(self, player) -> bool:
        """Was its volume changed by somebody else while ducked? Then it's let go. Not asked
        during a fade: a player may answer with the step before. A stream that's gone stays
        owed its level."""
        fade = self._ducked[player]
        try:
            if fade.owed:
                fade.at = fade.goal = player.volume()
                fade.owed = False
                return False
            if fade.at != fade.goal or abs(player.volume() - fade.at) <= self.TOLERANCE:
                return False
        except RiffNotRunning:
            pass  # closed meanwhile: nothing to give back
        except StreamGone:
            fade.goal, fade.owed = fade.at, True
            return True
        except RiffError:
            return False
        del self._ducked[player]
        return True

    def _restore_player(self, player, forget_on_error: bool = False) -> None:
        """Give a player its volume back at once, unless it was changed by hand. On no answer
        its record is kept (to retry), unless `forget_on_error`."""
        if self._nothing_to_raise(player):
            return
        try:
            player.set_volume(self._ducked[player].saved)
        except RiffNotRunning:
            pass
        except StreamGone:
            self._ducked[player].owed = True
            return
        except RiffError:
            if not forget_on_error:
                return
        del self._ducked[player]

    # crash safety

    def _save_state(self) -> None:
        if self._state_file is None:
            return
        try:
            if self._ducked:
                state = {type(p).__name__: fade.saved for p, fade in self._ducked.items()}
                self._state_file.parent.mkdir(parents=True, exist_ok=True)
                self._state_file.write_text(json.dumps(state))
            else:
                self._state_file.unlink(missing_ok=True)
        except OSError:
            pass

    def recover(self) -> None:
        """At startup: an earlier run died with the music ducked; put it back."""
        if self._state_file is None:
            return
        try:
            state = json.loads(self._state_file.read_text())
        except (OSError, ValueError):
            return
        for player in self._players():
            saved = state.get(type(player).__name__)
            if saved is None:
                continue
            try:
                if player.volume() < saved:
                    player.set_volume(saved)
                    print(f"[music] put {type(player).__name__}'s volume back after a crash")
            except Exception:
                pass
        for stream in self.streams.values():  # none is open yet: tick() puts it back
            if (saved := state.get(type(stream).__name__)) is not None:
                self._ducked[stream] = _Fade(saved, owed=True)
        if not self._ducked:
            self._state_file.unlink(missing_ok=True)
