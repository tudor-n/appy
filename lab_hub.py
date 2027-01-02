"""The Lab Hub: the 60" board in the lab (a kiosk laptop on the TV, repo lab-hub) as Appy's
second screen. It reads one JSON snapshot of what its cards show from the tablet server,
GET /api/tablet/hub, and long-polls GET /api/tablet/hub/wait for Appy's state and chat.

Its sources (the printer, the music, the desk, Claude sessions, the strips, Dummy, what's on
the tablet, and the workstation, the NAS and the Mac mini from lab_hosts.py's pollers) are read on a background
thread, each on its own schedule and in its own try, so a source that's down or slow never
holds up the others, and a request never waits on one. A source that failed its last read keeps
its last good value and is listed in `stale`.

The snapshot's `appy` also carries how long Appy has been up and how full his context is (the
last `context` the overlay was told), so a board that loads has them before the feed says more.

Appy himself on the board is the overlay's twin: `UiFeed` keeps every message the overlay is
sent (UiBridge.add_tap) for the board to long-poll, GET /api/tablet/hub/ui, and the board's
clicks come back as the overlay's own messages, POST /api/tablet/hub/ui (UiBridge.handle).
POST /api/tablet/hub/switch flips a power strip outlet or the LED strip from the strip panel.
The board's drops are what Appy has put on the tablet (its SHOWN list): `drops` lists them, and
GET /api/tablet/hub/drops/<id> opens one.
The `model` card is what's open in Bambu Studio and what's printing (bambu_model.py, on its own
thread); GET /api/tablet/hub/model/<id> is its STL.
The smartboard's pictures (screenshots/): Appy tells the board of a picture Tudor sent it with a
board-only feed message (`smartboard_push`, `UiFeed.push`, repeated in every reset until the
board acks it), GET /api/tablet/hub/pictures/<id> (and /thumb) serves it, POST
/api/tablet/hub/smartboard/ack acks it, POST /api/tablet/hub/smartboard/page brings a page back
(a PNG), and the `pictures` card is the board's strip of what was sent. The overlay's screenshots
panel messages (OVERLAY_ONLY) never reach the board.
POST /api/tablet/hub/read (a PNG of handwriting, handwriting.py) answers with its text: nothing is
said or kept, the board sends it as `user_text` once Tudor has checked it.
POST /api/tablet/hub/dummy {"action": "wake"} wakes Dummy up, which moves the arm: it exists only
with APPY_HUB_WAKE=1, and the board has no button for it until Tudor decides it should.

It's served only to a paired device on the LAN (the tablet's pairing and guard), the same way
the workbench tablet is: "pair the hub" gives the code. APPY_LAB_HUB=0 turns it off."""
from __future__ import annotations

import json
import secrets
import threading
import time
from collections import deque
from datetime import date, datetime
from pathlib import Path
from typing import Callable

from talked_over import cut_bubbles

CHAT_LINES = 6          # Appy's chat bubble on the board shows the last few lines
TEXT_MAX = 400          # a line longer than this is cut
REFRESH_S = 5.0         # the default for a source; the slow ones ask for more
TICK_S = 1.0
# Read on a thread of their own: the strip CLI tries for up to a minute when the strip is off Wi-Fi,
# and every other card stood still meanwhile
SLOW_CARDS = ("home",)
TODO_ITEMS = 20          # the hub shows as many as its card has room for (it can be resized)
PROJECTS = 12
AGENTS = 12
AGENT_MAX_AGE_S = 6 * 3600  # a finished Claude session stays on the AGENTS card this long
STATES = ("idle", "listening", "booting", "thinking", "compacting", "speaking")
FEED_KEEP = 300         # the board catches up on this many of the overlay's messages
HISTORY_KEEP = 60       # ...and a board that (re)loads gets this much of the chat back
# The overlay's messages that are the chat's history (a board that loads shows them again)
CHAT_KINDS = ("transcript", "response", "note", "memory_committed", "memory_error",
              "desk_committed", "desk_error")
UI_ACTIONS = ("user_text", "set_effort", "compact", "memory_decision", "memory_undo",
              "memory_auto_approve", "desk_done", "desk_undone", "desk_open", "desk_projects",
              "desk_undo", "usage_card_closed")
# The overlay's screenshots panel: for the overlay only (its paths are the workstation's files)
OVERLAY_ONLY = ("screenshots", "screenshots_close", "screenshot_sent", "backdrop")
SWITCH_S = 120.0        # a switch still "switching" after this is given up on
WAKE_S = 240.0          # a wake-up still "waking" after this is given up on (it allows ~2 min)
# Where a drop came from, by the ShownStore kind that made it: a "look" is a screenshot of the
# workstation's screen, a "whiteboard" a photo of the lab's whiteboard read by whiteboard/, a
# "text" what Appy wrote with show_on_tablet. Nothing arrives from the phone yet.
# A "screenshot" is one of Tudor's own put on the tablet from his screenshots panel, a "smartboard"
# a page that came back from the smartboard (screenshots/send.py)
DROP_FROM = {"look": "workstation", "whiteboard": "whiteboard", "text": "appy",
             "screenshot": "workstation", "smartboard": "smartboard"}
