"""Live check: does the model call the LED strip tool with the right settings?

Sends a few prompts to the LLM in .env (BASE_URL / MODEL) with the real system prompt and
the tool schemas main.py would send, using sample outlet names, and prints which tools each
run called. The tools are never executed, so the strip isn't touched.

    .venv/bin/python dev/check_power_strip_tools.py [runs per prompt, default 3]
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
from led_strip import LedStrip
from power_strip import PowerStrip

OUTLETS = [
    {"name": "monitor", "location": "outlet 1 (closest to the USB ports)"},
    {"name": "lamp", "location": "outlet 2"},
    {"name": "soldering", "location": "outlet 3"},
    {"name": "outlet4", "location": "outlet 4 (far end from the USB ports)"},
    {"name": "usb", "location": "all USB-A + USB-C ports (one switch)"},
]
LED_INFO = {"default_white": "pure", "whites": ["warm", "soft", "neutral", "cool", "pure"],
            "colors": ["red", "orange", "yellow", "lime", "green", "teal", "cyan", "blue", "purple",
                       "magenta", "pink"]}
ABSENT, ANY = object(), object()
# (prompt, expected tool or None, expected arguments: ABSENT = must not be given, ANY = any value)
CASES = [
    ("turn on the LEDs", "led_strip_set", {"on": True, "white": ABSENT, "color": ABSENT, "brightness": ABSENT}),
    ("turn the led strip off", "led_strip_set", {"on": False}),
    ("make the LEDs blue", "led_strip_set", {"color": "blue"}),
    ("set the lights to a warm yellowish white", "led_strip_set", {"white": "warm", "color": ABSENT}),
    ("LEDs pure white, full brightness", "led_strip_set", {"white": "pure", "brightness": 100}),
    ("dim the LED strip to 20 percent", "led_strip_set", {"brightness": 20, "color": ABSENT, "white": ABSENT}),
    ("make the LED strip turquoise", "led_strip_set", {"color": ANY, "white": ABSENT}),
    ("make the LEDs a bit warmer", "led_strip_set", {"change": "warmer", "white": ABSENT}),
    ("what colour are the LEDs right now?", "led_strip_status", {}),
    ("turn on the lamp", "power_strip_switch", {"outlet": "lamp", "on": True}),
    ("I just switched the LEDs on myself", None, {}),
]
STRIP_TOOLS = {"led_strip_status", "led_strip_set"}


def main():
    load_dotenv(ROOT / ".env")
    if not os.getenv("BASE_URL"):  # never fall back to the OpenAI client's default host
        sys.exit("BASE_URL is not set (.env)")
    runs = int(sys.argv[1]) if len(sys.argv) > 1 else 3
    prompt = (ROOT / os.getenv("PROMPT_FILE", "prompt.txt")).read_text(encoding="utf-8").strip()
    client = OpenAI(base_url=os.getenv("BASE_URL"), api_key=os.getenv("API_KEY", "ollama"))
    model = os.getenv("MODEL", "google/gemma-4-26b-a4b")
    schemas = (tools.TOOL_SCHEMAS + PowerStrip("unused", OUTLETS).schemas()
               + LedStrip("unused", LED_INFO).schemas())
    print(f"model {model}, {len(schemas)} tools\n")

    all_ok = True
    for text, expected, want in CASES:
        hits = 0
        print(f"> {text}   (expect {expected or 'no strip call'} {want or ''})")
        for _ in range(runs):
            r = client.chat.completions.create(
                model=model,
                messages=[{"role": "system", "content": prompt},
                          {"role": "user", "content": f"[09:00 PM · BANTER] {text}"}],
                tools=schemas, temperature=0.4, reasoning_effort="none", max_tokens=300,
            )
            msg = r.choices[0].message
            calls = [(c.function.name, c.function.arguments) for c in msg.tool_calls or ()]
            print(f"    {calls or '(no call) ' + (msg.content or '')[:80]!s}")
            if expected is None:
                ok = not {name for name, _ in calls} & STRIP_TOOLS
            else:
                ok = any(name == expected and _matches(args, want) for name, args in calls)
            hits += ok
        need = runs if expected is None else -(-2 * runs // 3)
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
    for k, v in want.items():
        if v is ABSENT:
            if args.get(k) not in (None, ""):
                return False
        elif v is ANY:
            if args.get(k) in (None, ""):
                return False
        elif str(args.get(k)).lower() != str(v).lower():
            return False
    return True


if __name__ == "__main__":
    sys.exit(main())
