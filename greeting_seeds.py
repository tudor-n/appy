"""One real thing for Appy's greeting, picked by code (QA 2026-12-09, handoff 2.1).

A fresh session gives the model the same input every time, so its greetings came out the same:
"Good evening, sir. What's the plan for tonight?" (4 distinct of 10), the coffee line on 6 of 6
mornings, the presence hello 4 distinct of 10. With one real thing of his added to the greeting
turn, 10 of 10 were distinct for all three, and a blind judge scored them 6.2 against 3.4.

The things come from what Appy already has at hand: the desk's journals (recent progress) and
open tasks, the memory context loaded at startup (core facts and the notes index), and today's
weather when it's notable. They're gathered off the turn's thread; a pick only reads what has
been gathered, so a greeting never waits. Progress and facts weigh more than open tasks (the
judge called "you still haven't sorted those tires" nagging), and reminders are never used.

A thing picked is not picked again for COOLDOWN_S, remembered across restarts in
~/.local/share/appy/greeting_seeds.json. Nothing to pick, or anything broken: no seed, and the
greeting is what it was before.
"""
from __future__ import annotations

import json
import os
import random
import re
import threading
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Callable

COOLDOWN_S = 3 * 86400  # a thing mentioned isn't picked again for about 3 days
REFRESH_S = 30 * 60     # gathered again (in the background) when older than this
MEMO_S = 30             # one greeting, one seed: hello_with_news builds the hello twice
JOURNAL_DAYS = 7        # journal entries this recent count as "lately"
MAX_CHARS = 220         # a seed is one thing, not a paragraph

# Progress and facts over open to-dos
JOURNAL_WEIGHT = 4.0    # a win; any other journal entry half that
WEATHER_WEIGHT = 3.0
MEMORY_WEIGHT = 2.0
TASK_WEIGHT = 1.0

# Notes whose index line says how the note is kept, not a fact (the DJ's taste note)
SKIP_NOTES = {"music"}

STATE_FILE = Path.home() / ".local/share/appy/greeting_seeds.json"

_TODO = re.compile(r"\b(needs? to|must|should|todo|to do|planned|plan to|investigate|look into|"
                   r"requires?|pending|tbd)\b", re.I)
_WIN = re.compile(r"\b(success\w*|passed|works?|worked|fixed|finished|complete[d]?|done|solved|"
                  r"great|improved|printed|built)\b", re.I)
_ABOUT_APPY = re.compile(r"\b(appy|jv\d|remind)", re.I)
_GREETING = re.compile(r"^\W*(hi|hey|heya|hello|hiya|howdy|yo|sup|morning|afternoon|evening|"
                       r"good (morning|afternoon|evening|day)|what'?s up|wassup)\b", re.I)
_NOTABLE_SKY = re.compile(r"snow|thunder|fog|rain|drizzle|freezing|hail|shower", re.I)


@dataclass(frozen=True)
class Seed:
    key: str     # what "the same thing" means for the cooldown
    text: str    # what the model is told
    weight: float


# -- sources: each returns a list of seeds, and may raise (GreetingSeeds catches) ----------

def _short(text: str) -> str:
    text = " ".join(text.split()).rstrip(" .")  # the note puts its own full stop after it
    return text if len(text) <= MAX_CHARS else text[:MAX_CHARS - 1].rstrip() + "…"


def _ago(day: date, today: date) -> str:
    n = (today - day).days
    return "today" if n <= 0 else "yesterday" if n == 1 else f"{n} days ago"


def journal_seeds(desk, today: date) -> list[Seed]:
    """Recent journal entries (what he got done lately) from projects changed lately."""
    if desk is None:
        return []
    seeds = []
    for project in desk.projects() or []:
        slug, title = project.get("slug"), project.get("title") or project.get("slug")
        changed = str(project.get("changed") or "")
        if not slug or (changed and _days_before(changed, today) > JOURNAL_DAYS):
            continue
        data = json.loads(desk.client.read(slug, "journal"))
        day = None
        for line in str(data.get("text") or "").splitlines():
            if line.startswith("## "):
                try:
                    day = date.fromisoformat(line[3:].strip())
                except ValueError:
                    day = None
                continue
            entry = line[2:].strip() if line.startswith("- ") else ""
            if (not entry or day is None or (today - day).days > JOURNAL_DAYS
                    or entry.lower().startswith("spec:") or _TODO.search(entry)):
                continue
            seeds.append(Seed(f"journal:{slug}:{entry.lower()}",
                              _short(f"from his {title} journal, {_ago(day, today)}: {entry}"),
                              JOURNAL_WEIGHT if _WIN.search(entry) else JOURNAL_WEIGHT / 2))
    return seeds


