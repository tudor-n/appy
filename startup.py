"""What Appy knows and says when he starts (Appy 4.4 PR 1).

See docs/superpowers/specs/2026-12-12-proactivity-design.md, "PR 1". His version is VERSION
("jv4.4.0": "jv" is Jarvis version, on purpose) and goes into the system prompt, so he always
knows it. WHATS_NEW.md has a few lines per version for him to retell, once, at the first start
on a newer version.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent

_VERSION = re.compile(r"^jv(\d+(?:\.\d+)*)$")
_HEADING = re.compile(r"^##\s+(\S+)\s*$")


def parse_version(v: str | None) -> tuple[int, ...] | None:
    """"jv4.4.0" -> (4, 4, 0); anything else -> None."""
    m = _VERSION.match((v or "").strip())
    return tuple(int(part) for part in m.group(1).split(".")) if m else None


def is_newer(a: str | None, b: str | None) -> bool:
    """`a` is a version, and later than `b` (or `b` isn't one)."""
    pa, pb = parse_version(a), parse_version(b)
    return pa is not None and (pb is None or pa > pb)


def read_version(root: Path = ROOT) -> str | None:
    """The version in root/VERSION, or None without a readable one."""
    try:
        lines = (root / "VERSION").read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    first = lines[0].strip() if lines else ""
    return first if parse_version(first) else None


def whats_new(root: Path = ROOT) -> dict[str, str]:
    """Version -> its section of root/WHATS_NEW.md ("## jv4.4.0" headings); {} without it."""
    try:
        text = (root / "WHATS_NEW.md").read_text(encoding="utf-8")
    except OSError:
        return {}
    sections: dict[str, list[str]] = {}
    current = None
    for line in text.splitlines():
        heading = _HEADING.match(line)
        if heading:
            current = heading.group(1)
            sections[current] = []
        elif current is not None:
            sections[current].append(line)
    return {v: "\n".join(lines).strip() for v, lines in sections.items()}


def news_since(announced: str | None, current: str | None,
               sections: dict[str, str]) -> str | None:
    """What's new for Appy to tell: every version after `announced` up to `current`, oldest
    first. Nothing announced yet (the first start ever): only `current`'s, not the history."""
    if not is_newer(current, announced):
        return None
    if announced is None or parse_version(announced) is None:
        versions = [current] if current in sections else []
    else:
        versions = sorted((v for v in sections
                           if is_newer(v, announced) and not is_newer(v, current)),
                          key=parse_version)
    parts = [f"{v}:\n{sections[v]}" for v in versions if sections.get(v)]
    return "\n\n".join(parts) or None
