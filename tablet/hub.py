"""The tablet, as the rest of Appy sees it: one object holding what's shown, the notes, the
measurement requests, pairing, Appy's state and the version the page long-polls."""
from __future__ import annotations

import json
import socket
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from tablet.mermaid import Diagrams
from tablet.notes import Notes, Requests, answer_text, check_client_id
from tablet.pairing import Pairing
from tablet.store import ShownStore
from tablet.view import build_state

WHATS = ("last_look", "last_whiteboard", "text")
NO_LOOK = "There's no screenshot to show yet: nothing was looked at."
NO_WHITEBOARD = "There's no whiteboard capture to show yet."
NO_TEXT = "Give the text to show."
BAD_WHAT = "what must be last_look, last_whiteboard or text"
CAPTION_CHARS = 60
# A screenshot or whiteboard capture older than this isn't sent as if it were current: the result
# says when it was taken and how old it is. Live 13 Dec: "look at this and send it over to the
# tablet" sent the 12:10 screenshot at 13:39 as "It's on the tablet now", and Appy said it had sent
# "that screenshot"; Tudor didn't see what he was looking at. tools.show_on_tablet takes a new
# look first when the turn means the screen as it is now
STALE_AFTER_S = 120
THING = {"look": "screenshot", "whiteboard": "whiteboard capture"}


class ArmProbe:
    """Is Dummy's server up? A TCP connect to its host:port (1 s timeout), cached `ttl` s when
    up and `neg_ttl` s when down (it's normally off). After ATLAS's widget.ArmProbe."""

    def __init__(self, ttl: float = 15.0, neg_ttl: float = 60.0, now=time.monotonic):
        self.ttl, self.neg_ttl, self.now = ttl, neg_ttl, now
        self._cache: dict[str, tuple[float, bool]] = {}

    def __call__(self, url: str) -> bool:
        hit = self._cache.get(url)
        if hit and self.now() - hit[0] < (self.ttl if hit[1] else self.neg_ttl):
            return hit[1]
        ok = self._connect(url)
        self._cache[url] = (self.now(), ok)
        return ok

    def forget(self) -> None:
        """Ask again next time (Dummy was just woken: a cached "down" would hide him for a minute)."""
        self._cache.clear()

    @staticmethod
    def _connect(url: str) -> bool:
        try:
            u = urlsplit(url)
            with socket.create_connection((u.hostname, u.port or 80), timeout=1.0):
                return True
        except (OSError, ValueError, TypeError):
            return False


def _age_words(minutes: int) -> str:
    """90 -> "90 min", 200 -> "about 3 h", 3000 -> "2 days"."""
    if minutes < 120:
        return f"{minutes} min"
    if minutes < 48 * 60:
        return f"about {round(minutes / 60)} h"
    return f"{round(minutes / 1440)} days"


def _caption(markdown: str) -> str:
    """The first line of a text, as its caption on the tablet."""
    for line in markdown.splitlines():
        line = line.strip().lstrip("#>-*+ ").strip()
        if line and not line.startswith("```"):
            return line if len(line) <= CAPTION_CHARS else line[:CAPTION_CHARS - 1] + "…"
    return ""