def _days_before(iso: str, today: date) -> int:
    try:
        return (today - date.fromisoformat(iso[:10])).days
    except ValueError:
        return 0


def task_seeds(desk) -> list[Seed]:
    """Open tasks, never reminders (an overdue reminder in a greeting is a nag)."""
    if desk is None:
        return []
    found: list[tuple[str, str]] = []  # (id or text, text)
    try:
        agenda = desk.client.agenda()
    except Exception:
        agenda = None
    if isinstance(agenda, dict) and "items" in agenda:
        found = [(str(it.get("id") or it.get("text")), str(it.get("text") or ""))
                 for it in agenda["items"] if it.get("kind") == "task" and it.get("text")]
    else:  # no agenda: each project's task list
        for project in desk.projects() or []:
            data = json.loads(desk.client.read(project.get("slug"), "tasks"))
            for line in str(data.get("text") or "").splitlines():
                if not line.startswith("- [ ] ") or "· remind " in line:
                    continue
                text, _, rest = line[6:].partition(" · ")
                ident = re.search(r"\bid (\S+)", rest)
                found.append((ident.group(1) if ident else text, text))
    return [Seed(f"task:{ident}",
                 _short(f"something on his list (a thing to mention, not a to-do to push): {text}"),
                 TASK_WEIGHT) for ident, text in found if text.strip()]


def memory_seeds(context: dict | None) -> list[Seed]:
    """Facts from long-term memory: the core lines and the notes index (not the ones about
    Appy himself, or reminders he was asked for)."""
    if not context:
        return []
    seeds = []
    for line in str(context.get("core") or "").splitlines():
        fact = line[2:].strip() if line.startswith("- ") else ""
        if fact and not _ABOUT_APPY.search(fact):
            seeds.append(Seed(f"memory:{fact.lower()}", _short(f"something you know: {fact}"),
                              MEMORY_WEIGHT))
    for line in str(context.get("index") or "").splitlines():
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 3 or not parts[2] or parts[0] in SKIP_NOTES or _ABOUT_APPY.search(line):
            continue
        seeds.append(Seed(f"note:{parts[0]}", _short(f"from your note on {parts[1]}: {parts[2]}"),
                          MEMORY_WEIGHT))
    return seeds


def weather_seeds(get_weather: Callable[[], str], today: date) -> list[Seed]:
    """Today's weather, only when it's worth a word: snow, rain, fog or storms now or in the
    next hours, a hard frost, heat or a strong wind."""
    data = json.loads(get_weather())
    cur = data.get("current") if isinstance(data, dict) else None
    if not cur:
        return []
    temp, feels = cur.get("temp_c"), cur.get("feels_like_c")
    sky = str(cur.get("condition") or "")
    coming = next((h for h in data.get("next_12_hours") or []
                   if _NOTABLE_SKY.search(str(h.get("condition") or ""))), None)
    notable = (_NOTABLE_SKY.search(sky) or coming
               or (feels is not None and (feels <= -8 or feels >= 30))
               or (temp is not None and temp >= 30) or (cur.get("wind_kmh") or 0) >= 40)
    if not notable or temp is None:
        return []
    text = f"the weather in {data.get('city') or 'town'}: {round(temp)} °C"
    if feels is not None and abs(feels - temp) >= 3:
        text += f" (feels like {round(feels)})"
    text += f", {sky}" if sky else ""
    if coming and not _NOTABLE_SKY.search(sky):
        text += f"; {coming['condition']} expected around {coming.get('time')}"
    return [Seed(f"weather:{today.isoformat()}", text, WEATHER_WEIGHT)]


# -- picking -----------------------------------------------------------------------------

