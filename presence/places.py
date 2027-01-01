"""Where Tudor is in the room, from what each camera sees of him.

Places: "desk" (the laptop camera sees him, outside the doorway), "workbench" (the workbench
camera sees him), "doorway" (just walking in), "corner" (out of view, most likely the
printer/whiteboard blind spot: deduced, since he's unseen but didn't go out the door), "out"
(seen going out through the doorway: past the threshold, or in it and then unseen everywhere for
LEAVE_AFTER_S), and "unknown" (Appy just started and hasn't seen him). One sighting is never
enough for "out" (_going_out).

Only two things are events: on_arrive(away_s, first_today, place) when he's first seen after
the start or after being out, and on_leave() when he goes out. Whether Appy *says* anything is
decided by presence.turns. Appy never decides he left because it can't see him.
"""
from __future__ import annotations

import json
import os
import threading
from datetime import date, datetime
from pathlib import Path
from typing import Callable

from clocks import since_boot
from presence.tracker import Box, inside

LEAVE_AFTER_S = 2.0    # unseen this long after a doorway sighting: he's out of the room. Short,
                       # so the bye comes while he can still hear it (Tudor, live tests
                       # 2026-12-04: 15 s was useless, 4 s plus the reply still "a bit late")
CORNER_AFTER_S = 5.0   # unseen this long elsewhere: he's in the blind spot
DOOR_SHARE = 0.5       # a box at least this much inside the doorway box is "in the doorway"
# Heights against the doorway's (debug run 2026-12-04): standing in it 93%, a few steps into the
# hallway 80-85%. Shorter than THROUGH_SHARE he's past the threshold walking away: out now, so
# the bye comes while he can hear it. Out, he's back only at BACK_SHARE or more. Taller than
# OPENING_SHARE he's nearer the camera than the door: passing it, inside the room.
THROUGH_SHARE = 0.88
BACK_SHARE = 0.9
OPENING_SHARE = 1.0
# One short or cut-off box, or walking past the doorway, was a bye with him still in the room. So
# the sightings have to agree: two in a row in the same spot, or three each shorter than the last
# (walking away). Not measured live: worked out from the heights above and a walking pace
AGREE_S = 1.0          # sightings further apart than this aren't in a row (2 a second on the CPU)
SAME_SPOT = 0.25       # moved sideways less than this share of his width
SHRINK_SHARE = 0.02    # shorter by this much of the doorway's height (about 5% a frame, walking)
NEVER_LEFT_S = 5.0     # in the room again this soon after the bye: he never left, so no hello
LAPTOP_WINS_S = 1.0    # both cameras see him (the bench in the laptop's view): the laptop's place

PLACE_WORDS = {"desk": "at the coding desk", "workbench": "at the workbench",
               "corner": "probably by the printer/whiteboard (out of the cameras' view)", "out": "out of the room",
               "doorway": "coming in the door"}
SEEN_PLACES = ("desk", "workbench", "doorway")


