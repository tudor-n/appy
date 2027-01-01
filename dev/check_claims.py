"""claims.py's judge against replies it already judged live: does it still flag the same ones, and
which tool does it name? Makes no call and runs nothing of Appy's; only asks the model.

    .venv/bin/python dev/check_claims.py LOG.jsonl [LOG.jsonl ...]
"""
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "dev")]

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")
import openai  # noqa: E402

from check_self_check import schemas  # noqa: E402
from claims import MAX_TOKENS, Judge  # noqa: E402
from taste.llm import JsonLLM  # noqa: E402

client = openai.OpenAI(base_url=os.getenv("BASE_URL") or "http://127.0.0.1:1234/v1",
                       api_key=os.getenv("API_KEY") or "lm-studio", timeout=60, max_retries=0)
judge = Judge(JsonLLM(client, os.getenv("MODEL", "google/gemma-4-26b-a4b"), max_tokens=MAX_TOKENS), schemas())
same = total = 0
for path in sys.argv[1:]:
    before = ""
    for e in map(json.loads, open(path)):
        if e["type"] == "claim" and e.get("unbacked") is not None:
            t = time.monotonic()
            got = judge(e["user"], e["reply"], before) or {}
            total, same = total + 1, same + (got.get("unbacked") == e["unbacked"])
            print(f"{'  ' if got.get('unbacked') == e['unbacked'] else '! '}{e['unbacked']!s:5} -> "
                  f"{got.get('unbacked')!s:5} {got.get('tool', '')!r:20} {time.monotonic() - t:.1f}s  "
                  f"{e['user'][:44]!r} / {e['reply'][:60]!r}")
        elif e["type"] == "assistant":
            before = e["text"]
print(f"{same} of {total} as before")
