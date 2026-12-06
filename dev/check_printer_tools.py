"""Live check: does the model call the 3D printer tools when (and only when) it should?

Sends a few prompts to the LLM in .env (BASE_URL / MODEL) with the real system prompt and the
tool schemas main.py would send (the power strip's too, so "the lamp" has somewhere else to
go), and prints which tools each run called. The tools are never executed: the printer isn't
connected or touched.

    .venv/bin/python dev/check_printer_tools.py [runs per prompt, default 3]
"""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv
from openai import OpenAI

import tools
from power_strip import PowerStrip
from printer import Printer, Told

OUTLETS = [
    {"name": "soldering_iron", "location": "outlet 1 (closest to the USB ports): the soldering iron, at the workbench"},
    {"name": "dummy", "location": "outlet 2"},
    {"name": "lamp", "location": "outlet 3"},
    {"name": "outlet4", "location": "outlet 4"},
    {"name": "usb", "location": "all USB-A + USB-C ports (one switch)"},
]
# (prompt, expected tool or None, expected arguments)
CASES = [
    ("turn on the printer light", "printer_light", {"on": True}),
    ("light up the printer", "printer_light", {"on": True}),
    ("turn the printer's light off", "printer_light", {"on": False}),
    ("is the print done?", "printer_status", {}),
    ("how's the print going", "printer_status", {}),
    ("what's the 3D printer printing right now?", "printer_status", {}),
    ("turn on the lamp", "power_strip_switch", {"outlet": "lamp", "on": True}),
    ("I just started a print", None, {}),
]
NOT_FOR = {"turn on the lamp": "printer_light"}  # a call that must never come for that prompt
PRINTER_TOOLS = {"printer_status", "printer_light"}


def main():
    load_dotenv(ROOT / ".env")
    if not os.getenv("BASE_URL"):  # never fall back to the OpenAI client's default host
        sys.exit("BASE_URL is not set (.env)")
    runs = int(sys.argv[1]) if len(sys.argv) > 1 else 3
    prompt = (ROOT / os.getenv("PROMPT_FILE", "prompt.txt")).read_text(encoding="utf-8").strip()
    client = OpenAI(base_url=os.getenv("BASE_URL"), api_key=os.getenv("API_KEY", "ollama"))
    model = os.getenv("MODEL", "google/gemma-4-26b-a4b")
    with tempfile.TemporaryDirectory() as tmp:  # never started: no connection
        printer = Printer("unused", "unused", "unused", Told(Path(tmp) / "told.json"))
        schemas = tools.TOOL_SCHEMAS + PowerStrip("unused", OUTLETS).schemas() + printer.schemas()
    print(f"model {model}, {len(schemas)} tools\n")

    all_ok = True
    for text, expected, want in CASES:
        hits = 0
        print(f"> {text}   (expect {expected or 'no printer call'} {want or ''})")
        for _ in range(runs):
            r = client.chat.completions.create(
                model=model,
                messages=[{"role": "system", "content": prompt},
                          {"role": "user", "content": f"[03:00 PM · BANTER] {text}"}],
                tools=schemas, temperature=0.4, reasoning_effort="none", max_tokens=300,
            )
            msg = r.choices[0].message
            calls = [(c.function.name, c.function.arguments) for c in msg.tool_calls or ()]
            print(f"    {calls or '(no call) ' + (msg.content or '')[:80]!s}")
            names = {name for name, _ in calls}
            if expected is None:
                ok = not names & PRINTER_TOOLS
            else:
                ok = any(name == expected and _matches(args, want) for name, args in calls)
            if NOT_FOR.get(text) in names:
                ok = False
            hits += ok
        need = runs if expected is None or text in NOT_FOR else -(-2 * runs // 3)
        passed = hits >= need
        all_ok &= passed
        print(f"    {'PASS' if passed else 'FAIL'} {hits}/{runs}\n")
    print("ALL PASS" if all_ok else "SOME FAILED")
    return 0 if all_ok else 1


def _matches(arguments: str, want: dict) -> bool:
    try:
        args = json.loads(arguments or "{}")
    except json.JSONDecodeError:
        return False
    return all(str(args.get(k)).lower() == str(v).lower() for k, v in want.items())


if __name__ == "__main__":
    sys.exit(main())