class Places:
    def __init__(self, door: Box | None, on_arrive: Callable[[float | None, bool, str], None],
                 on_leave: Callable[[], None], state_file: Path,
                 clock: Callable[[], float] = since_boot,
                 today: Callable[[], date] = date.today,
                 wall: Callable[[], datetime] = datetime.now,
                 log: Callable[[str], None] = print):
        self._door, self._on_arrive, self._on_leave = door, on_arrive, on_leave
        self._state_file, self._clock, self._today, self._wall = state_file, clock, today, wall
        self._log = log  # each move, in Appy's terminal: the stamp itself isn't logged
        self._place = "unknown"
        self._since: datetime | None = None
        self._last_seen: float | None = None
        self._last_in_door = False
        self._laptop_at: float | None = None
        self._left_at: float | None = None
        self._out_at: float | None = None  # when the bye came (_left_at: when he was last seen)
        # the last sightings in a row in the doorway: (when, height share, middle, width)
        self._door_run: list[tuple[float, float, float, float]] = []
        self._came_in_at = clock()
        # (place, first_today, away_s) on every change of place, and on every arrival with its
        # first_today/away_s (False/None otherwise). Main sends it to Dummy (robots/). Called
        # under the lock: it must not block.
        self.on_place: Callable[[str, bool, float | None], None] | None = None
        # the camera threads, the timer and the voice path all call in
        self._lock = threading.RLock()
        self._paused = False  # the laptop camera is blind: nothing moves, nothing is said

    # what the cameras say

    def observe(self, camera: str, tudor_box: Box | None) -> None:
        with self._lock:
            if self._paused or tudor_box is None:
                return
            now = self._clock()
            if camera == "laptop":
                self._laptop_at = now
                in_door = self._door is not None and inside(tudor_box, self._door) >= DOOR_SHARE
                seen_at = "doorway" if in_door else "desk"
                height = (tudor_box[3] - tudor_box[1]) / (self._door[3] - self._door[1]) \
                    if in_door else 1.0
                if in_door and self._place == "out" \
                        and (height < BACK_SHARE or self._just_left(now)):
                    return  # still out there, down the hallway or on the threshold
                if in_door:
                    self._note_door(now, tudor_box, height)
                    if self._place not in ("out", "unknown") and self._going_out(THROUGH_SHARE):
                        self._leave(now)
                        return
            else:
                # the bench camera looks down at the table and sees no face: a body there is
                # him only while he's already in the room, never an arrival
                if self._place in ("out", "unknown"):
                    return
                in_door = False
                seen_at = "workbench"
                if self._laptop_at is not None and now - self._laptop_at < LAPTOP_WINS_S:
                    seen_at = None  # the laptop just saw him: its place stands
            self._last_seen, self._last_in_door = now, in_door
            if not in_door:
                self._door_run.clear()
            if self._place == "out" and self._just_left(now):
                self._left_at = None
                self._set(seen_at)  # he never left: a move, not an arrival
                return
            arriving = self._place in ("out", "unknown")
            if seen_at == "doorway" and not arriving:
                return  # passing the doorway inside the room: still where he was
            if seen_at is None:
                if arriving:
                    seen_at = "workbench"
                else:
                    return
            if arriving:
                away = None if self._left_at is None else now - self._left_at
                self._set(seen_at, announce=False)  # announced below, with the arrival's details
                self._came_in_at, self._left_at = now, None
                first = self._first_today()
                self._notify(self._on_arrive, away, first, seen_at)
                if self.on_place is not None:
                    self._notify(self.on_place, seen_at, first, away)
            elif seen_at != self._place:
                self._set(seen_at)

    def tick(self) -> None:
        """Time-based moves: to the corner, or out of the room."""
        with self._lock:
            # from the corner too: lost on the way, he was "corner" by the time the doorway saw
            # him (walk test 4, 2026-12-04)
            leaving = self._place == "corner" and self._last_in_door
            if self._paused or (self._place not in SEEN_PLACES and not leaving) \
                    or self._last_seen is None:
                return
            unseen = self._clock() - self._last_seen
            if self._last_in_door and self._going_out(OPENING_SHARE):
                if unseen >= LEAVE_AFTER_S:
                    self._leave(self._last_seen)
            elif unseen >= CORNER_AFTER_S and self._place != "corner":
                self._set("corner")

    def heard(self) -> None:
        """A voice turn: he's in the room. Back from out (or before any sighting) he's back
        talking, so no hello: his own turn is next."""
        with self._lock:
            if self._place in ("out", "unknown"):
                self._set("corner")
                self._came_in_at, self._left_at = self._clock(), None
                self._last_in_door = False
                self._door_run.clear()
                self._first_today()

    def pause(self) -> None:
        """The laptop camera went blind: freeze, so no bye or hello comes from stale sightings
        (the bench camera alone can't tell the doorway). resume() picks up again."""
        with self._lock:
            self._paused = True

    def resume(self) -> None:
        """The camera sees again after being blind: pick up silently from where it went blind
        (nothing moves while paused). In the room then: in the room now, the corner, even if he
        went out meanwhile (it couldn't see him go). Out, or not seen yet, then: still so, with
        when he left kept, so the next sighting is a real arrival, the hello with the real time
        away (live 13 Dec 2026: he left, the room went dark, and coming back with the light on
        was a silent corner, then an opener 26 s after he walked in)."""
        with self._lock:
            self._paused = False
            if self._place not in ("out", "unknown"):
                self._set("corner")
            self._last_in_door, self._last_seen = False, None
            self._door_run.clear()

        # what the rest of Appy asks

    def place(self) -> str:
        return self._place

    def is_present(self) -> bool:
        return self._place != "out"

    def here_for(self) -> float:
        return 0.0 if self._place == "out" else self._clock() - self._came_in_at

    def since(self) -> datetime | None:
        return self._since

    def place_line(self) -> str | None:
        if self._place == "unknown" or self._since is None:
            return None
        if self._place == "doorway":
            return "Tudor is coming in the door."
        return f"Tudor is {PLACE_WORDS[self._place]} (since {self._since:%H:%M})."

    # inside

    def _note_door(self, now: float, box: Box, height: float) -> None:
        if self._door_run and now - self._door_run[-1][0] > AGREE_S:
            self._door_run.clear()
        self._door_run.append((now, height, (box[0] + box[2]) / 2, box[2] - box[0]))
        del self._door_run[:-3]

    def _going_out(self, share: float) -> bool:
        """Whether the last sightings in the doorway agree that he's going out: the last one
        shorter than `share` of it, and either the one before too, in the same spot, or he got
        shorter over the last three."""
        run = self._door_run
        if len(run) < 2 or run[-1][1] >= share:
            return False
        (_, was, was_x, _), (_, height, x, width) = run[-2:]
        if was < share and abs(x - was_x) < SAME_SPOT * width:
            return True
        return len(run) == 3 and min(run[0][1] - was, was - height) >= SHRINK_SHARE

    def _just_left(self, now: float) -> bool:
        return self._out_at is not None and now - self._out_at < NEVER_LEFT_S

    def _leave(self, at: float) -> None:
        self._set("out")
        self._left_at, self._out_at, self._last_in_door = at, self._clock(), False
        self._door_run.clear()
        self._notify(self._on_leave)

    def _set(self, place: str, announce: bool = True) -> None:
        if place != self._place:
            self._log(f"[presence] {self._place} -> {place}")
            self._place, self._since = place, self._wall()
            if announce and self.on_place is not None:
                self._notify(self.on_place, place, False, None)

    def _first_today(self) -> bool:
        today = self._today().isoformat()
        try:
            last = json.loads(self._state_file.read_text(encoding="utf-8")).get("last_hello")
        except (OSError, ValueError, AttributeError):
            last = None
        if last == today:
            return False
        try:
            self._state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._state_file.with_suffix(".tmp")
            tmp.write_text(json.dumps({"last_hello": today}), encoding="utf-8")
            os.replace(tmp, self._state_file)
        except OSError as exc:
            print(f"[presence] couldn't save the last hello: {exc}")
        return True

    @staticmethod
    def _notify(handler, *args) -> None:
        try:
            handler(*args)
        except Exception as exc:  # a handler must never break the camera loop
            print(f"[presence] handler failed: {type(exc).__name__}: {exc}")