# When Appy started (monotonic), for the board's uptime: main.py imports this module first thing
STARTED = time.monotonic()


def _cut(text: str) -> str:
    return text if len(text) <= TEXT_MAX else text[:TEXT_MAX - 1] + "…"


class Source:
    def __init__(self, name: str, read: Callable[[], object], every_s: float = REFRESH_S):
        self.name, self.read, self.every_s = name, read, every_s
        self.value = None
        self.ok = False
        self.read_at = 0.0     # monotonic: when it was last read (well or not)
        self.good_at = None    # wall clock: when it last gave a value


class UiFeed:
    """The overlay's messages for the board: a numbered list it long-polls. A board that has
    nothing yet (it doesn't know this `boot`: it just loaded, or Appy restarted) or fell too far
    behind gets `reset`: the chat so far, then what a newly connected overlay is told."""

    def __init__(self, bridge, monotonic: Callable[[], float] = time.monotonic):
        self.bridge = bridge
        self.monotonic = monotonic
        self.boot = secrets.token_hex(4)
        self.seq = 0
        self._cond = threading.Condition()
        self._items: deque[tuple[int, dict]] = deque(maxlen=FEED_KEEP)
        self._history: deque[dict] = deque(maxlen=HISTORY_KEEP)
        # Board-only messages a reset repeats (screenshots.smartboard.Smartboard.pending)
        self.board_replay: Callable[[], list[dict]] | None = None
        self.allow: Callable[[], None] = lambda: None  # raises LookupError: the lite Appy on standby

    def on_ui(self, payload: dict) -> None:  # a UiBridge tap
        if not isinstance(payload, dict) or not isinstance(payload.get("type"), str):
            return
        if payload["type"] in OVERLAY_ONLY:
            return
        with self._cond:
            self.seq += 1
            self._items.append((self.seq, payload))
            kind = payload["type"]
            if kind == "response_cut":
                cut_bubbles(self._history, lambda m: m["type"] == "response", payload["text"], payload["bubbles"])
            if kind in CHAT_KINDS and not (kind == "transcript" and payload.get("is_final") is False):
                # stamped, so a board that loads later shows each bubble's own time
                self._history.append({**payload, "_at": time.strftime("%H:%M"), "_ts": time.time()})
            self._cond.notify_all()

    def take(self, entries: list[dict]) -> None:
        """Chat the other Appy had (handover.py), sorted into the history by time. A new `boot`
        makes every board, a waiting one too, start over with it."""
        with self._cond:
            shown = [{"type": "transcript", "text": e["text"], "is_final": True} if e["who"] == "you"
                     else {"type": "response", "text": e["text"], "expression": "neutral"}
                     for e in entries]
            for message, e in zip(shown, entries):
                message.update(_at=time.strftime("%H:%M", time.localtime(e["at"])), _ts=e["at"])
            self._history = deque(sorted([*self._history, *shown], key=lambda m: m["_ts"]),
                                  maxlen=HISTORY_KEEP)
            self.boot = secrets.token_hex(4)
            self._cond.notify_all()

    def wait(self, since: int, boot: str, timeout: float) -> dict:
        deadline = self.monotonic() + timeout
        with self._cond:
            fresh = boot != self.boot or since < 0 or since > self.seq
            if not fresh:
                while self.seq == since and boot == self.boot:
                    left = deadline - self.monotonic()
                    if left <= 0:
                        break
                    self._cond.wait(left)
                oldest = self._items[0][0] if self._items else self.seq + 1
                fresh = since + 1 < oldest or boot != self.boot  # the other Appy's chat came in
            boot = self.boot
            if fresh:
                messages = [{k: v for k, v in m.items() if k != "_ts"} for m in self._history]
                seq = self.seq
            else:
                messages = [p for n, p in self._items if n > since]
                seq = self.seq
        if fresh:
            messages += [m for m in self.bridge.replay() if m.get("type") not in OVERLAY_ONLY]
            if self.board_replay is not None:
                try:
                    messages += list(self.board_replay())
                except Exception as exc:
                    print(f"[hub] board replay: {type(exc).__name__}: {exc}")
        return {"boot": boot, "seq": seq, "reset": fresh, "messages": messages}

    def push(self, payload: dict) -> None:
        """A message for the board only (a `smartboard_push`): numbered like the others, never
        sent to the overlay and not part of the chat a reset brings back."""
        with self._cond:
            self.seq += 1
            self._items.append((self.seq, dict(payload)))
            self._cond.notify_all()

    def act(self, message) -> None:
        """A click on the board, as the overlay would send it."""
        if not isinstance(message, dict) or message.get("type") not in UI_ACTIONS:
            raise ValueError("not something the board can send")
        self.allow()
        self.bridge.handle(message, source="hub")


