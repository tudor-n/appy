"""What Appy says about Claude Code on his own (4.5 piece 3b, Tudor's option A; and 3c's running hot).

Like printer_news.py, it queues self-started "claude" turns and main.py reports back
(`result`, `hello_result`). The rules:
- **Needs you** (a permission prompt, a question, input, a failure): always said, in focus mode
  too, after SETTLE_S (a prompt he answers at once isn't announced: its PostToolUse, or a prompt
  or Stop, moves the session on first). A session still waiting REPEAT_S after it was said gets
  one more line, never a third. Dropped because he spoke, it comes again once he's quiet: it's
  never lost to the stale rule. Answered at any point (pending, kept for the hello, queued), the
  line is withdrawn: `changed` drops it, and main asks `recheck()` just before saying a queued one.
  A session whose claude process is gone isn't announced or repeated.
  Not caught: a tool he approves within SETTLE_S that then runs longer than that (a long Bash
  command): its PostToolUse comes only when it's done, so that wait is still announced once.
- **Finished:** only a turn that ran FINISH_MIN_S or more, of a session he isn't looking at
  (main's `looking`: the active window and presence at the desk). Banter only (it waits out focus
  mode while it's still true); dropped because he spoke, it's gone.
- **Running hot:** a usage window over 80% (then 95%, the last), once per window per threshold
  (UsageStore.warned, when said). Said in focus mode too; main brings the card up with it.
- Lines arriving within MERGE_S of each other go out as one turn.
- **Out of the room:** they wait; back, the hello takes them (`take_kept`), else after
  HELLO_WAIT_S they come on their own as one "while you were out" turn, never dropped as stale.
- Every line is checked again just before it goes: the session still in the state it was said
  for, the window still hot.
Only the project, the branch and the state reach the prompt; never the payload's text.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, replace
from typing import Callable

from claude_usage import SAME_WINDOW_S
from clocks import since_boot
from printer_news import HUSHED_S

SETTLE_S = 5.0       # a "needs you" waits this long first: answered by then, nothing's said
MERGE_S = 3.0        # lines this close together are one
MERGE_MAX_S = 15.0   # ...but nothing waits longer than this for the merging to stop
RETRY_S = (60.0, 300.0, 900.0)  # between tries when the model couldn't say it (as printer_news)
REPEAT_S = 600.0     # still waiting this long after it was said: once more
# a shorter turn finishing isn't news. It was 60 s: 107 of December's 142 finishes were under 5 min,
# the same line again and again; APPY_CLAUDE_FINISH_MIN (minutes) changes it
FINISH_MIN_S = 600.0
HELLO_WAIT_S = 10.0  # back in the room: the hello has this long to take the kept lines
IN_FLIGHT_S = 120.0  # a queued line never reported back is free again after this
BUSY_S = 120.0       # a turn that never ends stops blocking after this
TICK_S = 0.5
READ_EVERY_S = 5.0    # how often to look whether he has a finished session in front of him
MAX_LINES = 5

NEED_WORDS = {"permission_prompt": "needs his permission",
              "elicitation_dialog": "is asking him a question",
              "agent_needs_input": "needs his input",
              "stop_failure": "stopped with an error"}


@dataclass
class Item:
    kind: str                 # "needs" | "finished" | "hot"
    key: str                  # the session id, or "usage:<window>"
    arrived: float            # clocks.since_boot
    ready_at: float           # the same: not before this
    project: str = ""
    branch: str = ""
    need: str = ""            # a NEED_WORDS key
    state: str = ""           # the session's state it was said for...
    since: float = 0.0        # ...and since when (wall)
    repeat: bool = False
    minutes: int = 0          # how long a finished turn ran
    window: str = ""
    threshold: int = 0
    pct: float = 0.0
    resets_at: int = 0
    away: bool = False        # came up while he was out
    first: float | None = None  # a repeat: when it was said the first time (clock)


def _name(item: Item) -> str:
    name = item.project or "a session"
    if item.branch and item.branch not in ("main", "master") and item.branch != item.project:
        name += f" (branch {item.branch})"
    return name


def _ago(item: Item, now: float | None) -> str:
    minutes = 10 if now is None or item.first is None else max(10, round((now - item.first) / 60))
    return ("ten minutes" if minutes < 15 else f"{minutes} min" if minutes < 90
            else f"{round(minutes / 60)} h") + " ago"


def _fact(item: Item, now: float | None = None) -> str:
    """One item as a clause: "Claude on appy-44 needs his permission". `now`: the clock, for how
    long ago a repeat is."""
    if item.kind == "hot":
        from claude_usage import WINDOW_WORDS, when_words
        what = WINDOW_WORDS.get(item.window, item.window)
        clause = (f"Claude usage: the {what} is at {item.pct:.0f}%, resetting "
                  f"{when_words(item.resets_at, time.time())}")
        return clause + (" (the last warning: nearly out)" if item.threshold >= 95 else
                         " (running hot)")
    who = f"Claude on {_name(item)}"
    if item.kind == "finished":
        return f"{who} finished its turn ({item.minutes} min)"
    need = NEED_WORDS.get(item.need, "needs him")
    if item.repeat:
        return f"{who} is still waiting: it {need}, since about {_ago(item, now)}"
    return f"{who} {need}"


def claude_turn(items: list[Item], now: float | None = None) -> str:
    """The self-started turn's prompt."""
    away = any(i.away for i in items)
    facts = [_fact(i, now) for i in items[:MAX_LINES]]
    if len(items) > MAX_LINES:
        facts.append(f"and {len(items) - MAX_LINES} more")
    lead = ("Tudor just came back; while he was out: " if away else "Claude Code news for Tudor: ")
    how = ("Tell him in one short line, starting \"While you were out\"" if away else
           "Tell him in one short line")
    naming = ", naming each session by its project" if any(i.kind != "hot" for i in items) else ""
    return f"[claude] {lead}" + "; ".join(facts) + f". {how}{naming}; no question, no advice."


