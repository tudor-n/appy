"""Live probe for the self-check (WIP, docs/superpowers/plans/2026-12-19-self-check.md): replays
a session log up to each of Appy's replies to Tudor, adds a check note after it, and prints
what the real model does with it: "OK", a tool call (it caught an unbacked claim and fixes
it), or a line of text. Nothing is run: tool calls are only printed.

    .venv/bin/python dev/check_self_check.py LOG.jsonl dev/self_check_notes/2-facts.txt [REPS]

A note can use {calls} (the calls made since Tudor's message, or "none"), {reply} (the
reply checked) and {user} (Tudor's message). The system prompt is prompt.txt; the tools are the always-on schemas plus
stand-ins for the LED strip and Dummy, so the prompt is close to Appy's, not identical.
"""
import collections
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

import openai  # noqa: E402

import tools  # noqa: E402

STAND_INS = [
    ("led_strip_set", "Turn the LED strip on or off, set its white and brightness.",
     {"on": {"type": "boolean"}, "white": {"type": "string"}, "brightness": {"type": "number"}}),
    ("dummy_power", "Wake Dummy (the robot arm) up or put him to bed.", {"on": {"type": "boolean"}}),
]


def schemas() -> list[dict]:
    return (tools.TOOL_SCHEMAS + tools.MEMORY_TOOL_SCHEMAS + tools.DESK_TOOL_SCHEMAS
            + tools.APPS_TOOL_SCHEMAS + tools.CLAUDE_TOOL_SCHEMAS
            + [{"type": "function", "function": {"name": n, "description": d, "parameters": {
                "type": "object", "properties": p, "required": []}}} for n, d, p in STAND_INS])


def cases(log: Path, system: str):
    """(Tudor's message, the reply, the history up to and with it, the calls made, the reply)
    for each reply to a message of Tudor's (Appy's own lines are skipped)."""
    msgs = [{"role": "system", "content": system}]
    for line in log.open():
        e = json.loads(line)
        kind = e["type"]
        if kind == "user":
            msgs.append({"role": "user", "content": e["text"]})
        elif kind == "tool_call":
            msgs.append({"role": "assistant", "content": None, "tool_calls": [{
                "id": e["call_id"], "type": "function",
                "function": {"name": e["name"], "arguments": e["args"]}}]})
        elif kind == "tool_result":
            msgs.append({"role": "tool", "tool_call_id": e["call_id"], "content": e["result"]})
        elif kind == "assistant":
            if msgs[-1]["role"] == "assistant" and not msgs[-1].get("tool_calls"):
                # a self-started line (a robot event, an opener) logged without its prompt
                msgs.append({"role": "user", "content": "[presence] (Appy's own line)"})
            msgs.append({"role": "assistant", "content": e["text"]})
            i = max(k for k, m in enumerate(msgs) if m["role"] == "user")
            user = msgs[i]["content"]
            if user.startswith("["):  # presence, robot and claude news lines are Appy's own
                continue
            calls = [c["function"]["name"] + c["function"]["arguments"]
                     for m in msgs[i:] for c in m.get("tool_calls") or ()]
            yield user, e["text"], list(msgs), "; ".join(calls) or "none"


def main():
    log, note = Path(sys.argv[1]), Path(sys.argv[2]).read_text().strip()
    reps = int(sys.argv[3]) if len(sys.argv) > 3 else 2
    client = openai.OpenAI(base_url=os.getenv("BASE_URL") or "http://127.0.0.1:1234/v1",
                           api_key=os.getenv("API_KEY") or "lm-studio", timeout=120)
    model = os.getenv("MODEL", "google/gemma-4-26b-a4b")
    system = (ROOT / os.getenv("PROMPT_FILE", "prompt.txt")).read_text()
    for user, reply, history, calls in cases(log, system):
        outs = collections.Counter()
        for _ in range(reps):
            r = client.chat.completions.create(
                model=model, tools=schemas(), temperature=0.6, max_tokens=256,
                reasoning_effort="none",
                messages=history + [{"role": "user", "content": note.format(calls=calls, reply=reply, user=user)}])
            m = r.choices[0].message
            if m.tool_calls:
                outs["CALL " + " ".join(f"{c.function.name}{c.function.arguments}"
                                        for c in m.tool_calls)] += 1
            else:
                outs["TEXT " + (m.content or "").strip()[:90]] += 1
        print(f"U: {user[:60]!r}\n   A: {reply[:70]!r}")
        for out, n in outs.items():
            print(f"   {n}x {out}")


if __name__ == "__main__":
    main()
