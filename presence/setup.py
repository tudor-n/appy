"""`appy --setup-presence [--door | --face | --furniture | --face-dark]`: fetch the models, mark
the doorway on the laptop camera's picture, learn Tudor's face, and learn what in the empty
picture only looks like a person (the chair). With no flag, all of those. `--face-dark` (only on
its own) adds samples of his face in the evening light (the LED strip only) to the ones he has."""
from __future__ import annotations

import subprocess
import sys
import time
from typing import Callable, Iterable

import numpy as np

from presence import config
from presence.cameras import LaptopCamera, find_cameras
from presence.models import FaceId, PersonDetector, ensure_models
from presence.scene import furniture_from, past_the_door
from presence.tracker import merge_nested

ENROLL_N = 20       # face samples from the laptop camera
GAP_S = 0.2         # at least this far apart, so they're not 20 copies of one pose
LOOK_S = 8.0        # the most time a camera gets to collect them
MIN_SAMPLES = 5
WALK_AWAY_S = 6.0   # to get out of the laptop camera's view
EMPTY_S = 15.0      # then it watches the empty picture this long
EMPTY_CONF = 0.3    # lower than Appy's bar (0.45): the chair scored 0.17-0.57, live
FLAGS = ("--door", "--face", "--furniture", "--face-dark")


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


def setup_face(models: dict, cams: dict, dark: bool = False) -> bool:
    import cv2
    faces = FaceId(models["yunet"], models["sface"], None)
    if dark:
        input("Set the room the way it is in the evening (lights off, just the LED strip), sit "
              "at the laptop and look at its camera. Press Enter, then turn your head a little "
              "left and right for a few seconds...")
    else:
        input("Sit at the laptop and look at its camera. Press Enter, then turn your head a "
              "little left and right for a few seconds...")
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
    if dark:
        config.add_face(samples)
        print(f"Face in the dark learned ({len(samples)} more samples, next to the daytime ones). "
              f"Only these numbers are kept, no pictures.")
        return True
    config.save_face(samples)
    print(f"Face learned ({len(samples)} samples). Only these numbers are kept, no pictures."
          f" (This replaced any dark samples: run --face-dark again in the evening.)")
    return True


def setup_furniture(models: dict, device: str) -> bool:
    input("Last: step out of the laptop camera's view (the corner or the workbench), so Appy "
          "learns what in the empty picture only looks like a person, like your chair. Press "
          f"Enter, then walk away: it looks for {EMPTY_S:.0f} s and beeps when it's done...")
    detector = PersonDetector(models["yolo"])
    door = config.load_door()
    cam = LaptopCamera(device)
    frames = []
    try:
        start = time.monotonic()
        while time.monotonic() - start < WALK_AWAY_S + EMPTY_S:
            frame = cam.read()
            if frame is None:
                time.sleep(0.05)
                continue
            if time.monotonic() - start >= WALK_AWAY_S:   # the first seconds: him walking off
                frames.append([b for b in merge_nested(detector.detect(frame, EMPTY_CONF))
                               if not past_the_door(b, door)])
    finally:
        cam.close()
    print("\a", end="", flush=True)
    if not frames:
        print("The laptop camera gave no picture. Nothing saved.")
        return False
    spots = furniture_from(frames)
    config.save_furniture(spots)
    print(f"Done: {len(spots)} thing(s) in the empty picture look like a person to the "
          "detector; Appy ignores them." if spots else "Done: nothing in the empty picture "
          "looks like a person.")
    return True


def main(argv: list[str]) -> int:
    unknown = [a for a in argv if a not in FLAGS]
    if unknown:
        print(f"unknown option {unknown[0]} (use {', '.join(FLAGS)}, or nothing for all)")
        return 2
    chosen = set(argv) or set(FLAGS) - {"--face-dark"}  # the evening face is its own step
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
    if "--door" in chosen:
        ok = setup_door(cams["laptop"]) and ok
    if "--face" in chosen:
        ok = setup_face(models, cams) and ok
    if "--face-dark" in chosen:
        if config.load_face() is None:
            print("Learn your face in normal light first (--face), then --face-dark.")
            ok = False
        else:
            ok = setup_face(models, cams, dark=True) and ok
    if "--furniture" in chosen:
        ok = setup_furniture(models, cams["laptop"]) and ok
    print("Presence is set up: start Appy." if config.ready() else
          "Not done yet: run it again for what's missing.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
