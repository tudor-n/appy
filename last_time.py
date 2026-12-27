"""Where the last session ended, from its own log: what he and Appy said last. The Mac's notes get
the facts out of a session, but not that it stopped halfway through something (Dec 2026: every
start was a blank page). APPY_LAST_TIME=0 leaves it out.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from pathlib import Path

LINES = 6           # the last things said, his and Appy's
LINE_CHARS = 160
LOOK_BACK = 12      # logs: many runs are only a launch, nobody said a word
OLD = timedelta(days=7)


def _said(path: Path) -> list[tuple[datetime, str, str]]:
    """(when, who, what) of a log, only the exchanges he started: not what Appy said unasked."""
    out, his = [], False
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            e = json.loads(line)
            if e["type"] == "user":
                his = e.get("source") != "presence"
            if his and e["type"] in ("user", "assistant") and (text := " ".join(e["text"].split())):
                out.append((datetime.fromisoformat(e["ts"]), "Tudor" if e["type"] == "user" else "you", text))
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    return out


def _when(then: datetime, now: datetime) -> str:
    days = (now.date() - then.date()).days
    day = "today" if days == 0 else "yesterday" if days == 1 else f"{days} days ago"
    return f"{day} at {then:%H:%M}"


def block(logs_dir: Path, now: datetime, current: Path | None = None, env=os.environ) -> str:
    """For the prompt's facts; "" with nothing to go on (never raises: it's a nicety)."""
    if env.get("APPY_LAST_TIME", "1").strip() == "0":
        return ""
    try:
        logs = sorted((p for p in Path(logs_dir).glob("*.jsonl") if p != current), reverse=True)
        for path in logs[:LOOK_BACK]:
            said = _said(path)
            if not any(who == "Tudor" for _, who, _ in said):
                continue
            then = said[-1][0]
            if now - then > OLD:
                return ""
            lines = [f"- {who}: {t if len(t) <= LINE_CHARS else t[:LINE_CHARS].rsplit(' ', 1)[0] + '…'}"
                     for _, who, t in said[-LINES:]]
            return (f"Your last conversation with Tudor ended {_when(then, now)}. The last things said:\n"
                    + "\n".join(lines)
                    + "\nThat's over: use it to know what he means or where you two left off, not as how "
                      "things are now, and don't repeat it to him.")
    except Exception as exc:
        print(f"[last time] {type(exc).__name__}: {exc}")
    return ""
