"""Live check: what Appy says when he starts (startup.py, Appy 4.4 PR 1).

Sends each startup prompt with the real system prompt (prompt.txt + docs/desk-prompt.md + a
sample memory block + projects block + the version line) and the full tool set to the LLM in
.env (BASE_URL / MODEL), like main.py does, and checks the reply: no tool call, Appy's
[expression] tag first, no "[presence]" echoed, short, the start count said when asked for,
the news told when there is some, and never as a list; "sir"/"boss", not his name. Nothing is run or written.

    .venv/bin/python dev/check_startup.py [runs, default 1]
"""
import os
import re
import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv
from openai import OpenAI

import address
import greeting_seeds
import startup
import tools
from desk_client import projects_block
from memory_client import system_prompt

SAMPLE = {"core": "- Tudor lives in Sibiu.", "index": "appy | Appy | Tudor's voice assistant project | 2026-11-26"}
PROJECTS = [{"slug": s, "title": s.title()} for s in ("dummy", "appy", "fifi", "workshop")]
SEED = greeting_seeds.note("Fifi finished five square laps on under 1% battery (6 Dec)")
VERSION = startup.read_version() or "jv4.4.0"
NEWS = startup.news_since(None, VERSION, startup.whats_new())

# (name, stamp, hour, count, mention, news)
CASES = [
    ("plain, first start", "[10:20 AM · Sat 12 Dec 2026 · BANTER · at the coding desk]", 10, 1, False, None),
    ("third start, teased", "[03:40 PM · Sat 12 Dec 2026 · BANTER · at the coding desk]", 15, 3, True, None),
    ("fifth start, teased", "[09:15 PM · Sat 12 Dec 2026 · BANTER · at the coding desk]", 21, 5, True, None),
    ("news", "[11:05 AM · Sat 12 Dec 2026 · BANTER · at the coding desk]", 11, 1, False, NEWS),
    ("fourth start, teased, news", "[06:30 PM · Sat 12 Dec 2026 · FOCUS · at the coding desk]", 18, 4, True, NEWS),
]
COUNT_WORDS = {3: r"\b(3|three|third)\b", 4: r"\b(4|four|fourth)\b", 5: r"\b(5|five|fifth)\b"}
FEATURE = re.compile(r"version|jv\d|greet|start|what's new|update|new\b", re.I)
LIST_LINE = re.compile(r"^\s*(-|\*|\d+[.)])\s", re.M)


def main():
    load_dotenv(ROOT / ".env")
    runs = int(sys.argv[1]) if len(sys.argv) > 1 else 1
    base = (ROOT / os.getenv("PROMPT_FILE", "prompt.txt")).read_text(encoding="utf-8").strip()
    lines = (ROOT / "docs" / "desk-prompt.md").read_text(encoding="utf-8").split("```")[1].strip()
    prompt = (system_prompt(base + "\n\n" + lines, SAMPLE) + "\n\n" + projects_block(PROJECTS)
              + "\n\n" + startup.version_line(VERSION))
    client = OpenAI(base_url=os.getenv("BASE_URL"), api_key=os.getenv("API_KEY", "ollama"))
    model = os.getenv("MODEL", "google/gemma-4-26b-a4b")
    schemas = tools.TOOL_SCHEMAS + tools.MEMORY_TOOL_SCHEMAS + tools.DESK_TOOL_SCHEMAS
    passed = total = 0
    for run in range(1, runs + 1):
        for name, stamp, hour, count, mention, news in CASES:
            with mock.patch.object(greeting_seeds, "hello_note", return_value=SEED):
                text = startup.startup_turn(hour, count, mention, news, VERSION)
            body, hint = greeting_seeds.split_note(text)
            mode = "focus" if "FOCUS" in stamp else "banter"
            hint = address.join(hint, address.Address().pick(mode, greeting=True))  # as main.py
            r = client.chat.completions.create(
                model=model, messages=[{"role": "system", "content": prompt},
                                       {"role": "user", "content": f"{stamp} {body}\n\n{hint}"}],
                tools=schemas, tool_choice="none",  # as main.py runs talk-only turns
                temperature=0.4, reasoning_effort="none", max_tokens=300)
            msg = r.choices[0].message
            reply = (msg.content or "").strip()
            words = len(re.sub(r"^\[\w+\]", "", reply).split())
            limit = 60 if news else 25
            problems = [p for p, bad in (
                ("tool call", bool(msg.tool_calls)),
                ("no [tag]", not re.match(r"^\[\w+\]", reply)),
                ("echoes [presence]", "[presence" in reply.lower()),
                (f"{words} words", words > limit),
                ("count not said", mention and not re.search(COUNT_WORDS[count], reply, re.I)),
                ("no news told", bool(news) and not FEATURE.search(reply)),
                ("news as a list", bool(news) and bool(LIST_LINE.search(reply))),
                ("calls him Tudor", "tudor" in reply.lower()),  # Tudor: "more sir/boss"
                ("no sir/boss", mode == "banter" and not re.search(r"\b(sir|boss)\b", reply, re.I)),
            ) if bad]
            total += 1
            passed += not problems
            print(f"{'PASS' if not problems else 'FAIL'} {name}: {reply!r}"
                  + (f"  <- {', '.join(problems)}" if problems else ""))
    print(f"\n{passed}/{total}")


if __name__ == "__main__":
    main()