class LabHub:
    def __init__(self, sources: dict[str, tuple[Callable[[], object], float] | Callable[[], object]],
                 version: str | None = None, clock: Callable[[], float] = time.time,
                 monotonic: Callable[[], float] = time.monotonic, started: float | None = None):
        self.version_name = version or ""
        self.clock, self.monotonic = clock, monotonic
        self.started = STARTED if started is None else started  # on `monotonic`'s clock
        self._sources = []
        for name, spec in sources.items():
            read, every = spec if isinstance(spec, tuple) else (spec, REFRESH_S)
            self._sources.append(Source(name, read, every))
        self._cond = threading.Condition()
        self.version = 1
        self._state = "idle"
        self._lines: deque[dict] = deque(maxlen=CHAT_LINES)
        self._context: dict | None = None     # the last UiBridge.context: {tokens, limit}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.feed: UiFeed | None = None          # set by main.py (the overlay's twin)
        self.handover = None                     # a handover.Handover, set by main.py: its routes
        # The lite Appy's (lite.py), left alone by main.py: `on_role(body)` is hub-server telling
        # him whether he's the board's Appy; `gate(source)` whether a source may be read now;
        # `allow()` raises LookupError when a switch isn't his to flip
        self.on_role: Callable[[dict], dict] | None = None
        self.gate: Callable[[str], bool] = lambda name: True
        self.allow: Callable[[], None] = lambda: None
        self._switcher: Callable[[str, bool], None] | None = None
        self._switching: dict[str, dict] = {}    # name -> {"on", "since"}
        self._switch_error: dict | None = None
        self._has_led = False
        # The board's PROJECTS card opens a project in place: (slug, part) -> the desk card's
        # payload for it, built without showing it anywhere else (main.py sets it)
        self.desk_build: Callable[[str, str], dict] | None = None
        # The tablet's ShownStore (build() sets it): the drops' content is read from it
        self.store = None
        # Dummy's wake-up (Robots.wake_for_hub; build() sets it only with APPY_HUB_WAKE=1): it moves
        # the arm. `after_wake` asks the DUMMY card's probe again (its "down" is cached a minute)
        self._waker: Callable[[], dict] | None = None
        self.after_wake: Callable[[], None] | None = None
        self.wake_busy: Callable[[], bool] = lambda: False  # a voice wake-up or bedtime running
        self._waking: float | None = None        # monotonic: when the wake-up started
        self._wake_n = 0                          # which wake-up is the current one
        self._wake_error: dict | None = None
        # The screenshots library and the smartboard's pushes (screenshots.Screenshots.attach_hub);
        # `on_page(item)`: a page came back from the board
        self.library = None
        self.smartboard = None
        self.on_page: Callable[[dict], None] | None = None
        # Tudor's handwriting on the board -> text (a handwriting.Reader; main.py and lite.py set it)
        self.reader = None
        # What's open in Bambu Studio and what's printing (a bambu_model.BambuModel; build() sets it)
        self.models = None
        # The NAS and the Mac (lab_hosts.HostPoller), and the model: polled on their own threads,
        # started and stopped with the hub; their sources only read what they last got
        self.pollers: list = []

    # -- the feed the board long-polls ---------------------------------------------------------
    def _changed(self) -> None:  # call with self._cond held
        self.version += 1
        self._cond.notify_all()

    def wait(self, since: int, timeout: float) -> int:
        """The version, once it's past `since` or after `timeout` seconds."""
        deadline = self.monotonic() + timeout
        with self._cond:
            while self.version == since:
                left = deadline - self.monotonic()
                if left <= 0:
                    break
                self._cond.wait(left)
            return self.version

    # -- what the overlay is told (UiBridge.add_tap) ------------------------------------------
    def on_ui(self, payload: dict) -> None:
        kind = payload.get("type") if isinstance(payload, dict) else None
        if kind == "status" and payload.get("state") in STATES:
            with self._cond:
                if payload["state"] != self._state:
                    self._state = payload["state"]
                    self._changed()
        elif kind == "context" and isinstance(payload.get("tokens"), int) and isinstance(payload.get("limit"), int):
            context = {"tokens": payload["tokens"], "limit": payload["limit"]}
            with self._cond:
                if context != self._context:
                    self._context = context
                    self._changed()
        elif kind == "transcript" and payload.get("is_final", True):
            self._line("you", payload.get("text"))
        elif kind == "response":
            self._line("appy", payload.get("text"))
        elif kind == "response_cut":
            with self._cond:
                cut_bubbles(self._lines, lambda e: e["who"] == "appy", _cut(payload["text"]), payload["bubbles"])
                self._changed()
        elif kind == "desk_committed":
            # a tick, an add, an undo: the TO DO and PROJECTS cards are read again right away
            for src in self._sources:
                if src.name in ("todo", "projects"):
                    src.read_at = 0.0

    def take(self, entries: list[dict]) -> None:
        """Chat the other Appy had (handover.py), sorted into the last few lines by time."""
        new = [{"who": e["who"], "text": _cut(e["text"]), "at": round(e["at"])} for e in entries]
        with self._cond:
            self._lines = deque(sorted([*self._lines, *new], key=lambda x: x["at"]), maxlen=CHAT_LINES)
            self._changed()

    def _line(self, who: str, text) -> None:
        text = _cut((text or "").strip()) if isinstance(text, str) else ""
        if not text:
            return
        with self._cond:
            self._lines.append({"who": who, "text": text, "at": round(self.clock())})
            self._changed()

    # -- the strip panel's switches ------------------------------------------------------------
    def switch_names(self) -> list[str]:
        home = next((s for s in self._sources if s.name == "home"), None)
        value = home.value if home and isinstance(home.value, dict) else {}
        names = list((value.get("outlets") or {}).keys())
        return names + (["led"] if value.get("led") is not None or self._has_led else [])

    def switch(self, name, on) -> None:
        """Flip an outlet (or "led") from the board. It runs on its own thread (the strip can
        take a minute when it's off Wi-Fi); the panel shows it as switching until it's done,
        then the HOME source is read again right away."""
        if self._switcher is None:
            raise KeyError("no strip")
        if not isinstance(name, str) or name not in self.switch_names():
            raise ValueError("no switch by that name")
        if not isinstance(on, bool):
            raise ValueError("on must be true or false")
        self.allow()
        with self._cond:
            if name in self._switching:
                raise LookupError(f"{name} is still switching")
            self._switching[name] = {"on": on, "since": self.monotonic()}
            self._changed()
        threading.Thread(target=self._do_switch, args=(name, on), daemon=True,
                         name=f"hub-switch-{name}").start()

    def _do_switch(self, name: str, on: bool) -> None:
        error = None
        try:
            error = self._switcher(name, on)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
        home = next((s for s in self._sources if s.name == "home"), None)
        if home is not None:
            if not error and isinstance(home.value, dict):  # or it shows the old state till it's read
                value = {**home.value, "outlets": dict(home.value.get("outlets") or {})}
                if name == "led":
                    value["led"] = on
                else:
                    value["outlets"][name] = on
                home.value = value
            home.read_at = 0.0  # read it again on the next tick
        with self._cond:
            self._switching.pop(name, None)
            self._switch_error = ({"name": name, "text": str(error)[:200], "at": round(self.clock())}
                                  if error else None)
            self._changed()

    # -- Dummy's wake-up ------------------------------------------------------------------------
    def dummy(self, action) -> None:
        """POST /api/tablet/hub/dummy {"action": "wake"}: wake Dummy up. THIS MOVES THE ARM (power,
        his app, Live on, the start pose, a stretch). It runs on its own thread; the DUMMY card shows
        `waking` until it's done, then `error` if it failed. Off unless APPY_HUB_WAKE=1 (KeyError)."""
        if self._waker is None:
            raise KeyError("no wake-up")
        if action != "wake":
            raise ValueError("action must be \"wake\"")
        if self.wake_busy():
            raise LookupError("Dummy is already waking up or going to bed")
        with self._cond:
            if self._waking is not None and self.monotonic() - self._waking < WAKE_S:
                raise LookupError("Dummy is already waking up")
            self._waking, self._wake_error = self.monotonic(), None
            self._wake_n += 1
            mine = self._wake_n
            self._changed()
        threading.Thread(target=self._do_wake, args=(mine,), daemon=True,
                         name="hub-dummy-wake").start()

    def _do_wake(self, mine: int = 0) -> None:
        try:
            result = self._waker()
        except Exception as exc:
            result = {"error": f"{type(exc).__name__}: {exc}"}
        error = result.get("error") if isinstance(result, dict) else "no answer"
        if isinstance(result, dict) and result.get("busy"):
            error = None  # another wake-up or bedtime had him: that one says how it went
        if self.after_wake is not None:
            try:
                self.after_wake()
            except Exception:
                pass
        dummy = next((s for s in self._sources if s.name == "dummy"), None)
        if dummy is not None:
            dummy.read_at = 0.0  # read it again on the next tick
        with self._cond:
            if mine != self._wake_n:
                return  # given up on (WAKE_S) and a newer one started: that one owns the card
            self._waking = None
            self._wake_error = {"text": str(error)[:200], "at": round(self.clock())} if error else None
            self._changed()

    def desk(self, slug, part) -> dict:
        """A project as the desk card would show it, for the board's PROJECTS card."""
        if self.desk_build is None:
            raise KeyError("no desk")
        if not isinstance(slug, str) or not slug.strip():
            raise ValueError("slug is missing")
        self.allow()
        part = part if part in ("overview", "spec", "tasks", "journal", "notes") else "overview"
        return self.desk_build(slug.strip(), part)

    def drop(self, drop_id, name: str | None = None) -> dict | Path:
        """A drop's content, for the board to open: an image's file, a text's blocks (as a dict),
        or, with `name`, the file of a diagram inside a text. Only what's on the tablet's SHOWN
        list is served: a screenshot Appy kept without showing it never leaves Appy this way.
        KeyError for anything else."""
        if self.store is None:
            raise KeyError("no tablet")
        item = next((i for i in self.store.shown() if i.get("id") == drop_id), None)
        if item is None:
            raise KeyError(drop_id)
        if name is None and item.get("type") != "image":
            return drop_text(item)
        if name is None:
            name = item.get("file")
        elif name not in {b.get("file") for b in item.get("blocks") or ()}:
            raise KeyError(name)
        path = self.store.path_of(name) if name else None
        if path is None:
            raise KeyError(name)
        return path

    def model(self, model_id) -> Path:
        """GET /api/tablet/hub/model/<id>: the STL of a model the `model` card named. KeyError for
        any other id, and for one that was too big."""
        if self.models is None:
            raise KeyError("no models")
        return self.models.path(model_id)

    # -- the smartboard's pictures ------------------------------------------------------------------
    def picture(self, item_id, thumb: bool = False) -> Path:
        """GET /api/tablet/hub/pictures/<id>[/thumb]: the PNG the board gets, or its thumbnail.
        Only a picture pushed to the board (pending) or in its strip: KeyError for anything else,
        so the panel's whole list never leaves Appy this way."""
        if self.smartboard is None or self.library is None:
            raise KeyError("no smartboard")
        if not isinstance(item_id, str) or not self.smartboard.servable(item_id):
            raise KeyError(item_id)
        try:
            if thumb:
                return self.library.thumb_now(item_id)
            return self.smartboard.copy(item_id) or self.library.board_copy(item_id)
        except (ValueError, OSError):
            raise KeyError(item_id) from None

    def smartboard_ack(self, ids, reason=None) -> int:
        """POST /api/tablet/hub/smartboard/ack {"ids": [...], "reason"?}."""
        if self.smartboard is None:
            raise KeyError("no smartboard")
        return self.smartboard.ack(ids, reason)

    def read_ink(self, png: bytes) -> str:
        """POST /api/tablet/hub/read: what Tudor wrote on the board, as text for him to check and
        send ("" when it isn't legible). ValueError: not a fitting PNG; handwriting.ReadError."""
        if self.reader is None:
            raise KeyError("no reader")
        return self.reader.read(png)

    def smartboard_page(self, png: bytes) -> dict:
        """POST /api/tablet/hub/smartboard/page: a page drawn on the board, kept in the board
        folder (ValueError if it isn't a fitting PNG); `on_page` hears of it."""
        if self.library is None or self.smartboard is None:
            raise KeyError("no smartboard")
        item = self.library.add_board_page(png)
        if self.on_page is not None:
            try:
                self.on_page(item)
            except Exception as exc:  # the page is saved: a hook failing mustn't undo that
                print(f"[hub] page hook failed: {type(exc).__name__}: {exc}")
        return item

    # -- the sources ---------------------------------------------------------------------------
    def add_source(self, name: str, read: Callable[[], object], every_s: float = REFRESH_S) -> None:
        """One more card, read like the others (screenshots' `pictures`, added after build)."""
        self._sources = self._sources + [Source(name, read, every_s)]

    def drop_source(self, name: str) -> None:
        """A card this Appy can't fill (the lite one has no Dummy)."""
        self._sources = [s for s in self._sources if s.name != name]

    def seed(self, name: str, value) -> None:
        """A card's last value from the other Appy: shown, and `stale` until this one's own first
        good read."""
        for src in self._sources:
            if src.name == name:
                src.value, src.ok, src.good_at, src.read_at = value, False, round(self.clock()), 0.0
                with self._cond:
                    self._changed()

    def expire(self) -> None:
        """The cards that may not be read now (`gate`) are old from here on: `stale`, and read
        first thing when they may be again."""
        for src in self._sources:
            if not self.gate(src.name):
                src.ok, src.read_at = False, 0.0

    def refresh(self, force: bool = False, slow: bool | None = None) -> None:
        """Reads every source that's due (all of them with `force`; `slow`: only the ones in
        SLOW_CARDS, or only the others). The background threads call this every TICK_S; tests
        call it directly."""
        changed = False
        for src in self._sources:
            if not self.gate(src.name) or (slow is not None and slow != (src.name in SLOW_CARDS)):
                continue
            if not force and src.read_at and self.monotonic() - src.read_at < src.every_s:
                continue
            src.read_at = self.monotonic()
            try:
                value = src.read()
            except Exception as exc:
                if src.ok:
                    print(f"[hub] {src.name}: {type(exc).__name__}: {exc}")
                src.ok = False
                continue
            if not src.ok or value != src.value:
                changed = True
            src.value, src.ok, src.good_at = value, True, round(self.clock())
        if changed:
            with self._cond:
                self._changed()

    def snapshot(self) -> dict:
        with self._cond:
            appy = {"state": self._state, "lines": list(self._lines), "version": self.version_name,
                    "uptime_s": max(0, round(self.monotonic() - self.started)), "context": self._context}
            version = self.version
        cards = {s.name: s.value for s in self._sources if s.good_at is not None}
        stale = [s.name for s in self._sources if not s.ok]
        if self._switcher is not None:
            now = self.monotonic()
            with self._cond:
                pending = {n: p["on"] for n, p in self._switching.items() if now - p["since"] < SWITCH_S}
                error = self._switch_error
            cards["strip"] = {"can_switch": True, "switching": pending, "error": error}
        if self._waker is not None and isinstance(cards.get("dummy"), dict):
            up = bool(cards["dummy"].get("up"))
            with self._cond:
                waking = self._waking is not None and self.monotonic() - self._waking < WAKE_S
                if up:
                    self._wake_error = None  # he's up now: an old failure isn't news
                error = self._wake_error
            cards["dummy"] = {**cards["dummy"], "can_wake": not up, "waking": waking, "error": error}
        return {"v": version, "at": round(self.clock()), "appy": appy, "cards": cards,
                "stale": stale}

    # -- running -------------------------------------------------------------------------------
    def start(self) -> None:
        if self._thread:
            return
        self._thread = threading.Thread(target=self._run, daemon=True, name="lab-hub")
        self._thread.start()
        if any(s.name in SLOW_CARDS for s in self._sources):
            threading.Thread(target=self._run, args=(True,), daemon=True, name="lab-hub-slow").start()
        for poller in self.pollers:
            poller.start()

    def _run(self, slow: bool = False) -> None:
        while not self._stop.is_set():
            self.refresh(slow=slow)
            self._stop.wait(TICK_S)

    def stop(self) -> None:
        self._stop.set()
        for poller in self.pollers:
            poller.stop()


