"""Desk file formats: tasks/reminders, project specs, journals and notes as markdown.

Pure parsing and formatting, no I/O. The Desk store builds on these.

Item line: `- [ ] <text> · due <when> · remind <when> · prio <high|low> · id <t-xxxx|r-xxxx>`
plus `· done YYYY-MM-DD` when ticked. Fields appear only when set, in that order.
"""
from __future__ import annotations

import datetime
import re
from dataclasses import dataclass
from typing import List, Optional, Tuple

SEP = " · "
BODY_INDENT = "    "  # a note's body lines (whiteboards) sit under it, indented this much
WHEN_ERROR = "due/remind must be YYYY-MM-DD or YYYY-MM-DD HH:MM"
_WHEN = re.compile(r"^(\d{4}-\d{2}-\d{2})(?: (\d{1,2}):(\d{2}))?$")
_ITEM = re.compile(r"^- \[([ xX])\] (.*)$")
_ID = re.compile(r"^[tr]-[a-z0-9]+$")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_PRIO_RANK = {"high": 0, "normal": 1, "low": 2}


@dataclass
class Item:
    id: str
    kind: str  # "task" | "reminder"
    text: str
    done: bool
    due: Optional[str]
    remind: Optional[str]
    prio: str = "normal"
    done_on: Optional[str] = None


def parse_item(line: str) -> Optional[Item]:
    m = _ITEM.match(line.rstrip("\r\n").rstrip())
    if not m:
        return None
    parts = m.group(2).split(SEP)
    text = parts[0].strip()
    fields = {}
    for part in parts[1:]:
        key, _, value = part.strip().partition(" ")
        fields[key] = value.strip()
    item_id = fields.get("id", "")
    if not text or not _ID.match(item_id):
        return None
    return Item(
        id=item_id,
        kind="task" if item_id.startswith("t-") else "reminder",
        text=text,
        done=m.group(1) != " ",
        due=fields.get("due") or None,
        remind=fields.get("remind") or None,
        prio=fields.get("prio") or "normal",
        done_on=fields.get("done") or None,
    )


def format_item(item: Item) -> str:
    parts = [item.text]
    if item.due:
        parts.append("due " + item.due)
    if item.remind:
        parts.append("remind " + item.remind)
    if item.prio and item.prio != "normal":
        parts.append("prio " + item.prio)
    parts.append("id " + item.id)
    if item.done_on:
        parts.append("done " + item.done_on)
    return "- [%s] %s" % ("x" if item.done else " ", SEP.join(parts))


def check_when(value: str) -> str:
    """Return the normalised date or date+time; ValueError if it isn't one."""
    m = _WHEN.match(str(value).strip())
    if not m:
        raise ValueError(WHEN_ERROR)
    try:
        datetime.date.fromisoformat(m.group(1))
        if m.group(2) is None:
            return m.group(1)
        hour, minute = int(m.group(2)), int(m.group(3))
        if hour > 23 or minute > 59:
            raise ValueError
    except ValueError:
        raise ValueError(WHEN_ERROR) from None
    return "%s %02d:%02d" % (m.group(1), hour, minute)


def when_date(value: str) -> datetime.date:
    return datetime.date.fromisoformat(value[:10])


# ---- spec ----

def _with_header(text: str, title: str) -> List[str]:
    lines = text.splitlines()
    if not lines or not lines[0].startswith("# "):
        lines.insert(0, "# " + title)
    return lines


def _spec_key(line: str) -> Optional[str]:
    """The lowercased key of a `- key: value` line, else None."""
    if not line.startswith("- ") or ":" not in line:
        return None
    return line[2:].split(":", 1)[0].strip().lower()


def set_spec_line(text: str, title: str, line: str) -> Tuple[str, Optional[str]]:
    """Replace the spec line with the same key (anywhere, old sections too), else add it to
    the end of the one list under the title (above any `## ` section an older file has).
    Returns the new text and the replaced value (None if nothing was replaced)."""
    lines = _with_header(text, title)
    new_line = "- " + line.strip()
    key = _spec_key(new_line)
    if key:
        for i, existing in enumerate(lines):
            if _spec_key(existing) == key:
                old = existing[2:].split(":", 1)[1].strip()
                lines[i] = new_line
                return "\n".join(lines) + "\n", old
    end = next((i for i, l in enumerate(lines) if l.startswith("## ")), len(lines))
    while end > 1 and not lines[end - 1].strip():
        end -= 1
    lines.insert(end, new_line)
    return "\n".join(lines) + "\n", None


def remove_spec_line(text: str, which: str) -> Tuple[str, List[str]]:
    """Take spec lines out: every `- key: value` line whose key is `which` (or its part
    before a ":": "Power: 6 V" means the Power line), or a plain bullet whose text is
    `which`; case-blind. Returns the new text and the lines taken out (bullets dropped)."""
    want = which.strip().removeprefix("- ").strip().lower()
    key = want.split(":", 1)[0].strip()
    if not key:
        return text, []
    kept, gone = [], []
    for line in text.splitlines():
        found = _spec_key(line)
        bare = line[2:].strip().lower() if line.startswith("- ") else None
        if (found is not None and found == key) or (found is None and bare == want):
            gone.append(line[2:].strip())
        else:
            kept.append(line)
    if not gone:
        return text, []
    return "\n".join(kept) + "\n", gone


