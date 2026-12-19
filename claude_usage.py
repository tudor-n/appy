"""Claude's plan usage (4.5 piece 3c): the status line's `rate_limits`, kept as ATLAS's usage.py
kept them, the overlay's `usage` card, the claude_usage tool's result (the model says the
numbers, as it does the weather) and the "show my usage" / "put it away" route.

Rules carried over from ATLAS:
- Every session posts its own last response's numbers, so readings come out of order. Usage only
  rises inside a window: a reading from an earlier window, or lower in the same one, is old.
- A window whose `resets_at` has passed shows as reset (pct None).
- Two readings whose resets are within SAME_WINDOW_S are the same window (warnings included:
  resets_at moves a little between readings).
The numbers only refresh while a Claude Code session is open: the card and the line say how old
they are past STALE_S. Running hot (HOT thresholds) is warned once per window per threshold,
remembered in the same file so a restart doesn't warn again.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

DATA = Path.home() / ".local/share/appy/claude-usage.json"
WINDOWS = ("five_hour", "seven_day")
WINDOW_WORDS = {"five_hour": "five-hour window", "seven_day": "week"}
HOT = (80, 95)  # the warning, and the last one
STALE_S = 600
SAME_WINDOW_S = 3600
MAX_RESETS = 4_102_444_800  # year 2100


def _num(v) -> bool:
    return type(v) in (int, float)


def _clean(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    used, resets = raw.get("used_percentage"), raw.get("resets_at")
    if type(resets) is float and resets.is_integer():
        resets = int(resets)
    if not _num(used) or not 0 <= used <= 100 or type(resets) is not int or not 0 < resets < MAX_RESETS:
        return None
    return {"used_percentage": round(float(used), 2), "resets_at": resets}


_WARNED = re.compile(r"^(five_hour|seven_day):(\d{1,12}):(\d{1,3})$")


def _parse_warned(entry) -> tuple[str, int, int] | None:
    """"five_hour:1797000000:80" -> ("five_hour", 1797000000, 80); None unless it's that shape,
    a known window and threshold."""
    m = _WARNED.match(entry) if isinstance(entry, str) else None
    if not m or int(m.group(3)) not in HOT:
        return None
    return m.group(1), int(m.group(2)), int(m.group(3))


def _older(new: dict, held: dict) -> bool:
    if abs(new["resets_at"] - held["resets_at"]) >= SAME_WINDOW_S:
        return new["resets_at"] < held["resets_at"]
    return new["used_percentage"] < held["used_percentage"]


class UsageStore:
    def __init__(self, path: Path = DATA, now: Callable[[], float] = time.time):
        self.path, self.now = path, now
        self._lock = threading.Lock()
        self._data: dict[str, dict] = {}
        self._warned: set[tuple[str, int, int]] = set()  # (window, resets_at, threshold)
        self.updated_at: float | None = None
        self._load()

    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("not an object")
        except FileNotFoundError:
            return
        except (OSError, ValueError) as exc:
            print(f"[claude] usage file unreadable, starting empty: {exc}")
            return
        self._data = {w: c for w in WINDOWS if (c := _clean(raw.get(w)))}
        if _num(raw.get("updated_at")):
            self.updated_at = float(raw["updated_at"])
        warned = raw.get("warned")
        if isinstance(warned, list):  # "five_hour:<resets_at>:80"; anything else is dropped
            self._warned = {w for w in map(_parse_warned, warned) if w is not None}

    def _save(self) -> None:
        out = {**self._data, "updated_at": self.updated_at,
               "warned": sorted(f"{w}:{r}:{t}" for w, r, t in self._warned)}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(out, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as exc:
            print(f"[claude] couldn't save {self.path}: {exc}")

    def update(self, payload: dict) -> bool:
        """A status line's post. True when a window's numbers changed."""
        limits = payload.get("rate_limits") if isinstance(payload, dict) else None
        if not isinstance(limits, dict):
            raise ValueError("rate_limits must be an object")
        with self._lock:
            seen = changed = False
            for w in WINDOWS:
                clean = _clean(limits.get(w))
                if clean is None or (w in self._data and _older(clean, self._data[w])):
                    continue
                seen = True
                if self._data.get(w) != clean:
                    self._data[w], changed = clean, True
            if seen:
                self.updated_at = self.now()
            # windows that ended long ago can't warn again: keep the file small
            self._warned = {k for k in self._warned if k[1] > self.now() - 8 * 86400}
            if seen:
                self._save()
            return changed

    def has_data(self) -> bool:
        with self._lock:
            return bool(self._data)

    def windows(self) -> dict:
        """{"five_hour": {"pct", "resets_at"} or None, "seven_day": …}; pct None once reset."""
        with self._lock:
            now, out = self.now(), {}
            for w in WINDOWS:
                cur = self._data.get(w)
                out[w] = None if cur is None else {
                    "pct": None if now >= cur["resets_at"] else cur["used_percentage"],
                    "resets_at": cur["resets_at"]}
            return out

    def hot(self) -> list[tuple[str, int, float, int]]:
        """(window, threshold, pct, resets_at) for each window over a threshold not warned yet:
        only its highest one (straight to 96% gets the last warning, not both)."""
        out = []
        for w, cur in self.windows().items():
            if cur is None or cur["pct"] is None:
                continue
            crossed = [t for t in HOT if cur["pct"] >= t]
            if crossed and not self.is_warned(w, crossed[-1], cur["resets_at"]):
                out.append((w, crossed[-1], cur["pct"], cur["resets_at"]))
        return out

    def is_warned(self, window: str, threshold: int, resets_at: int) -> bool:
        """Whether that threshold of that window was said already."""
        with self._lock:
            return any(w == window and t == threshold and abs(r - resets_at) < SAME_WINDOW_S
                       for w, r, t in self._warned)

    def warned(self, window: str, threshold: int, resets_at: int) -> None:
        """Said: that threshold (and the lower ones) won't be warned again in this window."""
        with self._lock:
            for t in HOT:
                if t <= threshold:
                    self._warned.add((window, resets_at, t))
            self._save()

    def still_hot(self, window: str, threshold: int, resets_at: int) -> bool:
        cur = self.windows().get(window)
        return bool(cur and abs(cur["resets_at"] - resets_at) < SAME_WINDOW_S
                    and cur["pct"] is not None and cur["pct"] >= threshold)


