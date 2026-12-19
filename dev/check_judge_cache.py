"""Does a short side request (a self-check judge call) evict LM Studio's prompt cache for the
main conversation? (WIP, docs/superpowers/plans/2026-12-19-self-check.md, option c.)

Replays a session log as the main conversation and times one-token completions:

    main (cold), then each round: main (warm)  ->  side request  ->  main again

If "main again" is about as fast as "main (warm)", the judge call is safe to make between
turns. If it's back near "main (cold)", it costs a full re-read on Tudor's next turn.

    .venv/bin/python dev/check_judge_cache.py LOG.jsonl [ROUNDS]
"""
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

import openai  # noqa: E402

from check_self_check import cases, schemas  # noqa: E402

SIDE = [{"role": "system", "content": "You check a voice assistant's replies. Answer in JSON."},
        {"role": "user", "content": 'Tudor said: "put it on loop". Calls: none. Reply: "I can\'t '
         'set a loop." Is the reply unbacked? {"unbacked": bool}'}]


def timed(client, model, messages, tools=None) -> float:
    t = time.monotonic()
    client.chat.completions.create(model=model, messages=messages, max_tokens=1, temperature=0,
                                   reasoning_effort="none", **({"tools": tools} if tools else {}))
    return time.monotonic() - t


def main():
    log = Path(sys.argv[1])
    rounds = int(sys.argv[2]) if len(sys.argv) > 2 else 3
    client = openai.OpenAI(base_url=os.getenv("BASE_URL") or "http://127.0.0.1:1234/v1",
                           api_key=os.getenv("API_KEY") or "lm-studio", timeout=300)
    model = os.getenv("MODEL", "google/gemma-4-26b-a4b")
    system = (ROOT / os.getenv("PROMPT_FILE", "prompt.txt")).read_text()
    *_, (_, _, history, _) = cases(log, system)  # the whole session, as the last turn sees it
    main_msgs = history + [{"role": "user", "content": "what time is it"}]
    # a fresh first line, so nothing cached from an earlier run (or the probe) makes "cold" warm
    main_msgs[0] = {"role": "system", "content": f"[run {time.time():.0f}]\n{system}"}
    ts = schemas()
    print(f"main conversation: {len(main_msgs)} messages")
    print(f"main (cold): {timed(client, model, main_msgs, ts):5.2f}s  (a full read)")
    for r in range(rounds):
        warm = timed(client, model, main_msgs, ts)
        side = timed(client, model, SIDE)
        again = timed(client, model, main_msgs, ts)
        print(f"round {r}: warm {warm:5.2f}s  side {side:5.2f}s  main again {again:5.2f}s")


if __name__ == "__main__":
    main()
