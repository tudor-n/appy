"""What Appy knows and says when he starts (Appy 4.4 PR 1).

See docs/superpowers/specs/2026-12-12-proactivity-design.md, "PR 1". His version is VERSION
("jv4.4.0": "jv" is Jarvis version, on purpose) and goes into the system prompt, so he always
knows it. WHATS_NEW.md has a few lines per version for him to retell, once, at the first start
on a newer version.
"""
from __future__ import annotations

import json
import os
import re
from datetime import date
from pathlib import Path
from typing import Callable, Mapping

ROOT = Path(__file__).resolve().parent
# Today's start count and the last version told ({date, count, announced_version}).
# APPY_STARTS_FILE moves it (test runs)
STATE_FILE = Path.home() / ".local/share/appy/starts.json"
LAUNCHER_LINK = Path.home() / ".local/bin/appy"

_VERSION = re.compile(r"^jv(\d+(?:\.\d+)*)$")
_HEADING = re.compile(r"^##\s+(\S+)\s*$")


# A version that was out for an evening and then got another number: told as the new one, or nothing
# after it would ever be news
RENUMBERED = {"jv4.8.0": "jv4.7.1"}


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


def send_releases(desk, version: str | None, root: Path = ROOT) -> None:
    """The release notes to the Mac (DeskClient.send_releases), so its idle pass knows what was
    built. It answers at once when it has them, so they're sent at every start. For a background
    thread: never raises, and never prints what's in them."""
    try:
        text = (root / "WHATS_NEW.md").read_text(encoding="utf-8")
        if not version:
            return
        sent = desk.send_releases(version, text)
        if sent is None:
            print("[startup] the Mac didn't take the release notes; again at the next start")
        elif sent.get("stored"):
            print(f"[startup] release notes up to {version} sent to the Mac")
        elif sent.get("version") not in (None, version):
            print(f"[startup] the Mac refused the release notes of {version}: it has "
                  f"{sent['version']}'s")
    except FileNotFoundError:
        pass
    except Exception as exc:
        print(f"[startup] release notes not sent: {type(exc).__name__}")


def news_since(announced: str | None, current: str | None,
               sections: dict[str, str]) -> str | None:
    """What's new for Appy to tell: every version after `announced` up to `current`, oldest
    first. Nothing announced yet (the first start ever): the current release's (jv4.4.x for
    jv4.4.3), not the history before it (mock-main QA 12 Dec: with all of 4.4 merged before the
    first start, only jv4.4.3's would have been told)."""
    if not is_newer(current, announced):
        return None
    if announced is None or parse_version(announced) is None:
        release = parse_version(current)[:2]
        versions = sorted((v for v in sections if parse_version(v)
                           and parse_version(v)[:2] == release and not is_newer(v, current)),
                          key=parse_version)
    else:
        versions = sorted((v for v in sections
                           if is_newer(v, announced) and not is_newer(v, current)),
                          key=parse_version)
    parts = [f"{v}:\n{sections[v]}" for v in versions if sections.get(v)]
    return "\n\n".join(parts) or None


class Starts:
    """Today's start count and the version last announced, kept in `path` across runs. A
    missing or broken file is a fresh one: a start never fails over it."""

    def __init__(self, path: Path | None = None, today: Callable[[], date] = date.today):
        if path is None:
            override = os.environ.get("APPY_STARTS_FILE", "").strip()
            path = Path(override).expanduser() if override else STATE_FILE
        self._path, self._today = path, today

    def record(self) -> int:
        """Count this start; today's count so far (1 on a new day)."""
        state = self._load()
        today = self._today().isoformat()
        count = state["count"] + 1 if state["date"] == today else 1
        self._save({**state, "date": today, "count": count})
        return count

    def announced(self) -> str | None:
        return self._load()["announced_version"]

    def mark_announced(self, version: str) -> None:
        """Told: `version` is old news from now on. Never goes back to an older one."""
        state = self._load()
        if not is_newer(state["announced_version"], version):
            self._save({**state, "announced_version": version})

    def _load(self) -> dict:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = None
        raw = raw if isinstance(raw, dict) else {}
        day, count, version = raw.get("date"), raw.get("count"), raw.get("announced_version")
        version = RENUMBERED.get(version, version) if isinstance(version, str) else None
        ok = isinstance(day, str) and isinstance(count, int) and not isinstance(count, bool)
        return {"date": day if ok else None, "count": count if ok else 0,
                "announced_version": version if parse_version(version) else None}

    def _save(self, state: dict) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(state), encoding="utf-8")
            os.replace(tmp, self._path)
        except OSError as exc:
            print(f"[startup] couldn't save {self._path}: {exc}")


