"""Spotify Web API as Tudor: search, his playlists and liked songs, and starting playback
on Riff. Transport (pause/skip/volume) doesn't come through here; that's riff.py.

Every error is a SpotifyError (or SpotifyAuthError) whose message is one sentence Appy
can say. Results carry Spotify URIs for dj.py, which keeps them out of what the LLM sees.

Rate limits (seen live: 429 QUOTA_EXCEEDED, Retry-After 56743, ~15.8 h, on the playlist
endpoints while /me and /me/player still worked): a 429 blocks that endpoint `family`
(playlists, search, player, other) until its Retry-After (DEFAULT_RETRY_AFTER_S when
missing). While a family is blocked, a call to it raises SpotifyRateLimited at once, with no
request. The blocks are kept in LIMITS_PATH so a restart doesn't call again, and each one
is printed once, when it starts. Several processes (Appy, a dev check) may share the file:
each write merges what's there (the later end per family wins, ended ones go).

`my_playlists_full` (and `my_playlists`) serve one list of his playlists for
PLAYLISTS_TTL_S: the library build, Appy Radio and the playlist edits all list them. A
playlist Appy makes goes into it at once (Spotify's own list lags a create) and stays until
a fetch has it; an unfollow, a failed create or `forget_playlists()` drops the list. The client is shared by the turn and
the background threads: one lock guards the blocks and the list.
"""
import json
import math
import os
import re
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx

from spotify_auth import NEED_SCOPE, SpotifyAuthError, TokenStore

API = "https://api.spotify.com/v1"
SEARCH_KINDS = ("track", "artist", "album", "playlist")
PLAYLIST_BATCH = 100  # most URIs one playlist write takes
LIMITS_PATH = Path.home() / ".cache" / "appy" / "spotify_limits.json"
DEFAULT_RETRY_AFTER_S = 30
PLAYLISTS_TTL_S = 60.0
ALBUMS_TTL_S = 900.0  # his saved albums: seldom changed, and a request each time
# a playlist Appy just made stays in the list until Spotify's own list has it (it lags a
# create), or this long
MADE_KEEP_S = 10 * 60.0
FAMILIES = ("playlists", "search", "player", "other")
_SAID_AS = {"playlists": " on playlists", "search": " on searches", "player": " on playback"}
_USER_PLAYLISTS = re.compile(r"^/users/[^/]+/playlists(/|$)")


class SpotifyError(Exception):
    """A Web API call failed; the message is fit to say out loud. `status` is the HTTP
    status when Spotify answered (None for a network failure)."""

    def __init__(self, message: str = "", status: int | None = None):
        super().__init__(message)
        self.status = status


def _until_said(until: float, now: float) -> str:
    """"09:40", "09:40 tomorrow" or "09:40 on Friday": the minute it's over, rounded up."""
    at = time.localtime(math.ceil(until / 60) * 60)
    today = time.localtime(now)
    days = (time.mktime(at[:3] + (12, 0, 0, 0, 0, -1)) - time.mktime(today[:3] + (12, 0, 0, 0, 0, -1)))
    days = round(days / 86400)
    clock = time.strftime("%H:%M", at)
    return clock if days <= 0 else f"{clock} tomorrow" if days == 1 else f"{clock} on {time.strftime('%A', at)}"


class SpotifyRateLimited(SpotifyError):
    """Spotify asked Appy to slow down on `family` until `until` (time.time() seconds);
    `retry_in`: the seconds left when this was raised. Raised at once, with no request,
    while the block lasts."""

    def __init__(self, until: float, family: str = "other", now: float | None = None):
        now = time.time() if now is None else now
        self.until, self.family = float(until), family
        self.retry_in = max(0.0, self.until - now)
        if self.retry_in < 60:
            message = "Spotify's rate-limiting me, try again in a moment."
        else:
            message = (f"Spotify's asked me to slow down{_SAID_AS.get(family, '')} "
                       f"until about {_until_said(self.until, now)}.")
        super().__init__(message, 429)


def family(path: str) -> str:
    """The rate-limit family of an API path (or a full `next` URL)."""
    if path.startswith("http"):
        path = urlparse(path).path
    path = path.split("?", 1)[0]
    if path.startswith("/v1/"):
        path = path[3:]
    if path.startswith(("/me/playlists", "/playlists/")) or _USER_PLAYLISTS.match(path):
        return "playlists"
    if path == "/search" or path.startswith("/search/"):
        return "search"
    if path == "/me/player" or path.startswith("/me/player/"):
        return "player"
    return "other"


