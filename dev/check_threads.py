"""Live check: the loose-end pass (appy_memory/threads.py, Appy 4.4 PR 4) on a copy of the desk.

Runs the real pass with the LLM in .env over a desk directory (a clone: `git clone
macmini:appy-desk /tmp/desk-copy`; the pass only reads it), prints every thread it found, and
checks the 12 Dec expectations: Fifi's drift is open, her fall isn't (settled the same day), Dummy's "hearing and glare"
task reads maybe-done. Nothing is invented by construction (unmatched lines are dropped); the
check counts how many the model offered that didn't match, to see how often it paraphrases.

    .venv/bin/python dev/check_threads.py DESK_DIR [runs, default 1]
"""
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv

from appy_memory import threads as th
from appy_memory.desk import Desk
from appy_memory.llm import LLM

# (what, project, pattern on the line, status wanted)
EXPECT = [
    ("Fifi drifting to the side", "fifi", r"drive a bit to the side|software fix", "open"),
    # the fall was settled the same day ("Health check passed; no damage"): not a loose end
    ("Fifi's fall (settled), not open", "fifi", r"fell off the table", "missing"),
    ("Dummy hearing/glare task, mostly resolved", "dummy", r"hearing and glare", "maybe_done"),
]


class Counting:
    """The LLM, counting OPEN/DONE? lines the parser then threw away."""

    def __init__(self, llm):
        self.llm, self.offered = llm, 0

    def chat(self, messages, **kw):
        answer, tokens = self.llm.chat(messages, **kw)
        self.offered += sum(1 for line in answer.splitlines()  # not a task repeated as OPEN
                            if re.match(r"\s*(OPEN|DONE\?)\s*\|", line, re.I)
                            and not re.match(r"\s*OPEN\s*\|\s*t-[0-9a-f]{4}\b", line, re.I))
        return answer, tokens


def main() -> None:
    load_dotenv(ROOT / ".env")
    desk_dir = Path(sys.argv[1])
    runs = int(sys.argv[2]) if len(sys.argv) > 2 else 1
    llm = LLM(os.environ["BASE_URL"], os.environ.get("MODEL") or "google/gemma-4-26b-a4b",
              api_key=os.getenv("API_KEY", "").strip())
    passed = total = 0
    for run in range(runs):
        counting = Counting(llm)
        with tempfile.TemporaryDirectory() as tmp:
            t = th.Threads(Desk(desk_dir), counting, Path(tmp) / "threads.json",
                           idle_seconds=0, last_activity=lambda: 0.0)
            t.run_once()
            found = t.threads()
        kept = [x for x in found if not x["source"].startswith("task:")]
        dropped = counting.offered - len(kept) - sum(1 for x in found if x["evidence"])
        print(f"\n--- run {run + 1}: {len(found)} threads ({len(kept)} from notes/journal; "
              f"~{max(dropped, 0)} offered lines didn't match and were dropped)")
        for x in found:
            extra = f"  <- {x['evidence']}" if x["evidence"] else ""
            print(f"  [{x['status']:10}] {x['project']:8} {x['source'][:12]:12} {x['line'][:90]}{extra}")
        for what, project, pattern, status in EXPECT:
            hit = [x for x in found if x["project"] == project and re.search(pattern, x["line"], re.I)]
            got = hit[0]["status"] if hit else "missing"
            ok = got == status
            total += 1
            passed += ok
            print(f"{'PASS' if ok else 'FAIL'} {what}: {got}")
    print(f"\n{passed}/{total}")


if __name__ == "__main__":
    main()
