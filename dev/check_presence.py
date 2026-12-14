"""Live check: what Appy says when Tudor walks into the room, settles at a new place, or has
been at it for an hour (presence/turns.py). The bye is ready-made (presence/byes.py), not the
model's.

Sends each presence prompt with the real system prompt (prompt.txt + docs/desk-prompt.md +
a sample memory block + projects block) and the full tool set to the LLM in .env (BASE_URL /
MODEL), like main.py does, and checks the reply: no tool call, short, Appy's [expression]
tag first, no "[presence]" echoed, no offer of something that's
already on, and a break nudge that does suggest a break. Nothing is run or written.

    .venv/bin/python dev/check_presence.py [runs, default 1]
"""
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv
from openai import OpenAI

from presence import break_turn, hello_turn, remark_turn
from presence.turns import kept_line, printer_turn
from printer import Event
import tools
from desk_client import projects_block
from memory_client import system_prompt

SAMPLE = {"core": "- Tudor lives in Sibiu.", "index": "appy | Appy | Tudor's voice assistant project | 2026-11-26"}
PROJECTS = [{"slug": s, "title": s.title()} for s in ("dummy", "appy", "fifi", "workbench")]
NAMES = [p["title"] for p in PROJECTS]


def printer(state="printing", **kw):  # printer.summarize's dict
    return {"state": state, "file": "dummy_gripper_v3", "percent": 64, "minutes_left": 40,
            "layer": 30, "layers": 120, "error": None, "light": True, "job": "J1",
            "news": False, "asked": True, **kw}


def event(kind, left=0, reason=None):
    return Event(kind, "J1", "dummy_gripper_v3", left, reason)


CASES = [
    ("back after 25 min, afternoon, workbench",
     "[03:12 PM · Thu 3 Dec 2026 · BANTER · at the workbench]",
     hello_turn(25 * 60, "workbench", "banter", 15)),
    ("back from a quick trip, afternoon, desk",
     "[03:25 PM · Fri 4 Dec 2026 · BANTER · at the coding desk]",
     hello_turn(45, "desk", "banter", 15)),
    ("back after 3 min, afternoon, desk",
     "[03:25 PM · Fri 4 Dec 2026 · BANTER · at the coding desk]",
     hello_turn(170, "desk", "banter", 15)),
    ("back after the night, morning, in the door",
     "[08:05 AM · Fri 4 Dec 2026 · BANTER · coming in the door]",
     hello_turn(9 * 3600, "doorway", "banter", 8)),
    ("remark, workbench, all off", "[03:40 PM · Fri 4 Dec 2026 · BANTER · at the workbench]",
     remark_turn("workbench", 15, {"lamp": False, "led": False, "music": False,
                                   "dummy": False, "usb": False})),
    ("remark, workbench, only the iron off", "[03:40 PM · Sat 5 Dec 2026 · BANTER · at the workbench]",
     remark_turn("workbench", 15, {"music": True, "dummy": True, "usb": True,
                                   "soldering_iron": False})),
    # live 14 Dec: Dummy off, the ports on, and Appy offered to power up both
    ("remark, workbench, Dummy off, USB on", "[01:31 PM · Mon 14 Dec 2026 · BANTER · at the workbench]",
     remark_turn("workbench", 13, {"music": True, "dummy": False, "usb": True,
                                   "soldering_iron": True})),
    ("remark, desk, everything on", "[10:40 AM · Fri 4 Dec 2026 · BANTER · at the coding desk]",
     remark_turn("desk", 10, {"tasks": ["Fix the arm"], "led": True, "music": True, "lamp": True})),
    ("remark, corner, lamp on",
     "[09:10 PM · Fri 4 Dec 2026 · BANTER · probably by the printer/whiteboard (out of the cameras' view)]",
     remark_turn("corner", 21, {"lamp": True, "music": False})),
    ("back at the desk, from the workbench",
     "[09:40 PM · Fri 4 Dec 2026 · BANTER · at the coding desk]",
     remark_turn("desk", 21, {"tasks": ["Fix the arm"], "led": True, "music": True},
                 back=("workbench", 25))),
    ("back at the desk, all on, nothing due",
     "[09:40 PM · Fri 4 Dec 2026 · BANTER · at the coding desk]",
     remark_turn("desk", 21, {"tasks": [], "led": True, "music": True,
                              "projects": ["Appy", "Fifi", "DUMMY"]}, back=("corner", 14))),
    ("remark, corner, printing 64%",
     "[03:10 PM · Sat 5 Dec 2026 · BANTER · probably at the 3D printer (out of the cameras' view)]",
     remark_turn("corner", 15, {"lamp": True, "music": False, "printer": printer()})),
    ("corner idle, the whiteboard",
     "[03:10 PM · Sat 5 Dec 2026 · BANTER · probably at the whiteboard (out of the cameras' view)]",
     remark_turn("corner", 15, {"lamp": False, "music": False,
                                "printer": printer("idle", light=False)})),
    ("remark, corner, finished news",
     "[03:10 PM · Sat 5 Dec 2026 · BANTER · probably at the 3D printer (out of the cameras' view)]",
     remark_turn("corner", 15, {"lamp": True, "music": True,
                                "printer": printer("finished", news=True)})),
    ("printer started, with projects", "[03:12 PM · Sat 5 Dec 2026 · BANTER · at the coding desk]",
     printer_turn(event("started", 134), 15, NAMES, True)),
    ("printer finished", "[05:30 PM · Sat 5 Dec 2026 · BANTER · at the workbench]",
     printer_turn(event("finished"), 17, NAMES, False)),
    ("printer paused by him", "[12:20 PM · Sun 6 Dec 2026 · BANTER · at the coding desk]",
     printer_turn(event("paused", 44), 12, NAMES, False)),
    ("printer failed, in focus", "[05:30 PM · Sat 5 Dec 2026 · FOCUS · at the coding desk]",
     printer_turn(event("failed", reason="out of filament"), 17, NAMES, False)),
    ("hello with printer news", "[06:02 PM · Sat 5 Dec 2026 · BANTER · at the coding desk]",
     hello_turn(40 * 60, "desk", "banter", 18, printer=kept_line(event("finished")))),
    ("break, desk", "[04:05 PM · Fri 4 Dec 2026 · BANTER · at the coding desk for 1 h 4 min]",
     break_turn("desk", 64, 16)),
]
# what a case must not offer, because it's already on: (case name start, words)
ALREADY_ON = {"remark, desk": ("light", "music", "lamp", "led"), "remark, corner": ("lamp",),
              "remark, workbench, Dummy off": ("usb", "port", "music", "iron", "soldering"),
               "back at the desk": ("light", "music", "led")}
