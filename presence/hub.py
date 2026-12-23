"""What the rest of Appy asks about presence: the place machine while the laptop camera can
see, "in the room" (and silent) while it can't or when there are no cameras at all."""
from __future__ import annotations

import time
from datetime import datetime
from typing import Callable

from presence.places import PLACE_WORDS, Places
from presence.turns import corner_words, offered_in, yes_note

# A place reached this recently is just "at the desk" (no "for ..."): "since 10:20" said at 10:20 was read
# as "you've been here twenty minutes" (live, 2026-12-04)
SINCE_AFTER_S = 120


class Hub:
    def __init__(self, places: Places | None, clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], datetime] = datetime.now):
        self._places, self._clock, self._wall = places, clock, wall
        self._seeing = places is not None
        self._heard_blind = False  # a voice turn while the camera was blind
        self._started = clock()
        self.watcher = None  # the camera loop, when there is one (stopped with the hub)
        self.remarks = None  # presence.remarks.Remarks, when the cameras run (PR 2b)
        # main.py: whether the printer is what the corner is about (printer.py); None: no printer
        self.corner_busy: Callable[[], bool | None] | None = None

    def bench_camera(self):
        """The workbench camera presence holds (presence.cameras.BenchCamera), or None: the
        whiteboard borrows it for a full-size still when Dummy's server isn't running."""
        return self.watcher.camera("bench") if self.watcher is not None else None

    def stop(self) -> None:
        if self.watcher is not None:
            self.watcher.stop()

    def camera_ok(self, ok: bool) -> None:
        """The laptop camera's health, from the watcher. Blind: in the room, silent. Seeing
        again: pick up silently from where it went blind (Places.resume): in the room, or still
        out until he's seen coming in (the hello). Heard while blind: he's in the room, told to
        places now (heard() when out is the corner, no hello)."""
        if self._places is None or ok == self._seeing:
            return
        self._seeing = ok
        if ok:
            self._places.resume()
            if self._heard_blind:
                self._places.heard()
            if self.remarks is not None:
                self.remarks.reset()
        else:
            self._places.pause()
        self._heard_blind = False

    def on_place(self, handler) -> None:
        """handler(place, first_today, away_s) on every change of place and every arrival."""
        if self._places is not None:
            self._places.on_place = handler

    def _live(self) -> Places | None:
        return self._places if self._seeing else None

    def is_present(self) -> bool:
        p = self._live()
        return True if p is None else p.is_present()

    def here_for(self) -> float:
        p = self._live()
        return self._clock() - self._started if p is None else p.here_for()

    def tick(self) -> None:
        """From the watcher's housekeeping: the place to the remark rules, while seeing (a
        blind camera's place is frozen and unreliable)."""
        if self.remarks is not None and (p := self._live()):
            self.remarks.tick(p.place())

    def turn_started(self) -> None:
        if self.remarks is not None:
            self.remarks.turn_started()

    def remark_wanted(self) -> bool:
        return self.remarks is not None and self.remarks.still_wanted()

    def turn_done(self) -> None:
        if self.remarks is not None:
            self.remarks.turn_done()

    def take_break(self, on: bool) -> None:
        if self.remarks is not None:
            self.remarks.take_break(on)

    def remark_result(self, said: bool, line: str = "") -> None:
        if self.remarks is not None:
            self.remarks.result(said, line)

    def replied(self, text: str) -> str:
        """What he said, for the remark rules: a no to a remark's offer is remembered. A bare yes
        to one gives the note for his turn: do all the things the remark's line offered."""
        if self.remarks is None:
            return ""
        got = self.remarks.replied(text)
        if not got:
            return ""
        keys, line = got
        return yes_note(offered_in(line, keys))

    def place(self) -> str | None:
        """Where he is ("desk", "workbench", "corner", "doorway", "out"), or None while the
        camera can't see (or there are no cameras)."""
        p = self._live()
        return None if p is None else p.place()

    def heard(self) -> None:
        if p := self._live():
            p.heard()
        elif self._places is not None:
            self._heard_blind = True  # told to places when the camera sees again

    # openers (4.4 PR 3): what the opener clock and the event lines hear about

    def heard_speech(self, music: bool) -> None:
        """The ear heard speech; `music`: music was playing (then it's most likely lyrics)."""
        if self.remarks is not None:
            self.remarks.heard_speech(music)

    def music(self, playing: bool, by_him: bool = False) -> None:
        if self.remarks is not None:
            self.remarks.music(playing, by_him)

    def appy_spoke(self, source: str) -> None:
        """A self-started line was said (main.py; Remarks.appy_spoke)."""
        if self.remarks is not None:
            self.remarks.appy_spoke(source)

    def devices(self, on: list[str] | None) -> None:
        """Which of Dummy and the USB ports are on (None: the strip couldn't be read)."""
        if self.remarks is not None:
            self.remarks.devices(on)

    def set_topics(self, topics, loose=None, answered=None) -> None:
        """What openers talk about (presence.topics.OpenerTopics), who hears that a loose-end
        question was said (loose_ends.LooseEnds, 4.4 PR 4), and who hears of every opener and
        whether he answered it (presence.topics.Answered)."""
        if self.remarks is not None:
            self.remarks.topics = topics
            self.remarks.loose = loose
            self.remarks.answered = answered

    def turn_answered(self, source: str, tools_used, at: float | None = None) -> None:
        """A turn that ended well, his or Appy's own (presence.topics.Answered.turn_done)."""
        if self.remarks is not None and self.remarks.answered is not None:
            self.remarks.answered.turn_done(source, tools_used, at)

    def not_an_answer(self) -> None:
        """A command of his that code did, with no model turn."""
        if self.remarks is not None and self.remarks.answered is not None:
            self.remarks.answered.not_an_answer()

    def set_screen(self, screen) -> None:
        """What screen remarks read (presence.screen.ScreenWatch; 4.5 PR 5). None: none."""
        if self.remarks is not None:
            self.remarks.screen = screen

    def place_line(self) -> str | None:
        p = self._live()
        return None if p is None else p.place_line()

    def place_words(self) -> str:
        """"at the workbench for 32 min", for the turn stamp ("" when nothing's known). How long,
        not since when: the stamp's clock is 12-hour, and the model can't subtract "14:28" from
        "02:31 PM" (it said "nearly an hour", live 2026-12-04)."""
        p = self._live()
        if p is None or p.place() not in PLACE_WORDS or p.since() is None:
            return ""
        if p.place() == "doorway":
            return PLACE_WORDS["doorway"]
        words = PLACE_WORDS[p.place()]
        if p.place() == "corner" and self.corner_busy is not None:
            try:
                words = corner_words(self.corner_busy())
            except Exception:
                pass
        held = (self._wall() - p.since()).total_seconds()
        if held < SINCE_AFTER_S:
            return words
        hours, minutes = divmod(int(held // 60), 60)
        span = " ".join(part for part in (f"{hours} h" if hours else "",
                                          f"{minutes} min" if minutes else "") if part)
        return f"{words} for {span}"
