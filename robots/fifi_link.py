"""The link to Fifi's display, by name or by IP address. Looking up a .local name of a robot that's
off takes 5 s, which no timeout of a request covers: it's looked up on a thread of its own, kept
while it works, and a call waits LOOKUP_S for it at most."""
from __future__ import annotations

import ipaddress
import socket
import threading
from typing import Callable
from urllib.parse import urlsplit

from robots.link import RobotLink

LOOKUP_S = 2.0


def _resolve(host: str) -> str:
    return socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


class FifiLink(RobotLink):
    def __init__(self, name: str, url: str, resolve: Callable[[str], str] = _resolve,
                 lookup_s: float = LOOKUP_S, **kw):
        super().__init__(name, url, **kw)
        self._resolve, self._lookup_s = resolve, lookup_s
        parts = urlsplit(self.url)
        self._host = parts.hostname or ""
        self._port = f":{parts.port}" if parts.port else ""
        self._named = bool(self._host) and not _is_ip(self._host)
        self._found: str | None = None
        self._looking: threading.Event | None = None
        self._lock = threading.Lock()

    def _base(self) -> str | None:
        if not self._named:
            return self.url
        with self._lock:
            if self._found:
                return self._found
            looking = self._looking
            if looking is None:
                looking = self._looking = threading.Event()
                threading.Thread(target=self._look_up, args=(looking,), daemon=True, name="fifi-address").start()
        looking.wait(self._lookup_s)
        with self._lock:
            return self._found

    def _look_up(self, looking: threading.Event) -> None:
        try:
            found = f"http://{self._resolve(self._host)}{self._port}"
        except Exception:  # no such name: she's off
            found = None
        with self._lock:
            self._found, self._looking = found, None
        looking.set()

    def _lost(self, base: str) -> None:
        with self._lock:  # she may come back with another address
            if self._found == base:
                self._found = None