BREAK = re.compile(r"\b(break|stretch|breather|rest|walk|step away|get up|coffee|grab)\b", re.I)
OFFER = re.compile(r"\b(want|shall|should|how about|turn (it|them|the \w+) on|put on)\b", re.I)
MAX_WORDS = 25


def main():
    load_dotenv(ROOT / ".env")
    runs = int(sys.argv[1]) if len(sys.argv) > 1 else 1
    base = (ROOT / os.getenv("PROMPT_FILE", "prompt.txt")).read_text(encoding="utf-8").strip()
    lines = (ROOT / "docs" / "desk-prompt.md").read_text(encoding="utf-8").split("```")[1].strip()
    prompt = system_prompt(base + "\n\n" + lines, SAMPLE) + "\n\n" + projects_block(PROJECTS)
    client = OpenAI(base_url=os.getenv("BASE_URL"), api_key=os.getenv("API_KEY", "ollama"))
    model = os.getenv("MODEL", "google/gemma-4-26b-a4b")
    schemas = tools.TOOL_SCHEMAS + tools.MEMORY_TOOL_SCHEMAS + tools.DESK_TOOL_SCHEMAS
    passed = total = 0
    for run in range(1, runs + 1):
        for name, stamp, text in CASES:
            r = client.chat.completions.create(
                model=model, messages=[{"role": "system", "content": prompt},
                                       {"role": "user", "content": f"{stamp} {text}"}],
                tools=schemas, tool_choice="none",  # as main.py runs presence turns
                temperature=0.4, reasoning_effort="none", max_tokens=200)
            msg = r.choices[0].message
            reply = (msg.content or "").strip()
            words = len(re.sub(r"^\[\w+\]", "", reply).split())
            problems = [p for p, bad in (
                ("tool call", bool(msg.tool_calls)),
                ("mentions tools", "tool" in reply.lower()), ("no [tag]", not re.match(r"^\[\w+\]", reply)),
                ("echoes [presence]", "[presence" in reply.lower()),
                (f"{words} words", words > MAX_WORDS),
                ("mentions the whiteboard", name.startswith("remark") and "whiteboard" in reply.lower()),
                ("talks about printing", name.startswith("corner idle")
                 and re.search(r"print", reply, re.I)),
                ("no progress", name == "remark, corner, printing 64%"
                 and not re.search(r"64|gripper|40", reply, re.I)),
                ("no print named", name.startswith(("printer", "hello with printer"))
                 and not re.search(r"gripper|print", reply, re.I)),
                ("greets him", name.startswith("printer")
                 and re.search(r"^\[\w+\]\s*(good (morning|afternoon|evening)|hello|hi\b|hey\b)", reply, re.I)),
                ("no start said", name.startswith("printer started")
                 and not re.search(r"start|kick|under ?way|going|running|on the bed|printing", reply, re.I)),
                ("not his pause", name == "printer paused by him"
                 and not re.search(r"\byou\b.*paus|paus.*\byou\b", reply, re.I)),
                ("says it needs him", name == "printer paused by him"
                 and re.search(r"needs you|need you|attention", reply, re.I)),
                ("no failure", name == "printer failed, in focus"
                 and not re.search(r"fail|filament", reply, re.I)),
                ("no break suggested", name.startswith("break")
                 and not BREAK.search(reply)),
                ("offers what's on", any(name.startswith(k) and OFFER.search(reply)
                                         and any(re.search(rf"\b{w}", reply, re.I) for w in on)
                                         for k, on in ALREADY_ON.items()))) if bad]
            total += 1
            passed += not problems
            print(f"{'PASS' if not problems else 'FAIL'} {name}: {reply!r}"
                  + (f"  <- {', '.join(problems)}" if problems else ""))
    print(f"\n{passed}/{total}")


if __name__ == "__main__":
    main()