class Tablet:
    def __init__(self, root: Path, *, dummy_url: str = "http://127.0.0.1:8080",
                 on_note: Callable[[dict], None] | None = None,
                 on_request: Callable[[dict], None] | None = None,
                 diagrams: Diagrams | None = None,
                 probe: Callable[[str], bool] | None = None,
                 clock: Callable[[], datetime] = datetime.now):
        self.root = Path(root)
        self.dummy_url = dummy_url
        self.on_note = on_note
        self.on_request = on_request
        self.diagrams = diagrams or Diagrams()
        self.probe = probe or ArmProbe()
        self.clock = clock
        self._cond = threading.Condition()
        self.version = 1
        self._badges: dict[str, dict] = {}
        self._appy = "idle"
        self.store = ShownStore(self.root / "shown", on_change=self.changed)
        self.notes = Notes(self.root / "tablet-notes.jsonl")
        self.requests = Requests(self.root / "tablet-requests.json")
        self.pairing = Pairing(self.root / "tablet-devices.json")
        self._server = None
        self._answer_lock = threading.Lock()
        self.lab_hub = None  # the Lab Hub (lab_hub.LabHub), served next to the tablet's API

    # -- the feed the page long-polls ---------------------------------------------------------
    def changed(self) -> None:
        with self._cond:
            self.version += 1
            self._cond.notify_all()

    def wait(self, since: int, timeout: float) -> int:
        """The version, once it's past `since` or after `timeout` seconds."""
        deadline = time.monotonic() + timeout
        with self._cond:
            while self.version == since:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._cond.wait(left)
            return self.version

    # -- what the rest of Appy tells it --------------------------------------------------------
    def set_badge(self, key: str, text: str | None, attention: bool = False) -> None:
        """A line on the APPY tile ("1 Claude waiting"); None takes it away."""
        with self._cond:
            new = None if not text else {"text": text, "attention": bool(attention)}
            if self._badges.get(key) == new:
                return
            if new is None:
                self._badges.pop(key, None)
            else:
                self._badges[key] = new
        self.changed()

    def set_appy_state(self, state: str) -> None:
        with self._cond:
            if state == self._appy:
                return
            self._appy = state
        self.changed()

    def new_pairing_code(self) -> str:
        code = self.pairing.new_code()
        print(f"[tablet] pairing code: {code}")
        return code

    def show(self, what: str, text: str | None = None) -> str:
        """show_on_tablet: the tool's JSON result."""
        if what == "text":
            if not isinstance(text, str) or not text.strip():
                return json.dumps({"error": NO_TEXT})
            item = self.store.add_text("text", text, caption=_caption(text), draw=self.diagrams.drawer())
            drawn = sum(1 for b in item["blocks"] if b["t"] == "img")
            undrawn = sum(1 for b in item["blocks"] if b["t"] == "note")
            result = {"shown": "text", "diagrams": drawn, "undrawn": undrawn,
                      "note": "It's on the tablet now."}
            if undrawn:
                result["note"] = (f"It's on the tablet, but {undrawn} diagram"
                                  f"{'s' if undrawn > 1 else ''} couldn't be drawn and show"
                                  f"{'' if undrawn > 1 else 's'} as text.")
            return json.dumps(result)
        if what in ("last_look", "last_whiteboard"):
            kind = "look" if what == "last_look" else "whiteboard"
            items = self.store.show_latest(kind)
            if not items:
                return json.dumps({"error": NO_LOOK if kind == "look" else NO_WHITEBOARD})
            newest = max((i for i in items if i["kind"] == kind), key=lambda i: i["seq"])
            return json.dumps({"shown": what, **self._age_note(kind, newest)})
        return json.dumps({"error": BAD_WHAT})

    def age_of_latest(self, kind: str) -> float | None:
        """How many seconds ago the newest kept `kind` item was made; None when there's none
        (or its time can't be read)."""
        newest = self.store.latest(kind)
        try:
            return (self.clock() - datetime.fromisoformat(newest["created"])).total_seconds()
        except (TypeError, KeyError, ValueError):
            return None

    def _age_note(self, kind: str, item: dict, where: str = "on the tablet") -> dict:
        """What the tool result says about when `item` was taken: never that an old one is new.
        `where` it went ("on the smartboard" for screenshots/'s sends)."""
        thing = THING[kind]
        try:
            created = datetime.fromisoformat(item["created"])
        except (TypeError, KeyError, ValueError):
            return {"note": f"It's {where}, but when this {thing} was taken isn't known: "
                            f"don't call it new."}
        now = self.clock()
        age_s = (now - created).total_seconds()
        taken = f"{created:%H:%M}" if created.date() == now.date() else f"{created:%-d %b %H:%M}"
        if age_s <= STALE_AFTER_S:
            return {"taken": taken, "note": f"It's {where} now."}
        minutes = int(age_s // 60)
        what = (item.get("caption") or "").split(" · ")[0].strip()
        old = f"the {taken} {thing}{f' ({what})' if what else ''}, {_age_words(minutes)} old"
        return {"taken": taken, "age_min": minutes, "stale": True,
                "note": f"It's {where}, but it's {old}, not a new one: tell him how old it "
                        f"is, and don't call it new."}

    # -- what the tablet (and appy-request) send -------------------------------------------------
    def _tell(self, hook, value) -> None:
        if hook is None:
            return
        try:
            hook(value)
        except Exception as exc:  # the note is saved: a hook failing mustn't undo that
            print(f"[tablet] hook failed: {type(exc).__name__}: {exc}")

    def add_note(self, text, client_id=None) -> tuple[dict, bool]:
        note, new = self.notes.add(text, client_id)
        if new:
            self.changed()
            self._tell(self.on_note, note)
        return note, new

    def delete_note(self, note_id: str) -> bool:
        gone = self.notes.delete(note_id)
        if gone:
            self.changed()
        return gone

    def answer(self, req_id: str, raw_answers, client_id=None) -> dict:
        """A request's answers become a note. KeyError / LookupError / ValueError as
        Requests.answer. A resend whose first try landed returns that note again."""
        client_id = check_client_id(client_id)
        with self._answer_lock:
            req = self.requests.get(req_id)
            if req is None:
                raise KeyError(req_id)
            if req["status"] != "open":
                sent = self.notes.by_client(client_id) if client_id else None
                if sent is not None and sent["id"] == req.get("note_id"):
                    return {"note": sent, "duplicate": True}  # its response was lost
                raise LookupError("this request was already answered")
            answers = self.requests.clean_answers(req, raw_answers)
            note, _ = self.notes.add(answer_text(req, answers), client_id,
                                     answer_to=req["title"])
            self.requests.answer(req_id, answers, note["id"])
        self.changed()
        self._tell(self.on_note, note)
        return {"note": note, "duplicate": False}

    def dismiss_request(self, req_id: str) -> bool:
        gone = self.requests.dismiss(req_id)
        if gone:
            self.changed()
        return gone

    def post_request(self, title, items, cwd=None) -> dict:
        req = self.requests.add(title, items, cwd)
        self.changed()
        self._tell(self.on_request, req)
        return req

    # -- the page's state ---------------------------------------------------------------------
    def state(self, host: str, device: dict | None) -> dict:
        version = self.version  # read first: a change meanwhile makes the next wait answer at once
        with self._cond:
            badges, appy = list(self._badges.values()), self._appy
        return build_state(version=version, now=self.clock(), device=device, appy_state=appy,
                           badges=badges, shown=self.store.shown(), notes=self.notes.recent(),
                           requests=self.requests.open(), dummy_ok=self.probe(self.dummy_url),
                           arm_url=self.dummy_url, host=host)

    # -- serving ------------------------------------------------------------------------------
    def start(self, host: str = "0.0.0.0", port: int = 8003) -> bool:
        from tablet.server import serve
        try:
            self._server = serve(self, host, port)
        except OSError as exc:
            print(f"[tablet] can't listen on {host}:{port}: {exc}")
            return False
        threading.Thread(target=self._server.serve_forever, daemon=True,
                         name="tablet-server").start()
        print(f"[tablet] serving on {host}:{self._server.server_address[1]}")
        return True

    @property
    def port(self) -> int | None:
        return self._server.server_address[1] if self._server else None

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
