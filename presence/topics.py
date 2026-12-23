"""What Appy's openers are about (Appy 4.4 PR 3): one real thing per line, picked by code from
material gathered in the background, the greeting_seeds.py pattern. See
docs/superpowers/specs/2026-12-12-proactivity-design.md, "What an opener is about".

- moment: a journal win or event of the last 30 days, recalled ("Remember that edge run on
  Fifi?", Tudor's example).
- follow_up: a journal or note line that describes a fix or a change, to ask how it held up
  ("How's the hot glue holding up on the modules?"). Never a to-do: nothing was done yet.
- idea: a note or spec line, for an opinion of Appy's own ("That old Samsung tablet...").
- memory: what the greeting seeds take from long-term memory.

Regexes, not a model, sort the lines (the spec leaves it to the builder): the greeting seeds'
win and to-do words already work on the same journals. A thing brought up isn't brought up
again for greeting_seeds.COOLDOWN_S, through the greeting seeds' own used-map and keys, so a
greeting and an opener never both bring up the same thing; once he answered an opener, its thing
rests for greeting_seeds.REST_S (`Answered`). A line that a later one or a release
settled (the Mac's idle pass, appy_memory/threads.py) is only still a moment. A source that fails
(the Mac down, a broken journal) only adds nothing: fewer kinds rotate.
"""
from __future__ import annotations

import json
import random
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Callable, Iterable

import greeting_seeds as gs
from presence.remarks import REPLY_S

JOURNAL_DAYS = 30   # journal lines this recent can come up
REFRESH_S = 20 * 60
NEW_THREAD_S = 2 * 86400  # a loose end first seen on the Mac this recently isn't asked about yet
HIS_TURNS = ("voice", "text")       # main.py's sources for a turn of his (Dummy's mic: "voice" too)
DESK_TOOLS = frozenset({"desk", "desk_add"})  # filing what he answered; any other tool is a command

# a journal line about something that happened, beside the seeds' win words
_EVENT = re.compile(r"\b(fell|broke|crash\w*|first|record|finally)\b", re.I)
# a line that describes a fix or a change, worth a "how's it holding up?". "caused by" and
# "cold joint": a cause found is a fix made (the 12 Dec desk: "Voltage drop issue was caused by
# a cold joint")
_CHANGE = re.compile(r"\b(glue[d]?|hot glue|replac\w+|swap\w*|switch\w*|reprint\w*|re-?solder\w*"
                     r"|fix\w*|redesign\w*|rewir\w*|upgrad\w*|install\w*|added|mounted|spacers?"
                     r"|caused by|cold joints?)\b", re.I)
_NOT_AN_IDEA = re.compile(r"\bjv\d|\bremind", re.I)  # version lines, reminders
# a spec line, or its heading, about what isn't there (yet), beside the seeds' to-do words. Wide:
# a miss tells the model an unbuilt part is in place, a false hit only leaves that out
_PLANNED = re.compile(r"\b(will|plan(s|ned|ning)?|later|future|roadmap|not|yet|going to|to be|next|upcoming"
                      r"|coming|soon|eventually|someday|maybe|perhaps|might|would|could|should|in progress|wip"
                      r"|unfinished|ideas?|goals?|wish\w*|tb[cd]|pending|waiting|missing|broken|needs?|wants?)\b"
                      r"|['\u2019]ll\b|n['\u2019]t\b|\?", re.I)


@dataclass(frozen=True)
class Topic:
    key: str     # what "the same thing" means for the cooldown (greeting seeds' key format)
    kind: str    # one of presence.openers.KINDS
    text: str    # what the model is told; "{ago}" becomes how long ago `day` was
    day: date | None = None
    # what else the code needs once it's said (a loose end's thread, for loose_ends.LooseEnds)
    data: dict | None = field(default=None, compare=False, hash=False)
    # the same thing under other keys (a loose end is also a greeting seed's task:<id>, or a
    # journal moment): fresh only if all are, and picking uses them all (4.4 PR 4 review)
    aliases: tuple = ()

    def render(self, today: date) -> str:
        return self.text.replace("{ago}", gs._ago(self.day, today)) if self.day else self.text


