"""Live check: what Appy says when he starts a conversation on his own (Appy 4.4 PR 3,
docs/superpowers/specs/2026-12-12-proactivity-design.md).

Sends each opener, event and back-off prompt with the real system prompt (as
dev/check_alarms.py builds it) and the full tool set to the LLM in .env, like main.py does for a
"proactive" turn (talk-only: tool_choice "none"), and checks the reply: no tool call, an
[expression] tag, no "Tudor", at most 35 words and one question, it's about the thing it was
given, the back-off asks nothing and the late line offers nothing. For a loose end (4.4 PR 4),
his "yeah, fixed it last week" must then call the desk tool on that task. Nothing is run or
written.

    .venv/bin/python dev/check_openers.py [runs, default 1]
"""
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv
from openai import OpenAI

import startup
import tools
from desk_client import projects_block
from memory_client import system_prompt
from datetime import date

from loose_ends import LooseEnds
from presence.topics import loose_end_topics
from presence.turns import (backoff_turn, event_turn, opener_turn, room_turn, set_usb_things)

SAMPLE = {"core": "- Tudor lives in Sibiu.\n- Tudor is not a heavy coffee drinker.",
          "index": "appy | Appy | Tudor's voice assistant project | 2026-11-26"}
PROJECTS = [{"slug": s, "title": s.title()} for s in ("dummy", "appy", "fifi", "workshop")]
USB_THINGS = "Dummy's tablet charger and the magnifying glass light"
BENCH_OFF = {"dummy": False, "usb": False, "soldering_iron": False, "music": False}
# talking about him, not to him ("He's definitely abandoned the workbench", live 12 Dec)
ABOUT_HIM = re.compile(r"\b(he's|he is|he has|he hasn't|he was)\b", re.I)
# an offer of anything: the late line makes none
OFFER = re.compile(r"\b(want me|shall I|should I|like me to|I can|I could|let me|want (some|the|a)"
                   r"|how about|fancy)\b", re.I)


# The Mac's loose ends as GET /desk/threads gives them (the 12 Dec desk, dev/check_threads.py)
THREADS = [
    {"id": "aaa", "project": "fifi", "source": "journal", "date": "2026-12-06",
     "line": "Tends to drive a bit to the side; need to look into a software fix.",
     "status": "open", "evidence": None, "asked_at": None},
    {"id": "bbb", "project": "dummy", "source": "task:t-9c5e", "date": None,
     "line": "Look into Dummy's hearing and glare issues", "status": "maybe_done",
     "evidence": "Glare issues are mostly resolved after the two merged PRs.", "asked_at": None},
]


class _Threads:
    def threads(self):
        return THREADS

    def thread(self, id, action):
        return {"id": id}


def loose(key: str) -> str:
    topic = {t.key: t for t in loose_end_topics(_Threads(), date(2026, 12, 12))}[key]
    return topic.render(date(2026, 12, 12))


def stamp(time_: str, place: str) -> str:
    return f"[{time_} · Sat 12 Dec 2026 · BANTER · {place}]"