# -- the card readers main.py hands it -----------------------------------------------------------
PRINTER_DETAIL = ("plate", "nozzle_mm", "filament", "temps", "speed", "started_at")


def printer_card(summary: dict, detail: dict | None = None) -> dict:
    """From Printer.summary(): what the MODEL tile shows; with Printer.detail(), what else the
    report says, for the Model screen (printer.detail: never the slicer's settings, which the
    report doesn't carry)."""
    card = {k: summary.get(k) for k in ("state", "file", "percent", "minutes_left", "layer",
                                         "layers", "error")}
    if detail is not None:
        card.update({k: detail.get(k) for k in PRINTER_DETAIL})
    return card


def _epoch(iso) -> int | None:
    try:
        return round(datetime.fromisoformat(iso).timestamp())
    except (TypeError, ValueError):
        return None


def drop_type(item: dict) -> str:
    """"image", "code" (a text that is nothing but code blocks: a snippet) or "text"."""
    if item.get("type") == "image":
        return "image"
    blocks = item.get("blocks") or []
    return "code" if blocks and all(b.get("t") == "code" for b in blocks) else "text"


def drops_card(shown: list) -> dict:
    """From ShownStore.shown(): what Appy has put on the screens (the tablet's SHOWN list), most
    recently shown first. A drop is one of those items. `seq` goes up each time something is
    shown (or shown again), so the board can tell which it hasn't opened yet; Appy doesn't know
    what the board has opened."""
    from tablet.store import SHOWN_MAX  # here: lab_hub doesn't load OpenCV for the other cards
    items = []
    for it in shown[:SHOWN_MAX]:
        kind = it.get("kind") or ""
        row = {"id": it.get("id") or "", "kind": kind, "type": drop_type(it),
               "caption": it.get("caption") or "", "from": DROP_FROM.get(kind, kind),
               "at": _epoch(it.get("shown_at") or it.get("created")),
               "seq": int(it.get("shown_seq") or 0), "group": it.get("group")}
        if row["type"] == "image":
            row.update(w=it.get("w"), h=it.get("h"))
        items.append(row)
    return {"items": items}


