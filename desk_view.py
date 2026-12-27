"""The laptop's side of the desk card: which view the overlay's card shows, the pills for
every desk change, and what happens when Tudor clicks in the card.

Tool-side calls (`add`, `run`) are synchronous on the caller's thread. Clicks from the
overlay are queued onto this module's own thread (like MemoryReview), so the WebSocket
loop never waits on the Mac.
"""
from __future__ import annotations

import json
import queue
import re
import threading
from datetime import date
from typing import Callable, Optional

import desk_tidy
import greeting_seeds
from desk_client import UNREACHABLE, is_outage
from desk_tidy import ABOUT_KEYS

AGENDA_SHOWN = 100  # items on the card (it scrolls); past this, "+ N more"
AGENDA_LISTED = 8  # items named in a tool result
UNREACHABLE_TEXT = json.loads(UNREACHABLE)["error"]
ITEM_FIELDS = ("text", "due", "remind", "prio", "move_to")
PILL_KINDS = {"done": "done", "undone": "undone", "change": "change", "delete": "delete"}
CARD_ITEM_FIELDS = ("id", "text", "kind", "label", "prio", "overdue", "project")
DESK_KINDS = {"add", "undo", *PILL_KINDS.values()}
_ITEM_ID = re.compile(r"^[tr]-[0-9a-z]+$")
# A spec line, "Key: value" (what desk_add kind spec takes)
_SPEC_LINE = re.compile(r"^\s*(?:-\s*)?[^:\n]{1,40}:\s*\S")  # every `kind` of a desk_committed pill
MATCHES_LISTED = 8  # candidates named when query words match several items
# The overview tab: the spec line that says what the project is and does (its key, any of
# these, case-blind), then a few more spec facts, the next open tasks and the newest
# journal day's last entries
OVERVIEW_FACTS = 4
OVERVIEW_NEXT = 3
OVERVIEW_LATEST = 2
# The prompt's journal news (news()): how far back, how many a project, how long each
NEWS_DAYS = 14
NEWS_ENTRIES = 2
NEWS_CHARS = 160
# Said with a read that named no part: else what the spec lacks is taken as not on the desk
SPEC_ONLY = ("This is only the spec. The journal, notes and tasks are separate parts: read them "
             "before saying something isn't there.")
# Words in a query that don't pick out an item ("tick off the servo task")
_QUERY_FILLER = frozenset({"the", "a", "an", "my", "to", "of", "for", "on", "in", "task",
                           "reminder", "item", "todo"})


def _err(text: str) -> str:
    return json.dumps({"error": text})


def _error(data: dict) -> dict:
    """A client error answer as the model gets it (its status kept: see is_outage)."""
    return {"error": str(data["error"]), **({"status": data["status"]} if "status" in data else {})}


def _add_detail(data: dict, text: str, summary: str) -> str:
    """A desk_add's line in the unfolded pill: "Fifi: buy tape · due Fri" (no project:
    just the text; a spec's lines joined with "; ")."""
    text = "; ".join(line.strip().removeprefix("- ") for line in re.split(r"\r?\n|\\n", text)
                     if line.strip())
    when = summary.split(" · ", 1)[1] if summary.startswith("Filed under") and " · " in summary else ""
    project = str(data.get("title") or "") if data.get("project") else ""
    return (f"{project}: " if project else "") + text + (f" · {when}" if when else "")


def _about_and_facts(sections: list) -> tuple:
    """The overview's description (the first spec line keyed like `ABOUT_KEYS`, else "")
    and the first `OVERVIEW_FACTS` other spec lines, as one unnamed section (or none)."""
    about, facts = "", []
    for section in sections:
        for line in section.get("lines") or []:
            if not isinstance(line, dict):
                continue
            if not about and str(line.get("key") or "").strip().lower() in ABOUT_KEYS:
                about = str(line.get("value") or "")
            elif len(facts) < OVERVIEW_FACTS:
                facts.append(line)
    return about, ([{"name": "", "lines": facts}] if facts else [])


