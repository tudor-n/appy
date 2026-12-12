"""Loose ends on the desk: what's still open in each project (Appy 4.4 PR 4).

Nothing on the desk marks a journal or note line as open or resolved; that's in how it reads
("need to look into a software fix", then nothing later about it). So Gemma reads each project's
notes and journal and lists the lines still open; a second question finds the open tasks a later
line says are done. Everything it answers is checked against the real lines: a line it changed
or made up is dropped. Open tasks are always threads. The laptop asks about them in quiet
moments (presence/topics.py, loose_ends.py), one at a time, as a question that can close them.

Kept in MEMORY_DIR/threads.json, not in the desk's git repo: the desk's Undo works by commit,
and a background writer would put commits there Tudor never made. A pass runs when the desk
changed (its git HEAD) or every EVERY_S, only while the laptop is idle (it yields to live chat,
like the consolidator). See docs/superpowers/specs/2026-12-12-proactivity-design.md, "PR 4".
"""
from __future__ import annotations

import datetime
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
INPUT_CAP = 24000    # characters of one project the model reads (~6k tokens; Gemma has 24k)
KEEP_MARKS_S = 90 * 86400  # asked/dismissed/first-seen kept this long after a thread was last seen

PROMPT = """\
You help Appy, the lab assistant of a maker named Tudor, keep track of loose ends in one of \
Tudor's projects.

Read the project below: its notes, and its journal (oldest day first, so later entries are \
further down). List the note and journal lines that are still open, one per line, exactly:

OPEN | <the line, copied exactly, without its date>

A line is OPEN when it describes something not finished and nothing later says it was resolved:
- a bug, fault or problem ("tends to drive to the side", "the bracket broke")
- something he needs to look into, test, fix, reprint or try ("need to look into a software fix")
- an idea or plan not built yet ("V2: self-charging dock")
Not OPEN: wins, plain facts, specs and measurements, and anything a later entry says was fixed, \
done or replaced. The open tasks are tracked already: never list them.
Answer only with these lines, or with NONE if nothing is open.
"""

# Its own question (live 12 Dec): asked together with OPEN, Gemma answered NONE for Dummy's
# "hearing and glare" task beside "Glare issues are mostly resolved"; on its own it found it.
DONE_PROMPT = """\
Below are a maker's open tasks for one project, then his notes and journal for it.

For each task, check whether any note or journal line says the task, or a part of it, is \
done, fixed, resolved or mostly resolved. Answer one line per such task, exactly:
<task id> | <that line, copied exactly, without its date>
Answer NONE if no line says any task is done. Only lines that clearly report progress on that \
very task count; a line on another topic doesn't.
"""

# "OPEN | line"; live 12 Dec, Gemma sometimes answered the bare line, or with its bullet and date
_OPEN = re.compile(r"^\s*(?:OPEN\s*\|\s*)?(?:[-*]\s+)?(?:\d{4}-\d\d-\d\d\s*·\s*)?(.+?)\s*$", re.I)
_DONE = re.compile(r"^\s*(?:DONE\?\s*\|\s*)?([a-z]-[0-9a-f]+)\s*\|\s*(.+?)\s*$", re.I)


def _norm(line: str) -> str:
    return " ".join(line.split()).lower().rstrip(" .")


def _id(slug: str, source: str, line: str) -> str:
    return hashlib.sha1(f"{slug}\n{source}\n{_norm(line)}".encode("utf-8")).hexdigest()[:10]


