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
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

POLL_S = 30.0
DATE_ONLY_HOUR = 9
# The first run ever (no store yet): reminders older than this are taken as already told
FIRST_RUN_S = 3600.0
# A reminder the model couldn't say is tried again after this long: each try shuts his ear for a while
RETRY_S = (60.0, 120.0, 300.0)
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
        if late > 90:  # review: "240 min ago" got read out as is
            return f"{clock}, about {round(late / 60)} h ago"
        return f"{clock}, {late} min ago" if late >= 2 else f"{clock}, now"
    day = "yesterday" if days == 1 else f"{days} days ago"
    return f"{day} {clock}".strip()


def reminder_lines(due: list[tuple[str, str | None, str]], now: datetime) -> list[str]:
    return [f"- {text} ({f'{project}; ' if project else ''}{_when(remind, now)})"
            for text, project, remind in due]


def alarm_turn(due: list[tuple[str, str | None, str]], now: datetime, mode: str) -> str:
    """What Appy is told: the reminders (text, project, remind) that are due. In focus mode,
    one short line."""
    lines = reminder_lines(due, now)
    how = ("One short line, plain (it's focus mode): say what he wanted to do."
           if mode == "focus" else
           "Remind him in one short line (two at most for several), like a friend would, in "
           "your voice: say what he wanted to do, as a nudge to do it now.")
    return ("[alarm] Reminders Tudor set are due now:\n" + "\n".join(lines) + "\n" + how
            + " Don't say he missed or is late for something unless it's from an earlier day. "
            "Don't call him by name.")


class Alarms:
    """Queued reminders count as fired only once main.py reports them said (`result`): an LLM
    error or a quit before they were said brings them back (4.4 PR 2 review). Thread-safe: the
    poll runs on its own thread, `result` on main.py's."""

    def __init__(self, agenda: Callable[[], dict | None], is_present: Callable[[], bool],
                 mode: Callable[[], str], queue: Callable[[str], None], store: Path = STORE,
                 clock: Callable[[], datetime] = datetime.now, first_run_s: float = FIRST_RUN_S):
        self._first_run_s = first_run_s  # the first run ever: what was due longer ago isn't news
        self._agenda, self._is_present, self._mode = agenda, is_present, mode
        self._queue, self._store, self._clock = queue, Path(store), clock
        self._first_run = not self._store.exists()
        self._fired = self._load()
        self._queued: list[dict[str, str]] = []  # batches queued, not said yet (oldest first)
        # tried and not said: id -> (its remind time, how often, not again before)
        self._failed: dict[str, tuple[str, int, datetime]] = {}
        self._lock = threading.Lock()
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
        if due := self.take():
            self._queue(alarm_turn(due, self._clock(), self._mode()))

    def take(self) -> list[tuple[str, str | None, str]]:
        """The reminders that are due now, (text, project, remind) each, if Appy may speak. They
        count as queued until `result`."""
        try:
            data = self._agenda()
        except Exception as exc:
            print(f"[alarms] agenda unavailable ({type(exc).__name__})")
            return []
        if not isinstance(data, dict) or "items" not in data:
            return []
        now = self._clock()
        with self._lock:
            queued = {k: v for batch in self._queued for k, v in batch.items()}
            due, old = [], {}
            for item in data["items"]:
                remind, key = item.get("remind"), str(item.get("id"))
                if not remind:  # a reminder, or a task with a remind time
                    continue
                at = _due_at(remind)
                if at is None or at > now or remind in (self._fired.get(key), queued.get(key)):
                    continue
                # the first run ever: weeks of past reminders aren't news (review); the last
                # hour's still are
                if self._first_run and (now - at).total_seconds() > self._first_run_s:
                    old[key] = remind
                    continue
                if key in self._failed and self._failed[key][0] == remind and now < self._failed[key][2]:
                    continue
                due.append(item)
            self._first_run = False
            # what's no longer on the agenda (ticked off, deleted) is forgotten
            open_ids = {str(i.get("id")) for i in data["items"]}
            fired = {k: v for k, v in self._fired.items() if k in open_ids}
            fired.update(old)
            if fired != self._fired:
                self._fired = fired
                self._save()
            if not due or not self._is_present():  # banter and focus alike (Tudor, 12 Dec)
                return []
            due.sort(key=lambda i: _due_at(i["remind"]))
            self._queued.append({str(i["id"]): i["remind"] for i in due})
        return [(i.get("text", ""), i.get("project"), i["remind"]) for i in due]

    def result(self, said: bool) -> None:
        """main.py: the oldest queued alarm turn was said (with a reply), or not (an LLM error,
        or he left before it came up): not said, it's due again, after an error with a pause (each
        try shuts his ear until the model is given up on)."""
        here = self._is_present()  # gone: it wasn't tried
        with self._lock:
            if not self._queued:
                return
            batch = self._queued.pop(0)
            if said:
                self._fired.update(batch)
                self._save()
            for key, remind in batch.items():
                was, tries, _ = self._failed.pop(key, ("", 0, None))
                if not said and here:
                    tries = tries if was == remind else 0
                    wait = timedelta(seconds=RETRY_S[min(tries, len(RETRY_S) - 1)])
                    self._failed[key] = (remind, tries + 1, self._clock() + wait)

    def export(self) -> dict[str, str]:
        """What fired (id -> its remind time), for the other Appy (handover.py)."""
        with self._lock:
            return dict(self._fired)

    def merge(self, fired: dict) -> None:
        """What the other Appy told is told here too. The later remind time wins: a pushed
        reminder fires again at its new time."""
        with self._lock:
            new = {k: v for k, v in fired.items() if isinstance(k, str) and isinstance(v, str)
                   and _due_at(v) is not None and v > self._fired.get(k, "")}
            if new:
                self._fired.update(new)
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