_KEYED = re.compile(r"^[^:;]{1,40}:\s*\S")


def spec_lines(text: str) -> List[str]:
    """The spec facts in `text`: one per line (a real or a written "\\n"; a leading "- "
    dropped), and `a: 1; b: 2`
    split when every part is `key: value` (a semicolon inside one value stays)."""
    out: List[str] = []
    # a literal backslash-n counts too: the model may copy an escaped example
    for raw in re.split(r"\r?\n|\\n", text):
        line = raw.strip()
        if line.startswith("- "):
            line = line[2:].strip()
        if not line:
            continue
        parts = [p.strip() for p in line.split(";")]
        if len(parts) > 1 and all(_KEYED.match(p) for p in parts):
            out += parts
        else:
            out.append(line)
    return out


def parse_spec(text: str) -> List[dict]:
    """The spec as sections; the one list (lines above any heading) has the name ""."""
    sections: List[dict] = []
    for raw in text.splitlines():
        line = raw.rstrip("\r")
        if line.startswith("## "):
            sections.append({"name": line[3:].strip(), "lines": []})
        elif line.startswith("- "):
            if not sections:
                sections.append({"name": "", "lines": []})
            key, sep, value = line[2:].partition(":")
            if sep:
                sections[-1]["lines"].append({"key": key.strip(), "value": value.strip()})
            else:
                sections[-1]["lines"].append({"key": "", "value": line[2:].strip()})
    return sections


# ---- journal and notes ----

def append_dated(text: str, title: str, day: datetime.date, entry: str, journal: bool) -> str:
    lines = _with_header(text, title)
    stamp = day.isoformat()
    if not journal:
        lines.append("- %s%s%s" % (stamp, SEP, entry))
        return "\n".join(lines) + "\n"
    heading = "## " + stamp
    start = next((i for i, l in enumerate(lines) if l.strip() == heading), None)
    if start is None:
        lines += [heading, "- " + entry]
    else:
        end = start + 1
        while end < len(lines) and not lines[end].startswith("## "):
            end += 1
        while end > start + 1 and not lines[end - 1].strip():
            end -= 1
        lines.insert(end, "- " + entry)
    return "\n".join(lines) + "\n"


def parse_journal(text: str) -> List[dict]:
    days: List[dict] = []
    for raw in text.splitlines():
        line = raw.rstrip("\r")
        if line.startswith("## ") and _DAY.match(line[3:].strip()):
            days.append({"date": line[3:].strip(), "entries": []})
        elif line.startswith("## "):
            days.append({"date": "", "entries": []})  # unknown heading: swallow its bullets
        elif days and line.startswith("- "):
            days[-1]["entries"].append(line[2:].strip())
    return sorted((d for d in days if d["date"]), key=lambda d: d["date"], reverse=True)


def parse_notes(text: str, with_body: bool = False) -> List[dict]:
    """Notes, newest first. A note's body (a whiteboard's Markdown) is the lines indented by
    4 spaces under it; `with_body` adds it as "body" (the card shows only the lines)."""
    notes = []
    current = None
    for raw in text.splitlines():
        line = raw.rstrip("\r")
        if current is not None and (line.startswith(BODY_INDENT) or not line.strip()):
            current.setdefault("_body", []).append(line[len(BODY_INDENT):])
            continue
        current = None
        if not line.startswith("- "):
            continue
        day, sep, body = line[2:].partition(SEP)
        if sep and _DAY.match(day.strip()):
            current = {"date": day.strip(), "text": body.strip()}
            notes.append(current)
    for note in notes:
        lines = note.pop("_body", [])
        while lines and not lines[-1].strip():
            lines.pop()
        if with_body and lines:
            note["body"] = "\n".join(lines)
    notes.reverse()  # stable sort below then keeps later entries of a day first
    return sorted(notes, key=lambda n: n["date"], reverse=True)


# ---- agenda ----

def _earliest(item: Item) -> Optional[str]:
    """The earlier of due/remind as a sortable 'YYYY-MM-DD HH:MM' string.

    A date-only value counts as end of day, so it sorts after timed values that day."""
    whens = [w if len(w) > 10 else w + " 23:59" for w in (item.due, item.remind) if w]
    return min(whens) if whens else None


def label(item: Item, today: datetime.date) -> Tuple[str, bool]:
    when = _earliest(item)
    if when is None:
        return "", False
    day = when_date(when)
    delta = (day - today).days
    if delta < 0:
        return "%d %s" % (day.day, day.strftime("%b")), True
    if delta == 0:
        timed = [w[11:] for w in (item.due, item.remind) if w and len(w) > 10 and w[:10] == when[:10]]
        return (min(timed) if timed else "today"), False
    if delta == 1:
        return "tomorrow", False
    if delta < 7:
        return day.strftime("%a"), False
    return "%d %s" % (day.day, day.strftime("%b")), False


def agenda_key(item: Item, today: datetime.date, position: int) -> tuple:
    when = _earliest(item)
    if when is not None:
        delta = (when_date(when) - today).days
        if delta <= 0:
            return (0, when, position)
        if delta <= 7:
            return (1, when, position)
    return (2, _PRIO_RANK.get(item.prio, 1), when or "9999-99-99 99:99", position)
