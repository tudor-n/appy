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


def _n(count: int, one: str, many: str | None = None) -> str:
    words = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five"}
    return f"{words.get(count, count)} {one if count == 1 else (many or one + 's')}"


def problem_turn(line: str) -> str:
    return ("[whiteboard] The whiteboard capture Tudor asked for didn't work. Tell him in one "
            f"short line, in your words: \"{line}\" No greeting.")


def _content(o: dict) -> str:
    text = " / ".join(o.get("lines") or [])
    if len(text) > CONTENT_CHARS:
        text = text[:CONTENT_CHARS - 1] + "…"
    return text


def result_turn(o: dict) -> str:
    """`o`: title, lines, todos (count), drawn, undrawn, unreadable (count), filed (bool),
    where (project title), why (why not filed), body_kept, shown (on the tablet), saved (the
    .md on the laptop)."""
    facts = [f"title \"{o.get('title') or 'untitled'}\""]
    facts.append(_n(o.get("todos", 0), "to-do") if o.get("todos") else "no to-dos")
    if o.get("drawn"):
        facts.append(_n(o["drawn"], "diagram") + " drawn")
    if o.get("undrawn"):
        facts.append(_n(o["undrawn"], "diagram") + " it couldn't turn into a diagram (the photo of "
                     "it is shown instead)")
    if o.get("unreadable"):
        facts.append(_n(o["unreadable"], "part") + " unreadable: say so")
    if o.get("filed"):
        tasks = " with the to-dos as tasks" if o.get("todos") else ""
        facts.append(f"filed under {o.get('where') or 'General'} as a note{tasks}")
        if not o.get("body_kept"):
            facts.append("but the desk only took its title line (the Mac's desk needs updating); "
                         f"the full text is on the laptop at {o.get('saved')}")
    else:
        facts.append(f"not filed on the desk ({o.get('why') or 'the desk is off'})")
    facts.append("it's on the tablet" if o.get("shown") else "not on the tablet (it's off)")
    facts.append("\"copy that\" copies it as Markdown")
    content = _content(o)
    said = (f" What the board says, for his follow-ups (don't read it out): \"{content}\"."
            if content else "")
    return ("[whiteboard] The whiteboard capture Tudor asked for is done: " + "; ".join(facts)
            + "." + said + " Tell him in one short line, like \"Got it: three to-dos and a "
            "diagram, filed under Fifi. It's on the tablet.\" No greeting.")