def kept_line(items: list[Item], now: float | None = None) -> str:
    """The kept lines, for the hello ("Also tell him: …")."""
    return "while he was out, " + "; ".join(_fact(i, now) for i in items[:MAX_LINES])


class ClaudeNews:
    def __init__(self, queue: Callable[[str, str], None], mode: Callable[[], str],
                 present: Callable[[], bool], sessions, usage=None,
                 looking: Callable[[object], bool] = lambda s: False,
                 clock: Callable[[], float] = since_boot, quiet_s: float = 5.0,
                 finish_min_s: float | None = None):
        self._finish_min_s = FINISH_MIN_S if finish_min_s is None else finish_min_s
        self._queue, self._mode, self._present = queue, mode, present
        self._sessions, self._usage, self._looking = sessions, usage, looking
        self._clock, self._quiet_s = clock, quiet_s
        self._lock = threading.Lock()
        self._pending: dict[str, Item] = {}
        self._kept: dict[str, Item] = {}
        self._in_flight: tuple[list[Item], float] | None = None
        self._trying = False  # main is saying the queued line (recheck)
        self._failed = 0      # lines in a row it tried and couldn't say
        self._hello: list[Item] = []
        self._hello_at = 0.0
        self._told: dict[str, dict] = {}  # sid -> {"since", "at", "repeated"}: a said "needs you"
        self._quiet_from: float | None = None
        self._busy_since: float | None = None
        self._here_since: float | None = None
        self._read_at = 0.0
        self._stop = threading.Event()

    def start(self) -> None:
        def loop():
            while not self._stop.wait(TICK_S):
                try:
                    self.tick()
                except Exception as exc:
                    print(f"[claude] news: {type(exc).__name__}: {exc}")
        threading.Thread(target=loop, daemon=True, name="claude-news").start()

    def stop(self) -> None:
        self._stop.set()

    # -- what happened ----------------------------------------------------------------------------
    def changed(self, session, before: str | None) -> None:
        """Sessions' on_change: a session's state changed."""
        now = self._clock()
        sid = session.id
        item = None
        if session.state in ("waiting", "failed"):
            item = Item("needs", sid, now, now + SETTLE_S, session.project, session.branch,
                        session.kind or "permission_prompt", session.state, session.since)
        elif session.state == "finished" and session.turn_started is not None:
            ran = session.since - session.turn_started
            if ran >= self._finish_min_s and not self._is_looking(session):
                item = Item("finished", sid, now, now, session.project, session.branch,
                            state="finished", since=session.since, minutes=int(round(ran / 60)))
        with self._lock:
            # whatever was said or due for its old state is withdrawn (answered, moved on)
            self._told.pop(sid, None)
            self._pending.pop(sid, None)
            self._kept.pop(sid, None)
            self._hello = [i for i in self._hello if i.key != sid]
            if self._in_flight is not None:
                self._in_flight = ([i for i in self._in_flight[0] if i.key != sid],
                                   self._in_flight[1])
            if item is not None:
                self._pending[sid] = item

    def usage_changed(self) -> None:
        """New usage numbers: a window over a threshold not warned yet is news."""
        if self._usage is None:
            return
        now = self._clock()
        for window, threshold, pct, resets_at in self._usage.hot():
            key = f"usage:{window}"
            with self._lock:
                # held anywhere: due, kept, queued, or in the hello being said
                held = [i for i in (self._pending.get(key), self._kept.get(key),
                                    *(self._in_flight[0] if self._in_flight else ()),
                                    *self._hello)
                        if i is not None and i.key == key]
                if any(i.threshold >= threshold and abs(i.resets_at - resets_at) < SAME_WINDOW_S
                       for i in held):
                    continue
                self._kept.pop(key, None)
                self._pending[key] = Item("hot", key, now, now, window=window, threshold=threshold,
                                          pct=pct, resets_at=resets_at)

    def _is_looking(self, session) -> bool:
        try:
            return bool(self._looking(session))
        except Exception:
            return False

    # -- the loop ---------------------------------------------------------------------------------
    def _drop_read(self, now: float) -> None:
        """A finish held back (focus) that he has had in front of him since is no news."""
        with self._lock:
            if now - self._read_at < READ_EVERY_S:
                return
            self._read_at = now
            held = [i for i in self._pending.values() if i.kind == "finished" and not i.away]
        for item in held:  # outside the lock: reads files
            row = self._sessions.get(item.key)
            if row is not None and self._is_looking(row):
                with self._lock:
                    if self._pending.get(item.key) is item:
                        del self._pending[item.key]

    def tick(self) -> None:
        now = self._clock()
        self._drop_read(now)
        with self._lock:
            if not self._present():
                for item in self._pending.values():
                    item.away = True
                self._kept.update(self._pending)
                self._pending.clear()
                self._here_since = None
                return
            if self._here_since is None:
                self._here_since = now
            if self._kept and now - self._here_since >= HELLO_WAIT_S:  # no hello took them
                for key, item in self._kept.items():
                    self._pending.setdefault(key, item)
                self._kept.clear()
            if self._hello and now - self._hello_at >= IN_FLIGHT_S:  # never reported back
                for item in self._hello:
                    self._pending.setdefault(item.key, item)
                self._hello = []
            if self._in_flight and now - self._in_flight[1] >= IN_FLIGHT_S:
                self._put_back(self._in_flight[0], now)
                self._in_flight = None
            for sid, told in self._told.items():
                if not told["repeated"] and now - told["at"] >= REPEAT_S and sid not in self._pending:
                    told["repeated"] = True
                    self._pending[sid] = replace(told["item"], arrived=now, ready_at=now, repeat=True,
                                                 away=False, first=told["at"])
            busy = self._busy_since is not None and now - self._busy_since < BUSY_S
            quiet = self._quiet_from is None or now - self._quiet_from >= self._quiet_s
            if self._in_flight or self._hello or busy or not quiet or not self._pending:
                return
            newest = max(i.arrived for i in self._pending.values())
            oldest = min(i.arrived for i in self._pending.values())
            if now - newest < MERGE_S and now - oldest < MERGE_MAX_S:
                return
            focus = self._mode() != "banter"
            picked = [i for i in self._pending.values()
                      if i.ready_at <= now and not (focus and i.kind == "finished")]
            for item in picked:
                del self._pending[item.key]
        if not picked:
            return
        items = [i for i in picked if self._relevant(i)]  # outside the lock: reads files
        if not items:
            return
        items.sort(key=lambda i: ({"needs": 0, "hot": 1, "finished": 2}[i.kind], i.arrived))
        with self._lock:
            self._in_flight = (items, now)
        self._queue("claude", claude_turn(items, now))

    def _relevant(self, item: Item) -> bool:
        if item.kind == "hot":
            return (self._usage is not None
                    and not self._usage.is_warned(item.window, item.threshold, item.resets_at)
                    and self._usage.still_hot(item.window, item.threshold, item.resets_at))
        row = self._sessions.get(item.key)
        if row is None or row.state != item.state or row.since != item.since:
            return False
        if not self._sessions.is_alive(item.key):  # its claude crashed or was closed
            return False
        if item.kind == "finished":
            return item.away or not self._is_looking(row)
        return True

    def recheck(self) -> str | None:
        """Just before main says the queued line: the turn's prompt again, from the lines still
        true (answered or moved on since: withdrawn), or None when none is (main drops it)."""
        with self._lock:
            if self._in_flight is None:
                return None
            items, at = self._in_flight
        items = [i for i in items if self._relevant(i)]
        with self._lock:
            if self._in_flight is None or self._in_flight[1] != at:
                return None
            self._in_flight = (items, at) if items else None
            self._trying = bool(items)
        return claude_turn(items, self._clock()) if items else None

    def _put_back(self, items: list[Item], ready_at: float) -> None:
        """Caller holds the lock: a line that wasn't said. Needs-you, hot and the while-you-were-
        out summary come again; a plain finished line follows the stale rule (gone)."""
        for item in items:
            if item.kind == "finished" and not item.away:
                continue
            self._pending.setdefault(item.key, replace(item, ready_at=ready_at))

    def turn_started(self) -> None:
        with self._lock:
            self._busy_since = self._clock()

    def turn_done(self) -> None:
        with self._lock:
            self._quiet_from, self._busy_since = self._clock(), None

    def in_flight_hot(self) -> bool:
        """The queued line warns of usage running hot: main brings the card up with it."""
        with self._lock:
            return bool(self._in_flight and any(i.kind == "hot" for i in self._in_flight[0]))

    def result(self, said: bool, cut: bool = False, hushed: bool = False) -> None:
        """What main.py did with the queued line: said, dropped (he spoke meanwhile), or tried and
        failed (the model didn't answer): then it comes again after a pause, as each try shuts his ear.
        `cut`: he talked over it, which is no failure; `hushed`: only to have him quiet."""
        now = self._clock()
        with self._lock:
            flight, self._in_flight = self._in_flight, None
            tried, self._trying = self._trying, False
            if said:
                self._failed = 0
            wait = HUSHED_S if hushed else 0.0
            if tried and not said and not cut:
                wait = RETRY_S[min(self._failed, len(RETRY_S) - 1)]
                self._failed += 1
            if flight is None:
                return
            if not said:
                self._put_back(flight[0], now + wait)
                return
            self._told_locked(flight[0], now)
        self._warned(flight[0])

    def _told_locked(self, items: list[Item], now: float) -> None:
        for item in items:
            if item.kind == "needs" and item.state == "waiting":
                held = self._told.get(item.key)
                if item.repeat and held:
                    held["repeated"] = True
                else:
                    self._told[item.key] = {"since": item.since, "at": now, "repeated": item.repeat,
                                            "item": item}

    def _warned(self, items: list[Item]) -> None:
        for item in items:
            if item.kind == "hot" and self._usage is not None:
                self._usage.warned(item.window, item.threshold, item.resets_at)

    # -- the hello --------------------------------------------------------------------------------
    def take_kept(self) -> str | None:
        """The lines kept while he was out, for the hello (presence's kept_news)."""
        with self._lock:
            kept = list(self._kept.values())
            self._kept.clear()
        kept = [i for i in kept if self._relevant(i)]
        if not kept:
            return None
        with self._lock:
            self._hello, self._hello_at = self._hello + kept, self._clock()
        return kept_line(kept, self._clock())

    def hello_result(self, said: bool, hushed: bool = False) -> None:
        now = self._clock()
        with self._lock:
            taken, self._hello = self._hello, []
            if not said:
                for item in taken:
                    self._kept.setdefault(item.key, replace(item, ready_at=now + HUSHED_S) if hushed else item)
                return
            self._told_locked(taken, now)
        self._warned(taken)