class GreetingSeeds:
    """Picks one seed per greeting from what `sources` gathered, never one picked within
    COOLDOWN_S. Thread-safe: presence picks from its own thread."""

    def __init__(self, sources: list[Callable[[], list[Seed]]], state_file: Path = STATE_FILE,
                 clock: Callable[[], float] = time.time, rng: random.Random | None = None):
        self._sources = sources
        self._state_file = Path(state_file)
        self._clock = clock
        self._rng = rng or random.Random()
        self._lock = threading.Lock()
        self._seeds: list[Seed] = []
        self._gathered_at: float | None = None
        self._gathering: threading.Thread | None = None
        self._refreshed = threading.Event()
        self._memo: dict[str, tuple[float, str]] = {}
        self._first_turn_done = False
        self._used = self._load()

    # gathering

    def refresh(self) -> None:
        """Gather from every source; a source that fails only adds nothing."""
        seeds: list[Seed] = []
        for source in self._sources:
            try:
                seeds += source()
            except Exception as exc:
                print(f"[seeds] {getattr(source, '__name__', 'source')}: {type(exc).__name__}: {exc}")
        with self._lock:
            self._seeds = list({s.key: s for s in seeds}.values())
            self._gathered_at = self._clock()
        self._refreshed.set()

    def refresh_async(self) -> None:
        with self._lock:
            if self._gathering is not None and self._gathering.is_alive():
                return
            self._gathering = threading.Thread(target=self.refresh, daemon=True)
            self._gathering.start()

    def wait_refreshed(self, timeout: float | None = None) -> bool:
        return self._refreshed.wait(timeout)

    # picking

    def pick(self, purpose: str | None = None) -> str | None:
        """One seed's text, or None. `purpose` ("hello", "text"): asked again for the same
        purpose within MEMO_S, the same seed (one greeting built twice)."""
        try:
            return self._pick(purpose)
        except Exception as exc:  # never a broken greeting
            print(f"[seeds] pick: {type(exc).__name__}: {exc}")
            return None

    def _pick(self, purpose: str | None) -> str | None:
        now = self._clock()
        with self._lock:
            if purpose and purpose in self._memo and now - self._memo[purpose][0] < MEMO_S:
                return self._memo[purpose][1]
            stale = self._gathered_at is None or now - self._gathered_at > REFRESH_S
            fresh = [s for s in self._seeds if now - self._used.get(s.key, -COOLDOWN_S) >= COOLDOWN_S]
            seed = self._rng.choices(fresh, [s.weight for s in fresh])[0] if fresh else None
            if seed is not None:
                self._used[seed.key] = now
                self._used = {k: t for k, t in self._used.items() if now - t < COOLDOWN_S}
                used = dict(self._used)
                if purpose:
                    self._memo[purpose] = (now, seed.text)
        if stale:  # next time it's fresher; this greeting doesn't wait
            self.refresh_async()
        if seed is None:
            return None
        self._save(used)
        return seed.text

    @staticmethod
    def note(seed: str | None) -> str:
        """What goes after his first message."""
        return f"\n\n[For your greeting, a real thing you could mention, or not: {seed}]" if seed else ""

    def first_turn(self, text: str) -> str:
        """The note for Tudor's first message of the session when it's a greeting ("hey bud",
        "morning"), else "" (a request first isn't a greeting: no seed for this session)."""
        if self._first_turn_done:
            return ""
        self._first_turn_done = True
        return self.note(self.pick("text")) if _GREETING.match(text or "") else ""

    # the state file

    def _load(self) -> dict[str, float]:
        try:
            data = json.loads(self._state_file.read_text(encoding="utf-8"))
            return {str(k): float(v) for k, v in data.items()}
        except FileNotFoundError:
            return {}
        except Exception as exc:
            print(f"[seeds] ignoring {self._state_file}: {type(exc).__name__}")
            return {}

    def _save(self, used: dict[str, float]) -> None:
        try:
            self._state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._state_file.with_name(self._state_file.name + ".tmp")
            tmp.write_text(json.dumps(used, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self._state_file)
        except OSError as exc:
            print(f"[seeds] couldn't save {self._state_file}: {exc}")


# -- Appy's wiring -------------------------------------------------------------------------

_active: GreetingSeeds | None = None


def install(seeds: GreetingSeeds | None) -> None:
    """The seeds presence's hello picks from (presence.turns.hello_turn); None: no seeds."""
    global _active
    _active = seeds


def hello() -> str | None:
    """A seed for presence's hello, or None."""
    return _active.pick("hello") if _active is not None else None


def start(desk, context: dict | None, get_weather: Callable[[], str],
          state_file: Path = STATE_FILE, today: Callable[[], date] = date.today) -> GreetingSeeds:
    """The seeds from Appy's desk (a DeskView, or None), memory context (or None) and weather,
    installed for presence's hello, gathering in the background from now on."""
    def journal():
        return journal_seeds(desk, today())

    def tasks():
        return task_seeds(desk)

    def memory():
        return memory_seeds(context)

    def weather():
        return weather_seeds(get_weather, today())

    seeds = GreetingSeeds([journal, tasks, memory, weather], state_file)
    install(seeds)
    seeds.refresh_async()
    return seeds
