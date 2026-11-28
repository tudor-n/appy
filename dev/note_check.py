"""Live check of the music note against the real memory service (the Mac) and the real
library/tags caches. Makes sure the note exists (it stays: it's Appy's), adds one test vibe
line, checks the reader sees it and that heavy picks shift towards it, then forgets the line.

    .venv/bin/python dev/note_check.py
"""
import random
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from memory_client import MemoryClient  # noqa: E402
from taste.library import Library  # noqa: E402
from taste.note import NoteReader, ensure_note  # noqa: E402
from taste.picker import Picker  # noqa: E402
from taste.tags import ArtistTags  # noqa: E402

LINE = "Heavy: Owl Nest and Megadeth"
WATCH = {"Owl Nest", "Megadeth"}
failures = []


def check(label, ok, detail=""):
    print(f"[{'ok' if ok else 'FAIL'}]   {label}{': ' + str(detail) if detail else ''}", flush=True)
    if not ok:
        failures.append(label)
    return ok


def share(note_source, library, tags, trials=200):
    got = Counter()
    picker = Picker(library, tags, note=note_source)  # one index; a fresh rng per trial
    for r in range(trials):
        picker._rng = random.Random(r)
        for t in picker.pick({"heavy"}, 5):
            got[t.artist] += 1
    total = sum(got.values())
    return sum(got[a] for a in WATCH) / total, got.most_common(6)


def main():
    memory = MemoryClient.from_env("live-check")
    if not check("memory reachable", memory is not None and memory.context() is not None):
        return 1
    library = Library()
    library.load()
    tags = ArtistTags(library=library)
    reader = NoteReader(memory, library)

    before, top = share(reader, library, tags)
    print(f"       before: {before:.0%} Owl Nest+Megadeth; top {top}", flush=True)
    ensure_note(memory)
    print("       note now:\n" + memory.read("music"), flush=True)
    added = memory.remember(LINE, slug="music")
    try:
        check("remembered the test line", "error" not in added, added)
        reader.refresh()
        heavy = reader.note.vibe_artists.get("heavy", set())
        check("reader sees both artists for heavy", {a.lower() for a in heavy} >= {a.lower() for a in WATCH},
              heavy)
        after, top = share(reader, library, tags)
        print(f"       after: {after:.0%} Owl Nest+Megadeth; top {top}", flush=True)
        check("heavy picks shift towards the note", after > before * 1.5, f"{before:.0%} -> {after:.0%}")
    finally:
        gone = memory.forget("music", LINE)
        check("test line forgotten", "error" not in gone, gone)
        reader.refresh()
        check("reader drops it", not reader.note.vibe_artists.get("heavy"))
    print("       note left:\n" + memory.read("music"), flush=True)
    print(f"\n{'ALL OK' if not failures else 'FAILED: ' + ', '.join(failures)}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
