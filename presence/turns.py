"""What Appy is told to say when Tudor walks into or out of the room (Appy 4.2, PR 2a)."""
from __future__ import annotations

# Out of the room at least this long before Appy greets him back (Tudor: shorter trips get no
# hello; the bye on the way out still comes)
GREET_AFTER_S = 10 * 60
# Walking out this soon after a turn is him leaving mid-conversation: no bye on top of the answer
BYE_QUIET_S = 60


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
