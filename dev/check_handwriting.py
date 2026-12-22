"""Live check of handwriting.py on Tudor's own writing: a Smartboard page (Send to workstation puts
it in ~/Pictures/Smartboard/), one request a line, read line by line by the Mac's Gemma.
Reads BASE_URL / API_KEY / MODEL from ~/dev/appy-main/.env (or $APPY_ENV); never prints them.

    .venv/bin/python dev/check_handwriting.py PAGE.png EXPECTED.txt [--crops DIR] [--rows Y,Y,...]

EXPECTED.txt: what each line says, top to bottom. The page is cut at its widest empty gaps, into as
many lines as the file has. Lines that reach into each other: --rows gives each line's middle, and
every connected piece of ink goes to the nearest one (letters that touch must be parted by hand
first). --crops keeps the pieces, to see what was sent. Each line
is padded to 2:1 as the board does it, and read with his library's artists along, as Appy does.
"""
import argparse
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402
import numpy as np  # noqa: E402
from dotenv import load_dotenv  # noqa: E402

from agent import model_client  # noqa: E402
from handwriting import Reader, artist_hints  # noqa: E402
from taste.library import Library  # noqa: E402

MAX_W, PAD, INK = 1200, 24, 60  # as the board sends it; a pixel brighter than INK is ink


def by_rows(img, middles: list[int]) -> list:
    """The page once per line, only that line's ink on it."""
    ink = (img.max(axis=2) > INK).astype(np.uint8)
    _, labels, _, centres = cv2.connectedComponentsWithStats(ink, connectivity=8)
    line = np.abs(centres[:, 1:2] - np.array(middles)).argmin(axis=1)
    line[0] = -1  # the background
    return [np.where((line[labels] == i)[..., None], img, 0).astype(np.uint8) for i in range(len(middles))]


def split(img, n: int) -> list:
    """The page's n lines of ink, top to bottom, cut at its n - 1 widest empty gaps."""
    ink = img.max(axis=2) > INK
    rows = np.flatnonzero(ink.any(axis=1))
    if not len(rows):
        raise SystemExit("no ink on the page")
    gaps = np.diff(rows)
    cuts = sorted(np.argsort(gaps)[::-1][:n - 1])
    out = []
    for part in np.split(rows, [c + 1 for c in cuts]):
        y0, y1 = part[0], part[-1] + 1
        cols = np.flatnonzero(ink[y0:y1].any(axis=0))
        piece = cv2.copyMakeBorder(img[y0:y1, cols[0]:cols[-1] + 1], PAD, PAD, PAD, PAD, cv2.BORDER_CONSTANT)
        if piece.shape[1] > MAX_W:
            size = (MAX_W, max(1, round(piece.shape[0] * MAX_W / piece.shape[1])))
            piece = cv2.resize(piece, size, interpolation=cv2.INTER_AREA)
        short = piece.shape[1] // 2 - piece.shape[0]
        if short > 0:
            piece = cv2.copyMakeBorder(piece, short // 2, short - short // 2, 0, 0, cv2.BORDER_CONSTANT)
        out.append(cv2.imencode(".png", piece)[1].tobytes())
    return out


def plain(text: str) -> str:
    return " ".join(text.lower().split()).rstrip(".!?… ")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("page"), ap.add_argument("expected")
    ap.add_argument("--crops")
    ap.add_argument("--rows", type=lambda v: [int(y) for y in v.split(",")])
    args = ap.parse_args()
    load_dotenv(os.environ.get("APPY_ENV", str(Path.home() / "dev/appy-main/.env")))
    client = model_client(os.getenv("BASE_URL") or "http://127.0.0.1:1234/v1", os.getenv("API_KEY", "x"))
    model = os.getenv("MODEL", "google/gemma-4-26b-a4b")
    want = [line.strip() for line in Path(args.expected).read_text().splitlines() if line.strip()]
    img = cv2.imread(args.page, cv2.IMREAD_COLOR)
    if img is None or not want:
        raise SystemExit("no page, or nothing expected")
    if args.rows and len(args.rows) != len(want):
        raise SystemExit("--rows needs one number a line")
    pieces = [split(one, 1)[0] for one in by_rows(img, args.rows)] if args.rows else split(img, len(want))
    if args.crops:
        Path(args.crops).mkdir(parents=True, exist_ok=True)
        for i, piece in enumerate(pieces, 1):
            (Path(args.crops) / f"line-{i}.png").write_bytes(piece)

    library = Library()
    library.load()
    reader = Reader(client, model, hints=lambda: artist_hints(library))
    right = 0
    for line, png in zip(want, pieces):  # one at a time, as he writes them
        started = time.monotonic()
        try:
            got = reader.read(png)
        except Exception as exc:
            got = f"({type(exc).__name__}: {exc})"
        ok = plain(got) == plain(line)
        right += ok
        print(f"  {'ok ' if ok else 'BAD'} {time.monotonic() - started:4.1f} s  {line!r} -> {got!r}")
    print(f"{right} of {len(want)} right")


if __name__ == "__main__":
    main()