def card(store: UsageStore, sticky: bool) -> dict:
    """The overlay's `usage` widget (PROTOCOL.md). Not `sticky`, it fades like the weather card
    (claude_watch always sends that); `sticky`, it would stay until put away."""
    w = store.windows()
    return {"widget": "usage", "five_hour": w["five_hour"], "seven_day": w["seven_day"],
            "updated_at": None if store.updated_at is None else int(store.updated_at),
            "sticky": bool(sticky)}


def when_words(resets_at: int, now: float) -> str:
    """"at 16:40" today, "tomorrow at 09:00", "Monday at 09:00"."""
    at, today = datetime.fromtimestamp(resets_at), datetime.fromtimestamp(now).date()
    clock = at.strftime("%H:%M")
    if at.date() == today:
        return f"at {clock}"
    if at.date() == today + timedelta(days=1):
        return f"tomorrow at {clock}"
    return f"{at.strftime('%A')} at {clock}"


def age_words(seconds: float) -> str:
    minutes = int(round(seconds / 60))
    if minutes < 90:
        return f"{minutes} minutes ago"
    return f"about {int(round(minutes / 60))} hours ago"


def pct_words(pct: float) -> str:
    return f"{pct:.0f}%"


def usage_line(store: UsageStore, now: float | None = None) -> str:
    """Both windows and how old the numbers are, in one line; with none yet, why (the tool's
    `no_numbers_yet`)."""
    now = store.now() if now is None else now
    w = store.windows()
    if w["five_hour"] is None and w["seven_day"] is None:
        return ("I don't have any usage numbers yet: they come from Claude Code's status line, "
                "so they show up once a session's open.")
    parts = []
    for key, name in (("five_hour", "Five hours"), ("seven_day", "The week")):
        cur = w[key]
        if cur is None:
            continue
        if cur["pct"] is None:
            parts.append(f"{name}: reset since.")
        else:
            parts.append(f"{name}: {pct_words(cur['pct'])}, resets {when_words(cur['resets_at'], now)}.")
    line = " ".join(parts)
    if store.updated_at is not None and now - store.updated_at > STALE_S:
        line += f" Those numbers are from {age_words(now - store.updated_at)}."
    return line


