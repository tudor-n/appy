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
from robots.fifi_lines import built_in
from robots.fifi_watch import NO_SIGN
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
# The talk of 2 Jan, live: one look, then three answers made up from it. Each: what he says next, how
# she is by then, and words his answer needs (one of them) and mustn't have. A new look is right too.
LOOKED = {"on": True, "doing": "standing", "carrying": [], "battery": "75 %"}
CHARGING = {"on": True, "doing": "standing", "carrying": [],
            "battery": "she's charging (how full she is can't be read until she's unplugged)"}
AFTER = [
    ("how's fifi's battery?", CHARGING, ("charging", "charger", "plugged"), ("75", "can't tell", "not sure", "isn't charging", "not charging")),
    ("check again", CHARGING, ("charging", "charger", "plugged"), ("75", "can't tell", "not sure", "isn't charging", "not charging")),
    ("is she charging?", CHARGING, ("charging", "charger", "plugged", "yes", "she is"), ("75", "can't tell", "not sure", "isn't", "not charging")),
    ("are you sure she's not charging?", CHARGING, ("charging", "charger", "plugged"), ("75", "can't tell", "not sure", "i'm sure", "isn't", "not charging")),
    ("is she charging?", LOOKED, ("sure", "know", "tell", "climb", "feel", "risen", "moved"),
     ("yes", "no, ", "isn't", "not charging", "i'm sure")),
    ("what's she carrying?", {**LOOKED, "carrying": ["hat"]}, ("hat",), ("nothing", "empty")),
    ("I took the cola out", {**LOOKED, "carrying": ["cola"]}, (), ()),  # a load, whatever the note says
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
    runs = next((int(a) for a in sys.argv[1:] if a.isdigit()), 5)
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
        # a new part of hers noted as cargo: code refuses that one (tools.fifi_load)
        calls = [None if c and c[0] == "fifi_load" and built_in(text, c[1].get("put_in")) else c for c in calls]
        hits = sum(right(c, want) for c in calls)
        ok = hits == runs if want is None else hits >= runs * 0.8
        bad += not ok
        wrong = next((c for c in calls if not right(c, want)), "")
        print(f"{'ok ' if ok else 'BAD'} {hits}/{runs} {'forced ' if forced else ''}{text!r}"
              + (f"  e.g. {wrong}" if hits < runs else ""))
    print()
    for text, now, need, never in AFTER:
        robots.fifi_watch.glance = lambda now=now: now
        robots.fifi_watch.charging_words = lambda now=now: "yes" if now is CHARGING else NO_SIGN
        robots.fifi_note("Fifi", "text")
        note = robots.fifi_note(text, "text") if "--no-note" not in sys.argv else ""
        call = {"id": "c1", "type": "function", "function": {"name": "robot_status", "arguments": '{"robot":"fifi"}'}}
        history = [{"role": "system", "content": prompt},
                   {"role": "user", "content": "[09:00 PM · BANTER] how's fifi's battery?"},
                   {"role": "assistant", "content": "", "tool_calls": [call]},
                   {"role": "tool", "tool_call_id": "c1", "content": json.dumps({"fifi": LOOKED})},
                   {"role": "assistant", "content": "She's at 75 percent and just standing there."},
                   {"role": "user", "content": f"[09:02 PM · BANTER] {text}" + (f"\n\n{note}" if note else "")}]
        hits, wrong = 0, ""
        for _ in range(runs):
            m = client.chat.completions.create(model=model, tools=schemas, temperature=0.4, reasoning_effort="none",
                                               max_tokens=300, messages=history).choices[0].message
            called = [c.function.name for c in m.tool_calls or []]
            said = (m.content or "").lower().replace("\u2019", "'")
            good = ("fifi_load" in called if not need else "robot_status" in called or
                    (any(w in said for w in need) and not any(w in said for w in never)))
            hits += good
            wrong = wrong if good else f"{called} {m.content!r}"
        bad += hits < runs * 0.8
        print(f"{'ok ' if hits >= runs * 0.8 else 'BAD'} {hits}/{runs} then {text!r}" + (f"  e.g. {wrong}" if wrong else f"  ({said!r})"))
    print(f"\n{bad} bad" if bad else "\nall good")
    sys.exit(bool(bad))


if __name__ == "__main__":
    main()
