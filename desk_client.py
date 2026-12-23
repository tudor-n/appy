"""The laptop's side of the desk: HTTP calls to the memory service's /desk/* routes.

Model-facing methods return a JSON string and never raise. Structured methods (for the
card) return a dict, or None when the service can't be reached.
"""
from __future__ import annotations

import json
import time
from typing import Optional

import httpx

from memory_client import MemoryClient

UNREACHABLE = json.dumps({"error": "the desk is unreachable right now"})
PAIR_S = 5.0  # threads() and settled() this close together share one answer
_LOCAL_BUG = "desk call failed: "
DESK_RULES = (
    "The desk holds Tudor's tasks, reminders and project notes (spec, journal, notes); it is "
    "separate from long-term memory. Facts about Tudor go to memory; project specs, numbers, "
    "versions, tasks, reminders and dates go to the desk with desk_add. Any request to remind, "
    "add, note, file, move, push, mark done, delete, show, open or close something on the desk, and any "
    "fact about a project (hardware, a part, a version, a number), needs a desk_add or desk tool call first (a real "
    "tool call, never text like desk_add(...), and no [expression] tag before it), then a short reply. \"What do I need to do or look into?\" is desk "
    "agenda. Never "
    "say something is filed, done or changed unless you called the tool this turn. Answer "
    "questions about a project's numbers, specs, architecture or tasks from its project notes "
    "(an attached spec, or desk search/read), never from memory or by guessing. Dates in desk "
    "calls are YYYY-MM-DD or YYYY-MM-DD HH:MM, worked out from the date in the turn stamp."
)


def is_outage(data) -> bool:
    """An error the model can't fix by changing its call: the Mac unreachable, a server
    failure (5xx) or a local bug. Bad input (a 4xx) is not one."""
    if not isinstance(data, dict) or "error" not in data:
        return False
    error = str(data["error"])
    return (error == json.loads(UNREACHABLE)["error"] or error.startswith(_LOCAL_BUG)
            or int(data.get("status") or 0) >= 500)


def projects_block(projects: list[dict], news: Optional[dict[str, list[str]]] = None) -> str:
    """The prompt's project list and the desk's rules; `news` (DeskView.news) puts each
    project's newest journal entries under it."""
    lines = []
    for p in projects:
        lines.append(f"{p['slug']} | {p.get('title') or p['slug']}")
        lines += [f"  latest: {entry}" for entry in (news or {}).get(p["slug"], ())]
    return "[Projects]\n" + ("\n".join(lines) if lines else "(none yet)") + "\n\n" + DESK_RULES


