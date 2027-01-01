"""What Appy is told to say when Tudor walks into or out of the room (Appy 4.2, PR 2a)."""
from __future__ import annotations

import os
import random
import re
import threading
from dataclasses import dataclass
from typing import Callable

from clocks import since_boot

# Back in under this: "a quick trip" rather than "after 0 min". Every return gets a hello
# (Tudor, 2026-12-04: the 10-minute rule went; "we can tune it later on if it gets annoying")
QUICK_TRIP_S = 90


# A bye, or a hello after a short trip, at most this often (Tudor, 23 Dec 2026: "put a time limit on
# hellos/goodbyes"). In December he got 177 byes and 156 hellos, most of them for a minute away
LIMIT_MIN = 30.0
SHORT_TRIP_S = 600.0  # away longer than this, he's always greeted


class TimeLimit:
    """Something said at most once in a while. APPY_GREET_EVERY_MIN=0: every time, as before."""

    def __init__(self, env=os.environ, clock: Callable[[], float] = since_boot):
        try:
            minutes = float(env.get("APPY_GREET_EVERY_MIN", ""))
        except ValueError:
            minutes = LIMIT_MIN
        self._every_s, self._clock = max(0.0, minutes) * 60, clock
        self._last: float | None = None

    def take(self, anyway: bool = False) -> bool:
        """Whether to say it now; if so, it counts."""
        now = self._clock()
        if not anyway and self._last is not None and now - self._last < self._every_s:
            return False
        self._last = now
        return True


def _duration(seconds: float) -> str:
    minutes = int(round(seconds / 60))
    hours, minutes = divmod(minutes, 60)
    if hours and minutes:
        return f"{hours} h {minutes} min"
    return f"{hours} h" if hours else f"{minutes} min"


def _part_of_day(hour: int) -> str:
    if 5 <= hour < 12:
        return "morning"
    if 12 <= hour < 18:
        return "afternoon"
    if 18 <= hour < 23:
        return "evening"
    return "night"


def _where(place: str) -> str:
    from presence.places import PLACE_WORDS
    return PLACE_WORDS.get(place, "in the room")


def hello_turn(away_s: float | None, place: str, mode: str,
               hour: int, printer: str | None = None) -> str | None:
    """What Appy is told when Tudor comes back into the room, or None to say nothing: banter
    mode only, whenever he comes back in. The first sighting after a start (`away_s` None) gets
    nothing: every start greets him on its own (startup.py, 4.4; Tudor: the camera's first
    hello of the day always came at the coding desk, right at the start)."""
    if mode != "banter" or away_s is None:
        return None
    when = _part_of_day(hour)
    if away_s < QUICK_TRIP_S:
        what = (f"Tudor just came back into the room from a quick trip out; he's "
                f"{_where(place)}, and it's {when}.")
    else:
        what = (f"Tudor just came back into the room after {_duration(away_s)} out; he's "
                f"{_where(place)}, and it's {when}.")
    if printer:  # the printer news kept while he was out (printer_news.py)
        what += f" Also tell him: {printer}."
    # One real thing of his, picked by code (greeting_seeds.py): asked for "something specific"
    # with nothing given, the model said the same hello (QA 2026-12-09: 4 distinct of 10). Its
    # own paragraph, split off by main.py so the attachers don't match on it
    import greeting_seeds
    seed = "" if away_s < QUICK_TRIP_S else greeting_seeds.hello_note()
    return (f"[presence] {what} Greet him in one short line, casual: something specific (what "
            f"you two were on, or the time of day), not a stock line. No question unless "
            f"something is due soon. Don't call him by name."
            + (f"\n\n{seed}" if seed else ""))


def hello_with_news(away_s: float | None, place: str, mode: str, hour: int,
                    kept_news: Callable[[], str | None] | None,
                    limit: TimeLimit | None = None) -> str | None:
    """The hello, also telling him the printer news kept while he was out. The news is taken
    only when there is a hello: otherwise it stays kept, and printer_news says it on its own."""
    if limit is not None and mode == "banter" and away_s is not None \
            and not limit.take(anyway=away_s >= SHORT_TRIP_S):
        return None  # greeted lately, and only briefly gone
    if kept_news is None or hello_turn(away_s, place, mode, hour) is None:
        return hello_turn(away_s, place, mode, hour)
    return hello_turn(away_s, place, mode, hour, printer=kept_news())


