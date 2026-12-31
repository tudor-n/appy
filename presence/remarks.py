"""When Appy says something on its own about where Tudor is (Appy 4.2, PR 2b): one remark when
he settles at a new place inside the room, and a break nudge after an hour in the room. Pure
rules with a clock; presence/__init__.py turns what's due into a turn. See
docs/superpowers/specs/2026-12-04-remarks-design.md.

- No remark where he arrives (Tudor): the first place to settle after a hello, a start, the
  camera seeing again or "I'm back" is only marked as done.
- Settle first (60 s, the corner 120 s: it's a guess), then once per place per hour.
- The break hour is for the whole room (Tudor): only leaving or an announced break resets it.
- Back at the desk (Tudor, option B): settling at the desk again after 10+ min away at the
  workbench or the corner gets its own line, whatever the desk's hour says. Short trips are quiet.
  At most one such line per half hour in the lively set (QA 2026-12-09); other returns are quiet.
- Never within the quiet window after a turn; banter only, and focus saves nothing up.
- Offers (Offers, QA 2026-12-09: in a stress day 71/85 lines asked something, the lamp was
  offered 5 times in one session): about one remark in three may offer, never two in a row; a
  thing offered isn't offered again within the hour, whatever he answered; and a no to a remark
  ("no thanks", "nah") keeps offers out for half an hour (they came again 10 times of 10).
- Openers (4.4 PR 3, docs/superpowers/specs/2026-12-12-proactivity-design.md): with an
  OpenerClock (presence/openers.py), three more kinds of line come after the ones above, behind
  the same gates: "event" (the music stopped and stayed off 10 min; the first quiet moment after
  21:00 and after midnight; Dummy or the USB ports on for an hour while he stays away from the
  bench), "backoff" (two of those lines went unanswered) and "opener" (a random quiet stretch,
  at a spot he has settled at). In focus they aren't due at all: nothing is used up. The
  back-off silences only them; remarks, "back" lines and breaks go on as before.
- Patience (Dec 2026): each remark or "back" line in a row he says nothing to makes the next
  wait longer (patience_s: 10, 30, 60 min), until he speaks. "Leave me alone" and the like: an hour of quiet.
  The break nudge is the only one that still comes.
- Screen events (4.5 PR 5, presence/screen.py): with a ScreenWatch in `screen`, one more event,
  "screen" (a long stretch in one app, a notable app opened, back on a project after days away),
  only while he's settled at the desk, so the cameras and the window agree. The ScreenEvent is
  kept beside the pending line (screen_event()) and told to the watch once said.
"""
from __future__ import annotations

import dataclasses
import math
import random
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable

from clocks import asleep

ROOM = ("desk", "workbench", "corner", "doorway")
SPOTS = ("desk", "workbench", "corner")  # the places a remark can be about


@dataclass(frozen=True)
class Timings:
    settle_s: float = 60.0
    corner_settle_s: float = 120.0
    repeat_s: float = 3600.0   # a place says nothing again for this long
    break_s: float = 3600.0
    quiet_s: float = 60.0      # after any turn
    pending_s: float = 120.0   # a due line never reported back counts as dropped after this
    away_s: float = 600.0      # away from the desk this long for a "back at the desk" line
    back_repeat_s: float = 0.0  # at most one "back" line this often (0: one per trip)
    decline_s: float = 1800.0  # after a no to a remark, no offer for this long
    offer_repeat_s: float = 3600.0  # a thing offered isn't offered again for this long
    music_off_s: float = 600.0  # the music stopped this long ago and stayed off: an event line
    idle_s: float = 3600.0     # Dummy or the USB ports on, and him away from the bench, this long
    # the late line comes up to this long after 21:00 (two thirds of it after midnight), drawn
    # each night: not at 21:00:0x every evening (4.4 PR 3 review; spec anti-goal: fixed times)
    late_jitter_s: float = 2700.0
    # how long he's left alone after so many remarks in a row he said nothing to (0, 1, 2 ... or
    # more). A turn of his starts it over
    patience_s: tuple = (0.0,)