def rate_limited(client, family: str) -> "SpotifyRateLimited | None":
    """What a call to `family` on `client` would raise now, if it's blocked; None for a
    client that doesn't keep rate limits (a test double)."""
    check = getattr(client, "rate_limit", None)
    return check(family) if callable(check) else None


def _retry_after(response: httpx.Response) -> float:
    try:
        return max(1.0, float(response.headers.get("Retry-After", "")))
    except ValueError:
        return float(DEFAULT_RETRY_AFTER_S)


def _hours(seconds: float) -> str:
    return f"{seconds / 3600:.1f} h" if seconds >= 3600 else f"{max(1, round(seconds / 60))} min" \
        if seconds >= 60 else f"{seconds:.0f} s"


def _error(response: httpx.Response) -> SpotifyError:
    try:
        err = response.json().get("error") or {}
    except (ValueError, AttributeError):
        err = {}
    reason = err.get("reason") if isinstance(err, dict) else None
    message = str(err.get("message") or "") if isinstance(err, dict) else ""
    status = response.status_code
    if status == 403 and reason == "PREMIUM_REQUIRED":
        return SpotifyError("Spotify needs Premium for that.", status)
    if status == 403 and "scope" in message.lower():  # "Insufficient client scope"
        return SpotifyError(NEED_SCOPE, status)
    if status == 403:
        return SpotifyError("Spotify won't let me play that one.", status)
    if status == 404 and reason == "NO_ACTIVE_DEVICE":
        return SpotifyError("Riff isn't showing up on Spotify.", status)
    if status == 404:
        return SpotifyError("Spotify couldn't find that.", status)
    return SpotifyError(f"Spotify had a problem ({status}).", status)


