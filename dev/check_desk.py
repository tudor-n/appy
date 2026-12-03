"""Live check: does the model pick the right desk tool for 20 phrasings?

Sends each phrasing with the real system prompt (prompt.txt + docs/desk-prompt.md + memory block + projects block),
the full tool set main.py sends with memory on, and a fixed turn stamp to the LLM in .env
(BASE_URL / MODEL). No forced call. Scores the first tool call; the tools are never executed.
No project spec is attached, so case 13 (a spec question) needs a desk read/search call.

    .venv/bin/python dev/check_desk.py [runs, default 1]

PROMPT_FILE may be an absolute path (.env of a worktree is usually missing).
"""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv
from openai import OpenAI

import tools
from desk_client import projects_block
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


def add(kind, project=None, **want):
    def check(name, a):
        return (name == "desk_add" and a.get("kind") == kind
                and (a.get("project") or "general") == (project or "general")
                and all(str(a.get(k, "")).startswith(v) for k, v in want.items()))
    return check


def desk(action, **want):
    def check(name, a):
        return (name == "desk" and a.get("action") == action
                and all(str(a.get(k, "")).startswith(v) for k, v in want.items()))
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
    ("new project: lumen, a smart desk lamp", add("note", "lumen"), []),
    ("show my fifi tasks",
     either(desk("agenda", project="fifi"), desk("open", project="fifi", part="tasks")), []),
]


def main():
    load_dotenv(ROOT / ".env")
    if not os.getenv("BASE_URL"):
        sys.exit("BASE_URL is not set (.env)")
    runs = int(sys.argv[1]) if len(sys.argv) > 1 else 1
    base = (ROOT / os.getenv("PROMPT_FILE", "prompt.txt")).read_text(encoding="utf-8").strip()
    # docs/desk-prompt.md is what Tudor pastes into prompt.txt, so test with it appended
    lines = (ROOT / "docs" / "desk-prompt.md").read_text(encoding="utf-8").split("```")[1].strip()
    prompt = system_prompt(base + "\n\n" + lines, SAMPLE) + "\n\n" + projects_block(FIXED_PROJECTS)
    client = OpenAI(base_url=os.getenv("BASE_URL"), api_key=os.getenv("API_KEY", "ollama"))
    model = os.getenv("MODEL", "google/gemma-4-26b-a4b")
    schemas = tools.TOOL_SCHEMAS + tools.MEMORY_TOOL_SCHEMAS + tools.DESK_TOOL_SCHEMAS
    print(f"model {model}, {len(schemas)} tools, system prompt {len(prompt)} chars\n")

    for run in range(1, runs + 1):
        score = 0
        for i, (text, check, prior) in enumerate(CASES, 1):
            r = client.chat.completions.create(
                model=model,
                messages=[{"role": "system", "content": prompt}, *prior,
                          {"role": "user", "content": f"{STAMP} {text}"}],
                tools=schemas, temperature=0.4, reasoning_effort="none", max_tokens=300)
            msg = r.choices[0].message
            call = (msg.tool_calls or [None])[0]
            ok, shown = False, "(no call) " + (msg.content or "")[:70]
            if call:
                shown = f"{call.function.name} {call.function.arguments}"
                try:
                    ok = bool(check(call.function.name, json.loads(call.function.arguments)))
                except ValueError:
                    pass
            score += ok
            print(f"{'PASS' if ok else 'FAIL'} {i:2d} {text!r}\n        {shown}")
        print(f"\nrun {run}: {score}/{len(CASES)}\n")


if __name__ == "__main__":
    main()
