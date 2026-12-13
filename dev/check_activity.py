"""Live check of the activity watcher: loads the real KWin script, prints what Appy would know
for a while, then unloads it. Read-only: it opens, closes and switches nothing.

    .venv/bin/python dev/check_activity.py [seconds]

Data goes to a temporary folder, not ~/.local/share/appy/activity.
"""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from activity import Activity  # noqa: E402
from apps import AppIndex  # noqa: E402


def main():
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 10
    with tempfile.TemporaryDirectory() as tmp:
        a = Activity(Path(tmp), entries=AppIndex().name_for)
        a.subscribe(lambda kind, data: print(f"  event {kind}: {data}"))
        if not a.start():
            print("couldn't start the watcher (another Appy running?)")
            return 1
        try:
            end = time.time() + seconds
            while time.time() < end:
                time.sleep(2)
                print(f"hint: {a.hint() or '(none)'}  output: {a.active_output()}")
            print("screens:", a.screens())
            for w in a.windows():
                print(f"  {'*' if w['active'] else ' '} {w['app']:<20} {w['cls']:<28} {w['caption'][:40]!r}")
            cur = a.current()
            if cur and cur["claude"]:
                print("looking at its claude (by cwd):", a.is_looking_at(cwd=str(Path.cwd())))
        finally:
            a.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
