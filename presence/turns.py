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
            f"something is due soon. No tool calls.")


def bye_turn(mode: str) -> str | None:
    """What Appy is told when Tudor walks out of the room, or None: banter mode only. Every time
    he leaves, even right after a turn (Tudor, 2026-12-04)."""
    if mode != "banter":
        return None
    return ("[presence] Tudor just walked out of the room. Say one short, casual bye (a few "
            "words), no question. No tool calls.")


# Tudor's own examples (2026-12-04): the tone to aim for, not lines to repeat
_TONE = {
    "workbench": "Time for some hardware, sir? Want me to put on some rock?",
    "desk": "Ah, you're on the clean side. Want me to turn on the lights?",
    "corner": "Doing some brainstorming, or checking the printer? Want me to turn on the lamp?",
}


def _on_off(state: dict, key: str, on: str, off: str) -> str | None:
    if key not in state:
        return None
    return on if state[key] else off


def remark_turn(place: str, hour: int, state: dict) -> str:
    """What Appy is told when Tudor has settled at a new place in the room (presence/remarks.py
    decides when). `state` is what's on right now; a key that couldn't be read is missing."""
    facts = [f for f in (
        _on_off(state, "lamp", "the lamp is on", "the lamp is off"),
        _on_off(state, "led", "the LED strip is on", "the LED strip is off"),
        _on_off(state, "music", "music is playing", "no music is playing"),
        _on_off(state, "dummy", "Dummy is on", "Dummy is off"),
        _on_off(state, "usb", "the USB ports are on", "the USB ports are off"),
    ) if f]
    if place == "desk" and "tasks" in state:
        tasks = state["tasks"]
        facts.append("today's tasks: " + "; ".join(tasks) if tasks else "nothing due today")
    what = (f"Tudor just settled {_where(place)}; it's {_part_of_day(hour)}."
            + (f" Right now: {', '.join(facts)}." if facts else ""))
    # only what's known to be off (final review: a part that couldn't be read was still offered)
    offers = [words for key, words in (("lamp", "the lamp"), ("led", "the LED strip"),
                                       ("music", "music")) if state.get(key) is False]
    if place == "workbench" and (state.get("dummy") is False or state.get("usb") is False):
        offers.append("powering up Dummy and the USB ports (both together are one offer)")
    if place == "desk" and state.get("tasks"):
        offers.append("going over today's tasks")
    offer = (f"Make at most one offer, only of {', '.join(offers)}; no other question."
             if offers else "Make no offer.")
    return (f"[presence] {what} Say one short, casual line about where he is, like: "
            f"\"{_TONE.get(place, _TONE['desk'])}\" (the tone, don't repeat it). {offer} "
            f"No tool calls.")


def break_turn(place: str, minutes: int, hour: int) -> str:
    """What Appy is told after an hour in the room without a break."""
    return (f"[presence] Tudor has been at it for {_duration(minutes * 60)} without a break; he's "
            f"{_where(place)}, and it's {_part_of_day(hour)}. Tell him to take a break, outright "
            f"(saying how long he's been at it isn't enough), in one short, casual line, like: \"How about a break, boss? You've been at it for an hour.\" "
            f"(the tone, don't repeat it). No offer. No tool calls.")