# -- sources: each returns a list of topics, and may raise (OpenerTopics catches) ----------

def _part(desk, slug: str, part: str) -> str:
    data = json.loads(desk.client.read(slug, part))
    return str(data.get("text") or "") if isinstance(data, dict) else ""


def _bullets(text: str) -> list[str]:
    return [line[2:].strip() for line in text.splitlines() if line.startswith("- ")
            and line[2:].strip()]


def settled_keys(client) -> frozenset[str]:
    """The keys of the lines that a later line or a release settled; none with the Mac away or
    anything broken. The Mac takes the same words in a note and in the journal, with or without
    the full stop, as one line: here they're all of them."""
    keys = set()
    try:
        for s in (client.settled() if client is not None else None) or []:
            line = str(s["line"]).strip()
            bare = line.rstrip(" .")
            keys |= {gs.line_key(source, s["project"], text)
                     for source in ("journal", "note") for text in (line, bare, bare + ".")}
    except Exception as exc:
        print(f"[openers] settled: {type(exc).__name__}: {exc}")
        return frozenset()
    return frozenset(keys)


def _projects(desk, recent: date | None = None) -> list[tuple[str, str]]:
    """(slug, title) of each project; with `recent`, only those changed in the last
    JOURNAL_DAYS (their journals are the ones with recent lines)."""
    found = []
    for project in desk.projects() or []:
        slug = project.get("slug")
        changed = str(project.get("changed") or "")
        if not slug or (recent and changed and gs._days_before(changed, recent) > JOURNAL_DAYS):
            continue
        found.append((slug, project.get("title") or slug))
    return found


def _journal(desk, today: date):
    """(slug, title, day, entry) for each recent journal line that isn't a to-do or a spec
    change."""
    for slug, title in _projects(desk, today):
        for day, entry in gs.journal_entries(_part(desk, slug, "journal")):
            if ((today - day).days <= JOURNAL_DAYS
                    and not entry.lower().startswith("spec:") and not gs._TODO.search(entry)):
                yield slug, title, day, entry


def _journal_topic(kind, slug, title, day, entry) -> Topic:
    return Topic(gs.line_key("journal", slug, entry), kind,
                 gs._short(f"from his {title} journal, {{ago}}: {entry}"), day)


def _notes(desk):
    """(slug, title, text) for each note line ("- 2026-12-05 · text": the date dropped)."""
    for slug, title in _projects(desk):
        for line in _bullets(_part(desk, slug, "notes")):
            _, sep, text = line.partition(" · ")
            yield slug, title, (text if sep else line).strip()


def _spec_lines(desk, slug: str):
    """(line, whether it or a heading it's under says it's still planned) for each spec line."""
    def planned(text: str) -> bool:
        return bool(_PLANNED.search(text) or gs._TODO.search(text))

    under = 0  # the level of the planned heading we're under: it covers its sub-headings
    for line in _part(desk, slug, "spec").splitlines():
        heading = re.match(r"(#+)\s+(.*)", line)
        if heading:
            level = len(heading[1])
            if level <= under:
                under = 0
            if not under and level > 1 and planned(heading[2]):  # level 1 is the project's title
                under = level
        for text in _bullets(line):
            yield text, bool(under) or planned(text)


def moment_topics(desk, today: date) -> list[Topic]:
    if desk is None:
        return []
    return [_journal_topic("moment", *line) for line in _journal(desk, today)
            if gs._WIN.search(line[3]) or _EVENT.search(line[3])]


def follow_up_topics(desk, today: date, settled: frozenset[str] = frozenset()) -> list[Topic]:
    if desk is None:
        return []
    topics = [_journal_topic("follow_up", *line) for line in _journal(desk, today)
              if _CHANGE.search(line[3])]
    topics += [Topic(gs.line_key("note", slug, text), "follow_up",
                     gs._short(f"from his {title} notes: {text}"))
               for slug, title, text in _notes(desk)
               if text and _CHANGE.search(text) and not gs._TODO.search(text)]
    return [t for t in topics if t.key not in settled]