def own_starts(root: Path, env: Mapping[str, str], link: Path = LAUNCHER_LINK) -> bool:
    """Whether this run counts as a start: the checkout the launcher (~/.local/bin/appy) runs,
    not a dev copy, so testing a branch doesn't use up the news. APPY_OWN_STARTS=1/0 decides."""
    forced = env.get("APPY_OWN_STARTS", "").strip()
    if forced in ("0", "1"):
        return forced == "1"
    if not link.exists():
        return False
    return os.path.realpath(link) == os.path.realpath(root / "bin" / "appy")


def mention_count(count: int | None, rng) -> bool:
    """Whether the greeting brings up today's start count: never for the first two, then
    about one in three, a bit likelier as it climbs (Tudor: "quite rare")."""
    if count is None or count < 3:
        return False
    return rng.random() < min(1 / 3 + 0.1 * (count - 3), 0.75)


_ORDINALS = ("first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth",
             "ninth", "tenth")


def _ordinal(n: int) -> str:
    if 1 <= n <= len(_ORDINALS):
        return _ORDINALS[n - 1]
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def startup_turn(hour: int, count: int | None, mention: bool, news: str | None,
                 version: str | None) -> str:
    """What Appy is told when he starts: greet Tudor (he just started him), with one real
    thing of his (greeting_seeds), sometimes today's start count (`mention`), and what's new
    since the last version told (`news`), in that order so the two can meet ("third start
    today... ah, that explains it")."""
    from presence.turns import _part_of_day
    import greeting_seeds
    lines = "two or three short lines" if news else "one short line"
    text = (f"[presence] You just started up; Tudor is here, and it's {_part_of_day(hour)}. "
            f"Greet him in {lines}, casual: something specific (what you two were on, or the "
            f"time of day), not a stock line. No question unless something is due soon. Don't "
            f"call him by name.")
    if mention and count:
        # "you may tease him" let Gemma say "Back again?" without the number (live check)
        text += (f" This is the {_ordinal(count)} time he's started you today: tease him about "
                 f"it, and say how many times.")
    if news and news.count("\njv") >= 1:  # several versions' news (the first start of a release)
        # mock-main QA 12 Dec: given all of 4.4's, 6 of 6 told only the newest version's
        text += (f" You were just updated to {version}, several updates at once. Tell him the "
                 f"main things that are new across all of them (two or three, the biggest "
                 f"first), briefly, in your own words, as your own news (not a list):\n{news}")
    elif news:
        text += (f" You were just updated to {version}. Tell him what's new, briefly, in your "
                 f"own words, as your own news (not a list):\n{news}")
    seed = greeting_seeds.hello_note()
    return text + (f"\n\n{seed}" if seed else "")


def version_line(version: str | None) -> str:
    """The system prompt's line with his version ("" without one)."""
    return f"You are Appy, version {version}." if version else ""


def should_mark(said: bool, reply: str, news: str | None) -> bool:
    """Whether the greeting told the news, so its version is old news from now on: it ran
    (not dropped as stale) and Appy replied (an LLM error leaves no reply: run_turn rolls back
    and never raises)."""
    return bool(said and reply.strip() and news)
