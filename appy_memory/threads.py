"""Loose ends on the desk: what's still open in each project (Appy 4.4 PR 4).

Nothing on the desk marks a journal or note line as open or resolved; that's in how it reads
("need to look into a software fix", then nothing later about it). So Gemma reads each project's
notes and journal and lists the lines still open; a second question finds the open tasks a later
line says are done. Everything it answers is checked against the real lines: a line it changed
or made up is dropped. Open tasks are always threads. The laptop asks about them in quiet
moments (presence/topics.py, loose_ends.py), one at a time, as a question that can close them.

A third question finds the settled lines: notes and journal lines that a later line shows as
built, fixed or replaced. For Appy's own projects (RELEASES_FOR) his release notes count too; the
laptop sends them (set_releases). Each pair of line and evidence it offers is then judged by a
small call of its own, once: the verdicts are kept. Evidence that something later may have settled
in turn proves nothing (_doubted). A settled line is no loose end.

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
from typing import AbstractSet, Callable, Dict, List, NamedTuple, Optional, Tuple

from . import desk_files as df
from .llm import LLMError
from .vault import VaultError

EVERY_S = 3 * 3600   # a pass at least this often, desk changes or not
WAKE_S = 600         # how often the background thread looks
MAX_TOKENS = 800
INPUT_CAP = 24000    # characters of one project the model reads (~6k tokens; Gemma has 24k)
SETTLED_TOKENS = 2000  # each answer copies two lines, and a release line can be long
VERDICT_TOKENS = 90
EVIDENCE_TRIES = 3   # pieces of evidence judged for one line in a pass; the rest in the next
CALL_TRIES = 3       # failed calls before a pair is given up on
RELEASES_FOR = ("appy", "smart-board")  # the projects whose features the release notes describe
RELEASES_CAP = 16000  # characters of release notes the model reads, the newest; all are kept
MAX_VERSION = 40      # characters of a version
RELEASE_START = 40    # a release line is long to copy whole: its first 40 characters will do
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

SETTLED_PROMPT = """\
Below are a maker's notes and journal for one project (oldest day first), and maybe release \
notes. List the note and journal lines that are no longer true or no longer to do, because a \
LATER line or a release note says the thing was built, fixed, finished or replaced. One per \
line, exactly:
SETTLED | <the line, copied exactly, without its date> | <the later line or release line that \
shows it, copied exactly, without its date>
Not settled: a line that itself reports a success or a fix, a plain fact that still holds, and \
anything only partly done. When unsure, leave it out. Answer NONE if there are none.
"""

# Each pair on its own (live 23 Dec): SETTLED_PROMPT alone paired nearly every idea with some
# release line that had nothing to do with it
VERDICT_PROMPT = """\
NOTE is a line from a maker's project notes. LATER is a line written after it.
First write in at most 12 words what NOTE asks for or says is wrong. Then in at most 12 words \
what LATER says was done. Then, on a last line, exactly one of:
VERDICT: SAME (LATER did all of what NOTE is about, or makes NOTE untrue)
VERDICT: PART (only some of it, or only better)
VERDICT: OTHER (LATER is about something else, even if it names the same device)
"""

# "OPEN | line"; live 12 Dec, Gemma sometimes answered the bare line, or with its bullet and date
_OPEN = re.compile(r"^\s*(?:OPEN\s*\|\s*)?(?:[-*]\s+)?(?:\d{4}-\d\d-\d\d\s*·\s*)?(.+?)\s*$", re.I)
_DONE = re.compile(r"^\s*(?:DONE\?\s*\|\s*)?([a-z]-[0-9a-f]+)\s*\|\s*(.+?)\s*$", re.I)
_SETTLED = re.compile(r"^\s*(?:[-*]\s+)?SETTLED\s*\|", re.I)
_VERSION = re.compile(r"^jv(\d+(?:\.\d+)*)$")  # as in the laptop's startup.py, which isn't deployed here
_DATED = re.compile(r"^\d{4}-\d\d-\d\d" + re.escape(df.SEP))  # a note, in project_input
_HEADING = re.compile(r"^##\s+(\S+)\s*$")


def _norm(line: str) -> str:
    return " ".join(line.split()).lower().rstrip(" .")


def _id(slug: str, source: str, line: str) -> str:
    return hashlib.sha1(f"{slug}\n{source}\n{_norm(line)}".encode("utf-8")).hexdigest()[:10]


def project_input(slug: str, tasks_text: Optional[str], notes_text: str, journal_text: str) -> str:
    """The model's view of one project. `tasks_text`: "- id: text" lines; None leaves the tasks
    out. Capped at INPUT_CAP characters (4.4 PR 4 review: a long-lived journal would outgrow the
    context), keeping the newest journal days."""
    head = [f"Project: {slug}", "Notes:"]
    if tasks_text is not None:
        head[1:1] = ["Open tasks:", tasks_text.strip() or "(none)"]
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


def parse_version(v: str) -> Optional[Tuple[int, ...]]:
    """"jv1.10.0" -> (1, 10, 0); anything else -> None, an endless one too."""
    m = _VERSION.match((v or "").strip()[:MAX_VERSION + 1])
    if m and len(m.group(0)) > MAX_VERSION:
        return None
    return tuple(int(part) for part in m.group(1).split(".")) if m else None


def parse_releases(text: str, up_to: str = "") -> List[Tuple[str, List[str]]]:
    """[(version, its lines)] of WHATS_NEW.md, newest version first. A line is one bullet,
    unwrapped. `up_to`: without the versions after this one."""
    last = parse_version(up_to)
    found: Dict[str, List[str]] = {}
    current: Optional[List[str]] = None
    for raw in (text or "").splitlines():
        line = raw.strip()
        if raw.startswith("#"):
            heading = _HEADING.match(raw)
            version = parse_version(heading.group(1)) if heading else None
            known = version is not None and (last is None or version <= last)
            current = found.setdefault(heading.group(1), []) if known else None
        elif current is None or not line:
            continue
        elif line.startswith("- "):
            current.append(line[2:].strip())
        elif current:
            current[-1] += " " + line
        else:
            current.append(line)
    return sorted(((v, lines) for v, lines in found.items() if lines),
                  key=lambda r: parse_version(r[0]), reverse=True)


def _fit_releases(releases: List[Tuple[str, List[str]]], room: float = float("inf")) -> str:
    """As WHATS_NEW.md has them, the newest lines that fit in `room` characters. Lines too long
    for it on their own are passed over until one fits."""
    text = ""
    for version, lines in releases:
        heading = f"## {version}\n"
        for line in lines:
            block = f"{heading}- {line}\n"
            if len(text) + len(block) <= room:
                text += block
                heading = ""
            elif text:
                return text
    return text


def _release_lines(text: str) -> List[str]:
    return [line for _, lines in parse_releases(text) for line in lines]


def _shown(text: str) -> AbstractSet[str]:
    """The normalized lines in a project's input: notes (without their date), journal, releases."""
    lines = [raw[2:] for raw in text.splitlines() if raw.startswith("- ")]
    return {_norm(x) for line in lines for x in (line, _DATED.sub("", line))}


