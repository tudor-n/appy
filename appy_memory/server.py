"""The memory service on the Mac mini: HTTP in front of the vault.

Run with `python -m appy_memory.server`, with these settings in the environment or
in ./.env: MEMORY_TOKEN (required), MEMORY_DIR (default ~/appy-data), DESK_DIR (default ~/appy-desk),
MEMORY_HOST (default 0.0.0.0) and MEMORY_PORT (default 8765). For the consolidator:
BASE_URL and MODEL (LM Studio), optional API_KEY, CONSOLIDATOR_EFFORT (low),
CONSOLIDATOR_WINDOW_TOKENS (2500), CONSOLIDATOR_IDLE_SECONDS (120) and
CONSOLIDATOR_DUMP=1 to write every prompt and output to MEMORY_DIR/dumps/. APPY_THREADS=0 turns
off the loose-end pass (appy_memory/threads.py), which otherwise runs beside the consolidator.

Every endpoint needs `Authorization: Bearer <MEMORY_TOKEN>`. All vault calls go through
one lock, so there's only ever one writer.
"""
from __future__ import annotations

import hmac
import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import uvicorn
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictBool
from starlette.concurrency import run_in_threadpool

from .desk import Desk
from .consolidator import Consolidator, Worker
from .llm import LLM
from .threads import Threads, parse_releases, parse_version
from .vault import NoteFormatError, Vault, VaultError, check_note
from .warm import MAX_BYTES, LMStudio, Warmer

RELEASES_MAX = 200_000  # characters of release notes a request may bring, all of them kept


class RememberBody(BaseModel):
    text: str
    slug: Optional[str] = None
    session: str = ""


class SettingsBody(BaseModel):
    auto_approve: StrictBool


class DecisionBody(BaseModel):
    decision: str
    text: Optional[str] = None
    # Edit only: the note as the card showed it when editing started
    before: Optional[str] = None


class UndoBody(BaseModel):
    # The commit the overlay means to undo; refused if something newer came since
    expect: Optional[str] = None


class ForgetBody(BaseModel):
    slug: str
    text: str
    session: str = ""


class DeskAddBody(BaseModel):
    kind: str
    text: str
    project: Optional[str] = None
    due: Optional[str] = None
    remind: Optional[str] = None
    prio: Optional[str] = None
    section: Optional[str] = None
    said: str = ""
    session: str = ""
    body: Optional[str] = None  # a note's extra lines (a whiteboard's Markdown)


class DeskItemBody(BaseModel):
    action: str
    due: Optional[str] = None
    remind: Optional[str] = None
    prio: Optional[str] = None
    text: Optional[str] = None
    move_to: Optional[str] = None
    session: str = ""


class DeskRenameBody(BaseModel):
    project: str
    to: str
    session: str = ""


class DeskProjectBody(BaseModel):
    project: str
    session: str = ""


class DeskRemoveSpecBody(BaseModel):
    project: str
    line: str
    session: str = ""


class ThreadBody(BaseModel):
    action: str  # asked | dismiss


class ReleasesBody(BaseModel):
    version: Any = ""  # a wrong type is a 400 here, like a bad version
    text: Any = ""  # WHATS_NEW.md


class WarmBody(BaseModel):
    """What's the same at every launch (warm.py). Nothing else is taken: his memory isn't kept here."""
    model_config = ConfigDict(extra="forbid")

    model: str
    system: str
    tools: List[Dict[str, Any]]


class DeskUndoBody(BaseModel):
    expect: Optional[str] = None
    session: str = ""


def _say(line: str) -> None:
    print(f"[memory] {line}", flush=True)  # launchd captures stdout into service.log


def _short(text: str, n: int = 60) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"


