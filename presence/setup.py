"""`appy --setup-presence [--face | --door]`: fetch the models, mark the doorway on the laptop
camera's picture, and learn Tudor's face. With no flag, all three."""
from __future__ import annotations

import subprocess
import sys
import time
from typing import Callable, Iterable

import numpy as np

from presence import config
from presence.cameras import BenchCamera, LaptopCamera, find_cameras
from presence.models import FaceId, ensure_models

ENROLL_N = 20       # face samples from the laptop camera
BENCH_N = 10        # and from the workbench camera, if it's reachable
GAP_S = 0.2         # at least this far apart, so they're not 20 copies of one pose
LOOK_S = 8.0        # the most time a camera gets to collect them
MIN_SAMPLES = 5


def collect(frames: Iterable[np.ndarray], embed: Callable[[np.ndarray], np.ndarray | None],
            clock: Callable[[], float], n: int = ENROLL_N, gap: float = GAP_S) -> np.ndarray:
    """Embeddings from frames that show exactly one face, at least `gap` seconds apart."""
    kept, last = [], None
    for frame in frames:
        now = clock()
        if last is not None and now - last < gap:
            continue
        vec = embed(frame)
        if vec is None:
            continue
        kept.append(np.asarray(vec, np.float32).reshape(-1))
        last = now
        if len(kept) >= n:
            break
    return np.array(kept, np.float32).reshape(len(kept), -1)


def appy_running() -> bool:
    out = subprocess.run(["ss", "-ltn"], capture_output=True, text=True).stdout
    return any(f"127.0.0.1:{port} " in out for port in (8001, 8002))


def _live(cam, seconds: float, title: str, text: str):
    """Frames for `seconds`, each shown in a window with `text` on it."""
    import cv2
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        frame = cam.read()
        if frame is None:
            time.sleep(0.05)
            continue
        shown = frame.copy()
        cv2.putText(shown, text, (12, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 0), 2)
        cv2.imshow(title, shown)
        cv2.waitKey(1)
        yield frame


def setup_door(device: str) -> bool:
    import cv2
    cam = LaptopCamera(device)
    try:
        frame = None
        for _ in range(30):  # the first frames are often dark while the camera adjusts
            got = cam.read()
            frame = got if got is not None else frame
        if frame is None:
            print("The laptop camera gave no picture. Is another app using it?")
            return False
        print("Drag a box over the doorway, then press Enter (Esc cancels).")
        x, y, w, h = cv2.selectROI("Appy: mark the doorway", frame, showCrosshair=False)
        cv2.destroyAllWindows()
    finally:
        cam.close()
    if w == 0 or h == 0:
        print("No box drawn: the doorway is unchanged.")
        return False
    fh, fw = frame.shape[:2]
    config.save_door((x / fw, y / fh, (x + w) / fw, (y + h) / fh))
    print("Doorway saved.")
    return True


def setup_face(models: dict, cams: dict) -> bool:
    import cv2
    faces = FaceId(models["yunet"], models["sface"], None)
    input("Sit at the laptop and look at its camera. Press Enter, then turn your head a little "
          "left and right for a few seconds...")
    cam = LaptopCamera(cams["laptop"])
    try:
        samples = collect(_live(cam, LOOK_S, "Appy: learning your face", "Look at the camera"),
                          faces.embed, time.monotonic, ENROLL_N)
    finally:
        cam.close()
        cv2.destroyAllWindows()
    if len(samples) < MIN_SAMPLES:
        print(f"Only {len(samples)} clear looks at your face (need {MIN_SAMPLES}): more light, "
              f"or alone in the picture? Nothing saved.")
        return False
    if "bench" in cams:
        input("Now stand at the workbench, facing its camera. Press Enter when you're there...")
        bench = BenchCamera(cams["bench"])
        bench.poll()
        try:
            extra = collect(_live(bench, LOOK_S, "Appy: the workbench camera", "Look this way"),
                            faces.embed, time.monotonic, BENCH_N)
        finally:
            bench.close()
            cv2.destroyAllWindows()
        print(f"{len(extra)} looks from the workbench camera.")
        if len(extra):
            samples = np.vstack([samples, extra])
    config.save_face(samples)
    print(f"Face learned ({len(samples)} samples). Only these numbers are kept, no pictures.")
    return True


def main(argv: list[str]) -> int:
    door_only, face_only = "--door" in argv, "--face" in argv
    unknown = [a for a in argv if a not in ("--door", "--face")]
    if unknown:
        print(f"unknown option {unknown[0]} (use --door or --face, or nothing for both)")
        return 2
    if appy_running():
        print("Quit Appy first (it uses the camera).")
        return 1
    models = ensure_models()
    cams = find_cameras()
    if "laptop" not in cams:
        print("No laptop camera found (looked for \"Integrated Camera\"; APPY_CAMERA_LAPTOP "
              "sets one by hand).")
        return 1
    ok = True
    if not face_only:
        ok = setup_door(cams["laptop"]) and ok
    if not door_only:
        ok = setup_face(models, cams) and ok
    print("Presence is set up: start Appy." if config.ready() else
          "Not done yet: run it again for what's missing.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