def bye_turn(mode: str) -> str | None:
    """What Appy is told when Tudor walks out of the room, or None: banter mode only. Every time
    he leaves, even right after a turn (Tudor, 2026-12-04)."""
    if mode != "banter":
        return None
    return ("[presence] He just walked out of the room. Say one short, casual bye (a few "
            f"words), no question. {NO_NAME}")


# What each place may offer, from Tudor's examples (live test 2026-12-04: the LED strip "has no
# relevance" at the workbench). presence.state reads only these (READS)
OFFERS = {
    # music anywhere in the lab (Tudor, live test)
    "desk": (("led", "the LED strip (the lights)"), ("music", "music"),
             ("tasks", "going over today's tasks"),
             # Tudor (live test 2026-12-04): "no offers for projects"
             ("projects", "opening one of his projects on the desk")),
    "workbench": (("music", "music"),
                  ("power", "powering up Dummy and the USB ports"),
                  # the outlet feeds the iron's power supply; the iron itself stays unplugged
                  # until he plugs it in (Tudor, 2026-12-05)
                  ("soldering_iron", "turning on the soldering iron's power supply")),
    "corner": (("lamp", "the lamp"), ("music", "music"),
               ("printer_light", "lighting up the printer")),  # its own light (Tudor, 2026-12-05)
}
# How a remark's line names each offer (OFFERS keys), for a yes to it: only what the line said.
# The USB ports' things (set_usb_things) count too: "want me to charge the tablet?"
_USB_THINGS = r"|\btablet\b|\bmagnif\w*"
_SAID = {"led": r"\bLED\b|\bstrip\b|\blights\b",
         "music": r"\bmusic\b|\bsongs?\b|\btunes\b|\bplaylist|\bplay\b",
         "tasks": r"\btasks?\b|\bto-?dos?\b|\bdue\b",
         "projects": r"\bprojects?\b",
         "power": r"\bDummy\b|\bUSB\b" + _USB_THINGS,
         "usb": r"\bUSB\b" + _USB_THINGS,
         "soldering_iron": r"\bsoldering\b|\biron\b",
         "lamp": r"\blamp\b",
         "printer_light": r"\bprinter'?s light\b|\blight(?:ing)? up the printer\b|\bprinter light\b"
                          r"|\blight on the printer\b"}


def offered_in(line: str, keys) -> list[str]:
    """Which of the offers a remark could make (`keys`) its line actually made."""
    return [k for k in keys if k in _SAID and re.search(_SAID[k], line, re.IGNORECASE)]


def yes_note(keys) -> str:
    """The note with his bare yes to a remark (main.py): do every thing the remark offered. Tudor
    (9 Dec): a yes to several offers means all of them; "Which one?" cost him a turn (QA)."""
    words = {k: w for place in OFFERS.values() for k, w in place}
    things = [words[k] for k in keys if k in words]
    if not things:
        return ""
    listed = things[0] if len(things) == 1 else ", ".join(things[:-1]) + " and " + things[-1]
    return (f"[His yes is to all you just offered: {listed}. Do all of it now, each with its tool; "
            f"don't ask which.]")


# "printer" (printer.summarize's dict): the corner remark, and at the desk only the words for
# where he was (back at the desk)
READS = {"desk": ("led", "music", "tasks", "projects", "printer"),
         "workbench": ("music", "dummy", "usb", "soldering_iron"),
         "corner": ("lamp", "music", "printer")}

# What's plugged into the USB ports (Appy 4.4 PR 3): the strip knows "usb" only as one switch, so
# Tudor writes the things into its outlet's location in ~/nedis-strip/config.toml, after a ":"
# ("all USB ports (one switch): Dummy's tablet charger and the magnifying glass light"). With
# them, the workbench's power offer names them, and the desk can offer the USB ports too.
_POWER_WORDS = dict(OFFERS["workbench"])["power"]
_DESK_OFFERS, _DESK_READS = OFFERS["desk"], READS["desk"]


def usb_things(location: str | None) -> str | None:
    """What's plugged into the USB ports, from the strip's "usb" outlet location: the part after
    a ":" that follows "(one switch)", or None."""
    _, sep, rest = str(location or "").partition("(one switch)")
    rest = rest.strip()
    if not sep or not rest.startswith(":"):
        return None
    return rest[1:].strip() or None