def _release_days(text: str, known: Dict[str, str]) -> Dict[str, str]:
    """Normalized release line -> the day it first came: today for one not `known`."""
    today = datetime.date.today().isoformat()
    return {_norm(line): known.get(_norm(line), today) for line in _release_lines(text)}


def _lines(notes_text: str, journal_text: str) -> Dict[str, Tuple[str, str, str]]:
    """Normalized line -> (the line, source, date) for the project's notes and journal."""
    found: Dict[str, Tuple[str, str, str]] = {}
    for n in df.parse_notes(notes_text):
        found.setdefault(_norm(n["text"]), (n["text"], "note", n["date"]))
    for day in df.parse_journal(journal_text):
        for entry in day["entries"]:
            found.setdefault(_norm(entry), (entry, "journal", day["date"]))
    return found


Said = Tuple[str, str, int]  # day, "note" or "journal", place in that file's day


def _all_said(notes_text: str, journal_text: str) -> Dict[str, List[Said]]:
    """Normalized line -> every time it was written."""
    said: Dict[str, List[Said]] = {}
    for nth, n in enumerate(reversed(df.parse_notes(notes_text))):  # oldest first
        said.setdefault(_norm(n["text"]), []).append((n["date"], "note", nth))
    places: Dict[str, int] = {}  # a day can have more than one heading
    for day in df.parse_journal(journal_text):  # one day's headings stay in the file's order
        for entry in day["entries"]:
            nth = places[day["date"]] = places.get(day["date"], 0) + 1
            said.setdefault(_norm(entry), []).append((day["date"], "journal", nth))
    return said


