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