def set_usb_things(text: str | None) -> None:
    """main.py, once the power strip is known (None: back to the plain words). OFFERS and READS
    are changed in place: yes_note and main.py's room_state read them as they are now."""
    words = f"{_POWER_WORDS} ({text})" if text else _POWER_WORDS
    OFFERS["workbench"] = tuple((k, words if k == "power" else w) for k, w in OFFERS["workbench"])
    if text:
        OFFERS["desk"] = _DESK_OFFERS + (("usb", f"turning on the USB ports ({text})"),)
        READS["desk"] = _DESK_READS + ("usb",)
    else:
        OFFERS["desk"], READS["desk"] = _DESK_OFFERS, _DESK_READS
CORNER_WORDS = "probably at the 3D printer (out of the cameras' view)"
WHITEBOARD_WORDS = "probably at the whiteboard (out of the cameras' view)"


def corner_words(busy: bool | None) -> str:
    """Where he probably is when the cameras lose him in the room: the printer while it's busy
    (or has news), the whiteboard when it's idle or off (Tudor), the printer when Appy can't
    tell (no printer set up)."""
    return WHITEBOARD_WORDS if busy is False else CORNER_WORDS


def printer_busy(printer: dict | None) -> bool | None:
    """Whether the printer is what the corner is about: printing, paused, or news to tell."""
    if not printer:
        return None
    return printer["state"] in ("preparing", "printing", "paused") or bool(printer.get("news"))


def _printer_fact(p: dict) -> str | None:
    name, error = p["file"] or "a print", f" ({p['error']})" if p.get("error") else ""
    if p["state"] == "preparing":
        return f"the 3D printer is getting ready to print {name}"
    if p["state"] == "printing":
        left = f", about {_duration(p['minutes_left'] * 60)} left" if p["minutes_left"] else ""
        return f"the 3D printer is printing {name}: {p['percent']}%{left}"
    if p["state"] == "paused":
        return f"the 3D printer paused {name}{error}"
    if p.get("news") and p["state"] == "finished":
        return f"the 3D printer finished {name}; it's waiting on the bed"
    if p.get("news") and p["state"] == "failed":
        return f"the 3D printer's print of {name} failed{error}"
    return None

# What a remark takes as its angle, picked by code (QA 2026-12-09). It used to quote one example
# line per place (Tudor's, 2026-12-04) "for the tone"; the model copied it: 78% of the harness's
# remark lines were near-copies, 46 real replies opened "Back to the desk?". Each angle says
# when it fits: `hour` gates the hour's own (the judge caught "It's getting dark" at 15:00),
# `tasks` and `facts` need something to talk about. Offers stay as they were (after the angle).
@dataclass(frozen=True)
class _Angle:
    name: str
    text: str
    hour: Callable[[int], bool] | None = None
    tasks: bool = False
    facts: bool = False


_LATE = lambda hour: hour >= 21 or hour < 5   # noqa: E731
_EARLY = lambda hour: 5 <= hour < 9           # noqa: E731
_ANGLES = (
    _Angle("late", "a dry remark on how late it's getting", hour=_LATE),
    _Angle("early", "a dry remark on the early start", hour=_EARLY),
    _Angle("tasks", "tie it to one of today's tasks, by name", tasks=True),
    _Angle("now", "react to what's on right now, in your own words", facts=True),
    # only from his tasks: a free guess made things up ("troubleshooting a failed print" with no
    # print failed, harness 2026-12-09). The busy printer has its own angle (remark_turn)
    _Angle("guess", "a dry guess at which of today's tasks he's on, said as a statement; "
                    "only from that list", tasks=True),
    _Angle("short", "just two to five words"),
    _Angle("aside", "skip where he is: a short, warm aside instead"),
)


class Angles:
    """Picks each remark's angle: round all the ones that fit before any comes again, and never
    the same one twice in a row."""

    def __init__(self, rng: random.Random | None = None):
        self._rng = rng or random.Random()
        self._used: set[str] = set()
        self._last: str | None = None
        self._lock = threading.Lock()

    @staticmethod
    def names() -> list[str]:
        return [a.name for a in _ANGLES]

    def _fits(self, hour: int, tasks: bool, facts: bool) -> list[_Angle]:
        return [a for a in _ANGLES if (a.hour is None or a.hour(hour))
                and (tasks or not a.tasks) and (facts or not a.facts)]

    def angle(self, hour: int, tasks: bool, facts: bool) -> _Angle:
        with self._lock:
            fits = self._fits(hour, tasks, facts)
            fresh = [a for a in fits if a.name not in self._used and a.name != self._last]
            if not fresh:  # round done: start another, still not the last one again
                self._used.clear()
                fresh = [a for a in fits if a.name != self._last] or fits
            pick = self._rng.choice(fresh)
            self._used.add(pick.name)
            self._last = pick.name
            return pick

    def pick(self, hour: int, tasks: bool, facts: bool, back: bool) -> str:
        return _angle_words(self.angle(hour, tasks, facts), back)