def _is_later(evidence: List[Said], line: List[Said]) -> bool:
    """The evidence was written after the line's last time. On one day a note and a journal
    entry have no known order: no."""
    def after(a: Said, b: Said) -> bool:
        return a[0] > b[0] or (a[:2] == b[:2] and a[2] > b[2])
    return any(all(after(e, x) for x in line) for e in evidence)


class Project(NamedTuple):
    """One project as it is at the start of its turn, to check answers against."""
    slug: str
    notes: str
    journal: str
    releases_text: str  # "" for a project the release notes aren't about
    lines: Dict[str, Tuple[str, str, str]]  # _lines
    said: Dict[str, List[Said]]             # _all_said
    releases: List[str]
    release_days: Dict[str, str]            # _release_days


def _pair(claim: dict) -> Tuple[str, str]:
    return _norm(claim["line"]), _norm(claim["evidence"])


def _can_be(claim: dict, project: Project) -> bool:
    """Whether a claim ({line, evidence, evidence_source, ...}) can be true: the line is there,
    and its evidence is another line that's later, or a release line that came no earlier than the
    day the line was last written (a release has no day of its own)."""
    line, shows = _pair(claim)
    if line not in project.lines or line == shows:
        return False
    if claim["evidence_source"] == "release":
        return claim["evidence"] in project.releases and all(
            day <= project.release_days[shows] for day, _, _ in project.said[line])
    return shows in project.lines and _is_later(project.said[shows], project.said[line])


def _claim(project: Project, line: str, shows: str) -> Optional[dict]:
    """The claim that `line` is settled by `shows` (both normalized), if they're there."""
    if line not in project.lines:
        return None
    if shows in project.lines:
        evidence, source = project.lines[shows][:2]
    else:
        evidence, source = next((x for x in project.releases if _norm(x) == shows), None), "release"
    if evidence is None:
        return None
    return {"project": project.slug, "source": project.lines[line][1],
            "line": project.lines[line][0], "evidence": evidence, "evidence_source": source}


def _release_line(said: str, releases: List[str]) -> str:
    """The release line `said` copies, normalized: one with this start, if only one has it. `said`
    itself when it's too short for that, or none does."""
    said = _norm(said.rstrip(" .\u2026"))
    starts = [_norm(line) for line in releases if _norm(line).startswith(said)]
    return starts[0] if len(said) >= RELEASE_START and len(starts) == 1 else said


def parse_settled(answer: str, project: Project) -> Tuple[List[dict], int, int]:
    """(the claims in the model's answer to SETTLED_PROMPT that can be true, for VERDICT_PROMPT to
    judge; how many it offered; how many of those match nothing). An answer that was cut off
    counts up to its last whole line."""
    if getattr(answer, "cut", False):
        answer = answer[:answer.rfind("\n") + 1]
    offered = [raw for raw in answer.splitlines() if "|" in raw]
    claims: List[dict] = []
    for raw in offered:
        parts = _SETTLED.sub("", raw).rstrip(" |").split("|")
        for i in range(1, len(parts)):  # a line may have a "|" of its own
            line, shows = (_OPEN.match("|".join(half)) for half in (parts[:i], parts[i:]))
            if not line or not shows:
                continue
            copied = _norm(shows.group(1))
            if copied not in project.lines:
                copied = _release_line(shows.group(1), project.releases)
            claim = _claim(project, _norm(line.group(1)), copied)
            if claim:
                claims.append(claim)
                break
    return [c for c in claims if _can_be(c, project)], len(offered), len(offered) - len(claims)


def parse_verdict(answer: str) -> str:
    """SAME, PART or OTHER: the word after the last "VERDICT:". "" without one."""
    _, found, after = (answer or "").replace("*", "").upper().rpartition("VERDICT:")
    word = re.match(r"\s*(\w+)", after) if found else None
    return word.group(1) if word else ""


