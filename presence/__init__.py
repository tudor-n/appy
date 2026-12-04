"""Presence (Appy 4.2, PR 2a): where Tudor is in the room, seen through the laptop and the
workbench cameras. See docs/superpowers/specs/2026-12-04-presence-design.md.

The screen lock this used to follow is gone (Tudor, 2026-12-04). Without a camera that can see,
Appy treats him as in the room and says no hello or bye.
"""

from presence.hub import Hub
from presence.turns import BYE_QUIET_S, GREET_AFTER_S, bye_turn, hello_turn

__all__ = ["Hub", "hello_turn", "bye_turn", "GREET_AFTER_S", "BYE_QUIET_S"]