def _without_about(sections: list) -> list:
    """The spec tab's sections without the description (`ABOUT_KEYS`): it shows on the
    overview only, though the spec file keeps it (Appy reads it there; Undo works). A
    section left with nothing goes too."""
    out = []
    for section in sections:
        lines = section.get("lines") or []
        kept = [l for l in lines if not (isinstance(l, dict) and
                                         str(l.get("key") or "").strip().lower() in ABOUT_KEYS)]
        if kept or not lines:
            out.append({**section, "lines": kept})
    return out


def _several(raws: list) -> str:
    """One result for entries filed one by one: the last one's, every summary, how many
    went in (the first error, if any did not)."""
    done = []
    for raw in raws:
        try:
            data = json.loads(raw)
        except ValueError:
            return raw
        if not isinstance(data, dict) or "error" in data:
            return json.dumps({**(data if isinstance(data, dict) else {}),
                               "filed_before_it": len(done)})
        done.append(data)
    return json.dumps({**done[-1], "entries": len(done),
                       "summary": "; ".join(str(d.get("summary") or "") for d in done)})


def _cut(entry: str) -> str:
    entry = " ".join(entry.split())
    return entry if len(entry) <= NEWS_CHARS else entry[:NEWS_CHARS - 1].rstrip() + "…"


def _agenda_line(item: dict) -> str:
    """"Buy filament (Fri) #t-1a2b": the id lets the model tick it off or change it."""
    label = f" ({item['label']})" if item.get("label") else ""
    return f"{item['text']}{label} #{item['id']}"


