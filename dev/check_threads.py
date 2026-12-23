"""Live check: the loose-end pass (appy_memory/threads.py, Appy 4.4 PR 4) on a copy of the desk.

Also prints every settled line with what settled it, and the pairs the check refused, to read by
hand; --releases takes a
WHATS_NEW.md as evidence for Appy's own projects, as the laptop sends it.

Runs the real pass with the LLM in .env over a desk directory (a clone: `git clone
macmini:appy-desk /tmp/desk-copy`; the pass only reads it), prints every thread it found, and
checks the 12 Dec expectations: Fifi's drift is open, her fall isn't (settled the same day), Dummy's "hearing and glare"
task reads maybe-done. Nothing is invented by construction (unmatched lines are dropped); the
check counts how many the model offered that didn't match, to see how often it paraphrases.

    .venv/bin/python dev/check_threads.py DESK_DIR [runs, default 1] [--releases WHATS_NEW.md]
"""
import argparse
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
    """The LLM, counting the OPEN/DONE? and SETTLED lines it offered, and its failures."""

    def __init__(self, llm):
        self.llm, self.offered, self.offered_settled, self.failed = llm, 0, 0, 0
        self.checked = []  # (verdict, "NOTE: ...\nLATER: ...")

    def chat(self, messages, **kw):
        try:
            answer, tokens = self.llm.chat(messages, **kw)
        except Exception:
            self.failed += 1
            raise
        if messages[0]["content"] == th.VERDICT_PROMPT:
            self.checked.append((th.parse_verdict(answer) or "none", messages[-1]["content"]))
            return answer, tokens
        if messages[0]["content"] == th.SETTLED_PROMPT:
            self.offered_settled += sum(1 for line in answer.splitlines() if "|" in line)
            return answer, tokens
        self.offered += sum(1 for line in answer.splitlines()  # not a task repeated as OPEN
                            if re.match(r"\s*(OPEN|DONE\?)\s*\|", line, re.I)
                            and not re.match(r"\s*OPEN\s*\|\s*t-[0-9a-f]{4}\b", line, re.I))
        return answer, tokens


def main() -> None:
    load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser()
    parser.add_argument("desk_dir", type=Path)
    parser.add_argument("runs", type=int, nargs="?", default=1)
    parser.add_argument("--releases", type=Path, help="a WHATS_NEW.md")
    args = parser.parse_args()
    desk_dir, runs = args.desk_dir, args.runs
    notes = args.releases.read_text(encoding="utf-8") if args.releases else ""
    if args.releases and not th.parse_releases(notes):
        sys.exit(f"no release notes in {args.releases}")
    llm = LLM(os.environ["BASE_URL"], os.environ.get("MODEL") or "google/gemma-4-26b-a4b",
              api_key=os.getenv("API_KEY", "").strip())
    passed = total = 0
    for run in range(runs):
        counting = Counting(llm)
        with tempfile.TemporaryDirectory() as tmp:
            t = th.Threads(Desk(desk_dir), counting, Path(tmp) / "threads.json",
                           idle_seconds=0, last_activity=lambda: 0.0)
            if notes:
                t.set_releases(th.parse_releases(notes)[0][0], notes)
            t.run_once()
            found, settled = t.threads(), t.settled()
        kept = [x for x in found if not x["source"].startswith("task:")]
        dropped = counting.offered - len(kept) - sum(1 for x in found if x["evidence"])
        print(f"\n--- run {run + 1}: {len(found)} threads ({len(kept)} from notes/journal; "
              f"~{max(dropped, 0)} offered lines didn't match or are settled)")
        for x in found:
            extra = f"  <- {x['evidence']}" if x["evidence"] else ""
            print(f"  [{x['status']:10}] {x['project']:8} {x['source'][:12]:12} {x['line'][:90]}{extra}")
        refused = [(verdict, pair) for verdict, pair in counting.checked if verdict != "SAME"]
        print(f"  {len(settled)} settled ({counting.offered_settled} pairs offered, "
              f"{len(counting.checked)} checked, {len(refused)} refused; "
              f"{counting.failed} calls failed)")
        for x in settled:
            print(f"  [settled   ] {x['project']:12} {x['source']:7} {x['line']}\n"
                  f"{'':15}<- {x['evidence_source']}: {x['evidence']}")
        for verdict, pair in refused:
            print(f"  [refused   ] {verdict}: " + pair.replace("\n", f"\n{'':15}"))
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
