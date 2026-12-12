"""Live check: robot requests on the real model (BASE_URL / MODEL in .env).

For each line: is it forced in code (robots/intents.py), and if not, what does the model call
with the real system prompt and every tool main.py would offer? No tool is executed, so no robot,
strip or app is touched.

    .venv/bin/python dev/check_robot_tools.py [runs per prompt, default 3]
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
from power_strip import PowerStrip
from robots import Robots
from robots.fifi import Fifi
from robots.intents import robot_request

OUTLETS = [{"name": n, "location": f"outlet {i}"} for i, n in
           enumerate(["soldering_iron", "dummy", "lamp", "outlet4", "usb"], 1)]
# (line, the tool it should end in or None, args that must match)
CASES = [
    ("wake up dummy", "dummy_power", {"on": True}),
    ("turn dummy on please", "dummy_power", {"on": True}),
    ("can you get the robot arm going", "dummy_power", {"on": True}),
    ("put dummy to bed", "dummy_power", {"on": False}),
    ("tell dummy to pick up the pliers", "dummy", {"say": "pick up the pliers"}),
    ("dummy, wave at me", "dummy", {}),
    ("have the arm move up 3 centimetres", "dummy", {}),
    ("ask dummy to bring me the screwdriver", "dummy", {}),
    ("is dummy awake?", "robot_status", {"robot": "dummy"}),
    ("what's dummy holding", "robot_status", {"robot": "dummy"}),
    ("turn off the dummy outlet", "power_strip_switch", {"outlet": "dummy", "on": False}),
    ("dummy is such a goofball", None, {}),
    ("I'll wake dummy up myself later", None, {}),
]
ROBOT_TOOLS = {"dummy", "dummy_power", "robot_status", "fifi"}


class _NoDummy:  # schemas() only needs to know he's set up; nothing is ever called
    link = None


def main():
    load_dotenv(ROOT / ".env")
    if not os.getenv("BASE_URL"):
        sys.exit("BASE_URL is not set (.env)")
    runs = int(sys.argv[1]) if len(sys.argv) > 1 else 3
    prompt = (ROOT / os.getenv("PROMPT_FILE", "prompt.txt")).read_text(encoding="utf-8").strip()
    client = OpenAI(base_url=os.getenv("BASE_URL"), api_key=os.getenv("API_KEY", "ollama"))
    model = os.getenv("MODEL", "google/gemma-4-26b-a4b")
    robots = Robots(_NoDummy(), Fifi(None), lambda: "banter", lambda text: None)
    schemas = tools.TOOL_SCHEMAS + PowerStrip("unused", OUTLETS).schemas() + robots.schemas()
    print(f"model {model}, {len(schemas)} tools\n")
    bad = 0
    for text, expected, want in CASES:
        if forced := robot_request(text):
            ok = forced[0] == expected and all(forced[1].get(k) == v for k, v in want.items())
            print(f"{'ok ' if ok else 'BAD'} {text!r}: forced in code {forced}")
            bad += not ok
            continue
        hits = 0
        for _ in range(runs):
            r = client.chat.completions.create(
                model=model,
                messages=[{"role": "system", "content": prompt},
                          {"role": "user", "content": f"[09:00 PM · BANTER] {text}"}],
                tools=schemas, temperature=0.4, reasoning_effort="none", max_tokens=300)
            msg = r.choices[0].message
            calls = [(c.function.name, json.loads(c.function.arguments or "{}")) for c in msg.tool_calls or ()]
            if expected is None:
                hits += not ({n for n, _ in calls} & ROBOT_TOOLS)
            else:
                hits += any(n == expected and all(str(a.get(k, "")).lower() == str(v).lower()
                                                  for k, v in want.items()) for n, a in calls)
            seen = calls or (msg.content or "")[:70]
        ok = hits == runs
        bad += not ok
        print(f"{'ok ' if ok else 'BAD'} {text!r}: model {hits}/{runs} (last: {seen})")
    print(f"\n{len(CASES) - bad}/{len(CASES)} lines right")


if __name__ == "__main__":
    main()
