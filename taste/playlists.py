"""music_playlist: Appy makes and edits Tudor's Spotify playlists.

- create: songs for a vibe from the picker, in a new private playlist (`Made by Appy`),
  named by the model unless Tudor gave a name (fallback "<Vibe> mix").
- save_session: what played this session (taste.history), in order, each song once.
- add: the song playing now, to one of his playlists named (about) what he said.
- remove: the song playing now, from one of them. From a playlist Appy didn't make, only
  after Tudor said yes: the first call returns {"confirm": "Remove X from Y?"} and changes
  nothing; a call with confirm=True within CONFIRM_WINDOW_S then removes the song that was
  asked about (even if the music moved on meanwhile). A confirm=True with no such question
  asks it first: a model that skips the question can't skip the yes.

Playlists are looked up fresh from Spotify on every edit (one just made, or deleted,
counts). Others' playlists he follows can't be read or changed: a friendly no. Every
failure is a PlaylistError (or SpotifyError, SpotifyAuthError, TasteNotReady) whose
message Appy can say; results carry names, never URIs or IDs.

The turn waits on this, so nothing here is unbounded: the vibe words are keywords first
(the model only when none match, ≤3 s), the naming call runs alongside them and gets
NAME_TIMEOUT, the picker takes milliseconds.
"""
import datetime
import html
import re
import threading
import time

from rapidfuzz import fuzz

from spotify import SpotifyError
from spotify_auth import NEED_SCOPE
from taste.library import MADE_BY_APPY
from taste.match import normalize
from taste.vibes import map_words, playlist_words

ACTIONS = ("create", "save_session", "add", "remove")
WRITE_SCOPES = {"playlist-modify-private", "playlist-modify-public"}
DEFAULT_SIZE = 25
MAX_SIZE = 100
NAME_TIMEOUT = 3.0
NAME_MAX_CHARS = 60
NAME_MATCH = 80  # how close (0-100) a spoken name must be to one of his playlists
WORDS_MATCH = 85  # every word said is in exactly one playlist's name ("coding" -> Late Night Coding)
CONFIRM_WINDOW_S = 120.0
_SAID = re.compile(r"^(?:(?:my|the|a)\s+)+|\s+play\s*list$")


class PlaylistError(Exception):
    """The message is one sentence Appy can say."""


def _size(size) -> int:
    try:
        n = int(float(size))
    except (TypeError, ValueError):
        return DEFAULT_SIZE
    return max(1, min(MAX_SIZE, n))


def _bare(name: str) -> str:
    """A spoken playlist name without "my ... playlist" (or a leading "the")."""
    return _SAID.sub("", normalize(str(name or ""))).strip()


def _fallback_name(text: str, vibes) -> str:
    base = text.strip() if len(text.split()) <= 3 else sorted(vibes)[0] if vibes else "Appy"
    return base[:1].upper() + base[1:] + " mix"


def _clean_name(answer) -> str | None:
    name = answer.get("name") if isinstance(answer, dict) else None
    if not isinstance(name, str):
        return None
    name = " ".join(name.strip().strip("\"'“”").split())
    if not name or len(name) > NAME_MAX_CHARS or "spotify:" in name.lower() or "://" in name:
        return None
    return name