def drop_text(item: dict) -> dict:
    """A text drop for the board: its Markdown blocks (tablet/markdown.py), a drawn diagram as
    {"t": "img", "file", "w", "h"} (GET /api/tablet/hub/drops/<id>/<file>), and for a snippet
    its code as `text`."""
    blocks = []
    for b in item.get("blocks") or ():
        if b.get("t") == "img":
            blocks.append({"t": "img", "file": b.get("file"), "w": b.get("w"), "h": b.get("h")})
        else:
            blocks.append(b)
    out = {"id": item.get("id"), "type": drop_type(item), "caption": item.get("caption") or "",
           "blocks": blocks}
    if out["type"] == "code":
        out["text"] = "\n\n".join(b.get("text") or "" for b in blocks)
    return out


def todo_card(agenda: dict | None, today: date | None = None) -> dict:
    """From DeskClient.agenda() ({"items": [...], "total": n}). Raises when the desk can't be
    reached (None), so the card keeps its last good list instead of going empty."""
    if agenda is None:
        raise ConnectionError("the desk can't be reached")
    items = []
    for it in (agenda.get("items") or [])[:TODO_ITEMS]:
        items.append({"id": it.get("id") or "", "text": it.get("text") or "", "label": it.get("label") or "",
                      "overdue": bool(it.get("overdue")), "prio": it.get("prio"),
                      "kind": it.get("kind") or "task", "project": it.get("project")})
    return {"total": int(agenda.get("total") or len(items)), "items": items}


