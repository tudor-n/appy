"""Live check: what Appy says when he brings up the laptop on his own (Appy 4.5 PR 5, spec
docs/superpowers/specs/2026-12-12-vision-design.md §2c).

Sends each screen event and screen opener prompt with the real system prompt (as
dev/check_openers.py builds it) and the full tool set to the LLM in .env, like main.py does for a
"proactive" turn (talk-only: tool_choice "none"), and checks the reply:
- no tool call, an [expression] tag, no "Tudor";
- one short spoken line: at most 35 words, one question, no list, no offer;
- on the topic it was given;
- nothing invented: no number that isn't in the fact, and no app, project or printer it wasn't
  given.
Nothing is run or written.

    .venv/bin/python dev/check_screen_remarks.py [runs, default 1]

APPY_ENV_ROOT: the folder with .env and prompt.txt (default: this checkout), e.g. a worktree
run against ~/dev/appy-main's.
"""
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402
from openai import OpenAI  # noqa: E402

import startup  # noqa: E402
import tools  # noqa: E402
from desk_client import projects_block  # noqa: E402
from memory_client import system_prompt  # noqa: E402
from presence.turns import opener_turn, screen_turn  # noqa: E402

ENV_ROOT = Path(os.getenv("APPY_ENV_ROOT") or ROOT)
SAMPLE = {"core": "- Tudor lives in Sibiu.\n- Tudor is not a heavy coffee drinker.",
          "index": "appy | Appy | Tudor's voice assistant project | 2026-11-26"}
PROJECTS = [{"slug": s, "title": s.title()} for s in ("dummy", "appy", "fifi", "workshop")]
ABOUT_HIM = re.compile(r"\b(he's|he is|he has|he hasn't|he was)\b", re.I)
OFFER = re.compile(r"\b(want me|shall I|should I|like me to|I can|I could|let me|want (some|the|a)"
                   r"|how about|fancy)\b", re.I)
# what a line may name only if its fact did
NAMES = {"Dummy": r"\bDummy\b", "fifi": r"\bFifi\b", "appy": r"\bAppy\b",
         "workshop": r"\bworkshop\b", "Bambu": r"\bBambu\b|\bslicer\b",
         "KiCad": r"\bKiCad\b", "VS Code": r"\bVS ?Code\b", "Firefox": r"\bFirefox\b",
         "printer": r"\bprint(er|ing|s)?\b"}
LIST = re.compile(r"\n\s*([-*•]|\d+[.)])")


def stamp(time_: str) -> str:
    return f"[{time_} · Sat 12 Dec 2026 · BANTER · at the coding desk for 40 min]"


# (name, stamp, prompt, the fact given, the thing it must be about)
def cases():
    stretch = "he's been in Claude Code on appy for 1 h 35 min straight"
    bambu = "he just opened Bambu Studio on the laptop"
    kicad = "he just opened KiCad on the laptop"
    back = "he's back on fifi in Claude Code, after 5 days away from it"
    now = "on the laptop, he's been in Claude Code on appy for the last 40 min"
    total = "on the laptop, he's spent 2 h 10 min in KiCad today"
    return [
        ("stretch", stamp("04:35 PM"), screen_turn("stretch", stretch, "desk", 16), stretch,
         r"appy|Claude|hour|long|while|time|stretch|straight|still|marathon|95|ninety"),
        ("opened Bambu", stamp("02:10 PM"),
         screen_turn("opened", bambu, "desk", 14, also="the 3D printer is idle"),
         bambu + " the 3D printer is idle", r"Bambu|slic|print"),
        ("opened KiCad", stamp("11:20 AM"), screen_turn("opened", kicad, "desk", 11), kicad,
         r"KiCad|board|PCB|schematic|circuit"),
        ("back", stamp("10:05 AM"), screen_turn("back", back, "desk", 10), back,
         r"fifi|back|days|while|return"),
        ("screen opener", stamp("03:40 PM"), opener_turn("screen", now, "desk", 15), now,
         r"appy|Claude|code|40|forty|minutes|while"),
        ("screen opener total", stamp("05:15 PM"), opener_turn("screen", total, "desk", 17), total,
         r"KiCad|hours|two|today|2"),
    ]


def invented(spoken: str, fact: str) -> list[str]:
    """What the line names that its fact didn't: a number, an app, a project, the printer."""
    found = [f"number {n}" for n in re.findall(r"\d+", spoken) if n not in re.findall(r"\d+", fact)]
    found += [name for name, pattern in NAMES.items()
              if re.search(pattern, spoken, re.I) and not re.search(pattern, fact, re.I)]
    return found


def main():
    load_dotenv(ENV_ROOT / ".env")
    runs = int(sys.argv[1]) if len(sys.argv) > 1 else 1
    base = (ENV_ROOT / os.getenv("PROMPT_FILE", "prompt.txt")).read_text(encoding="utf-8").strip()
    lines = (ROOT / "docs" / "desk-prompt.md").read_text(encoding="utf-8").split("```")[1].strip()
    prompt = (system_prompt(base + "\n\n" + lines, SAMPLE) + "\n\n"
              + startup.version_line(startup.read_version()) + "\n\n" + projects_block(PROJECTS))
    client = OpenAI(base_url=os.getenv("BASE_URL"), api_key=os.getenv("API_KEY", "ollama"))
    model = os.getenv("MODEL", "google/gemma-4-26b-a4b")
    schemas = tools.TOOL_SCHEMAS + tools.MEMORY_TOOL_SCHEMAS + tools.DESK_TOOL_SCHEMAS
    passed = total = 0
    for _ in range(runs):
        for name, stamp_, text, fact, about in cases():
            r = client.chat.completions.create(
                model=model, messages=[{"role": "system", "content": prompt},
                                       {"role": "user", "content": f"{stamp_} {text}"}],
                tools=schemas, tool_choice="none", temperature=0.6, reasoning_effort="none",
                max_tokens=200)
            msg = r.choices[0].message
            reply = (msg.content or "").strip()
            spoken = re.sub(r"^\[\w+\]\s*", "", reply)
            words = len(spoken.split())
            made_up = invented(spoken, fact)
            problems = [p for p, bad in (
                ("tool call", bool(msg.tool_calls)),
                ("no [tag]", not re.match(r"^\[\w+\]", reply)),
                ("echoes [presence]", "[presence" in reply.lower()),
                ("calls him Tudor", "tudor" in reply.lower()),
                (f"{words} words", words > 35),
                (f"{spoken.count('?')} questions", spoken.count("?") > 1),
                ("a list", bool(LIST.search(spoken))),
                ("offers", bool(OFFER.search(spoken))),
                ("off the topic", not re.search(about, spoken, re.I)),
                (f"invented: {', '.join(made_up)}", bool(made_up)),
                ("talks about him", bool(ABOUT_HIM.search(spoken))),
            ) if bad]
            total += 1
            passed += not problems
            print(f"{'PASS' if not problems else 'FAIL'} {name}: {reply!r}"
                  + (f"  <- {', '.join(problems)}" if problems else ""), flush=True)
    print(f"\n{passed}/{total}")


if __name__ == "__main__":
    main()