def project_input(slug: str, tasks_text: str, notes_text: str, journal_text: str) -> str:
    """The model's view of one project. `tasks_text`: "- id: text" lines. Capped at INPUT_CAP
    characters (4.4 PR 4 review: a long-lived journal would outgrow the context), keeping the
    newest journal days."""
    head = [f"Project: {slug}", "Open tasks:", tasks_text.strip() or "(none)", "Notes:"]
    notes = df.parse_notes(notes_text)  # newest first
    kept_notes, size = [], sum(len(x) + 1 for x in head)
    for n in notes:
        line = f"- {n['date']}{df.SEP}{n['text']}"
        if size + len(line) + 1 > INPUT_CAP // 3:
            break
        kept_notes.append(line)
        size += len(line) + 1
    parts = head + (list(reversed(kept_notes)) or ["(none)"]) + ["Journal:"]
    size = sum(len(x) + 1 for x in parts)
    days = []
    for day in df.parse_journal(journal_text):  # newest first
        block = [f"## {day['date']}"] + [f"- {e}" for e in day["entries"]]
        cost = sum(len(x) + 1 for x in block)
        if size + cost > INPUT_CAP:
            break
        days.append(block)
        size += cost
    for block in reversed(days):  # oldest day first: "later" reads down the page
        parts += block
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
                 tasks: Dict[str, str], done: str = "") -> List[dict]:
    """The threads in the model's answers (`answer` to PROMPT, `done` to DONE_PROMPT) that hold
    up: real lines and task ids only, open lines only from `answer`, done claims only from
    `done`. Every open task is a thread, whatever they say."""
    threads: Dict[str, dict] = {}
    for task_id, text in tasks.items():
        source = f"task:{task_id}"
        threads[source] = {"id": _id(slug, source, text), "project": slug, "source": source,
                           "line": text, "date": None, "status": "open", "evidence": None,
                           "evidence_source": None}
    for raw in (done or "").splitlines():
        said_done = _DONE.match(raw)
        if said_done:
            task_id, evidence = said_done.group(1).strip(), _norm(said_done.group(2))
            source = f"task:{task_id}"
            if source in threads and evidence in lines:
                threads[source].update(status="maybe_done", evidence=lines[evidence][0],
                                       evidence_source=lines[evidence][1])
    for raw in (answer or "").splitlines():
        opened = _OPEN.match(raw)
        if opened and _norm(opened.group(1)) in lines:
            line, kind, day = lines[_norm(opened.group(1))]
            threads.setdefault(f"{kind}:{_norm(line)}", {
                "id": _id(slug, kind, line), "project": slug, "source": kind, "line": line,
                "date": day, "status": "open", "evidence": None, "evidence_source": None})
    return list(threads.values())


class _Busy(Exception):
    """He started talking mid-pass: stop, and leave the Mac's model to him."""


