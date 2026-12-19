"""Live probe: does Appy act instead of only talking? Replays a session log up to chosen
replies of Appy's and asks the real model for that reply again, as Appy would: same prompt,
same history (with the replies Appy really gave before, and this turn's calls and results up
to that point), every tool offered. Prints what it does each time: the calls it makes, or the
text it says with no call. Nothing is run.

    .venv/bin/python dev/check_reply.py LOG.jsonl REPS "put it on loop" "you can, i built" ...

Each extra argument picks the messages of Tudor's that contain it. Use it to compare a
prompt.txt or a tool description before and after a change (PROMPT_FILE picks the prompt).
"""
import collections
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

import openai  # noqa: E402

from check_self_check import cases, schemas  # noqa: E402


def main():
    log, reps, picks = Path(sys.argv[1]), int(sys.argv[2]), [a.lower() for a in sys.argv[3:]]
    client = openai.OpenAI(base_url=os.getenv("BASE_URL") or "http://127.0.0.1:1234/v1",
                           api_key=os.getenv("API_KEY") or "lm-studio", timeout=120)
    model = os.getenv("MODEL", "google/gemma-4-26b-a4b")
    temperature = float(os.getenv("TEMPERATURE", "0.4"))  # Appy's own default
    system = (ROOT / os.getenv("PROMPT_FILE", "prompt.txt")).read_text()
    for user, reply, history, calls in cases(log, system):
        if not any(p in user.lower() for p in picks):
            continue
        outs = collections.Counter()
        for _ in range(reps):
            m = client.chat.completions.create(
                model=model, tools=schemas(), temperature=temperature, max_tokens=200,
                reasoning_effort="none", messages=history[:-1]).choices[0].message
            if m.tool_calls:
                outs["CALL " + " ".join(f"{c.function.name}{c.function.arguments}"
                                        for c in m.tool_calls)] += 1
            else:
                outs["TEXT " + (m.content or "").strip()[:100]] += 1
        print(f"U: {user[:60]!r}  calls: {calls[:70]}\n   was: {reply[:80]!r}")
        for out, n in outs.most_common():
            print(f"   {n}x {out}")


if __name__ == "__main__":
    main()
