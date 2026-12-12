"""Notes typed on the tablet, and measurement requests from Claude Code agents (ported from
ATLAS's tablet_routes: the limits, answer_text).

Notes: ~/.local/share/appy/tablet-notes.jsonl, one JSON object a line, appended: a note
{"id", "at", "text", "client_id", "answer_to"} or a tombstone {"id", "deleted": true}.
Requests: ~/.local/share/appy/tablet-requests.json (the whole list, rewritten on change).
"""
from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
from datetime import datetime
from pathlib import Path

NOTE_MAX = 20000
TITLE_MAX, ITEM_MAX, ITEMS_MAX, ANSWER_MAX = 80, 120, 20, 200
REQUESTS_KEPT = 50  # closed ones beyond this are dropped from the file
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_CLIENT_ID = re.compile(r"[A-Za-z0-9_-]{8,64}")


def _stamp() -> str:
    return datetime.now().isoformat(timespec="seconds")


def check_client_id(cid) -> str | None:
    """The tablet's own id for one send (so a resend after a lost response lands once)."""
    if cid is None:
        return None
    if not isinstance(cid, str) or not _CLIENT_ID.fullmatch(cid):
        raise ValueError("client_id must be 8-64 letters, digits, '-' or '_'")
    return cid


def one_line(value, limit: int, what: str) -> str:
    """Agent text for the tablet: one line, trimmed, at most `limit` characters."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{what} must be a non-empty string")
    value = value.strip()
    if len(value) > limit:
        raise ValueError(f"{what} is longer than {limit} characters")
    if _CONTROL.search(value):
        raise ValueError(f"{what} must be one line, without control characters")
    return value


class Notes:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._notes: list[dict] = []
        self._load()

    def _load(self) -> None:
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return
        gone = set()
        for line in lines:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if not isinstance(rec, dict) or not isinstance(rec.get("id"), str):
                continue
            if rec.get("deleted"):
                gone.add(rec["id"])
            elif isinstance(rec.get("text"), str):
                self._notes.append(rec)
        self._notes = [n for n in self._notes if n["id"] not in gone]

    def _append(self, rec: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def add(self, text: str, client_id: str | None = None,
            answer_to: str | None = None) -> tuple[dict, bool]:
        """(the note, whether it's new). A `client_id` seen before returns that note again."""
        if not isinstance(text, str) or not text.strip():
            raise ValueError("the note is blank")
        if len(text) > NOTE_MAX:
            raise ValueError(f"the note is longer than {NOTE_MAX} characters")
        client_id = check_client_id(client_id)
        with self._lock:
            if client_id:
                for n in self._notes:
                    if n.get("client_id") == client_id:
                        return self._public(n), False
            note = {"id": f"n-{int(time.time()):x}{secrets.token_hex(2)}", "at": _stamp(),
                    "text": text.strip("\n"), "client_id": client_id, "answer_to": answer_to}
            self._append(note)
            self._notes.append(note)
            return self._public(note), True

    def by_client(self, client_id: str) -> dict | None:
        """The note sent with this client id, if it is still there."""
        with self._lock:
            n = next((n for n in self._notes if n.get("client_id") == client_id), None)
            return self._public(n) if n else None

    def delete(self, note_id: str) -> bool:
        with self._lock:
            if not any(n["id"] == note_id for n in self._notes):
                return False
            self._append({"id": note_id, "deleted": True})
            self._notes = [n for n in self._notes if n["id"] != note_id]
            return True

    def recent(self, n: int = 10) -> list[dict]:
        with self._lock:
            return [self._public(x) for x in reversed(self._notes[-n:])]

    def last(self) -> dict | None:
        with self._lock:
            return self._public(self._notes[-1]) if self._notes else None

    @staticmethod
    def _public(note: dict) -> dict:
        return {"id": note["id"], "at": note.get("at", ""), "text": note["text"],
                "answer_to": note.get("answer_to")}


def answer_text(req: dict, answers: dict[int, str]) -> str:
    """The note one set of answers becomes (ATLAS's format): the request, then each answered
    item; items left empty are named on a last line, so nothing is silently missing."""
    head = f"Measurements: {req['title']}" + (f" ({req['project']})" if req.get("project") else "")
    lines = [head] + [f"- {item}: {answers[i]}" for i, item in enumerate(req["items"]) if i in answers]
    skipped = [item for i, item in enumerate(req["items"]) if i not in answers]
    if skipped:
        lines.append("(not answered: " + "; ".join(skipped) + ")")
    return "\n".join(lines)


def project_of(cwd: str | None) -> str | None:
    """The project an agent works in: its git repo's name (a worktree's main repo), else the
    folder's name."""
    if not cwd or not cwd.strip():
        return None
    start = Path(cwd)
    for d in (start, *start.parents):
        git = d / ".git"
        if git.is_dir():
            return d.name
        if git.is_file():
            try:
                line = git.read_text(encoding="utf-8").strip()
            except OSError:
                return d.name
            m = re.match(r"gitdir:\s*(.+)", line)
            if m:
                parts = Path(m.group(1).strip()).parts
                if ".git" in parts:  # <repo>/.git/worktrees/<name>
                    return parts[parts.index(".git") - 1] if parts.index(".git") > 0 else d.name
            return d.name
    return start.name or None


class Requests:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._cond = threading.Condition()
        self._items: list[dict] = []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                self._items = [r for r in data if isinstance(r, dict) and "id" in r]
        except (OSError, ValueError):
            pass

    def _save(self) -> None:
        closed = [r for r in self._items if r["status"] != "open"]
        if len(closed) > REQUESTS_KEPT:
            drop = {r["id"] for r in closed[:len(closed) - REQUESTS_KEPT]}
            self._items = [r for r in self._items if r["id"] not in drop]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._items, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    def add(self, title, items, cwd: str | None = None) -> dict:
        title = one_line(title, TITLE_MAX, "title")
        if not isinstance(items, list) or not 1 <= len(items) <= ITEMS_MAX:
            raise ValueError(f"items must be a list of 1 to {ITEMS_MAX} measurements")
        items = [one_line(v, ITEM_MAX, f"item {n}") for n, v in enumerate(items, 1)]
        req = {"id": f"r-{int(time.time()):x}{secrets.token_hex(2)}", "title": title,
               "items": items, "project": project_of(cwd) if isinstance(cwd, str) else None,
               "created": _stamp(), "status": "open", "answer": None, "note_id": None}
        with self._cond:
            self._items.append(req)
            self._save()
            self._cond.notify_all()
            return dict(req)

    def get(self, req_id: str) -> dict | None:
        with self._cond:
            r = next((r for r in self._items if r["id"] == req_id), None)
            return dict(r) if r else None

    def open(self) -> list[dict]:
        with self._cond:
            return [dict(r) for r in self._items if r["status"] == "open"]

    @staticmethod
    def clean_answers(req: dict, raw) -> dict[int, str]:
        """The tablet's answers ({"0": "412 mm", ...}) checked: known items, one line each;
        blank ones dropped. ValueError if none is left."""
        if not isinstance(raw, dict):
            raise ValueError("answers must be an object: item number to value")
        answers: dict[int, str] = {}
        for key, value in raw.items():
            try:
                i = int(key)
            except (TypeError, ValueError):
                raise ValueError(f"unknown item {key!r}") from None
            if not 0 <= i < len(req["items"]):
                raise ValueError(f"unknown item {key!r}")
            if value is None or (isinstance(value, str) and not value.strip()):
                continue
            answers[i] = one_line(value, ANSWER_MAX, f"the answer to item {i + 1}")
        if not answers:
            raise ValueError("fill in at least one value")
        return answers

    def answer(self, req_id: str, answers: dict, note_id: str) -> dict:
        """Close a request with its answers. KeyError: no such request; LookupError: it's
        already closed; ValueError: bad answers."""
        with self._cond:
            req = next((r for r in self._items if r["id"] == req_id), None)
            if req is None:
                raise KeyError(req_id)
            if req["status"] != "open":
                raise LookupError("this request was already answered")
            answers = self.clean_answers(req, answers)
            req.update(status="answered", answer=answer_text(req, answers), note_id=note_id,
                       answered=_stamp())
            self._save()
            self._cond.notify_all()
            return dict(req)

    def dismiss(self, req_id: str) -> bool:
        with self._cond:
            req = next((r for r in self._items if r["id"] == req_id and r["status"] == "open"), None)
            if req is None:
                return False
            req["status"] = "dismissed"
            self._save()
            self._cond.notify_all()
            return True

    def wait(self, req_id: str, timeout: float) -> dict | None:
        """The request once it isn't open any more, or as it is after `timeout` seconds."""
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                req = next((r for r in self._items if r["id"] == req_id), None)
                if req is None:
                    return None
                left = deadline - time.monotonic()
                if req["status"] != "open" or left <= 0:
                    return dict(req)
                self._cond.wait(left)
