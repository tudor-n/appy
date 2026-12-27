"""Which desk project a name means, on the laptop, before anything is sent to the Mac.

The model rarely copies a slug exactly ("mark-2-ninurta" for "mark-2---ninurta"), and the desk
made a new project out of every miss (live 26 Dec: two projects, then the wrong one deleted).
"""
from __future__ import annotations

import difflib
import re

_ROMAN = {"ii": "2", "iii": "3", "iv": "4"}
_FILLER = {"the", "my", "project"}
# As appy_memory/desk.py's _GENERIC_SUFFIX: "dummy arm" is Dummy, "fifi v2" isn't Fifi
_GENERIC = {"arm", "robot", "bot", "app", "tech"}
CLOSE = 0.88  # a misspelling of the whole name


def words(name) -> tuple[str, ...]:
    """"Mark II - Ninurta" and "mark-2---ninurta" are both ("mark", "2", "ninurta")."""
    found = re.findall(r"[^\W_]+", str(name or "").lower().replace("\u2019", "'").replace("'s", ""))
    kept = tuple(_ROMAN.get(w, w) for w in found if w not in _FILLER)
    return kept or tuple(found)


def _digits(ws) -> list[str]:
    return re.findall(r"\d+", " ".join(ws))


def resolve(name, projects: list[dict]) -> tuple[str | None, list[dict]]:
    """(slug, []) for the project `name` means, else (None, the ones it may mean)."""
    raw = str(name or "").strip().lower()
    known = [p for p in projects if p.get("slug")]
    for p in known:
        if raw == str(p["slug"]).lower():
            return p["slug"], []
    said = words(raw)
    if not said:
        return None, []
    named = [(p, words(p["slug"]), words(p.get("title") or p["slug"])) for p in known]

    def only(found: list[dict]) -> tuple[str | None, list[dict]] | None:
        return None if not found else (found[0]["slug"], []) if len(found) == 1 else (None, found)

    if hit := only([p for p, s, t in named if said in (s, t)]):
        return hit
    if hit := only([p for p, s, t in named for n in {s, t}
                    if len(said) > len(n) and said[:len(n)] == n and set(said[len(n):]) <= _GENERIC]):
        return hit
    if any(not w.isdigit() for w in said):  # "ninurta", "mark 2": part of one name only
        if hit := only([p for p, s, t in named if set(said) <= set(s) | set(t)]):
            return hit
    close = [p for p, s, t in named if _digits(said) in (_digits(s), _digits(t)) and max(
        difflib.SequenceMatcher(None, "".join(said), "".join(n)).ratio() for n in (s, t)) >= CLOSE]
    if hit := only(close):
        return hit
    # Renamed since ("mark 2 concept"): most of the words are one project's. A version ("fifi v2")
    # is a project of its own, so it takes two words in common
    return None, [p for p, s, t in named if len(set(said) & (set(s) | set(t))) >= 2]
