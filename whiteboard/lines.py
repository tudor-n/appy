"""The self-started turns the whiteboard job gives Appy (source "whiteboard" in main.py): the
result of a capture Tudor asked for, what went wrong, and the camera reminder. Appy says them in
his own words; the facts are in code."""
from __future__ import annotations

NOT_A_BOARD = "I don't see the board. Is the camera turned?"
CONTENT_CHARS = 800  # how much of the board's text rides along, for "what was on it?"

REMINDER_TURN = (
    "[whiteboard] Dummy's camera is still turned to the whiteboard, 15 minutes after the "
    "capture. Tell him once, in one short line, e.g. \"Camera's still on the whiteboard, by the "
    "way.\" No greeting.")


def _num(count: int) -> str:
    return str({1: "one", 2: "two", 3: "three", 4: "four", 5: "five"}.get(count, count))


def _n(count: int, one: str, many: str | None = None) -> str:
    return f"{_num(count)} {one if count == 1 else (many or one + 's')}"


def _tasks(todos: int, tasks: int) -> str:
    """What filing did with the to-dos, by the count the desk took (some can fail, and past
    job.MAX_TASKS they aren't tried)."""
    if not todos:
        return ""
    if tasks >= todos:
        return " with the to-dos as tasks"
    if tasks <= 0:
        return " (the to-dos are in the note only: the task list didn't take them)"
    return (f" with {_num(tasks)} of {_num(todos)} to-dos as tasks (the rest didn't file; "
            "they're in the note)")


def problem_turn(line: str) -> str:
    return ("[whiteboard] The whiteboard capture Tudor asked for didn't work. Tell him in one "
            f"short line, in your words: \"{line}\" No greeting.")


def unreadable_turn(o: dict) -> str:
    """`o`: width (the board's, in the camera's pixels), small (below read.SMALL_BOARD_PX),
    shown, unshown, photo (kept on the laptop)."""
    if o.get("small"):
        why = (f"the board is only {o.get('width')} px wide in the camera's picture, so the writing "
               "is a few pixels high: the camera's too far away (the board's too small in the "
               "picture); moving the camera closer to the board would fix it")
        like = ("I can see the board but can't read most of it: it's too small in the picture. "
                "Move the camera closer?")
    else:
        why = (f"the board is {o.get('width')} px wide in the picture, big enough, so probably "
               "glare, faint marker or a blurry picture")
        like = "I can see the board but can't read most of it: glare or faint marker, maybe."
    unshown = o.get("unshown") or "it's off"
    shown = ("the photo is on the tablet so he can see it" if o.get("shown")
             else f"not on the tablet ({unshown})")
    return ("[whiteboard] The whiteboard capture Tudor asked for: you could see the board but "
            f"couldn't read most of it. The likely reason: {why}. Nothing was filed (not filed on "
            f"the desk, no tasks); {shown}; the photo is kept at {o.get('photo')}. Tell him in one "
            f"short line, like \"{like}\" No greeting.")


def _content(o: dict) -> str:
    text = " / ".join(o.get("lines") or [])
    if len(text) > CONTENT_CHARS:
        text = text[:CONTENT_CHARS - 1] + "…"
    return text


def result_turn(o: dict) -> str:
    """`o`: title, lines, todos (count), drawn, undrawn, unread (diagrams it couldn't read),
    unreadable (count), filed (bool),
    where (project title), why (why not filed), body_kept, tasks (how many to-dos the desk
    took as tasks), shown (on the tablet), unshown (why not: "it's off", "couldn't show it"),
    saved (the .md on the laptop)."""
    facts = [f"title \"{o.get('title') or 'untitled'}\""]
    facts.append(_n(o.get("todos", 0), "to-do") if o.get("todos") else "no to-dos")
    if o.get("drawn"):
        facts.append(_n(o["drawn"], "diagram") + " drawn")
    if o.get("undrawn"):
        facts.append(_n(o["undrawn"], "diagram") + " it couldn't turn into a diagram (the photo of "
                     "it is shown instead)")
    if o.get("unread"):
        facts.append(_n(o["unread"], "diagram") + " it couldn't read (the photo of it is shown "
                     "instead)")
    if o.get("unreadable"):
        facts.append(_n(o["unreadable"], "part") + " unreadable: say so")
    if o.get("filed"):
        tasks = _tasks(o.get("todos", 0), o.get("tasks", 0))
        facts.append(f"filed under {o.get('where') or 'General'} as a note{tasks}")
        if not o.get("body_kept"):
            facts.append("but the desk only took its title line (the Mac's desk needs updating); "
                         f"the full text is on the laptop at {o.get('saved')}")
    else:
        facts.append(f"not filed on the desk ({o.get('why') or 'the desk is off'})")
    unshown = o.get("unshown") or "it's off"
    facts.append("it's on the tablet" if o.get("shown") else f"not on the tablet ({unshown})")
    facts.append("\"copy that\" copies it as Markdown")
    content = _content(o)
    said = (f" What the board says, for his follow-ups (don't read it out): \"{content}\"."
            if content else "")
    return ("[whiteboard] The whiteboard capture Tudor asked for is done: " + "; ".join(facts)
            + "." + said + " Tell him in one short line, like \"Got it: three to-dos and a "
            "diagram, filed under Fifi. It's on the tablet.\" No greeting.")