class Playlists:
    def __init__(self, spotify, library, picker, history, llm=None, clock=time.time,
                 name_timeout: float = NAME_TIMEOUT):
        self._spotify = spotify
        self._library = library
        self._picker = picker
        self._history = history
        self._llm = llm
        self._clock = clock
        self._name_timeout = name_timeout
        self._lock = threading.Lock()
        self._pending: tuple[str, str, str, float] | None = None  # (playlist id, uri, song, asked at)

    def run(self, action: str, name: str = "", vibe: str = "", size=DEFAULT_SIZE,
            confirm: bool = False) -> dict:
        if action not in ACTIONS:
            raise PlaylistError(f"Unknown action {action}; use one of {', '.join(ACTIONS)}.")
        if self._spotify.missing_scopes() & WRITE_SCOPES:
            raise PlaylistError(NEED_SCOPE)
        name, vibe = str(name or "").strip(), str(vibe or "").strip()
        if action == "create":
            return self._create(name, vibe, _size(size))
        if action == "save_session":
            return self._save_session(name)
        if not name:
            raise PlaylistError("Which playlist?")
        if action == "add":
            return self._add(name)
        return self._remove(name, confirm)

    # making playlists

    def _create(self, name: str, vibe: str, n: int) -> dict:
        text = vibe or name
        if not text:
            raise PlaylistError("What kind of playlist should I make?")
        naming = None if name else self._start_naming(text)
        words = playlist_words(p.get("name", "") for p in self._library.playlists())
        vibes = map_words(text, llm=self._llm, playlist_words=words)
        tracks = self._picker.pick(vibes, n)  # TasteNotReady: the caller says so
        if not tracks:
            raise PlaylistError(f"I couldn't find songs for {text}.")
        title = name or self._finish_naming(naming) or _fallback_name(text, vibes)
        return self._make(title, [t.uri for t in tracks])

    def _save_session(self, name: str) -> dict:
        uris = [u for u in self._history.unique() if u.startswith("spotify:track:")]
        if not uris:
            raise PlaylistError("Nothing's played this session yet.")
        day = datetime.datetime.fromtimestamp(self._clock())
        return self._make(name or f"Session {day.day} {day:%b}", uris)

    def _make(self, title: str, uris: list[str]) -> dict:
        made = self._spotify.create_playlist(title, MADE_BY_APPY, public=False)
        self._library.mark_stale()
        try:
            self._spotify.add_to_playlist(made["id"], uris)
        except SpotifyError as e:
            raise PlaylistError(f"I made {title} but couldn't fill it: {e}") from None
        return {"created": title, "count": len(uris)}

    def _start_naming(self, text: str):
        """The model names the playlist, on a thread so the vibe words and the pick
        don't wait for it; None without a model."""
        if self._llm is None:
            return None
        prompt = (f"Tudor asked for a new playlist: {text!r}. Give it a short, fun name "
                  "(1 to 4 words, no quotes, no emoji, not the word 'playlist').")
        schema = {"type": "object", "properties": {"name": {"type": "string"}},
                  "required": ["name"], "additionalProperties": False}
        box: dict = {"started": time.monotonic()}

        def call():
            try:
                box["answer"] = self._llm.complete_json(prompt, schema, timeout=self._name_timeout)
            except Exception as e:  # LLMError, or anything a client raises: the fallback name
                box["error"] = e

        box["thread"] = threading.Thread(target=call, daemon=True, name="playlist-name")
        box["thread"].start()
        return box

    def _finish_naming(self, naming) -> str | None:
        if naming is None:
            return None
        left = self._name_timeout - (time.monotonic() - naming["started"])
        naming["thread"].join(max(0.0, left))
        if naming["thread"].is_alive():
            print("[music] the playlist name took too long; using the fallback", flush=True)
            return None
        return _clean_name(naming.get("answer"))

    # editing his playlists

    def _playlists(self) -> list[dict]:
        me = self._spotify.user_id()
        return [{"id": p["id"], "name": p.get("name", ""), "mine": p.get("owner_id") == me,
                 "appy": html.unescape(p.get("description") or "").strip() == MADE_BY_APPY}
                for p in self._spotify.my_playlists_full() if p.get("id")]

    def _target(self, said: str) -> dict:
        """The playlist he means, if it's one Appy may change."""
        q = _bare(said)
        lists = self._playlists()
        best, best_score = None, 0.0
        if q:
            names = {p["id"]: _bare(p["name"]) for p in lists}
            words = set(q.split())
            holders = [p for p in lists if words <= set(names[p["id"]].split())]
            for p in lists:
                n = names[p["id"]]
                score = 100.0 if n == q else max(fuzz.ratio(q, n), fuzz.token_sort_ratio(q, n))
                if holders == [p]:
                    score = max(score, WORDS_MATCH)
                key = (score, p["mine"], -len(p["name"]))
                if best is None or key > (best_score, best["mine"], -len(best["name"])):
                    best, best_score = p, score
        if best is None or best_score < NAME_MATCH:
            raise PlaylistError(f"I couldn't find a playlist called {said}.")
        if not best["mine"]:
            raise PlaylistError(f"{best['name']} is someone else's playlist, so I can't change it.")
        return best

    def _now(self) -> tuple[str, str]:
        """(URI, "Title by Artist") of the song playing now."""
        now = self._spotify.currently_playing()
        if not now:
            raise PlaylistError("Nothing's playing.")
        uri = now["uri"]
        if not uri.startswith("spotify:track:"):
            raise PlaylistError("Only Spotify songs can go in a playlist.")
        track = self._library.by_uri(uri)
        title, artist = now.get("title") or "", now.get("artist") or ""
        if title:
            return uri, f"{title} by {artist}" if artist else title
        return uri, track.label if track else "this song"

    def _edit(self, playlist: dict, fn):
        """A read or write of `playlist`, with its failures said in its name."""
        try:
            return fn()
        except SpotifyError as e:
            if e.status == 403 and str(e) != NEED_SCOPE:
                raise PlaylistError(f"Spotify won't let me change {playlist['name']}.") from None
            if e.status == 404:
                raise PlaylistError(f"{playlist['name']} isn't on Spotify any more.") from None
            raise

    def _contents(self, playlist: dict) -> list[str]:
        return [t["uri"] for t in self._edit(playlist, lambda: self._spotify.playlist_tracks(playlist["id"]))]

    def _add(self, said: str) -> dict:
        playlist = self._target(said)
        uri, song = self._now()
        result = {"added": song, "playlist": playlist["name"]}
        if uri in self._contents(playlist):
            return {**result, "already": True}
        self._edit(playlist, lambda: self._spotify.add_to_playlist(playlist["id"], [uri]))
        self._library.mark_stale()
        return result

    def _remove(self, said: str, confirm: bool) -> dict:
        playlist = self._target(said)
        with self._lock:
            pending = self._pending
        asked = (pending is not None and pending[0] == playlist["id"]
                 and self._clock() - pending[3] <= CONFIRM_WINDOW_S)
        yes = bool(confirm) and asked
        uri, song = (pending[1], pending[2]) if yes else self._now()
        if uri not in self._contents(playlist):
            raise PlaylistError(f"{song} isn't in {playlist['name']}.")
        if not playlist["appy"] and not yes:
            with self._lock:
                self._pending = (playlist["id"], uri, song, self._clock())
            return {"confirm": f"Remove {song} from {playlist['name']}?"}
        self._edit(playlist, lambda: self._spotify.remove_from_playlist(playlist["id"], [uri]))
        with self._lock:
            self._pending = None
        self._library.mark_stale()
        return {"removed": song, "playlist": playlist["name"]}
