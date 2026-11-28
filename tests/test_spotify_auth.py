"""Spotify PKCE login helpers and the refresh-token store."""
import base64
import hashlib
import json
import os
import shutil
import stat
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx

from spotify_auth import (
    REDIRECT_URI,
    SCOPES,
    SpotifyAuthError,
    TokenStore,
    authorize_url,
    pkce_pair,
)


class Recorder:
    """httpx transport answering the token endpoint with scripted responses."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        status, body = self.responses.pop(0)
        return httpx.Response(status, json=body)

    def form(self, i=0) -> dict:
        return {k: v[0] for k, v in parse_qs(self.requests[i].content.decode()).items()}


class PkceTests(unittest.TestCase):
    def test_pkce_challenge_is_s256_of_verifier(self):
        verifier, challenge = pkce_pair()
        self.assertEqual(len(verifier), 64)
        expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        self.assertEqual(challenge, expected.decode().rstrip("="))

    def test_authorize_url_has_scopes_and_redirect(self):
        q = parse_qs(urlparse(authorize_url("cid", "chal", "st8")).query)
        self.assertEqual(q["client_id"], ["cid"])
        self.assertEqual(q["response_type"], ["code"])
        self.assertEqual(q["code_challenge_method"], ["S256"])
        self.assertEqual(q["code_challenge"], ["chal"])
        self.assertEqual(q["state"], ["st8"])
        self.assertEqual(q["redirect_uri"], [REDIRECT_URI])
        self.assertEqual(q["scope"], [SCOPES])
        self.assertEqual(REDIRECT_URI, "http://127.0.0.1:8898/callback")
        self.assertEqual(SCOPES, "user-read-playback-state user-modify-playback-state "
                                 "user-read-currently-playing playlist-read-private "
                                 "user-library-read playlist-modify-private playlist-modify-public")


class TokenStoreTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.path = self.dir / "appy" / "spotify.json"
        self.now = 1_000_000.0

    def store(self, *responses, client_id="cid"):
        self.rec = Recorder(*responses)
        http = httpx.Client(transport=httpx.MockTransport(self.rec))
        return TokenStore(path=self.path, client_id=client_id, http=http, clock=lambda: self.now)

    def write(self, **tokens):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(tokens))

    def test_fresh_token_is_used_without_a_request(self):
        self.write(access_token="A", refresh_token="R", expires_at=self.now + 3600)
        store = self.store()
        self.assertEqual(store.access_token(), "A")
        self.assertEqual(self.rec.requests, [])

    def test_refreshes_when_expired_and_keeps_old_refresh_token(self):
        self.write(access_token="old", refresh_token="R", expires_at=self.now + 30)
        store = self.store((200, {"access_token": "new", "expires_in": 3600}))
        self.assertEqual(store.access_token(), "new")
        form = self.rec.form()
        self.assertEqual(form["grant_type"], "refresh_token")
        self.assertEqual(form["refresh_token"], "R")
        self.assertEqual(form["client_id"], "cid")
        saved = json.loads(self.path.read_text())
        self.assertEqual(saved["refresh_token"], "R")
        self.assertEqual(saved["expires_at"], self.now + 3600)
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)

    def test_saves_rotated_refresh_token(self):
        self.write(access_token="old", refresh_token="R", expires_at=0)
        store = self.store((200, {"access_token": "new", "refresh_token": "R2", "expires_in": 3600}))
        store.access_token()
        self.assertEqual(json.loads(self.path.read_text())["refresh_token"], "R2")

    def test_invalidate_forces_refresh(self):
        self.write(access_token="A", refresh_token="R", expires_at=self.now + 3600)
        store = self.store((200, {"access_token": "B", "expires_in": 3600}))
        store.invalidate()
        self.assertEqual(store.access_token(), "B")

    def test_revoked_refresh_raises_and_keeps_file(self):
        self.write(access_token="old", refresh_token="R", expires_at=0)
        before = self.path.read_bytes()
        store = self.store((400, {"error": "invalid_grant"}))
        with self.assertRaises(SpotifyAuthError) as ctx:
            store.access_token()
        self.assertIn("spotify-login", str(ctx.exception))
        self.assertEqual(self.path.read_bytes(), before)

    def test_new_login_works_without_restart(self):
        self.write(access_token="old", refresh_token="R", expires_at=0)
        store = self.store((400, {"error": "invalid_grant"}))
        with self.assertRaises(SpotifyAuthError):
            store.access_token()
        # Tudor runs `appy spotify-login`, which writes a fresh token file
        self.write(access_token="fresh", refresh_token="R2", expires_at=self.now + 3600)
        self.assertEqual(store.access_token(), "fresh")

    def test_bad_refresh_response_is_an_auth_error(self):
        self.write(access_token="old", refresh_token="R", expires_at=0)
        store = self.store((200, {"unexpected": True}))
        with self.assertRaises(SpotifyAuthError):
            store.access_token()

    def test_no_client_id_raises(self):
        self.write(access_token="A", refresh_token="R", expires_at=0)
        with self.assertRaises(SpotifyAuthError):
            self.store(client_id="").access_token()

    def test_no_file_raises(self):
        with self.assertRaises(SpotifyAuthError) as ctx:
            self.store().access_token()
        self.assertIn("spotify-login", str(ctx.exception))

    def test_save_creates_private_file(self):
        store = self.store()
        store.save({"access_token": "A", "refresh_token": "R", "expires_in": 3600})
        self.assertEqual(json.loads(self.path.read_text()),
                         {"access_token": "A", "refresh_token": "R", "expires_at": self.now + 3600})
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)


    def test_missing_scopes_detected(self):
        old = ("user-read-playback-state user-modify-playback-state user-read-currently-playing "
               "playlist-read-private user-library-read")
        store = self.store()
        store.save({"access_token": "A", "refresh_token": "R", "expires_in": 3600, "scope": old})
        self.assertEqual(store.granted_scopes(), set(old.split()))
        self.assertEqual(store.missing_scopes(), {"playlist-modify-private", "playlist-modify-public"})
        store.save({"access_token": "B", "expires_in": 3600, "scope": SCOPES})
        self.assertEqual(store.missing_scopes(), set())
        # what's on disk is what a restart sees
        self.assertEqual(TokenStore(path=self.path, client_id="cid").missing_scopes(), set())

    def test_refresh_without_a_scope_keeps_the_old_one(self):
        self.write(access_token="old", refresh_token="R", expires_at=0, scope=SCOPES)
        store = self.store((200, {"access_token": "new", "expires_in": 3600}))
        store.access_token()
        self.assertEqual(store.missing_scopes(), set())
        self.assertEqual(json.loads(self.path.read_text())["scope"], SCOPES)

    def test_refresh_reports_the_real_scope(self):
        self.write(access_token="old", refresh_token="R", expires_at=0)  # a login from before scopes were kept
        store = self.store((200, {"access_token": "new", "expires_in": 3600,
                                  "scope": "user-library-read playlist-modify-private"}))
        self.assertIn("playlist-modify-public", store.missing_scopes())  # unknown: assume missing
        store.access_token()
        self.assertEqual(store.granted_scopes(), {"user-library-read", "playlist-modify-private"})

    def test_a_new_login_is_seen_while_running(self):
        # Finding 1: Appy is running with the old login; Tudor runs appy spotify-login
        old = "user-library-read"
        self.write(access_token="A1", refresh_token="R1", expires_at=self.now + 3600, scope=old)
        store = self.store()
        self.assertEqual(store.access_token(), "A1")
        self.assertIn("playlist-modify-private", store.missing_scopes())
        self.write(access_token="A2", refresh_token="R2", expires_at=self.now + 3600, scope=SCOPES)
        self.assertEqual(store.missing_scopes(), set())
        self.assertEqual(store.access_token(), "A2")
        self.assertEqual(self.rec.requests, [])

    def test_an_expired_token_uses_a_newer_login_on_disk(self):
        self.write(access_token="A1", refresh_token="R1", expires_at=self.now + 3600, scope=SCOPES)
        store = self.store()
        store.access_token()
        self.now += 7200  # A1 expired; meanwhile a new login landed
        self.write(access_token="A2", refresh_token="R2", expires_at=self.now + 3600, scope=SCOPES)
        self.assertEqual(store.access_token(), "A2")
        self.assertEqual(self.rec.requests, [])

    def test_a_refresh_never_writes_over_a_newer_login(self):
        self.write(access_token="A1", refresh_token="R1", expires_at=0, scope="user-library-read")
        requests = []

        def token_endpoint(request):
            requests.append(request)
            if len(requests) == 1:  # the new login lands while the old refresh is in flight
                self.write(access_token="A2", refresh_token="R2", expires_at=self.now + 3600, scope=SCOPES)
            return httpx.Response(200, json={"access_token": "A1b", "expires_in": 3600})

        http = httpx.Client(transport=httpx.MockTransport(token_endpoint))
        store = TokenStore(path=self.path, client_id="cid", http=http, clock=lambda: self.now)
        self.assertEqual(store.access_token(), "A2")
        saved = json.loads(self.path.read_text())
        self.assertEqual((saved["access_token"], saved["refresh_token"], saved["scope"]), ("A2", "R2", SCOPES))
        self.assertEqual(store.missing_scopes(), set())
        self.assertEqual(len(requests), 1)

    def test_no_login_means_every_scope_is_missing(self):
        self.assertEqual(self.store().missing_scopes(), set(SCOPES.split()))

    def test_threads_on_an_expired_token_refresh_once(self):
        """The watcher, discovery's searches, a fill and the turn can all ask at once: one
        refresh with the stored refresh token, the others reuse its new token."""
        self.write(access_token="old", refresh_token="R", expires_at=0, scope=SCOPES)
        requests, lock = [], threading.Lock()

        def token_endpoint(request):
            with lock:
                requests.append(request)
                n = len(requests)
            time.sleep(0.05)  # in flight long enough for the others to arrive
            return httpx.Response(200, json={"access_token": f"new{n}", "refresh_token": f"R{n}",
                                             "expires_in": 3600})

        http = httpx.Client(transport=httpx.MockTransport(token_endpoint))
        store = TokenStore(path=self.path, client_id="cid", http=http, clock=lambda: self.now)
        start, got = threading.Barrier(8), []

        def ask():
            start.wait()
            got.append(store.access_token())
        threads = [threading.Thread(target=ask) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(5)
        self.assertEqual(len(requests), 1)
        self.assertEqual(got, ["new1"] * 8)
        self.assertEqual(json.loads(self.path.read_text())["refresh_token"], "R1")


class LoginTests(unittest.TestCase):
    """`appy spotify-login` re-runs the Web API login when the stored one lacks a scope."""

    def run_main(self, works=True, missing=(), player_logged_in=False):
        import spotify_login

        runs = []

        class Store:
            def __init__(self, client_id=None):
                pass

            def access_token(self):
                if not works:
                    raise SpotifyAuthError("nope")
                return "A"

            def missing_scopes(self):
                return set(missing)

        class Player:
            binary = "spotifyd"

            def logged_in(self):
                return player_logged_in

            def authenticate(self):
                runs.append("spotifyd")
                return True

        patches = {"TokenStore": Store, "BackgroundPlayer": Player,
                   "web_api_login": lambda cid: runs.append(cid) or 0,
                   "load_dotenv": lambda *a, **k: None}
        saved = {k: getattr(spotify_login, k) for k in patches}
        old_env = os.environ.get("SPOTIFY_CLIENT_ID")
        os.environ["SPOTIFY_CLIENT_ID"] = "cid"
        try:
            for k, v in patches.items():
                setattr(spotify_login, k, v)
            import contextlib
            import io
            with contextlib.redirect_stdout(io.StringIO()) as out:
                code = spotify_login.main()
        finally:
            for k, v in saved.items():
                setattr(spotify_login, k, v)
            if old_env is None:
                os.environ.pop("SPOTIFY_CLIENT_ID", None)
            else:
                os.environ["SPOTIFY_CLIENT_ID"] = old_env
        return code, runs, out.getvalue()

    def test_skips_when_logged_in_with_every_scope(self):
        code, runs, out = self.run_main()
        self.assertEqual((code, runs), (0, ["spotifyd"]))
        self.assertIn("already logged in", out)

    def test_reruns_when_a_scope_is_missing(self):
        code, runs, out = self.run_main(missing={"playlist-modify-private"})
        self.assertEqual((code, runs), (0, ["cid", "spotifyd"]))
        self.assertIn("permission", out)

    def test_runs_when_not_logged_in(self):
        self.assertEqual(self.run_main(works=False)[:2], (0, ["cid", "spotifyd"]))

    def test_new_scope_asks_only_once_when_spotifyd_is_logged_in(self):
        # Ruling R2: re-running for a permission mustn't make him approve spotifyd again
        code, runs, out = self.run_main(missing={"playlist-modify-private"}, player_logged_in=True)
        self.assertEqual((code, runs), (0, ["cid"]))
        self.assertIn("background player: already logged in", out)

    def test_everything_logged_in_asks_nothing(self):
        code, runs, _ = self.run_main(player_logged_in=True)
        self.assertEqual((code, runs), (0, []))


if __name__ == "__main__":
    unittest.main()