class Threads:
    """The pass and its state. Per thread id the Mac keeps `marks` (asked_at, dismissed,
    first_seen, seen_at) whether or not the latest pass found it (4.4 PR 4 review: a dismissed
    thread came back when one pass left it out); per project a hash of what the model read, so
    an unchanged project isn't asked again."""

    def __init__(self, desk, llm, path: Path, idle_seconds: float,
                 last_activity: Callable[[], float], clock: Callable[[], float] = time.time,
                 every_s: float = EVERY_S):
        self.desk, self.llm, self.path = desk, llm, Path(path)
        self.idle_seconds, self.last_activity = idle_seconds, last_activity
        self.clock, self.every_s = clock, every_s
        self._lock = threading.Lock()
        self._running = threading.Lock()  # never two passes at once
        self._stop = threading.Event()
        self._first = not self.path.exists()  # the first pass ever: what's there is old
        state = self._load()
        self._threads: List[dict] = state.get("threads") or []
        self._marks: Dict[str, dict] = state.get("marks") or {}
        self._hashes: Dict[str, str] = state.get("hashes") or {}
        self._head: Optional[str] = state.get("head")
        self._ran_at: Optional[float] = state.get("ran_at")

    # -- the pass ---------------------------------------------------------------------

    def _idle(self) -> bool:
        return self.clock() - self.last_activity() >= self.idle_seconds

    def run_once(self) -> bool:
        """A pass if one is due (the desk changed, or EVERY_S passed) and the laptop is idle.
        True if it ran (or started and stopped for him)."""
        now = self.clock()
        if not self._idle():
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
            old_by_project: Dict[str, List[dict]] = {}
            for t in self._threads:
                old_by_project.setdefault(t["project"], []).append(t)
            hashes = dict(self._hashes)
        found: List[dict] = []
        stopped = False
        for slug in self.desk._project_slugs():
            old = old_by_project.get(slug, [])
            if stopped:
                found += old
                continue
            try:
                threads, hashes[slug] = self._project(slug, hashes.get(slug), old)
                found += threads
            except _Busy:
                stopped = True
                found += old
                print("[threads] he's talking: the pass stops here", flush=True)
        with self._lock:
            for t in found:
                mark = self._marks.setdefault(t["id"], {"first_seen": 0 if self._first else now})
                mark["seen_at"] = now
                t["asked_at"] = mark.get("asked_at")
                t["dismissed"] = bool(mark.get("dismissed"))
                t["first_seen"] = mark["first_seen"]
            self._marks = {k: m for k, m in self._marks.items()
                           if now - float(m.get("seen_at") or now) < KEEP_MARKS_S}
            self._threads, self._hashes = found, hashes
            if not stopped:  # stopped: the next idle moment finishes it
                self._head, self._ran_at, self._first = head, now, False
            self._save()
        open_count = sum(1 for t in found if not t["dismissed"])
        print(f"[threads] pass: {open_count} open across the desk", flush=True)

    def _tasks(self, slug: str) -> Dict[str, str]:
        """Open tasks due by now: no reminders (the alarms say those) and nothing due later
        (4.4 PR 4 review: "did you ever sort out..." about tomorrow's reminder)."""
        today = datetime.date.today()
        tasks = {}
        for it, _ in self.desk._open_items(slug):
            if it.kind != "task":
                continue
            try:
                if it.due and df.when_date(it.due) > today:
                    continue
            except ValueError:
                pass
            tasks[it.id] = it.text
        return tasks

    def _project(self, slug: str, last_hash: Optional[str], old: List[dict]):
        """(the project's threads, the hash of what was read). Unchanged since the last pass:
        its old threads. The model failing: its tasks, and its old note/journal threads."""
        tasks = self._tasks(slug)
        notes, journal = self.desk._file(slug, "notes"), self.desk._file(slug, "journal")
        lines = _lines(notes, journal)
        text = project_input(slug, "\n".join(f"- {i}: {t}" for i, t in tasks.items()),
                             notes, journal)
        digest = hashlib.sha1(text.encode("utf-8")).hexdigest()
        if digest == last_hash:
            return old, digest
        if self.llm is None or not lines:
            return parse_answer(slug, "", lines, tasks), digest
        answers = ["", ""]
        try:
            for i, prompt in enumerate((PROMPT, DONE_PROMPT) if tasks else (PROMPT,)):
                if not self._idle():
                    raise _Busy()
                answers[i], _ = self.llm.chat(
                    [{"role": "system", "content": prompt}, {"role": "user", "content": text}],
                    temperature=0.2, max_tokens=MAX_TOKENS)
        except (LLMError, OSError, ValueError) as exc:
            print(f"[threads] {slug}: {type(exc).__name__}: {exc}; keeping its old ones",
                  flush=True)
            kept = [t for t in old if not str(t.get("source")).startswith("task:")]
            return parse_answer(slug, "", lines, tasks) + kept, last_hash
        return parse_answer(slug, answers[0], lines, tasks, done=answers[1]), digest

    # -- what the laptop asks ---------------------------------------------------------------

    def threads(self) -> List[dict]:
        """Everything not dismissed; a task closed since the pass is gone at once (review)."""
        try:
            still = {f"task:{it.id}" for it, _ in self.desk._open_items()}
        except OSError:
            still = None
        with self._lock:
            return [dict(t) for t in self._threads if not t.get("dismissed")
                    and (still is None or not str(t.get("source")).startswith("task:")
                         or t["source"] in still)]

    def mark(self, thread_id: str, action: str) -> dict:
        if action not in ("asked", "dismiss"):
            raise VaultError(400, "action must be asked or dismiss")
        with self._lock:
            for t in self._threads:
                if t["id"] == thread_id:
                    mark = self._marks.setdefault(thread_id, {"first_seen": self.clock()})
                    if action == "asked":
                        t["asked_at"] = mark["asked_at"] = self.clock()
                    else:
                        t["dismissed"] = mark["dismissed"] = True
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
            tmp.write_text(json.dumps({"threads": self._threads, "marks": self._marks,
                                       "hashes": self._hashes, "head": self._head,
                                       "ran_at": self._ran_at}, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as exc:
            print(f"[threads] couldn't save {self.path}: {exc}", flush=True)