# What Appy runs with. Made for the live test (Tudor: "make it immediate", v4.3.1), then calmed
# down after it got annoying (QA 2026-12-09: 10 s away got a "back" line, so every trip for a
# part did: 53 in one day; a few seconds walking past the corner counted as settling there).
# Still quick: a remark ~20 s after he settles, but a "back" line only after 3+ min away and
# at most one per half hour. The break hour and the once-per-place hour stay an hour (a nudge
# every minute nagged him). Timings() is the minute-scale set from the design: APPY_PRESENCE_CALM=1
# APPY_ROBOTS_CHATTY=1 (testing the robots): Dummy or the USB ports on, him away from the bench,
# this long before the idle line (instead of an hour)
CHATTY_IDLE_S = 90.0
LIVELY = Timings(settle_s=20.0, corner_settle_s=30.0, repeat_s=3600.0, break_s=3600.0,
                 quiet_s=30.0, pending_s=30.0, away_s=180.0, back_repeat_s=1800.0,
                 patience_s=(0.0, 600.0, 1800.0, 3600.0))


# His answer to a remark is a no: a no word, then only filler ("nah, I'm good", "no thanks
# appy"), after his name if he starts with it ("hey Appy, no thanks": while music plays only
# lines with "Appy" get through). "no, the lights" asks for something else: not a decline
_TO_APPY = re.compile(r"^((hey|ok|okay) )?appy ")
_NO_WORD = re.compile(r"^(no|nah|nope|naw|not (right )?now|maybe later|thanks but no"
                      r"|i'?m (good|fine|ok(ay)?)|i am (good|fine|ok(ay)?))\b")
_FILLER = {"no", "nah", "nope", "naw", "not", "now", "thanks", "thank", "you", "cheers", "i'm",
           "im", "i", "am", "good", "fine", "ok", "okay", "all", "right", "alright", "that's",
           "thats", "it's", "its", "appy", "bud", "buddy", "mate", "man", "sir", "for", "need",
           "maybe", "later", "busy", "but"}
REPLY_S = 180.0  # what he says this soon after a remark (and before anything else) answers it
# after a remark without an offer, the next one may offer with this chance: one in three in all
OFFER_P = 0.5


def is_decline(text: str) -> bool:
    words = " ".join(re.sub(r"[^\w' ]", " ", text.lower().replace("\u2019", "'")).split())
    words = _TO_APPY.sub("", words).split()
    return bool(words) and bool(_NO_WORD.match(" ".join(words))) \
        and all(w in _FILLER for w in words)


# His answer to a remark is a bare yes: a yes word, then only filler ("sure, turn it on", "yes
# please", "ok do it"). "sure, just the lights" or "yes, the music" pick one: the model hears that
_YES_WORD = re.compile(r"^(yes|yeah|yea|yep|yup|sure|ok|okay|alright|all right|go ahead|do it"
                       r"|please( do)?|sounds good|why not|absolutely|definitely|of course|go for it)\b")
_YES_FILLER = {"yes", "yeah", "yea", "yep", "yup", "sure", "ok", "okay", "alright", "all", "right",
               "go", "ahead", "do", "it", "them", "that", "those", "please", "sounds", "good",
               "great", "why", "not", "absolutely", "definitely", "of", "course", "for", "turn",
               "on", "thing", "thanks", "thank", "you", "cheers", "appy", "bud", "buddy", "mate",
               "man", "sir", "cool", "nice", "perfect", "both", "everything", "would", "be"}


def is_accept(text: str) -> bool:
    words = " ".join(re.sub(r"[^\w' ]", " ", text.lower().replace("\u2019", "'")).split())
    words = _TO_APPY.sub("", words).split()
    return bool(words) and bool(_YES_WORD.match(" ".join(words))) \
        and all(w in _YES_FILLER for w in words)


