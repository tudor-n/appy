"""music_playlist: Appy makes and edits Tudor's Spotify playlists.

- create: songs for a vibe from the picker, in a new private playlist (`Made by Appy`),
  named by the model unless Tudor gave a name (fallback "<Vibe> mix"). With discovery, up to
  a fifth of them (rounded down) are songs he doesn't have yet, spread through it: those
  discovery already holds for the vibe go in at once; then, off the turn, a fill asks for
  more (the model takes 4-14 s) and swaps them in for picker songs after the first
  FILL_FROM (so none in a playlist that short): the count stays, and what may already be
  playing is left alone. The fill only touches the playlist if it's still there, under the
  same name, made by Appy.
- save_session: what played this session on Appy's own player (taste.history; Riff isn't
  tracked), in order, each song once.
- create and save_session never make a second playlist under a name Tudor gave that one of
  his own already has: {"ask": "You already have a playlist called X. ..."} instead.
- add: the song playing now, to one of his playlists named (about) what he said.
- remove: the song playing now, from one of them. From a playlist Appy didn't make, only
  after Tudor said yes: the first call returns {"confirm": "Remove X from Y?"} and changes
  nothing; a call with confirm=True within CONFIRM_WINDOW_S, in a later turn (a later
  message from Tudor: new_turn), then removes the song that was asked about (even if the
  music moved on meanwhile). A confirm=True with no such question asks it first, and one in
  the same turn as the question asks it again: a model that skips the question, or answers
  it itself, can't skip the yes. Any other tool or playlist action in between drops the
  question (clear_pending).

A spoken playlist name must be close (≥ NAME_MATCH) and clearly closer than any other
(by NAME_MARGIN), with the same numbers; otherwise {"ask": "Which one: A or B?"} and
nothing changes. An add has no yes/no, so it must never land in the wrong playlist.

Playlists are looked up on every edit in the client's shared list (at most
spotify.PLAYLISTS_TTL_S old; Appy's own create or unfollow drops it, so one just made
counts). A rate limit (SpotifyRateLimited) is said as Spotify's sentence, with its time. Others' playlists he follows can't be read or changed: a friendly no. Every
failure is a PlaylistError (or SpotifyError, SpotifyAuthError, TasteNotReady) whose
message Appy can say; results carry names, never URIs or IDs.

The turn waits on this, so nothing here is unbounded: the vibe words are keywords first
(the model only when none match, ≤3 s), the naming call runs alongside them and gets
NAME_TIMEOUT, the picker and the discovery cache take milliseconds; discovery proper (the
fill) starts BACKGROUND_DELAY_S later, once the reply is out, on a thread of its own.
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
from taste.llm import run_later
from taste.match import _fold, _words, normalize
from taste.vibes import map_words, playlist_words

ACTIONS = ("create", "save_session", "add", "remove")
WRITE_SCOPES = {"playlist-modify-private", "playlist-modify-public"}
DEFAULT_SIZE = 25
MAX_SIZE = 100
NAME_TIMEOUT = 3.0
NAME_MAX_CHARS = 60
NAME_MATCH = 80  # how close (0-100) a spoken name must be to one of his playlists
NAME_MARGIN = 10  # ...and how far ahead of the next closest, or Appy asks which one
WORDS_MATCH = 85  # every word said is in the playlist's name ("coding" -> Late Night Coding)
WORDS_MIN_LETTERS = 4  # ...when one of those words is at least this long and not generic
GENERIC_WORDS = frozenset(
    "new mix mixes best songs song tracks track music playlist playlists list hits vibes "
    "stuff good jams tunes more other some with from that this these your mine favourites "
    "favorites top".split())
ASK_AT_MOST = 3
CONFIRM_WINDOW_S = 120.0
DISCOVERY_SHARE = 5  # one in 5 songs of a new playlist may be new to him
FILL_FROM = 10  # the background fill leaves the first 10 songs as they were
FILL_TIMEOUT = 20.0
MAX_IN_A_ROW, SPACING_MAX, SPACING_WINDOW = 2, 2, 10  # as the picker's, for placing new songs
_FILLER = re.compile(r"^(?:(?:my|the|a)\s+)+|\s+play\s*list$", re.IGNORECASE)
_WRITE_REFUSED = "Spotify won't let me change that playlist."


class PlaylistError(Exception):
    """The message is one sentence Appy can say."""


class _Ask(Exception):
    """More than one playlist fits what he said: the question to ask (nothing changed)."""


def _size(size) -> int:
    try:
        n = int(float(size))
    except (TypeError, ValueError):
        return DEFAULT_SIZE
    return max(1, min(MAX_SIZE, n))


def _plain(name: str) -> str:
    """A playlist name as words: no accents, punctuation or filler ("my ... playlist", a
    leading "the"), brackets kept ("Summer (2024)" is "summer 2024"), numbers as digits."""
    return _FILLER.sub("", _words(_fold(str(name or "")))).strip()


def _echo(said: str) -> str:
    """What he said, without the filler, for "I couldn't find a playlist called X"."""
    return _FILLER.sub("", str(said).strip()).strip() or str(said).strip()


def _digits(words: str) -> list[str]:
    return re.findall(r"\d+", words)


def _name_score(q: str, n: str) -> float:
    """How close (0-100) a spoken name `q` is to a playlist name `n` (both _plain)."""
    return 100.0 if n == q else max(fuzz.ratio(q, n), fuzz.token_sort_ratio(q, n))


def _which(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " or " + names[-1]


def _say(e: SpotifyError) -> str:
    """A Spotify error as said about a playlist."""
    return _WRITE_REFUSED if e.status == 403 and str(e) != NEED_SCOPE else str(e)


def _fallback_name(text: str, vibes) -> str:
    base = text.strip() if len(text.split()) <= 3 else sorted(vibes)[0] if vibes else "Appy"
    return base[:1].upper() + base[1:] + " mix"


def _fits_at(artists: list[str], a: str, p: int, replace: bool = False) -> bool:
    """Artist `a` inserted at `p` (or put in place of the song at `p`) makes no third by `a`
    in a row and no third in any 10."""
    seq = artists[:p] + [a] + artists[p + 1 if replace else p:]
    if any(seq[j:j + MAX_IN_A_ROW + 1] == [a] * (MAX_IN_A_ROW + 1)
           for j in range(max(0, p - MAX_IN_A_ROW), p + 1)):
        return False
    return all(seq[s:s + SPACING_WINDOW].count(a) <= SPACING_MAX
               for s in range(max(0, p - SPACING_WINDOW + 1), p + 1))


def _mix(picks: list, found: list, n: int) -> tuple[list, int]:
    """`found` (new songs) spread through `picks`, at most n // DISCOVERY_SHARE of them, each
    near its even share of the way through and where its artist keeps the spacing (or not at
    all); the picker's last songs make room. (songs, how many new)."""
    k = min(len(found), n // DISCOVERY_SHARE)
    while k > 0 and k > min(n, len(picks) + k) // DISCOVERY_SHARE:  # a fifth of what it makes
        k -= 1
    if k <= 0:
        return list(picks[:n]), 0
    size = min(n, len(picks) + k)
    out = list(picks[:size - k])
    spare = list(picks[size - k:])  # the picker's, for room a new song couldn't take
    artists = [normalize(t.artist) for t in out]
    placed = 0
    for j, t in enumerate(found[:k]):
        a, want = normalize(t.artist), int((j + 0.5) * size / k)
        p = next((p for p in sorted(range(len(out) + 1), key=lambda q: (abs(q - want), q))
                  if _fits_at(artists, a, p)), None)
        if p is not None:
            out.insert(p, t)
            artists.insert(p, a)
            placed += 1
    for t in spare:
        if len(out) < size and _fits_at(artists, normalize(t.artist), len(out)):
            out.append(t)
            artists.append(normalize(t.artist))
    return out, placed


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
                 name_timeout: float = NAME_TIMEOUT, discovery=None, spawn=None):
        self._spotify = spotify
        self._library = library
        self._picker = picker
        self._history = history
        self._llm = llm
        self._clock = clock
        self._name_timeout = name_timeout
        self._discovery = discovery  # taste.discovery.Discovery (None: his library only)
        self._spawn = spawn or run_later  # the fill: after the turn's reply (BACKGROUND_DELAY_S)
        self._lock = threading.Lock()
        self._turn = 0  # Tudor's messages so far (new_turn)
        # (playlist id, uri, song, asked at, in turn)
        self._pending: tuple[str, str, str, float, int] | None = None

    def run(self, action: str, name: str = "", vibe: str = "", size=DEFAULT_SIZE,
            confirm: bool = False) -> dict:
        if action not in ACTIONS:
            raise PlaylistError(f"Unknown action {action}; use one of {', '.join(ACTIONS)}.")
        if self._spotify.missing_scopes() & WRITE_SCOPES:
            raise PlaylistError(NEED_SCOPE)
        name, vibe = str(name or "").strip(), str(vibe or "").strip()
        if action != "remove":
            self.clear_pending()  # a yes now would be about something else
        try:
            return self._run(action, name, vibe, size, confirm)
        except _Ask as ask:
            self.clear_pending()
            return {"ask": str(ask)}
        except Exception:
            if action == "remove":
                self.clear_pending()
            raise

    def new_turn(self) -> None:
        """Tudor sent a message. A yes counts only in a later turn than its question: the
        agent runs several tool rounds per turn, so remove -> confirm -> remove(confirm=True)
        in one turn would be the model answering for him."""
        with self._lock:
            self._turn += 1

    def names_playlist(self, said: str) -> bool:
        """Whether `said` is (about) one of his playlists' names (≥ NAME_MATCH, the numbers
        alike), from the index only: for forcing music_playlist on "add this to X", so "add
        this to my shopping list" or "...my notes" is left to the model. Stricter than an
        edit's lookup (no single-word rule): a reminder or a note mustn't become a playlist
        edit. Never raises, never waits."""
        try:
            q = _plain(said)
            if not q:
                return False
            for p in self._library.playlists():
                n = _plain(p.get("name", ""))
                if n and _digits(n) == _digits(q) and _name_score(q, n) >= NAME_MATCH:
                    return True
        except Exception:
            pass
        return False

    def clear_pending(self) -> None:
        """Forget an unanswered "Remove X from Y?": the conversation moved on (another
        tool or playlist action ran), so a later yes isn't about it."""
        with self._lock:
            self._pending = None

    def _run(self, action, name, vibe, size, confirm) -> dict:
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

    def _not_taken(self, name: str) -> None:
        """A name Tudor gave that one of his own playlists already has (as _target
        compares names): _Ask, nothing made. Seen live: "add this to my X playlist" came as
        a create, and a second X made every later edit of X ask "more than one"."""
        q = _plain(name)
        if not q:
            return
        same = next((p for p in self._playlists() if p["mine"] and _plain(p["name"]) == q), None)
        if same is not None:
            raise _Ask(f"You already have a playlist called {same['name']}. "
                       "Should I add this song to it, or make a new one?")

    def _create(self, name: str, vibe: str, n: int) -> dict:
        text = vibe or name
        if not text:
            raise PlaylistError("What kind of playlist should I make?")
        if name:
            self._not_taken(name)
        naming = None if name else self._start_naming(text)
        words = playlist_words(p.get("name", "") for p in self._library.playlists())
        vibes = map_words(text, llm=self._llm, playlist_words=words)
        tracks = self._picker.pick(vibes, n)  # TasteNotReady: the caller says so
        if not tracks:
            raise PlaylistError(f"I couldn't find songs for {text}.")
        picked = {t.uri for t in tracks}
        tracks, new = _mix(tracks, self._usable(self._cached(vibes), tracks), n)
        title = name or self._finish_naming(naming) or _fallback_name(text, vibes)
        pid = self._make_playlist(title, [t.uri for t in tracks])
        room = len(tracks) // DISCOVERY_SHARE - new
        if self._discovery is not None and room > 0 and len(tracks) > FILL_FROM:
            self._spawn(lambda: self._fill(pid, title, tracks, picked, vibes, room))
        made = {"created": title, "count": len(tracks)}
        return {**made, "new_songs": new} if new else made

    def _cached(self, vibes) -> list:
        """What discovery already holds for these vibes (never waits)."""
        if self._discovery is None:
            return []
        try:
            return self._discovery.cached(vibes)
        except Exception as e:
            print(f"[music] no new songs for the playlist: {type(e).__name__}: {e}", flush=True)
            return []

    def _usable(self, found, tracks) -> list:
        """`found` without his dislikes or songs already in `tracks` (any version)."""
        have = {(normalize(t.title), normalize(t.artist)) for t in tracks}
        return [t for t in found if (normalize(t.title), normalize(t.artist)) not in have
                and not self._picker.is_disliked(t.title, t.artists)]

    def _still_ours(self, pid: str, title: str) -> bool:
        """The playlist is still there, called `title`, and made by Appy."""
        for p in self._spotify.my_playlists_full():
            if p.get("id") == pid:
                return p.get("name") == title and \
                    html.unescape(p.get("description") or "").strip() == MADE_BY_APPY
        return False

    def _fill(self, pid, title, tracks, picked, vibes, room) -> None:
        """Off the turn: up to `room` new songs from discovery in place of picker songs
        (`picked`) after the first FILL_FROM, each near its even share of the rest and where
        its artist keeps the spacing. Never raises."""
        try:
            found = self._usable(self._discovery.suggest(vibes, n=room, timeout=FILL_TIMEOUT), tracks)
            if not found:
                return
            if not self._still_ours(pid, title):
                print(f"[music] {title} changed or went away; no new songs added", flush=True)
                return
            known = {t.uri: normalize(t.artist) for t in tracks}
            contents = self._spotify.playlist_tracks(pid)
            uris = [c["uri"] for c in contents]
            artists = [known.get(c["uri"]) or normalize((c.get("artists") or [""])[0]) for c in contents]
            slots = [p for p in range(FILL_FROM, len(uris)) if uris[p] in picked and uris.count(uris[p]) == 1]
            k = min(len(found), room, len(slots))
            swaps: dict[int, str] = {}
            for j, t in enumerate(found[:k]):
                a = normalize(t.artist)
                want = FILL_FROM + int((j + 0.5) * (len(uris) - FILL_FROM) / k)
                p = next((p for p in sorted(slots, key=lambda q: (abs(q - want), q))
                          if p not in swaps and _fits_at(artists, a, p, replace=True)), None)
                if p is not None:
                    swaps[p] = t.uri
                    artists[p] = a
            if not swaps:
                return
            self._spotify.remove_from_playlist(pid, [uris[p] for p in swaps])
            for p in sorted(swaps):  # in order: each lands at its place in the final list
                self._spotify.add_to_playlist(pid, [swaps[p]], position=p)
            self._library.mark_stale()
            print(f"[music] added {len(swaps)} new songs to {title}", flush=True)
        except Exception as e:
            print(f"[music] couldn't add new songs to {title}: {type(e).__name__}: {e}", flush=True)

    def _save_session(self, name: str) -> dict:
        uris = [u for u in self._history.unique() if u.startswith("spotify:track:")]
        if not uris:
            # the history only has what Appy's own player played (Riff isn't tracked)
            raise PlaylistError("I only keep track of what plays on my own player, and nothing has yet.")
        if name:
            self._not_taken(name)
        day = datetime.datetime.fromtimestamp(self._clock())
        return self._make(name or f"Session {day.day} {day:%b}", uris)

    def _make(self, title: str, uris: list[str]) -> dict:
        self._make_playlist(title, uris)
        return {"created": title, "count": len(uris)}

    def _make_playlist(self, title: str, uris: list[str]) -> str:
        """A new playlist of Appy's with these songs; its ID."""
        try:
            made = self._spotify.create_playlist(title, MADE_BY_APPY, public=False)
        except SpotifyError as e:
            raise PlaylistError(_say(e)) from None
        self._library.mark_stale()
        try:
            self._spotify.add_to_playlist(made["id"], uris)
        except SpotifyError as e:
            raise PlaylistError(f"I made {title} but couldn't fill it: {_say(e)}") from None
        return made["id"]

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
        """The playlist he means, if it's one Appy may change. Several about as close:
        _Ask. Numbers must match ("running 2024" is never Running 2023)."""
        q = _plain(said)
        lists = self._playlists()
        if not q:
            raise PlaylistError(f"I couldn't find a playlist called {_echo(said)}.")
        q_words, q_digits = q.split(), _digits(q)
        needed = {w for w in q_words if w not in GENERIC_WORDS}
        by_words = any(len(w) >= WORDS_MIN_LETTERS and not w.isdigit() for w in needed)
        scored, exact = [], []
        for p in lists:
            n = _plain(p["name"])
            if q_digits and _digits(n) != q_digits:
                continue
            if n == q:
                exact.append(p)
            score = _name_score(q, n)
            if by_words and needed <= set(n.split()):
                score = max(score, WORDS_MATCH)
            scored.append((score, p))
        scored.sort(key=lambda sp: -sp[0])  # stable: equals keep his list's order
        if exact:
            close = exact
        elif scored and scored[0][0] >= NAME_MATCH:
            top = scored[0][0]
            close = [p for score, p in scored if score > top - NAME_MARGIN]
        else:
            raise PlaylistError(f"I couldn't find a playlist called {_echo(said)}.")
        mine = [p for p in close if p["mine"]]
        close = mine or close  # his own over ones he only follows (those can't change)
        if len(close) > 1:
            names = list(dict.fromkeys(p["name"] for p in close))[:ASK_AT_MOST]
            if len(names) == 1:
                raise PlaylistError(f"You have more than one playlist called {names[0]}.")
            raise _Ask(f"Which one: {_which(names)}?")
        best = close[0]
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
            pending, turn = self._pending, self._turn
        asked = (pending is not None and pending[0] == playlist["id"]
                 and self._clock() - pending[3] <= CONFIRM_WINDOW_S)
        if confirm and asked and not playlist["appy"] and pending[4] >= turn:
            # asked in this very turn: Tudor hasn't answered yet; the question stands
            return {"confirm": f"Remove {pending[2]} from {playlist['name']}?"}
        yes = bool(confirm) and asked
        uri, song = (pending[1], pending[2]) if yes else self._now()
        if uri not in self._contents(playlist):
            raise PlaylistError(f"{song} isn't in {playlist['name']}.")
        if not playlist["appy"] and not yes:
            with self._lock:
                self._pending = (playlist["id"], uri, song, self._clock(), turn)
            return {"confirm": f"Remove {song} from {playlist['name']}?"}
        self._edit(playlist, lambda: self._spotify.remove_from_playlist(playlist["id"], [uri]))
        with self._lock:
            self._pending = None
        self._library.mark_stale()
        return {"removed": song, "playlist": playlist["name"]}
