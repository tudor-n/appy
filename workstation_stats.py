"""This machine's figures for the Lab Hub's board while Appy is off: `GET /stats` on port 8006.

The board's Workstation card comes from Appy (lab_hosts.workstation_reader). With Appy closed and
the machine on, hub-server on the board's laptop asks this instead, and only then. It's a program of
its own, a systemd user service (systemd/appy-stats.service, which lab-hub's lite-stats.sh installs),
so it's there whether Appy runs or not. It needs only the standard library and lab_hosts.py.

- One route, read-only: the card workstation_reader makes. Anything else is 404.
- A token in `X-Stats-Token` (compared in constant time); without it 403, whatever was asked for.
- Private addresses only (RFC 1918 and loopback; not Tailscale's, not the internet's): others are
  hung up on before a thread is spent on them.
- One reading, shared by whoever asks and at most FRESH_S old: no request of its own runs
  nvidia-smi, and with nobody asking nothing is read. A sleeping GPU isn't woken (lab_hosts).
- At most LIMIT requests at once, each closed after OPEN_S.

Config: STATS_PORT (8006), STATS_HOST (0.0.0.0), STATS_TOKEN_FILE (~/.config/appy/stats-token: a
file only its owner can read; without one it doesn't start)."""
from __future__ import annotations

import hmac
import ipaddress
import json
import os
import signal
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

import lab_hosts

HOST, PORT = "0.0.0.0", 8006
TOKEN_FILE = "~/.config/appy/stats-token"
TOKEN_MIN = 32
FRESH_S = 10.0   # a reading is shared for this long (hub-server asks every 15 s)
IDLE_S = 60.0    # nobody asked for this long: the CPU is sampled anew, not averaged since then
SAMPLE_S = 0.5
LIMIT = 8        # requests at once
OPEN_S = 12.0    # a connection's whole life (a reading takes at most ~6 s: nvidia-smi's own timeout)
SOCKET_S = 5.0   # one read or write


class Stats:
    """workstation_reader's card, read when asked for and shared for FRESH_S."""

    def __init__(self, read: Callable | None = None, gpu: Callable | None = None, asleep: Callable | None = None,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep):
        gpu, asleep = gpu or lab_hosts.nvidia_gpu, asleep or lab_hosts.nvidia_asleep
        self._clock, self._sleep = clock, sleep
        self._sampling = False  # a read for the CPU's sake only: the GPU isn't asked
        self._read = lab_hosts.workstation_reader(
            read, gpu=lambda: None if self._sampling else gpu(),
            asleep=lambda: False if self._sampling else asleep())
        self._lock = threading.Lock()
        self._card: dict | None = None
        self._at = float("-inf")

    def get(self) -> dict:
        with self._lock:  # callers at once wait for the one that reads
            age = self._clock() - self._at
            if self._card is None or age >= FRESH_S:
                if age >= IDLE_S:
                    self._sampling = True
                    try:
                        self._read()
                    finally:
                        self._sampling = False
                    self._sleep(SAMPLE_S)
                self._card = self._read()
                self._at = self._clock()
            return self._card


def allowed(peer: str) -> bool:
    try:
        ip = ipaddress.ip_address(peer)
    except ValueError:
        return False
    return (getattr(ip, "ipv4_mapped", None) or ip).is_private


def read_token(path: Path) -> str:
    try:
        if path.stat().st_mode & 0o077:
            raise SystemExit(f"{path} can be read by others: chmod 600 it")
        token = path.read_text(encoding="utf-8").strip()
    except (OSError, ValueError) as exc:
        raise SystemExit(f"no token: {path}: {type(exc).__name__}")
    if len(token) < TOKEN_MIN or not token.isascii():
        raise SystemExit(f"no token: {path} doesn't hold one ({TOKEN_MIN} plain characters or more)")
    return token


class Handler(BaseHTTPRequestHandler):
    server_version, sys_version = "appy-stats", ""
    timeout = SOCKET_S

    def log_message(self, fmt, *args):
        pass

    def _answer(self, status: int, data: dict) -> None:
        raw = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        given = self.headers.get("X-Stats-Token") or ""
        if not hmac.compare_digest(given.encode("utf-8", "replace"), self.server.token.encode()):
            return self._answer(403, {"error": "forbidden"})
        if urlsplit(self.path).path != "/stats":
            return self._answer(404, {"error": "not found"})
        try:
            card = self.server.get()
        except Exception as exc:
            print(f"[stats] {type(exc).__name__}: {exc}", flush=True)
            return self._answer(503, {"error": "no reading"})
        self._answer(200, card)


class Server(HTTPServer):
    """A thread per request, `limit` at most (more are hung up on), none for longer than `open_s`:
    the handler's own timeout is per read, so one that trickles would never meet it."""
    request_queue_size = 16

    def __init__(self, address: tuple[str, int], get: Callable[[], dict], token: str,
                 limit: int = LIMIT, open_s: float = OPEN_S):
        self.get, self.token, self.open_s = get, token, open_s
        self._slots = threading.BoundedSemaphore(limit)
        self._open: dict[socket.socket, float] = {}
        self._open_lock = threading.Lock()
        super().__init__(address, Handler)

    def server_bind(self) -> None:  # without HTTPServer's lookup of this machine's name
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.socket.bind(self.server_address)
        self.server_address = self.socket.getsockname()
        self.server_name, self.server_port = self.server_address[:2]

    def verify_request(self, request, client_address) -> bool:
        return allowed(client_address[0])

    def process_request(self, request, client_address) -> None:
        if not self._slots.acquire(blocking=False):
            return self.shutdown_request(request)
        with self._open_lock:
            self._open[request] = time.monotonic() + self.open_s
        try:
            threading.Thread(target=self._serve, args=(request, client_address), daemon=True).start()
        except RuntimeError:  # no thread to be had
            self._done(request)

    def _serve(self, request, client_address) -> None:
        try:
            self.finish_request(request, client_address)
        except OSError:  # it went away, stalled, or was cut off
            pass
        finally:
            self._done(request)

    def _done(self, request) -> None:
        with self._open_lock:
            self._open.pop(request, None)
        self.shutdown_request(request)
        self._slots.release()

    def service_actions(self) -> None:  # serve_forever calls it twice a second
        now = time.monotonic()
        with self._open_lock:
            for request, until in self._open.items():
                if now >= until:
                    try:
                        request.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass


def main() -> None:
    token = read_token(Path(os.environ.get("STATS_TOKEN_FILE") or TOKEN_FILE).expanduser())
    host, port = os.environ.get("STATS_HOST") or HOST, int(os.environ.get("STATS_PORT") or PORT)
    server = Server((host, port), Stats().get, token)

    def stop(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop)
    print(f"[stats] on {host}:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
