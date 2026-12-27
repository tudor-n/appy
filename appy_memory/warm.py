"""Keeps the start of Appy's prompt in the model's cache, so his first word doesn't wait for it.

Appy hands over what's the same at every launch (his system message and his tools, never his memory:
something forgotten can't live on here). After work that may have pushed it out of the cache, it's
sent to the model once with a one-token answer. Only while nobody is talking to him, never two at
once, and dropped the moment he says he's starting.
"""
from __future__ import annotations

import contextlib
import http.client
import json
import os
import socket
import threading
import time
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlsplit

import httpx

EVERY_S = 1800.0
CHECK_S = 60.0
RETRY_S = 300.0
TIMEOUT_S = 180.0
MAX_BYTES = 256 * 1024


class Cancelled(Exception):
    """He started talking: the request was dropped."""


class Warmer:
    def __init__(self, path: Path, send: Callable[[dict, threading.Event], None], loaded: Callable[[], bool],
                 idle_seconds: float = 120, last_activity: Callable[[], float] = lambda: 0.0,
                 clock: Callable[[], float] = time.time, every_s: float = EVERY_S, check_s: float = CHECK_S):
        self.path, self._send, self._loaded = Path(path), send, loaded
        self.idle_seconds, self.last_activity, self.clock = idle_seconds, last_activity, clock
        self.every_s, self.check_s = every_s, check_s
        self._lock = threading.Lock()       # the copy and what's due
        self._running = threading.Lock()    # one request at a time
        self._cancel: Optional[threading.Event] = None
        self._stop = threading.Event()
        self._body = self._load()
        self._why = "the service started" if self._body else ""  # why one is due ("": none is)
        self._sent_at: Optional[float] = None
        self._not_before = 0.0
        self._was_loaded: Optional[bool] = None

    # -- the copy ---------------------------------------------------------------------------

    def _load(self) -> Optional[dict]:
        try:
            body = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        fine = (isinstance(body, dict) and isinstance(body.get("model"), str)
                and isinstance(body.get("system"), str) and isinstance(body.get("tools"), list))
        return body if fine else None

    def keep(self, body: dict) -> bool:
        """The fixed part from now on. He has just read it himself, so nothing is due. False: it's
        the one there was."""
        body = {k: body[k] for k in ("model", "system", "tools")}
        with self._lock:
            self._sent_at, self._why = self.clock(), ""
            if body == self._body:
                return False
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.unlink(missing_ok=True)
            with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
                json.dump(body, f, ensure_ascii=False)
            tmp.replace(self.path)
            self._body = body
            return True

    # -- when -------------------------------------------------------------------------------

    def ask(self, why: str = "after a pass") -> None:
        """Other work went through the model: send it at the next quiet moment."""
        with self._lock:
            self._why = self._why or why

    def cancel(self) -> None:
        cancel = self._cancel
        if cancel:
            cancel.set()

    def run_once(self) -> bool:
        """Sends it if it's due and he's quiet. True if it went through."""
        now = self.clock()
        if self._body is None or now < self._not_before or now - self.last_activity() < self.idle_seconds:
            return False
        if not self._running.acquire(blocking=False):
            return False
        try:
            loaded = self._loaded()
            with self._lock:
                if loaded and self._was_loaded is False:
                    self._why = "the model was loaded again"
                self._was_loaded = loaded
                if not self._why and (self._sent_at is None or now - self._sent_at >= self.every_s):
                    self._why = "it's been a while"
                why, body = self._why, self._body
            if not loaded or not why:  # sending it would load the model, and that isn't ours to do
                return False
            self._cancel = cancel = threading.Event()
            if self.clock() - self.last_activity() < self.idle_seconds:  # he started in between
                return False
            try:
                self._send({"model": body["model"],
                            "messages": [{"role": "system", "content": body["system"]},
                                         {"role": "user", "content": "."}],
                            "tools": body["tools"], "max_tokens": 1, "reasoning_effort": "none"}, cancel)
            except Cancelled:
                print("[warm] dropped: Appy is starting", flush=True)
                return False
            except Exception as exc:  # the server away, a refusal: later again
                self._not_before = now + RETRY_S
                print(f"[warm] failed: {type(exc).__name__}: {str(exc)[:160]}", flush=True)
                return False
            finally:
                self._cancel = None
            with self._lock:
                self._sent_at = self.clock()
                if self._why == why:
                    self._why = ""
            print(f"[warm] {self.clock() - now:.1f} s ({why})", flush=True)
            return True
        finally:
            self._running.release()

    # -- background -------------------------------------------------------------------------

    def start(self) -> None:
        threading.Thread(target=self._loop, name="warm", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        self.cancel()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception as exc:  # never let the thread die
                print(f"[warm] {type(exc).__name__}: {exc}", flush=True)
            self._stop.wait(self.check_s)


class LMStudio:
    """`send` and `loaded` against LM Studio."""

    def __init__(self, base_url: str, model: str, api_key: str = ""):
        self.model = model
        self.base = base_url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}

    def loaded(self) -> bool:
        """Its own API says which models are in memory."""
        root = self.base[:-3] if self.base.endswith("/v1") else self.base
        try:
            r = httpx.get(f"{root}/api/v0/models", headers=self.headers, timeout=5.0)
            r.raise_for_status()
            return any(m.get("state") == "loaded" and m.get("type") != "embeddings" for m in r.json()["data"])
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
            return False

    def send(self, body: dict, cancelled: threading.Event) -> None:
        """Dropped by shutting the socket, so that it works before the server's first byte too: it
        sends nothing until it has read the whole prompt. It stops reading when he hangs up."""
        url = urlsplit(self.base)
        kind = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
        conn = kind(url.hostname, url.port, timeout=TIMEOUT_S)
        done = threading.Event()

        def watch():
            while not done.wait(0.05):
                if cancelled.is_set():
                    with contextlib.suppress(OSError, AttributeError):
                        conn.sock.shutdown(socket.SHUT_RDWR)
                    return
        try:
            conn.connect()
            threading.Thread(target=watch, name="warm-watch", daemon=True).start()
            conn.request("POST", f"{url.path}/chat/completions", json.dumps({**body, "stream": True}).encode("utf-8"),
                         {"Content-Type": "application/json", **self.headers})
            r = conn.getresponse()
            said = r.read()
        except (OSError, http.client.HTTPException):
            if cancelled.is_set():
                raise Cancelled() from None
            raise
        finally:
            done.set()
            conn.close()
        if cancelled.is_set():
            raise Cancelled()
        if r.status >= 400:
            raise RuntimeError(f"HTTP {r.status}: {said[:160]!r}")
