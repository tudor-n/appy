"""How Appy did each week, from his own logs: numbers to tell whether an update helped.

    .venv/bin/python dev/weekly.py [--weeks N] [--logs DIR]

Reads only; prints no words of anyone's. Per ISO week:

  first word    seconds from launch to his first word (median; from jv4.8, `launch` lines)
  answer        seconds from Tudor's line to the first full reply (median and the slowest tenth)
  false claims  said he did something with no call behind it, per 100 answers
                since the logs have that check (claims.py, 23 Dec 2026)
  failed calls  tool calls that came back with an error, per 100 calls
  unasked/h     lines he started himself, per hour with a talk in it; answered: how many of them
                Tudor said something to within two minutes
  byes, hellos  goodbyes and greetings a day
  bugs          "that was a bug" (bug_report.py)
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import bug_report  # noqa: E402
from session_log import default_logs_dir  # noqa: E402

ANSWERED_S = 120
BYE = re.compile(r"^\[presence\][^.]*\b(?:walked out|left|leaving|heading out)\b", re.I)
HELLO = re.compile(r"^\[presence\][^.]*\b(?:came back|is back|just walked in|came in|just started up)\b", re.I)


class Week:
    def __init__(self):
        self.first, self.waits = [], []
        self.answers = self.calls = self.failed = self.claims = self.judged = 0
        self.unasked = self.answered = self.byes = self.hellos = self.bugs = 0
        self.hours, self.days = set(), set()


def read(path: Path) -> list[dict]:
    out = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            e = json.loads(line)
            e["at"] = datetime.fromisoformat(e["ts"])
            out.append(e)
        except (ValueError, KeyError, TypeError):
            continue
    return out


def tally(events: list[dict], weeks: dict, checked: bool = False) -> bool:
    """Adds a session to its weeks; whether its claims were checked (`checked`: the one before's)."""
    asked = None    # when Tudor's line came, until something is said back
    alone = None    # when Appy last said something unasked, until he answers
    prompted = False
    for e in events:
        year, number, _ = e["at"].isocalendar()
        w, kind = weeks[(year, number)], e["type"]
        if kind == "launch":
            w.first.append(float(e.get("first_word_s") or 0))
        elif kind == "claim":
            checked = True
            w.claims += bool(e.get("unbacked"))
        elif kind == "tool_result":
            w.calls += 1
            w.failed += str(e.get("result", "")).lstrip().startswith('{"error"')
        elif kind == "user" and e.get("source") == "presence":
            asked, prompted = None, True
            w.byes += bool(BYE.search(e["text"]))
            w.hellos += bool(HELLO.search(e["text"]))
        elif kind == "user":
            w.days.add(e["at"].date())
            w.hours.add((e["at"].date(), e["at"].hour))
            w.bugs += bug_report.reported(e["text"]) is not None
            if alone is not None and (e["at"] - alone).total_seconds() <= ANSWERED_S:
                w.answered += 1
            asked, alone, prompted = e["at"], None, False
        elif kind == "assistant" and prompted:
            w.unasked += 1
            alone, prompted = e["at"], False
        elif kind == "assistant" and asked is not None:
            w.answers += 1
            w.judged += checked
            w.waits.append((e["at"] - asked).total_seconds())
            asked = None
    return checked


def _per(n: int, of: int, each: int = 100) -> str:
    return f"{n / of * each:.1f}" if of else "-"


def _tenth(values: list[float]) -> str:
    return f"{sorted(values)[int(len(values) * 0.9)]:.1f}" if values else "-"


def row(key: tuple[int, int], w: Week) -> list[str]:
    return [f"{key[0]}-W{key[1]:02}", str(w.answers),
            f"{statistics.median(w.first):.1f}" if w.first else "-",
            f"{statistics.median(w.waits):.1f}" if w.waits else "-", _tenth(w.waits),
            _per(w.claims, w.judged), _per(w.failed, w.calls),
            _per(w.unasked, len(w.hours), 1), f"{_per(w.answered, w.unasked)}%" if w.unasked else "-",
            _per(w.byes, len(w.days), 1), _per(w.hellos, len(w.days), 1), str(w.bugs)]


HEAD = ["week", "answers", "first word", "answer", "slowest 10%", "false claims", "failed calls",
        "unasked/h", "answered", "byes/day", "hellos/day", "bugs"]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--logs", type=Path, default=default_logs_dir())
    ap.add_argument("--weeks", type=int, default=6)
    args = ap.parse_args()
    weeks: dict = defaultdict(Week)
    checked = False
    for path in sorted(args.logs.expanduser().glob("*.jsonl")):
        checked = tally(read(path), weeks, checked)
    rows = [HEAD] + [row(k, weeks[k]) for k in sorted(weeks) if weeks[k].answers][-args.weeks:]
    wide = [max(len(r[i]) for r in rows) for i in range(len(HEAD))]
    for r in rows:
        print("  ".join(c.rjust(n) for c, n in zip(r, wide)))


if __name__ == "__main__":
    main()
