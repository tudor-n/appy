"""What one Appy tells the other when the lab board switches between them.

The board (repo lab-hub) runs all day; the workstation doesn't. While the workstation's Appy is
off, a lite one on the board's laptop stands in (lite.py). Whoever stops being the board's Appy
leaves the other a small JSON document: the recent chat, the mode and effort, and which print
events and reminders were already told. hub-server carries it (GET and POST
/api/tablet/hub/handover); the two Appys never talk to each other.

`export()` is the document, `wait()` its long-poll (`rev` moves on every change; the referee in
hub-server also reads `ready`, `state` and `bye` from it), `receive()` takes the other's. Receiving
one twice changes nothing: chat entries are known by their id, and "told" lists only grow.
Design: lab-hub docs/superpowers/specs/2026-12-22-lite-appy-design.md.
"""
from __future__ import annotations

import json
import math
import secrets
import threading
import time
from collections import deque
from pathlib import Path
from typing import Callable

from talked_over import cut_bubbles

FORMAT = 1
CHAT_KEEP = 40
TEXT_MAX = 1000
BYTES_MAX = 48 * 1024     # encoded; the tablet server takes at most 64 KiB
NEWS_MAX = 20
KNOWN_KEEP = 1000         # ids remembered, so an entry that left the chat isn't new again
AT_MAX = 1e11             # epoch seconds, not milliseconds
ASK_WAIT_S = 1.5          # hub-server looks for him every second
GREETING_WAIT_S = 3.0     # his greeting waits this long for the board's chat


def hold_self_started(received: bool, asked: bool, waited_s: float, before: bool = False) -> bool:
    """Whether a turn Appy starts himself should wait for the first handover: only when a board
    that hands over is there (it has `asked` for this Appy's document), and only for a moment.
    `before`: a board asked last time but not yet this time, so it gets a moment to. Tudor's own
    turns never wait."""
    limit = GREETING_WAIT_S if asked else ASK_WAIT_S if before else 0.0
    return not received and waited_s < limit


def _entry(raw) -> dict:
    """A chat entry from the other Appy, checked; ValueError when it isn't one."""
    if not isinstance(raw, dict):
        raise ValueError("a chat entry must be an object")
    key, at, who, text = (raw.get(k) for k in ("id", "at", "who", "text"))
    if not (isinstance(key, str) and 0 < len(key) <= 40 and who in ("you", "appy")
            and isinstance(text, str) and text.strip()
            and isinstance(at, (int, float)) and not isinstance(at, bool)
            and math.isfinite(at) and 0 <= at <= AT_MAX):
        raise ValueError("a chat entry needs id, at, who and text")
    # half a surrogate pair can't be sent to the model, and history is kept: no turn would work
    text = text[:TEXT_MAX].encode("utf-8", "replace").decode("utf-8")
    return {"id": key, "at": at, "who": who, "text": text}