class Spotify:
    def __init__(self, tokens: TokenStore, http: httpx.Client | None = None,
                 sleep=time.sleep, limits_path: Path | None = LIMITS_PATH, clock=time.time):
        """`limits_path`: where rate-limit blocks are kept across restarts (None: memory
        only); `clock`: time.time-like, for the blocks and the playlist list."""
        self._tokens = tokens
        self._http = http or httpx.Client(base_url=API, timeout=8.0)
        self._sleep = sleep
        self._clock = clock
        self._limits_path = Path(limits_path) if limits_path is not None else None
        self._lock = threading.Lock()
        self._blocked: dict[str, float] = self._load_limits()  # family -> until
        self._albums: tuple[float, list[dict]] | None = None  # (fetched at, his saved albums)
        self._lists: tuple[float, list[dict]] | None = None  # (fetched at, his playlists)
        self._lists_gen = 0  # bumped by forget_playlists(): a fetch out then isn't kept
        self._made: dict[str, tuple[float, dict]] = {}  # id -> (made at, entry) not listed yet
        self._user_id: str | None = None
        # Which playlist-create path works on this account ("/me/playlists", else the
        # older "/users/{id}/playlists"), learned on the first create; logged for live checks
        self.create_endpoint: str | None = None
        self._legacy_remove = False  # DELETE .../items wanted the old {"tracks": [...]} body

    # rate limits

    def _load_limits(self) -> dict[str, float]:
        if self._limits_path is None:
            return {}
        now = self._clock()
        blocked = self._read_limits(now)
        for f, until in blocked.items():
            print(f"[music] Spotify rate limit on {f} still on from before: no {f} calls "
                  f"until {_until_said(until, now)} ({_hours(until - now)})", flush=True)
        return blocked

    def _read_limits(self, now: float) -> dict[str, float]:
        """The blocks on file still on at `now` ({} for a missing or unreadable file)."""
        try:
            data = json.loads(self._limits_path.read_text())
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {f: float(u) for f, u in data.items() if f in FAMILIES
                and isinstance(u, (int, float)) and not isinstance(u, bool) and u > now}

    def _save_limits(self) -> None:
        """With the lock held. Merges what's on file (another process's blocks: the later
        end per family, ended ones dropped) into memory, then writes atomically. A write
        that fails leaves the blocks in memory only."""
        if self._limits_path is None:
            return
        now = self._clock()
        for f, until in self._read_limits(now).items():
            self._blocked[f] = max(until, self._blocked.get(f, 0.0))
        self._blocked = {f: u for f, u in self._blocked.items() if u > now}
        try:
            self._limits_path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self._limits_path.parent, prefix=".spotify_limits-")
            try:
                with os.fdopen(fd, "w") as f:
                    json.dump(self._blocked, f)
                os.replace(tmp, self._limits_path)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
        except OSError as e:
            print(f"[music] couldn't save the Spotify rate limit: {e}", flush=True)

    def rate_limit(self, family: str) -> SpotifyRateLimited | None:
        """The error a call to `family` would raise now, or None if it isn't blocked."""
        now = self._clock()
        with self._lock:
            until = self._blocked.get(family)
            if until is not None and until <= now:
                del self._blocked[family]
                until = None
        return None if until is None else SpotifyRateLimited(until, family, now=now)

    def _limited(self, fam: str, response: httpx.Response) -> SpotifyRateLimited:
        """A 429: block `fam` until its Retry-After, said once on the console."""
        now = self._clock()
        until = now + _retry_after(response)
        try:
            reason = ((response.json() or {}).get("error") or {}).get("reason") or ""
        except (ValueError, AttributeError):
            reason = ""
        with self._lock:
            known = self._blocked.get(fam)
            new = known is None or known <= now
            self._blocked[fam] = max(until, known or 0.0)
            self._save_limits()
            until = self._blocked.get(fam, until)
        if new:
            print(f"[music] Spotify rate limit on {fam}{f' ({reason})' if reason else ''}: "
                  f"no {fam} calls until {_until_said(until, now)} ({_hours(until - now)})",
                  flush=True)
        return SpotifyRateLimited(until, fam, now=now)

    def _request(self, method: str, path: str, retry: bool = True, **kwargs) -> dict | None:
        """`retry=False`: no second try after a 5xx (a 401 still refreshes the token)."""
        fam = family(path)
        if (blocked := self.rate_limit(fam)) is not None:
            raise blocked
        refreshed, retried = False, not retry
        while True:
            headers = {"Authorization": f"Bearer {self._tokens.access_token()}"}
            try:
                r = self._http.request(method, path, headers=headers, **kwargs)
            except httpx.TransportError:
                raise SpotifyError("I can't reach Spotify right now.") from None
            if r.status_code == 401 and not refreshed:
                refreshed = True
                self._tokens.invalidate()
                continue
            # Spotify's player API has the odd transient 502. Only calls that set something
            # are tried again: a POST (make a playlist, add a song, queue one) may have
            # happened anyway, and twice would be a second playlist or a duplicate song
            if r.status_code in (500, 502, 503, 504) and not retried and method != "POST":
                retried = True
                self._sleep(1.0)
                continue
            if r.status_code == 401:
                self._tokens.forget()  # pick up a new login without a restart
                raise SpotifyAuthError("Spotify logged me out. Run appy spotify-login again.")
            if r.status_code == 429:
                raise self._limited(fam, r)
            if r.status_code >= 400:
                raise _error(r)
            if r.status_code == 204 or not r.content:
                return None
            try:
                return r.json()
            except ValueError:
                return None

    @staticmethod
    def _device(device_id: str | None) -> dict:
        return {"device_id": device_id} if device_id else {}

    def search(self, query: str, kind: str, limit: int = 5) -> list[dict]:
        if kind not in SEARCH_KINDS:
            raise ValueError(f"unknown search kind: {kind}")
        body = self._request("GET", "/search", params={"q": query, "type": kind, "limit": limit})
        items = ((body or {}).get(f"{kind}s") or {}).get("items") or []
        out = []
        for item in items:
            if not item:  # Spotify sometimes returns nulls in playlist results
                continue
            hit = {"name": item.get("name", ""), "uri": item.get("uri", "")}
            if kind in ("track", "album"):
                artists = item.get("artists") or []
                hit["artist"] = artists[0].get("name", "") if artists else ""
            if kind == "track":  # every one, featured too ("Timber": Pitbull, Kesha)
                hit["artists"] = [a.get("name", "") for a in artists if a and a.get("name")]
            if kind == "track" and (item.get("album") or {}).get("uri"):
                hit["album_uri"] = item["album"]["uri"]
            elif kind == "playlist":
                hit["owner"] = (item.get("owner") or {}).get("display_name", "")
            elif kind == "artist" and isinstance(item.get("popularity"), int):
                hit["popularity"] = item["popularity"]  # 0-100; not every app gets it
            out.append(hit)
        return out

    def my_albums(self) -> list[dict]:
        """His saved albums as {name, artist, uri}, newest first; asked for at most every
        ALBUMS_TTL_S. A failed fetch isn't kept."""
        with self._lock:
            cached = self._albums
        if cached is not None and self._clock() - cached[0] < ALBUMS_TTL_S:
            return [dict(a) for a in cached[1]]
        fetched_at, out = self._clock(), []
        while True:
            body = self._request("GET", "/me/albums", params={"limit": 50, "offset": len(out)}) or {}
            items = body.get("items") or []
            for item in items:
                album = (item or {}).get("album") or {}
                artists = album.get("artists") or []
                out.append({"name": album.get("name") or "", "uri": album.get("uri") or "",
                            "artist": (artists[0].get("name") or "") if artists else ""})
            if not items or not body.get("next"):
                break
        out = [a for a in out if a["name"] and a["uri"]]
        with self._lock:
            self._albums = (fetched_at, out)
        return [dict(a) for a in out]

    def my_playlists(self) -> list[dict]:
        """His playlists as {name, uri} (from the shared list)."""
        return [{"name": p["name"], "uri": p["uri"]} for p in self.my_playlists_full()]

    def my_playlists_full(self) -> list[dict]:
        """His playlists (all pages) as {id, name, uri, owner_id, description}: one list
        for PLAYLISTS_TTL_S, a copy for each caller. A failed fetch isn't kept."""
        with self._lock:
            gen, cached = self._lists_gen, self._lists
            if cached is not None and self._clock() - cached[0] < PLAYLISTS_TTL_S:
                return self._with_made(cached[1])
        fetched_at = self._clock()
        out = self._fetch_playlists()
        with self._lock:
            listed = {p["id"] for p in out}
            self._made = {i: m for i, m in self._made.items()
                          if i not in listed and fetched_at - m[0] < MADE_KEEP_S}
            if self._lists_gen == gen:
                self._lists = (fetched_at, out)
            return self._with_made(out)

    def _with_made(self, lists: list[dict]) -> list[dict]:
        """With the lock held: copies of `lists`, the ones Appy made that it lacks first."""
        listed = {p["id"] for p in lists}
        made = [dict(m[1]) for i, m in sorted(self._made.items(), key=lambda im: -im[1][0])
                if i not in listed]
        return made + [dict(p) for p in lists]

    def forget_playlists(self) -> None:
        """The next my_playlists_full asks Spotify (one was made or deleted elsewhere)."""
        with self._lock:
            self._lists_gen += 1
            self._lists = None

    def _fetch_playlists(self) -> list[dict]:
        out: list[dict] = []
        url, params = "/me/playlists", {"limit": 50}
        while url:
            body = self._request("GET", url, params=params) or {}
            out += [{"id": p.get("id", ""), "name": p.get("name", ""), "uri": p.get("uri", ""),
                     "owner_id": (p.get("owner") or {}).get("id", ""),
                     "description": p.get("description") or ""}
                    for p in body.get("items") or [] if p]
            url, params = body.get("next"), None
        return out

    @staticmethod
    def _track_summary(t: dict) -> dict | None:
        """A real, playable track as {uri, title, artists, album, album_uri}; None for
        nulls, local files and episodes."""
        if not t or t.get("is_local") or t.get("type", "track") != "track" or not t.get("uri"):
            return None
        album = t.get("album") or {}
        return {"uri": t["uri"], "title": t.get("name", ""),
                "artists": [a["name"] for a in t.get("artists") or [] if a and a.get("name")],
                "album": album.get("name", ""), "album_uri": album.get("uri", "")}

    def _track_pages(self, path: str) -> list[dict]:
        out: list[dict] = []
        url, params = path, {"limit": 50}
        while url:
            body = self._request("GET", url, params=params) or {}
            for item in body.get("items") or []:
                # playlists may nest the track under "track" or (newer) "item"
                summary = self._track_summary((item or {}).get("track") or (item or {}).get("item"))
                if summary:
                    out.append(summary)
            url, params = body.get("next"), None
        return out

    def saved_tracks_full(self) -> list[dict]:
        """Every liked song, newest first."""
        return self._track_pages("/me/tracks")

    def playlist_tracks(self, playlist_id: str) -> list[dict]:
        """Every track in a playlist (all pages), skipping null, local and episode items."""
        return self._track_pages(f"/playlists/{playlist_id}/items")

    def liked_tracks(self, limit: int = 100) -> list[str]:
        uris: list[str] = []
        while len(uris) < limit:
            page = min(50, limit - len(uris))
            body = self._request("GET", "/me/tracks",
                                 params={"limit": page, "offset": len(uris)}) or {}
            items = body.get("items") or []
            uris += [i["track"]["uri"] for i in items if i and i.get("track")]
            if not items or not body.get("next"):
                break
        return uris[:limit]

    def music_vocabulary(self, liked: int = 200, artists: int = 30, playlists: int = 10) -> list[str]:
        """Names Whisper should expect: up to `artists` artists of his newest `liked`
        saved tracks (most frequent first), then up to `playlists` playlist names."""
        counts: dict[str, int] = {}
        offset = 0
        while offset < liked:
            body = self._request("GET", "/me/tracks",
                                 params={"limit": min(50, liked - offset), "offset": offset}) or {}
            items = body.get("items") or []
            for item in items:
                for artist in ((item or {}).get("track") or {}).get("artists") or []:
                    if name := artist.get("name"):
                        counts[name] = counts.get(name, 0) + 1
            offset += len(items)
            if not items or not body.get("next"):
                break
        names = sorted(counts, key=lambda n: -counts[n])[:artists]
        lists = [p["name"] for p in self.my_playlists() if p["name"] and p["name"] not in names]
        return names + lists[:playlists]

    def user_id(self) -> str:
        if self._user_id is None:
            self._user_id = (self._request("GET", "/me") or {}).get("id", "")
        return self._user_id

    def devices(self) -> list[dict]:
        body = self._request("GET", "/me/player/devices") or {}
        return [{"id": d.get("id"), "name": d.get("name", ""), "is_active": bool(d.get("is_active"))}
                for d in body.get("devices") or []]

    def play(self, device_id: str | None, context_uri: str | None = None,
             uris: list[str] | None = None, offset_uri: str | None = None,
             timeout: float | None = None, retry: bool = True, position_ms: int = 0) -> None:
        """Play a context (album, playlist, artist; from `offset_uri` if given) or a list
        of tracks. spotifyd can't play bare tracks, so a track goes in its album.
        `position_ms`: how far into the first song to start.
        `timeout` (seconds) and `retry=False` for a caller that must not wait long."""
        if context_uri:
            body = {"context_uri": context_uri}
            if offset_uri:
                body["offset"] = {"uri": offset_uri}
        else:
            body = {"uris": list(uris or [])}
        if position_ms > 0:
            body["position_ms"] = int(position_ms)
        extra = {"timeout": timeout} if timeout is not None else {}
        self._request("PUT", "/me/player/play", params=self._device(device_id), json=body,
                      retry=retry, **extra)

    def queue(self, uri: str, device_id: str | None) -> None:
        self._request("POST", "/me/player/queue", params={"uri": uri, **self._device(device_id)})

    def currently_playing(self, timeout: float | None = None, retry: bool = True) -> dict | None:
        """What Tudor's account is playing on any device: {uri, context_uri, progress_ms,
        title, artist (the first), artists, album, device (its name, "" if unknown),
        is_playing (False: paused there)}, or
        None when nothing is. GET /me/player: currently-playing doesn't say the device.
        `timeout` (seconds) and `retry=False` for a caller with a fallback of its own."""
        extra = {"timeout": timeout} if timeout is not None else {}
        body = self._request("GET", "/me/player", retry=retry, **extra)
        item = (body or {}).get("item")
        if not item or not item.get("uri"):
            return None
        artists = [a.get("name", "") for a in item.get("artists") or [] if a]
        return {"uri": item["uri"], "context_uri": ((body.get("context") or {}).get("uri")) or None,
                "progress_ms": int(body.get("progress_ms") or 0),
                "title": item.get("name", ""), "artist": artists[0] if artists else "",
                "artists": artists, "album": (item.get("album") or {}).get("name", "") or "",
                "album_uri": (item.get("album") or {}).get("uri", "") or "",
                "device": (body.get("device") or {}).get("name", "") or "",
                "is_playing": bool(body.get("is_playing"))}

    def album_tracks(self, album_uri: str) -> list[dict]:
        """The songs on an album (its first 50), in order: [{uri, title, artists}]."""
        body = self._request("GET", f"/albums/{album_uri.rsplit(':', 1)[-1]}/tracks", params={"limit": 50})
        return [{"uri": t["uri"], "title": t.get("name", ""),
                 "artists": [a.get("name", "") for a in t.get("artists") or [] if a]}
                for t in (body or {}).get("items") or [] if t and t.get("uri")]

    # playlists (Spotify moved these from /tracks to /items; /tracks now 403s)

    def granted_scopes(self) -> set[str]:
        return self._tokens.granted_scopes()

    def missing_scopes(self) -> set[str]:
        return self._tokens.missing_scopes()

    def create_playlist(self, name: str, description: str, public: bool = False) -> dict:
        """A new playlist of Tudor's: {id, uri}. POST /me/playlists, or, if this account
        doesn't have that (404/405), POST /users/{id}/playlists; the one that worked is
        used from then on (`create_endpoint`)."""
        body = {"name": name, "description": description, "public": bool(public)}
        path = self.create_endpoint or "/me/playlists"
        try:
            try:
                made = self._request("POST", path, json=body)
            except SpotifyError as e:
                if self.create_endpoint or e.status not in (404, 405):
                    raise
                path = f"/users/{self.user_id()}/playlists"
                made = self._request("POST", path, json=body)
        except BaseException:  # even a failed POST may have made it: ask Spotify next time
            self.forget_playlists()
            raise
        if self.create_endpoint != path:
            self.create_endpoint = path
            print(f"[music] playlists are created with POST {path}", flush=True)
        if not (made or {}).get("id") or not made.get("uri"):
            self.forget_playlists()
            raise SpotifyError("Spotify didn't make the playlist.")
        self._listed_made(made, name, description)
        return {"id": made["id"], "uri": made["uri"]}

    def _listed_made(self, made: dict, name: str, description: str) -> None:
        """Put a playlist just made into the shared list (Spotify's own lags behind)."""
        owner = (made.get("owner") or {}).get("id") or ""
        if not owner:
            try:
                owner = self.user_id()
            except SpotifyError:
                owner = ""
        entry = {"id": made["id"], "name": made.get("name") or name, "uri": made["uri"],
                 "owner_id": owner, "description": made.get("description") or description}
        with self._lock:
            self._made[made["id"]] = (self._clock(), entry)

    def unfollow_playlist(self, playlist_id: str) -> None:
        """Take it off his library (for his own playlist, that's deleting it)."""
        try:
            self._request("DELETE", f"/playlists/{playlist_id}/followers")
        finally:
            with self._lock:
                self._made.pop(playlist_id, None)
            self.forget_playlists()

    def add_to_playlist(self, playlist_id: str, uris: list[str], position: int | None = None) -> None:
        """Add at the end, or from `position` (0 is first) when given."""
        uris = list(uris)
        for i in range(0, len(uris), PLAYLIST_BATCH):
            body = {"uris": uris[i:i + PLAYLIST_BATCH]}
            if position is not None:
                body["position"] = position + i
            self._request("POST", f"/playlists/{playlist_id}/items", json=body)

    @staticmethod
    def _remove_body(uris: list[str], legacy: bool) -> dict:
        """DELETE /playlists/{id}/items takes {"items": [{"uri": ...}]}; the retired
        /tracks endpoint took {"tracks": [...]}, kept in case /items still wants it."""
        return {"tracks" if legacy else "items": [{"uri": u} for u in uris]}

    def remove_from_playlist(self, playlist_id: str, uris: list[str]) -> None:
        """Remove every copy of each URI."""
        uris = list(uris)
        for i in range(0, len(uris), PLAYLIST_BATCH):
            batch = uris[i:i + PLAYLIST_BATCH]
            path = f"/playlists/{playlist_id}/items"
            try:
                self._request("DELETE", path, json=self._remove_body(batch, self._legacy_remove))
            except SpotifyError as e:
                if self._legacy_remove or e.status != 400:
                    raise
                self._request("DELETE", path, json=self._remove_body(batch, True))
                self._legacy_remove = True
                print("[music] playlist removes use the old {\"tracks\": ...} body", flush=True)

    def replace_playlist(self, playlist_id: str, uris: list[str]) -> None:
        """Make the playlist exactly `uris` (in order); [] empties it."""
        uris = list(uris)
        self._request("PUT", f"/playlists/{playlist_id}/items", json={"uris": uris[:PLAYLIST_BATCH]})
        self.add_to_playlist(playlist_id, uris[PLAYLIST_BATCH:])

    def shuffle(self, on: bool, device_id: str | None) -> None:
        self._request("PUT", "/me/player/shuffle",
                      params={"state": "true" if on else "false", **self._device(device_id)})