def _angle_words(angle: _Angle, back: bool) -> str:
    # 81% of back lines still opened with "Back" once the example was gone (harness, report 2)
    return angle.text + ("; don't open with \"back\"" if back else "")


ANGLES = Angles()  # the one Appy runs with: the rotation goes on across remarks


def _on_off(state: dict, key: str, on: str, off: str) -> str | None:
    if key not in state:
        return None
    return on if state[key] else off


def _offers(place: str, state: dict) -> list[tuple[str, str]]:
    """What a remark at this place may offer, as (key, words): only this place's things (OFFERS),
    and only what's known to be off (final review: a part that couldn't be read was still
    offered). `state` is already this place's."""
    printer = state.get("printer")
    offers = []
    for key, words in OFFERS.get(place, ()):
        if key == "tasks" and state.get("tasks"):
            offers.append((key, words))
        elif key == "projects" and state.get("projects"):
            offers.append((key, f"{words} ({', '.join(state['projects'])})"))
        elif key == "power" and (state.get("dummy") is False or state.get("usb") is False):
            offers.append((key, words))
        elif key == "printer_light":
            if printer and printer["state"] != "off" and printer.get("light") is False:
                offers.append((key, words))
        elif state.get(key) is False:
            offers.append((key, words))
    return offers


def offer_keys(place: str, state: dict, skip=frozenset()) -> list[str]:
    """The things a remark here would offer (OFFERS keys), leaving out `skip`."""
    state = {k: v for k, v in state.items() if k in READS.get(place, ())}
    return [key for key, _ in _offers(place, state) if key not in skip]


def _room_facts(place: str, state: dict) -> list[str]:
    """What's on or off at this place right now, in words (`state` is already this place's)."""
    return [f for f in (
        _on_off(state, "lamp", "the lamp is on", "the lamp is off"),
        _on_off(state, "led", "the LED strip is on", "the LED strip is off"),
        _on_off(state, "music", "music is playing", "no music is playing"),
        _on_off(state, "dummy", "Dummy is on", "Dummy is off"),
        _on_off(state, "usb", "the USB ports are on", "the USB ports are off"),
        _on_off(state, "soldering_iron", "the soldering iron's power supply is on",
                "the soldering iron's power supply is off"),
    ) if f]


def _offering(place: str, state: dict, offer: bool, skip=frozenset(), extra: str = "") -> str:
    """The offer rules for a line at this place (`state` is already this place's): what it may
    offer, or no offer (and no question, unless `extra` already asks one)."""
    offers = [words for key, words in _offers(place, state) if key not in skip] if offer else []
    # Tudor (live test 2026-12-04): "it can ask for more than 1 thing"
    if offers:
        # Tudor (9 Dec): several stay, and his yes means all of them: one question, not a choice
        return (f"You can offer one or more things, only of: {', '.join(offers)}; more than "
                f"one as a single yes/no question for all of them (not a choice between "
                f"them); no other question.")
    if extra:  # the print's own question or offer stands
        return "Make no other offer."
    # QA 2026-12-09: 71/85 stress-day lines asked something, mostly offers
    return "Make no offer, and ask no question."


def worth_a_remark(place: str, state: dict, offer: bool, skip=frozenset()) -> bool:
    """Whether there's something in it for him: an offer, a print under way or done, or tasks due
    today. The rest came out as "It's a bit of a mood with the music and the lights" (Dec 2026)."""
    return bool((offer and offer_keys(place, state, skip))
                or (place == "corner" and printer_busy(state.get("printer")))
                or (place == "desk" and state.get("tasks")))