def usage_result(store: UsageStore, now: float | None = None) -> str:
    """The claude_usage tool's result (JSON): the same facts as usage_line, for the model to say
    in its own words. No numbers yet: why, in `no_numbers_yet`.

    QA 13 Dec: old numbers carry their age in each window's value (Gemma still drops it: the
    turn's hint says it, usage_hint), a reset says when (it came out as "reset about five hours
    ago", the readings' age) and a missing window says not to give one (left out, or "no numbers
    yet", Gemma made one up)."""
    now = store.now() if now is None else now
    w = store.windows()
    if w["five_hour"] is None and w["seven_day"] is None:
        return json.dumps({"no_numbers_yet": usage_line(store, now), "card": "not shown: nothing to show"})
    old = store.updated_at is not None and now - store.updated_at > STALE_S
    as_of = f", as of {age_words(now - store.updated_at)}" if old else ""
    out: dict = {}
    for key, name in (("five_hour", "five_hour_window"), ("seven_day", "weekly_window")):
        cur = w[key]
        if cur is None:
            words = "five-hour" if key == "five_hour" else "weekly"
            out[name] = f"not known: Claude Code hasn't sent the {words} numbers yet, so don't give one"
        elif cur["pct"] is None:
            out[name] = {"used": "no reading since it reset",
                         "reset": f"{when_words(cur['resets_at'], now)}, {age_words(now - cur['resets_at'])}"}
        else:
            out[name] = {"used": pct_words(cur["pct"]) + as_of, "resets": when_words(cur["resets_at"], now)}
    if old:
        out["old_numbers"] = (f"These were read {age_words(now - store.updated_at)}: say so. They only "
                              "refresh while a Claude Code session is open.")
    out["card"] = "shown to him"
    return json.dumps(out)


def usage_hint(store: UsageStore, now: float | None = None) -> str:
    """The hint for a turn that asks while the numbers are old ("" otherwise). In the result
    alone the age was dropped from every live reply (QA 13 Dec, 0 of ~30 across wordings); as
    the turn's hint it was said 4/4."""
    now = store.now() if now is None else now
    if not store.has_data() or store.updated_at is None or now - store.updated_at <= STALE_S:
        return ""
    return (f"[His Claude usage numbers are from {age_words(now - store.updated_at)}, not live: "
            "say how old they are.]")


# "show my usage", "what's the claude usage like?", "how close am I to the limit": the card comes
# up and the model says the numbers (the claude_usage tool, forced). Asked of Appy, whole messages
# only, naming Claude, "my usage", the usage limits, the plan usage or the card: "what's the
# limit?", "how's my usage of the printer", "the data usage on my phone" or "the CPU usage" aren't
# his. "The usage" alone ("how's the usage", "and the usage?") only while the card is up or was
# just talked about (in_context); "the usage" with "like" / "looking" is a meter check, his any time
# (Whisper keeps the "Um," and he says "thanks, close it": QA 13 Dec)
_LEAD = (r"^\W*(?:(?:ok(?:ay)?|so|hey|yo|oh|well|alright|appy|bro|dude|buddy|bud|man|quick|and"
         r"|um+|uh+|hmm+|thanks|thank\s+you|cheers|got\s+it|cool|great|nice)\W+)*"
         r"(?:(?:can|could|would|will)\s+(?:you|ya|u)\s+|you\s+can\s+|please\s+|pls\s+)*")
_END = (r"[\s,.!?]*(?:(?:appy|bud|buddy|man|dude|bro|please|pls|thanks|thank\s+you|cheers|for\s+me"
        r"|real\s+quick|(?:right\s+)?now)[\s,.!?]*)*$")
# Whisper writes "Claude" as "clawed" or "claw" (17 of 24 spoken asks in QA, 13 Dec), "claud",
# "clod" or "cloud": always before "usage" / "limit", so "is it cloudy" stays the weather's
_CLAUDE_WORD = r"(?:claude|clawed|claw|claud|clod|cloud)"
_CLAUDE = _CLAUDE_WORD + r"(?:\s+code)?(?:'s)?"
_WINDOW = r"(?:weekly|week|five[\s-]?hour|5[\s-]?hour|session)"
_NOUN = (r"(?:(?:(?:my|the)\s+)?(?:" + _WINDOW + r"\s+)?" + _CLAUDE +
         r"\s+(?:plan\s+)?(?:usage(?:\s+limits?)?|limits?|rate\s+limits?)"
         r"|my\s+(?:plan\s+)?usage(?:\s+limits?)?|the\s+plan\s+usage|(?:my|the)\s+usage\s+(?:card|limits?))"
         r"(?:\s+card)?")
_HOW = r"(?:\s+(?:like|looking(?:\s+like)?|at|right\s+now|today|so\s+far|these\s+days|this\s+week))?"
_ASK = (r"(?:how'?s|how\s+is|how\s+are|how're|what'?s|what\s+is|what\s+are|what're|where'?s|where\s+is"
        r"|where\s+are|where're|check|tell\s+me|how\s+about|what\s+about)\s+(?:on\s+)?")
_SHOWING = r"(?:show|bring\s+up|pull\s+up|open|put\s+up|display|give)\s+(?:me\s+)?"
_LIMIT = (r"(?:" + _CLAUDE_WORD + r"(?:\s+code)?\s+(?:usage\s+|rate\s+|plan\s+)?|(?:usage|rate|plan)\s+)"
          r"limits?")