class DeskClient:
    def __init__(self, http: httpx.Client, session_id: str):
        self.http = http
        self.session_id = session_id
        # The half of the last /desk/threads answer nobody took yet: (name, list, when)
        self._half: Optional[tuple[str, Optional[list], float]] = None

    @classmethod
    def from_memory(cls, memory: Optional[MemoryClient]) -> Optional["DeskClient"]:
        return None if memory is None else cls(memory.http, memory.session_id)

    # -- tools: each returns a JSON string for the model ----------------------------

    def add(self, **fields) -> str:
        return self._call("POST", "/desk/add", body={**fields, "session": self.session_id})

    def search(self, q: str, project: Optional[str] = None) -> str:
        return self._call("GET", "/desk/search", params=_params(q=q, project=project))

    def read(self, project: str, part: str) -> str:
        return self._call("GET", "/desk/read", params={"project": project, "part": part})

    # -- structured: a dict, or None if unreachable ----------------------------------

    def agenda(self, project: Optional[str] = None) -> Optional[dict]:
        return self._data("GET", "/desk/agenda", params=_params(project=project))

    def projects(self) -> Optional[list]:
        data = self._data("GET", "/desk/projects")
        if data is None:
            return None
        return [] if "error" in data else list(data.get("projects") or [])

    def view(self, project: str, part: str) -> Optional[dict]:
        return self._data("GET", "/desk/view", params={"project": project, "part": part})

    def item(self, id: str, action: str, **fields) -> Optional[dict]:
        return self._data("POST", f"/desk/item/{id}",
                          body={**fields, "action": action, "session": self.session_id})

    def threads(self) -> Optional[list]:
        """The desk's loose ends (4.4 PR 4): [] when the Mac has none (or no pass yet, or an
        older service without the route), None when it's unreachable."""
        return self._pass("threads", other="settled")

    def settled(self) -> Optional[list]:
        """The note and journal lines a later line or a release shows as done ({project, source,
        line, evidence, evidence_source}): [] when there are none or the service is older, None
        when it's unreachable."""
        return self._pass("settled", other="threads")

    def _pass(self, name: str, other: str) -> Optional[list]:
        """One half of GET /desk/threads. The other is kept for whoever asks for it next, once
        and only for PAIR_S: openers want both."""
        half, self._half = self._half, None
        if half is not None and half[0] == name and time.monotonic() - half[2] < PAIR_S:
            return half[1]
        data = self._data("GET", "/desk/threads")

        def part(key: str) -> Optional[list]:
            if data is None:
                return None
            return [] if "error" in data else list(data.get(key) or [])
        self._half = (other, part(other), time.monotonic())
        return part(name)

    def send_releases(self, version: str, text: str) -> Optional[dict]:
        """Appy's release notes, for the Mac's pass: {"stored": whether they were new to it,
        "version": the one it holds}. None when it's unreachable, older, or didn't take them."""
        data = self._data("POST", "/desk/releases", body={"version": version, "text": text})
        return None if data is None or "error" in data else data

    def thread(self, id: str, action: str) -> Optional[dict]:
        """Mark a loose end `asked` or `dismiss`."""
        self._half = None  # from before this
        return self._data("POST", f"/desk/threads/{id}", body={"action": action})

    def rename(self, project: str, to: str) -> Optional[dict]:
        return self._data("POST", "/desk/rename",
                          body={"project": project, "to": to, "session": self.session_id})

    def delete_project(self, project: str) -> Optional[dict]:
        return self._data("POST", "/desk/delete_project",
                          body={"project": project, "session": self.session_id})

    def remove_spec(self, project: str, line: str) -> Optional[dict]:
        return self._data("POST", "/desk/remove_spec",
                          body={"project": project, "line": line, "session": self.session_id})

    def undo(self, expect: Optional[str] = None) -> Optional[dict]:
        body = {"session": self.session_id}
        if expect:
            body["expect"] = expect
        return self._data("POST", "/desk/undo", body=body)

    def _data(self, method: str, path: str, body: Optional[dict] = None,
              params: Optional[dict] = None) -> Optional[dict]:
        raw = self._call(method, path, body, params)
        return None if raw == UNREACHABLE else json.loads(raw)

    def _call(self, method: str, path: str, body: Optional[dict] = None,
              params: Optional[dict] = None) -> str:
        try:
            r = self.http.request(method, path, json=body, params=params)
            data = r.json()
        except (httpx.TransportError, httpx.InvalidURL, ValueError) as exc:
            print(f"[desk] {method} {path!r} failed: {type(exc).__name__}: {exc}")
            return UNREACHABLE
        except Exception as exc:  # a local bug (e.g. unserializable fields): not "unreachable"
            print(f"[desk] {method} {path!r} failed: {type(exc).__name__}: {exc}")
            return json.dumps({"error": f"{_LOCAL_BUG}{type(exc).__name__}: {exc}"})
        if not isinstance(data, dict):
            return UNREACHABLE
        if r.status_code >= 500:
            if "error" not in data:
                return UNREACHABLE
            data = {**data, "status": r.status_code}  # an outage, not bad input (is_outage)
        elif r.status_code == 404 and "error" in data:
            data = {**data, "status": 404}  # a project that's gone (desk_view falls back)
        elif r.status_code >= 400 and "error" not in data:
            # e.g. {"detail": "Not Found"} from a route the Mac doesn't have yet
            detail = data.get("detail")
            if detail and not isinstance(detail, str):
                detail = json.dumps(detail, ensure_ascii=False)
            print(f"[desk] {method} {path!r}: {r.status_code} {detail or r.reason_phrase}")
            data = {"error": detail or r.reason_phrase or f"HTTP {r.status_code}"}
        return json.dumps(data, ensure_ascii=False)


def _params(**kw) -> dict:
    return {k: v for k, v in kw.items() if v is not None}
