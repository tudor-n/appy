"""Appy's loopback endpoint for Claude Code (4.5 piece 3a): bin/appy-hook posts here.

    POST /api/claude/event   a hook's payload (Sessions.event)
    POST /api/claude/usage   {"rate_limits": …, "session_id": …} from the status line

127.0.0.1 only (APPY_CLAUDE_PORT, default 8004), and on top of that it refuses: a peer that
isn't loopback, a Host that isn't an IP address or localhost (DNS rebinding), any request with an
Origin (only a browser sends one; appy-hook never does) and a body that isn't JSON. So a web page
can neither read from it nor post to it. A body needs a Content-Length (411 without, 400 when it's
negative, 413 past BODY_MAX), and a connection that stalls is dropped after HANDLER_TIMEOUT_S.
"""
from __future__ import annotations

import ipaddress
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

PORT = 8004
BODY_MAX = 64 * 1024
HANDLER_TIMEOUT_S = 5  # a request that stalls this long (headers or body) is dropped
ROUTES = ("/api/claude/event", "/api/claude/usage")


def _is_loopback(peer: str) -> bool:
    try:
        return ipaddress.ip_address(peer).is_loopback
    except ValueError:
        return False


def _host_ok(host: str) -> bool:
    host = (host or "").strip()
    if host.startswith("["):
        name = host[1:host.find("]")] if "]" in host else host
    else:
        name = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
    if name == "localhost":
        return True
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return False


def guard(method: str, path: str, peer: str, host: str, origin: str | None,
          content_type: str | None) -> tuple[int, str] | None:
    """(status, message) to refuse the request with, or None to let it through."""
    if not _is_loopback(peer) or not _host_ok(host) or origin is not None:
        return 403, "forbidden"
    if method != "POST":
        return 405, "POST only"
    if (content_type or "").split(";")[0].strip().lower() != "application/json":
        return 415, "send JSON"
    return None


class _Handler(BaseHTTPRequestHandler):
    server_version = "AppyClaude"
    timeout = HANDLER_TIMEOUT_S
    on_event: Callable[[dict], object] | None = None
    on_usage: Callable[[dict], object] | None = None

    def log_message(self, fmt, *args):  # quiet: the status line posts all the time
        pass

    def _json(self, status: int, data) -> None:
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle(self) -> None:
        refused = guard(self.command, self.path, self.client_address[0],
                        self.headers.get("Host", ""), self.headers.get("Origin"),
                        self.headers.get("Content-Type"))
        if refused:
            return self._json(refused[0], {"error": refused[1]})
        if self.path not in ROUTES:
            return self._json(404, {"error": "not found"})
        raw = self.headers.get("Content-Length")
        if raw is None:
            return self._json(411, {"error": "send a Content-Length"})
        try:
            length = int(raw)
        except ValueError:
            return self._json(400, {"error": "bad Content-Length"})
        if length < 0:
            return self._json(400, {"error": "bad Content-Length"})
        if length > BODY_MAX:
            return self._json(413, {"error": "too big"})
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except (UnicodeDecodeError, ValueError):
            return self._json(400, {"error": "the body isn't JSON"})
        if not isinstance(data, dict):
            return self._json(400, {"error": "the body must be a JSON object"})
        fn = type(self).on_event if self.path == ROUTES[0] else type(self).on_usage
        try:
            fn(data)
        except ValueError as exc:
            return self._json(400, {"error": str(exc)})
        except Exception as exc:
            print(f"[claude] {self.path} failed: {type(exc).__name__}: {exc}")
            return self._json(500, {"error": "something went wrong in Appy"})
        self._json(200, {"ok": True})

    do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = _handle


def serve(on_event: Callable[[dict], object], on_usage: Callable[[dict], object],
          host: str = "127.0.0.1", port: int = PORT,
          timeout: float = HANDLER_TIMEOUT_S) -> ThreadingHTTPServer:
    """Start serving on a daemon thread; `server.shutdown()` stops it. Raises OSError when the
    port is taken (a second Appy)."""
    handler = type("ClaudeHandler", (_Handler,), {"on_event": staticmethod(on_event),
                                                  "on_usage": staticmethod(on_usage),
                                                  "timeout": timeout})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True, name="claude-server").start()
    return server