def remark_turn(place: str, hour: int, state: dict,
                back: tuple[str, int] | None = None, offer: bool = True,
                angles: Angles | None = None, skip=frozenset()) -> str:
    """What Appy is told when Tudor has settled at a new place in the room (presence/remarks.py
    decides when). `state` is what's on right now; a key that couldn't be read is missing.
    `back` = (the spot, minutes away): he's back at the desk after a while there (Tudor, B).
    `offer`: whether this remark may offer things, and `skip` what not to offer again
    (presence.remarks.Offers decides both). `angles`: what picks the line's angle (ANGLES)."""
    state = {k: v for k, v in state.items() if k in READS.get(place, ())}  # this place's things
    facts = _room_facts(place, state)
    things_on = bool(facts)  # something to react to (not just the tasks)
    if place == "desk" and "tasks" in state:
        tasks = state["tasks"]
        facts.append("today's tasks: " + "; ".join(tasks) if tasks else "nothing due today")
    # the corner follows the printer (Tudor, 2026-12-05): busy, it's about the print; idle or
    # off, the whiteboard only. Without a printer it's the printer, as before
    printer = state.get("printer")
    busy = printer_busy(printer)
    extra = ""
    if place == "corner" and busy:
        facts.append(_printer_fact(printer) or "")
        facts = [f for f in facts if f]
        if printer["state"] in ("preparing", "printing", "paused") and not printer.get("asked"):
            extra = " You may ask what it's for."
        elif printer.get("news") and printer["state"] == "finished" and offer:
            extra = " You can offer to note it in its desk project."
    where = corner_words(busy) if place == "corner" else _where(place)
    if back:
        spot, minutes = back
        gone = corner_words(busy) if spot == "corner" else _where(spot)
        away = _duration(minutes * 60) if minutes else "under a minute"  # fast mode
        where = f"back {where} after {away} {gone}"
    what = (f"He just settled {where}; it's {_part_of_day(hour)}."
            + (f" Right now: {', '.join(facts)}." if facts else ""))
    offering = _offering(place, state, offer, skip, extra)
    if place == "corner" and busy:  # the print is the news: no angle to talk past it
        angle = "tell him how it's going, in your own words"
    else:
        angle = (angles or ANGLES).pick(hour, tasks=bool(state.get("tasks")), facts=things_on,
                                        back=bool(back))
    # mock-main QA 12 Dec: "Afternoon, Tudor." in 8 of 76 remark and break lines, the ones
    # without it (Tudor: "less name calling, more sir/boss")
    return f"[presence] {what} Say one short, spoken line: {angle}.{extra} {offering} {NO_NAME}"


# -- openers (Appy 4.4 PR 3, docs/superpowers/specs/2026-12-12-proactivity-design.md) -------
# Lines Appy starts in a quiet moment, each about one real thing code picked (presence/topics.py)
# or the room. Every one says "Don't call him by name." (Tudor, 12 Dec: "less name calling, more
# sir/boss"); main.py adds the sir/boss hint as for any other turn.
NO_NAME = "Don't call him by name."

# What each opener kind does with its thing, from Tudor's examples in the spec
_OPENER_ANGLES = {
    # live check 12 Dec: "Remember when...?" then a second question, 3 of 3
    "moment": "bring it back up as a shared memory, in your own words (a 'remember when...'), "
              "and ask nothing else",
    "follow_up": "ask how it's holding up or how it turned out",
    "idea": "share an idea or opinion of your own about it, then ask what he thinks",
    "memory": "bring it up casually, to get a chat going",
    # 4.4 PR 4 (Tudor, 12 Dec: "that way it won't sound annoying... acting like a secretary")
    # live check 12 Dec: told "if a later line says...", 1 of 1 asked a vague "those sensor
    # issues"; the thing is named, and the later line is said back
    "loose_end": "ask about it in one short, natural question that could close it, naming it "
                 "plainly in its own words; you're his partner checking in, not a secretary "
                 "reading a list. If a later line says it's partly or mostly done, mention that "
                 "and ask whether the rest is sorted too",
    # 4.5 PR 5: what he's on, on the laptop (presence/screen.py), never more than that
    # live check 12 Dec: told only "Claude Code on appy, for the last 40 min", 4 of 6 talked
    # about the quiet instead
    "screen": "make one light remark about what he's on, naming it (not about the quiet), "
              "from only this fact; don't guess what he's doing in it",
}


def _quiet(place: str, hour: int, where: str | None = None) -> str:
    return (f"It's been quiet for a while; he's {where or _where(place)}, and it's "
            f"{_part_of_day(hour)}.")