def create_app(vault: Vault, token: str, worker=None, desk: Optional[Desk] = None,
               threads: Optional[Threads] = None, warmer: Optional[Warmer] = None) -> FastAPI:
    """`worker` (a consolidator Worker, also settable later as app.state.worker) is kicked
    whenever a new session log arrives. `threads`: the loose-end pass (4.4 PR 4), also
    settable later as app.state.threads. `warmer` (warm.py), the same."""
    # no /docs, /redoc or /openapi.json: they would be served without the token
    app = FastAPI(title="Appy memory", docs_url=None, redoc_url=None, openapi_url=None)
    lock = threading.Lock()
    app.state.vault = vault
    app.state.lock = lock  # the consolidator takes it for its vault reads and writes
    app.state.worker = worker
    app.state.desk = desk
    app.state.threads = threads
    app.state.warmer = warmer
    desk_lock = threading.Lock()  # the desk is its own git repo: its own single writer
    app.state.last_activity = 0.0  # time.time() of the laptop's last turn start
    expected = f"Bearer {token}".encode()

    def locked(fn, *args):
        with lock:
            return fn(*args)

    def on_desk(fn, *args, **kwargs):
        if desk is None:
            raise VaultError(404, "the desk isn't set up")
        with desk_lock:
            return fn(*args, **kwargs)

    def auth(request: Request) -> None:
        given = request.headers.get("authorization", "").encode()
        if not hmac.compare_digest(given, expected):
            raise VaultError(401, "missing or wrong memory token")

    @app.exception_handler(VaultError)
    async def vault_error(request: Request, exc: VaultError):
        if exc.status != 401:
            _say(f"{request.method} {request.url.path} -> {exc.status}: {exc.message}")
        return JSONResponse({"error": exc.message, **exc.extra}, status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def bad_request(request: Request, exc: RequestValidationError):
        return JSONResponse({"error": f"bad request: {exc.errors()}"}, status_code=422)

    guarded = [Depends(auth)]

    @app.get("/context", dependencies=guarded)
    def context():
        return locked(vault.context)

    @app.get("/note/{slug}", dependencies=guarded)
    def note(slug: str):
        return {"slug": slug, "text": locked(vault.read, slug)}

    @app.post("/remember", dependencies=guarded)
    def remember(body: RememberBody):
        result = locked(vault.remember, body.text, body.slug, body.session)
        _say(f'remember {result["slug"]} "{_short(result["line"][2:])}" -> '
             f'{result["commit"] or "already there"} (session {body.session})')
        return result

    @app.post("/forget", dependencies=guarded)
    def forget(body: ForgetBody):
        result = locked(vault.forget, body.slug, body.text, body.session)
        _say(f'forget {result["slug"]} "{_short(result["line"][2:])}" -> {result["commit"]} '
             f"(session {body.session})")
        return result

    @app.post("/undo", dependencies=guarded)
    def undo(body: Optional[UndoBody] = None):
        result = locked(vault.undo, body.expect if body else None)
        _say(f'undo -> {result["commit"]}: {result["undone"]}' if result["undone"]
             else "undo -> nothing to undo")
        return result

    @app.post("/logs/{session_id}", dependencies=guarded)
    async def upload_log(session_id: str, request: Request):
        data = await request.body()
        stored = await run_in_threadpool(locked, vault.store_log, session_id, data)
        _say(f"log {session_id}: {len(data)} bytes, {'new' if stored else 'same'}")
        if stored and app.state.worker is not None:
            app.state.worker.kick()
        return {"stored": stored}

    @app.post("/activity", dependencies=guarded)
    def activity():
        app.state.last_activity = time.time()  # the consolidator yields to live chat
        if app.state.warmer:
            app.state.warmer.cancel()
        return {"ok": True}

    @app.post("/warm", dependencies=guarded)
    def warm(body: WarmBody):
        found = app.state.warmer
        if found is None:
            raise VaultError(404, "no warm-up on this service")
        kept = {"model": body.model, "system": body.system, "tools": body.tools}
        if len(json.dumps(kept, ensure_ascii=False).encode("utf-8")) > MAX_BYTES:
            raise VaultError(413, "the prompt is too long")
        new = found.keep(kept)
        if new:
            _say(f"warm: a new prompt ({len(body.system)} characters, {len(body.tools)} tools)")
        return {"kept": new}

    @app.get("/proposals", dependencies=guarded)
    def proposals():
        items = locked(vault.proposals)
        if app.state.worker is not None:
            for item in items:
                if item["stale"]:  # e.g. a remember on its note since: redo it
                    app.state.worker.refresh(item["slug"])
        return {"items": items}

    @app.post("/proposals/{slug}", dependencies=guarded)
    def decide(slug: str, body: DecisionBody):
        """Tudor's Accept / Deny / Edit from the overlay. Only this code writes the note."""
        if body.decision not in ("accept", "deny", "edit"):
            raise VaultError(422, f"unknown decision {body.decision!r}")
        with lock:
            item = vault.proposal(slug)
            if item is None:
                raise VaultError(404, f"there's no pending update for '{slug}'")
            sessions = f"sessions={','.join(item.get('sessions', []))}"
            summary = item.get("summary", "")
            if body.decision == "deny":
                vault.delete_proposal(slug)
                _say(f"proposal {slug}: denied")
                return {"status": "denied"}
            if body.decision == "edit":
                if body.before is not None and body.before != (vault.note_text(slug) or ""):
                    raise VaultError(409, f"'{slug}' changed while you were editing; "
                                          "your text wasn't saved")
                try:
                    # The edit starts from the proposal, which may predate facts
                    # remembered (or forgotten) since: carry the edit over to the note now
                    text = check_note(slug, body.text or "", vault.note_text(slug))
                    text = check_note(slug, vault.onto_current(slug, item.get("base_hash", ""),
                                                               text), vault.note_text(slug))
                except NoteFormatError as exc:
                    raise VaultError(400, f"edit not saved: {exc.reason}")
                sha = vault.apply_note(slug, text, f"memory: {summary[:60]} [edited]", sessions)
                _say(f"proposal {slug}: edited -> {sha}")
                # the note as saved, which may keep facts the edited text didn't have
                return {"status": "edited", "commit": sha, "summary": summary, "text": text}
            return accept(slug, item, "approved")

    def accept(slug: str, item: dict, tag: str) -> dict:
        """Commit a proposal built on the note as it is now; otherwise mark it stale and
        have the consolidator redo it. The caller holds the lock."""
        summary = item.get("summary", "")
        sessions = f"sessions={','.join(item.get('sessions', []))}"
        if vault.note_hash(slug) != item.get("base_hash"):
            # The note changed since this was written: redo it against the new note
            if app.state.worker is None:
                raise VaultError(409, f"'{slug}' changed since this update was written, "
                                      "and the consolidator is off: deny or edit it")
            vault.mark_stale(slug)
            app.state.worker.refresh(slug)
            _say(f"proposal {slug}: stale, redoing it")
            return {"status": "stale"}
        sha = vault.apply_note(slug, item["new_text"], f"memory: {summary[:60]} [{tag}]",
                               sessions)
        _say(f"proposal {slug}: {tag} -> {sha}")
        return {"status": "accepted", "commit": sha, "summary": summary}

    @app.get("/settings", dependencies=guarded)
    def get_settings():
        return locked(vault.settings)

    @app.put("/settings", dependencies=guarded)
    def put_settings(body: SettingsBody):
        """Auto-approve on/off. Turning it on also approves what's waiting (proposals whose
        note moved on are redone first, then committed by the consolidator)."""
        accepted, stale = [], []
        with lock:
            settings = vault.set_settings(body.auto_approve)
            _say(f"auto-approve {'on' if body.auto_approve else 'off'}")
            if body.auto_approve:
                for item in vault.proposals():
                    if item.get("stale"):
                        stale.append(item["slug"])
                        if app.state.worker is not None:
                            vault.mark_stale(item["slug"])
                            app.state.worker.refresh(item["slug"])
                        continue
                    try:
                        status = accept(item["slug"], item, "auto")["status"]
                    except VaultError as exc:  # consolidator off and the note moved on
                        _say(f"proposal {item['slug']}: left waiting ({exc.message})")
                        continue
                    (accepted if status == "accepted" else stale).append(item["slug"])
        return {**settings, "accepted": accepted, "stale": stale}

    @app.get("/changes", dependencies=guarded)
    def changes(after: str = ""):
        return locked(vault.changes, after)

    @app.post("/desk/add", dependencies=guarded)
    def desk_add(body: DeskAddBody):
        result = on_desk(desk.add if desk else None, body.kind, body.text, body.project,
                         body.due, body.remind, body.prio, body.section, body.said, body.session,
                         body=body.body)
        _say(f'desk add {result["project"] or "general"} {result["kind"]} '
             f'"{_short(body.text)}" -> {result["commit"]}')
        return result

    @app.get("/desk/agenda", dependencies=guarded)
    def desk_agenda(project: Optional[str] = None):
        return on_desk(desk.agenda if desk else None, project)

    @app.get("/desk/projects", dependencies=guarded)
    def desk_projects():
        return {"projects": on_desk(desk.projects if desk else None)}

    @app.get("/desk/search", dependencies=guarded)
    def desk_search(q: str, project: Optional[str] = None):
        return on_desk(desk.search if desk else None, q, project)

    @app.get("/desk/read", dependencies=guarded)
    def desk_read(project: str, part: str):
        return on_desk(desk.read if desk else None, project, part)

    @app.get("/desk/view", dependencies=guarded)
    def desk_view(project: str, part: str = "spec"):
        return on_desk(desk.view if desk else None, project, part)

    @app.post("/desk/rename", dependencies=guarded)
    def desk_rename(body: DeskRenameBody):
        result = on_desk(desk.rename if desk else None, body.project, body.to, session=body.session)
        _say(f'desk rename {result["was"]} -> {result["project"]} -> {result["commit"]}')
        return result

    @app.post("/desk/delete_project", dependencies=guarded)
    def desk_delete_project(body: DeskProjectBody):
        result = on_desk(desk.delete_project if desk else None, body.project, session=body.session)
        _say(f'desk delete project {result["project"]} -> {result["commit"]}')
        return result

    @app.post("/desk/remove_spec", dependencies=guarded)
    def desk_remove_spec(body: DeskRemoveSpecBody):
        result = on_desk(desk.remove_spec if desk else None, body.project, body.line,
                         session=body.session)
        _say(f'desk remove spec {result["project"]} "{_short(result["removed"][0])}" '
             f'-> {result["commit"]}')
        return result

    @app.post("/desk/item/{item_id}", dependencies=guarded)
    def desk_item(item_id: str, body: DeskItemBody):
        fields = {k: v for k, v in (("due", body.due), ("remind", body.remind),
                                    ("prio", body.prio), ("text", body.text),
                                    ("move_to", body.move_to)) if v is not None}
        result = on_desk(desk.item if desk else None, item_id, body.action,
                         session=body.session, **fields)
        _say(f"desk {body.action} {item_id} -> {result['commit']}")
        return result

    @app.get("/desk/threads", dependencies=guarded)
    def desk_threads():
        found = app.state.threads
        return {"threads": found.threads() if found else [],
                "settled": found.settled() if found else []}

    @app.post("/desk/releases", dependencies=guarded)
    def desk_releases(body: ReleasesBody):
        """Appy's release notes, for the pass to know what was built. Not stored: it has them,
        or newer ones (`version`: what it holds now)."""
        found = app.state.threads
        if found is None:
            raise VaultError(404, "no loose-end pass on this service")
        if not isinstance(body.version, str) or not isinstance(body.text, str):
            raise VaultError(400, "version and text must be text")
        if len(body.text) > RELEASES_MAX:
            raise VaultError(413, "the release notes are too long")
        if parse_version(body.version) is None:
            raise VaultError(400, "version must be like jv1.2.3")
        if not parse_releases(body.text, body.version):
            raise VaultError(400, "no release notes in the text")
        stored = found.set_releases(body.version, body.text)
        held = found.releases_version()
        _say(f"desk releases {body.version.strip()}: {'new' if stored else f'not newer than {held}'}")
        return {"stored": stored, "version": held}

    @app.post("/desk/threads/{thread_id}", dependencies=guarded)
    def desk_thread(thread_id: str, body: ThreadBody):
        found = app.state.threads
        if found is None:
            raise VaultError(404, "no loose-end pass on this service")
        result = found.mark(thread_id, body.action)
        _say(f"desk thread {body.action} {thread_id}")
        return result

    @app.post("/desk/undo", dependencies=guarded)
    def desk_undo(body: Optional[DeskUndoBody] = None):
        result = on_desk(desk.undo if desk else None, body.expect if body else None,
                         body.session if body else "")
        _say(f'desk undo -> {result["commit"]}: {result["undone"]}' if result["undone"]
             else "desk undo -> nothing to undo")
        return result

    return app


def main() -> None:
    load_dotenv()
    token = os.getenv("MEMORY_TOKEN", "").strip()
    if not token:
        raise SystemExit("MEMORY_TOKEN is not set (put it in .env next to the service)")
    root = Path(os.getenv("MEMORY_DIR") or "~/appy-data").expanduser()
    vault = Vault(root).open()
    host = os.getenv("MEMORY_HOST") or "0.0.0.0"
    port = int(os.getenv("MEMORY_PORT") or "8765")
    desk_root = Path(os.getenv("DESK_DIR") or "~/appy-desk").expanduser()
    desk = Desk(desk_root).open()
    app = create_app(vault, token, desk=desk)
    _say(f"vault {root}, listening on {host}:{port}")
    _say(f"desk {desk_root}")
    base_url = os.getenv("BASE_URL", "").strip()
    if base_url:
        model = os.getenv("MODEL") or "google/gemma-4-26b-a4b"
        llm = LLM(base_url, model, api_key=os.getenv("API_KEY", "").strip(),
                  effort=os.getenv("CONSOLIDATOR_EFFORT") or "none")
        dumps = root / "dumps" if os.getenv("CONSOLIDATOR_DUMP") else None
        consolidator = Consolidator(
            vault, llm, app.state.lock,
            window_tokens=int(os.getenv("CONSOLIDATOR_WINDOW_TOKENS") or "2500"),
            idle_seconds=float(os.getenv("CONSOLIDATOR_IDLE_SECONDS") or "120"),
            last_activity=lambda: app.state.last_activity, dump_dir=dumps)
        idle = float(os.getenv("CONSOLIDATOR_IDLE_SECONDS") or "120")
        warmer = None
        if os.getenv("APPY_WARM", "1") != "0":  # his prompt stays in the model's cache
            lm = LMStudio(base_url, model, api_key=os.getenv("API_KEY", "").strip())
            warmer = app.state.warmer = Warmer(root / "warm.json", lm.send, lm.loaded, idle_seconds=idle,
                                               last_activity=lambda: app.state.last_activity)
            warmer.start()
            print("[warm] on: Appy's prompt is kept in the model's cache", flush=True)
        app.state.worker = Worker(consolidator, on_done=warmer.ask if warmer else None)
        app.state.worker.start()
        app.state.worker.kick()  # sessions uploaded while the service was down
        if os.getenv("APPY_THREADS", "1") != "0":  # loose ends (4.4 PR 4)
            app.state.threads = Threads(
                desk, llm, root / "threads.json",
                idle_seconds=float(os.getenv("CONSOLIDATOR_IDLE_SECONDS") or "120"),
                last_activity=lambda: app.state.last_activity,
                on_done=warmer.ask if warmer else None)
            app.state.threads.start()
            print("[threads] on: a loose-end pass when the desk changes or every 3 h",
                  flush=True)
        print(f"[consolidator] on: {model} at {base_url}, effort {llm.effort}"
              f"{f', dumps in {dumps}' if dumps else ''}", flush=True)
    else:
        print("[consolidator] off (BASE_URL not set)", flush=True)
    uvicorn.run(app, host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
