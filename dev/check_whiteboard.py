"""Live check of the whiteboard pipeline against the real Mac (test T1 in the vision spec): the
board steps, Gemma's read, the to-dos and the diagrams, with nothing filed on the desk and
nothing sent to the tablet (a dry run). Prints the JSON, the to-dos and the timings, and saves
every step's image and the Markdown.

    .venv/bin/python dev/check_whiteboard.py photo.jpg        # a photo of a real board
    .venv/bin/python dev/check_whiteboard.py --dummy          # Dummy's full frame (or Appy's own
                                                              # camera when Dummy's server is off)
    .venv/bin/python dev/check_whiteboard.py --synthetic      # a drawn test board

Prints where the board is (its size in the camera's pixels) and which way found it: "bright"
(a bright region), "edges" (its frame's outline) or "model" (the model's box, on the whole
frame). --crop-from-model asks the model where the board is even when it's found locally.

Options: --out DIR (default: a new temp dir), --env PATH (default: .env here, else
~/dev/appy-main/.env). Needs `cd tablet/mermaid && npm ci` for the diagrams.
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

import cv2  # noqa: E402
import numpy as np  # noqa: E402
from dotenv import load_dotenv  # noqa: E402


WAYS = {"bright": "the local bright region", "edges": "the local frame outline (edges)",
        "model": "the model's box", "whole frame": "nothing (the whole frame was read)"}
SCRIPT_FONT = "/usr/share/fonts/opentype/urw-base35/Z003-MediumItalic.otf"


def synthetic_board() -> np.ndarray:
    """A board like the spec's probe: script-font text in three marker colours, a to-do box, a
    box-and-arrow diagram, then perspective, a dim room, a glare patch and a little blur."""
    w, h = 1600, 1000
    b = np.full((h, w, 3), 246, np.uint8)
    black, blue, red, green = (30, 30, 30), (170, 70, 20), (40, 40, 200), (40, 130, 40)
    # a calligraphic script (URW's Z003, Zapf Chancery); OpenCV 5 draws its own "script" Hershey
    # font as a plain sans, so that is only the fallback
    face = None
    if Path(SCRIPT_FONT).exists() and hasattr(cv2, "FontFace"):
        face = cv2.FontFace(SCRIPT_FONT)

    def say(text, x, y, colour, scale=1.6, thick=3):
        if face is not None:
            cv2.putText(b, text, (x, y), colour, face, int(scale * 34), 500 + 50 * thick)
        else:
            cv2.putText(b, text, (x, y), cv2.FONT_HERSHEY_SCRIPT_SIMPLEX, scale, colour, thick,
                        cv2.LINE_AA)

    say("Fifi v2 plan", 60, 110, black, 2.6, 5)
    cv2.line(b, (60, 135), (560, 135), black, 3)
    say("- order PLA and PETG", 70, 220, blue)
    cv2.rectangle(b, (70, 262), (104, 296), blue, 3)
    say("solder BNO085 header", 120, 295, blue)
    say("TODO: fix wrist servo jitter", 70, 370, red)
    say("- ask Mia about the 5V rail", 70, 445, blue)
    say("deadline 18 Dec", 70, 540, red, 1.8, 4)
    # the diagram: Camera -> Edge IR -> Pi 5, and Pi 5 -> Servos
    boxes = {"Camera": (900, 160), "Edge IR": (900, 420), "Pi 5": (1250, 420), "Servos": (1250, 680)}
    for label, (x, y) in boxes.items():
        cv2.rectangle(b, (x, y), (x + 260, y + 120), green, 4)
        say(label, x + 30, y + 75, green, 1.4, 3)

    def arrow(p, q):
        cv2.arrowedLine(b, p, q, black, 3, cv2.LINE_AA, tipLength=0.12)
    arrow((1030, 280), (1030, 420))
    arrow((1160, 480), (1250, 480))
    arrow((1380, 540), (1380, 680))
    # onto a wall, in perspective
    W, H = 1920, 1080
    rng = np.random.default_rng(7)
    wall = np.full((H, W, 3), (95, 110, 120), np.uint8)
    wall = np.clip(wall.astype(int) + rng.integers(-12, 12, wall.shape), 0, 255).astype(np.uint8)
    corners = np.float32([[230, 120], [1700, 170], [1660, 990], [270, 930]])
    m = cv2.getPerspectiveTransform(np.float32([[0, 0], [w, 0], [w, h], [0, h]]), corners)
    warped = cv2.warpPerspective(b, m, (W, H))
    mask = cv2.warpPerspective(np.full((h, w), 255, np.uint8), m, (W, H)) > 0
    out = wall.copy()
    out[mask] = warped[mask]
    out = (out.astype(float) * 0.78).astype(np.float32)  # a dim room: the board is grey
    yy, xx = np.mgrid[0:H, 0:W]
    glare = 75 * np.exp(-(((xx - 1250) ** 2) / (2 * 220 ** 2) + ((yy - 330) ** 2) / (2 * 140 ** 2)))
    out = np.clip(out + glare[..., None], 0, 255).astype(np.uint8)
    out = cv2.GaussianBlur(out, (3, 3), 0.8)
    return np.clip(out.astype(int) + rng.integers(-4, 4, out.shape), 0, 255).astype(np.uint8)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("image", nargs="?", help="a photo of a whiteboard")
    src.add_argument("--dummy", action="store_true", help="grab Dummy's full frame")
    src.add_argument("--synthetic", action="store_true", help="draw a test board")
    ap.add_argument("--crop-from-model", action="store_true",
                    help="ask the model where the board is even when it's found locally")
    ap.add_argument("--out", help="where to save the outputs (default: a new temp dir)")
    ap.add_argument("--env", help="the .env with BASE_URL, API_KEY, MODEL")
    args = ap.parse_args()

    env = Path(args.env) if args.env else (ROOT / ".env" if (ROOT / ".env").exists()
                                           else Path.home() / "dev/appy-main/.env")
    load_dotenv(env)
    out = Path(args.out) if args.out else Path(tempfile.mkdtemp(prefix="appy-whiteboard-check-"))
    out.mkdir(parents=True, exist_ok=True)

    from agent import model_client
    from tablet.mermaid import Diagrams, llm_fixer
    from taste.llm import JsonLLM
    from whiteboard import board
    from whiteboard.frames import Camera, CaptureError
    from whiteboard.job import NotABoard, ReadFailed, Whiteboard
    from whiteboard.read import MAX_TOKENS, markdown

    t = time.monotonic()
    if args.synthetic:
        frames = [synthetic_board()]
        cv2.imwrite(str(out / "synthetic.jpg"), frames[0])
    elif args.dummy:
        try:
            frames = Camera(dummy=os.getenv("APPY_DUMMY_URL", "").strip() or "http://127.0.0.1:8080").grab()
        except CaptureError as exc:
            print(f"capture: {exc}")
            return 1
    else:
        img = cv2.imread(args.image)
        if img is None:
            print(f"can't read {args.image}")
            return 2
        frames = [img]
    grab_s = time.monotonic() - t

    client = model_client(base_url=os.getenv("BASE_URL") or "http://127.0.0.1:1234/v1",
                          api_key=os.getenv("API_KEY", "ollama"))
    model = os.getenv("MODEL", "google/gemma-4-26b-a4b")
    llm = JsonLLM(client, model, max_tokens=MAX_TOKENS)
    diagrams = Diagrams(fix=llm_fixer(JsonLLM(client, model, max_tokens=1200)))
    job = Whiteboard(None, llm, diagrams, store_dir=out)  # no desk, no tablet, no queue

    print(f"frames: {len(frames)} x {frames[0].shape[1]}x{frames[0].shape[0]} (grab {grab_s:.2f} s)")
    local = board.find_board(board.sharpest(frames)[0])
    print("found locally: " + (f"{local.how}, {local.size[0]}x{local.size[1]} px"
                               if local else "no"))
    t = time.monotonic()
    try:
        cap = job.process(frames, crop_from_model=args.crop_from_model)
    except NotABoard:
        print("not a board (the cheap check or the model said so)")
        return 1
    except ReadFailed as exc:
        print(f"the read failed: {exc}")
        return 1
    total = time.monotonic() - t

    cv2.imwrite(str(out / "frame.jpg"), cap.frame)
    cv2.imwrite(str(out / "straight.jpg"), cap.straight)
    cv2.imwrite(str(out / "clean.jpg"), cap.clean)
    for i, d in enumerate(cap.diagrams, 1):
        if d["png"]:
            (out / f"diagram-{i}.png").write_bytes(d["png"])
        elif d["crop"] is not None:
            cv2.imwrite(str(out / f"diagram-{i}-crop.jpg"), d["crop"])
    md = markdown(cap.reading, cap.todos, cap.diagrams, __import__("datetime").date.today(),
                  str(out / "frame.jpg"))
    (out / "whiteboard.md").write_text(md, encoding="utf-8")
    (out / "reading.json").write_text(json.dumps(cap.reading, indent=2, ensure_ascii=False))

    f = cap.found
    print(f"sharpness: {[round(s) for s in cap.scores]}")
    print(f"the board: found by {WAYS.get(f.how, f.how)}, {f.size[0]}x{f.size[1]} px in the "
          f"frame, box {f.box}; corners {'found (straightened)' if f.quad is not None else 'not found (cut out)'}")
    print("\nThe model's JSON:")
    print(json.dumps(cap.reading, indent=2, ensure_ascii=False))
    print(f"\nTo-dos (code rules + the model): {cap.todos}")
    for d in cap.diagrams:
        state = "drawn" if d["drawn"] else ("couldn't read" if d.get("unreadable") else
                                           "couldn't draw") + (
            ": crop" if d["crop"] is not None else ": whole photo")
        print(f"Diagram {d['caption']!r}: {state}")
    if cap.unreadable_board:
        print(f"\nMostly unreadable (the board is {f.size[0]} px wide): Appy would show the photo, "
              "file nothing, and say why")
    print("\nTimings: " + ", ".join(f"{k} {v:.2f} s" for k, v in cap.timings.items())
          + f", total {total:.2f} s")
    print(f"\nMarkdown:\n{md}")
    print(f"Outputs in {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
