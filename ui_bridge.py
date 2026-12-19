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
        # The whiteboard result card: always sticky, replayed until closed or replaced
        self.last_whiteboard: Optional[dict] = None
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

        @self.app.websocket("/ws")
        async def ws_endpoint(ws: WebSocket):
            await ws.accept()
            self.clients.add(ws)
            try:
                # Sync the UI's effort picker with the backend's current value
                if self.get_effort:
                    await ws.send_json({"type": "effort", "value": self.get_effort()})
                # ...and the mascot's resting face with the current mode
                if self.get_mode:
                    await ws.send_json({"type": "mode", "value": self.get_mode()})
                if self.last_status:
                    await ws.send_json(self.last_status)
                if self.last_proposals:
                    await ws.send_json(self.last_proposals)
                if self.last_settings:
                    await ws.send_json(self.last_settings)
                # The desk card, or that it's closed: the overlay outlives the brain, so a
                # card left up by an earlier run would otherwise linger
                await ws.send_json(self.last_desk or {"type": "desk_card_close"})
                await ws.send_json(self.last_usage or {"type": "usage_card_close"})
                await ws.send_json(self.last_whiteboard or {"type": "whiteboard_card_close"})
                if self.last_context:
                    await ws.send_json(self.last_context)
                while True:
                    raw = await ws.receive_text()
                    try:
                        data = json.loads(raw)
                    except json.JSONDecodeError:
                        print(f"[ui] ignoring malformed message: {raw[:80]!r}")
                        continue
                    if not isinstance(data, dict):
                        continue
                    kind = data.get("type")
                    if kind == "user_text" and self.on_user_text:
                        text = str(data.get("text", "")).strip()
                        if text:
                            self.on_user_text(text)
                    elif kind == "compact" and self.on_compact:
                        self.on_compact()
                    elif kind == "memory_decision" and self.on_memory_decision:
                        slug, decision = data.get("slug"), data.get("decision")
                        text = data.get("text")
                        if not isinstance(slug, str) or not slug or decision not in MEMORY_DECISIONS:
                            continue
                        if decision == "edit" and not (isinstance(text, str) and text.strip()):
                            continue
                        before = data.get("before")
                        if decision != "edit" or not isinstance(before, str):
                            before = None
                        self.on_memory_decision(slug, decision,
                                                text if decision == "edit" else None, before)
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
                            self.on_desk_open(slug, part if isinstance(part, str) and part
                                              else "overview")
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
                    elif kind == "whiteboard_card_closed":
                        self.last_whiteboard = None
                    elif kind == "set_effort" and self.on_set_effort:
                        value = data.get("effort")
                        if value in VALID_EFFORTS:
                            self.on_set_effort(value)
            except WebSocketDisconnect:
                pass
            finally:
                self.clients.discard(ws)

    def start(self, host: str = "127.0.0.1", port: int = 8001):
        def _run():
            self.loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self.loop)
            config = uvicorn.Config(self.app, host=host, port=port, log_level="warning")
            server = uvicorn.Server(config)
            self.loop.run_until_complete(server.serve())

        threading.Thread(target=_run, daemon=True).start()

    def emit(self, payload: dict):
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

    def wake(self):
        self.emit({"type": "wake"})

    def transcript(self, text: str, is_final: bool = True, origin: str | None = None):
        """What he said; `origin` "phone" when it came from the phone (the bubble says so)."""
        payload = {"type": "transcript", "text": text, "is_final": is_final}
        if origin:
            payload["from"] = origin
        self.emit(payload)

    def status(self, state: str, label: str = ""):
        self.last_status = {"type": "status", "state": state, "label": label or state}
        self.emit(self.last_status)

    def response(self, text: str, expression: str = "neutral"):
        self.emit({"type": "response", "text": text, "expression": expression})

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

    def whiteboard_card(self, card: dict):
        """Show the whiteboard result card (whiteboard job's `card`). It stays, and is
        replayed to clients that connect later, until a click or a newer card."""
        self.last_whiteboard = {"type": "widget", "widget": "whiteboard", **card}
        self.emit(self.last_whiteboard)

    def whiteboard_card_close(self):
        """Take the whiteboard card down (by voice) and forget it, so it isn't replayed."""
        self.last_whiteboard = None
        self.emit({"type": "whiteboard_card_close"})

    def whiteboard_card_open(self) -> bool:
        """Whether the whiteboard card is up as far as the brain knows (for "close the whiteboard")."""
        return self.last_whiteboard is not None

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

    def note(self, note_id: str, text: str, at: str):
        """A note typed on the tablet: a "from the tablet" bubble that copies on click.
        `at` is its time, "14:02"."""
        self.emit({"type": "note", "id": note_id, "text": text, "at": at})

    def widget(self, card: dict):
        """Show a card next to Appy; `card` carries its own "widget" kind (see PROTOCOL.md)."""
        self.emit({"type": "widget", **card})