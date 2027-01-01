"""One real thing for Appy's greeting, picked by code (QA 2026-12-09, handoff 2.1).

A fresh session gives the model the same input every time, so its greetings came out the same:
"Good evening, sir. What's the plan for tonight?" (4 distinct of 10), the coffee line on 6 of 6
mornings, the presence hello 4 distinct of 10. With one real thing of his added to the greeting
turn, 10 of 10 were distinct for all three, and a blind judge scored them 6.2 against 3.4.

The things come from what Appy already has at hand: the desk's journals (recent progress) and
open tasks, long-term memory (core facts and the notes index, as they are now: a forgotten fact
goes at the next gathering), and today's weather when it's notable. They're gathered in a
background thread every REFRESH_S (and when memory changes); a pick only reads what has been
gathered, so a greeting never waits. Journal days ("yesterday") are counted when picked, and the
weather is dropped once its gathering is older than WEATHER_FRESH_S. Progress and facts weigh
more than open tasks (the judge called "you still haven't sorted those tires" nagging), and
reminders are never used.

The seed goes to the model as its own paragraph after the message (`note`), through
Agent.run_turn's `hint`: the note and spec attachers and the forced-call router see only what
Tudor said. A presence hello carries it the same way; main.py splits it off (`split_note`).

A thing picked is not picked again for COOLDOWN_S, remembered across restarts in
~/.local/share/appy/greeting_seeds.json (hashes only, never the text). An opener's topic that he
answered rests for REST_S instead (`rest`), in the same file under "rest". Nothing to pick, or
anything broken: no seed, and the greeting is what it was before.
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import re
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Callable

COOLDOWN_S = 3 * 86400  # a thing mentioned isn't picked again for about 3 days
REST_S = 30 * 86400     # a thing he answered an opener about (presence.topics.Answered)
REFRESH_S = 20 * 60     # gathered again in the background this often
WEATHER_FRESH_S = 45 * 60  # an older gathering's weather isn't used
MEMO_S = 30             # one greeting, one seed: hello_with_news builds the hello twice
JOURNAL_DAYS = 7        # journal entries this recent count as "lately"
MAX_CHARS = 220         # a seed is one thing, not a paragraph
# A hello built before the seeds were in waits this long at its turn for the first gathering
# (desk, memory, weather; the model's first reply takes longer than that anyway)
LATER_WAIT_S = 5.0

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
# Never brought up unasked, as talk or in a hello. Asked about them, Appy still knows
_LOVE = r"girlfriend|boyfriend|wife|husband|fianc[e\u00e9]e?|partner|spouse|dating|relationship|break-?up|broke up|in love"
_PRIVATE = re.compile(rf"\b({_LOVE}|divorc\w*|health|illness|diagnos\w*|therap\w*|depress\w*|anxi\w*"
                      r"|medication|surgery|hospital|died|passed away|funeral|debts?|salary)\b", re.I)
_LOVED = re.compile(rf"\b(?:{_LOVE})\b", re.I)
_NAME = re.compile(r"\b[A-Z][\w-]{2,}")
_NO_NAME = frozenset("tudor appy dummy fifi his her the she and they january february march april may june july august "
                     "september october november december monday tuesday wednesday thursday friday saturday "
                     "sunday".split())
# A whole message of these is a greeting ("hey bud", "Morning, Appy! How's it going?"); one
# other word ("hey, what's the weather?") and it's a request that gets no seed
_HELLO_WORDS = {"hi", "hey", "heya", "hello", "hiya", "howdy", "yo", "sup", "morning", "afternoon",
                "evening", "gm", "greetings", "wassup", "whassup"}
_HELLO_PHRASES = re.compile(r"\b(what'?s up|how'?s it going|how are you|i'?m back)\b", re.I)
_HELLO_FILLER = {"good", "there", "again", "all", "oh", "well", "so", "ok", "okay", "um", "uh", "hmm",
                 "and", "appy", "apple", "happy", "abby", "bud", "buddy", "mate", "man", "dude", "pal",
                 "bro", "friend", "boss", "sir", "what's", "whats", "up", "how's", "hows", "how", "it",
                 "going", "are", "you", "doing", "ya", "i'm", "im", "back", "to", "me"}
NOTE_PREFIX = "[For your greeting, a real thing you could mention, or not: "
_NOTABLE_SKY = re.compile(r"snow|thunder|fog|rain|drizzle|freezing|hail|shower", re.I)


@dataclass(frozen=True)
class Seed:
    key: str     # what "the same thing" means for the cooldown
    text: str    # what the model is told; "{ago}" becomes how long ago `day` was
    weight: float
    day: date | None = None
    fresh_s: float | None = None  # not used once its gathering is older than this

    def render(self, today: date) -> str:
        return self.text.replace("{ago}", _ago(self.day, today)) if self.day else self.text


# -- sources: each returns a list of seeds, and may raise (GreetingSeeds catches) ----------

def _short(text: str) -> str:
    text = " ".join(text.split()).rstrip(" .")  # the note puts its own full stop after it
    return text if len(text) <= MAX_CHARS else text[:MAX_CHARS - 1].rstrip() + "…"


def _ago(day: date, today: date) -> str:
    n = (today - day).days
    return "today" if n <= 0 else "yesterday" if n == 1 else f"{n} days ago"


def line_key(source: str, slug: str, line: str) -> str:
    """The key of a project's "journal" or "note" line, for the cooldown and for what's settled."""
    return f"{source}:{slug}:{' '.join(line.split()).lower()}"


def journal_entries(text: str):
    """(day, entry) for each line of a journal as the desk gives it, under its "## day"."""
    day = None
    for line in text.splitlines():
        if line.startswith("## "):
            try:
                day = date.fromisoformat(line[3:].strip())
            except ValueError:
                day = None
            continue
        entry = line[2:].strip() if line.startswith("- ") else ""
        if entry and day is not None:
            yield day, entry


def journal_seeds(desk, today: date, settled: frozenset[str] = frozenset()) -> list[Seed]:
    """Recent journal entries (what he got done lately) from projects changed lately, without
    the `settled` ones (presence.topics.settled_keys)."""
    if desk is None:
        return []
    seeds = []
    for project in desk.projects() or []:
        slug, title = project.get("slug"), project.get("title") or project.get("slug")
        changed = str(project.get("changed") or "")
        if not slug or (changed and _days_before(changed, today) > JOURNAL_DAYS):
            continue
        data = json.loads(desk.client.read(slug, "journal"))
        for day, entry in journal_entries(str(data.get("text") or "")):
            if ((today - day).days > JOURNAL_DAYS
                    or entry.lower().startswith("spec:") or _TODO.search(entry)):
                continue
            key = line_key("journal", slug, entry)
            if key in settled:
                continue
            seeds.append(Seed(key,
                              _short(f"from his {title} journal, {{ago}}: {entry}"),
                              JOURNAL_WEIGHT if _WIN.search(entry) else JOURNAL_WEIGHT / 2, day=day))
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
    both = f"{context.get('core') or ''}\n{context.get('index') or ''}"
    # whoever is named on a line about love is private on every other line too
    names = {n.lower() for line in both.splitlines() if _LOVED.search(line)
             for n in _NAME.findall(line) if n.lower() not in _NO_NAME and not _LOVED.fullmatch(n)}

    def private(text: str) -> bool:
        return bool(_PRIVATE.search(text)) or any(re.search(rf"\b{re.escape(n)}\b", text, re.I) for n in names)
    for line in str(context.get("core") or "").splitlines():
        fact = line[2:].strip() if line.startswith("- ") else ""
        if fact and not _ABOUT_APPY.search(fact) and not private(fact):
            seeds.append(Seed(f"memory:{fact.lower()}", _short(f"something you know: {fact}"),
                              MEMORY_WEIGHT))
    for line in str(context.get("index") or "").splitlines():
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 3 or not parts[2] or parts[0] in SKIP_NOTES or _ABOUT_APPY.search(line) or private(line):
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
    text = (f"the weather, already checked (no need to look it up): {data.get('city') or 'outside'}, "
            f"{round(temp)} °C")
    if feels is not None and abs(feels - temp) >= 3:
        text += f" (feels like {round(feels)})"
    text += f", {sky}" if sky else ""
    if coming and not _NOTABLE_SKY.search(sky):
        text += f"; {coming['condition']} expected around {coming.get('time')}"
    return [Seed(f"weather:{today.isoformat()}", text, WEATHER_WEIGHT, fresh_s=WEATHER_FRESH_S)]


# -- picking -----------------------------------------------------------------------------

def note(seed: str | None) -> str:
    """The seed as the paragraph that goes after the message, or "" without one. PR #50's
    compaction drops a trailing paragraph starting with NOTE_PREFIX from its summaries."""
    return f"{NOTE_PREFIX}{seed}]" if seed else ""


def split_note(text: str) -> tuple[str, str]:
    """(a presence turn's text, its seed note or "")."""
    head, sep, tail = text.partition("\n\n" + NOTE_PREFIX)
    return (head, NOTE_PREFIX + tail) if sep else (text, "")


def is_greeting(text: str) -> bool:
    """The whole message is a greeting: hello words, his name for Appy, fillers."""
    words = re.findall(r"[a-z']+", (text or "").lower())
    hello = any(w in _HELLO_WORDS for w in words) or _HELLO_PHRASES.search(text or "")
    return bool(words and hello and all(w in _HELLO_WORDS or w in _HELLO_FILLER for w in words))


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def _recent(at: float | None, now: float, span: float) -> bool:
    """Whether `at` is within `span` of `now`. Either way: a time ahead of a clock that was set
    back doesn't count for ever."""
    return at is not None and abs(now - at) < span


def _times(data) -> dict[str, float]:
    """The hash -> time entries of a state file's object, without any broken ones."""
    times = {}
    for key, at in data.items() if isinstance(data, dict) else ():
        try:
            times[str(key)] = float(at)
        except (TypeError, ValueError, OverflowError):
            continue
    return times


class GreetingSeeds:
    """Picks one seed per greeting from what `sources` gathered, never one picked within
    COOLDOWN_S. Thread-safe: presence picks from its own thread."""

    def __init__(self, sources: list[Callable[[], list[Seed]]], state_file: Path = STATE_FILE,
                 clock: Callable[[], float] = time.time, rng: random.Random | None = None,
                 today: Callable[[], date] = date.today):
        self._sources = sources
        self._state_file = Path(state_file)
        self._clock = clock
        self._today = today
        self._rng = rng or random.Random()
        self._lock = threading.Lock()
        self._seeds: list[Seed] = []
        self._gathered_at: float | None = None
        self._gathering: threading.Thread | None = None
        self._refreshed = threading.Event()
        self._stop = threading.Event()
        self._memo: dict[str, tuple[float, str]] = {}
        self._first_turn_done = False
        self._save_lock = threading.Lock()
        # hash of a seed's key -> when it was picked, and when he answered an opener about it
        self._used, self._rest = self._load()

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

    def start(self, every_s: float = REFRESH_S) -> None:
        """Gather now and every `every_s` after, in a background thread."""
        def loop():
            while not self._stop.is_set():
                self.refresh()
                self._stop.wait(every_s)
        threading.Thread(target=loop, daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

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
        now, today = self._clock(), self._today()
        with self._lock:
            if purpose and purpose in self._memo and now - self._memo[purpose][0] < MEMO_S:
                return self._memo[purpose][1]
            age = None if self._gathered_at is None else now - self._gathered_at
            fresh = [s for s in self._seeds
                     if self._is_free(s.key, now)
                     and (s.fresh_s is None or age <= s.fresh_s)
                     and (s.day is None or (today - s.day).days <= JOURNAL_DAYS)]
            seed = self._rng.choices(fresh, [s.weight for s in fresh])[0] if fresh else None
            text = seed.render(today) if seed else None
            if seed is not None:
                self._used[_hash(seed.key)] = now
                if purpose:
                    self._memo[purpose] = (now, text)
        if age is None or age > REFRESH_S:  # next time it's fresher; this greeting doesn't wait
            self.refresh_async()
        if seed is None:
            return None
        self._save()
        return text

    # the cooldown, shared with Appy's openers (presence/topics.py, 4.4 PR 3): a thing an opener
    # brought up isn't a greeting's seed for COOLDOWN_S, and the other way round

    def is_fresh(self, key: str) -> bool:
        """Whether the thing with this key wasn't brought up within COOLDOWN_S, or answered
        within REST_S."""
        with self._lock:
            return self._is_free(key, self._clock())

    def _is_free(self, key: str, now: float) -> bool:  # with the lock held
        hashed = _hash(key)
        return not (_recent(self._used.get(hashed), now, COOLDOWN_S)
                    or _recent(self._rest.get(hashed), now, REST_S))

    def use(self, key: str) -> None:
        """The thing with this key was brought up now (saved, as a pick is)."""
        with self._lock:
            self._used[_hash(key)] = self._clock()
        self._save()

    def rest(self, key: str) -> None:
        """He answered an opener about the thing with this key: not brought up for REST_S, by an
        opener or a greeting (saved, as a pick is)."""
        with self._lock:
            self._rest[_hash(key)] = self._clock()
        self._save()

    def first_turn(self, text: str) -> str:
        """The seed note for Tudor's first message of the session when the whole message is a
        greeting ("hey bud", "morning"), else "" (a request first: no seed this session)."""
        if self._first_turn_done:
            return ""
        self._first_turn_done = True
        return note(self.pick("text")) if is_greeting(text) else ""

    # the state file

    def _load(self) -> tuple[dict[str, float], dict[str, float]]:
        """(the cooldowns, the rests): {hash: time, ..., "rest": {hash: time}}, no "rest" in an
        older file."""
        try:
            data = dict(json.loads(self._state_file.read_text(encoding="utf-8")))
            rest = data.pop("rest", None)
            return _times(data), _times(rest)
        except FileNotFoundError:
            return {}, {}
        except Exception as exc:
            print(f"[seeds] ignoring {self._state_file}: {type(exc).__name__}")
            return {}, {}

    def _save(self) -> None:
        """Both maps as they are now, without what's over. One save at a time, so an older one
        never lands on a newer."""
        with self._save_lock:
            with self._lock:
                now = self._clock()
                self._used = {k: t for k, t in self._used.items() if _recent(t, now, COOLDOWN_S)}
                self._rest = {k: t for k, t in self._rest.items() if _recent(t, now, REST_S)}
                state = {**self._used, **({"rest": dict(self._rest)} if self._rest else {})}
            self._write(state)

    def _write(self, state: dict) -> None:
        tmp = None
        try:
            self._state_file.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self._state_file.parent, prefix=self._state_file.name,
                                       suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(state, f)
            os.replace(tmp, self._state_file)
        except OSError as exc:
            print(f"[seeds] couldn't save {self._state_file}: {exc}")
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass


# -- Appy's wiring -------------------------------------------------------------------------

_active: GreetingSeeds | None = None
_expected = False
# hello_note's stand-in while the seeds aren't in yet: fill_later swaps it at the turn
LATER = "[greeting seed: at the turn]"


def install(seeds: GreetingSeeds | None) -> None:
    """The seeds presence's hello picks from (presence.turns.hello_turn); None: no seeds."""
    global _active
    _active = seeds


def expect(on: bool = True) -> None:
    """main.py, before presence starts: seeds are coming (install), so a hello built before
    they're gathered gets LATER, filled at its turn. Seen live 11 Dec: the camera saw Tudor
    in Appy's first second, before the seeds existed, and the day's first hello had none."""
    global _expected
    _expected = on


def hello_note() -> str:
    """The seed note for presence's hello ("" without one), to go after its text as its own
    paragraph (main.py splits it off with split_note). LATER while expected seeds aren't
    gathered yet: this runs on the camera's thread, which never waits."""
    if _active is not None and _active.wait_refreshed(0):
        return note(_active.pick("hello"))
    return LATER if _expected or _active is not None else ""


def fill_later(text: str, wait_s: float = LATER_WAIT_S) -> str:
    """`text` with a trailing LATER swapped for a seed note, waiting up to `wait_s` for the
    first gathering (main.py, at the turn); without one, just taken off. Else `text`."""
    tail = "\n\n" + LATER
    if not text.endswith(tail):
        return text
    head = text[:-len(tail)]
    seeds = _active
    seed = note(seeds.pick("hello")) if seeds is not None and seeds.wait_refreshed(wait_s) else ""
    return head + (f"\n\n{seed}" if seed else "")


def start(desk, memory_context: Callable[[], dict | None] | None, get_weather: Callable[[], str],
          state_file: Path = STATE_FILE, today: Callable[[], date] = date.today,
          settled: Callable[[], frozenset[str]] | None = None) -> GreetingSeeds:
    """The seeds from Appy's desk (a DeskView, or None), long-term memory (its `context`
    method, read afresh at each gathering, or None) and the weather, installed for presence's
    hello and gathered in the background from now on. `settled` gives the keys of the settled
    lines, asked once per gathering."""
    def journal():
        # Not without projects: with the Mac away, the first hello would wait for one more timeout
        ask = settled is not None and desk is not None and desk.projects()
        return journal_seeds(desk, today(), settled() if ask else frozenset())

    def tasks():
        return task_seeds(desk)

    def memory():
        return memory_seeds(memory_context() if memory_context else None)

    def weather():
        return weather_seeds(get_weather, today())

    seeds = GreetingSeeds([journal, tasks, memory, weather], state_file, today=today)
    install(seeds)
    seeds.start()
    return seeds
