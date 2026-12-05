"""What Appy is told to say when Tudor walks into or out of the room (Appy 4.2, PR 2a)."""
from __future__ import annotations

# Back in under this: "a quick trip" rather than "after 0 min". Every return gets a hello
# (Tudor, 2026-12-04: the 10-minute rule went; "we can tune it later on if it gets annoying")
QUICK_TRIP_S = 90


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


def hello_turn(away_s: float | None, first_today: bool, place: str, mode: str,
               hour: int) -> str | None:
    """What Appy is told when Tudor comes into the room, or None to say nothing: banter mode
    only, the first time today or whenever he comes back in (not after a restart: he never
    left)."""
    if mode != "banter":
        return None
    back = away_s is not None
    if not (first_today or back):
        return None
    when = _part_of_day(hour)
    if back and away_s < QUICK_TRIP_S:
        what = (f"Tudor just came back into the room from a quick trip out; he's "
                f"{_where(place)}, and it's {when}.")
    elif back:
        what = (f"Tudor just came back into the room after {_duration(away_s)} out; he's "
                f"{_where(place)}, and it's {when}.")
    else:
        what = f"You're seeing Tudor for the first time today; he's {_where(place)}, and it's {when}."
    return (f"[presence] {what} Greet him in one short line, casual: something specific (what "
            f"you two were on, or the time of day), not a stock line. No question unless "
            f"something is due soon.")


def bye_turn(mode: str) -> str | None:
    """What Appy is told when Tudor walks out of the room, or None: banter mode only. Every time
    he leaves, even right after a turn (Tudor, 2026-12-04)."""
    if mode != "banter":
        return None
    return ("[presence] Tudor just walked out of the room. Say one short, casual bye (a few "
            "words), no question.")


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
    "corner": (("lamp", "the lamp"), ("music", "music")),
}
READS = {"desk": ("led", "music", "tasks", "projects"), "workbench": ("music", "dummy", "usb", "soldering_iron"),
         "corner": ("lamp", "music")}
CORNER_WORDS = "probably at the 3D printer (out of the cameras' view)"

# Tudor's own examples (2026-12-04): the tone to aim for, not lines to repeat
_TONE = {
    "workbench": "Time for some hardware, sir? Want me to put on some rock?",
    "desk": "Ah, you're on the clean side. Want me to turn on the lights?",
    "corner": "Checking on the printer, sir? Want me to turn on the lamp?",
}
_BACK_TONE = "Back to the code, sir? Want me to pull up today's tasks?"


def _on_off(state: dict, key: str, on: str, off: str) -> str | None:
    if key not in state:
        return None
    return on if state[key] else off


def remark_turn(place: str, hour: int, state: dict,
                back: tuple[str, int] | None = None) -> str:
    """What Appy is told when Tudor has settled at a new place in the room (presence/remarks.py
    decides when). `state` is what's on right now; a key that couldn't be read is missing.
    `back` = (the spot, minutes away): he's back at the desk after a while there (Tudor, B)."""
    state = {k: v for k, v in state.items() if k in READS.get(place, ())}  # this place's things
    facts = [f for f in (
        _on_off(state, "lamp", "the lamp is on", "the lamp is off"),
        _on_off(state, "led", "the LED strip is on", "the LED strip is off"),
        _on_off(state, "music", "music is playing", "no music is playing"),
        _on_off(state, "dummy", "Dummy is on", "Dummy is off"),
        _on_off(state, "usb", "the USB ports are on", "the USB ports are off"),
        _on_off(state, "soldering_iron", "the soldering iron's power supply is on",
                "the soldering iron's power supply is off"),
    ) if f]
    if place == "desk" and "tasks" in state:
        tasks = state["tasks"]
        facts.append("today's tasks: " + "; ".join(tasks) if tasks else "nothing due today")
    # the corner remark is about the printer only (Tudor: "no whiteboard remarks, just printer
    # ones"); the turn stamp still says printer/whiteboard, since he could be at either
    where = CORNER_WORDS if place == "corner" else _where(place)
    if back:
        spot, minutes = back
        gone = CORNER_WORDS if spot == "corner" else _where(spot)
        away = _duration(minutes * 60) if minutes else "under a minute"  # fast mode
        where = f"back {where} after {away} {gone}"
    what = (f"Tudor just settled {where}; it's {_part_of_day(hour)}."
            + (f" Right now: {', '.join(facts)}." if facts else ""))
    # only this place's things (OFFERS), and only what's known to be off (final review: a part
    # that couldn't be read was still offered)
    offers = []
    for key, words in OFFERS.get(place, ()):
        if key == "tasks" and state.get("tasks"):
            offers.append(words)
        elif key == "projects" and state.get("projects"):
            offers.append(f"{words} ({', '.join(state['projects'])})")
        elif key == "power" and (state.get("dummy") is False or state.get("usb") is False):
            offers.append(words)
        elif state.get(key) is False:
            offers.append(words)
    # Tudor (live test 2026-12-04): "it can ask for more than 1 thing"
    offer = (f"You can offer one or more things, only of: {', '.join(offers)}; no other question."
             if offers else "Make no offer.")
    return (f"[presence] {what} Say one short, casual line about where he is, like: "
            f"\"{_BACK_TONE if back else _TONE.get(place, _TONE['desk'])}\" (the tone, don't "
            f"repeat it). {offer}")


def break_turn(place: str, minutes: int, hour: int) -> str:
    """What Appy is told after an hour in the room without a break."""
    return (f"[presence] Tudor has been at it for {_duration(minutes * 60)} without a break; he's "
            f"{_where(place)}, and it's {_part_of_day(hour)}. Tell him to take a break, outright "
            f"(saying how long he's been at it isn't enough), in one short, casual line, like: \"How about a break, boss? You've been at it for an hour.\" "
            f"(the tone, don't repeat it). No offer.")


# The 3D printer (docs/superpowers/specs/2026-12-05-printer-design.md): what Appy says on its own
# when a print starts, finishes, pauses or fails, anywhere in the lab (Tudor)
def printer_turn(event, hour: int, projects: list[str] | None, ask_for: bool) -> str:
    """What Appy is told about a print event (printer.Event). `ask_for`: it may ask what the
    print is for (once per print, at the start); a finish may offer to note it in its project."""
    name = event.file or "the print"
    reason = f": {event.reason}" if event.reason else ""
    if event.kind == "started":
        left = f", about {_duration(event.minutes_left * 60)} to go" if event.minutes_left else ""
        what = f"The 3D printer just started printing {name}{left}."
    elif event.kind == "finished":
        what = f"The 3D printer just finished {name}; it's waiting on the bed."
    elif event.kind == "paused":
        what = f"The 3D printer paused {name}{reason}. It needs him."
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
    return (f"[presence] {what} It's {_part_of_day(hour)}. Tell him in one short, casual line."
            f"{extra}")


def kept_line(event) -> str:
    """A print event that happened while he was out, for the hello."""
    name = event.file or "a print"
    reason = f" ({event.reason})" if event.reason else ""
    if event.kind == "failed":
        return f"the 3D printer's print of {name} failed while he was out{reason}"
    if event.kind == "paused":
        return f"the 3D printer paused {name} while he was out{reason}"
    return f"the 3D printer {event.kind} {name} while he was out"
