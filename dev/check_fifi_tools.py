"""Live check: what Tudor says about Fifi, on the real model (BASE_URL / MODEL in .env).

With the real prompt and every tool main.py would offer: does he note what goes in and out of her,
look when asked how she is, and leave her alone otherwise? No tool is executed, so Fifi isn't touched.

    .venv/bin/python dev/check_fifi_tools.py [runs per line, default 5]

Passes when every line is right in at least 4 of 5 runs, and the "no" lines in all of them.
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
from dev.check_robot_tools import OUTLETS, _NoDummy
from power_strip import PowerStrip
from robots import Robots
from robots.fifi import Fifi
from robots.link import RobotLink

STATUS = ("robot_status", {"robot": "fifi"})


def load(put_in=(), took_out=()):
    """Each item: a word that must be in the one name at its place."""
    return "fifi_load", {"put_in": put_in, "took_out": took_out}


# (line, the call it should end in, or None: no robot tool)
CASES = [
    ("I put my water in Fifi", load(["water"])),
    ("just dropped a Cola and the small screwdriver into Fifi", load(["cola", "screwdriver"])),
    ("I took the cola out of Fifi", load((), ["cola"])),
    ("grabbed my hat from Fifi and put some chips in", load(["chips"], ["hat"])),
    ("I took everything out of Fifi", load((), ["everything"])),
    ("I emptied Fifi, so nothing's left in her", load((), ["everything"])),
    ("what's in Fifi?", STATUS),
    ("how's Fifi's battery?", STATUS),
    ("does Fifi need charging", STATUS),
    ("I put a new battery in Fifi", None),
    ("I should put some snacks in Fifi later", None),
    ("Fifi is adorable", None),
    ("is dummy awake?", ("robot_status", {"robot": "dummy"})),
]
PROJECTS = [{"slug": s, "title": s.title()} for s in ("dummy", "appy", "fifi", "workbench")]
ROBOT_TOOLS = {"dummy", "dummy_power", "robot_status", "fifi", "fifi_load"}


def right(call, want) -> bool:
    if want is None or call is None:
        return call is None and want is None
    name, args = call
    if name != want[0]:
        return False
    if name != "fifi_load":
        return all(args.get(k) == v for k, v in want[1].items())
    for key, words in want[1].items():
        got = args.get(key) or []
        if len(got) != len(words) or not all(w in str(g).lower() for w, g in zip(words, got)):
            return False
    return True


def main():
    load_dotenv(ROOT / ".env")
    if not os.getenv("BASE_URL"):
        sys.exit("BASE_URL is not set (.env)")
    runs = int(sys.argv[1]) if len(sys.argv) > 1 else 5
    prompt = (ROOT / os.getenv("PROMPT_FILE", "prompt.txt")).read_text(encoding="utf-8").strip()
    client = OpenAI(base_url=os.getenv("BASE_URL"), api_key=os.getenv("API_KEY", "ollama"))
    model = os.getenv("MODEL", "google/gemma-4-26b-a4b")
    robots = Robots(_NoDummy(), Fifi(RobotLink("fifi", "http://127.0.0.1:9")), lambda: "banter", lambda text: None)
    tools.set_robots(robots)
    tools.set_desk_projects(PROJECTS)  # Fifi is a project on his desk too: a load isn't a note for it
    schemas = (tools.TOOL_SCHEMAS + tools.DESK_TOOL_SCHEMAS + PowerStrip("unused", OUTLETS).schemas()
               + tools.TABLET_TOOL_SCHEMAS + tools.APPS_TOOL_SCHEMAS + robots.schemas())
    print(f"model {model}, {len(schemas)} tools\n")
    bad = 0
    for text, want in CASES:
        if forced := tools.forced_call(text, frozenset()):
            calls = [(forced.name, forced.fallback_args or {})] * runs
        else:
            calls = []
            for _ in range(runs):
                r = client.chat.completions.create(
                    model=model, tools=schemas, temperature=0.4, reasoning_effort="none", max_tokens=300,
                    messages=[{"role": "system", "content": prompt},
                              {"role": "user", "content": f"[09:00 PM · BANTER] {text}"}])
                made = [(c.function.name, json.loads(c.function.arguments or "{}"))
                        for c in r.choices[0].message.tool_calls or [] if c.function.name in ROBOT_TOOLS]
                calls.append(made[0] if len(made) == 1 else ("several", {"calls": made}) if made else None)
        hits = sum(right(c, want) for c in calls)
        ok = hits == runs if want is None else hits >= runs * 0.8
        bad += not ok
        wrong = next((c for c in calls if not right(c, want)), "")
        print(f"{'ok ' if ok else 'BAD'} {hits}/{runs} {'forced ' if forced else ''}{text!r}"
              + (f"  e.g. {wrong}" if hits < runs else ""))
    print(f"\n{bad} bad" if bad else "\nall good")
    sys.exit(bool(bad))


if __name__ == "__main__":
    main()