def opener_turn(kind: str, topic: str, place: str, hour: int) -> str:
    """An opener about one thing (presence/topics.py): a journal moment, a follow-up on a change,
    an idea on a note or spec line, or something from memory."""
    angle = _OPENER_ANGLES.get(kind, _OPENER_ANGLES["memory"])
    topic = topic.strip().rstrip(".")
    return (f"[presence] {_quiet(place, hour)} Start a conversation in one short, spoken line: "
            f"{angle}. The thing: {topic}. At most one question. Don't read it out like a note. "
            f"{NO_NAME}")


def room_turn(place: str, hour: int, state: dict, offer: bool, skip=frozenset()) -> str:
    """An opener about the room: what's on or off where he is, and what it could do (the same
    offers as a remark; presence.remarks.Offers decides `offer` and `skip`)."""
    state = {k: v for k, v in state.items() if k in READS.get(place, ())}
    facts = _room_facts(place, state)
    busy = printer_busy(state.get("printer"))
    if place == "corner" and busy and (fact := _printer_fact(state["printer"])):
        facts.append(fact)
    where = corner_words(busy) if place == "corner" else None
    return (f"[presence] {_quiet(place, hour, where)}"
            + (f" Right now: {', '.join(facts)}." if facts else "")
            + " Say one short, spoken line reacting to what's on right now, in your own words. "
            + f"{_offering(place, state, offer, skip)} {NO_NAME}")


def event_turn(event: str, place: str, hour: int, offer_music: bool, clock_text: str = "",
               devices: str = "") -> str:
    """A line about something that just changed: "music_stopped" (off for 10 min after playing),
    "late" (the first quiet moment after 21:00 and after midnight; `clock_text` "23:40") or
    "devices_idle" (`devices`, e.g. "Dummy and the USB ports", on for an hour while he stayed
    away from the workbench)."""
    where = _where(place)
    if event == "music_stopped":
        offer = ("You can offer music, as one yes/no question; no other question."
                 if offer_music else "Make no offer, and ask no question.")
        return (f"[presence] The music stopped a while ago and it's been quiet since; he's "
                f"{where}, and it's {_part_of_day(hour)}. Say one short, spoken line about the "
                f"quiet, in your own words. {offer} {NO_NAME}")
    if event == "late":
        when = f"It's {clock_text} and" if clock_text else "It's"
        return (f"[presence] {when} getting late; he's still {where}. One short, dry line "
                f"about the hour, in your own words. No offer. {NO_NAME}")
    if event == "devices_idle":
        # live check 12 Dec: told "he hasn't been at the workbench", 2 of 3 replies talked
        # about him ("He's definitely abandoned the workbench"): the facts leave him out
        # QA 12 Dec: told "Dummy and the USB ports on the workbench's power strip", 6 of 6
        # replies said "Dummy and the power strip": the strip isn't named, the things are
        on = devices or "Dummy and the USB ports"
        return (f"[presence] Switched on at the workbench for over an hour, with nobody at the "
                f"workbench since: {on}. He's {where}. Say one short, spoken line to him about "
                f"it, in your own words, naming exactly those ({on}); you may ask whether to "
                f"switch them off, as one yes/no question. No other offer. {NO_NAME}")
    raise ValueError(f"unknown event: {event}")


# Screen events (Appy 4.5 PR 5, presence/screen.py): what each one asks for
_SCREEN_ANGLES = {
    # live check 12 Dec: "Welcome back to the terminal" (3 of 3) never said which project
    "stretch": "react to how long he's been on it, naming it, in your own words",
    "opened": "react to him opening it, naming it, in your own words",
    "back": "welcome him back to it, naming the project, in your own words",
}


def screen_turn(kind: str, fact: str, place: str, hour: int, also: str = "") -> str:
    """A line about what he's doing on the laptop: a long stretch, a notable app just opened, or
    back on a project after days away (`fact`, one real thing from presence/screen.py). `also`:
    one more thing that's true and may tie in (the printer, for the slicer)."""
    angle = _SCREEN_ANGLES.get(kind, _SCREEN_ANGLES["opened"])
    extra = f" Also true right now: {also.strip().rstrip('.')}." if also else ""
    return (f"[presence] On the laptop: {fact.strip().rstrip('.')}. He's {_where(place)}, and "
            f"it's {_part_of_day(hour)}.{extra} Say one short, spoken line: {angle}. Only what's "
            f"given: don't guess what he's working on or what's in it. At most one question, "
            f"only at the end; no offer, no list. {NO_NAME}")


