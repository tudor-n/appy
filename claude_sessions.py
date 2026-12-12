"""Claude Code sessions, from the hooks bin/appy-hook posts (4.5 piece 3a, after ATLAS's agents.py).

One row per `session_id`: its folder, project (the worktree's top folder, "appy-44"), repo
("appy"), branch, state and when its turn started. States:
- `running` from a prompt (UserPromptSubmit);
- `waiting` from a Notification of permission_prompt, elicitation_dialog or agent_needs_input;
- `finished` from Stop, `failed` from StopFailure;
- gone at SessionEnd (on_change sees "gone").
`idle` is a session that started and has had no prompt yet.

The payload comes from outside: cwd and the rest are only used to find the repo on disk, and
only the cleaned project, repo and branch names (clean_name) ever reach a prompt. PostToolUse
isn't hooked, so a waiting session isn't told when Tudor answers it; `answered()` reads the
session's transcript's time (only under ~/.claude) to find that out.
"""
from __future__ import annotations

import os
import re
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

WAIT_NOTIFICATIONS = ("permission_prompt", "elicitation_dialog", "agent_needs_input")
KEEP_STATE_SOURCES = ("resume", "clear", "compact", "fork")
NAME_MAX = 40
# The transcript written this long after a wait began: he answered it (the tool ran)
ANSWER_GRACE_S = 3.0
STALE_S = 12 * 3600  # a row with no event for this long is forgotten (a crashed session)
_NOT_NAME = re.compile(r"[^\w.\-/ ]+")
_HEX40 = re.compile(r"^[0-9a-fA-F]{40}$")


def clean_name(text: str | None) -> str:
    """Only letters, digits, `.-/_` and spaces, at most NAME_MAX: a name that can go in a prompt."""
    if not isinstance(text, str):
        return ""
    return re.sub(r"\s+", " ", _NOT_NAME.sub("", text)).strip()[:NAME_MAX].strip()


def find_git(cwd: str) -> tuple[Path, Path, str] | None:
    """(worktree top, its git dir, the main repo's name), walking up from cwd. A `.git` file
    (a worktree) is followed to its git dir, and that one's commondir to the main repo."""
    if not cwd:
        return None
    start = Path(cwd)
    for d in (start, *start.parents):
        g = d / ".git"
        try:
            if g.is_dir():
                return d, g, d.name
            if g.is_file():
                m = re.match(r"\s*gitdir:\s*(.+?)\s*$", g.read_text(encoding="utf-8", errors="replace"))
                if not m:
                    continue
                gitdir = Path(m.group(1))
                gitdir = gitdir if gitdir.is_absolute() else (d / gitdir).resolve()
                repo = d.name
                try:
                    common = (gitdir / (gitdir / "commondir").read_text(encoding="utf-8").strip()).resolve()
                    repo = common.parent.name if common.name == ".git" else common.name
                except OSError:
                    if gitdir.parent.name == "worktrees" and gitdir.parent.parent.name == ".git":
                        repo = gitdir.parent.parent.parent.name
                return d, gitdir, repo
        except OSError:
            continue
    return None


def read_branch(cwd: str) -> str | None:
    found = find_git(cwd)
    if not found:
        return None
    try:
        head = (found[1] / "HEAD").read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    if head.startswith("ref:"):
        ref = head[4:].strip()
        return ref[len("refs/heads/"):] if ref.startswith("refs/heads/") and len(ref) > 11 else None
    return "detached" if _HEX40.match(head) else None


def project_of(cwd: str) -> tuple[str, str]:
    """(project, repo): the worktree's top folder and the main repo's name; the folder's own
    name twice when it isn't in a repo."""
    found = find_git(cwd)
    if found:
        return found[0].name, found[2]
    name = Path(cwd).name if cwd else ""
    return name, name


@dataclass
class Session:
    id: str
    cwd: str = ""
    project: str = ""
    repo: str = ""
    branch: str = ""
    state: str = "idle"
    since: float = 0.0           # wall clock: when this state began
    kind: str = ""               # the notification type for `waiting`, "stop_failure" for `failed`
    turn_started: float | None = None
    pid: int | None = None       # the claude process (appy-hook finds it), for is_looking_at
    transcript: str | None = None
    last_event: float = 0.0


def _s(v) -> str | None:
    return v if isinstance(v, str) and v else None