_SHOW = re.compile(
    _LEAD + r"(?:"
    r"(?:" + _SHOWING + r"|" + _ASK + r")?" + _NOUN + _HOW +
    r"|" + _ASK + r"(?:the\s+)?usage\s+(?:looking(?:\s+like)?|like)"
    r"|" + _ASK + r"my\s+limits?\s+(?:at|looking(?:\s+like)?)"
    r"|(?:" + _SHOWING + r")?(?:" + _CLAUDE_WORD + r"(?:\s+code)?\s+)?usage\s+limits?"
    r"|how\s+much\s+(?:of\s+(?:my|the)\s+)?(?:" + _CLAUDE_WORD + r"(?:\s+code)?(?:\s+usage)?|usage"
    r"|(?:" + _CLAUDE_WORD + r"\s+)?(?:usage\s+)?limits?)"
    r"\s+(?:is|do\s+i\s+have|have\s+i(?:\s+got)?|did\s+i|i've(?:\s+got)?|i\s+have(?:\s+got)?)\s+(?:left|used|use)"
    r"(?:\s+(?:this\s+week|today|so\s+far))?"
    r"|(?:am\s+i\s+(?:close\s+to|near|nearly\s+at|over|at|hitting|about\s+to\s+hit)|how\s+(?:close|near)\s+am\s+i\s+to"
    r"|(?:have|did)\s+i\s+hit)\s+(?:my|the)\s+" + _LIMIT +
    r"|(?:am\s+i\s+(?:close\s+to|near|nearly\s+at)|how\s+(?:close|near)\s+am\s+i\s+to)\s+(?:my|the)\s+limits?"
    r")" + _END,
    re.IGNORECASE)
# ...and so do the window follow-ups ("and the weekly one?", "when does it reset?"): the last
# answer's numbers are gone from the history (STALE_TOOLS), so they need the tool again. A window
# word needs a usage word after it or the "and the weekly?" shape: "how's my week" and "how's the
# session" aren't the usage (verify, 13 Dec)
_SHOW_IN_CONTEXT = re.compile(
    _LEAD + r"(?:(?:" + _SHOWING + r"|" + _ASK + r")?(?:the\s+)?usage(?:\s+(?:at|now|right\s+now))?"
    r"|(?:" + _ASK + r")?(?:the|my)\s+" + _WINDOW + r"\s+(?:one|window|limit|usage|numbers?)"
    r"|(?:and|(?:what|how)\s+about)\s+(?:the|my)\s+(?:weekly|week|five[\s-]?hour|5[\s-]?hour)"
    r"|when\s+(?:does|do|will)\s+(?:it|they|that|(?:the|my)\s+" + _WINDOW +
    r"(?:\s+(?:one|window|limit|usage))?)\s+reset)" + _END,
    re.IGNORECASE)
# Naming the card: any time it's up. "Put it away" and the like: only just after it came up or
# was talked about (RECENT_S in claude_watch), else it may well mean another card
_THE_CARD = r"(?:the|my)\s+(?:" + _CLAUDE_WORD + r"\s+)?usage(?:\s+card)?"
_CLOSE_NAMED = re.compile(
    _LEAD + r"(?:(?:close|hide|dismiss)\s+" + _THE_CARD +
    r"|put\s+(?:away\s+" + _THE_CARD + r"|" + _THE_CARD + r"\s+away))" + _END, re.IGNORECASE)
_CLOSE_BARE = re.compile(
    _LEAD + r"(?:(?:close|hide|dismiss)\s+(?:it|this|that|the\s+card)"
    r"|put\s+(?:it|that|this|the\s+card)\s+away)" + _END, re.IGNORECASE)

# The Claude usage named, matched or not: never a weather follow-up ("how's my claude usage for
# tomorrow" after the weather forced get_weather)
MENTIONS = re.compile(r"\b" + _CLAUDE + r"\s+(?:plan\s+)?(?:usage|limits?|rate\s+limits?)\b",
                      re.IGNORECASE)


def route(text: str, card_open: bool, recent: bool = False) -> str | None:
    """"show" for an ask to see the usage (the claude_usage tool, through the model); "close" for
    "close the usage card" while it's up, or a bare "put it away" while it's up and `recent`
    (shown or talked about just now). A bare "how's the usage" is "show" only while the card is
    up or `recent`."""
    text = text.replace("’", "'").strip()
    if card_open and (_CLOSE_NAMED.match(text) or (recent and _CLOSE_BARE.match(text))):
        return "close"
    if _SHOW.match(text) or ((card_open or recent) and _SHOW_IN_CONTEXT.match(text)):
        return "show"
    return None
