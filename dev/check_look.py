"""Live check of "look at this": a real screenshot, described by the Mac's Gemma, with timings.
Reads BASE_URL / API_KEY / MODEL from ~/dev/appy-main/.env (or $APPY_ENV); never prints them.

    .venv/bin/python dev/check_look.py [--at screen|screens|window] [--no-watch] [--keep]

The KWin watcher is loaded for the run (to find the active window's monitor) and unloaded after;
--no-watch skips it (then "screen" is the monitor under the mouse). Screenshots go to a temporary
folder and are deleted unless --keep.
"""
import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

import look  # noqa: E402
from activity import Activity  # noqa: E402
from agent import model_client  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--at", default="screen", choices=look.AT)
    ap.add_argument("--no-watch", action="store_true")
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()
    load_dotenv(os.environ.get("APPY_ENV", str(Path.home() / "dev/appy-main/.env")))
    client = model_client(os.getenv("BASE_URL") or "http://127.0.0.1:1234/v1", os.getenv("API_KEY", "x"))
    model = os.getenv("MODEL", "google/gemma-4-26b-a4b")
    tmp = Path(tempfile.mkdtemp(prefix="appy-look-"))
    activity = None
    if not args.no_watch:
        activity = Activity(tmp / "activity")
        if activity.start():
            time.sleep(1.0)  # the script's hello
            print(f"watcher: in front {activity.place()!r} on {activity.active_output()}")
        else:
            print("watcher: couldn't start (Appy running?); the mouse's monitor it is")
            activity = None
    try:
        lk = look.Look(client, model, root=tmp / "looks", activity=activity)
        started = time.monotonic()
        result = json.loads(lk.look(args.at))
        took = time.monotonic() - started
        print(f"took {took:.1f} s (capture + model)")
        print(json.dumps(result, indent=1))
        if "description" in result:
            print(f"{len(result['description'].split())} words")
        kept = sorted((tmp / "looks").glob("*.jpg"))
        print(f"kept: {kept[-1] if kept else 'nothing'}")
    finally:
        if activity:
            activity.stop()
        if not args.keep:
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
