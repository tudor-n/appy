""""That was a bug": the last few minutes are kept in ~/.local/share/appy/bugs, as they are in the
session log, with what he said about it. Said in code, so it works when the model is what's broken.

Each one also starts a replay case (dev/replay.py): his line before it, to be filled in with what
should have happened. They quote him, so they stay on this computer, out of the public repo.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path

BUGS = Path("~/.local/share/appy/bugs")
MINUTES = 10
MAX_EVENTS = 120
_LEAD = r"(?:(?:hey|ok|okay|so|well|no|nah|yo|damn|bro|dude|and|appy|happy|apple|abby|sir)[\s,]+)*"
_REPORT = re.compile(
    rf"^{_LEAD}(?:"
    r"(?:that|this)(?:'s| is| was|'s definitely| was definitely| is definitely) (?:another |clearly )?an? bug"
    r"|(?:log|save|note|report|file|keep) (?:that|this|it)(?: down)? as an? bug"
    r"|(?:log|save|report|file) (?:an?|the|that|this) bug|bug report"
    r")\b(?P<rest>.*)$", re.I | re.S)
# "that's a bug in fifi's code", "is that a bug in the firmware": about his own work
_ELSEWHERE = re.compile(
    r"^\s*(?:(?:in|on|with|from|inside|of)\b(?! (?:you|your|appy)\b(?!'s (?:tasks?|list|project|journal|notes?|desk)))"
    r"|(?:for|to|i|we|that(?! you))\b)"
    # and another request in the same breath: "that's a bug, add it to his tasks"
    r"|(?:\band|\bthen|,)\s*(?:please\s+)?(?:add|put|file|journal|note|remind|make|create)\b", re.I)


def reported(text: str | None) -> str | None:
    """What he said about it ("" for nothing more), or None: it's no bug report."""
    text = " ".join((text or "").replace("\u2019", "'").split())
    found = _REPORT.match(text)
    if not found or text.endswith("?") or _ELSEWHERE.search(found["rest"]):
        return None
    return found["rest"].strip(" .,!:;-\u2014")


def _recent(log_path: Path, since: datetime) -> list[dict]:
    events = []
    for line in log_path.read_text(encoding="utf-8").splitlines():
        try:
            event = json.loads(line)
            if datetime.fromisoformat(event["ts"]) >= since:
                events.append(event)
        except (ValueError, KeyError, TypeError):
            continue
    return events[-MAX_EVENTS:]


def save(log_path: Path, said: str, about: str, facts: dict, root: Path | None = None,
         now: datetime | None = None) -> Path:
    """Keeps it, before his "that was a bug" is logged. `facts`: version, mode, effort..."""
    now = now or datetime.now().astimezone()
    root = Path(root or os.getenv("APPY_BUGS_DIR") or BUGS).expanduser()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    events = _recent(log_path, now - timedelta(minutes=MINUTES))
    asked = [e for e in events if e.get("type") == "user" and e.get("source") != "presence"]
    case = None
    if asked:
        last = asked[-1]
        case = {"id": f"bug-{now:%m%d-%H%M}", "log": log_path.stem, "before": last["ts"][11:19],
                "why": about or "say what should have happened", "turns": [{"say": last["text"]}]}
    path = root / f"{now:%Y-%m-%d_%H%M%S}.json"
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        json.dump({"at": now.isoformat(timespec="seconds"), "said": said, "about": about, **facts,
                   "session": log_path.stem, "case": case, "events": events}, f, ensure_ascii=False, indent=1)
    return path