class Sessions:
    def __init__(self, on_change: Callable[[Session, str | None], None] | None = None,
                 clock: Callable[[], float] = time.time,
                 claude_root: Path = Path.home() / ".claude"):
        self.on_change = on_change
        self._clock = clock
        self._root = claude_root
        self._rows: dict[str, Session] = {}
        self._lock = threading.Lock()

    # -- events -----------------------------------------------------------------------------------
    def event(self, payload: dict) -> bool:
        """A hook's payload. True when a row changed state (or was made or removed)."""
        if not isinstance(payload, dict):
            raise ValueError("the event must be an object")
        sid, name = _s(payload.get("session_id")), _s(payload.get("hook_event_name"))
        if not sid or not name:
            raise ValueError("session_id and hook_event_name are required strings")
        now = self._clock()
        with self._lock:
            row = self._rows.get(sid)
            if name == "SessionEnd":
                if row is None:
                    return False
                del self._rows[sid]
                before, row = row.state, replace(row, state="gone", since=now)
                change = (row, before)
            else:
                target, kind = self._target(name, payload, row)
                if row is None and target is None:
                    return False  # an ignorable notification never makes a row
                before = None
                if row is None:
                    row = Session(id=sid, state=target or "idle", since=now)
                    self._rows[sid] = row
                    self._refresh(row, payload)
                else:
                    before = row.state
                    if name in ("SessionStart", "UserPromptSubmit"):
                        self._refresh(row, payload)
                row.last_event = now
                change = None
                if target is not None:
                    if name == "UserPromptSubmit":
                        row.turn_started = now
                    # every waiting notification is a new wait (a second permission prompt
                    # or a question in the same turn): its own "since" and its own line
                    if target != row.state or before is None or target == "waiting":
                        row.state, row.since, row.kind = target, now, kind
                        change = (replace(row), before)
                if change is None:
                    return False
        self._tell(*change)
        return True

    @staticmethod
    def _target(name: str, payload: dict, row: Session | None) -> tuple[str | None, str]:
        if name == "UserPromptSubmit":
            return "running", ""
        if name == "Stop":
            return "finished", ""
        if name == "StopFailure":
            return "failed", "stop_failure"
        if name == "Notification":
            kind = payload.get("notification_type")
            return ("waiting", kind) if kind in WAIT_NOTIFICATIONS else (None, "")
        if name == "SessionStart":
            if row is not None and payload.get("source") in KEEP_STATE_SOURCES:
                return None, ""
            return "idle", ""
        return None, ""

    def _refresh(self, row: Session, payload: dict) -> None:
        cwd = _s(payload.get("cwd"))
        if cwd:
            row.cwd = cwd
            project, repo = project_of(cwd)
            row.project, row.repo = clean_name(project), clean_name(repo)
            row.branch = clean_name(read_branch(cwd))
        pid = payload.get("claude_pid")
        if type(pid) is int and pid > 0:
            row.pid = pid
        if transcript := _s(payload.get("transcript_path")):
            row.transcript = transcript

    def _tell(self, row: Session, before: str | None) -> None:
        if self.on_change is None:
            return
        try:
            self.on_change(row, before)
        except Exception as exc:  # what's said never costs the tracker an event
            print(f"[claude] on_change failed: {type(exc).__name__}: {exc}")

    # -- reading ----------------------------------------------------------------------------------
    def get(self, sid: str) -> Session | None:
        with self._lock:
            row = self._rows.get(sid)
            return replace(row) if row else None

    def all(self) -> list[Session]:
        with self._lock:
            return [replace(r) for r in self._rows.values()]

    def needing(self) -> list[Session]:
        """The sessions waiting on him: a prompt or question, or a failure."""
        return [r for r in self.all() if r.state in ("waiting", "failed")]

    def _transcript_time(self, path: str | None) -> float | None:
        if not path:
            return None
        try:
            real, root = os.path.realpath(path), os.path.realpath(self._root)
            if not real.startswith(root + os.sep) or not real.endswith(".jsonl"):
                return None
            return os.stat(real).st_mtime
        except (OSError, ValueError):
            return None

    def answered(self, sid: str) -> bool:
        """Whether a waiting session has moved on (its transcript was written after the wait
        began): it's `running` again, silently as far as lines go (on_change still hears it)."""
        with self._lock:
            row = self._rows.get(sid)
            if row is None or row.state != "waiting":
                return False
            path, since = row.transcript, row.since
        written = self._transcript_time(path)
        if written is None or written <= since + ANSWER_GRACE_S:
            return False
        with self._lock:
            row = self._rows.get(sid)
            if row is None or row.state != "waiting" or row.since != since:
                return False
            before = row.state
            row.state, row.since, row.kind = "running", self._clock(), ""
            change = replace(row)
        self._tell(change, before)
        return True

    def prune(self, max_age_s: float = STALE_S) -> None:
        now = self._clock()
        with self._lock:
            for sid in [s for s, r in self._rows.items() if now - r.last_event > max_age_s]:
                del self._rows[sid]
