"""Alarms: Appy says due reminders out loud (Appy 4.4 PR 2, from the 4.2 draft).

The reminders are the desk's: any open item with a `remind` time ("YYYY-MM-DD HH:MM", or a
date: that one is due from DATE_ONLY_HOUR), a reminder or a task. Every POLL_S the laptop reads
the agenda and, once one's time has come, queues one turn for Appy to say it. Only while
Tudor is in the room (presence), in banter and in focus mode too (Tudor, 12 Dec: he set it on
purpose; in focus it's one short line). While he's out, the due ones wait, and are said
together when he's back. See docs/superpowers/specs/2026-12-12-proactivity-design.md.

Each reminder fires once per remind time: what fired is kept in STORE (id -> the remind time
it fired at), so a restart doesn't repeat it, and a pushed reminder fires again at its new
time. Ticking it off stays Tudor's job.
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Callable

POLL_S = 30.0
DATE_ONLY_HOUR = 9
STORE = Path.home() / ".local" / "share" / "appy" / "alarms.json"


def _due_at(remind: str) -> datetime | None:
    try:
        if len(remind) == 10:
            return datetime.strptime(remind, "%Y-%m-%d").replace(hour=DATE_ONLY_HOUR)
        return datetime.strptime(remind, "%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return None


def _when(remind: str, now: datetime) -> str:
    """How the reminder's time reads next to now: "10:00, 20 min ago", "yesterday 10:00"."""
    at = _due_at(remind)
    if at is None:
        return remind
    clock = "" if len(remind) == 10 else at.strftime("%H:%M")
    days = (now.date() - at.date()).days
    if days == 0:
        late = int((now - at).total_seconds() // 60)
        if not clock:
            return "today"
        return f"{clock}, {late} min ago" if late >= 2 else f"{clock}, now"
    day = "yesterday" if days == 1 else f"{days} days ago"
    return f"{day} {clock}".strip()


def alarm_turn(due: list[tuple[str, str | None, str]], now: datetime, mode: str) -> str:
    """What Appy is told: the reminders (text, project, remind) that are due. In focus mode,
    one short line."""
    lines = []
    for text, project, remind in due:
        where = f"{project}; " if project else ""
        lines.append(f"- {text} ({where}{_when(remind, now)})")
    how = ("One short line, plain (it's focus mode): say what he wanted to do."
           if mode == "focus" else
           "Remind him in one short line (two at most for several), like a friend would, in "
           "your voice: say what he wanted to do, as a nudge to do it now.")
    return ("[alarm] Reminders Tudor set are due now:\n" + "\n".join(lines) + "\n" + how
            + " Don't say he missed or is late for something unless it's from an earlier day. "
            "Don't call him by name. Don't tick them off and don't call tools.")


class Alarms:
    def __init__(self, agenda: Callable[[], dict | None], is_present: Callable[[], bool],
                 mode: Callable[[], str], queue: Callable[[str], None], store: Path = STORE,
                 clock: Callable[[], datetime] = datetime.now):
        self._agenda, self._is_present, self._mode = agenda, is_present, mode
        self._queue, self._store, self._clock = queue, Path(store), clock
        self._fired = self._load()
        self._stop = threading.Event()

    def _load(self) -> dict:
        try:
            data = json.loads(self._store.read_text(encoding="utf-8"))
            return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self) -> None:
        try:
            self._store.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._store.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._fired, indent=1), encoding="utf-8")
            os.replace(tmp, self._store)
        except OSError as exc:
            print(f"[alarms] couldn't save what fired: {exc}")

    def check(self) -> None:
        """One look: queue a turn for the reminders that are due, if Appy may speak."""
        try:
            data = self._agenda()
        except Exception as exc:
            print(f"[alarms] agenda unavailable ({type(exc).__name__})")
            return
        if not isinstance(data, dict) or "items" not in data:
            return
        now = self._clock()
        due = []
        for item in data["items"]:
            remind = item.get("remind")
            if not remind:  # a reminder, or a task with a remind time
                continue
            at = _due_at(remind)
            if at is None or at > now or self._fired.get(str(item.get("id"))) == remind:
                continue
            due.append(item)
        if not due or not self._is_present():  # banter and focus alike (Tudor, 12 Dec)
            return
        due.sort(key=lambda i: _due_at(i["remind"]))
        self._queue(alarm_turn([(i.get("text", ""), i.get("project"), i["remind"]) for i in due],
                               now, self._mode()))
        # what's no longer on the agenda (ticked off, deleted) is forgotten
        open_ids = {str(i.get("id")) for i in data["items"]}
        self._fired = {k: v for k, v in self._fired.items() if k in open_ids}
        self._fired.update({str(i["id"]): i["remind"] for i in due})
        self._save()

    def start(self) -> None:
        threading.Thread(target=self._run, name="alarms", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.wait(POLL_S):
            try:
                self.check()
            except Exception as exc:  # never let the thread die
                print(f"[alarms] check failed: {type(exc).__name__}: {exc}")
