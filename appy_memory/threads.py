"""Loose ends on the desk: what's still open in each project (Appy 4.4 PR 4).

Nothing on the desk marks a journal or note line as open or resolved; that's in how it reads
("need to look into a software fix", then nothing later about it). So Gemma reads each project's
open tasks, notes and journal and lists the lines still open, and the open tasks a later line
suggests are done. Everything it answers is checked against the real lines: a line it changed
or made up is dropped. Open tasks are always threads. The laptop asks about them in quiet
moments (presence/topics.py, loose_ends.py), one at a time, as a question that can close them.

Kept in MEMORY_DIR/threads.json, not in the desk's git repo: the desk's Undo works by commit,
and a background writer would put commits there Tudor never made. A pass runs when the desk
changed (its git HEAD) or every EVERY_S, only while the laptop is idle (it yields to live chat,
like the consolidator). See docs/superpowers/specs/2026-12-12-proactivity-design.md, "PR 4".
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from . import desk_files as df
from .llm import LLMError
from .vault import VaultError

EVERY_S = 3 * 3600   # a pass at least this often, desk changes or not
WAKE_S = 600         # how often the background thread looks
MAX_TOKENS = 800

PROMPT = """\
You help Appy, the lab assistant of a maker named Tudor, keep track of loose ends in one of \
Tudor's projects.

Read the project below: its open tasks, its notes, and its journal (oldest day first, so later \
entries are further down). List what is still open, one per line, in exactly one of these forms:

OPEN | <a note or journal line, copied exactly>
DONE? | <an open task's id> | <a later note or journal line that suggests it's done, copied exactly>

A line is OPEN when it describes something not finished and nothing later says it was resolved:
- a bug, fault or problem ("tends to drive to the side", "the bracket broke")
- something he needs to look into, test, fix, reprint or try ("need to look into a software fix")
- an idea or plan not built yet ("V2: self-charging dock")
Not OPEN: wins, plain facts, specs and measurements, and anything a later entry says was fixed, \
done or replaced.

Use DONE? only for an open task that a later line says is done or mostly done.
Copy lines exactly as written. Answer only with these lines, or with NONE if nothing is open.
"""

_OPEN = re.compile(r"^\s*OPEN\s*\|\s*(.+?)\s*$", re.I)
_DONE = re.compile(r"^\s*DONE\?\s*\|\s*(\S+)\s*\|\s*(.+?)\s*$", re.I)


def _norm(line: str) -> str:
    return " ".join(line.split()).lower().rstrip(" .")


def _id(slug: str, source: str, line: str) -> str:
    return hashlib.sha1(f"{slug}\n{source}\n{_norm(line)}".encode("utf-8")).hexdigest()[:10]


def project_input(slug: str, tasks_text: str, notes_text: str, journal_text: str) -> str:
    """The model's view of one project. `tasks_text`: "- id: text" lines."""
    parts = [f"Project: {slug}", "Open tasks:", tasks_text.strip() or "(none)", "Notes:"]
    notes = df.parse_notes(notes_text)
    parts += [f"- {n['date']}{df.SEP}{n['text']}" for n in reversed(notes)] or ["(none)"]
    parts.append("Journal:")
    days = list(reversed(df.parse_journal(journal_text)))  # oldest day first
    for day in days:
        parts.append(f"## {day['date']}")
        parts += [f"- {e}" for e in day["entries"]]
    if not days:
        parts.append("(none)")
    return "\n".join(parts) + "\n"


def _lines(notes_text: str, journal_text: str) -> Dict[str, Tuple[str, str, str]]:
    """Normalized line -> (the line, source, date) for the project's notes and journal."""
    found: Dict[str, Tuple[str, str, str]] = {}
    for n in df.parse_notes(notes_text):
        found.setdefault(_norm(n["text"]), (n["text"], "note", n["date"]))
    for day in df.parse_journal(journal_text):
        for entry in day["entries"]:
            found.setdefault(_norm(entry), (entry, "journal", day["date"]))
    return found


def parse_answer(slug: str, answer: str, lines: Dict[str, Tuple[str, str, str]],
                 tasks: Dict[str, str]) -> List[dict]:
    """The threads in the model's answer that hold up: real lines and task ids only. Every open
    task is a thread, whatever the answer says."""
    threads: Dict[str, dict] = {}
    for task_id, text in tasks.items():
        source = f"task:{task_id}"
        threads[source] = {"id": _id(slug, source, text), "project": slug, "source": source,
                           "line": text, "date": None, "status": "open", "evidence": None}
    for raw in (answer or "").splitlines():
        done = _DONE.match(raw)
        if done:
            task_id, evidence = done.group(1).strip(), _norm(done.group(2))
            source = f"task:{task_id}"
            if source in threads and evidence in lines:
                threads[source].update(status="maybe_done", evidence=lines[evidence][0])
            continue
        opened = _OPEN.match(raw)
        if opened and _norm(opened.group(1)) in lines:
            line, kind, day = lines[_norm(opened.group(1))]
            threads.setdefault(f"{kind}:{_norm(line)}", {
                "id": _id(slug, kind, line), "project": slug, "source": kind, "line": line,
                "date": day, "status": "open", "evidence": None})
    return list(threads.values())


