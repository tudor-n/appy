"""One request to the model that can be dropped at any moment, also before its first byte: the
server sends nothing until it has read the whole prompt, and it stops reading when we hang up.

Standard library only. The laptop uses it too (quiet_model.py)."""
from __future__ import annotations

import contextlib
import http.client
import json
import socket
import threading
from typing import Optional
from urllib.parse import urlsplit


class Cancelled(Exception):
    """Somebody needed the model: the request was dropped."""


def post(url: str, body: dict, cancelled: threading.Event, api_key: str = "", timeout: float = 180.0) -> bytes:
    """The answer's body. Cancelled if `cancelled` was set before it came, RuntimeError for an HTTP
    error, OSError when the server is away."""
    at = urlsplit(url)
    kind = http.client.HTTPSConnection if at.scheme == "https" else http.client.HTTPConnection
    conn = kind(at.hostname, at.port, timeout=timeout)
    done = threading.Event()
    sock: Optional[socket.socket] = None

    def watch():
        while not done.wait(0.05):
            if cancelled.is_set():
                with contextlib.suppress(OSError):
                    sock.shutdown(socket.SHUT_RDWR)
                return
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    try:
        if cancelled.is_set():
            raise Cancelled()
        conn.connect()
        sock = conn.sock  # http.client forgets it once the answer has begun
        threading.Thread(target=watch, name="hangup", daemon=True).start()
        conn.request("POST", at.path, json.dumps(body, ensure_ascii=False).encode("utf-8"), headers)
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
    return said
