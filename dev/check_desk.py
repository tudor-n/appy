"""Live check: does the model pick the right desk tool for 20 phrasings?

Sends each phrasing with the real system prompt (prompt.txt + docs/desk-prompt.md + memory block + projects block),
the full tool set main.py sends with memory on, and a fixed turn stamp to the LLM in .env
(BASE_URL / MODEL). No forced call. Scores the first tool call; the tools are never executed.
Two scores per run: (a) the model alone, (b) the production path (tools.forced_call forcing
a tool, and agent.py making a call written out as text, or retrying it).
No project spec is attached, so case 13 (a spec question) needs a desk read/search call.
Cases 2, 3, 14, 15, 17 and 21 (spec lines, done, move, push a reminder) are also run through a
real desk (appy_memory.desk.Desk in a temp dir, served in-process by create_app, through
DeskClient and DeskView), seeded with matching items: they pass only if that call succeeds.
Nothing is written to the Mac.

    .venv/bin/python dev/check_desk.py [runs, default 1]

PROMPT_FILE may be an absolute path (.env of a worktree is usually missing).
"""
import contextlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv
from openai import OpenAI

import tools
from appy_memory.desk import Desk
from appy_memory.server import create_app
from appy_memory.vault import Vault
from desk_client import DeskClient, projects_block
from desk_view import DeskView
from memory_client import system_prompt

STAMP = "[10:32 AM · Thu 3 Dec 2026 · BANTER]"
SAMPLE = {
    "core": "- Tudor lives in Sibiu.",
    "index": ("appy | Appy | Tudor's voice assistant project | 2026-11-26\n"
              "lab-printer | Lab printer | Prusa MK4 setup | 2026-11-20"),
}
FIXED_PROJECTS = [{"slug": s, "title": s.title()} for s in ("dummy", "appy", "fifi", "workbench")]
OPEN_CARD = [{"role": "user", "content": f"{STAMP} show me Dummy's journal"},
             {"role": "assistant", "content": None, "tool_calls": [{
                 "id": "c1", "type": "function", "function": {
                     "name": "desk",
                     "arguments": '{"action":"open","project":"dummy","part":"journal"}'}}]},
             {"role": "tool", "tool_call_id": "c1",
              "content": '{"card": "open", "project": "dummy", "part": "journal"}'},
             {"role": "assistant", "content": "[neutral] Here's Dummy's journal."}]

# Tudor's own, 20 Dec: the project was just made with a note, then he asked for a description
NEW_PROJECT = [{"role": "user", "content": f"{STAMP} create a new project called smart board"},
               {"role": "assistant", "content": None, "tool_calls": [{
                   "id": "c2", "type": "function", "function": {
                       "name": "desk_add",
                       "arguments": '{"kind":"note","project":"smart-board","text":"About: A '
                                    'project for the big screen hub and smart board setup."}'}}]},
               {"role": "tool", "tool_call_id": "c2",
                "content": '{"kind": "note", "project": "smart-board", "title": "Smart board", '
                           '"created_project": true, "summary": "Noted in Smart board"}'},
               {"role": "assistant", "content": "[neutral] Smart board project is created."}]


def add(kind, project=None, lines=0, **want):
    """A desk_add of `kind`; a spec's text must be `Key: value` lines (at least `lines`)."""
    def check(name, a):
        facts = [l for l in str(a.get("text", "")).splitlines() if l.strip()]
        keyed = kind != "spec" or (len(facts) >= max(lines, 1)
                                   and all(":" in f.strip("- ")[1:] for f in facts))
        return (name == "desk_add" and a.get("kind") == kind and keyed
                and (a.get("project") or "general") == (project or "general")
                and all(str(a.get(k, "")).startswith(v) for k, v in want.items()))
    return check


def desk(action, **want):
    def check(name, a):
        return (name == "desk" and a.get("action") == action
                and all(str(a.get(k, "")).startswith(v) for k, v in want.items()))
    return check


def about(project):
    """A desk_add of the project's description: a spec line keyed like desk_tidy.ABOUT_KEYS
    (only that shows on the overview)."""
    from desk_tidy import ABOUT_KEYS

    def check(name, a):
        key = str(a.get("text", "")).strip("- ").partition(":")[0].strip().lower()
        return add("spec", project)(name, a) and key in ABOUT_KEYS
    return check


def either(*checks):
    return lambda n, a: any(c(n, a) for c in checks)


