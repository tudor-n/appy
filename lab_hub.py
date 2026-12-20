"""The Lab Hub: the 60" board in the lab (a kiosk laptop on the TV, repo lab-hub) as Appy's
second screen. It reads one JSON snapshot of what its cards show from the tablet server,
GET /api/tablet/hub, and long-polls GET /api/tablet/hub/wait for Appy's state and chat.

Its sources (the printer, the music, the desk, Claude sessions, the strips, Dummy) are read
on a background thread, each on its own schedule and in its own try, so a source that's down
or slow never holds up the others, and a request never waits on one. A source that failed its
last read keeps its last good value and is listed in `stale`.

It's served only to a paired device on the LAN (the tablet's pairing and guard), the same way
the workbench tablet is: "pair the hub" gives the code. APPY_LAB_HUB=0 turns it off."""
from __future__ import annotations

import threading
import time
from collections import deque
from datetime import date
from typing import Callable

CHAT_LINES = 6          # Appy's chat bubble on the board shows the last few lines
TEXT_MAX = 400          # a line longer than this is cut
REFRESH_S = 5.0         # the default for a source; the slow ones ask for more
TICK_S = 1.0
TODO_ITEMS = 20          # the hub shows as many as its card has room for (it can be resized)
PROJECTS = 12
AGENTS = 12
AGENT_MAX_AGE_S = 6 * 3600  # a finished Claude session stays on the AGENTS card this long
STATES = ("idle", "listening", "booting", "thinking", "compacting", "speaking")


class Source:
    def __init__(self, name: str, read: Callable[[], object], every_s: float = REFRESH_S):
        self.name, self.read, self.every_s = name, read, every_s
        self.value = None
        self.ok = False
        self.read_at = 0.0     # monotonic: when it was last read (well or not)
        self.good_at = None    # wall clock: when it last gave a value


class LabHub:
    def __init__(self, sources: dict[str, tuple[Callable[[], object], float] | Callable[[], object]],
                 version: str | None = None, clock: Callable[[], float] = time.time,
                 monotonic: Callable[[], float] = time.monotonic):
        self.version_name = version or ""
        self.clock, self.monotonic = clock, monotonic
        self._sources = []
        for name, spec in sources.items():
            read, every = spec if isinstance(spec, tuple) else (spec, REFRESH_S)
            self._sources.append(Source(name, read, every))
        self._cond = threading.Condition()
        self.version = 1
        self._state = "idle"
        self._lines: deque[dict] = deque(maxlen=CHAT_LINES)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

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
        elif kind == "transcript" and payload.get("is_final", True):
            self._line("you", payload.get("text"))
        elif kind == "response":
            self._line("appy", payload.get("text"))

    def _line(self, who: str, text) -> None:
        text = (text or "").strip() if isinstance(text, str) else ""
        if not text:
            return
        if len(text) > TEXT_MAX:
            text = text[:TEXT_MAX - 1] + "…"
        with self._cond:
            self._lines.append({"who": who, "text": text, "at": round(self.clock())})
            self._changed()

    # -- the sources ---------------------------------------------------------------------------
    def refresh(self, force: bool = False) -> None:
        """Reads every source that's due (all of them with `force`). The background thread
        calls this every TICK_S; tests call it directly."""
        changed = False
        for src in self._sources:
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
            appy = {"state": self._state, "lines": list(self._lines), "version": self.version_name}
            version = self.version
        cards = {s.name: s.value for s in self._sources if s.good_at is not None}
        stale = [s.name for s in self._sources if not s.ok]
        return {"v": version, "at": round(self.clock()), "appy": appy, "cards": cards,
                "stale": stale}

    # -- running -------------------------------------------------------------------------------
    def start(self) -> None:
        if self._thread:
            return
        self._thread = threading.Thread(target=self._run, daemon=True, name="lab-hub")
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            self.refresh()
            self._stop.wait(TICK_S)

    def stop(self) -> None:
        self._stop.set()


# -- the card readers main.py hands it -----------------------------------------------------------
def printer_card(summary: dict) -> dict:
    """From Printer.summary(): what the MODEL tile shows."""
    return {k: summary.get(k) for k in ("state", "file", "percent", "minutes_left", "layer",
                                         "layers", "error")}


def todo_card(agenda: dict | None, today: date | None = None) -> dict:
    """From DeskClient.agenda() ({"items": [...], "total": n}). Raises when the desk can't be
    reached (None), so the card keeps its last good list instead of going empty."""
    if agenda is None:
        raise ConnectionError("the desk can't be reached")
    items = []
    for it in (agenda.get("items") or [])[:TODO_ITEMS]:
        items.append({"text": it.get("text") or "", "label": it.get("label") or "",
                      "overdue": bool(it.get("overdue")), "prio": it.get("prio"),
                      "kind": it.get("kind") or "task", "project": it.get("project")})
    return {"total": int(agenda.get("total") or len(items)), "items": items}


def projects_card(projects: list | None) -> list:
    """From DeskClient.projects(): the PROJECTS card, newest-touched first (as the desk sorts)."""
    if projects is None:
        raise ConnectionError("the desk can't be reached")
    return [{"title": p.get("title") or p.get("slug") or "", "open": int(p.get("open") or 0),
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


def home_card(led: bool | None, outlets: dict[str, bool | None]) -> dict:
    """The HOME tile's chips: the LED strip and the power strip's outlets (None: unknown)."""
    return {"led": led, "outlets": outlets}


def build(env, *, version: str | None, tablet, printer=None, dj=None, desk=None, sessions=None,
          led_strip=None, power_strip=None, parse=None) -> LabHub | None:
    """The hub with a source for each part that's there, or None without the tablet (it's
    served by the tablet's server) or with APPY_LAB_HUB=0. `parse`: (led_on, outlet_on), the
    strip readers from presence/state.py (tests pass their own)."""
    if tablet is None or env.get("APPY_LAB_HUB", "1").strip() == "0":
        return None
    if parse is None:
        from presence.state import led_on, outlet_on
    else:
        led_on, outlet_on = parse
    sources: dict = {}
    if printer is not None:
        sources["printer"] = (lambda: printer_card(printer.summary()), 5.0)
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
            return home_card(led, {n: outlet_on(strip, n) for n in names})
        sources["home"] = (home, 30.0)
    sources["dummy"] = (lambda: {"up": bool(tablet.probe(tablet.dummy_url))}, 15.0)
    hub = LabHub(sources, version=version)
    tablet.lab_hub = hub
    return hub
