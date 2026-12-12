"""Reading the board: one side call to Gemma with the cleaned photo (reasoning off, JSON only,
never in the chat), to-dos sorted by code rules, and the Markdown that goes to the desk, the
tablet and the clipboard.

To-dos: with reasoning off the model left `todos` empty on the synthetic board (spec,
Feasibility), so the lines are sorted by code too: an open checkbox, a "TODO"/"to do:" lead,
an upper-case TODO anywhere, or a list item under a "TODO"/"To do"/"To-dos" heading. A ticked
box is done, not a to-do. The model's own picks count only for text that isn't on any line it
transcribed: on the synthetic board it called a plain "- ask Mia ..." bullet a to-do (live,
12 Dec), so for the lines the code rules decide.
"""
from __future__ import annotations

import re
from datetime import date

READ_TIMEOUT_S = 60.0
MAX_TOKENS = 1500

READ_PROMPT = """This is a photo of a whiteboard, straightened and cleaned up. Transcribe it.

Rules:
- Copy the text exactly as written: the same words, spelling, numbers and capitals. Don't \
correct, complete, reword or summarise anything.
- "lines": one entry per written line, top to bottom, left to right. Keep list markers as \
written at the start of a line (-, *, 1.). Write a drawn checkbox as [ ] and a ticked one as \
[x], in plain ASCII, never as a symbol.
- Never guess. Text you can't read with confidence goes in "unreadable" (say where it is, \
e.g. "two words under the diagram"); in "lines" put [?] where the unreadable word was.
- "todos": only lines the board marks as to-dos (a checkbox, "TODO", "- [ ]"), without the \
marker. None marked: [].
- "diagrams": each drawn diagram (boxes and arrows, a flow, a tree) as Mermaid: flowchart LR \
or TD unless it is clearly another kind; node ids without spaces, the written words as \
labels in quotes, e.g. A["Edge IR"] --> B["Pi 5"]. "caption": a few words naming it. "box": \
where the diagram is in the photo, [left, top, right, bottom], each from 0 to 1000 (thousandths \
of the width and height). Text inside a diagram goes in the diagram, not in "lines".
- "title": the board's heading if it has one, else 2-5 words saying what it's about.
- "is_whiteboard": false if this isn't a whiteboard with writing on it (a wall, a desk, a \
blank board); then leave everything else empty.

Answer with JSON only."""

_STRINGS = {"type": "array", "items": {"type": "string"}}
READ_SCHEMA = {
    "type": "object",
    "properties": {
        "is_whiteboard": {"type": "boolean"},
        "title": {"type": "string"},
        "lines": _STRINGS,
        "todos": _STRINGS,
        "diagrams": {"type": "array", "items": {
            "type": "object",
            "properties": {"caption": {"type": "string"}, "mermaid": {"type": "string"},
                           "box": {"type": "array", "items": {"type": "number"}}},
            "required": ["caption", "mermaid", "box"],
            "additionalProperties": False}},
        "unreadable": _STRINGS,
    },
    "required": ["is_whiteboard", "title", "lines", "todos", "diagrams", "unreadable"],
    "additionalProperties": False,
}


# A drawn checkbox came back as U+001A at the start of its line, 3 runs in 3 (live, 12 Dec): a
# leading control or replacement character is the box the model couldn't spell
_BROKEN_MARK = re.compile(r"^[\x00-\x08\x0b-\x1f\x7f\ufffd]+\s*")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def _line(text: str) -> str:
    text = text.strip()
    if _BROKEN_MARK.match(text):
        text = "[ ] " + _BROKEN_MARK.sub("", text)
    return _CONTROL.sub("", text).strip()


