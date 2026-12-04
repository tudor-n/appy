"""Walk around and watch what Appy thinks: which cameras see whom, and the place. Never speaks.

    .venv/bin/python dev/watch_presence.py       (Ctrl+C to stop; quit Appy first)

Uses the doorway and face from `appy --setup-presence`, and the same models and cameras as
Appy. A hello or bye that Appy would say shows as a line of its own.
"""
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from presence import config  # noqa: E402
from presence.cameras import BenchCamera, LaptopCamera, find_cameras  # noqa: E402
from presence.hub import Hub  # noqa: E402
from presence.models import FILES, MODELS_DIR, FaceId, PersonDetector  # noqa: E402
from presence.places import Places  # noqa: E402
from presence.setup import appy_running  # noqa: E402
from presence.remarks import LIVELY, Remarks  # noqa: E402
from presence.turns import bye_turn, hello_turn  # noqa: E402
from presence.watcher import Watcher  # noqa: E402


def main() -> int:
    if appy_running():
        print("Quit Appy first (it uses the camera).")
        return 1
    if not config.ready() or not all((MODELS_DIR / f).exists() for f in FILES.values()):
        print("Run `appy --setup-presence` first.")
        return 1
    cams = find_cameras()
    if "laptop" not in cams:
        print("No laptop camera found.")
        return 1

    def due(kind, place, minutes):
        what = f"a remark at {place}" if kind == "remark" else f"a break nudge ({minutes} min in)"
        print(f"\n>>> Appy would say {what} (lively timings)")
        remarks.result(True)

    remarks = Remarks(due, lambda: "banter", LIVELY, log=lambda line: None)

    def arrive(away, first, place):
        remarks.arrived()
        said = hello_turn(away, first, place, "banter", datetime.now().hour)
        away_txt = "start" if away is None else f"{away / 60:.1f} min out"
        print(f"\n>>> ARRIVED at {place} ({away_txt}, first today: {first}): "
              f"{'Appy would say hello' if said else 'no hello'}")

    def leave():
        print(f"\n>>> LEFT the room: {'Appy would say bye' if bye_turn('banter') else 'no bye'}")

    places = Places(config.load_door(), on_arrive=arrive, on_leave=leave,
                    # a fresh file: every run counts as the first of the day
                    state_file=Path(tempfile.mkdtemp()) / "presence_state.json")
    frames = {"laptop": LaptopCamera(cams["laptop"])}
    if "bench" in cams:
        frames["bench"] = BenchCamera(cams["bench"])
    detector = PersonDetector(MODELS_DIR / FILES["yolo"])
    faces = FaceId(MODELS_DIR / FILES["yunet"], MODELS_DIR / FILES["sface"], config.load_face())
    hub = Hub(places)
    hub.remarks = remarks
    watcher = Watcher(frames, detector, faces, places, hub, door=config.load_door(),
                      furniture=config.furniture())
    hub.watcher = watcher
    watcher.start()
    print(f"Watching {' + '.join(frames)} on the {'GPU' if detector.on_gpu else 'CPU'}. Ctrl+C stops.")
    try:
        while True:
            time.sleep(1.0)
            bench = frames.get("bench")
            extra = f" | bench via {bench.mode}" if bench else ""
            blind = "" if frames["laptop"].ok() else " | LAPTOP CAMERA BLIND"
            blind += " | last seen in the doorway" if places._last_in_door else ""
            print(f"{datetime.now():%H:%M:%S} {watcher.summary()} | place: "
                  f"{places.place_line() or 'unknown'}{extra}{blind}", flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        hub.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