class Threads:
    def __init__(self, desk, llm, path: Path, idle_seconds: float,
                 last_activity: Callable[[], float], clock: Callable[[], float] = time.time,
                 every_s: float = EVERY_S):
        self.desk, self.llm, self.path = desk, llm, Path(path)
        self.idle_seconds, self.last_activity = idle_seconds, last_activity
        self.clock, self.every_s = clock, every_s
        self._lock = threading.Lock()
        self._running = threading.Lock()  # never two passes at once
        self._stop = threading.Event()
        state = self._load()
        self._threads: List[dict] = state.get("threads") or []
        self._head: Optional[str] = state.get("head")
        self._ran_at: Optional[float] = state.get("ran_at")

    # -- the pass ---------------------------------------------------------------------

    def run_once(self) -> bool:
        """A pass if one is due (the desk changed, or EVERY_S passed) and the laptop is idle.
        True if it ran."""
        now = self.clock()
        if now - self.last_activity() < self.idle_seconds:
            return False
        head = self.desk.git.head()
        if head == self._head and self._ran_at is not None and now - self._ran_at < self.every_s:
            return False
        if not self._running.acquire(blocking=False):
            return False
        try:
            self._pass(head, now)
            return True
        finally:
            self._running.release()

    def _pass(self, head: Optional[str], now: float) -> None:
        with self._lock:
            old = {t["id"]: t for t in self._threads}
            old_by_project: Dict[str, List[dict]] = {}
            for t in self._threads:
                old_by_project.setdefault(t["project"], []).append(t)
        found: List[dict] = []
        for slug in self.desk._project_slugs():
            try:
                found += self._project(slug)
            except (LLMError, OSError, VaultError, ValueError) as exc:
                print(f"[threads] {slug}: {type(exc).__name__}: {exc}; keeping its old ones",
                      flush=True)
                found += old_by_project.get(slug, [])
        for t in found:  # asked and dismissed carry over by id
            prev = old.get(t["id"])
            t["asked_at"] = prev.get("asked_at") if prev else None
            t["dismissed"] = bool(prev.get("dismissed")) if prev else False
        with self._lock:
            self._threads, self._head, self._ran_at = found, head, now
            self._save()
        open_count = sum(1 for t in found if not t["dismissed"])
        print(f"[threads] pass: {open_count} open across the desk", flush=True)

    def _project(self, slug: str) -> List[dict]:
        tasks = {it.id: it.text for it, _ in self.desk._open_items(slug)}
        notes, journal = self.desk._file(slug, "notes"), self.desk._file(slug, "journal")
        lines = _lines(notes, journal)
        answer = ""
        if self.llm is not None and (lines or tasks):
            tasks_text = "\n".join(f"- {i}: {t}" for i, t in tasks.items())
            answer, _ = self.llm.chat(
                [{"role": "system", "content": PROMPT},
                 {"role": "user", "content": project_input(slug, tasks_text, notes, journal)}],
                temperature=0.2, max_tokens=MAX_TOKENS)
        return parse_answer(slug, answer, lines, tasks)

    # -- what the laptop asks ---------------------------------------------------------------

    def threads(self) -> List[dict]:
        with self._lock:
            return [dict(t) for t in self._threads if not t.get("dismissed")]

    def mark(self, thread_id: str, action: str) -> dict:
        if action not in ("asked", "dismiss"):
            raise VaultError(400, "action must be asked or dismiss")
        with self._lock:
            for t in self._threads:
                if t["id"] == thread_id:
                    if action == "asked":
                        t["asked_at"] = self.clock()
                    else:
                        t["dismissed"] = True
                    self._save()
                    return dict(t)
        raise VaultError(404, f"no loose end {thread_id}")

    # -- background -------------------------------------------------------------------------

    def start(self) -> None:
        threading.Thread(target=self._loop, name="threads", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception as exc:  # never let the thread die
                print(f"[threads] pass failed: {type(exc).__name__}: {exc}", flush=True)
            self._stop.wait(WAKE_S)

    # -- the state file ---------------------------------------------------------------------

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"threads": self._threads, "head": self._head,
                                       "ran_at": self._ran_at}, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as exc:
            print(f"[threads] couldn't save {self.path}: {exc}", flush=True)
