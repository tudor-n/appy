"""The phone's HTTP server (port 8005), bound only to the laptop's Tailscale address.

A stdlib ThreadingHTTPServer, like the tablet's. What a client may reach (guard()):
- Its peer address is on the tailnet (100.64.0.0/10) or is loopback: the LAN and the internet
  are refused even if something else ever exposed the port.
- Its Host is the tailnet IP, the MagicDNS name or its full DNS name (a rebound name is refused).
- Every route but POST /api/phone/pair needs a paired device's bearer token.
- Every POST is JSON, and its Content-Length is checked against the route's cap before reading.
"""
from __future__ import annotations

import ipaddress
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from phone.media import MediaError, b64
from tablet.pairing import PairingError

WAIT_S = 25.0
TAILNET = ipaddress.ip_network("100.64.0.0/10")
# JSON body caps (base64 included), and the decoded caps inside them
BODY_CAPS = {"/api/phone/pair": 4 * 1024, "/api/phone/send": 8_000_000,
             "/api/phone/hear": 2_000_000, "/api/phone/upload": 35_000_000}
PHOTO_MAX, WAV_MAX, UPLOAD_MAX = 6_000_000, 1_000_000, 25_000_000
DRAIN_MAX = 64 * 1024 * 1024
SAVE_FAILED = "Couldn't save it on the laptop."
PROBLEM = "Appy hit a problem."


def _peer_ok(peer: str) -> bool:
    try:
        ip = ipaddress.ip_address(peer)
    except ValueError:
        return False
    return ip.is_loopback or (ip.version == 4 and ip in TAILNET)


def _host_name(host: str) -> str | None:
    """The host without a numeric port, lower-cased; None when it isn't a plain host[:port]."""
    host = (host or "").strip().lower()
    if host.startswith("["):  # an IPv6 literal
        end = host.find("]")
        rest = host[end + 1:]
        return host[1:end] if end > 0 and (rest == "" or re.fullmatch(r":\d+", rest)) else None
    name, sep, port = host.partition(":")
    if sep and not (port.isascii() and port.isdigit()):
        return None
    return name or None


def guard(method: str, path: str, peer: str, host: str, allowed_hosts: set[str],
          content_type: str | None, authed: bool) -> tuple[int, str] | None:
    """(status, message) to refuse the request with, or None to let it through."""
    if not _peer_ok(peer):
        return 403, "forbidden"
    name = _host_name(host)
    if name is None or name not in {h.lower() for h in allowed_hosts}:
        return 403, "forbidden host"
    if "/.." in path or "//" in path or not path.startswith("/api/phone/"):
        return 404, "not found"
    if not (method == "POST" and path == "/api/phone/pair") and not authed:
        return 401, "this phone isn't paired"
    if method == "POST" and (content_type or "").split(";")[0].strip().lower() != "application/json":
        return 415, "send JSON"
    return None


class _TooBig(Exception):
    pass


class _NotFound(Exception):
    pass


class _BadRequest(Exception):
    """A request the phone got wrong (bad JSON, bad fields): answered 400."""


