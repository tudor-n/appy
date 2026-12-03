"""One-off: move exact project specs out of long-term memory notes into the desk's spec.md.

    .venv/bin/python dev/migrate_specs.py --draft   # writes drafts to ~/.cache/appy/migrate/
    # read and edit the drafts, then:
    .venv/bin/python dev/migrate_specs.py --apply    # writes the drafts to the desk and memory

--draft only reads. --apply writes to the real memory service, from the (edited) drafts.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from desk_client import DeskClient  # noqa: E402
from memory_client import MemoryClient  # noqa: E402

SESSION = "migrate-2026-12"
NOTES = {"dummy-tech": "dummy", "appy-tech": "appy", "fifi": "fifi", "workbench-prints": "workbench"}
OUT = Path.home() / ".cache" / "appy" / "migrate"
EXACT = re.compile(r"\d|[A-Z]{2,}\d|\bv\d|^[^:]{1,40}:\s*\S")
KEY_VALUE = re.compile(r"^[^:]{1,40}:\s*\S")
VERBS = ("uses", "runs", "has", "have", "needs", "wants")


def split_note(text: str) -> tuple[list[str], list[str]]:
    """(exact facts for the spec, loose facts that stay in memory), as "- " bullets."""
    exact, loose = [], []
    for line in text.splitlines():
        if line.startswith("- "):
            (exact if EXACT.search(line[2:]) else loose).append(line)
    return exact, loose


def spec_line(bullet: str) -> str:
    """The bullet as the desk's `key: value` spec line: the subject is the key and the value
    keeps the verb. A line that already has `key: value` is left alone."""
    text = bullet[2:].strip()
    if KEY_VALUE.match(text):
        return text
    words = text.split()
    for i, w in enumerate(words[1:], 1):
        if w.lower() in VERBS and i + 1 < len(words):
            return f"{' '.join(words[:i])}: {' '.join(words[i:])}"
    return f"{words[0]}: {' '.join(words[1:])}" if len(words) > 1 else text


def check_specs(lines: list[str]) -> list[str]:
    """Problems that would lose or reject spec lines: no `key: value`, or a repeated key
    (same-key lines replace each other in the desk)."""
    problems, seen = [], {}
    for line in lines:
        key, sep, value = line.partition(":")
        key = key.strip().casefold()
        if not (sep and key and value.strip()):
            problems.append(f"not 'key: value': {line}")
        elif key in seen:
            problems.append(f"key '{key}' repeats: {seen[key]} / {line}")
        else:
            seen[key] = line
    return problems


def read_note(memory: MemoryClient, slug: str):
    """(title, text), or None if the note can't be read."""
    data = json.loads(memory.read(slug))
    text = data.get("text")
    if "error" in data or not isinstance(text, str):
        print(f"{slug}: skipped ({data.get('error', 'no text')})")
        return None
    head = text.splitlines()[0] if text else ""
    return (head[2:].strip() if head.startswith("# ") else slug), text


def draft(memory: MemoryClient, force: bool = False) -> None:
    existing = [p for n, pr in NOTES.items()
                for p in (OUT / f"{pr}.spec.md", OUT / f"{n}.memory.md") if p.exists()]
    if existing and not force:
        sys.exit("drafts already exist (they may hold your edits); use --force to overwrite:\n  "
                 + "\n  ".join(map(str, existing)))
    OUT.mkdir(parents=True, exist_ok=True)
    for note, project in NOTES.items():
        got = read_note(memory, note)
        if got is None:
            continue
        title, text = got
        exact, loose = split_note(text)
        # Keep the title and gist lines, drop the bullets, then the loose ones and the pointer
        head = [l for l in text.splitlines() if not l.startswith("- ")]
        pointer = f"- {title}'s specs live in its project notes."
        specs = [spec_line(b) for b in exact]
        keep = loose if pointer in loose + exact else loose + [pointer]
        (OUT / f"{project}.spec.md").write_text("".join(s + "\n" for s in specs), encoding="utf-8")
        (OUT / f"{note}.memory.md").write_text("\n".join(head + keep) + "\n", encoding="utf-8")
        print(f"{note} -> {project}: {len(exact)} spec lines, {len(loose)} stay, "
              f"{len(keep) - len(loose)} pointer")
        for problem in check_specs(specs):
            print(f"  WARNING {project}: {problem}")
    print(f"drafts in {OUT}")


def apply(memory: MemoryClient, desk: DeskClient) -> None:
    done = []
    problems = []  # check every draft before writing anything
    for project in NOTES.values():
        path = OUT / f"{project}.spec.md"
        if path.exists():
            lines = [l.strip() for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
            problems += [f"{project}: {p}" for p in check_specs(lines)]
    if problems:
        sys.exit("nothing written. Fix these in the spec drafts first:\n  " + "\n  ".join(problems))
    for note, project in NOTES.items():
        spec_path, mem_path = OUT / f"{project}.spec.md", OUT / f"{note}.memory.md"
        if not (spec_path.exists() and mem_path.exists()):
            print(f"{note}: no draft, skipped")
            continue
        got = read_note(memory, note)
        if got is None:
            continue
        old_bullets = [l for l in got[1].splitlines() if l.startswith("- ")]
        new_bullets = [l for l in mem_path.read_text(encoding="utf-8").splitlines()
                       if l.startswith("- ")]
        specs = [l.strip() for l in spec_path.read_text(encoding="utf-8").splitlines() if l.strip()]
        actions = ([("desk add", project, s) for s in specs]
                   + [("forget", note, b) for b in old_bullets if b not in new_bullets]
                   + [("remember", note, b) for b in new_bullets if b not in old_bullets])
        for what, where, line in actions:
            if what == "desk add":
                result = desk.add(kind="spec", text=line, project=where)
            elif what == "forget":
                result = memory.forget(where, line[2:])
            else:
                result = memory.remember(line[2:], where)
            print(f"{what} {where}: {line}")
            if "error" in json.loads(result):
                print(f"  STOPPED: {result}")
                print("already done: " + ("; ".join(done) or "nothing"))
                sys.exit(1)
            done.append(f"{what} {where}: {line}")
    print(f"done, {len(done)} actions")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--draft", action="store_true", help="write drafts (read-only)")
    mode.add_argument("--apply", action="store_true", help="write the drafts to desk and memory")
    ap.add_argument("--force", action="store_true", help="with --draft: overwrite existing drafts")
    args = ap.parse_args()
    memory = MemoryClient.from_env(SESSION)
    if memory is None:
        sys.exit("MEMORY_URL is not set (see .env)")
    if args.draft:
        draft(memory, args.force)
    else:
        apply(memory, DeskClient.from_memory(memory))


if __name__ == "__main__":
    main()