class Handover:
    """Thread-safe. The callbacks run on the caller's thread, outside the lock.

    `on_exchange(entries)`: new chat for the model, complete (it ends with Appy's words): a
    question nobody answered yet waits for its answer. `on_chat(entries)`: every new entry, for
    the board. `on_told(job, kind)`: a print event the other one told. `on_news(event)`: one it kept
    for him and never told (`news`, its PrinterNews). `adopt`: whose mode and
    effort count. "first": taken from the first document, unless Tudor has already spoken here;
    "always": from every one (the lite Appy)."""

    def __init__(self, *, mode: Callable[[], str], effort: Callable[[], str], told=None, alarms=None,
                 on_exchange: Callable[[list], None] | None = None,
                 on_chat: Callable[[list], None] | None = None,
                 on_settings: Callable[[str, str], None] | None = None,
                 on_told: Callable[[str, str], None] | None = None,
                 on_news: Callable[[dict], None] | None = None,
                 adopt: str = "first", clock: Callable[[], float] = time.time,
                 mark: Path | None = None):
        self._mode, self._effort = mode, effort
        self.told, self.alarms = told, alarms
        self.on_exchange, self.on_chat = on_exchange, on_chat
        self.on_settings, self.on_told = on_settings, on_told
        self.news, self.on_news = None, on_news
        self.song: Callable[[], dict | None] = lambda: None       # what plays here (song_carry.py)
        self.on_song: Callable[[object], None] = lambda song: None  # what played at the other one
        self._adopt, self._clock = adopt, clock
        self.boot = secrets.token_hex(4)
        self.rev = 1
        self.first = threading.Event()     # set once the first document is in
        self.asked = False                 # someone reads the document: a board that hands over
        self._mark = mark                  # a file that's there when one did last time
        self.asked_before = mark is not None and mark.exists()
        self._cond = threading.Condition()
        self._receiving = threading.Lock()  # one document at a time, so callbacks keep their order
        self._state, self._ready, self._bye = "booting", False, False
        self._chat: deque[dict] = deque(maxlen=CHAT_KEEP)
        self._known: deque[str] = deque(maxlen=KNOWN_KEEP)
        self._unanswered: list[dict] = []   # his words from the other Appy, no reply seen yet
        self._spoken = False                # Tudor has said something here

    # -- this Appy's side ----------------------------------------------------------------------
    def _moved(self) -> None:  # call with self._cond held
        self.rev += 1
        self._cond.notify_all()

    def on_ui(self, payload: dict) -> None:
        """A UiBridge tap: what was said, and Appy's state."""
        kind = payload.get("type") if isinstance(payload, dict) else None
        if kind == "status" and isinstance(payload.get("state"), str):
            with self._cond:
                if payload["state"] != self._state:
                    self._state = payload["state"]
                    self._moved()
            return
        if kind == "response_cut":
            with self._cond:
                cut_bubbles(self._chat, lambda e: e["who"] == "appy", payload["text"][:TEXT_MAX], payload["bubbles"])
                self._moved()
            return
        if kind == "transcript" and payload.get("is_final", True):
            who = "you"
        elif kind == "response":
            who = "appy"
        else:
            return
        text = payload.get("text")
        if not isinstance(text, str) or not text.strip():
            return
        with self._cond:
            self._spoken = self._spoken or who == "you"
            entry = {"id": secrets.token_hex(6), "at": round(self._clock(), 3), "who": who,
                     "text": text.strip()[:TEXT_MAX]}
            self._known.append(entry["id"])
            self._chat.append(entry)
            self._moved()

    def set_ready(self) -> None:
        with self._cond:
            self._ready = True
            self._moved()

    def bye(self) -> None:
        """He's quitting: the board's referee switches at once instead of waiting to miss him."""
        with self._cond:
            self._bye = True
            self._moved()
        if not self.asked:
            self._remember(False)

    def _remember(self, asked: bool) -> None:
        if self._mark is None:
            return
        try:
            if asked:
                self._mark.parent.mkdir(parents=True, exist_ok=True)
                self._mark.touch()
            else:
                self._mark.unlink(missing_ok=True)
        except OSError as exc:
            print(f"[handover] couldn't note whether a board asked: {type(exc).__name__}")

    def touch(self) -> None:
        """Something was told, or a setting changed: the document is worth fetching again."""
        with self._cond:
            self._moved()

    # -- the document --------------------------------------------------------------------------
    def export(self) -> dict:
        rev = self.rev  # first: anything told from here on moves it past this document
        told = {"prints": self.told.export() if self.told else {},
                "reminders": self.alarms.export() if self.alarms else {}}
        news = self.news.untold() if self.news else []
        mode, effort, song = self._mode(), self._effort(), self.song()
        with self._cond:
            doc = {"format": FORMAT, "boot": self.boot, "rev": rev, "state": self._state,
                   "ready": self._ready, "bye": self._bye, "mode": mode, "effort": effort,
                   "chat": list(self._chat), "told": told, "news": news, "song": song}
        while doc["chat"] and len(json.dumps(doc)) > BYTES_MAX:
            del doc["chat"][0]
        return doc

    def wait(self, since: int, timeout: float) -> dict:
        """The document, once `rev` isn't `since` any more or after `timeout` seconds."""
        if not self.asked:
            self.asked = True
            self._remember(True)
        with self._cond:
            self._cond.wait_for(lambda: self.rev != since, timeout)
        return self.export()

    # -- the other Appy's document ---------------------------------------------------------------
    def receive(self, data: dict) -> int:
        """Takes in the other's document; how many chat entries were new. ValueError (and
        nothing taken) when it isn't one."""
        if not isinstance(data, dict) or data.get("format") != FORMAT:
            raise ValueError("not a handover this Appy knows")
        chat, told = data.get("chat", []), data.get("told", {})
        if not isinstance(chat, list) or not isinstance(told, dict):
            raise ValueError("a handover needs a chat list and a told object")
        entries = sorted((_entry(e) for e in chat[-CHAT_KEEP:]), key=lambda e: e["at"])
        prints, reminders = told.get("prints", {}), told.get("reminders", {})
        if not (isinstance(prints, dict) and all(isinstance(v, list) for v in prints.values())
                and isinstance(reminders, dict)):
            raise ValueError("told must be prints and reminders")
        news = data.get("news", [])
        if not (isinstance(news, list) and all(isinstance(e, dict) for e in news)):
            raise ValueError("news must be a list of print events")
        with self._receiving:
            return self._take(data, entries, prints, reminders, news)

    def take_unanswered(self) -> list[dict]:
        """His words the other Appy never answered (it crashed, or the switch cut it off), for
        the model before its next turn: only then is it sure that no answer is coming."""
        with self._cond:
            left, self._unanswered = self._unanswered, []
        return left

    def _take(self, data: dict, entries: list[dict], prints: dict, reminders: dict,
              news: list[dict]) -> int:
        with self._cond:
            new = []
            for entry in entries:
                if entry["id"] not in self._known:
                    self._known.append(entry["id"])
                    new.append(entry)
            if new:
                merged = sorted([*self._chat, *new], key=lambda e: e["at"])
                self._chat = deque(merged, maxlen=CHAT_KEEP)
            waiting = self._unanswered + new
            cut = next((i for i in range(len(waiting), 0, -1) if waiting[i - 1]["who"] == "appy"), 0)
            exchange, self._unanswered = waiting[:cut], waiting[cut:]
            adopt = self._adopt == "always" or not (self.first.is_set() or self._spoken)
        fresh = self.told.merge(prints) if self.told else []
        if self.alarms:
            self.alarms.merge(reminders)
        mode, effort = data.get("mode"), data.get("effort")
        if adopt and self.on_settings and isinstance(mode, str) and isinstance(effort, str):
            self.on_settings(mode, effort)
        if self.on_told:
            for job, kind in fresh:
                self.on_told(job, kind)
        if self.on_news:  # after what was told
            for event in news[:NEWS_MAX]:
                self.on_news(event)
        self.on_song(data.get("song"))
        if new and self.on_chat:
            self.on_chat(new)
        if exchange and self.on_exchange:
            self.on_exchange(exchange)
        with self._cond:
            if new or fresh:
                self._moved()
        self.first.set()  # last: whoever waits for it finds everything in place
        return len(new)
