"""The tablet's web server (port 8003): the page, its JSON API, appy-request's, and the Lab
Hub's snapshot (/api/tablet/hub, see lab_hub.py).

A stdlib ThreadingHTTPServer: the long-poll blocks a thread on the hub's Condition, and the
rest of Appy bumps the version from any thread without an event loop.

What a client may reach (guard()):
- The LAN (any non-loopback peer) reaches only /tablet, /tablet/* and /api/tablet/*, and past
  the page and /api/tablet/pair only with a paired device's cookie. Its Host must be an IP
  address (a DNS-rebound name is refused).
- Loopback (this laptop) reaches everything, with no pairing; its Host must be an IP address
  or localhost.
- A request with an Origin must come from this page's own origin, and every POST must be JSON:
  a web page elsewhere can neither read nor send to it (a cross-origin JSON POST needs a CORS
  preflight, which is never approved). The one exception is PNG_POSTS, the smartboard's page
  coming back and handwriting to read: `image/png` only (also never sent cross-origin without a preflight), at most
  screenshots.library.PAGE_MAX (handwriting.READ_MAX) bytes (413 before the body is read).

The Lab Hub's smartboard (screenshots/): GET /api/tablet/hub/pictures/<id>[/thumb] (a picture
pushed to it, PNG; its thumb, JPEG), POST /api/tablet/hub/smartboard/ack {"ids", "reason"?},
POST /api/tablet/hub/smartboard/page (the PNG): 404 while the smartboard isn't set up.
POST /api/tablet/hub/read (a PNG of handwriting) -> {"text"} (handwriting.py).
Its 3D model (bambu_model.py): GET /api/tablet/hub/model/<id>, a binary STL.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import time
from email.utils import formatdate
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from tablet.pairing import COOKIE, COOKIE_MAX_AGE, PairingError

WEB = Path(__file__).resolve().parent / "web"
ASSETS = {"tablet.css": "text/css", "kb.js": "application/javascript",
          "logic.js": "application/javascript", "tablet.js": "application/javascript",
          "icon.png": "image/png"}
MANIFEST = "appy.appcache"
WAIT_S = 25.0
HANDOVER_WAIT_S = 4.0  # short: it is also how the board notices Appy is gone
REQUEST_WAIT_MAX_S = 60.0
BODY_MAX = 64 * 1024
# POSTs whose body is a PNG, not JSON: the smartboard's page coming back, handwriting to read
PNG_POSTS = ("/api/tablet/hub/smartboard/page", "/api/tablet/hub/read")


class _Answered(Exception):
    """The handler has already answered (a refused upload): nothing more to send."""


def is_loopback(peer: str) -> bool:
    try:
        return ipaddress.ip_address(peer).is_loopback
    except ValueError:
        return False


def lan_path_allowed(path: str) -> bool:
    return path == "/tablet" or path.startswith("/tablet/") or path.startswith("/api/tablet/")


def _host_name(host: str) -> str:
    host = host.strip()
    if host.startswith("["):
        return host[1:host.find("]")] if "]" in host else host
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def _is_ip(name: str) -> bool:
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return False


def guard(method: str, path: str, peer: str, host: str, origin: str | None,
          content_type: str | None, paired: bool) -> tuple[int, str] | None:
    """(status, message) to refuse the request with, or None to let it through."""
    lan = not is_loopback(peer)
    if "/.." in path or "//" in path:
        return 404, "not found"
    name = _host_name(host or "")
    if not _is_ip(name) and (lan or name != "localhost"):
        return 403, "forbidden host"
    if origin is not None and origin != f"http://{host}":
        return 403, "forbidden origin"
    if lan and not lan_path_allowed(path):
        return 403, "not available over Wi-Fi"
    ctype = (content_type or "").split(";")[0].strip().lower()
    if method == "POST" and path in PNG_POSTS:
        if ctype != "image/png":
            return 415, "send a PNG"
    elif method == "POST" and ctype != "application/json":
        return 415, "send JSON"
    if lan and path.startswith("/api/tablet/") and path != "/api/tablet/pair" and not paired:
        return 401, "this tablet isn't paired"
    return None


def manifest() -> str:
    """The AppCache manifest: the tablet keeps the page and loads it from its cache when Appy
    is down (the DUMMY tile still works). The hash changes whenever an asset does."""
    digest = hashlib.sha256()
    for name in ["index.html", *sorted(ASSETS)]:
        digest.update((WEB / name).read_bytes())
    files = "\n".join(f"/tablet/{name}" for name in ("tablet.css", "kb.js", "logic.js", "tablet.js", "icon.png"))
    return f"CACHE MANIFEST\n# {digest.hexdigest()[:16]}\n{files}\n\nNETWORK:\n*\n"


class _Handler(BaseHTTPRequestHandler):
    server_version = "AppyTablet"
    tablet = None  # set per server by serve()
    # a socket timeout: a peer that stalls mid-request (or idles on a kept-alive connection)
    # frees its thread. The long-polls wait on a Condition, not the socket, so it doesn't cut
    # them short.
    timeout = 30

    def log_message(self, fmt, *args):  # quiet: the tablet polls all day
        pass

    # -- plumbing ----------------------------------------------------------------------------
    def _send(self, status: int, body: bytes, ctype: str, headers: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, data, headers: dict | None = None) -> None:
        self._send(status, json.dumps(data, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8", {"Cache-Control": "no-store", **(headers or {})})

    def _error(self, status: int, message: str, **extra) -> None:
        self._json(status, {"error": message, **extra})

    def _cookie(self) -> str | None:
        raw = self.headers.get("Cookie")
        if not raw:
            return None
        try:
            jar = SimpleCookie(raw)
        except CookieError:
            return None
        return jar[COOKIE].value if COOKIE in jar else None

    def _body(self) -> dict:
        raw_length = (self.headers.get("Content-Length") or "0").strip()
        # digits only: a negative length would pass BODY_MAX and read until the peer hangs up
        if not (raw_length.isascii() and raw_length.isdigit()):
            raise ValueError("bad Content-Length")
        length = int(raw_length)
        if length > BODY_MAX:
            raise ValueError("the request is too big")
        raw = self.rfile.read(length) if length else b""
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, ValueError):
            raise ValueError("the body isn't JSON") from None
        if not isinstance(data, dict):
            raise ValueError("the body must be a JSON object")
        return data

    def _raw_body(self, max_bytes: int) -> bytes:
        """The body as bytes. Over `max_bytes`, 413 is answered and the connection closed
        without reading it (_Answered)."""
        raw_length = (self.headers.get("Content-Length") or "").strip()
        if not (raw_length.isascii() and raw_length.isdigit()):
            raise ValueError("bad Content-Length")
        length = int(raw_length)
        if length > max_bytes:
            self.close_connection = True
            self._send(413, b'{"error": "the page is too big"}', "application/json; charset=utf-8",
                       {"Connection": "close", "Cache-Control": "no-store"})
            raise _Answered()
        data = self.rfile.read(length) if length else b""
        if len(data) != length:
            raise ValueError("the body was cut short")
        return data

    def _handle(self) -> None:
        url = urlsplit(self.path)
        path, query = url.path, parse_qs(url.query)
        peer = self.client_address[0]
        device = None
        if path.startswith("/api/tablet/") and not is_loopback(peer):
            device = self.tablet.pairing.device(self._cookie())
        refused = guard(self.command, path, peer, self.headers.get("Host", ""),
                        self.headers.get("Origin"), self.headers.get("Content-Type"),
                        device is not None)
        if refused:
            status, message = refused
            self._error(status, message, **({"pair": True} if status == 401 else {}))
            return
        try:
            self._route(path, query, device)
        except ValueError as exc:
            self._error(400, str(exc))
        except KeyError:
            self._error(404, "not found")
        except LookupError as exc:
            self._error(409, str(exc))
        except _Answered:
            pass
        except (BrokenPipeError, ConnectionResetError):
            pass  # the tablet gave up on a long-poll
        except Exception as exc:
            print(f"[tablet] {self.command} {path} failed: {type(exc).__name__}: {exc}")
            try:
                self._error(500, "something went wrong in Appy")
            except OSError:
                pass

    do_GET = do_POST = do_HEAD = _handle

    # -- routes ------------------------------------------------------------------------------
    def _route(self, path: str, query: dict, device: dict | None) -> None:
        t, get = self.tablet, self.command in ("GET", "HEAD")
        if get and path == "/tablet":
            return self._asset("index.html", "text/html")
        if get and path == "/tablet/" + MANIFEST:
            return self._send(200, manifest().encode("utf-8"), "text/cache-manifest; charset=utf-8",
                              {"Cache-Control": "no-cache"})
        if get and path.startswith("/tablet/") and path[8:] in ASSETS:
            return self._asset(path[8:], ASSETS[path[8:]])
        if get and path == "/api/tablet/state":
            return self._json(200, t.state(self.headers.get("Host", ""), device))
        if get and path == "/api/tablet/hub":
            if t.lab_hub is None:
                raise KeyError(path)
            return self._json(200, t.lab_hub.snapshot())
        if get and path == "/api/tablet/hub/wait":
            if t.lab_hub is None:
                raise KeyError(path)
            try:
                since = int(query.get("since", [""])[0])
            except ValueError:
                raise ValueError("since must be a number") from None
            return self._json(200, {"v": t.lab_hub.wait(since, WAIT_S)})
        if get and path == "/api/tablet/hub/handover":
            if t.lab_hub is None or t.lab_hub.handover is None:
                raise KeyError(path)
            try:
                since = int(query.get("since", ["-1"])[0])
            except ValueError:
                raise ValueError("since must be a number") from None
            return self._json(200, t.lab_hub.handover.wait(since, HANDOVER_WAIT_S))
        if get and path == "/api/tablet/hub/ui":
            if t.lab_hub is None or t.lab_hub.feed is None:
                raise KeyError(path)
            try:
                since = int(query.get("since", ["0"])[0] or 0)
            except ValueError:
                raise ValueError("since must be a number") from None
            boot = query.get("boot", [""])[0]
            return self._json(200, t.lab_hub.feed.wait(since, boot, WAIT_S))
        if get and path == "/api/tablet/hub/desk":
            if t.lab_hub is None:
                raise KeyError(path)
            built = t.lab_hub.desk(query.get("slug", [""])[0], query.get("part", ["overview"])[0])
            if "error" in built:
                return self._json(502 if built.get("status") is None else 404, {"error": built["error"]})
            return self._json(200, built["payload"])
        if get and (m := re.fullmatch(r"/api/tablet/hub/drops/([\w-]+)(?:/([\w-]+\.(?:png|jpg)))?", path)):
            if t.lab_hub is None:
                raise KeyError(path)
            found = t.lab_hub.drop(m.group(1), m.group(2))
            if isinstance(found, dict):
                return self._json(200, found)
            return self._file(found)
        if get and (m := re.fullmatch(r"/api/tablet/hub/pictures/([\w-]+)(/thumb)?", path)):
            if t.lab_hub is None:
                raise KeyError(path)
            # no-cache: the same id can name a newer version of the file
            return self._file(t.lab_hub.picture(m.group(1), thumb=bool(m.group(2))), cache="no-cache")
        if get and (m := re.fullmatch(r"/api/tablet/hub/model/([\w-]+)", path)):
            if t.lab_hub is None:
                raise KeyError(path)
            return self._file(t.lab_hub.model(m.group(1)), ctype="application/octet-stream")
        if get and path == "/api/tablet/wait":
            try:
                since = int(query.get("since", [""])[0])
            except ValueError:
                raise ValueError("since must be a number") from None
            return self._json(200, {"version": t.wait(since, WAIT_S)})
        if get and path.startswith("/api/tablet/shown/"):
            file = t.store.path_of(path[len("/api/tablet/shown/"):])
            if file is None:
                raise KeyError(path)
            return self._file(file)
        if get and (m := re.fullmatch(r"/api/requests/([\w-]+)", path)):
            wait = min(REQUEST_WAIT_MAX_S, max(0.0, float(query.get("wait", ["0"])[0] or 0)))
            req = t.requests.wait(m.group(1), wait) if wait else t.requests.get(m.group(1))
            if req is None:
                raise KeyError(m.group(1))
            return self._json(200, {"request": req})
        if self.command != "POST":
            raise KeyError(path)
        if path == "/api/tablet/hub/read":  # handwriting on the board: a PNG, not JSON
            from handwriting import READ_MAX, ReadError
            png = self._raw_body(READ_MAX)
            if t.lab_hub is None:
                raise KeyError(path)
            try:
                return self._json(200, {"text": t.lab_hub.read_ink(png)})
            except ReadError as exc:
                print(f"[tablet] handwriting: {exc}")
                return self._error(502, "couldn't read it")
        if path in PNG_POSTS:  # the smartboard's page: a PNG, not JSON
            from screenshots.library import PAGE_MAX  # here: the server doesn't load OpenCV at import
            png = self._raw_body(PAGE_MAX)
            if t.lab_hub is None:
                raise KeyError(path)
            item = t.lab_hub.smartboard_page(png)
            return self._json(201, {"ok": True, "id": item["id"]})
        body = self._body()
        if path == "/api/tablet/pair":
            return self._pair(body)
        if path == "/api/tablet/notes":
            note, new = t.add_note(body.get("text"), body.get("client_id"))
            return self._json(201 if new else 200, {"note": note, "duplicate": not new})
        if m := re.fullmatch(r"/api/tablet/notes/([\w-]+)/delete", path):
            if not t.delete_note(m.group(1)):
                raise KeyError(path)
            return self._json(200, {"ok": True})
        if m := re.fullmatch(r"/api/tablet/requests/([\w-]+)/answer", path):
            done = t.answer(m.group(1), body.get("answers"), body.get("client_id"))
            return self._json(200 if done["duplicate"] else 201, done)
        if m := re.fullmatch(r"/api/tablet/requests/([\w-]+)/dismiss", path):
            if not t.dismiss_request(m.group(1)):
                raise KeyError(path)
            return self._json(200, {"ok": True})
        if path == "/api/tablet/hub/ui":
            if t.lab_hub is None or t.lab_hub.feed is None:
                raise KeyError(path)
            t.lab_hub.feed.act(body)
            return self._json(200, {"ok": True})
        if path == "/api/tablet/hub/handover":
            if t.lab_hub is None or t.lab_hub.handover is None:
                raise KeyError(path)
            return self._json(200, {"ok": True, "added": t.lab_hub.handover.receive(body)})
        if path == "/api/tablet/hub/role":  # the lite Appy's only (lab_hub.on_role), this machine's only
            if t.lab_hub is None or t.lab_hub.on_role is None or not is_loopback(self.client_address[0]):
                raise KeyError(path)
            return self._json(200, t.lab_hub.on_role(body))
        if path == "/api/tablet/hub/switch":
            if t.lab_hub is None:
                raise KeyError(path)
            t.lab_hub.switch(body.get("name"), body.get("on"))
            return self._json(202, {"ok": True})
        if path == "/api/tablet/hub/smartboard/ack":
            if t.lab_hub is None:
                raise KeyError(path)
            acked = t.lab_hub.smartboard_ack(body.get("ids"), body.get("reason"))
            return self._json(200, {"ok": True, "acked": acked})
        if path == "/api/tablet/hub/dummy":  # wakes Dummy: it moves the arm (APPY_HUB_WAKE=1 only)
            if t.lab_hub is None:
                raise KeyError(path)
            t.lab_hub.dummy(body.get("action"))
            return self._json(202, {"ok": True})
        if path == "/api/requests":
            req = t.post_request(body.get("title"), body.get("items"), body.get("cwd"))
            return self._json(201, {"request": req})
        raise KeyError(path)

    def _file(self, file: Path, cache: str = "max-age=86400", ctype: str | None = None) -> None:
        """A shown item's image, or another file as `ctype`. It's read outside the store's lock, so
        a prune in between (something new was shown) makes it a 404, not a 500."""
        try:
            body = file.read_bytes()
        except OSError:
            raise KeyError(file.name) from None
        ctype = ctype or ("image/png" if file.suffix == ".png" else "image/jpeg")
        self._send(200, body, ctype, {"Cache-Control": cache})

    def _asset(self, name: str, ctype: str) -> None:
        body = (WEB / name).read_bytes()
        # always revalidate; the charset is explicit, or the old WebKit reads UTF-8 as Latin-1
        if not ctype.startswith("image/"):
            ctype += "; charset=utf-8"
        self._send(200, body, ctype, {"Cache-Control": "no-cache"})

    def _pair(self, body: dict) -> None:
        try:
            token = self.tablet.pairing.redeem(body.get("code"), body.get("name"))
        except PairingError as exc:
            return self._error(400, str(exc))
        expires = formatdate(time.time() + COOKIE_MAX_AGE, usegmt=True)
        cookie = (f"{COOKIE}={token}; Max-Age={COOKIE_MAX_AGE}; Expires={expires}; Path=/; "
                  "HttpOnly; SameSite=Strict")
        self._json(200, {"device": self.tablet.pairing.device(token)}, {"Set-Cookie": cookie})
        self.tablet.changed()


def serve(tablet, host: str, port: int) -> ThreadingHTTPServer:
    handler = type("TabletHandler", (_Handler,), {"tablet": tablet})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server
