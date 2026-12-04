"""What's on right now, for a remark's offer (Appy 4.2, PR 2b): the lamp, Dummy and the USB
ports on the power strip, the LED strip, music, and at the desk today's tasks. Each part is read
in its own thread with a shared time limit; a part that fails or is late is left out, so the
model never offers something it can't see (docs/superpowers/specs/2026-12-04-remarks-design.md)."""
from __future__ import annotations

import json
import threading
import time
from datetime import date
from typing import Callable

LIMIT_S = 3.0


def read_state(readers: dict[str, Callable[[], object]], limit_s: float = LIMIT_S) -> dict:
    got: dict = {}
    lock = threading.Lock()

    def run(key, reader):
        try:
            value = reader()
        except Exception as exc:
            print(f"[presence] couldn't read {key}: {type(exc).__name__}: {exc}")
            return
        if value is not None:
            with lock:
                got[key] = value

    threads = [threading.Thread(target=run, args=item, daemon=True) for item in readers.items()]
    for t in threads:
        t.start()
    deadline = time.monotonic() + limit_s
    for t in threads:  # a late one is abandoned, not killed: it finishes on its own
        t.join(max(0.0, deadline - time.monotonic()))
    with lock:
        return dict(got)


def _json(text: str) -> dict | None:
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) and "error" not in data else None


def outlet_on(status_json: str, name: str) -> bool | None:
    """One power strip outlet, from PowerStrip.status() ({"outlets": {"lamp": true, ...}})."""
    data = _json(status_json)
    outlets = data.get("outlets") if data else None
    value = outlets.get(name) if isinstance(outlets, dict) else None
    return value if isinstance(value, bool) else None


def led_on(status_json: str) -> bool | None:
    """From LedStrip.status() ({"on": true, ...})."""
    data = _json(status_json)
    value = data.get("on") if data else None
    return value if isinstance(value, bool) else None


def project_names(projects: list | None, n: int = 5) -> list[str] | None:
    """Up to n project names from DeskClient.projects() (None when the Mac is unreachable)."""
    if projects is None:
        return None
    names = [str(p.get("title") or p.get("slug") or "") for p in projects if isinstance(p, dict)]
    return [name for name in names if name][:n]


def today_tasks(agenda: dict | None, today: date, n: int = 3) -> list[str] | None:
    """Up to n of today's tasks from DeskClient.agenda() (already ranked): overdue first, then
    the ones due or reminding today."""
    if not isinstance(agenda, dict) or "error" in agenda:
        return None
    day = today.isoformat()
    items = [it for it in agenda.get("items") or [] if isinstance(it, dict)]
    late = [it for it in items if it.get("overdue")]
    due = [it for it in items if not it.get("overdue")
           and any(str(it.get(k) or "")[:10] == day for k in ("due", "remind"))]
    return [str(it.get("text", "")) for it in late + due][:n]
