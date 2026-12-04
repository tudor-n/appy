"""Presence (Appy 4.2, PR 2a): where Tudor is in the room, seen through the laptop and the
workbench cameras. See docs/superpowers/specs/2026-12-04-presence-design.md.

The screen lock this used to follow is gone (Tudor, 2026-12-04). Without a camera that can see,
Appy treats him as in the room and says no hello or bye.
"""

import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Callable

from presence import config
from presence.cameras import SYSFS
from presence.hub import Hub
from presence.models import FILES, MODELS_DIR
from presence.remarks import LIVELY, Remarks, Timings
from presence.state import read_state
from presence.turns import break_turn, bye_turn, hello_turn, remark_turn

__all__ = ["Hub", "build", "hello_turn", "bye_turn", "remark_turn", "break_turn",
           "remarks_for"]


def build(queue: Callable[[str, str | None], None], mode: Callable[[], str],
          state: Callable[[str], dict] | None = None,
          env=os.environ, data: Path = config.DATA,
          models_dir: Path = MODELS_DIR, sysfs: Path = SYSFS) -> Hub:
    """The hub Appy asks, with the cameras running when they can. Without them (off, not set
    up, no models, no laptop camera) Tudor is always in the room and nothing is said."""
    def without(reason: str) -> Hub:
        print(f"[presence] cameras off: {reason}")
        return Hub(None)

    if env.get("APPY_PRESENCE", "1").strip() == "0":
        return without("APPY_PRESENCE=0")
    if not config.ready(data):
        return without("no doorway or face learned yet (run: appy --setup-presence)")
    if not all((models_dir / name).exists() for name in FILES.values()):
        return without("the models are missing (run: appy --setup-presence)")
    try:
        return _start(queue, mode, state, env, data, models_dir, sysfs, without)
    except Exception as exc:  # a broken model or camera must never stop Appy from starting
        return without(f"{type(exc).__name__}: {exc}")


def remarks_for(queue: Callable[[str, str | None], None], mode: Callable[[], str],
                state: Callable[[str], dict] | None, env) -> Remarks:
    """The remark rules (PR 2b), wired to say what's due: what's on is read in a background
    thread (state(place) gives the readers, see presence/state.py), then the turn is queued as
    "remark" for main.py, which reports back whether it was said."""
    calm = env.get("APPY_PRESENCE_CALM", "").strip() == "1"
    if calm:
        print("[presence] calm timings (APPY_PRESENCE_CALM)")

    def say(kind: str, place: str, minutes: int, came_from: str | None = None) -> None:
        try:
            hour = datetime.now().hour
            if kind == "break":
                text = break_turn(place, minutes, hour)
            else:
                back = (came_from, minutes) if kind == "back" else None  # back at the desk
                text = remark_turn(place, hour, read_state(state(place) if state else {}), back)
            queue("remark", text)
        except Exception as exc:  # never a crash; it's still due, and comes back later
            print(f"[presence] remark: {type(exc).__name__}: {exc}")
            remarks.result(False)

    remarks = Remarks(lambda *due: threading.Thread(target=say, args=due, daemon=True).start(),
                      mode, Timings() if calm else LIVELY)
    return remarks


def _start(queue, mode, state, env, data, models_dir, sysfs, without) -> Hub:
    from presence.cameras import BenchCamera, LaptopCamera, find_cameras
    cams = find_cameras(sysfs, env)
    if "laptop" not in cams:
        return without("no laptop camera found")
    from presence.models import FaceId, PersonDetector
    from presence.places import Places
    from presence.watcher import Watcher

    door = config.load_door(data / "presence.json")
    remarks = remarks_for(queue, mode, state, env)

    def on_arrive(away, first, place):
        remarks.arrived()  # no remark where he arrives: the hello is the line (Tudor)
        queue("presence", hello_turn(away, first, place, mode(), datetime.now().hour))

    places = Places(
        door,
        on_arrive=on_arrive,
        # the bye is ready-made and said at once (presence/byes.py, main.py "bye")
        on_leave=lambda: queue("bye", bye_turn(mode())),
        state_file=data / "presence_state.json")
    frames = {"laptop": LaptopCamera(cams["laptop"])}
    if "bench" in cams and env.get("APPY_PRESENCE_CAMERAS", "").strip() != "laptop":
        frames["bench"] = BenchCamera(cams["bench"])
    detector = PersonDetector(models_dir / FILES["yolo"])
    faces = FaceId(models_dir / FILES["yunet"], models_dir / FILES["sface"],
                   config.load_face(data / "face.npy"))
    hub = Hub(places)
    hub.remarks = remarks
    hub.watcher = Watcher(frames, detector, faces, places, hub, door=door,
                          furniture=config.furniture(data / "presence.json"),
                          debug=env.get("APPY_PRESENCE_DEBUG", "").strip() == "1")
    hub.watcher.start()
    print(f"[presence] watching {' + '.join(frames)} ({'GPU' if detector.on_gpu else 'CPU'})")
    return hub
