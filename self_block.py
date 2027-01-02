"""What Appy is and where he runs, for the system prompt: without it he talks of finished parts of
himself as plans. Built once, from what's switched on at start, so the prompt stays the same all run.
A part that's off isn't mentioned; tools aren't listed, their own descriptions cover them.
Standard library only: the lite Appy imports it (lite.py)."""
from __future__ import annotations

from pathlib import Path


def self_block(*, lite: bool, board: bool, presence: bool, openers: bool, alarms: bool, printer: bool,
               claude: bool, handwriting: bool, lite_ready: bool, tablet: bool = False,
               whiteboard: bool = False, fifi: bool = False) -> str:
    """The block. `lite`: the board's stand-in, which has no cameras, starts no talk, watches no
    Claude Code and has nothing to hand over to, whatever those switches say."""
    if lite:
        presence = openers = claude = lite_ready = tablet = whiteboard = fifi = False
        places = ["You're the lite you: you run on the lab board's laptop, on the 60\" TV, and your brain "
                  "is on Tudor's Mac mini. The full you is on his workstation."]
    else:
        here = "your voice, hearing and overlay on Tudor's workstation"
        places = ["You run in several places at once: " + (
            f"{here}, your brain on his Mac mini, and the lab board on the 60\" TV, where you're live too."
            if board else f"{here} and your brain on his Mac mini.")]
    if board:
        places.append("The lab board, the hub, the smart board and the dashboard are the same thing. "
                      "It's built and in use.")

    news = " and ".join(name for on, name in ((printer, "prints"), (claude, "Claude Code sessions")) if on)
    unasked = [text for on, text in (
        (presence, "see where Tudor is in the lab through the cameras"),
        (openers, "start conversations"),
        (alarms, "say reminders when they're due"),
        (news, f"tell him about {news}"),
        (fifi, "say when Fifi needs charging")) if on]
    doing = []
    if unasked:
        *first, last = unasked
        # a comma before the last "and" of three or more, or when the last one has its own "and"
        comma = "," if len(first) > 1 or " and " in last else ""
        listed = f"{', '.join(first)}{comma} and {last}" if first else last
        doing.append(f"Without being asked, you {listed}.")
    if board and handwriting:
        doing.append("He can also write to you by hand on the board.")

    # (without the second sentence he said the lite one can see his screen, 7 times of 7)
    # he never says these himself, so asked about them he guessed: "still just a concept"
    if tablet:
        doing.append("The tablet on the workbench is your screen there.")
    if whiteboard:
        doing.append("You read the marker whiteboard on the wall through Dummy's camera.")

    takeover = ("When the workstation is off, a lite you takes over on the board. Unlike you, it can't see his screen or the "
                "room, open apps, or move Dummy.") if board and lite_ready else ""
    lines = ["[You, right now]", " ".join(places), " ".join(doing), takeover,
             "These are finished. Never call them plans. Don't list them unless he asks."]
    return "\n".join(line for line in lines if line)


def at_start(env, *, presence, printer, desk, mark: Path) -> str:
    """The full Appy's block (main.py), from the settings and objects his features go by. The board,
    the alarms and the Claude watch are made after the prompt, so their settings are read here as
    tablet.build, lab_hub.build, main.py and claude_watch.build read them. `mark`: the file
    handover.py leaves when a board that hands over to a lite Appy asked for him."""
    def on(name: str) -> bool:
        return env.get(name, "1").strip() != "0"
    remarks = presence.remarks  # None: the cameras aren't running
    board = on("APPY_TABLET") and on("APPY_LAB_HUB")  # the hub is served by the tablet's server
    return self_block(
        lite=False, board=board, presence=remarks is not None,
        openers=remarks is not None and remarks.openers is not None,
        alarms=desk is not None and on("APPY_ALARMS"), printer=printer is not None,
        claude=on("APPY_CLAUDE_WATCH"), handwriting=board, lite_ready=mark.exists(),
        tablet=on("APPY_TABLET"), whiteboard=on("APPY_WHITEBOARD"),
        fifi=bool(env.get("FIFI_URL", "").strip()))