def idea_topics(desk, today: date, settled: frozenset[str] = frozenset()) -> list[Topic]:
    if desk is None:
        return []
    lines = [(slug, title, "notes", text) for slug, title, text in _notes(desk)
             if gs.line_key("note", slug, text) not in settled]
    for slug, title in _projects(desk):
        # Said to be there: Appy asked about finished parts as if they were still to be built
        lines += [(slug, title, "spec" if planned else "spec (how it is today, already in place)", text)
                  for text, planned in _spec_lines(desk, slug)]
    return [Topic(f"idea:{slug}:{text.lower()}", "idea", gs._short(f"from his {title} {part}: {text}"),
                  # the loose end on the same line is the same thing
                  aliases=(gs.line_key("note", slug, text),) if part == "notes" else ())
            for slug, title, part, text in lines
            if text and not _CHANGE.search(text) and not _NOT_AN_IDEA.search(text)]


def loose_end_topics(client, today: date, settled: frozenset[str] = frozenset()) -> list[Topic]:
    """The Mac's loose ends (appy_memory/threads.py, 4.4 PR 4): an open task, or a note or journal
    line nothing later resolved. One asked on the Mac within the cooldown (by another laptop,
    or before a restart lost the seeds) is left alone."""
    threads = client.threads() if client is not None else None
    topics = []
    for t in threads or []:
        asked = t.get("asked_at")
        if asked and time.time() - float(asked) < gs.COOLDOWN_S:
            continue
        # 4.4 PR 4 review: a task he filed this morning isn't a loose end yet
        if time.time() - float(t.get("first_seen") or 0) < NEW_THREAD_S:
            continue
        project = str(t.get("project") or "").title()
        line = str(t.get("line") or "").strip()
        if not line:
            continue
        source = str(t.get("source") or "")
        slug = str(t.get("project") or "")
        if source.startswith("task:"):
            text = f"an open task in his {project} project: '{line}'"
            day, aliases = None, (source,)  # greeting_seeds.task_seeds' key
        else:
            aliases = (gs.line_key(source, slug, line),)  # a journal moment / note follow-up
            if aliases[0] in settled:
                continue
            text = f"from his {project} {t.get('source')}, {{ago}}: '{line}'"
            try:
                day = date.fromisoformat(str(t.get("date")))
            except ValueError:
                day, text = None, text.replace(", {ago}", "")
        if t.get("status") == "maybe_done" and t.get("evidence"):
            # live check 12 Dec: put after the task as "but a later line says", 0 of 4 replies
            # mentioned it; said as the point, with what to ask
            where = "notes say" if t.get("evidence_source") == "note" else "journal says"
            text += (f". Since then his {project} {where}: '{t['evidence']}'. So it may be "
                     "done, or partly: say what you read and ask whether it's done")
        topics.append(Topic(f"thread:{t['id']}", "loose_end", text, day, data=dict(t),
                            aliases=aliases))
    return topics


def memory_topics(context: dict | None) -> list[Topic]:
    return [Topic(seed.key, "memory", seed.text) for seed in gs.memory_seeds(context)]


# -- picking -----------------------------------------------------------------------------