def projects_card(projects: list | None) -> list:
    """From DeskClient.projects(): the PROJECTS card, newest-touched first (as the desk sorts)."""
    if projects is None:
        raise ConnectionError("the desk can't be reached")
    return [{"slug": p.get("slug") or "", "title": p.get("title") or p.get("slug") or "",
             "open": int(p.get("open") or 0),
             "changed": p.get("changed") or ""} for p in projects[:PROJECTS]]


def agents_card(sessions, now: float) -> list:
    """From claude_sessions.Sessions: the AGENTS card. Live sessions, and finished ones for
    AGENT_MAX_AGE_S; waiting and failed first."""
    order = {"waiting": 0, "failed": 1, "running": 2, "finished": 3, "idle": 4}
    rows = []
    for s in sessions.all():
        if not sessions.is_alive(s.id) or (s.state in ("finished", "idle")
                                           and now - (s.since or 0) > AGENT_MAX_AGE_S):
            continue
        name = s.project or s.repo or (s.cwd.rstrip("/").rsplit("/", 1)[-1] if s.cwd else "claude")
        rows.append({"name": name, "branch": s.branch or "", "state": s.state,
                     "since": round(s.since or 0)})
    rows.sort(key=lambda r: (order.get(r["state"], 5), -r["since"]))
    return rows[:AGENTS]


