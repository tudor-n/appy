"""Session logs (session_log.py's JSONL) as plain text for the consolidator.

One block per turn ("[HH:MM] U: ...", "[HH:MM] A: ...", tool calls and results cut to
200 characters, compaction summaries kept), packed into windows of about N tokens that
never split a turn.
"""
from __future__ import annotations

import json
import math
import re
from datetime import datetime
from pathlib import Path

TOOL_CHARS = 200
# A desk_add call is kept whole: the consolidator checks its facts against these texts (a
# spec list cut at 200 characters let all its facts into memory, 2026-12-04)
DESK_ADD_CHARS = 2000
NO_REPLY = "(Appy failed to answer this; it never got a reply)"
# Turns Appy started on its own (Appy 4.2: presence, alarms, proactivity). Their "user"
# message is Appy's own prompt, not something Tudor said: it's left out, so nothing in it
# is learned about him
SELF_STARTED = ("presence", "alarm", "proactive")


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text) / 3.2)


def load_log(path: Path) -> list[dict]:
    events = []
    for line in Path(path).read_text(encoding="utf-8", errors="replace").split("\n"):
        try:
            event = json.loads(line)
        except ValueError:
            continue  # blank, or the last line cut off by a crash
        if isinstance(event, dict):
            events.append(event)
    return events


def _clock(event: dict) -> str:
    try:
        return datetime.fromisoformat(str(event.get("ts", ""))).strftime("%H:%M")
    except ValueError:
        return "--:--"


def _flat(text, limit: int = 0) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if limit and len(text) > limit:
        text = text[: limit - 1] + "…"
    return text


_HIS_LINE = re.compile(r"\[[\d:-]{5}\] A: ")


def render_turns(events: list[dict]) -> list[str]:
    turns: list[list[str]] = []
    for event in events:
        kind = event.get("type")
        at = f"[{_clock(event)}]"
        if kind == "user" and event.get("source") in SELF_STARTED:
            turns.append([f"{at} (Appy spoke up on its own: {event['source']}; Tudor said nothing)"])
        elif kind == "user":
            turns.append([f"{at} U: {_flat(event.get('text'))}"])
        elif kind == "compaction":
            turns.append([f"{at} (summary of earlier conversation) {_flat(event.get('summary'))}"])
        elif not turns:
            continue  # session_start, or anything before the first user turn
        elif kind == "assistant":
            turns[-1].append(f"{at} A: {_flat(event.get('text'))}")
        elif kind == "cut_off":  # Tudor talked over him: only this was heard, all turn
            turns[-1] = turns[-1][:1] + [line for line in turns[-1][1:] if not _HIS_LINE.match(line)]
            heard, hush = _flat(event.get("text")), _flat(event.get("hush"))
            how = f'({"cut off there" if heard else "cut off before a word"}' + (
                f': Tudor said "{hush}")' if hush else ")")
            turns[-1].append(f"{at} A: {heard} {how}".replace("  ", " "))
        elif kind == "tool_call":
            limit = DESK_ADD_CHARS if event.get("name") == "desk_add" else TOOL_CHARS
            turns[-1].append(f"{at} A called {event.get('name')}({_flat(event.get('args'), limit)})")
        elif kind == "tool_result":
            turns[-1].append(f"  -> {_flat(event.get('result'), TOOL_CHARS)}")
        elif kind == "turn_error":
            # The turn was rolled back: the user said it, but Appy never answered
            turns[-1] = [turns[-1][0], NO_REPLY]
    return ["\n".join(lines) for lines in turns]


def windows(turns: list[str], budget: int) -> list[str]:
    """Pack whole turns into windows of at most `budget` tokens; a turn that is bigger
    on its own is cut to fit."""
    limit = int(budget * 3.2)
    out: list[str] = []
    current: list[str] = []
    for turn in turns:
        if len(turn) > limit:
            turn = turn[: limit - 1] + "…"
        if current and estimate_tokens("\n".join(current + [turn])) > budget:
            out.append("\n".join(current))
            current = []
        current.append(turn)
    if current:
        out.append("\n".join(current))
    return out
