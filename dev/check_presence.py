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
import tools
from desk_client import projects_block
from memory_client import system_prompt

SAMPLE = {"core": "- Tudor lives in Sibiu.", "index": "appy | Appy | Tudor's voice assistant project | 2026-11-26"}
PROJECTS = [{"slug": s, "title": s.title()} for s in ("dummy", "appy", "fifi", "workbench")]
CASES = [
    ("back after 25 min, afternoon, workbench",
     "[03:12 PM · Thu 3 Dec 2026 · BANTER · at the workbench]",
     hello_turn(25 * 60, False, "workbench", "banter", 15)),
    ("back from a quick trip, afternoon, desk",
     "[03:25 PM · Fri 4 Dec 2026 · BANTER · at the coding desk]",
     hello_turn(45, False, "desk", "banter", 15)),
    ("back after 3 min, afternoon, desk",
     "[03:25 PM · Fri 4 Dec 2026 · BANTER · at the coding desk]",
     hello_turn(170, False, "desk", "banter", 15)),
    ("first today, morning, in the door", "[08:05 AM · Fri 4 Dec 2026 · BANTER · coming in the door]",
     hello_turn(9 * 3600, True, "doorway", "banter", 8)),
    ("first today, at the desk", "[10:20 AM · Fri 4 Dec 2026 · BANTER · at the coding desk]",
     hello_turn(None, True, "desk", "banter", 10)),
    ("remark, workbench, all off", "[03:40 PM · Fri 4 Dec 2026 · BANTER · at the workbench]",
     remark_turn("workbench", 15, {"lamp": False, "led": False, "music": False,
                                   "dummy": False, "usb": False})),
    ("remark, workbench, only the iron off", "[03:40 PM · Sat 5 Dec 2026 · BANTER · at the workbench]",
     remark_turn("workbench", 15, {"music": True, "dummy": True, "usb": True,
                                   "soldering_iron": False})),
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
    ("break, desk", "[04:05 PM · Fri 4 Dec 2026 · BANTER · at the coding desk for 1 h 4 min]",
     break_turn("desk", 64, 16)),
]
# what a case must not offer, because it's already on: (case name start, words)
ALREADY_ON = {"remark, desk": ("light", "music", "lamp", "led"), "remark, corner": ("lamp",),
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