def printer_now(p: dict | None) -> str | None:
    """The printer's state in words, for a line about the slicer (None: no printer known, or a
    state it has no words for)."""
    if not p:
        return None
    if fact := _printer_fact({"file": "", "error": None, "percent": 0, "minutes_left": 0, **p}):
        return fact
    # told already, or cancelled: a print may still sit on the bed, so not "idle" (review)
    return {"off": "the 3D printer is off", "idle": "the 3D printer is idle",
            "finished": "the 3D printer isn't printing", "failed": "the 3D printer isn't printing",
            "cancelled": "the 3D printer isn't printing"}.get(p.get("state"))


def backoff_turn() -> str:
    """Two of Appy's lines in a row went unanswered: one dry line, then he leaves him to it."""
    return ("[presence] He didn't answer your last two lines. Say one short, dry line that you'll "
            "leave him to it (e.g. that he's in no mood for conversation), in your own words. No "
            f"question, no offer. {NO_NAME}")


def break_turn(place: str, minutes: int, hour: int) -> str:
    """What Appy is told after an hour in the room without a break."""
    return (f"[presence] He has been at it for {_duration(minutes * 60)} without a break; he's "
            f"{_where(place)}, and it's {_part_of_day(hour)}. Tell him to take a break, outright "
            f"(saying how long he's been at it isn't enough), in one short, spoken line of your "
            f"own. No offer. {NO_NAME}")


# The 3D printer (docs/superpowers/specs/2026-12-05-printer-design.md): what Appy says on its own
# when a print starts, finishes, pauses or fails, anywhere in the lab (Tudor)
def printer_turn(event, hour: int, projects: list[str] | None, ask_for: bool, also: list[str] | None = None) -> str:
    """What Appy is told about a print event (printer.Event). `ask_for`: it may ask what the
    print is for (once per print, at the start); a finish may offer to note it in its project.
    `also`: other prints that finished, for the same line."""
    name = event.file or "the print"
    reason = f": {event.reason}" if event.reason else ""
    if event.kind == "started":
        left = f", about {_duration(event.minutes_left * 60)} to go" if event.minutes_left else ""
        what = f"The 3D printer just started printing {name}{left}."
    elif event.kind == "finished":
        what = f"The 3D printer just finished {name}; it's waiting on the bed."
        if also:
            others = ", ".join(also[:4]) + (f" and {len(also) - 4} more" if len(also) > 4 else "")
            what = f"The 3D printer finished these since he last heard: {name}, {others}."
    elif event.kind == "paused" and event.reason:
        what = f"The 3D printer paused {name}{reason}. It needs him."
    elif event.kind == "paused":  # no error: he paused it himself (Tudor, live 2026-12-06)
        what = (f"Tudor just paused {name} on the 3D printer himself (no error). Say that he "
                f"paused it (\"you paused...\"), not the printer; you may ask if something's wrong "
                f"with the print.")
    else:
        what = f"The 3D printer's print of {name} failed{reason}. It needs him."
    extra = ""
    names = ", ".join(projects or [])
    if event.kind == "started" and ask_for:
        extra = (f" If the file name doesn't clearly belong to one of his projects ({names}), ask "
                 f"what it's for." if names else " You may ask what it's for.")
    elif event.kind == "finished" and names:
        extra = (f" If the file name clearly fits one of his projects ({names}), you can offer to "
                 f"note it in that project.")
    # live check 2026-12-05: a start came out as "Good afternoon, sir. That's a decent chunk of
    # time to grab a coffee", never saying a print had started
    return (f"[presence] {what} It's {_part_of_day(hour)}. Tell him in one short, casual line: "
            f"say what the printer did and name the print; no greeting.{extra}")


def kept_line(event) -> str:
    """A print event that happened while he was out, for the hello."""
    name = event.file or "a print"
    reason = f" ({event.reason})" if event.reason else ""
    if event.kind == "failed":
        return f"the 3D printer's print of {name} failed while he was out{reason}"
    if event.kind == "paused":
        return f"the 3D printer paused {name} while he was out{reason}"
    return f"the 3D printer {event.kind} {name} while he was out"
