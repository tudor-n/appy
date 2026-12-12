"""Pairing the tablet (ported from ATLAS's tablet.Pairing): one 6-digit code at a time, made
when Tudor says "pair the tablet", good for CODE_TTL_S, one use, CODE_TRIES wrong tries. It
lives in memory only. Redeeming it stores a device with the SHA-256 of a random token
(~/.local/share/appy/tablet-devices.json); the token itself only ever goes to the tablet, as
a long-lived cookie."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

COOKIE = "appy_tablet"
COOKIE_MAX_AGE = 10 * 365 * 24 * 3600  # paired once, remembered
CODE_TTL_S = 300
CODE_TRIES = 5
DEFAULT_NAME = "Workbench tablet"
TOUCH_EVERY_S = 60


class PairingError(ValueError):
    """A wrong, expired or missing code. One message for every failure: it never tells a
    neighbour on the Wi-Fi whether a code is live."""


REFUSED = "That code isn't right, or it ran out. Say \"pair the tablet\" to Appy for a new one."


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class Pairing:
    def __init__(self, devices_path: Path, now: Callable[[], float] = time.monotonic):
        self.path = Path(devices_path)
        self.now = now
        self._code: str | None = None
        self._expires = 0.0
        self._tries = 0
        self._touched: dict[str, float] = {}
        self._lock = threading.Lock()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self._devices = [d for d in data if isinstance(d, dict) and "hash" in d] \
                if isinstance(data, list) else []
        except (OSError, ValueError):
            self._devices = []

    def new_code(self) -> str:
        with self._lock:
            self._code = f"{secrets.randbelow(10 ** 6):06d}"
            self._expires, self._tries = self.now() + CODE_TTL_S, 0
            return self._code

    def _clear(self) -> None:
        self._code, self._tries = None, 0

    def redeem(self, code, name) -> str:
        """The new device's token, or PairingError."""
        with self._lock:
            if self._code is None or self.now() > self._expires:
                self._clear()
                raise PairingError(REFUSED)
            given = code.strip().encode("utf-8") if isinstance(code, str) else b""
            if not hmac.compare_digest(given, self._code.encode("ascii")):
                self._tries += 1
                if self._tries >= CODE_TRIES:
                    self._clear()
                raise PairingError(REFUSED)
            self._clear()
            name = name.strip()[:40] if isinstance(name, str) and name.strip() else DEFAULT_NAME
            token = secrets.token_urlsafe(32)
            stamp = datetime.now().isoformat(timespec="seconds")
            self._devices.append({"id": f"d-{secrets.token_hex(4)}", "name": name,
                                  "hash": token_hash(token), "paired": stamp, "last_seen": stamp})
            self._save()
            return token

    def device(self, token) -> dict | None:
        """The paired device a cookie belongs to, or None."""
        if not isinstance(token, str) or not token:
            return None
        digest = token_hash(token)
        with self._lock:
            dev = next((d for d in self._devices if hmac.compare_digest(d["hash"], digest)), None)
            if dev is None:
                return None
            now = self.now()
            if now - self._touched.get(dev["id"], -TOUCH_EVERY_S) >= TOUCH_EVERY_S:
                self._touched[dev["id"]] = now
                dev["last_seen"] = datetime.now().isoformat(timespec="seconds")
                self._save()
            return {k: v for k, v in dev.items() if k != "hash"}

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._devices, indent=1), encoding="utf-8")
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except OSError as exc:
            print(f"[tablet] couldn't save the paired devices: {exc}")