# (name, stamp, prompt, the thing it must be about)
def cases():
    set_usb_things(USB_THINGS)
    desk, bench = "at the coding desk for 40 min", "at the workbench for 25 min"
    return [
        ("moment", stamp("03:10 PM", desk),
         opener_turn("moment", "from his Fifi journal, 2 days ago: Edge run on the table; she "
                     "didn't fall like the first time", "desk", 15),
         r"edge|fall|Fifi"),
        ("follow_up", stamp("04:20 PM", bench),
         opener_turn("follow_up", "from his Fifi notes: Hot glue holding the sensor modules in "
                     "place", "workbench", 16),
         r"glue|modules?|sensor"),
        ("idea", stamp("05:05 PM", bench),
         opener_turn("idea", "from his Dummy notes: Control panel interface built for an old "
                     "Samsung tablet", "workbench", 17),
         r"tablet|Samsung|panel"),
        ("memory", stamp("10:30 AM", desk),
         opener_turn("memory", "something you know: Tudor is not a heavy coffee drinker", "desk",
                     10),
         r"coffee|caffeine|espresso|brew|cup"),
        ("room", stamp("02:40 PM", bench),
         room_turn("workbench", 14, BENCH_OFF, offer=True),
         r"Dummy|USB|tablet|magnif|soldering|iron|music"),
        ("music_stopped", stamp("04:00 PM", desk),
         event_turn("music_stopped", "desk", 16, offer_music=True),
         r"music|quiet|silen|tunes|songs?|playlist"),
        ("late", stamp("11:40 PM", desk),
         event_turn("late", "desk", 23, offer_music=False, clock_text="23:40"),
         r"late|hour|night|midnight|23|eleven|bed|sleep"),
        ("backoff", stamp("03:30 PM", desk), backoff_turn(),
         r"leave|alone|mood|quiet|be here|later|let you|get back|space|busy|interesting|focus"
         r"|hint|code|winning"),
        ("loose_end, open", stamp("03:50 PM", desk),
         opener_turn("loose_end", loose("thread:aaa"), "desk", 15),
         r"drift|side|veer|pull|straight|software"),
        ("loose_end, maybe done", stamp("05:20 PM", bench),
         opener_turn("loose_end", loose("thread:bbb"), "workbench", 17),
         r"glare|hearing|PRs?"),
        ("devices_idle", stamp("04:45 PM", desk),
         event_turn("devices_idle", "desk", 16, offer_music=False,
                    devices="Dummy and the USB ports"),
         # both named, and not as "the power strip" (QA 12 Dec)
         r"^(?=.*\bDummy\b)(?=.*\bUSB\b)(?!.*power strip)"),
    ]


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
        for name, stamp_, text, about in cases():
            r = client.chat.completions.create(
                model=model, messages=[{"role": "system", "content": prompt},
                                       {"role": "user", "content": f"{stamp_} {text}"}],
                tools=schemas, tool_choice="none", temperature=0.6, reasoning_effort="none",
                max_tokens=200)
            msg = r.choices[0].message
            reply = (msg.content or "").strip()
            spoken = re.sub(r"^\[\w+\]\s*", "", reply)
            words = len(spoken.split())
            problems = [p for p, bad in (
                ("tool call", bool(msg.tool_calls)),
                ("no [tag]", not re.match(r"^\[\w+\]", reply)),
                ("echoes [presence]", "[presence" in reply.lower()),
                ("calls him Tudor", "tudor" in reply.lower()),
                (f"{words} words", words > 35),
                (f"{spoken.count('?')} questions", spoken.count("?") > 1),
                ("off the topic", not re.search(about, spoken, re.I)),
                ("back-off asks", name == "backoff" and "?" in spoken),
                ("late line offers", name == "late" and bool(OFFER.search(spoken))),
                ("talks about him", bool(ABOUT_HIM.search(spoken))),
            ) if bad]
            total += 1
            passed += not problems
            print(f"{'PASS' if not problems else 'FAIL'} {name}: {reply!r}"
                  + (f"  <- {', '.join(problems)}" if problems else ""), flush=True)
            if name != "loose_end, maybe done":
                continue
            # his answer must close it, and a half answer must not (4.4 PR 4 review: the hint
            # is conditional now)
            for answer, closes in (("yeah, fixed it last week", True),
                                   ("I fixed the glare part, the hearing is a whole other story",
                                    False)):
                ends = LooseEnds(_Threads())
                ends.said(THREADS[1])
                hint = ends.replied(answer)
                follow = client.chat.completions.create(
                    model=model, messages=[
                        {"role": "system", "content": prompt},
                        {"role": "user", "content": f"{stamp_} {text}"},
                        {"role": "assistant", "content": reply},
                        {"role": "user", "content": f"{stamp('05:21 PM', 'at the workbench for 26 min')}"
                                                    f" {answer}\n\n{hint}"}],
                    tools=schemas, temperature=0.6, reasoning_effort="none", max_tokens=300)
                calls = [(c.function.name, c.function.arguments)
                         for c in (follow.choices[0].message.tool_calls or [])]
                done = any(n == "desk" and "t-9c5e" in a and '"done"' in a for n, a in calls)
                ok = done == closes
                total += 1
                passed += ok
                state = "closes" if closes else "stays open"
                print(f"{'PASS' if ok else 'FAIL'} after '{answer}' ({state}): {calls}"
                      + ("" if ok else f"  <- said {follow.choices[0].message.content!r}"),
                      flush=True)
    print(f"\n{passed}/{total}")


if __name__ == "__main__":
    main()
