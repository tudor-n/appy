"""What Appy brings up on his own about the laptop (Appy 4.5 PR 5, spec
docs/superpowers/specs/2026-12-12-vision-design.md §2c): three event lines and the `screen`
opener kind, read from activity.Activity (PR 2) and said through 4.4's opener machinery
(presence/remarks.py asks event(), presence/__init__.py asks topic()). Pure rules; the spacing,
the kinds' rotation, banter only and backing off are the scheduler's, as for every 4.4 line.

Events, each one real fact:
- a long stretch in one app or project (STRETCH_S, 90 min; a detour under 2 min doesn't end
  it; only time at the desk counts), once per stretch, and not about a place another event
  already had today;
- a notable app just opened (NOTABLE, or APPY_SCREEN_APPS) and in front now;
- back on a Claude Code project after AWAY_DAYS (3) days away, once settled on it (5 min), unless
  they've talked that day while he was on it (Tudor, 31 Dec: "why does he keep saying welcome
  back").
The `screen` opener: what he's on now, for how long (or today's total, when that's the bigger
fact), from 10 min to an hour in it (past that the place is the stretch line's, which then comes
half an hour after the opener at the least), not about a place an event already had today.

Never on a window switch (only polled state past a threshold), never a window title (only the
place activity names: an app, "Claude Code on <repo>"), nothing about messengers (my call: his
chats are his, even by app name). What was said is remembered through the greeting seeds' used
map (`fresh`/`use`, saved across restarts) with keys that carry the day, so each thing is said
at most once a day.
"""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from datetime import date
from typing import Callable

from activity import MESSENGERS, STRETCH_GRACE_S, effective_day, span
from presence.topics import Topic

STRETCH_S = 90 * 60       # a long stretch in one place
AWAY_DAYS = 3             # back on a project after this many days away
OPENED_WITHIN_S = 600     # an app opened this recently counts as "just opened"
BACK_SETTLE_S = 300       # on the project this long first: a glance isn't coming back
OPENER_MIN_S = 600        # in the place this long before it's "what he's on"
OPENER_MAX_S = 3600       # past this, the place is the stretch line's (half an hour later)
TOTAL_MIN_S = 3600        # today's total is the fact when it's at least this
NOTABLE = ("Bambu Studio", "KiCad", "Dummy's app")


@dataclass(frozen=True)
class ScreenEvent:
    kind: str                # "stretch" | "opened" | "back"
    place: str               # "Claude Code on appy", "Bambu Studio"
    fact: str                # what the model is told
    keys: tuple[str, ...]    # the cooldown keys used up once it's said
    # what it was about, kept in memory once said: ("stretch", place, its start) or ("open",
    # when, app). The keys' day turns at 05:00; the same stretch or open isn't told again then
    marks: tuple = ()


def notable_apps(text: str) -> tuple[str, ...]:
    """APPY_SCREEN_APPS ("KiCad, FreeCAD"): the names activity gives the apps (its FRIENDLY
    names, else the .desktop entry's Name). NOTABLE when it's empty; none at all (no "opened"
    lines) for "none", "-", "0" or "off"."""
    if (text or "").strip().lower() in ("none", "-", "0", "off"):
        return ()
    names = tuple(n.strip() for n in (text or "").split(",") if n.strip())
    return names or NOTABLE


