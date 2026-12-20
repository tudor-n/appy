"""Tidying what Appy files on the desk, before it goes to the Mac.

Seen live (11 Dec): two ideas in one note ("Feature idea: ... Feature idea: ..."), a spec
line with no key (drawn as a stray bullet), descriptions in lower case, and full stops on
some tasks and spec facts but not others. The model is told the format; this makes sure.
"""
from __future__ import annotations

import re
from typing import List, Optional

# A spec line saying what the project is and does: shown on its overview
ABOUT_KEYS = ("about", "description", "overview", "summary", "purpose", "what it is",
              "what it does", "goal")

# "Feature idea:", "V2 hardware:": up to four words, then a colon and a space
_LABEL = r"[A-Za-z0-9][\w'/-]*(?: [\w'/-]+){0,3}:\s"
_STARTS_LABELLED = re.compile(_LABEL)
# A sentence end followed by another label: where a second labelled item starts
_NEXT_LABEL = re.compile(r"(?<=[.!?])\s+(?=" + _LABEL + ")")
_LINES = re.compile(r"\r?\n|\\n")
# Not a sentence end: "e.g.", "i.e.", "etc." before the space
_ABBREV = re.compile(r"(?:\b(?:[a-z]\.){2,}|\b(?:etc|vs|approx|incl|ca)\.)$", re.IGNORECASE)
_SENTENCE_START = re.compile(r"(^|[.!?]\s+)([a-z]+)(?=[\s,;:!?)]|$)")
_KEYED = re.compile(r"^[^:\n]{1,40}:\s*\S")


def tidy_text(text: str) -> str:
    """Every sentence starts with a capital: a word in plain lower case only ("she" ->
    "She"; "iPhone", "eBay", "pH", "jv4.3.4" keep their own)."""
    text = text.strip()

    def up(m: re.Match) -> str:
        before = text[:m.start(2)].rstrip()
        if m.group(1) and _ABBREV.search(before):
            return m.group(0)
        return m.group(1) + m.group(2)[0].upper() + m.group(2)[1:]

    return _SENTENCE_START.sub(up, text)


def _one_sentence(text: str) -> bool:
    return not re.search(r"[.!?]\s+\S", text)


def _no_full_stop(text: str) -> str:
    """Drop one closing full stop from a single sentence (not "...")."""
    if text.endswith(".") and not text.endswith("..") and _one_sentence(text):
        return text[:-1].rstrip()
    return text


def entries(text: str) -> List[str]:
    """A note or journal text as its entries: one per line, and labelled items one each
    ("Feature idea: A. Feature idea: B." is two), each tidied."""
    out: List[str] = []
    for line in _LINES.split(text):
        line = line.strip().removeprefix("- ").strip()
        if not line:
            continue
        parts = _NEXT_LABEL.split(line) if _STARTS_LABELLED.match(line) else [line]
        out += [tidy_text(p) for p in parts if p.strip()]
    return out


def tidy_task(text: str) -> str:
    """A task: a capital, no closing full stop (as most of them read)."""
    return _no_full_stop(tidy_text(text))


def spec_lines(text: str) -> List[str]:
    return [l.strip().removeprefix("- ").strip() for l in _LINES.split(text) if l.strip()]


def tidy_spec_line(line: str) -> str:
    """`Key: value`: a fact without a closing full stop; a description (`ABOUT_KEYS`) as
    sentences, with capitals and its full stop."""
    line = line.strip().removeprefix("- ").strip()
    key, sep, value = line.partition(":")
    if not sep:
        return line
    key, value = key.strip(), value.strip()
    if key.lower() in ABOUT_KEYS:
        value = tidy_text(value)
    else:
        value = _no_full_stop(value)
    return f"{key}: {value}"


def is_about(entries_: List[str]) -> bool:
    """A note or journal text (as `entries`) that is only a project's description, keyed
    like `ABOUT_KEYS`. Seen live (20 Dec): asked to add a description, then to put it on
    the overview, Appy filed "About: ..." as a note four times; only a spec line shows there."""
    if len(entries_) != 1:
        return False
    key, sep, value = entries_[0].partition(":")
    return bool(sep and value.strip()) and key.strip().lower() in ABOUT_KEYS


def spec_problem(text: str) -> Optional[str]:
    """Why a spec text can't be filed as it is (a line with no key), else None."""
    for line in spec_lines(text):
        if not _KEYED.match(line):
            return (f"spec lines are Key: value, one per line (e.g. 'Clamp holder: 3D-printed "
                    f"PETG'); '{line[:60]}' has no key: call again with one")
    return None