# (text, check, prior messages)
CASES = [
    ("remind me friday at 10 to call the dentist", add("reminder", remind="2026-12-04 10:00"), []),
    ("Dummy's wrist servo is an MG996R now", add("spec", "dummy"), []),
    ("Appy is on 4.2", add("spec", "appy"), []),
    ("note for Fifi: try the bigger wheels", add("note", "fifi"), []),
    ("I need to finish the networks homework by Monday, it's urgent",
     add("task", due="2026-12-07", prio="high"), []),
    ("what do I need to look into?", desk("agenda"), []),
    ("bring up the projects", desk("projects"), []),
    ("show me Dummy's journal", desk("open", project="dummy", part="journal"), []),
    ("close it", desk("close"), OPEN_CARD),
    ("we got the gripper working today, write that in dummy's journal", add("journal", "dummy"), []),
    ("remind me tomorrow to order filament", add("reminder", remind="2026-12-04"), []),
    ("add a task to reprint the wrist sleeve for dummy, no rush",
     add("task", "dummy", prio="low"), []),
    ("what's the controller on Dummy?",
     either(desk("read", project="dummy"), desk("search", project="dummy")), []),
    ("mark the servo order as done", desk("done"), []),
    ("move the filament task to fifi", desk("change", move_to="fifi"), []),
    ("the workbench clamp is printed in PETG", add("spec", "workbench"), []),
    ("push the dentist to next tuesday", desk("change", remind="2026-12-08"), []),
    ("anything due this week?", desk("agenda"), []),
    ("new project: lumen, a smart desk lamp", either(add("note", "lumen"), about("lumen")), []),
    ("show my fifi tasks",
     either(desk("agenda", project="fifi"), desk("open", project="fifi", part="tasks")), []),
    # Tudor's own, 4 Dec: it went in as one sentence under a made-up "Hardware Specs"
    ("add to dummy's spec that it has 5 mg996r 180 degree servos in the base, shoulder, elbow, "
     "wrist and wrist rotation. Its frame is made of aluminium also. and its PSU and circuit "
     "box are made of PETG", add("spec", "dummy", lines=3), []),
    # live 20 Dec: a description asked for after making a project went in as notes, 4 times
    ("add a description to fifi: a small rover that brings snacks around the lab",
     about("fifi"), []),
    ("put on the workbench overview that it's the soldering and repair station",
     about("workbench"), []),
    ("add description: large hub dashboard and smart 'whiteboard' extension for the lab",
     about("smart-board"), NEW_PROJECT),
]


EXECUTED = {2, 3, 14, 15, 17, 21}  # case numbers run through a real desk too


class NullUi:
    def __getattr__(self, name):
        return lambda *args, **kw: None


def execute(name: str, args: dict) -> dict:
    """Run the call through a fresh seeded desk (temp dir, in-process service). The result."""
    from fastapi.testclient import TestClient
    with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
        desk = Desk(Path(tmp) / "desk").open()
        desk.add("spec", "Controller: ESP32-S3", project="dummy")
        desk.add("spec", "Wrist servo: MG90S", project="dummy")
        desk.add("note", "the voice assistant", project="appy")
        desk.add("note", "try the bigger wheels", project="fifi")
        desk.add("note", "the lab bench", project="workbench")
        desk.add("task", "Order two more servos", project="dummy", prio="high")
        desk.add("task", "Order filament")
        desk.add("reminder", "Call the dentist", remind="2026-12-04 10:00")
        app = create_app(Vault(Path(tmp) / "vault").open(), "t", desk=desk)
        with TestClient(app, headers={"Authorization": "Bearer t"}) as http:
            view = DeskView(DeskClient(http, "check"), NullUi())
            stub, tools._desk = tools._desk, view
            try:
                out = tools.run_tool(name, json.dumps(args))
            finally:
                tools._desk = stub
    try:
        data = json.loads(out)
    except ValueError:
        return {"error": out[:120]}
    return data if isinstance(data, dict) else {"error": out[:120]}


class StubDesk:
    """Just enough desk for tools.desk_call: the card is open only for case 9."""
    open_ = False

    def is_open(self):
        return self.open_


def first_call(client, model, prompt, schemas, prior, text, only=None):
    """One request; the first tool call as (name, args-dict-or-None, raw), plus the reply text."""
    offered = [t for t in schemas if only and t["function"]["name"] == only] or schemas
    extra = {"tool_choice": "required"} if only else {}
    r = client.chat.completions.create(
        model=model,
        messages=[{"role": "system", "content": prompt}, *prior,
                  {"role": "user", "content": f"{STAMP} {text}"}],
        tools=offered, temperature=0.4, reasoning_effort="none", max_tokens=300, **extra)
    msg = r.choices[0].message
    call = (msg.tool_calls or [None])[0]
    if not call:
        return None, msg.content or ""
    try:
        args = json.loads(call.function.arguments)
    except ValueError:
        args = None
    return (call.function.name, args, call.function.arguments), msg.content or ""


