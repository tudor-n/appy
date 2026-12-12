"""Try the tablet page without running Appy: a tablet hub with sample items in a throwaway
folder, served like main.py serves it.

    .venv/bin/python dev/check_tablet.py              # http://127.0.0.1:8013/tablet (no pairing on loopback)
    .venv/bin/python dev/check_tablet.py --lan        # 0.0.0.0:8013, for the real tablet (pair it:
                                                      # the code is printed below)
    .venv/bin/python dev/check_tablet.py --shot DIR   # headless-Chrome screenshots of HOME, SHOWN, NOTES

While it runs: type a line + Enter to show it on the tablet as text (Markdown, ```mermaid
works with `cd tablet/mermaid && npm ci`), "r" to post a measurement request, "q" to quit.
Notes typed on the tablet are printed here.
"""
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from tablet.hub import Tablet  # noqa: E402

PORT = 8013
SAMPLE = """# Wrist servo swap

The MG996R on the wrist **stalls** under load; the *DS3218* fits the same horn.

1. Print the new bracket (PETG)
2. Swap the servo, `calibrate.py --joint 4`
3. Check the grip at 30 mm

```mermaid
graph LR
  A[Order DS3218] --> B[Print bracket]
  B --> C[Swap + calibrate]
```
"""


def sample_image() -> bytes:
    img = np.full((1080, 1920, 3), 245, np.uint8)
    for x in range(0, 1920, 120):
        cv2.line(img, (x, 0), (x, 1080), (200, 200, 200), 2)
    cv2.putText(img, "a screenshot, 1920x1080", (120, 540), cv2.FONT_HERSHEY_SIMPLEX, 3, (30, 30, 30), 6)
    return cv2.imencode(".png", img)[1].tobytes()


def shots(out: Path, port: int) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for name, url in (("home", "/tablet"), ("shown", "/tablet#shown"), ("notes", "/tablet#notes")):
        subprocess.run(["google-chrome", "--headless=new", "--disable-gpu", "--hide-scrollbars",
                        "--window-size=1024,600", f"--screenshot={out / (name + '.png')}",
                        "--timeout=4000", f"http://127.0.0.1:{port}{url}"],
                       capture_output=True, timeout=60)
        print("screenshot", out / (name + ".png"))


def main():
    lan = "--lan" in sys.argv
    root = Path(tempfile.mkdtemp(prefix="appy-tablet-check-"))
    t = Tablet(root, on_note=lambda n: print(f"\n[note from the tablet] {n['text']!r}"),
               on_request=lambda r: print(f"\n[request] {r['title']}"))
    t.store.add_image("look", sample_image(), "the laptop screen")
    t.show("text", SAMPLE)
    t.post_request("Arm geometry", ["ArUco ID 3 to arm base", "Gripper open width"], str(ROOT))
    t.add_note("first note from the check script")
    t.set_badge("claude", "1 Claude waiting", attention=True)
    if not t.start("0.0.0.0" if lan else "127.0.0.1", PORT):
        sys.exit(1)
    print(f"data in {root}")
    if "--shot" in sys.argv:
        shots(Path(sys.argv[sys.argv.index("--shot") + 1]), PORT)
        t.stop()
        return
    if lan:
        print(f"pairing code: {t.new_pairing_code()}")
    try:
        while True:
            line = input("> ").strip()
            if line == "q":
                break
            if line == "r":
                t.post_request("Bench check", ["Bed height", "Nozzle gap"], str(ROOT))
            elif line:
                print(t.show("text", line.replace("\\n", "\n")))
    except (EOFError, KeyboardInterrupt):
        pass
    finally:
        t.stop()
        time.sleep(0.1)


if __name__ == "__main__":
    main()