class DeskView:
    def __init__(self, client, ui, on_projects: Optional[Callable[[list], None]] = None):
        self.client = client
        self.ui = ui
        self.on_projects = on_projects or (lambda projects: None)
        self._lock = threading.RLock()
        self._open = False
        self._view = "agenda"  # "agenda" | "projects" | "project"
        self._filter: Optional[str] = None  # agenda's project filter
        self._slug: Optional[str] = None  # the project view's project
        self._part = "overview"
        self._payload: Optional[dict] = None  # what the card shows now
        self._projects: list = []
        self._jobs: queue.Queue = queue.Queue()
        self._thread = threading.Thread(target=self._loop, name="desk-view", daemon=True)

    # -- lifecycle -------------------------------------------------------------------

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._jobs.put(None)
        if self._thread.is_alive():
            self._thread.join(2)

    def is_open(self) -> bool:
        return self._open

    def projects(self) -> list:
        return list(self._projects)

    def news(self, today: date) -> dict[str, list[str]]:
        """Each project's newest journal entries of the last NEWS_DAYS, newest first, for the
        prompt ("22 Dec: Pump replaced."). Only projects changed since then are read; once the
        desk is unreachable no more are tried."""
        news = {}
        for project in self.projects():
            slug = project.get("slug")
            try:
                changed = date.fromisoformat(str(project.get("changed"))[:10])
            except ValueError:
                changed = today  # not known: its journal says
            if not slug or (today - changed).days > NEWS_DAYS:
                continue
            data = json.loads(self.client.read(slug, "journal"))
            if is_outage(data):
                break
            recent = [(day, entry) for day, entry in
                      greeting_seeds.journal_entries(str(data.get("text") or ""))
                      if (today - day).days <= NEWS_DAYS and not entry.lower().startswith("spec:")]
            # the desk lists a day's later entry first, and the sort keeps that order
            recent.sort(key=lambda found: found[0], reverse=True)
            if recent:
                news[slug] = [f"{day.day} {day:%b}: {_cut(entry)}"
                              for day, entry in recent[:NEWS_ENTRIES]]
        return news

    def refresh_projects(self) -> bool:
        """Reads the project list; False when the desk can't be reached."""
        projects = self.client.projects()
        if projects is not None:
            self._projects = projects
            self.on_projects(list(projects))
        return projects is not None

    # -- tool side: synchronous, returns a JSON string -------------------------------

    def add(self, **fields) -> str:
        return self._noticed(self._add(**fields))

    def _add(self, **fields) -> str:
        """File it, tidied (desk_tidy): a note or journal entry per item, a spec line only
        with its key."""
        kind, text = str(fields.get("kind") or ""), str(fields.get("text") or "")
        if (kind in ("note", "journal") and fields.get("project") not in (None, "", "general")
                and desk_tidy.is_about(desk_tidy.entries(text))):
            kind = fields["kind"] = "spec"  # the overview shows only a spec line
        if kind == "spec":
            if problem := desk_tidy.spec_problem(text):
                return _err(problem)
            fields["text"] = "\n".join(desk_tidy.tidy_spec_line(l) for l in desk_tidy.spec_lines(text))
        elif kind in ("task", "reminder"):
            fields["text"] = desk_tidy.tidy_task(text)
        elif kind in ("note", "journal"):
            parts = desk_tidy.entries(text) or [text]
            if len(parts) > 1:  # each its own change: the pills group them, Undo takes all
                raws = [self._add_one(**{**fields, "text": part}) for part in parts]
                return _several(raws)
            fields["text"] = parts[0]
        return self._add_one(**fields)

    def file_note(self, text: str, body: str, project: str | None, said: str = "") -> str:
        """One note with a multi-line body (a whiteboard's Markdown), filed by code: not split
        into entries the way the model's notes are. `project` None is General."""
        return self._noticed(self._add_one(kind="note", text=text, body=body, project=project,
                                           said=said))

    def _add_one(self, **fields) -> str:
        raw = self.client.add(**fields)
        try:
            data = json.loads(raw)
        except ValueError:
            return raw
        if isinstance(data, dict) and data.get("commit"):
            summary = str(data.get("summary") or "")
            self.ui.desk_committed(
                "add", summary, str(data["commit"]), what=str(data.get("kind") or ""),
                detail=_add_detail(data, str(fields.get("text") or ""), summary),
                new_project=str(data.get("title") or "") if data.get("created_project") else "")
            if data.get("created_project"):
                self.refresh_projects()
            self._refresh_open()
        return raw

    def run(self, action: str, **args) -> str:
        return self._noticed(self._run(action, {k: v for k, v in args.items() if v is not None}))

    def _noticed(self, raw: str) -> str:
        """A tool result; an outage (not bad input, which the model fixes) also shows a
        desk_error pill, since the model may not mention it."""
        try:
            data = json.loads(raw)
        except ValueError:
            return raw
        if is_outage(data):
            self.ui.desk_error(str(data["error"]))
        return raw

    def _run(self, action: str, args: dict) -> str:
        if action == "search":
            return self.client.search(args.get("query", ""), args.get("project"))
        if action == "read":
            return self._read(args.get("project", ""), args.get("part"))
        if action == "close":
            with self._lock:
                self._open, self._payload = False, None
                self.ui.desk_card_close()
            return json.dumps({"card": "closed"})
        if action == "agenda":
            return self._show("agenda", args.get("project"), None, None)
        if action == "projects":
            return self._show("projects", None, None, None)
        if action == "open":
            if not args.get("project"):
                return _err("open needs a project")
            return self._open_project(args["project"], args.get("part") or "overview")
        if action in PILL_KINDS:
            return self._item_action(action, args)
        if action == "rename":
            return self._rename(args)
        if action == "delete_project":
            return self._delete_project(args)
        if action == "remove_spec":
            return self._remove_spec(args)
        return _err(f"unknown desk action {action}")

    def _read(self, project: str, part: Optional[str]) -> str:
        """A part's text. No part, or the overview (only a card: its text is the spec's),
        reads the spec and says that's all it is."""
        if part and part != "overview":
            return self.client.read(project, part)
        raw = self.client.read(project, "spec")
        try:
            data = json.loads(raw)
        except ValueError:
            return raw
        if not isinstance(data, dict) or "error" in data:
            return raw
        return json.dumps({**data, "only": SPEC_ONLY})

    def _rename(self, args: dict) -> str:
        """rename: project + text (the new name). Its pill is a "change" one (Undo works)."""
        if not args.get("project") or not str(args.get("text") or "").strip():
            return _err("rename needs project (which one) and text (its new name)")
        result = self.client.rename(args["project"], str(args["text"]))
        if result is None:
            return _err(UNREACHABLE_TEXT)
        if "error" in result:
            return json.dumps(_error(result))
        if result.get("commit"):  # (a pill with no commit would Undo something else)
            summary = str(result.get("summary") or "")
            self.ui.desk_committed("change", summary, str(result["commit"]), what="project",
                                   detail=summary.removeprefix("Renamed "))
        self.refresh_projects()
        with self._lock:  # the open card follows it, a project's tab or its agenda
            was, now = result.get("was"), result.get("project")
            if self._slug == was:
                self._slug = now
            if self._filter == was:
                self._filter = now
        self._refresh_open(fresh=False)  # just refreshed
        return json.dumps({"renamed": result.get("was"), "to": result.get("project"),
                           "title": result.get("title")})

    def _delete_project(self, args: dict) -> str:
        """delete_project: project. Its pill's Undo brings the whole project back; an open
        card showing it falls back to the projects."""
        if not args.get("project"):
            return _err("delete_project needs project (which one)")
        result = self.client.delete_project(args["project"])
        if result is None:
            return _err(UNREACHABLE_TEXT)
        if "error" in result:
            return json.dumps(_error(result))
        title = str(result.get("title") or result.get("project") or "")
        if result.get("commit"):
            self.ui.desk_committed("delete", str(result.get("summary") or ""),
                                   str(result["commit"]), what="project", detail=title)
        self.refresh_projects()
        self._refresh_open(fresh=False)  # just refreshed
        return json.dumps({"deleted": result.get("project"), "title": title,
                           "open_items_with_it": result.get("open", 0),
                           "undo": "the pill's Undo brings it back"})

    def _remove_spec(self, args: dict) -> str:
        """remove_spec: project + text (the line's key, or a plain line's text)."""
        if not args.get("project") or not str(args.get("text") or "").strip():
            return _err("remove_spec needs project and text (the spec line's key)")
        result = self.client.remove_spec(args["project"], str(args["text"]))
        if result is None:
            return _err(UNREACHABLE_TEXT)
        if "error" in result:
            return json.dumps(_error(result))
        removed = [str(line) for line in result.get("removed") or []]
        if result.get("commit"):
            self.ui.desk_committed("delete", str(result.get("summary") or ""),
                                   str(result["commit"]), what="spec",
                                   detail="; ".join(removed))
        self._refresh_open()
        return json.dumps({"ok": True, "project": result.get("project"), "removed": removed})

    def _item_action(self, action: str, args: dict) -> str:
        id = str(args.get("id") or "").lstrip("#")  # as the agenda lines show it
        if (action == "change" and _SPEC_LINE.match(str(args.get("text") or ""))
                and not _ITEM_ID.match(id)):
            # live 11 Dec: "Version: jv4.3.4" sent as a change, four times (id "jv4.3.3", the
            # query "Version: jv4.3.3"...), each failing. Spec lines aren't items: unless the
            # query finds one, this is the spec update the model meant
            found = self._find(str(args["query"]), args.get("project")) \
                if args.get("query") and not id else {}
            if "id" not in found:
                return self._spec_change(args)
            id = found["id"]
        if not id:
            if not args.get("query"):
                return _err(f"{action} needs an id or query words")
            found = self._find(str(args["query"]), args.get("project"))
            if "error" in found:
                return json.dumps(found)
            id = found["id"]
        fields = {k: args[k] for k in ITEM_FIELDS if k in args} if action == "change" else {}
        result = self._item(id, action, fields)
        if "error" in result:
            return json.dumps(result)
        # the project: a ticked task corrects its note in memory (appy_memory/consolidator.py)
        named = {"project": result["project"]} if action in ("done", "undone") and result.get("project") else {}
        return json.dumps({"ok": True, **named, "summary": result["summary"]})

    def _spec_change(self, args: dict) -> str:
        """A `change` to a spec line: desk_add kind spec (the same key replaces the old line),
        in the named project or the one the card shows."""
        with self._lock:
            shown = self._slug if self._open and self._view == "project" else None
        project = args.get("project") or shown
        if not project:
            return _err("spec lines aren't items: use desk_add kind spec with the project and "
                        "'Key: value'")
        text = str(args["text"]).strip().removeprefix("- ").strip()
        return self._add(kind="spec", text=text, project=project)

    def open_project(self) -> Optional[str]:
        """The project the card shows, else None."""
        with self._lock:
            return self._slug if self._open and self._view == "project" else None

    def open_spec(self) -> Optional[tuple]:
        """(slug, keys) when the card shows a project's spec or overview, else None."""
        with self._lock:
            p = self._payload
            if not (self._open and self._view == "project" and p
                    and p.get("part") in ("spec", "overview")):
                return None
            keys = [str(line["key"]) for s in p.get("sections") or []
                    for line in s.get("lines") or [] if isinstance(line, dict) and line.get("key")]
            if p.get("about"):
                keys.insert(0, "About")
            return p.get("slug"), keys

    def _find(self, query: str, project: Optional[str]) -> dict:
        """{"id": ...} for the one open item whose text has every word of `query` (each
        word as a case-blind substring, as desk search matches), or {"error": ...}: none
        matched, or several did (listed with their ids, so the model can pick one)."""
        data = self.client.agenda()
        if data is None:
            return {"error": UNREACHABLE_TEXT}
        if "error" in data:
            return _error(data)
        words = [w for w in re.findall(r"[a-z0-9]+", query.lower()) if w not in _QUERY_FILLER]
        hits = [i for i in data.get("items") or []
                if words and all(w in f"{i.get('text', '')} {i.get('project') or ''}".lower()
                                 for w in words)]
        if len(hits) > 1 and project:
            hits = [i for i in hits if i.get("project") == project] or hits
        if not hits:
            return {"error": f"no open item matches '{query}'"}
        if len(hits) > 1:
            return {"error": f"several open items match '{query}': call again with one id",
                    "matches": [f"{i['id']}: {i['text']}" for i in hits[:MATCHES_LISTED]]}
        return {"id": hits[0]["id"]}

    def _item(self, id: str, action: str, fields: dict) -> dict:
        """One item action: its pill on success. {"error": ...} on failure."""
        result = self.client.item(id, action, **fields)
        if result is None:
            return {"error": UNREACHABLE_TEXT}
        if "error" in result:
            return _error(result)
        summary = str(result.get("summary") or "")
        project = (result.get("item") or {}).get("project")
        if result.get("commit"):  # (a pill with no commit would Undo something else)
            item = result.get("item") or {}
            self.ui.desk_committed(action, summary, str(result["commit"]),
                                   what=str(item.get("kind") or ""),
                                   detail=str(item.get("text") or ""))
        if fields.get("move_to"):  # may have made a project
            self.refresh_projects()
        self._refresh_open()
        return {"summary": summary, "project": project}

    # -- UI side: queued -------------------------------------------------------------

    def clicked_done(self, id: str) -> None:
        self._jobs.put(("item", id, "done"))

    def clicked_undone(self, id: str) -> None:
        self._jobs.put(("item", id, "undone"))

    def clicked_open(self, slug: str, part: str = "overview") -> None:
        self._jobs.put(("open", slug, part or "overview"))

    def clicked_projects(self) -> None:
        """The project view's back button: the projects list."""
        self._jobs.put(("projects",))

    def undo(self, commits: Optional[list] = None) -> None:
        """Undo the newest desk change, or exactly `commits` (newest first), stopping at
        the first one that can't be undone."""
        self._jobs.put(("undo", list(commits) if commits else None))

    def _loop(self) -> None:
        while True:
            job = self._jobs.get()
            if job is None:
                return
            self._guarded(job)

    def _drain(self) -> None:
        """Run queued jobs on this thread (tests, without the worker)."""
        while True:
            try:
                job = self._jobs.get_nowait()
            except queue.Empty:
                return
            if job is not None:
                self._guarded(job)

    def _guarded(self, job: tuple) -> None:
        try:
            self._run_job(job)
        except Exception as exc:  # never let the desk thread die
            print(f"[desk] {job[0]} failed: {type(exc).__name__}: {exc}")

    def _run_job(self, job: tuple) -> None:
        kind = job[0]
        if kind == "item":
            result = self._item(job[1], job[2], {})
            if "error" in result:
                self.ui.desk_error(result["error"])
                self._resend()  # so buttons the click disabled come back
        elif kind == "open":  # a click: nobody reads the result, so no projects refresh
            result = json.loads(self._open_project(job[1], job[2], fresh=False))
            if "error" in result:
                self.ui.desk_error(result["error"])
                self._resend()
        elif kind == "projects":
            result = json.loads(self._show("projects", None, None, None))
            if "error" in result:
                self.ui.desk_error(result["error"])
                self._resend()
        elif kind == "undo":
            for expect in job[1] or [None]:
                if not self._undo_one(expect):
                    break
            self.refresh_projects()  # an undone add may have made a project
            self._refresh_open()

    def _undo_one(self, expect: Optional[str]) -> bool:
        result = self.client.undo(expect)
        if result is None:
            self.ui.desk_error(f"Couldn't undo: {UNREACHABLE_TEXT}")
            return False
        if result.get("undone"):
            what = str(result["undone"]).removeprefix("desk: ")
            self.ui.desk_committed("undo", f"Undid: {what}", str(result.get("commit") or ""))
            return True
        if result.get("error"):
            self.ui.desk_error(f"Couldn't undo: {result['error']}")
            return False
        return expect is None  # nothing left to undo

    # -- the card ----------------------------------------------------------------------

    def _open_project(self, project: str, part: str, fresh: bool = True) -> str:
        """Open a project on `part`. General isn't a project (no spec, journal or overview):
        its tasks show as its own to-do list, which also tells the model what's on it (live
        11 Dec: opened as a project, it reported "open_items": 0 and Appy called it empty).
        Its notes still open as a project's tab."""
        if str(project).strip().lower() == "general" and part != "notes":
            return self._show("agenda", "general", None, None, fresh=fresh)
        return self._show("project", None, project, part, fresh=fresh)

    def _show(self, view: str, project: Optional[str], slug: Optional[str],
              part: Optional[str], fresh: bool = True) -> str:
        """Fetch a view, send it as the card, and describe it for the model. `fresh`:
        re-read the projects so the result's open_items / changed are current (a tab
        click skips it: that's a git log on the Mac, and only the model reads them)."""
        with self._lock:
            built = self._build(view, project, slug, part or self._part, fresh)
            if "error" in built:
                return json.dumps(built)
            payload, result = built["payload"], built["result"]
            self._view, self._filter, self._slug = view, project, slug
            if view == "project":
                self._part = part or "overview"
            self._open, self._payload = True, payload
            self.ui.desk_card(payload)
            return json.dumps({**result, "card": "open"})

    def _build(self, view: str, project: Optional[str], slug: Optional[str],
               part: str, fresh: bool = True) -> dict:
        if view == "projects":
            projects = self.client.projects()
            if projects is None:
                return {"error": UNREACHABLE_TEXT}
            self._projects = projects
            self.on_projects(list(projects))
            return {"payload": {"view": "projects", "projects": projects},
                    "result": {"shown": "projects", "projects": [p["slug"] for p in projects]}}
        if view == "agenda":
            data = self.client.agenda(project)
            if data is None:
                return {"error": UNREACHABLE_TEXT}
            if "error" in data:
                return _error(data)
            items = list(data.get("items") or [])
            total = int(data.get("total", len(items)))
            title = "TO DO" if not project else self._title(project)
            shown = items[:AGENDA_SHOWN]
            mixed = len({i.get("project") for i in items}) > 1
            card_items = [{"id": i["id"], "text": i["text"], "kind": i.get("kind", "task"),
                           "label": i.get("label", ""),
                           "prio": i.get("prio", "normal"), "overdue": bool(i.get("overdue")),
                           "project": self._title(i["project"]) if mixed and i.get("project")
                           else None} for i in shown]
            payload = {"view": "agenda", "title": title, "items": card_items,
                       "more": max(0, total - len(shown))}
            result = {"shown": "agenda", "items": [_agenda_line(i) for i in items[:AGENDA_LISTED]],
                      "total": total}
            return {"payload": payload, "result": result}
        data = self._overview(slug) if part == "overview" else self.client.view(slug, part)
        if data is None:
            return {"error": UNREACHABLE_TEXT}
        if "error" in data:
            return _error(data)
        if part == "spec" and "sections" in data:
            data = {**data, "sections": _without_about(data["sections"])}
        found = data.get("slug", slug)
        if fresh:
            self.refresh_projects()  # open_items / changed must be current
        info = next((p for p in self._projects if p["slug"] == found), {})
        if "items" in data:  # the tasks tab (and the overview): only what the card draws
            data = {**data, "items": [{k: i[k] for k in CARD_ITEM_FIELDS if k in i}
                                      for i in data["items"]]}
        if part == "overview":
            data = {**data, "changed": info.get("changed", "")}
        tasks = data.get("items") if part == "tasks" else None
        payload = {**data, "view": "project", "slug": data.get("slug", slug),
                   "title": data.get("title") or slug, "part": data.get("part", part)}
        result = {"shown": payload["slug"], "part": payload["part"],
                  "open_items": info.get("open", 0), "changed": info.get("changed", "")}
        if tasks is not None:  # what the card shows: the count, and the items by name
            result.update(open_items=len(tasks) + int(data.get("more") or 0),
                          items=[_agenda_line(i) for i in tasks[:AGENDA_LISTED]])
        return {"payload": payload, "result": result}

    def _overview(self, slug: str) -> Optional[dict]:
        """The overview tab, made here from the spec, tasks and journal views (so the Mac
        needs nothing new). Only the spec has to answer; without the others it just shows
        less."""
        spec = self.client.view(slug, "spec")
        if spec is None or "error" in spec:
            return spec
        found = spec.get("slug", slug)
        about, facts = _about_and_facts(spec.get("sections") or [])
        tasks = self.client.agenda(found)
        items = list(tasks.get("items") or []) if tasks and "error" not in tasks else []
        journal = self.client.view(found, "journal")
        days = list(journal.get("days") or []) if journal and "error" not in journal else []
        return {"slug": found, "title": spec.get("title") or found, "part": "overview",
                "about": about, "sections": facts,
                "items": [{**i, "project": None} for i in items[:OVERVIEW_NEXT]],
                "more": max(0, len(items) - OVERVIEW_NEXT), "open": len(items),
                "days": [{"date": d.get("date", ""),
                          "entries": list(d.get("entries") or [])[-OVERVIEW_LATEST:]}
                         for d in days[:1]]}

    def _title(self, slug: str) -> str:
        if slug == "general":
            return "General"
        for _ in range(2):
            for p in self._projects:
                if p["slug"] == slug:
                    return p.get("title") or slug
            if _ == 0:
                self.refresh_projects()
        return slug

    def _refresh_open(self, fresh: bool = True) -> None:
        """Re-fetch and re-send the open card; keep what's shown if the Mac can't answer.
        A project that's gone (an undone rename or add) shows the projects instead."""
        with self._lock:
            if not self._open:
                return
            built = self._build(self._view, self._filter, self._slug, self._part, fresh)
            if built.get("status") == 404 and (self._slug or self._filter):
                self._view, self._slug, self._filter = "projects", None, None
                built = self._build("projects", None, None, self._part, fresh)
            if "error" not in built:
                self._payload = built["payload"]
            self._resend()

    def _resend(self) -> None:
        with self._lock:
            if self._open and self._payload:
                self.ui.desk_card(self._payload)