# He's had enough: nothing unasked but a break or a real event for HUSH_S
MUSIC_NEWS_S = 1800.0  # music that stopped longer ago than this isn't remarked on
HUSH_S = 3600.0
SLEPT_S = 600.0  # the laptop slept this long: he's been away from it
BACK_FRESH_S = 120.0  # at the desk longer than this, "back at the desk" is old news
_HUSH = re.compile(r"\b(shut up|be quiet|stop (talking|bothering me|bugging me|nagging)|leave me alone"
                   r"|quit (talking|nagging|bugging me)|you'?re (being )?annoying|you talk too much"
                   r"|i'?m busy(?!\s+(tomorrow|tonight|later|next|this|at|on|from|until|with))|not now|don'?t (bother|disturb) me"
                   r"|let me (work|focus|concentrate)(?!\s+(out|on|with|through|it)))\b")
_NOT_HIM = re.compile(r"\b(dummy|fifi|tell|told|remind(er)?|play|queue|put on)\b|\?\s*$")  # said about or to others


def wants_quiet(text: str) -> bool:
    """He asked to be left alone, in so many words (a short line: not a story about somebody else)."""
    text = text.lower().replace("\u2019", "'")
    return len(text.split()) <= 10 and not _NOT_HIM.search(text) and bool(_HUSH.search(text))


class Offers:
    """Which remarks may offer things, and what not to offer again (presence/__init__.py asks
    plan() for each remark, and tells said() what the said one offered)."""

    def __init__(self, timings: Timings, clock: Callable[[], float] = time.monotonic,
                 rng: random.Random | None = None):
        self._t, self._clock, self._rng = timings, clock, rng or random.Random()
        self._lock = threading.Lock()
        self._made: dict[str, float] = {}       # what was offered, when
        self._last_offered = False              # the last remark said offered something
        self._said_at: float | None = None      # a remark said, his answer not heard yet
        self._declined_at: float | None = None
        self._said_offered: list[str] = []       # what the last remark offered, and its line
        self._said_line = ""

    def plan(self) -> tuple[bool, set[str]]:
        """For the next remark: whether it may offer, and what was offered too lately."""
        with self._lock:
            now = self._clock()
            recent = {k for k, at in self._made.items() if now - at < self._t.offer_repeat_s}
            allowed = (not self._declined(now) and not self._last_offered
                       and self._rng.random() < OFFER_P)
            return allowed, recent

    def said(self, offered, line: str = "") -> None:
        """A remark was said, offering these (OFFERS keys; none: it offered nothing). `line`: what
        Appy said, for a yes to it."""
        with self._lock:
            now = self._clock()
            self._said_offered, self._said_line = list(offered), line
            for key in offered:
                self._made[key] = now
            self._last_offered = bool(offered)
            self._said_at = now

    def kept_quiet(self) -> None:
        """A remark was due and nothing was said, for want of anything to offer: the next may again."""
        with self._lock:
            self._last_offered = False

    def superseded(self) -> None:
        """Appy said something else since the last remark: a yes isn't to its offer any more."""
        with self._lock:
            self._said_offered, self._said_line = [], ""

    def replied(self, text: str) -> tuple[list[str], str]:
        """Something Tudor said: the first thing after a remark is his answer to it; a no keeps
        offers out of remarks for a while (decline_s). A bare yes gives back what the remark
        offered and its line (else nothing): Tudor, 9 Dec, a yes to several offers means all."""
        with self._lock:
            now = self._clock()
            answer = self._said_at is not None and now - self._said_at <= REPLY_S
            if answer and is_decline(text):
                self._declined_at = now
            yes = (list(self._said_offered), self._said_line) \
                if answer and self._said_offered and is_accept(text) else ([], "")
            self._said_at, self._said_offered, self._said_line = None, [], ""
            return yes

    def ok(self) -> bool:
        with self._lock:
            return not self._declined(self._clock())

    def _declined(self, now: float) -> bool:
        return self._declined_at is not None and now - self._declined_at < self._t.decline_s


