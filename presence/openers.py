"""When Appy starts a conversation on his own (Appy 4.4 PR 3): the opener clock and which kind
of opener comes next. Pure rules with a clock; presence/remarks.py asks them, and
presence/__init__.py turns what's due into a turn. See
docs/superpowers/specs/2026-12-12-proactivity-design.md, "PR 3".

- Openers come after a random quiet stretch (Tudor, 12 Dec: "randomize the time... so it
  doesn't feel scripted"): the first wait is 4-15 min, and after each opener the next one grows
  by x1.5-2.5, so a long quiet afternoon doesn't get a line every few minutes. Anything he says
  starts it over from 4-15 min.
- What breaks the quiet: any speech the ear hears (a phone call, a visitor), except while music
  plays: then the ear hears lyrics, so only his own turns count. Appy's own lines don't.
- An opener or event line he doesn't answer within REPLY_S counts as ignored; two in a row and
  the next due line is one dry "I'll leave you to it" (Tudor's "Alright, you're in no mood for
  conversation."), then nothing new for an hour, or until he speaks first.
"""
from __future__ import annotations

import random
import threading
import time
from typing import Callable

from presence.remarks import REPLY_S

# loose_end: 4.4 PR 4; "screen": what he's on, on the laptop (4.5 PR 5, presence/screen.py)
KINDS = ("room", "moment", "follow_up", "idea", "memory", "loose_end", "screen")


class OpenerClock:
    def __init__(self, clock: Callable[[], float] = time.monotonic,
                 rng: random.Random | None = None, first=(240.0, 900.0), grow=(1.5, 2.5),
                 reply_s: float = REPLY_S, backoff_s: float = 3600.0, ignored_max: int = 2):
        self._clock, self._rng = clock, rng or random.Random()
        self._first, self._grow = first, grow
        self._reply_s, self._backoff_s, self._ignored_max = reply_s, backoff_s, ignored_max
        self._lock = threading.Lock()
        self._quiet_from = clock()
        self._gap = self._rng.uniform(*first)
        self._awaiting: list[float] = []  # when each line still waiting for his answer was said
        self._ignored = 0
        self._backed_off_until: float | None = None

    # what happened

    def heard(self, music: bool) -> None:
        """The ear heard speech. With music on it's most likely lyrics: the quiet goes on."""
        if not music:
            with self._lock:
                self._fresh(self._clock())

    def his_turn(self) -> None:
        """A turn of his: a fresh quiet stretch, the answer to any line waiting for one, and the
        end of a back-off (he spoke first)."""
        with self._lock:
            self._fresh(self._clock())
            self._awaiting, self._ignored, self._backed_off_until = [], 0, None

    def said(self, kind: str, asks: bool = True) -> None:
        """An "opener", "event" or "backoff" line was said. `asks`: it asked him something; a
        statement ("The sun's been down for hours.") waits for no answer, so it's never ignored
        (4.4 PR 3 review: two of those led to "you're in no mood for conversation")."""
        with self._lock:
            now = self._clock()
            self._expire(now)
            if kind == "opener":
                self._quiet_from = now
                self._gap *= self._rng.uniform(*self._grow)
                if asks:
                    self._awaiting.append(now)
            elif kind == "event" and asks:
                self._awaiting.append(now)
            elif kind == "backoff":
                self._backed_off_until = now + self._backoff_s
                # the random gap counts from the end of the hour, so the first line after it
                # isn't on the hour mark (scripted, spec anti-goals)
                self._quiet_from = self._backed_off_until
                self._ignored, self._awaiting = 0, []

    def pushed(self, min_s: float = 240.0) -> None:
        """Appy said something else (a remark, a hello, a reminder, an event line): no opener
        within min_s of it (4.4 PR 3 review: one came 30 s after a remark, and after every
        hello). Never brings one closer."""
        with self._lock:
            now = self._clock()
            self._quiet_from = max(self._quiet_from, now - self._gap + min_s)

    def left(self) -> None:
        """He left the room: lines he didn't answer before he went weren't ignored (review: he
        came back to "Welcome back" and, 30 s later, the back-off line). A back-off stays."""
        with self._lock:
            self._awaiting, self._ignored = [], 0

    def skip_opener(self) -> None:
        """An opener came due with nothing to talk about: wait the grown gap, nothing awaited."""
        with self._lock:
            self._quiet_from = self._clock()
            self._gap *= self._rng.uniform(*self._grow)

    # what's due

    def opener_due(self) -> bool:
        with self._lock:
            now = self._clock()
            self._expire(now)
            return not self._backed_off(now) and now - self._quiet_from >= self._gap

    def event_ok(self) -> bool:
        with self._lock:
            now = self._clock()
            self._expire(now)
            return not self._backed_off(now)

    def backoff_due(self) -> bool:
        with self._lock:
            now = self._clock()
            self._expire(now)
            return self._ignored >= self._ignored_max and not self._backed_off(now)

    def _fresh(self, now: float) -> None:
        self._quiet_from, self._gap = now, self._rng.uniform(*self._first)

    def _expire(self, now: float) -> None:
        """Lines older than reply_s with no turn of his since count as ignored."""
        late = [at for at in self._awaiting if now - at > self._reply_s]
        if late:
            self._ignored += len(late)
            self._awaiting = [at for at in self._awaiting if now - at <= self._reply_s]

    def _backed_off(self, now: float) -> bool:
        return self._backed_off_until is not None and now < self._backed_off_until


class Kinds:
    """Picks each opener's kind like presence.turns.Angles: every kind that has material gets a
    turn before any comes again, and never the same one twice in a row (unless it's all there
    is)."""

    def __init__(self, rng: random.Random | None = None):
        self._rng = rng or random.Random()
        self._used: set[str] = set()
        self._last: str | None = None
        self._lock = threading.Lock()

    def pick(self, available: list[str]) -> str | None:
        with self._lock:
            if not available:
                return None
            fresh = [k for k in available if k not in self._used and k != self._last]
            if not fresh:  # round done: start another, still not the last one again
                self._used.clear()
                fresh = [k for k in available if k != self._last] or list(available)
            pick = self._rng.choice(fresh)
            self._used.add(pick)
            self._last = pick
            return pick
