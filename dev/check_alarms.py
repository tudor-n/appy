"""Live check: what Appy says when a reminder comes due (alarms.py, Appy 4.4 PR 2).

Sends each alarm prompt with the real system prompt (as dev/check_startup.py builds it) and the
full tool set to the LLM in .env, like main.py does (talk-only: tool_choice none), then his follow-up "push it to 4pm" (which must call the desk),
and checks the reply: no tool call, names every reminder, no "Tudor", short (focus: 15 words),
and "missed"/"late" only for one from an earlier day. Nothing is run or written.

    .venv/bin/python dev/check_alarms.py [runs, default 1]
"""
import os
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv
from openai import OpenAI

import startup
import tools
from alarms import alarm_turn
from desk_client import projects_block
from memory_client import system_prompt

SAMPLE = {"core": "- Tudor lives in Sibiu.", "index": "appy | Appy | Tudor's voice assistant project | 2026-11-26"}
PROJECTS = [{"slug": s, "title": s.title()} for s in ("dummy", "appy", "fifi", "workshop")]
NOW = datetime(2026, 12, 12, 15, 0)

# (name, stamp, mode, due [(text, project, remind)], words that must appear)
CASES = [
    ("one due, banter", "[03:00 PM · Sat 12 Dec 2026 · BANTER · at the coding desk]", "banter",
     [("call the dentist", None, "2026-12-12 15:00")], [r"dentist"]),
    ("one due, focus", "[03:00 PM · Sat 12 Dec 2026 · FOCUS · at the coding desk]", "focus",
     [("flash the ESP32 on Dummy", "dummy", "2026-12-12 15:00")], [r"ESP32|flash"]),
    ("two due", "[03:00 PM · Sat 12 Dec 2026 · BANTER · at the workbench]", "banter",
     [("order PETG filament", None, "2026-12-12 14:30"), ("charge Fifi", "fifi", "2026-12-12 15:00")],
     [r"filament|PETG", r"charge|Fifi"]),
    ("from yesterday", "[03:00 PM · Sat 12 Dec 2026 · BANTER · at the coding desk]", "banter",
     [("send the invoice", None, "2026-12-11 10:00")], [r"invoice"]),
]
LATE = re.compile(r"\b(missed|late|forgot|overdue)\b", re.I)


def main():
    load_dotenv(ROOT / ".env")
    runs = int(sys.argv[1]) if len(sys.argv) > 1 else 1
    base = (ROOT / os.getenv("PROMPT_FILE", "prompt.txt")).read_text(encoding="utf-8").strip()
    lines = (ROOT / "docs" / "desk-prompt.md").read_text(encoding="utf-8").split("```")[1].strip()
    prompt = (system_prompt(base + "\n\n" + lines, SAMPLE) + "\n\n"
              + startup.version_line(startup.read_version()) + "\n\n" + projects_block(PROJECTS))
    client = OpenAI(base_url=os.getenv("BASE_URL"), api_key=os.getenv("API_KEY", "ollama"))
    model = os.getenv("MODEL", "google/gemma-4-26b-a4b")
    schemas = tools.TOOL_SCHEMAS + tools.MEMORY_TOOL_SCHEMAS + tools.DESK_TOOL_SCHEMAS
    passed = total = 0
    for run in range(1, runs + 1):
        for name, stamp, mode, due, must in CASES:
            text = alarm_turn(due, NOW, mode)
            r = client.chat.completions.create(
                model=model, messages=[{"role": "system", "content": prompt},
                                       {"role": "user", "content": f"{stamp} {text}"}],
                tools=schemas, tool_choice="none",  # talk-only, as main.py runs alarms
                temperature=0.4, reasoning_effort="none", max_tokens=200)
            msg = r.choices[0].message
            reply = (msg.content or "").strip()
            words = len(re.sub(r"^\[\w+\]", "", reply).split())
            limit = 15 if mode == "focus" else 30
            problems = [p for p, bad in (
                ("tool call", bool(msg.tool_calls)),
                ("no [tag]", not re.match(r"^\[\w+\]", reply)),
                ("echoes [alarm]", "[alarm" in reply.lower()),
                (f"{words} words", words > limit),
                ("calls him Tudor", "tudor" in reply.lower()),
                ("misses a reminder", not all(re.search(m, reply, re.I) for m in must)),
                ("says late for today's", name != "from yesterday" and bool(LATE.search(reply))),
            ) if bad]
            total += 1
            passed += not problems
            print(f"{'PASS' if not problems else 'FAIL'} {name}: {reply!r}"
                  + (f"  <- {', '.join(problems)}" if problems else ""))
        # the follow-up (review): after the alarm, "push it to 4pm" must still call the desk
        stamp = "[03:00 PM · Sat 12 Dec 2026 · BANTER · at the coding desk]"
        alarm = alarm_turn([("call the dentist", None, "2026-12-12 15:00")], NOW, "banter")
        first = client.chat.completions.create(
            model=model, messages=[{"role": "system", "content": prompt},
                                   {"role": "user", "content": f"{stamp} {alarm}"}],
            tools=schemas, tool_choice="none", temperature=0.4, reasoning_effort="none",
            max_tokens=200)
        said = (first.choices[0].message.content or "").strip()
        r = client.chat.completions.create(
            model=model, messages=[{"role": "system", "content": prompt},
                                   {"role": "user", "content": f"{stamp} {alarm}"},
                                   {"role": "assistant", "content": said},
                                   {"role": "user", "content": "[03:01 PM · Sat 12 Dec 2026 · "
                                    "BANTER · at the coding desk] push it to 4pm"}],
            tools=schemas, temperature=0.4, reasoning_effort="none", max_tokens=200)
        calls = [c.function.name for c in (r.choices[0].message.tool_calls or [])]
        ok = any(c.startswith("desk") for c in calls)
        total += 1
        passed += ok
        print(f"{'PASS' if ok else 'FAIL'} follow-up 'push it to 4pm': calls {calls}"
              + ("" if ok else f"  <- no desk call; said {r.choices[0].message.content!r}"))
    print(f"\n{passed}/{total}")


if __name__ == "__main__":
    main()