ARM_LINKS = ("usb", "wifi", "sim")
DUMMY_STATE_S = 60.0    # the DUMMY card's /appy/state older than this is asked for again


def dummy_card(up: bool, link=None, now: Callable[[], float] = time.monotonic) -> dict:
    """The DUMMY card: `up` (his server answers a connect), and from the last /appy/state Appy's
    robot link read (RobotLink.last_state) `uptime_s` (his server.py's), `link` ("usb", "wifi",
    "sim", or null: lost) and `link_up_s` (since the arm link came up; null when lost or
    simulated), each counted on from when that state was read. All three are null while he's
    down, before a state was read, or from a RobotArmControl that doesn't say."""
    card = {"up": up, "uptime_s": None, "link": None, "link_up_s": None}
    last = getattr(link, "last_state", None) if up else None
    if not isinstance(last, tuple) or len(last) != 2:
        return card
    st, read_at = last
    if not isinstance(st, dict) or not isinstance(read_at, (int, float)):
        return card
    since = max(0, now() - read_at)
    count = lambda v: round(v + since) if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 else None
    card["uptime_s"] = count(st.get("uptime_s"))
    card["link"] = st.get("arm_link") if st.get("arm_link") in ARM_LINKS else None
    card["link_up_s"] = count(st.get("arm_up_s")) if card["link"] else None
    return card


class DummyState:
    """Keeps the DUMMY card's state from going stale with a RobotArmControl that has no "arm"
    event (the event pump re-reads it after "live", "arm" and a wake-up or bedtime's "done"):
    when the link's last state is older than DUMMY_STATE_S, `nudge()` asks his server for
    /appy/state on a thread of its own (a GET to his server.py, never the arm), at most once per
    DUMMY_STATE_S, so the hub's thread and a snapshot never wait on it."""

    def __init__(self, link, every_s: float = DUMMY_STATE_S, monotonic: Callable[[], float] = time.monotonic,
                 spawn: Callable[[Callable[[], None]], None] | None = None):
        self.link, self.every_s, self.monotonic = link, every_s, monotonic
        self.spawn = spawn or (lambda fn: threading.Thread(target=fn, daemon=True, name="hub-dummy-state").start())
        self._asked: float | None = None

    def nudge(self) -> None:
        now = self.monotonic()
        last = getattr(self.link, "last_state", None)
        if isinstance(last, tuple) and now - last[1] < self.every_s:
            return
        if self._asked is not None and now - self._asked < self.every_s:
            return
        self._asked = now
        self.spawn(self._ask)

    def _ask(self) -> None:
        try:
            self.link.state()
        except Exception as exc:  # RobotLink never raises; a fake might
            print(f"[hub] dummy state: {type(exc).__name__}: {exc}")