def _strings(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [t for v in value if isinstance(v, str) and (t := _line(v))]


def _box(value) -> list[float] | None:
    if not isinstance(value, list) or len(value) != 4:
        return None
    try:
        box = [float(v) for v in value]
    except (TypeError, ValueError):
        return None
    box = [v / 10 for v in box]  # asked in thousandths, Gemma's own scale; kept as percent
    if min(box) < 0 or max(box) > 100 or box[2] <= box[0] or box[3] <= box[1]:
        return None
    return box


def unfence(src: str) -> str:
    return re.sub(r"^\s*```\s*(?:mermaid)?\s*\n?|\n?\s*```\s*$", "", src or "").strip()


_LABEL = re.compile(r"""\[\s*"?([^"\]]+?)"?\s*\]|\(\s*"?([^")]+?)"?\s*\)|\{\s*"?([^"}]+?)"?\s*\}""")


def labels(mermaid: str) -> set[str]:
    """The node labels in a Mermaid source, lower-cased: A["Edge IR"] -> "edge ir"."""
    return {next(g for g in m.groups() if g).strip().lower() for m in _LABEL.finditer(mermaid)}


# -- unreadable boards (T1: the real board, too far away to read) ---------------------------------
# Where a word couldn't be read the model wrote "[?]" as asked, but also "???", "[-]",
# "[unreadable]", "[box]" (live, T1). A line is unreadable when at least half its words are such
# placeholders; a diagram when at least half its labels are (or are empty, or only name the
# shape: "box", "text").
LINE_UNREADABLE = 0.5
DIAGRAM_UNREADABLE = 0.5
# The board is "mostly unreadable" (no note on the desk, no tasks: see job.deliver) when this
# share of its parts is: lines, diagrams, and each part the model lists as unreadable
MOSTLY_UNREADABLE = 0.6
# ...or this share, on a board narrower than SMALL_BOARD_PX in the camera's frame: its writing is
# then ~10-20 px high, and on T1 (503 px) the model made up labels ("router core", "switch
# fabric") while listing that text as unreadable
SMALL_BOARD_PX = 1000
SMALL_BOARD_UNREADABLE = 0.4

_PLACEHOLDER = re.compile(
    r"^(?:\?+|\[[^\w\]]*\]|\[\s*(?:unreadable|illegible|unclear|unknown|box|text|words?)\s*\]"
    r"|unreadable|illegible)[.,;:]?$", re.IGNORECASE)
_PLACEHOLDER_WORD = re.compile(r"\[\s*(?:unreadable|illegible|unclear)\s*\]", re.IGNORECASE)
_CHECKBOX = re.compile(r"^\[[ xX✓✔]?\]$")


def _placeholder_share(text: str) -> float | None:
    """The share of `text`'s words that are placeholders; None when it has no words."""
    words = placeholders = 0
    for token in text.split():
        if _CHECKBOX.match(token):
            continue
        if _PLACEHOLDER.match(token):
            words += 1
            placeholders += 1
        elif re.search(r"\w", token):
            words += 1
    return placeholders / words if words else None


def line_unreadable(line: str) -> bool:
    share = _placeholder_share(line)
    return share is None or share >= LINE_UNREADABLE


# a label that only names the shape (live, T1: A["box"] --> B["text"])
_GENERIC_LABEL = re.compile(r"^\s*(?:box|text|label|node|words?)\s*$", re.IGNORECASE)
_NODE_LABEL = re.compile(r'[\[\(\{>]+\s*"([^"]*)"\s*[\]\)\}]+|[\[\(\{>]+([^"\[\]\(\)\{\}]*)[\]\)\}]+')


def diagram_unreadable(mermaid: str) -> bool:
    """At least half its node labels are placeholders or empty (bare ids count as readable)."""
    found = [m.group(1) if m.group(1) is not None else m.group(2)
             for m in _NODE_LABEL.finditer(mermaid)]
    if not found:
        return False
    bad = sum(1 for label in found if _GENERIC_LABEL.match(label)
              or (s := _placeholder_share(label)) is None or s >= 0.5)
    return bad / len(found) >= DIAGRAM_UNREADABLE


def mostly_unreadable(reading: dict, board_width: int) -> bool:
    lines, diagrams, listed = (reading.get(k) or [] for k in ("lines", "diagrams", "unreadable"))
    parts = len(lines) + len(diagrams) + len(listed)
    if not parts:
        return False  # a blank board
    bad = (sum(map(line_unreadable, lines)) + sum(not d.get("readable", True) for d in diagrams)
           + len(listed))
    bar = SMALL_BOARD_UNREADABLE if board_width < SMALL_BOARD_PX else MOSTLY_UNREADABLE
    return bad / parts >= bar


def normalise(data: dict) -> dict:
    diagrams = []
    for d in data.get("diagrams") or ():
        if not isinstance(d, dict) or not unfence(str(d.get("mermaid") or "")):
            continue
        src = unfence(str(d["mermaid"]))
        diagrams.append({"caption": str(d.get("caption") or "").strip() or "diagram",
                         "mermaid": src, "box": _box(d.get("box")),
                         "readable": not diagram_unreadable(src)})
    lines = [_PLACEHOLDER_WORD.sub("[?]", line) for line in _strings(data.get("lines"))]
    # a diagram's box labels copied into the lines too (live, 12 Dec: one run in two)
    in_diagrams = set().union(*(labels(d["mermaid"]) for d in diagrams)) if diagrams else set()
    lines = [line for line in lines if line.lower() not in in_diagrams]
    seen = bool(lines or diagrams)
    return {"is_whiteboard": bool(data.get("is_whiteboard", seen)),
            "title": str(data.get("title") or "").strip(),
            "lines": lines, "todos": _strings(data.get("todos")), "diagrams": diagrams,
            "unreadable": _strings(data.get("unreadable"))}


def read_board(llm, jpeg: bytes, timeout: float = READ_TIMEOUT_S) -> dict:
    """The board as {is_whiteboard, title, lines, todos, diagrams [{caption, mermaid, box}],
    unreadable}. Raises taste.llm.LLMError when the model fails."""
    return normalise(llm.complete_json(READ_PROMPT, READ_SCHEMA, timeout=timeout, images=[jpeg]))


# -- where the board is (when finding it locally failed) -----------------------------------------
# A small side call on the whole frame (~2-4 s on the Mac, T1). The box's edges are named: asked
# for [left, top, right, bottom], Gemma answered in its own detection order [top, left, bottom,
# right] (live, T1); named edges came back right.
LOCATE_TIMEOUT_S = 20.0
LOCATE_PROMPT = """Is there a whiteboard in this photo? Answer with JSON: "is_whiteboard": true \
or false; "box": where the whiteboard is, its frame included: its top, left, bottom and right \
edges, each from 0 to 1000 (thousandths of the photo's height for top and bottom, of its width \
for left and right); all 0 when there's none."""
_EDGES = ("top", "left", "bottom", "right")
LOCATE_SCHEMA = {
    "type": "object",
    "properties": {
        "is_whiteboard": {"type": "boolean"},
        "box": {"type": "object", "properties": {k: {"type": "number"} for k in _EDGES},
                "required": list(_EDGES), "additionalProperties": False},
    },
    "required": ["is_whiteboard", "box"],
    "additionalProperties": False,
}


def locate_board(llm, jpeg: bytes, timeout: float = LOCATE_TIMEOUT_S) -> dict:
    """{is_whiteboard, box: [left, top, right, bottom] in percent, or None}. Raises LLMError."""
    data = llm.complete_json(LOCATE_PROMPT, LOCATE_SCHEMA, timeout=timeout, images=[jpeg])
    box = data.get("box")
    named = None
    if isinstance(box, dict):
        try:
            named = _box([box["left"], box["top"], box["right"], box["bottom"]])
        except KeyError:
            named = None
    return {"is_whiteboard": bool(data.get("is_whiteboard")), "box": named}


# -- to-dos ------------------------------------------------------------------------------------
_BULLET = r"(?:[-*•·]\s*|\d+[.)]\s*)?"
_OPEN_BOX = re.compile(r"^\s*" + _BULLET + r"(?:\[\s?\]|☐|□|◻|❏)\s*(?P<t>.+)$")
_TICKED = re.compile(r"^\s*" + _BULLET + r"(?:\[[xX✓✔]\]|☑|☒|✓|✔|✅)")
_TODO_LEAD = re.compile(r"^\s*" + _BULLET + r"to-?\s?do\s*[:\-–—]\s*(?P<t>.+)$", re.IGNORECASE)
_TODO_HEADING = re.compile(r"^\s*#*\s*(?:to-?\s?dos?|to-?\s?do\s+list)\s*:?\s*$", re.IGNORECASE)
_TODO_WORD = re.compile(r"\s*[(\[]?\bTODO\b[)\]]?\s*[:\-–—]?\s*")
_LIST_ITEM = re.compile(r"^\s*(?:[-*•·]|\d+[.)])\s+(?P<t>.+)$")
_TODO_MARK = re.compile(r"\s*[(\[]\s*to-?\s?do\s*[)\]]\s*", re.IGNORECASE)  # "order PCBs (todo)"


def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def _heading_like(line: str) -> bool:
    """Ends a plain to-do section: "## Ideas", "Notes:", "IDEAS", "Notes"."""
    text = line.strip()
    letters = re.sub(r"[^A-Za-z]", "", text)
    return (text.startswith("#") or text.endswith(":") or (len(letters) > 1 and letters.isupper())
            or (len(text.split()) == 1 and text[:1].isupper()))


def sort_todos(lines: list[str], model_todos: list[str]) -> list[str]:
    """The to-dos, by code rules, plus the model's own picks. Under a TODO / "To do:" heading
    every line counts: a bulleted section ends at the first plain line, a plain one at a blank
    or heading-like line. The model's pick is dropped when it's a line the board doesn't mark
    as a to-do (live, 12 Dec: it listed a plain bullet); kept when it isn't on a line, or its
    line is in a TODO section or marked "(todo)"."""
    found: list[str] = []
    todoish: set[int] = set()  # the lines that are to-dos, by index
    section = None             # None, "new" (just after the heading), "list" or "plain"
    for i, line in enumerate(lines):
        if _TODO_HEADING.match(line):
            section = "new"
            continue
        if not line.strip():
            section = None
            continue
        if _TICKED.match(line):
            continue
        if m := _OPEN_BOX.match(line) or _TODO_LEAD.match(line):
            found.append(m["t"])
            todoish.add(i)
            continue
        if section:
            if m := _LIST_ITEM.match(line):
                section = "list" if section == "new" else section
                found.append(m["t"])
                todoish.add(i)
                continue
            if section != "list" and not _heading_like(line):
                section = "plain"
                text = _TODO_MARK.sub(" ", line)
                found.append(_TODO_WORD.sub(" ", text) if "TODO" in text else text)
                todoish.add(i)
                continue
            section = None
        if _TODO_MARK.search(line):
            m = _LIST_ITEM.match(line)
            found.append(_TODO_MARK.sub(" ", m["t"] if m else line))
            todoish.add(i)
        elif _TODO_WORD.search(line) and "TODO" in line:
            found.append(_TODO_WORD.sub(" ", line))
            todoish.add(i)
    on_lines = [_key(line) for line in lines]

    def keep(todo: str) -> bool:
        hits = [i for i, k in enumerate(on_lines) if _key(todo) in k]
        return not hits or any(i in todoish for i in hits)
    extra = [t for t in model_todos if _key(t) and keep(t)]
    out, seen = [], set()
    for text in found + extra:
        text = text.strip(" \t-:–—.").strip()
        if text and (k := _key(text)) and k not in seen:
            seen.add(k)
            out.append(text)
    return out


# -- the Markdown ------------------------------------------------------------------------------
_LISTISH = re.compile(r"^\s*(?:[-*•·]|\d+[.)]|\[[ xX✓✔]?\]|☐|□|☑|☒)\s")
TITLE_MAX = 120
COULDNT = "couldn't turn this into a diagram"
COULDNT_READ = "couldn't read this diagram"


def note_title(title: str, day: date) -> str:
    title = " ".join((title or "untitled").split())
    if len(title) > TITLE_MAX:
        title = title[:TITLE_MAX - 1] + "…"
    return f"Whiteboard, {day.day} {day:%b}: {title}"


def _lines_block(lines: list[str]) -> str:
    out = ""
    prev_list = False
    for line in lines:
        is_list = bool(_LISTISH.match(line))
        if out:
            out += "\n" if (is_list and prev_list) else "\n\n"
        out += line
        prev_list = is_list
    return out


def markdown(reading: dict, todos: list[str], diagrams: list[dict], day: date,
             photo: str | None) -> str:
    """`diagrams`: [{caption, mermaid, drawn, unreadable}] (the source that drew, or the
    model's when it didn't; an unreadable one gets no Mermaid at all)."""
    parts = ["# " + note_title(reading.get("title", ""), day)]
    if reading.get("lines"):
        parts.append(_lines_block(reading["lines"]))
    if todos:
        parts.append("## To-dos\n\n" + "\n".join(f"- [ ] {t}" for t in todos))
    if diagrams:
        chunks = ["## Diagrams"]
        for d in diagrams:
            if d.get("unreadable"):  # a Mermaid of question marks helps nobody (T1)
                chunks.append(f"### {d['caption']}\n\n({COULDNT_READ}; it's in the photo)")
            elif d.get("drawn"):
                chunks.append(f"### {d['caption']}\n\n```mermaid\n{d['mermaid']}\n```")
            else:
                chunks.append(f"### {d['caption']}\n\n({COULDNT}; it's in the photo)\n\n"
                              f"```\n{d['mermaid']}\n```")
        parts.append("\n\n".join(chunks))
    if reading.get("unreadable"):
        parts.append("## Unreadable\n\n" + "\n".join(f"- {u}" for u in reading["unreadable"]))
    if photo:
        parts.append(f"Photo: {photo}")
    return "\n\n".join(parts) + "\n"
