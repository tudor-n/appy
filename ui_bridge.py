import asyncio
import json
import threading
import time
from typing import Callable, Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
import uvicorn


VALID_EFFORTS = ("none", "low", "medium", "high")
MEMORY_DECISIONS = ("accept", "deny", "edit")
USAGE_CARD_S = 14.0  # an announced usage card flies back after this (the overlay's CARD_LIFETIME)
MEMORY_KINDS = ("remember", "forget", "approved", "edited", "undo", "auto")
SEND_TO = ("smartboard", "tablet")  # where a screenshot can be sent (screenshots/send.py)


class UiBridge:
    def __init__(
        self,
        on_user_text: Optional[Callable[[str], None]] = None,
        on_set_effort: Optional[Callable[[str], None]] = None,
        get_effort: Optional[Callable[[], str]] = None,
        get_mode: Optional[Callable[[], str]] = None,
        on_compact: Optional[Callable[[], None]] = None,
        on_memory_decision: Optional[Callable[[str, str, Optional[str], Optional[str]], None]] = None,
        on_memory_undo: Optional[Callable[[Optional[list]], None]] = None,
        on_memory_auto_approve: Optional[Callable[[bool], None]] = None,
        on_desk_done: Optional[Callable[[str], None]] = None,
        on_desk_undone: Optional[Callable[[str], None]] = None,
        on_desk_open: Optional[Callable[[str, str], None]] = None,
        on_desk_projects: Optional[Callable[[], None]] = None,
        on_desk_undo: Optional[Callable[[Optional[list]], None]] = None,
        on_usage_card_closed: Optional[Callable[[], None]] = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.app = FastAPI()
        self.clients: set[WebSocket] = set()
        self.taps: list[Callable[[dict], None]] = []
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.on_user_text = on_user_text
        self.on_set_effort = on_set_effort
        self.get_effort = get_effort
        self.get_mode = get_mode
        self.on_compact = on_compact
        self.on_memory_decision = on_memory_decision
        self.on_memory_undo = on_memory_undo
        self.on_memory_auto_approve = on_memory_auto_approve
        self.on_desk_done = on_desk_done
        self.on_desk_undone = on_desk_undone
        self.on_desk_open = on_desk_open
        self.on_desk_projects = on_desk_projects
        self.on_desk_undo = on_desk_undo
        self.on_usage_card_closed = on_usage_card_closed
        self._clock = clock
        # The Claude usage card: replayed while a sticky one is up (like the desk card); an
        # announced one isn't, it fades. `_usage_until`: when it's gone (inf: until closed)
        self.last_usage: Optional[dict] = None
        self._usage_until = 0.0
        # The auto-approve setting, replayed too (the panel pill's menu shows it)
        self.last_settings: Optional[dict] = None
        # The review card's list, replayed (like the status) to clients that connect later
        self.last_proposals: Optional[dict] = None
        # The desk card, replayed too (cleared when it's closed)
        self.last_desk: Optional[dict] = None
        # The last status sent, replayed to clients that connect later. The overlay is
        # usually still reconnecting when "booting" goes out, and would otherwise sit
        # looking idle through the whole model load.
        self.last_status: Optional[dict] = None
        # How full the context is (the input pill's compact ring), replayed the same way
        self.last_context: Optional[dict] = None
        # The screenshots panel, replayed while it's open (screenshots/panel.py)
        self.last_screenshots: Optional[dict] = None
        # Its clicks (screenshots.build sets them): a thumbnail clicked (selected; the overlay
        # copies the image itself), one dropped on a target, its ✕
        self.on_screenshot_select: Optional[Callable[[str], None]] = None
        self.on_screenshot_send: Optional[Callable[[str, str], None]] = None
        self.on_screenshots_closed: Optional[Callable[[], None]] = None

        # Where the overlay settled, and whether it's light behind it (backdrop.py)
        self.on_placed: Optional[Callable[[dict], None]] = None
        self.light_behind: Optional[bool] = None

        @self.app.websocket("/ws")
        async def ws_endpoint(ws: WebSocket):
            await ws.accept()
            self.clients.add(ws)
            try:
                for payload in self.replay():
                    await ws.send_json(payload)
                while True:
                    raw = await ws.receive_text()
                    try:
                        data = json.loads(raw)
                    except json.JSONDecodeError:
                        print(f"[ui] ignoring malformed message: {raw[:80]!r}")
                        continue
                    self.handle(data)
            except WebSocketDisconnect:
                pass
            finally:
                self.clients.discard(ws)

    def replay(self) -> list[dict]:
        """What a UI that connects now is told first, so it shows what's going on: the effort
        picker, the mode's resting face, the status (the overlay is usually still reconnecting
        when "booting" goes out), the review list, the settings, the desk and usage cards (or
        that they're closed: a UI can outlive the brain), the compact ring and the screenshots
        panel (or that it's closed)."""
        out = []
        if self.get_effort:
            out.append({"type": "effort", "value": self.get_effort()})
        if self.get_mode:
            out.append({"type": "mode", "value": self.get_mode()})
        for payload in (self.last_status, self.last_proposals, self.last_settings):
            if payload:
                out.append(payload)
        out.append(self.last_desk or {"type": "desk_card_close"})
        out.append(self.last_usage or {"type": "usage_card_close"})
        if self.last_context:
            out.append(self.last_context)
        out.append(self.last_screenshots or {"type": "screenshots_close"})
        if self.on_placed:
            if self.light_behind is not None:
                out.append({"type": "backdrop", "light": self.light_behind})
            out.append({"type": "backdrop", "light": None})  # asks where it is
        return out

    def handle(self, data, source: str = "overlay") -> None:
        """A message from a UI: the overlay's WebSocket (`source` "overlay"), or the Lab Hub
        through the tablet server ("hub"); see PROTOCOL.md, "UI → backend". Anything
        malformed is ignored."""
        if not isinstance(data, dict):
            return
        kind = data.get("type")
        if kind == "user_text" and self.on_user_text:
            text = str(data.get("text", "")).strip()
            if text:
                # The other screen shows it too, as the user's bubble. The overlay draws its
                # own typed message, so its text goes to the taps only (the hub); the hub's
                # goes to everyone (the hub draws it when it comes back).
                echo = {"type": "transcript", "text": text, "is_final": True}
                if source == "hub":
                    self.emit(echo)
                else:
                    self._tap(echo)
                self.on_user_text(text)
        elif kind == "compact" and self.on_compact:
            self.on_compact()
        elif kind == "memory_decision" and self.on_memory_decision:
            slug, decision = data.get("slug"), data.get("decision")
            text = data.get("text")
            if not isinstance(slug, str) or not slug or decision not in MEMORY_DECISIONS:
                return
            if decision == "edit" and not (isinstance(text, str) and text.strip()):
                return
            before = data.get("before")
            if decision != "edit" or not isinstance(before, str):
                before = None
            self.on_memory_decision(slug, decision, text if decision == "edit" else None, before)
        elif kind == "memory_undo" and self.on_memory_undo:
            # `commits`: exactly the changes a pill's Undo means (newest first)
            commits = data.get("commits")
            if commits is None:
                self.on_memory_undo(None)
            elif (isinstance(commits, list) and commits
                  and all(isinstance(c, str) and c for c in commits)):
                self.on_memory_undo(commits)
        elif kind == "memory_auto_approve" and self.on_memory_auto_approve:
            if isinstance(data.get("on"), bool):
                self.on_memory_auto_approve(data["on"])
        elif kind in ("desk_done", "desk_undone"):
            cb = self.on_desk_done if kind == "desk_done" else self.on_desk_undone
            item_id = data.get("id")
            if cb and isinstance(item_id, str) and item_id:
                cb(item_id)
        elif kind == "desk_open" and self.on_desk_open:
            slug, part = data.get("slug"), data.get("part")
            if isinstance(slug, str) and slug:
                self.on_desk_open(slug, part if isinstance(part, str) and part else "overview")
        elif kind == "desk_projects" and self.on_desk_projects:
            self.on_desk_projects()
        elif kind == "desk_undo" and self.on_desk_undo:
            commits = data.get("commits")
            if commits is None:
                self.on_desk_undo(None)
            elif (isinstance(commits, list) and commits
                  and all(isinstance(c, str) and c for c in commits)):
                self.on_desk_undo(commits)
        elif kind == "usage_card_closed":
            self.last_usage, self._usage_until = None, 0.0
            if self.on_usage_card_closed:
                self.on_usage_card_closed()
        elif kind == "screenshot_select":
            item_id = data.get("id")
            if self.on_screenshot_select and isinstance(item_id, str) and item_id:
                self.on_screenshot_select(item_id)
        elif kind == "screenshot_send":
            item_id, to = data.get("id"), data.get("to")
            if self.on_screenshot_send and isinstance(item_id, str) and item_id and to in SEND_TO:
                self.on_screenshot_send(item_id, to)
        elif kind == "screenshots_closed":
            self.last_screenshots = None
            if self.on_screenshots_closed:
                self.on_screenshots_closed()
        elif kind == "placed":
            if self.on_placed and source == "overlay":  # the board's page has no place on his desktop
                self.on_placed(data)
        elif kind == "set_effort" and self.on_set_effort:
            value = data.get("effort")
            if value in VALID_EFFORTS:
                self.on_set_effort(value)

    def start(self, host: str = "127.0.0.1", port: int = 8001):
        def _run():
            self.loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self.loop)
            config = uvicorn.Config(self.app, host=host, port=port, log_level="warning")
            server = uvicorn.Server(config)
            self.loop.run_until_complete(server.serve())

        threading.Thread(target=_run, daemon=True).start()

    def add_tap(self, tap: Callable[[dict], None]) -> None:
        """`tap(payload)` sees every message emitted to the overlay, in the emitting thread,
        whether or not an overlay is connected (the Lab Hub keeps its chat and state from them).
        It must be quick; an exception in it is printed and ignored."""
        self.taps.append(tap)

    def _tap(self, payload: dict) -> None:
        for tap in self.taps:
            try:
                tap(payload)
            except Exception as exc:
                print(f"[ui] tap failed: {type(exc).__name__}: {exc}")

    def emit(self, payload: dict):
        self._tap(payload)
        if not self.loop or not self.clients:
            return

        async def _send_all():
            dead = []
            for ws in list(self.clients):
                try:
                    await ws.send_json(payload)
                except Exception:
                    dead.append(ws)
            for ws in dead:
                self.clients.discard(ws)

        asyncio.run_coroutine_threadsafe(_send_all(), self.loop)

    def backdrop(self, light: bool):
        self.light_behind = light
        self.emit({"type": "backdrop", "light": light})

    def wake(self):
        self.emit({"type": "wake"})

    def transcript(self, text: str, is_final: bool = True):
        self.emit({"type": "transcript", "text": text, "is_final": is_final})

    def status(self, state: str, label: str = ""):
        self.last_status = {"type": "status", "state": state, "label": label or state}
        self.emit(self.last_status)

    def response(self, text: str, expression: str = "neutral"):
        self.emit({"type": "response", "text": text, "expression": expression})

    def response_cut(self, text: str, bubbles: int):
        """He was cut off: his last `bubbles` bubbles become one with `text`, what was heard of them
        (none when that's nothing)."""
        self.emit({"type": "response_cut", "text": text, "bubbles": bubbles})

    def context(self, tokens: int, limit: int):
        """How full the conversation is: `tokens` leaves out the fixed system prompt and
        tool schemas, and `limit` is the room it has before it's compacted automatically
        (COMPACT_AT minus that fixed part). The input pill's compact ring fills up towards it."""
        self.last_context = {"type": "context", "tokens": max(0, int(tokens)),
                             "limit": max(1, int(limit))}
        self.emit(self.last_context)

    def effort(self, value: str):
        self.emit({"type": "effort", "value": value})

    def mode(self, value: str):
        """Appy's mode ("banter" | "focus"): the overlay rests on the focused face in focus."""
        self.emit({"type": "mode", "value": value})

    def memory_proposals(self, items: list):
        """The whole review list (empty = nothing to review); see PROTOCOL.md."""
        self.last_proposals = {"type": "memory_proposals", "items": items}
        self.emit(self.last_proposals)

    def memory_settings(self, auto_approve: bool):
        self.last_settings = {"type": "memory_settings", "auto_approve": bool(auto_approve)}
        self.emit(self.last_settings)

    def memory_committed(self, kind: str, summary: str, facts=(), dropped=(), commit: str = ""):
        """`facts`/`dropped`: the sentences the change added and removed (the overlay's
        memory pill lists them); `commit`: so the pill's Undo can name exactly this one."""
        self.emit({"type": "memory_committed", "kind": kind, "summary": summary,
                   "facts": list(facts), "dropped": list(dropped), "commit": commit or ""})

    def memory_error(self, text: str):
        """A memory action failed (e.g. an undo): shown in the chat."""
        self.emit({"type": "memory_error", "text": text})

    def desk_card(self, payload: dict):
        """Show (or refresh) the desk card; replayed to clients that connect later."""
        self.last_desk = {"type": "widget", "widget": "desk", **payload}
        self.emit(self.last_desk)

    def desk_card_close(self):
        self.last_desk = None
        self.emit({"type": "desk_card_close"})

    def usage_card(self, card: dict):
        """Show the Claude usage card (claude_usage.card). Sticky: it stays (and is replayed
        to clients that connect later) until usage_card_close or a click; not sticky: it
        flies back by itself after ~14 s, like the weather card."""
        payload = {"type": "widget", **card}
        if card.get("sticky"):
            self.last_usage, self._usage_until = payload, float("inf")
        elif not self.usage_card_open() or self.last_usage is None:
            self.last_usage, self._usage_until = None, self._clock() + USAGE_CARD_S
        self.emit(payload)

    def usage_card_close(self):
        self.last_usage, self._usage_until = None, 0.0
        self.emit({"type": "usage_card_close"})

    def usage_card_open(self) -> bool:
        """Whether the usage card is up as far as the brain knows (for "put it away")."""
        return self._clock() < self._usage_until

    def desk_committed(self, kind: str, summary: str, commit: str = "", what: str = "",
                       detail: str = "", new_project: str = ""):
        """A desk change, shown as a pill in the chat; `commit`: so its Undo can name it.
        `what` changed ("task", "spec", "project", ...) and `detail` (its line when the pill
        unfolds) let the pill count changes ("Filed 2 tasks"); `new_project`: one it made."""
        self.emit({"type": "desk_committed", "kind": kind, "summary": summary,
                   "commit": commit, "what": what, "detail": detail,
                   "new_project": new_project})

    def desk_error(self, text: str):
        """A desk action failed: shown in the chat."""
        self.emit({"type": "desk_error", "text": text})

    def screenshots(self, items: list, selected: Optional[str]):
        """Open the screenshots panel, or refresh it in place; replayed while it's open."""
        self.last_screenshots = {"type": "screenshots", "items": items, "selected": selected}
        self.emit(self.last_screenshots)

    def screenshots_close(self):
        self.last_screenshots = None
        self.emit({"type": "screenshots_close"})

    def screenshot_sent(self, item_id: str, to: str, error: Optional[str] = None):
        """A screenshot dropped on a target was sent (or why not)."""
        self.emit({"type": "screenshot_sent", "id": item_id, "to": to, "error": error})

    def note(self, note_id: str, text: str, at: str):
        """A note typed on the tablet: a "from the tablet" bubble that copies on click.
        `at` is its time, "14:02"."""
        self.emit({"type": "note", "id": note_id, "text": text, "at": at})

    def widget(self, card: dict):
        """Show a card next to Appy; `card` carries its own "widget" kind (see PROTOCOL.md)."""
        self.emit({"type": "widget", **card})