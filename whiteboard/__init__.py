"""Whiteboard capture (4.5 piece 4): see README.md "Whiteboard".

`build()` makes the job (whiteboard.job.Whiteboard) unless APPY_WHITEBOARD=0; tools.py offers
it as the `whiteboard` tool.
"""
from __future__ import annotations

import os
from pathlib import Path

DATA = Path.home() / ".local/share/appy/whiteboard"


def build(env=os.environ, store_dir: Path = DATA, **kwargs):
    """The whiteboard job, or None when APPY_WHITEBOARD=0. `kwargs` go to Whiteboard."""
    if env.get("APPY_WHITEBOARD", "1").strip() == "0":
        print("[whiteboard] off (APPY_WHITEBOARD=0)")
        return None
    from whiteboard.job import Whiteboard
    return Whiteboard(store_dir=store_dir, **kwargs)
