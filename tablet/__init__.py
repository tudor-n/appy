"""The workbench tablet as Appy's screen (4.5 piece 1): see README.md "Tablet".

`build()` makes the hub (tablet.hub.Tablet) unless APPY_TABLET=0; main.py starts its server.
"""
from __future__ import annotations

import os
from pathlib import Path

DATA = Path.home() / ".local/share/appy"
PORT = 8003


def build(env=os.environ, root: Path = DATA, **kwargs):
    """The tablet hub, or None when APPY_TABLET=0. `kwargs` go to Tablet (callbacks, diagrams)."""
    if env.get("APPY_TABLET", "1").strip() == "0":
        print("[tablet] off (APPY_TABLET=0)")
        return None
    from tablet.hub import Tablet
    return Tablet(root, dummy_url=env.get("APPY_DUMMY_URL", "").strip() or "http://127.0.0.1:8080",
                  **kwargs)