def _verdict_key(pair: Tuple[str, str]) -> str:
    """A pair under this wording of the check: another wording judges it again."""
    return hashlib.sha1("\n".join((VERDICT_PROMPT,) + pair).encode("utf-8")).hexdigest()[:16]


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
    an unchanged project isn't asked again. Beside them the settled lines, every verdict on a
    pair (so it's asked about once), and the newest release notes it was sent."""

    def __init__(self, desk, llm, path: Path, idle_seconds: float,
                 last_activity: Callable[[], float], clock: Callable[[], float] = time.time,
                 every_s: float = EVERY_S, on_done: Optional[Callable[[], None]] = None):
        self.on_done = on_done  # called after a pass, which used the model (warm.py)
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
        self._hashes: Dict[str, Optional[str]] = state.get("hashes") or {}
        self._settled: List[dict] = [{k: v for k, v in s.items() if k != "by"}  # an older file's
                                     for s in state.get("settled") or []]
        # slug -> _verdict_key -> {line, evidence, verdict (None: none yet), failed, offered (by the
        # last answer that could; an older file has none)}
        self._verdicts: Dict[str, Dict[str, dict]] = state.get("verdicts") or {}
        self._releases: dict = state.get("releases") or {}  # version, text, days (_release_days)
        if self._releases:  # an older file has no days
            self._releases["days"] = _release_days(self._releases["text"], self._releases.get("days") or {})
        self._releases_read: Optional[str] = state.get("releases_read")  # the last pass's version
        self._head: Optional[str] = state.get("head")
        self._ran_at: Optional[float] = state.get("ran_at")

    # -- the pass ---------------------------------------------------------------------

    def _idle(self) -> bool:
        return self.clock() - self.last_activity() >= self.idle_seconds

    def run_once(self) -> bool:
        """A pass if one is due (the desk changed, new releases came, or EVERY_S passed) and the
        laptop is idle. True if it ran (or started and stopped for him)."""
        now = self.clock()
        if not self._idle():
            return False
        head = self.desk.git.head()
        if head == self._head and self._releases.get("version") == self._releases_read \
                and self._ran_at is not None and now - self._ran_at < self.every_s:
            return False
        if not self._running.acquire(blocking=False):
            return False
        try:
            self._pass(head, now)
            return True
        finally:
            self._running.release()
            if self.on_done:
                self.on_done()

    def _pass(self, head: Optional[str], now: float) -> None:
        with self._lock:
            old_by_project: Dict[str, List[dict]] = {}
            for t in self._threads:
                old_by_project.setdefault(t["project"], []).append(t)
            settled_by_project: Dict[str, List[dict]] = {}
            for s in self._settled:
                settled_by_project.setdefault(s["project"], []).append(s)
            hashes: Dict[str, Optional[str]] = dict(self._hashes)  # None: to be read again
            releases = dict(self._releases)
        found: List[dict] = []
        settled: List[dict] = []
        stopped = False
        slugs = self.desk._project_slugs()
        for slug in slugs:
            project = self._read(slug, releases if slug in RELEASES_FOR else {})
            self._forget_verdicts(project)
            old = old_by_project.get(slug, [])
            before = settled_by_project.get(slug, [])
            old_settled = self._holding(before, project)
            if len(old_settled) < len(before):  # no longer what the text of this hash gave
                hashes[slug] = None
            if stopped:
                found += old
                settled += old_settled
                continue
            try:
                threads, now_settled, hashes[slug] = self._project(
                    project, hashes.get(slug), old, old_settled)
                found += threads
                settled += now_settled
            except _Busy:
                stopped = True
                found += old
                settled += self._holding(old_settled, project)  # new pairs may put one in doubt
                hashes[slug] = None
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
            self._threads, self._settled, self._hashes = found, settled, hashes
            self._verdicts = {k: v for k, v in self._verdicts.items() if v and k in slugs}
            if not stopped:  # stopped: the next idle moment finishes it
                self._head, self._ran_at, self._first = head, now, False
                self._releases_read = releases.get("version")
            self._save()
        open_count = sum(1 for t in found if not t["dismissed"])
        print(f"[threads] pass: {open_count} open, {len(settled)} settled across the desk", flush=True)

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

    def _read(self, slug: str, releases: dict) -> Project:
        notes, journal = self.desk._file(slug, "notes"), self.desk._file(slug, "journal")
        text = releases.get("text", "")
        return Project(slug, notes, journal, text, _lines(notes, journal),
                       _all_said(notes, journal), _release_lines(text), releases.get("days", {}))

    # -- settled lines and their verdicts -----------------------------------------------------

    def _holding(self, claims: List[dict], project: Project) -> List[dict]:
        """The settled lines among confirmed `claims`, one per line: they can be true on the desk
        as it is now, by evidence that isn't in doubt itself."""
        doubted = self._doubted(project)
        kept: Dict[str, dict] = {}
        for c in claims:
            line, shows = _pair(c)
            if _can_be(c, project) and (c["evidence_source"] == "release" or shows not in doubted):
                kept.setdefault(line, c)
        return list(kept.values())

    def _doubted(self, project: Project) -> AbstractSet[str]:
        """The lines that prove nothing about others, because something may have settled them
        ("fixed", then "jams again"): the check said so, or hasn't given a readable answer. A later
        line that did only part of it counts too, as "jams again" may be judged so against
        "fixed"; a release doesn't."""
        doubted = set()
        for v in self._verdicts.get(project.slug, {}).values():
            claim = _claim(project, v["line"], v["evidence"])
            if claim is None or not _can_be(claim, project) or v["verdict"] == "OTHER":
                continue
            if v["verdict"] != "PART" or claim["evidence_source"] != "release":
                doubted.add(v["line"])
        return doubted

    def _forget_verdicts(self, project: Project) -> None:
        """Those on a line or evidence that's gone, or by another wording of the check."""
        with self._lock:
            self._verdicts[project.slug] = {
                k: v for k, v in self._verdicts.get(project.slug, {}).items()
                if _claim(project, v["line"], v["evidence"])
                and k == _verdict_key((v["line"], v["evidence"]))}

    def _confirmed(self, claims: List[dict], project: Project, shown: AbstractSet[str],
                   ask: Callable[[str, str, int], str]) -> Tuple[List[dict], bool]:
        """(the claims VERDICT_PROMPT finds the same thing, whether every pair is judged now).
        Those are the `claims` of this answer, and the earlier ones it couldn't offer, as their line
        or evidence wasn't in what the model was `shown` (_shown). Asks about each pair without a
        verdict, also those not offered again, which only matter for what's in doubt. A failing
        call doesn't stop the others, two in a row do; it raises at the end, unless its pair is
        given up on."""
        # Recorded before they're asked: in doubt until then. After this only values change, so
        # _save can run meanwhile
        with self._lock:
            verdicts = self._verdicts.setdefault(project.slug, {})
            for pair in map(_pair, claims):
                verdicts.setdefault(_verdict_key(pair), {
                    "line": pair[0], "evidence": pair[1], "verdict": None, "failed": 0})
            offered = {_verdict_key(_pair(c)) for c in claims}
            for key, v in verdicts.items():
                if key in offered or (v["line"] in shown and v["evidence"] in shown):
                    v["offered"] = key in offered
        tries: Dict[str, int] = {}
        error: Optional[Exception] = None
        failed_last, all_judged = False, True
        for v in list(verdicts.values()):
            claim = _claim(project, v["line"], v["evidence"])
            if v["verdict"] is not None or v["failed"] >= CALL_TRIES or not _can_be(claim, project):
                continue
            tries[v["line"]] = tries.get(v["line"], 0) + 1
            if tries[v["line"]] > EVIDENCE_TRIES:
                all_judged = False
                continue
            try:
                v["verdict"] = parse_verdict(ask(
                    VERDICT_PROMPT, f"NOTE: {claim['line']}\nLATER: {claim['evidence']}", VERDICT_TOKENS))
                failed_last = False
            except (LLMError, OSError, ValueError) as exc:
                # Counts against the pair: the settled question got its answer just before, so a
                # model that's down altogether never gets here
                v["failed"] += 1
                if failed_last:
                    raise
                failed_last = True
                if v["failed"] < CALL_TRIES:
                    error = exc
        if error is not None:
            raise error
        same = [v for v in verdicts.values() if v["verdict"] == "SAME" and v.get("offered", True)]
        return [_claim(project, v["line"], v["evidence"]) for v in same], all_judged

    # -- one project ----------------------------------------------------------------------------

    def _project(self, project: Project, last_hash: Optional[str], old: List[dict],
                 old_settled: List[dict]) -> Tuple[List[dict], List[dict], Optional[str]]:
        """(the project's threads, its settled lines, the hash of what was read: None when it has
        to be read again). Unchanged since the last pass: its old ones. The model failing: its
        tasks, and its old note/journal threads and settled lines."""
        slug, notes, journal, lines = project.slug, project.notes, project.journal, project.lines
        tasks = self._tasks(slug)
        text = project_input(slug, "\n".join(f"- {i}: {t}" for i, t in tasks.items()),
                             notes, journal)
        # Without the tasks (live 23 Dec): with them, the settled answer was all about the tasks.
        # The releases get the room that's left
        settled_text, head = project_input(slug, None, notes, journal), "Release notes (newest first):\n"
        releases = _fit_releases(parse_releases(project.releases_text),
                                 min(RELEASES_CAP, INPUT_CAP - len(settled_text) - len(head)))
        if releases:
            settled_text += head + releases
        # the questions too: hashes from before they were asked, or worded so, don't count
        digest = hashlib.sha1((SETTLED_PROMPT + VERDICT_PROMPT + text + settled_text)
                              .encode("utf-8")).hexdigest()
        if digest == last_hash:
            return old, old_settled, digest
        if self.llm is None or not lines:
            return parse_answer(slug, "", lines, tasks), old_settled, digest

        fit = _release_lines(releases)
        if len(fit) < len(project.releases):
            print(f"[threads] {slug}: {len(fit)} of {len(project.releases)} release lines fit",
                  flush=True)

        def ask(prompt: str, about: str, max_tokens: int = MAX_TOKENS) -> str:
            if not self._idle():
                raise _Busy()
            return self.llm.chat(
                [{"role": "system", "content": prompt}, {"role": "user", "content": about}],
                temperature=0.2, max_tokens=max_tokens)[0]

        try:
            opened = ask(PROMPT, text)
            done = ask(DONE_PROMPT, text) if tasks else ""
            threads = parse_answer(slug, opened, lines, tasks, done=done)
        except (LLMError, OSError, ValueError) as exc:
            print(f"[threads] {slug}: {type(exc).__name__}: {exc}; keeping its old ones",
                  flush=True)
            kept = [t for t in old if not str(t.get("source")).startswith("task:")]
            return parse_answer(slug, "", lines, tasks) + kept, old_settled, None
        try:
            answer = ask(SETTLED_PROMPT, settled_text, SETTLED_TOKENS)
            claims, offered, unmatched = parse_settled(answer, project._replace(releases=fit))
            if getattr(answer, "cut", False):
                print(f"[threads] {slug}: the settled answer ran out of tokens", flush=True)
            if unmatched:
                print(f"[threads] {slug}: {unmatched} of {offered} settled lines offered match "
                      "nothing", flush=True)
            confirmed, all_judged = self._confirmed(claims, project, _shown(settled_text), ask)
            settled = self._holding(confirmed, project)
            if not all_judged:
                digest = None
        except (LLMError, OSError, ValueError) as exc:
            print(f"[threads] {slug}: {type(exc).__name__}: {exc}; keeping its old settled lines",
                  flush=True)
            settled, digest = self._holding(old_settled, project), None
        gone = {(s["source"], _norm(s["line"])) for s in settled}
        return [t for t in threads if (t["source"], _norm(t["line"])) not in gone], settled, digest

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

    def settled(self) -> List[dict]:
        """The note and journal lines a later line or a release shows as done, each with it."""
        with self._lock:
            return [dict(s) for s in self._settled]

    def releases_version(self) -> str:
        """The version of the release notes held, "" without any."""
        with self._lock:
            return self._releases.get("version", "")

    def set_releases(self, version: str, text: str) -> bool:
        """Keep Appy's release notes (WHATS_NEW.md, up to `version`), for the next pass to read.
        False, and nothing changes: not newer than the ones held, or not release notes."""
        newer, releases = parse_version(version), parse_releases(text, version)
        if newer is None or not releases:
            return False
        with self._lock:
            held = parse_version(self._releases.get("version", ""))
            if held is not None and newer <= held:
                return False
            kept = _fit_releases(releases)  # all: a line may be settled by an old one
            self._releases = {"version": version.strip(), "text": kept,
                              "days": _release_days(kept, self._releases.get("days", {}))}
            self._save()
        return True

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
                                       "settled": self._settled, "verdicts": self._verdicts,
                                       "releases": self._releases,
                                       "releases_read": self._releases_read,
                                       "hashes": self._hashes, "head": self._head,
                                       "ran_at": self._ran_at}, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as exc:
            print(f"[threads] couldn't save {self.path}: {exc}", flush=True)