# the lines 4.4 PR 3 adds: they don't need the place he was at when they came due
PROACTIVE = ("event", "opener", "backoff")
# what the idle-devices line calls each outlet
_DEVICE_WORDS = {"dummy": "Dummy", "usb": "the USB ports"}


class Remarks:
    def chatty_idle(self, on: bool) -> None:
        """Chatty test mode switched at runtime (robots.Robots.set_chatty): the idle line's wait."""
        self._t = dataclasses.replace(self._t, idle_s=CHATTY_IDLE_S if on else self.idle_off_s)


    def __init__(self, on_due: Callable[..., None], mode: Callable[[], str],
                 timings: Timings = Timings(), clock: Callable[[], float] = time.monotonic,
                 log: Callable[[str], None] = print,
                 on_result: Callable[[bool, str], None] | None = None,
                 openers=None, hour: Callable[[], int] = lambda: datetime.now().hour,
                 rng: random.Random | None = None):
        self._on_due, self._mode, self._t, self._clock, self._log = on_due, mode, timings, clock, log
        self.idle_off_s = timings.idle_s  # the idle line's wait with chatty test mode off
        # presence.openers.OpenerClock (None: no openers, no event lines; APPY_OPENERS=0)
        self.openers, self._hour = openers, hour
        self._rng = rng or random.Random()
        self.topics = None  # presence.topics.OpenerTopics, once main.py has made them
        self.loose = None  # loose_ends.LooseEnds: told when a loose-end question was said
        self.answered = None  # presence.topics.Answered: told when an opener about a topic was said
        self.screen = None  # presence.screen.ScreenWatch (4.5 PR 5), once main.py has made it
        self._screen_ev = None                  # the screen event the pending line is about
        self._screen_err: str | None = None     # the last failure reading it (logged once)
        self._on_result = on_result  # told what became of each due line, and the line
        self._lock = threading.Lock()
        self._slept = asleep()                 # how long the laptop had slept at the last tick
        self._place: str | None = None
        self._since = 0.0
        self._arriving = True                  # the next place to settle is where he arrived
        self._remarked: dict[str, float] = {}
        self._room_since: float | None = None  # the break hour
        self._on_break = False
        self._quiet_from = clock()
        self._busy_since: float | None = None  # a turn is under way (see turn_started)
        self._pending: tuple[str, str, float] | None = None
        # the trip away from the desk: when he left it (settled there), the last spot he settled
        # at since, and how long he was gone when he came back to it
        self._left_desk: float | None = None
        self._away_spot: str | None = None
        self._back_after: float | None = None
        self._last_back: float | None = None   # when the last "back" line was said
        self.offers = Offers(timings, clock)
        self._unanswered = 0                    # remarks in a row he said nothing to
        self._alone_until = -math.inf           # no remark or "back" line before this
        self._hushed_until = -math.inf         # he asked for quiet: nothing but a break
        self._offering: list[str] | None = None  # what the pending line offers (offering())
        # the event lines (4.4 PR 3)
        self._event: str | None = None          # which event the pending line is about
        self._opener_kind: str | None = None    # which kind the pending opener is (opener_is)
        self._music_on = False
        self._music_stopped_at: float | None = None
        self._late_done: set[str] = set()       # this night's "late" lines: "21", "00"
        self._kept: tuple | None = None         # where those are saved (remember)
        self._late_wait: dict[str, tuple[float, float]] = {}  # slot: (first seen, its delay)
        self._devices_on: list[str] = []        # Dummy, the USB ports: which are on
        self._devices_since: float | None = None
        self._devices_told = False              # said for this stretch of them being on
        self._bench_at: float | None = None     # when he was last at the workbench

    def remember(self, fresh: Callable[[str], bool], use: Callable[[str], None],
                 night: Callable[[], str] = lambda: f"{datetime.now() - timedelta(hours=5):%Y-%m-%d}") -> None:
        """Keep the "late" lines said across restarts (GreetingSeeds.is_fresh and use)."""
        self._kept = (fresh, use, night)

    def tick(self, place: str) -> None:
        with self._lock:
            now = self._clock()
            before, self._slept = self._slept, asleep()
            if self._slept - before >= SLEPT_S:
                self._woke(now)
            if self.screen is not None:  # a stretch only counts time at the desk (4.5 PR 5)
                try:
                    self.screen.where(place, now)
                except Exception as exc:
                    self._log(f"[presence] screen: {type(exc).__name__}: {exc}")
            if place != self._place:
                self._trip(place, now)
                self._place, self._since = place, now
            if place == "workbench":
                self._bench_at = now
            if 5 <= self._hour() < 21:  # daytime: the next night's "late" lines count again,
                self._late_done.clear()  # even after a day in focus
                self._late_wait.clear()
            if place not in ROOM:  # out of the room (a break) or not seen yet
                if self.openers is not None:
                    self.openers.left()
                self._room_since, self._on_break = None, False
                # back by voice, Places goes out -> corner with no on_arrive (final review)
                self._arriving = True
                self._forget_trip()  # coming back in is the hello's, not a "back at the desk"
            elif self._room_since is None and not self._on_break:
                self._room_since = now
            if self._pending is not None and now - self._pending[2] >= self._t.pending_s:
                self._pending = None
            due = self._check(now)
            if due is not None and self._mode() != "banter":
                if due[0] not in PROACTIVE:  # those are never due in focus: nothing to use up
                    self._mark(due[0], due[1], now)  # focus: nothing said, nothing saved up
                due = None
            if due is not None:
                self._pending = (due[0], due[1], now)
                self._event = due[3] if due[0] == "event" else None
        if due is not None:
            self._log(f"[presence] break due: {due[2]} min" if due[0] == "break" else
                      f"[presence] back at the desk due: {due[2]} min at the {due[3]}"
                      if due[0] == "back" else f"[presence] event due: {due[3]}"
                      if due[0] == "event" else f"[presence] {due[0]} due: {due[1]}")
            self._on_due(*due)

    def _woke(self, now: float) -> None:
        """The laptop slept for a while with him in the room: as if he comes in now. No "break after
        an hour" with the night in between, and nothing about last night's music."""
        self._room_since, self._on_break, self._arriving, self._since = None, False, True, now
        self._forget_trip()
        self._music_on, self._music_stopped_at = False, None
        if self.openers is not None:
            self.openers.left()

    def _trip(self, place: str, now: float) -> None:
        """He moved: keep track of the trip away from the desk."""
        if self._place == "desk" and now - self._since >= self._t.settle_s:
            self._left_desk, self._away_spot, self._back_after = now, None, None
        if place == "desk" and self._left_desk is not None and self._away_spot is not None:
            self._back_after = now - self._left_desk

    def _forget_trip(self) -> None:
        self._left_desk = self._away_spot = self._back_after = None

    def _check(self, now: float) -> tuple | None:
        place = self._place
        if place not in SPOTS:
            return None
        settle = self._t.corner_settle_s if place == "corner" else self._t.settle_s
        settled = now - self._since >= settle
        if self._arriving and settled:
            self._remarked[place], self._arriving = now, False
            if place == "desk":  # the trip starts when he leaves where he arrived
                self._away_spot = self._back_after = None
        if settled and place != "desk" and self._left_desk is not None:
            self._away_spot = place
        if self._on_break or self._pending is not None or self._busy(now) \
                or now - self._quiet_from < self._t.quiet_s:
            return None
        # the nudge doesn't wait for a place to settle (it can come anywhere in the room)
        if self._room_since is not None and now - self._room_since >= self._t.break_s:
            return ("break", place, int((now - self._room_since) // 60))
        if self._back_after is not None and settled and place == "desk" and (
                now < max(self._hushed_until, self._alone_until) or now - self._since > settle + BACK_FRESH_S):
            self._forget_trip()  # he's been back a while by the time it could be said
        if self._arriving or now < self._hushed_until:
            return None
        if now < self._alone_until:  # the openers and events have a back-off of their own
            return self._proactive(now, place, settled)
        if place == "desk" and settled and self._back_after is not None \
                and self._back_after >= self._t.away_s:
            if self._last_back is not None and now - self._last_back < self._t.back_repeat_s:
                self._forget_trip()  # one said lately: this return stays quiet, now and later
            else:
                return ("back", place, int(self._back_after // 60), self._away_spot)
        last = self._remarked.get(place)
        if settled and (last is None or now - last >= self._t.repeat_s):
            return ("remark", place, 0)
        return self._proactive(now, place, settled)

    def _proactive(self, now: float, place: str, settled: bool) -> tuple | None:
        """The 4.4 lines, after the ones above. Banter only: in focus they aren't due, so
        nothing is used up (the opener still comes, later, in banter). The back-off line comes
        before anything else new: after two unanswered lines, a third would be nagging."""
        if self.openers is None or self._mode() != "banter":
            return None
        if self.openers.backoff_due():
            return ("backoff", place, 0)
        event = self._event_due(now, place, settled)
        if event is not None and self.openers.event_ok():
            return ("event", place, 0, event)
        if settled and self.openers.opener_due():
            return ("opener", place, 0)
        return None

    def _event_due(self, now: float, place: str, settled: bool = True) -> str | None:
        if self._music_stopped_at is not None:
            quiet = now - self._music_stopped_at
            if quiet > MUSIC_NEWS_S:
                self._music_stopped_at = None  # hours of focus since: nothing to remark on
            elif quiet >= self._t.music_off_s:
                return "music_stopped"
        slot = self._late_slot()
        if slot is not None:
            jitter = self._t.late_jitter_s * (1.0 if slot == "21" else 2 / 3)
            seen, delay = self._late_wait.setdefault(slot, (now, self._rng.uniform(0, jitter)))
            if now - seen >= delay:
                return "late"
        if self._devices_since is not None and not self._devices_told and place != "workbench":
            idle_from = max(self._devices_since, self._bench_at or self._devices_since)
            if now - idle_from >= self._t.idle_s:
                return "devices_idle"
        if self.screen is not None and place == "desk" and settled:
            if self._screen_due() is not None:
                return "screen"
        return None

    def _screen_due(self):
        """The screen event due now (kept for the line), or None; a failure is logged once."""
        try:
            ev = self.screen.event()
            self._screen_err = None
        except Exception as exc:
            ev, err = None, f"{type(exc).__name__}: {exc}"
            if err != self._screen_err:
                self._screen_err = err
                self._log(f"[presence] screen: {err}")
        self._screen_ev = ev
        return ev

    def _late_slot(self) -> str | None:
        """"21" (after 21:00) or "00" (after midnight) while that one isn't said yet tonight."""
        hour = self._hour()
        if 5 <= hour < 21:  # daytime (tick clears the night's marks)
            return None
        slot = "00" if hour < 5 else "21"
        if self._kept is not None and slot not in self._late_done:
            fresh, _, night = self._kept
            if not fresh(f"late:{night()}:{slot}"):  # said before a restart
                self._late_done.add(slot)
        return None if slot in self._late_done else slot

    def _told(self, event: str | None) -> None:
        """An event line was said: it's used up."""
        if event == "music_stopped":
            self._music_stopped_at = None
        elif event == "late":
            slot = self._late_slot()
            if slot is not None:  # after midnight the evening's one is over too
                self._late_done.update(("21", "00") if slot == "00" else ("21",))
                if self._kept is not None:
                    self._kept[1](f"late:{self._kept[2]()}:{slot}")
        elif event == "devices_idle":
            self._devices_told = True
        elif event == "screen" and self.screen is not None:
            try:
                self.screen.told(self._screen_ev)
            except Exception as exc:
                self._log(f"[presence] screen: {type(exc).__name__}: {exc}")

    def _busy(self, now: float) -> bool:
        # a voice start whose turn was thrown away never ends: it stops blocking after a while
        return self._busy_since is not None and now - self._busy_since < self._t.pending_s

    def _mark(self, kind: str, place: str, now: float) -> None:
        if kind == "break":
            self._room_since = now
        if kind == "back":
            self._last_back = now
        if kind in ("back", "break") and self._place == "desk":
            self._forget_trip()  # one line per trip (a nudge at the desk stands in for it)
        self._remarked[place] = now  # a break line stands in for the place's remark too

    def result(self, said: bool, line: str = "") -> None:
        """What main.py did with the last due line: said (`line`: what Appy said), or dropped (he
        spoke meanwhile)."""
        with self._lock:
            if self._pending is not None and said:
                kind = self._pending[0]
                if kind in PROACTIVE:  # the opener clock, not the place's hour
                    self.openers.said(kind, asks="?" in line if line else True)
                    if kind == "event":
                        self._told(self._event)
                else:
                    self._mark(kind, self._pending[1], self._clock())
                if kind in ("remark", "back"):
                    self._unanswered = min(self._unanswered + 1, len(self._t.patience_s) - 1)
                    self._alone_until = self._clock() + self._t.patience_s[self._unanswered]
                if self.openers is not None:  # no opener right after it (review)
                    self.openers.pushed()
                # the lines that offer things: remarks and "back" lines, and a room opener or
                # music-stopped line (offering() was told what it may offer, maybe nothing)
                if kind in ("remark", "back") or self._offering is not None:
                    self.offers.said(self._offering or [], line)
                else:  # a yes now isn't to an older offer (review)
                    self.offers.superseded()
            self._pending, self._offering, self._event = None, None, None
            self._screen_ev, self._opener_kind = None, None
        if self._on_result is not None:
            self._on_result(said, line)

    def nothing_to_say(self) -> None:
        """The due remark had nothing in it for him (turns.worth_a_remark): it counts as made, in
        silence."""
        with self._lock:
            if self._pending is not None and self._pending[0] in ("remark", "back"):
                self._mark(self._pending[0], self._pending[1], self._clock())
        self.offers.kept_quiet()
        self.result(False)

    def skip_opener(self) -> None:
        """The due opener had nothing to talk about (presence/__init__.py): nothing is said, and
        the next one waits the grown gap."""
        if self.openers is not None:
            self.openers.skip_opener()
        self.result(False)

    def opener_is(self, kind: str) -> None:
        """presence/__init__.py: the kind of opener the pending line is ("screen" is held to the
        desk, as a screen event is)."""
        with self._lock:
            if self._pending is not None and self._pending[0] == "opener":
                self._opener_kind = kind

    def screen_event(self):
        """The screen event (presence.screen.ScreenEvent) the pending line is about, or None."""
        with self._lock:
            return self._screen_ev if self._pending is not None and self._event == "screen" \
                else None

    def offering(self, keys) -> None:
        """What the queued line offers (OFFERS keys), counted once it's said."""
        with self._lock:
            self._offering = list(keys)

    def replied(self, text: str) -> tuple[list[str], str]:
        """Something Tudor said (main.py), for the offers: a no to a remark, or a yes (what it
        offered, and its line). It's a turn of his, for the opener clock too."""
        self.his_turn()
        with self._lock:  # he answered, or spoke up: patience starts over
            self._unanswered, self._alone_until = 0, -math.inf
            if wants_quiet(text):
                self._hushed_until = self._clock() + HUSH_S
        return self.offers.replied(text)

    def his_turn(self) -> None:
        """A turn of his: the opener clock starts over, and he answered any line waiting."""
        if self.openers is not None:
            self.openers.his_turn()
        if self.screen is not None:
            try:
                self.screen.talked()
            except Exception as exc:
                self._log(f"[presence] screen: {type(exc).__name__}: {exc}")

    def heard_speech(self, music: bool) -> None:
        """The ear heard speech (main.py's on_speech_start); `music`: music was playing."""
        if self.openers is not None:
            self.openers.heard(music)

    def music(self, playing: bool, by_him: bool = False) -> None:
        """Whether music is playing (main.py's player tick): a stop counts once. `by_him`: he
        stopped it ("stop the music", right after a turn of his): no line about the quiet then
        (4.4 PR 3 review; the spec's "after the last track")."""
        with self._lock:
            if playing:
                self._music_on, self._music_stopped_at = True, None
            elif self._music_on:
                self._music_on = False
                self._music_stopped_at = None if by_him else self._clock()

    def appy_spoke(self, source: str) -> None:
        """main.py: a self-started line of any kind was said (a hello, printer news, a reminder,
        the startup greeting too): no opener right after it, and a yes from now on isn't to an
        older remark's offer (4.4 PR 3 review). Remarks and "proactive" lines do this in
        result()."""
        if self.openers is not None:
            self.openers.pushed()
        if source not in ("remark", "proactive"):
            self.offers.superseded()

    def devices(self, on: list[str] | None) -> None:
        """Which of Dummy and the USB ports ("dummy", "usb") are on, from the power strip; None:
        it couldn't be read (nothing changes)."""
        if on is None:
            return
        with self._lock:
            on = [name for name in _DEVICE_WORDS if name in on]
            if not on:
                self._devices_since, self._devices_told = None, False
            elif self._devices_since is None:
                self._devices_since = self._clock()
            self._devices_on = on

    def idle_words(self) -> str:
        """"Dummy and the USB ports": what's on, for the idle line."""
        with self._lock:
            names = [_DEVICE_WORDS[name] for name in self._devices_on]
        return " and ".join(names)

    def offers_ok(self) -> bool:
        """Whether a remark may offer things (not right after he said no to one)."""
        return self.offers.ok()

    def arrived(self) -> None:
        with self._lock:
            self._arriving = True
            self._forget_trip()

    def reset(self) -> None:
        """The camera sees again after a blind stretch: a fresh start (an announced break
        stays on: lying in the dark is still the break)."""
        with self._lock:
            self._arriving, self._room_since = True, None
            self._forget_trip()

    def turn_started(self) -> None:
        """He started talking, or a turn was taken off the queue: nothing comes due until it's
        done (final review 2026-12-04: a remark landed right after his turn, or over him)."""
        with self._lock:
            self._busy_since = self._clock()

    def turn_done(self) -> None:
        with self._lock:
            self._quiet_from, self._busy_since = self._clock(), None

    def still_wanted(self) -> bool:
        """Asked by main.py just before it runs a queued line: still pending, banter, no break,
        nothing said or started since it was queued, and (for a remark) he's still there."""
        with self._lock:
            p = self._pending
            return (p is not None and self._mode() == "banter" and not self._on_break
                    and not self._busy(self._clock()) and self._quiet_from < p[2]
                    and (p[0] in ("break",) + PROACTIVE or self._place == p[1])
                    # a screen line, event or opener, needs him at the desk still (4.5 PR 5)
                    and not (((p[0] == "event" and self._event == "screen")
                              or (p[0] == "opener" and self._opener_kind == "screen"))
                             and self._place != "desk"))

    def take_break(self, on: bool) -> None:
        """He said he's taking a break, or that he's back. Back: a fresh hour, and where he is
        counts as where he arrived (Appy just answered him; no remark on top)."""
        with self._lock:
            self._on_break = bool(on)
            self._room_since = None if on else self._clock()
            if not on:
                self._arriving = True
                self._forget_trip()