class OpenerTopics:
    """What each opener kind has to talk about, gathered in the background; pick() hands out one
    thing not brought up within greeting_seeds.COOLDOWN_S (through `seeds`, the greeting
    seeds' cooldown; without them, one of its own). `ask_settled` gives the keys of the settled
    lines, asked once at the start of each refresh: `settled`, for the sources."""

    def __init__(self, seeds: gs.GreetingSeeds | None,
                 sources: dict[str, Callable[[], list[Topic]]],
                 today: Callable[[], date] = date.today, rng: random.Random | None = None,
                 clock: Callable[[], float] = time.time,
                 ask_settled: Callable[[], frozenset[str]] = frozenset):
        self._ask_settled, self.settled = ask_settled, frozenset()
        self._seeds, self._sources, self._today = seeds, sources, today
        self._rng, self._clock = rng or random.Random(), clock
        self._lock = threading.Lock()
        self._topics: list[Topic] = []
        self._own_used: dict[str, float] = {}  # without seeds
        self._stop = threading.Event()

    def refresh(self) -> None:
        self.settled = self._ask_settled()
        topics: list[Topic] = []
        for kind, source in self._sources.items():
            try:
                topics += [t for t in source() if t.kind == kind]
            except Exception as exc:
                print(f"[openers] {kind}: {type(exc).__name__}: {exc}")
        with self._lock:
            self._topics = list({(t.kind, t.key): t for t in topics}.values())

    def start(self, every_s: float = REFRESH_S) -> None:
        """Gather now and every `every_s` after, in a background thread."""
        def loop():
            while not self._stop.is_set():
                self.refresh()
                self._stop.wait(every_s)
        threading.Thread(target=loop, daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def kinds(self) -> list[str]:
        """The kinds that have something fresh to talk about."""
        return list(dict.fromkeys(t.kind for t in self._fresh()))

    def pick(self, kind: str, prefer: Callable[[Topic], bool] | None = None) -> Topic | None:
        """One fresh thing of this kind, at random, now used up; None when there's none. With
        `prefer`, one it likes if there is any (Dummy's loose ends at the workbench)."""
        fresh = [t for t in self._fresh() if t.kind == kind]
        if not fresh:
            return None
        if prefer is not None:
            fresh = [t for t in fresh if prefer(t)] or fresh
        topic = self._rng.choice(fresh)
        for key in (topic.key, *topic.aliases):
            if self._seeds is not None:
                self._seeds.use(key)
            else:
                self._own_used[key] = self._clock()
        return topic

    def render(self, topic: Topic) -> str:
        return topic.render(self._today())

    def _fresh(self) -> list[Topic]:
        with self._lock:
            topics = list(self._topics)
        today = self._today()
        return [t for t in topics if all(self._is_fresh(k) for k in (t.key, *t.aliases))
                and (t.day is None or t.kind == "loose_end"  # an old bug is still open
                     or (today - t.day).days <= JOURNAL_DAYS)]

    def _is_fresh(self, key: str) -> bool:
        if self._seeds is not None:
            return self._seeds.is_fresh(key)
        return self._clock() - self._own_used.get(key, -gs.COOLDOWN_S) >= gs.COOLDOWN_S


class Answered:
    """Whether he answered the opener just said: his next turn, within REPLY_S of it, and no
    command (no tool but the desk's). Its topic then rests, under all its keys. The clock is
    main.py's for his turns."""

    def __init__(self, seeds: gs.GreetingSeeds | None, clock: Callable[[], float] = time.monotonic):
        self._seeds, self._clock = seeds, clock
        self._lock = threading.Lock()
        self._said: tuple[Topic, float] | None = None  # waiting for his next turn, and since when

    def said(self, topic: Topic) -> None:
        with self._lock:
            self._said = (topic, self._clock())

    def turn_done(self, source: str, tools_used: Iterable[str], at: float | None = None) -> None:
        """A turn that ended well, his or Appy's own, which came in `at` (None: now): before the
        opener was over, it's no answer to it."""
        with self._lock:
            said, self._said = self._said, None
        if said is None or self._seeds is None or source not in HIS_TURNS:
            return
        topic, since = said
        came = self._clock() if at is None else at
        if not 0 <= came - since <= REPLY_S or not DESK_TOOLS.issuperset(tools_used):
            return
        for key in (topic.key, *topic.aliases):
            self._seeds.rest(key)

    def not_an_answer(self) -> None:
        """His next turn was a command that code did, with no model turn."""
        with self._lock:
            self._said = None


def build(seeds: gs.GreetingSeeds | None, desk, client, memory_context: Callable[[], dict | None] | None,
          today: Callable[[], date] = date.today) -> OpenerTopics:
    """What Appy's openers talk about, from his desk (a DeskView and its DeskClient, or None) and
    long-term memory (its `context` method, or None). Not started yet."""
    topics = OpenerTopics(seeds, {
        "moment": lambda: moment_topics(desk, today()),
        "follow_up": lambda: follow_up_topics(desk, today(), topics.settled),
        "idea": lambda: idea_topics(desk, today(), topics.settled),
        "memory": lambda: memory_topics(memory_context() if memory_context else None),
        "loose_end": lambda: loose_end_topics(client, today(), topics.settled)},
        today=today, ask_settled=lambda: settled_keys(client))
    return topics