def production(client, model, prompt, schemas, prior, text, desk):
    """What main.py + agent.py do: tools.forced_call forces a tool (only it is offered, with
    tool_choice required; a skipped call is made with the forced fallback args), and a call
    written out as text is made with the arguments it wrote, or, if they can't be read,
    retried once, forced. Returns (call or None, shown text)."""
    forced = tools.forced_call(text, frozenset())
    call, content = first_call(client, model, prompt, schemas, prior, text,
                               forced.name if forced else None)
    if call is None and not forced:
        name = tools.written_call_start(_unstamped(content) + "\n", schemas) or None
        if name and (args := tools.parse_written_call(content, name, _params(schemas, name))) is not None:
            return (name, args, json.dumps(args)), f"(written as text, made) {content}"
        if name:  # agent.py: never speak it, retry once forcing that tool
            forced = tools.ForcedCall(name, None)
            call, content = first_call(client, model, prompt, schemas, prior, text, name)
            content = f"(written as text, retried forced) {content}"
    if call is None and forced and (args := tools.parse_written_call(
            content, forced.name, _params(schemas, forced.name))) is not None:
        return (forced.name, args, json.dumps(args)), f"(forced, written as text, made) {content}"
    if call is None and forced and forced.fallback_args is not None:
        call = (forced.name, forced.fallback_args, json.dumps(forced.fallback_args))
        content = "(skipped, agent made the call) " + content
    return call, content


def _params(schemas, name):
    return next((t["function"].get("parameters") for t in schemas
                 if t["function"]["name"] == name), None)


def _unstamped(content: str) -> str:
    """The reply without its leading [expression] tag."""
    content = content.lstrip()
    return content.split("]", 1)[-1].lstrip() if content.startswith("[") else content


def main():
    load_dotenv(ROOT / ".env")
    if not os.getenv("BASE_URL"):
        sys.exit("BASE_URL is not set (.env)")
    runs = int(sys.argv[1]) if len(sys.argv) > 1 else 1
    base = (ROOT / os.getenv("PROMPT_FILE", "prompt.txt")).read_text(encoding="utf-8").strip()
    # docs/desk-prompt.md is what Tudor pastes into prompt.txt, so test with it appended
    lines = (ROOT / "docs" / "desk-prompt.md").read_text(encoding="utf-8").split("```")[1].strip()
    prompt = (system_prompt(base + "\n\n" + lines, SAMPLE) + "\n\n"
              + projects_block(FIXED_PROJECTS))
    client = OpenAI(base_url=os.getenv("BASE_URL"), api_key=os.getenv("API_KEY", "ollama"))
    model = os.getenv("MODEL", "google/gemma-4-26b-a4b")
    schemas = tools.TOOL_SCHEMAS + tools.MEMORY_TOOL_SCHEMAS + tools.DESK_TOOL_SCHEMAS
    desk = StubDesk()
    tools.set_desk(desk)
    tools.set_desk_projects(FIXED_PROJECTS)
    tools.set_memory(object())  # memory is on, so its forced calls apply too
    print(f"model {model}, {len(schemas)} tools, system prompt {len(prompt)} chars\n")

    for run in range(1, runs + 1):
        score = {"a": 0, "b": 0}
        for i, (text, check, prior) in enumerate(CASES, 1):
            desk.open_ = bool(prior)
            row = []
            for mode in ("a", "b"):
                if mode == "a":
                    call, content = first_call(client, model, prompt, schemas, prior, text)
                else:
                    call, content = production(client, model, prompt, schemas, prior, text, desk)
                ok = bool(call and call[1] is not None and check(call[0], call[1]))
                shown = f"{call[0]} {call[2]}" if call else "(no call) " + content[:60]
                if ok and i in EXECUTED:
                    ran = execute(call[0], call[1])
                    ok = "error" not in ran
                    shown += f"\n        ran: {json.dumps(ran, ensure_ascii=False)[:160]}"
                score[mode] += ok
                row.append(f"{'PASS' if ok else 'FAIL'} ({mode}) {shown}")
            print(f"{i:2d} {text!r}\n      " + "\n      ".join(row))
        print(f"\nrun {run}: (a) model alone {score['a']}/{len(CASES)}, "
              f"(b) production path {score['b']}/{len(CASES)}\n")


if __name__ == "__main__":
    main()