class ScreenWatch:
    def __init__(self, activity, notable=NOTABLE,
                 fresh: Callable[[str], bool] | None = None,
                 use: Callable[[str], None] | None = None,
                 today: Callable[[], date] | None = None):
        self.activity = activity
        self.notable = tuple(notable)
        self._notable = {n.lower() for n in self.notable}
        own: dict[str, bool] = {}  # without the seeds: this run's memory
        self._fresh = fresh or (lambda key: key not in own)
        self._use = use or (lambda key: own.__setitem__(key, True))
        self._today = today or (lambda: effective_day(time.time()))
        self._lock = threading.Lock()
        self._said: set[tuple] = set()           # the marks of what was said (ScreenEvent)
        self._topic_marks: dict[str, tuple] = {}  # a topic's key: its stretch's mark
        self._away: dict[tuple[str, str], int | None] = {}  # (day, project): days away
        # where presence has him (where(), the remark rules' clock): a stretch only counts the
        # time he's been at the desk (review: the workbench counted while the laptop showed fifi)
        self._desk_since: float | None = None
        self._off_desk: float | None = None
        self._now = 0.0

    # -- events ----------------------------------------------------------------------------

    def event(self) -> ScreenEvent | None:
        """The screen event due now, if any: back, then opened, then stretch."""
        with self._lock:
            now = self.activity.on_screen()  # one reading: place, stretch and totals agree
            if now is None or self._quiet(now["current"]):
                return None
            cur, place, seconds = now["current"], now["place"], self._held(now["seconds"])
            day = self._today().isoformat()
            # this stretch, as long as a detour under 2 min doesn't end it: said once
            mark = ("stretch", place, now["since"])
            return (self._back(cur, place, seconds, day, mark) or self._opened(place, day, mark)
                    or self._stretch(place, seconds, day, mark))

    def _back(self, cur: dict, place: str, seconds: float, day: str,
              mark: tuple) -> ScreenEvent | None:
        project = cur.get("project")
        if not cur.get("claude") or not project or seconds < BACK_SETTLE_S \
                or place != f"Claude Code on {project}" or mark in self._said:
            return None
        key = f"screen-back:{day}:{project}"
        if not self._fresh(key) or not self._fresh(f"screen-talked:{day}:{project}"):
            return None
        if (day, project) not in self._away:  # it reads files: once per project a day
            self._away[(day, project)] = self.activity.days_away(project)
        days = self._away[(day, project)]
        if days is None or days < AWAY_DAYS:
            return None
        return ScreenEvent("back", place,
                           f"he's back on {project} in Claude Code, after {days} days away "
                           f"from it", (key, f"screen:{day}:{place}"), (mark,))

    def _opened(self, place: str, day: str, mark: tuple) -> ScreenEvent | None:
        if place.lower() not in self._notable:
            return None
        opens = [t for t, app in self.activity.recent_opened(OPENED_WITHIN_S) if app == place]
        if not opens:
            return None
        key = f"screen-opened:{day}:{place}"
        opened = ("open", max(opens), place)
        if not self._fresh(key) or opened in self._said:
            return None
        return ScreenEvent("opened", place, f"he just opened {place} on the laptop",
                           (key, f"screen:{day}:{place}"), (opened, mark))

    def _stretch(self, place: str, seconds: float, day: str,
                 mark: tuple) -> ScreenEvent | None:
        key = f"screen:{day}:{place}"
        # the place's key, as the opener's: one line a day about a place (review: the opener's
        # "for the last 50 min", then the 90-min line about the same place minutes later)
        if seconds < STRETCH_S or mark in self._said or not self._fresh(key):
            return None
        return ScreenEvent("stretch", place, f"he's been in {place} for {span(seconds)} straight",
                           (key,), (mark,))

    def talked(self) -> None:
        """A turn of his: no "welcome back" that day to the project he's on now."""
        with self._lock:
            project = ((self.activity.on_screen() or {}).get("current") or {}).get("project")
            key = f"screen-talked:{self._today().isoformat()}:{project}"
            if project and self._fresh(key):  # it's saved: once a day
                self._use(key)

    def told(self, ev: ScreenEvent | None) -> None:
        """A screen event line was said."""
        if ev is None:
            return
        with self._lock:
            for key in ev.keys:
                self._use(key)
            self._said.update(ev.marks)

    # -- where he is ---------------------------------------------------------------------------

    def where(self, place: str, now: float) -> None:
        """Remarks.tick: where presence has him now (`now` on its clock). Away from the desk
        longer than STRETCH_GRACE_S, the time before doesn't count toward a stretch: the window
        stays in front while he's at the workbench."""
        with self._lock:
            if place == "desk":
                if self._desk_since is None or (self._off_desk is not None
                                                and now - self._off_desk > STRETCH_GRACE_S):
                    self._desk_since = now
                self._off_desk = None
            elif self._off_desk is None:
                self._off_desk = now
            self._now = now

    def _held(self, seconds: float) -> float:
        """The stretch's `seconds`, no more than he's been at the desk (if presence says)."""
        if self._desk_since is None:
            return seconds
        return min(seconds, self._now - self._desk_since)

    # -- the `screen` opener -----------------------------------------------------------------

    def topic(self) -> Topic | None:
        """One fact about what he's on now, for a `screen` opener; None if nothing (yet)."""
        with self._lock:
            now = self.activity.on_screen()
            if now is None or self._quiet(now["current"]):
                return None
            place, seconds = now["place"], self._held(now["seconds"])
            # under an hour in: the 90-min line comes half an hour after it at the least (review:
            # with the place's key, an opener 10 min in left no stretch line, 0 of 20 afternoons)
            if not OPENER_MIN_S <= seconds < OPENER_MAX_S:
                return None
            day = self._today().isoformat()
            key = f"screen-opener:{day}:{place}"
            mark = ("stretch", place, now["since"])
            if not self._fresh(key) or not self._fresh(f"screen:{day}:{place}") \
                    or mark in self._said or ("opener",) + mark[1:] in self._said:
                return None
            self._topic_marks = {key: ("opener",) + mark[1:]}
            total = now["total"] or 0
            if total >= TOTAL_MIN_S and total >= 2 * seconds:
                text = f"on the laptop, he's spent {span(total)} in {place} today"
            else:
                text = f"on the laptop, he's been in {place} for the last {span(seconds)}"
            return Topic(key, "screen", text)

    def used(self, topic: Topic) -> None:
        with self._lock:
            self._use(topic.key)
            if topic.key in self._topic_marks:
                self._said.add(self._topic_marks[topic.key])

    @staticmethod
    def _quiet(cur: dict) -> bool:
        """Places screen lines never talk about: messengers and mail."""
        w = cur.get("window") or {}
        return str(w.get("cls", "")).lower() in MESSENGERS \
            or str(w.get("df", "")).lower() in MESSENGERS


def build(activity, env=os.environ, fresh=None, use=None) -> ScreenWatch | None:
    """main.py: the screen remarks, or None (no activity watcher, APPY_SCREEN_REMARKS=0, or
    APPY_OPENERS=0: they're openers and event lines)."""
    if activity is None:
        return None
    if env.get("APPY_SCREEN_REMARKS", "1").strip() == "0":
        print("[screen] remarks off (APPY_SCREEN_REMARKS=0)")
        return None
    if env.get("APPY_OPENERS", "1").strip() == "0":
        return None
    return ScreenWatch(activity, notable_apps(env.get("APPY_SCREEN_APPS", "")), fresh, use)