class _Handler(BaseHTTPRequestHandler):
    server_version = "AppyPhone"
    phone = None  # set per server by serve()
    allowed_hosts: set[str] = set()
    timeout = 30  # a peer that stalls mid-request frees its thread

    def log_message(self, fmt, *args):
        pass

    # -- plumbing ----------------------------------------------------------------------------
    def _send(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, data) -> None:
        self._send(status, json.dumps(data, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _error(self, status: int, message: str) -> None:
        self._json(status, {"error": message})

    def _token(self) -> str | None:
        auth = self.headers.get("Authorization") or ""
        scheme, _, token = auth.partition(" ")
        return token.strip() if scheme.lower() == "bearer" and token.strip() else None

    def _body(self, path: str) -> dict:
        raw_length = (self.headers.get("Content-Length") or "0").strip()
        if not (raw_length.isascii() and raw_length.isdigit()):  # a negative length reads forever
            raise _BadRequest("bad Content-Length")
        length = int(raw_length)
        if length > BODY_CAPS[path]:
            self._drain(length)
            raise _TooBig
        raw = self.rfile.read(length) if length else b""
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, ValueError):
            raise _BadRequest("the body isn't JSON") from None
        if not isinstance(data, dict):
            raise _BadRequest("the body must be a JSON object")
        return data

    def _drain_refused(self, path: str, trusted: bool) -> None:
        raw = (self.headers.get("Content-Length") or "0").strip()
        length = int(raw) if raw.isascii() and raw.isdigit() else 0
        cap = BODY_CAPS.get(path, 0) if trusted else BODY_CAPS["/api/phone/pair"]
        if length > cap:
            self.close_connection = True
        else:
            self._drain(length)

    def _drain(self, length: int) -> None:
        """Read and drop an oversized body so the client sees our 413, not a broken pipe."""
        if length > DRAIN_MAX:
            self.close_connection = True
            return
        left = length
        while left > 0:
            chunk = self.rfile.read(min(left, 1 << 20))
            if not chunk:
                break
            left -= len(chunk)

    def _handle(self) -> None:
        url = urlsplit(self.path)
        path, query = url.path, parse_qs(url.query)
        try:
            authed = self.phone.device(self._token()) is not None
            refused = guard(self.command, path, self.client_address[0],
                            self.headers.get("Host", ""), self.allowed_hosts,
                            self.headers.get("Content-Type"), authed)
            if refused:
                if self.command == "POST":  # unread, the reset would hide the 401 from the app
                    self._drain_refused(path, authed and refused[0] != 403)
                return self._error(*refused)
            self._route(path, query)
        except _TooBig:
            self._error(413, "that's too big")
        except PairingError as exc:
            self._error(403, str(exc))
        except MediaError as exc:
            self._error(413 if "too large" in str(exc) else 400, str(exc))
        except _BadRequest as exc:
            self._error(400, str(exc))
        except _NotFound:
            self._error(404, "not found")
        except (BrokenPipeError, ConnectionResetError):
            pass  # the phone gave up on a long-poll
        except OSError as exc:
            print(f"[phone] {self.command} {path} failed: {type(exc).__name__}: {exc}")
            self._try_error(SAVE_FAILED)
        except Exception as exc:
            print(f"[phone] {self.command} {path} failed: {type(exc).__name__}: {exc}")
            self._try_error(PROBLEM)

    def _try_error(self, message: str) -> None:
        try:
            self._error(500, message)
        except OSError:
            pass

    do_GET = do_POST = do_HEAD = _handle

    # -- routes ------------------------------------------------------------------------------
    def _route(self, path: str, query: dict) -> None:
        p, get = self.phone, self.command in ("GET", "HEAD")
        if get and path == "/api/phone/projects":
            return self._json(200, {"projects": p.project_list()})
        if get and path == "/api/phone/wait":
            try:
                since = int(query.get("since", [""])[0])
            except ValueError:
                raise _BadRequest("since must be a number") from None
            messages = p.wait(since, WAIT_S)
            return self._json(200, {"messages": messages,
                                    "last": max([m["n"] for m in messages], default=since)})
        if get and (m := re.fullmatch(r"/api/phone/audio/([\w-]+)\.wav", path)):
            wav = p.audio(m.group(1))
            if wav is None:
                raise _NotFound
            return self._send(200, wav, "audio/wav")
        if self.command != "POST" or path not in BODY_CAPS:
            raise _NotFound
        body = self._body(path)
        if path == "/api/phone/pair":
            return self._json(200, {"token": p.pair(body.get("code"), body.get("name"))})
        if path == "/api/phone/hear":
            return self._json(200, {"text": p.hear(b64(body.get("audio"), WAV_MAX))})
        if path == "/api/phone/send":
            photo = body.get("photo")
            meta = {k: v for k, v in body.items() if k != "photo"}
            data = b64(photo, PHOTO_MAX) if photo else None
            try:
                return self._json(200, {"id": p.send(meta, data)})
            except MediaError:
                raise
            except ValueError as exc:  # the hub's "bad meta" (a submit's own ValueError is logged)
                print(f"[phone] send refused: {exc}")
                raise _BadRequest(str(exc)) from None
        return self._json(200, {"saved": p.upload(body.get("name") or "",
                                                  b64(body.get("data"), UPLOAD_MAX))})


def serve(phone, host: str, port: int, allowed_hosts: set[str]) -> ThreadingHTTPServer:
    handler = type("PhoneHandler", (_Handler,),
                   {"phone": phone, "allowed_hosts": set(allowed_hosts)})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server
