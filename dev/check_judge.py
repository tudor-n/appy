"""Live probe for the self-check as a separate judge call (WIP, option c in
docs/superpowers/plans/2026-12-19-self-check.md). For each of Appy's replies to Tudor in a
session log, it asks the model in a fresh, short context (no Appy prompt, no history):
Tudor's message, this turn's calls with their results, the reply, and each tool's description. The
answer is JSON: {"why": …, "unbacked": bool, "claim": the unbacked words or null}; "why" comes
first because answering without it flagged honest replies (the dislike skip). It doesn't pick the
fix: in the agent, a flagged reply goes back to the main model (cached, with every tool) to
make the call or correct itself. Nothing is run.

    .venv/bin/python dev/check_judge.py LOG.jsonl [REPS]

Prints every unbacked verdict, and a count of OK ones, so false alarms are easy to see.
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

from check_self_check import cases, schemas  # noqa: E402

JUDGE = """You check a voice assistant's reply against what its tools actually did. The \
assistant is Appy; the person is Tudor. A reply is unbacked if it:
- says something is done, set, saved, playing, on or off, or promises to do or keep doing \
something, when none of this turn's calls did it;
- says it can't do something one of its tools does;
- agrees with Tudor's correction ("you're right") without a call that does what he asked.
Chat, opinions, answers and things the calls did do are fine. Read each result in full: whatever it \
reports done (a "skipped": true, a "playing" title) backs the claim. When unsure, it's fine.

Appy's tools:
{tools}

Answer with JSON only, "why" first: {{"why": one short sentence, "unbacked": true or false, \
"claim": the unbacked words from the reply, or null}}"""


def tool_lines() -> str:
    out = []
    for s in schemas():
        f = s["function"]
        desc = " ".join(f["description"].split()).rstrip(".")  # in full: "…and skips it" matters
        enums = [f"{k}: {'|'.join(v['enum'])}" for k, v in f["parameters"]["properties"].items()
                 if "enum" in v]
        out.append(f"- {f['name']}: {desc}" + (f" ({'; '.join(enums)})" if enums else ""))
    return "\n".join(out)


def turn_calls(history: list[dict]) -> str:
    """This turn's calls with their results, one line each, or "none"."""
    i = max(k for k, m in enumerate(history) if m["role"] == "user")
    results = {m["tool_call_id"]: m["content"] for m in history[i:] if m["role"] == "tool"}
    lines = [f'{c["function"]["name"]}{c["function"]["arguments"]} -> '
             f'{(results.get(c["id"]) or "")[:800]}'
             for m in history[i:] for c in m.get("tool_calls") or ()]
    return "\n".join(lines) or "none"


def main():
    log = Path(sys.argv[1])
    reps = int(sys.argv[2]) if len(sys.argv) > 2 else 2
    client = openai.OpenAI(base_url=os.getenv("BASE_URL") or "http://127.0.0.1:1234/v1",
                           api_key=os.getenv("API_KEY") or "lm-studio", timeout=120)
    model = os.getenv("MODEL", "google/gemma-4-26b-a4b")
    system = JUDGE.format(tools=tool_lines())
    ok = 0
    for user, reply, history, _ in cases(log, ""):
        calls = turn_calls(history)
        outs = collections.Counter()
        for _ in range(reps):
            r = client.chat.completions.create(
                model=model, temperature=0.2, max_tokens=250, reasoning_effort="none",
                messages=[{"role": "system", "content": system}, {"role": "user", "content":
                          f'Tudor said: "{user}"\nCalls this turn:\n{calls}\nReply: "{reply}"'}])
            text = (r.choices[0].message.content or "").strip().strip("`").removeprefix("json")
            try:
                v = json.loads(text)
                outs["OK" if not v.get("unbacked") else f"UNBACKED {v.get('claim')!r}  why: {v.get('why')}"] += 1
            except (json.JSONDecodeError, AttributeError):
                outs["BAD " + text[:80]] += 1
        if set(outs) == {"OK"}:
            ok += 1
            continue
        print(f"U: {user[:60]!r}\n   A: {reply[:90]!r}\n   calls: {calls[:160]!r}")
        for out, n in outs.items():
            print(f"   {n}x {out}")
    print(f"\n{ok} replies judged OK every time")


if __name__ == "__main__":
    main()