def home_card(led: bool | None, outlets: dict[str, bool | None]) -> dict:
    """The HOME tile's chips: the LED strip and the power strip's outlets (None: unknown)."""
    return {"led": led, "outlets": outlets}


def strip_switch(led_strip, power_strip, name: str, on: bool) -> str | None:
    """Flip `name` ("led", or a power strip outlet); the error, or None when it worked."""
    if name == "led":
        if led_strip is None:
            return "there's no LED strip"
        raw = led_strip.set(on=on)
    else:
        if power_strip is None:
            return "there's no power strip"
        raw = power_strip.switch(name, on)
    try:
        result = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return result.get("error") if isinstance(result, dict) and result.get("error") else None


def build(env, *, version: str | None, tablet, printer=None, dj=None, desk=None, sessions=None,
          led_strip=None, power_strip=None, robots=None, hosts=None, models=None,
          parse=None, fifi_watch=None) -> LabHub | None:
    """The hub with a source for each part that's there, or None without the tablet (it's
    served by the tablet's server) or with APPY_LAB_HUB=0. `parse`: (led_on, outlet_on), the
    strip readers from presence/state.py (tests pass their own). `hosts`: the NAS and the Mac's
    pollers (lab_hosts.from_env), each card read from what its own thread last got. `models`: the
    `model` card (bambu_model.from_env), read the same way. `fifi_watch`: her card's
    (robots/fifi_watch.py), when there are no `robots` (the lite Appy). Dummy's
    wake-up (`robots`, it moves the arm) only with APPY_HUB_WAKE=1: off until Tudor decides the
    board may."""
    if tablet is None or env.get("APPY_LAB_HUB", "1").strip() == "0":
        return None
    if parse is None:
        from presence.state import led_on, outlet_on
    else:
        led_on, outlet_on = parse
    sources: dict = {}
    if printer is not None:
        has_detail = callable(getattr(printer, "detail", None))
        sources["printer"] = (lambda: printer_card(printer.summary(),
                                                   printer.detail() if has_detail else None), 5.0)
    if dj is not None:
        sources["music"] = (dj.hub_now, 5.0)
    if desk is not None:
        sources["todo"] = (lambda: todo_card(desk.agenda()), 30.0)
        sources["projects"] = (lambda: projects_card(desk.projects()), 60.0)
    if sessions is not None:
        sources["agents"] = (lambda: agents_card(sessions, time.time()), 5.0)
    if led_strip is not None or power_strip is not None:
        names = [o.get("name") for o in (power_strip.outlets if power_strip else [])
                 if isinstance(o, dict) and o.get("name")]

        def home() -> dict:
            led = led_on(led_strip.status()) if led_strip is not None else None
            strip = power_strip.status() if power_strip is not None and names else ""
            card = home_card(led, {n: outlet_on(strip, n) for n in names})
            if led is None and all(on is None for on in card["outlets"].values()):
                raise RuntimeError("the strips don't answer")  # the last state stays, marked old
            return card
        sources["home"] = (home, 30.0)
    dummy_link = getattr(getattr(robots, "dummy", None), "link", None)
    dummy_state = DummyState(dummy_link) if dummy_link is not None else None

    def dummy() -> dict:
        up = bool(tablet.probe(tablet.dummy_url))
        if up and dummy_state is not None:
            dummy_state.nudge()  # a minute-old state is asked for again, off this thread
        return dummy_card(up, dummy_link)
    sources["dummy"] = (dummy, 15.0)
    if (fifi := fifi_watch or getattr(robots, "fifi_watch", None)) is not None:
        sources["fifi"] = (fifi.card, 5.0)  # what her watch last got: nothing is asked here
    store = getattr(tablet, "store", None)
    if store is not None:
        sources["drops"] = (lambda: drops_card(store.shown()), 5.0)
    pollers = [*(hosts or ()), *([models] if models is not None else [])]
    for poller in pollers:
        sources[poller.name] = (poller.read, REFRESH_S)
    hub = LabHub(sources, version=version)
    hub.store = store
    hub.pollers, hub.models = pollers, models
    if (robots is not None and getattr(robots, "dummy", None) is not None
            and env.get("APPY_HUB_WAKE", "0").strip() == "1"):
        hub._waker = robots.wake_for_hub
        hub.wake_busy = getattr(robots, "dummy_busy", hub.wake_busy)
        hub.after_wake = getattr(tablet.probe, "forget", None)
    if led_strip is not None or power_strip is not None:
        hub._has_led = led_strip is not None
        hub._switcher = lambda name, on: strip_switch(led_strip, power_strip, name, on)
    tablet.lab_hub = hub
    return hub
