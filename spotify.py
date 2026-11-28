"""Spotify Web API as Tudor: search, his playlists and liked songs, and starting playback
on Riff. Transport (pause/skip/volume) doesn't come through here; that's riff.py.

Every error is a SpotifyError (or SpotifyAuthError) whose message is one sentence Appy
can say. Results carry Spotify URIs for dj.py, which keeps them out of what the LLM sees.
"""
import time

import httpx

from spotify_auth import NEED_SCOPE, SpotifyAuthError, TokenStore

API = "https://api.spotify.com/v1"
SEARCH_KINDS = ("track", "artist", "album", "playlist")
PLAYLIST_BATCH = 100  # most URIs one playlist write takes


class SpotifyError(Exception):
    """A Web API call failed; the message is fit to say out loud. `status` is the HTTP
    status when Spotify answered (None for a network failure)."""

    def __init__(self, message: str = "", status: int | None = None):
        super().__init__(message)
        self.status = status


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
    if status == 429:
        return SpotifyError("Spotify's rate-limiting me, try again in a moment.", status)
    return SpotifyError(f"Spotify had a problem ({status}).", status)


class Spotify:
    def __init__(self, tokens: TokenStore, http: httpx.Client | None = None,
                 sleep=time.sleep):
        self._tokens = tokens
        self._http = http or httpx.Client(base_url=API, timeout=8.0)
        self._sleep = sleep
        self._user_id: str | None = None
        # Which playlist-create path works on this account ("/me/playlists", else the
        # older "/users/{id}/playlists"), learned on the first create; logged for live checks
        self.create_endpoint: str | None = None
        self._legacy_remove = False  # DELETE .../items wanted the old {"tracks": [...]} body

    def _request(self, method: str, path: str, retry: bool = True, **kwargs) -> dict | None:
        """`retry=False`: no second try after a 5xx (a 401 still refreshes the token)."""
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
            out.append(hit)
        return out

    def my_playlists(self) -> list[dict]:
        out: list[dict] = []
        url, params = "/me/playlists", {"limit": 50}
        while url:
            body = self._request("GET", url, params=params) or {}
            out += [{"name": p.get("name", ""), "uri": p.get("uri", "")}
                    for p in body.get("items") or [] if p]
            url, params = body.get("next"), None
        return out

    def my_playlists_full(self) -> list[dict]:
        """Like my_playlists, plus what the taste index needs: id, owner, description."""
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
             uris: list[str] | None = None, offset_uri: str | None = None) -> None:
        """Play a context (album, playlist, artist; from `offset_uri` if given) or a list
        of tracks. spotifyd can't play bare tracks, so a track goes in its album."""
        if context_uri:
            body = {"context_uri": context_uri}
            if offset_uri:
                body["offset"] = {"uri": offset_uri}
        else:
            body = {"uris": list(uris or [])}
        self._request("PUT", "/me/player/play", params=self._device(device_id), json=body)

    def queue(self, uri: str, device_id: str | None) -> None:
        self._request("POST", "/me/player/queue", params={"uri": uri, **self._device(device_id)})

    def currently_playing(self, timeout: float | None = None, retry: bool = True) -> dict | None:
        """What Tudor's account is playing on any device: {uri, context_uri, progress_ms,
        title, artist (the first), artists, album, device (its name, "" if unknown)}, or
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
                "device": (body.get("device") or {}).get("name", "") or ""}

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
            made = self._request("POST", path, json=body)
        except SpotifyError as e:
            if self.create_endpoint or e.status not in (404, 405):
                raise
            path = f"/users/{self.user_id()}/playlists"
            made = self._request("POST", path, json=body)
        if self.create_endpoint != path:
            self.create_endpoint = path
            print(f"[music] playlists are created with POST {path}", flush=True)
        if not (made or {}).get("id") or not made.get("uri"):
            raise SpotifyError("Spotify didn't make the playlist.")
        return {"id": made["id"], "uri": made["uri"]}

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
