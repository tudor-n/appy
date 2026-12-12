"""The whiteboard photo's own steps, pure OpenCV: which frame is sharpest, where the board is
and its four corners (`find_board`), flattening it, the standard whiteboard cleanup (divide by
a heavily blurred copy, then stretch), crops of a diagram's area, and whether two frames show
the same view (the "camera still on the board?" check).

Finding the board locally is a first try, not a gate: when neither way finds it the job asks
the model where it is (whiteboard/job.py). Two ways, in order:
- "bright": a large, bright, colourless, solid region (a board filling much of the frame).
- "edges": a closed four-sided outline from the edges, plain and colourless inside. T1 (the real
  board, 12 Dec) hung on a light grey wall as bright as itself, a third of the frame wide: no
  brightness threshold separates it; only its aluminium frame does.
"""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

MIN_BOARD = 0.15       # the board's bright region covers at least this much of the frame
MAX_SATURATION = 70    # a board is white or grey, not coloured (HSV, 0-255)
MIN_BRIGHT = 90        # and not dark (HSV value), whatever the threshold says
# ...and solid: its bright pixels fill most of its convex hull. Dummy's white bench passes the
# rest, but the black mat in its middle leaves it ~0.5 (live frame, 12 Dec); a board is ~1
MIN_SOLID = 0.8
# ...and not blown out: a region mostly at full white is a window or a lamp (T1's window)
BLOWN = 250
MAX_BLOWN = 0.5
# the edges way
EDGE_WIDTH = 960       # looked for at this width (the same outlines, a quarter of the work)
CANNY = (20, 60)       # low thresholds: a silver frame on a light wall is a faint edge
CLOSE = (5, 9)         # gaps closed in the outline (a lanyard, a magnet, a pen tray on the frame)
MIN_FRAMED = 0.02      # a framed board covers at least this much of the frame (T1: ~9%)
MAX_FRAMED = 0.9
MIN_FILL = 0.85        # the outline fills its hull, and the four corners fill the outline
MAX_ASPECT = 3.0       # its long side over its short side
MIN_PLAIN = 0.6        # this much of its inside is within PLAIN_TONE of its usual tone
PLAIN_TONE = 30
# the model's box (when neither way finds the board): padded, as its boxes are rough, then the
# edges way looks for the frame inside, to straighten it
BOX_PAD = 0.08         # of each side, added around the box
MIN_IN_BOX = 0.3       # an outline in the box is the board only when it covers this much of it
CROP_PAD = 3.0         # percent of the side added around a diagram's area


@dataclass
class Found:
    """Where the board is in an image: `quad` its corners (4x2 float32, clockwise from top-left;
    None when only its box is known), `box` (left, top, right, bottom) in pixels, `how` the
    way that found it: "bright", "edges", "model" (the model's box) or "whole frame"."""
    quad: np.ndarray | None
    box: tuple[int, int, int, int]
    how: str

    @property
    def size(self) -> tuple[int, int]:
        """Its width and height in the camera's pixels: the longer of each pair of sides."""
        if self.quad is None:
            return self.box[2] - self.box[0], self.box[3] - self.box[1]
        tl, tr, br, bl = self.quad
        return (int(round(max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl)))),
                int(round(max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr)))))


def _box_of(quad: np.ndarray) -> tuple[int, int, int, int]:
    x0, y0 = np.floor(quad.min(axis=0)).astype(int)
    x1, y1 = np.ceil(quad.max(axis=0)).astype(int)
    return int(x0), int(y0), int(x1), int(y1)


def _grey(img: np.ndarray) -> np.ndarray:
    return img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)


def sharpness(img: np.ndarray) -> float:
    """The Laplacian's variance: higher is sharper (autofocus settled)."""
    grey = _grey(img)
    if grey.shape[1] > 1280:  # the same ranking, a quarter of the work
        grey = cv2.resize(grey, (1280, round(grey.shape[0] * 1280 / grey.shape[1])),
                          interpolation=cv2.INTER_AREA)
    return float(cv2.Laplacian(grey, cv2.CV_64F).var())


def sharpest(frames: list) -> tuple[np.ndarray, list[float]]:
    scores = [sharpness(f) for f in frames]
    return frames[int(np.argmax(scores))], scores


def _mask(img: np.ndarray) -> np.ndarray:
    """Bright, low-colour pixels, closed so the writing doesn't punch holes in the board."""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    value = cv2.GaussianBlur(hsv[..., 2], (5, 5), 0)
    otsu, _ = cv2.threshold(value, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    bright = (value >= max(otsu, MIN_BRIGHT)) & (hsv[..., 1] <= MAX_SATURATION)
    mask = bright.astype(np.uint8) * 255
    k = max(5, round(max(img.shape[:2]) / 64)) | 1
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (k, k))
    return cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)


def _largest(img: np.ndarray):
    mask = _mask(img)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    biggest = max(contours, key=cv2.contourArea)
    h, w = img.shape[:2]
    if cv2.contourArea(biggest) < MIN_BOARD * h * w:
        return None
    hull = np.zeros((h, w), np.uint8)
    cv2.drawContours(hull, [cv2.convexHull(biggest)], -1, 255, -1)
    inside = hull > 0
    solid = float((mask[inside] > 0).sum()) / max(1, int(inside.sum()))
    if solid < MIN_SOLID:
        return None
    region = np.zeros((h, w), np.uint8)
    cv2.drawContours(region, [biggest], -1, 255, -1)
    blown = float((_grey(img)[region > 0] >= BLOWN).mean())
    return biggest if blown <= MAX_BLOWN else None


def looks_like_board(img: np.ndarray) -> bool:
    """Either way finds a board (dev/check_whiteboard.py prints it)."""
    return find_board(img) is not None


def _order(pts: np.ndarray) -> np.ndarray:
    """Top-left, top-right, bottom-right, bottom-left."""
    pts = pts.reshape(4, 2).astype(np.float32)
    s, d = pts.sum(axis=1), np.diff(pts, axis=1).ravel()
    return np.float32([pts[np.argmin(s)], pts[np.argmin(d)], pts[np.argmax(s)], pts[np.argmax(d)]])


def board_region(img: np.ndarray) -> np.ndarray | None:
    """The board's four corners (4x2 float32, clockwise from top-left), or None."""
    found = find_board(img)
    return None if found is None else found.quad


def _bright_quad(img: np.ndarray) -> np.ndarray | None:
    """The bright way's corners, or None when there's no clean quadrilateral."""
    contour = _largest(img)
    if contour is None:
        return None
    hull = cv2.convexHull(contour)
    peri = cv2.arcLength(hull, True)
    for eps in (0.02, 0.03, 0.045):
        approx = cv2.approxPolyDP(hull, eps * peri, True)
        if len(approx) == 4 and cv2.isContourConvex(approx):
            return _order(approx)
    rect = cv2.minAreaRect(contour)
    if cv2.contourArea(contour) >= 0.8 * rect[1][0] * rect[1][1]:
        return _order(cv2.boxPoints(rect))
    return None


def _quad4(hull: np.ndarray) -> np.ndarray | None:
    peri = cv2.arcLength(hull, True)
    for eps in (0.02, 0.03, 0.045, 0.06):
        approx = cv2.approxPolyDP(hull, eps * peri, True)
        if len(approx) == 4 and cv2.isContourConvex(approx):
            return _order(approx)
    return None


def _plain_inside(hsv: np.ndarray, quad: np.ndarray) -> bool:
    """Inside the frame (its outer tenth left out): colourless, not dark, mostly one tone."""
    centre = quad.mean(axis=0)
    inner = (centre + 0.8 * (quad - centre)).astype(np.int32)
    mask = np.zeros(hsv.shape[:2], np.uint8)
    cv2.fillConvexPoly(mask, inner, 255)
    inside = hsv[mask > 0]
    if len(inside) == 0:
        return False
    value = inside[:, 2].astype(int)
    tone = float(np.median(value))
    return (float(np.median(inside[:, 1])) <= MAX_SATURATION and tone >= MIN_BRIGHT
            and float((np.abs(value - tone) <= PLAIN_TONE).mean()) >= MIN_PLAIN)


def _edge_quad(img: np.ndarray) -> np.ndarray | None:
    """The largest closed four-sided outline that looks like a board inside, in `img`'s
    pixels, or None."""
    h, w = img.shape[:2]
    scale = min(1.0, EDGE_WIDTH / w)
    small = img if scale == 1.0 else cv2.resize(img, (round(w * scale), round(h * scale)),
                                                interpolation=cv2.INTER_AREA)
    area = small.shape[0] * small.shape[1]
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    edges = cv2.Canny(cv2.GaussianBlur(_grey(small), (3, 3), 0), *CANNY)
    best, best_area = None, 0.0
    for k in CLOSE:
        closed = cv2.morphologyEx(edges, cv2.MORPH_CLOSE,
                                  cv2.getStructuringElement(cv2.MORPH_RECT, (k, k)))
        contours, _ = cv2.findContours(closed, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            hull = cv2.convexHull(contour)
            hull_area = cv2.contourArea(hull)
            if not (MIN_FRAMED * area <= hull_area <= MAX_FRAMED * area) or hull_area <= best_area:
                continue
            if cv2.contourArea(contour) < MIN_FILL * hull_area:
                continue
            quad = _quad4(hull)
            if quad is None or cv2.contourArea(quad) < MIN_FILL * hull_area:
                continue
            tl, tr, br, bl = quad
            sides = [np.linalg.norm(a - b) for a, b in ((tr, tl), (br, tr), (bl, br), (tl, bl))]
            if max(sides) > MAX_ASPECT * max(1.0, min(sides)):
                continue
            if _plain_inside(hsv, quad):
                best, best_area = quad, hull_area
    return None if best is None else (best / scale).astype(np.float32)


WAYS = ("bright", "edges")


def find_board(img: np.ndarray, ways=WAYS) -> Found | None:
    """Where the board is, by the first of `ways` that finds it, or None."""
    for way in ways:
        quad = _bright_quad(img) if way == "bright" else _edge_quad(img)
        if quad is not None:
            return Found(quad, _box_of(quad), way)
    return None


def in_box(img: np.ndarray, box) -> Found:
    """The board in the model's `box` ([left, top, right, bottom] in percent): its corners when
    its frame shows inside the padded box, else just the padded box."""
    h, w = img.shape[:2]
    left, top, right, bottom = (float(v) / 100 for v in box)
    pad_x, pad_y = (right - left) * BOX_PAD, (bottom - top) * BOX_PAD
    x0, y0 = max(0, round((left - pad_x) * w)), max(0, round((top - pad_y) * h))
    x1, y1 = min(w, round((right + pad_x) * w)), min(h, round((bottom + pad_y) * h))
    quad = _edge_quad(img[y0:y1, x0:x1]) if x1 - x0 >= 50 and y1 - y0 >= 50 else None
    if quad is not None and cv2.contourArea(quad) >= MIN_IN_BOX * (right - left) * w * (bottom - top) * h:
        quad = quad + np.float32([x0, y0])
        return Found(quad, _box_of(quad), "model")
    return Found(None, (x0, y0, x1, y1), "model")


def board_image(img: np.ndarray, found: Found) -> np.ndarray:
    """The board alone: straightened when its corners are known, else cut out by its box."""
    if found.quad is not None:
        return straighten(img, found.quad)
    x0, y0, x1, y1 = found.box
    return img[y0:y1, x0:x1].copy()


def straighten(img: np.ndarray, quad: np.ndarray | None) -> np.ndarray:
    """The board flattened to a rectangle (its sides' lengths), or `img` itself without a quad."""
    if quad is None:
        return img
    tl, tr, br, bl = quad
    w = int(round(max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl))))
    h = int(round(max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr))))
    if w < 50 or h < 50:
        return img
    dst = np.float32([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]])
    return cv2.warpPerspective(img, cv2.getPerspectiveTransform(quad, dst), (w, h),
                               flags=cv2.INTER_CUBIC)


def clean(img: np.ndarray) -> np.ndarray:
    """The standard whiteboard cleanup: divide by the background (a heavy blur of the image
    with the strokes dilated away), so glare and shadows go and the board turns white; then
    stretch each channel so the ink is dark again. Marker colours survive."""
    h, w = img.shape[:2]
    k = max(7, round(max(h, w) / 70)) | 1
    background = cv2.dilate(img, cv2.getStructuringElement(cv2.MORPH_RECT, (k, k)))
    background = cv2.GaussianBlur(background, (0, 0), max(h, w) / 40)
    out = img.astype(np.float32) / np.maximum(background.astype(np.float32), 1.0) * 255.0
    out = np.clip(out, 0, 255)
    for c in range(out.shape[2]):
        low = float(np.percentile(out[..., c], 1))
        if low < 250:
            out[..., c] = (out[..., c] - low) * (255.0 / (255.0 - low))
    return np.clip(out, 0, 255).astype(np.uint8)


def crop(img: np.ndarray, box) -> np.ndarray | None:
    """The area `box` = [left, top, right, bottom] in percent names, padded CROP_PAD percent
    on each side; None for anything that isn't a real area."""
    try:
        left, top, right, bottom = (float(v) for v in box)
    except (TypeError, ValueError):
        return None
    left, top = max(0.0, left - CROP_PAD), max(0.0, top - CROP_PAD)
    right, bottom = min(100.0, right + CROP_PAD), min(100.0, bottom + CROP_PAD)
    if right - left < 2 * CROP_PAD + 1 or bottom - top < 2 * CROP_PAD + 1:
        return None
    h, w = img.shape[:2]
    part = img[round(top * h / 100):round(bottom * h / 100), round(left * w / 100):round(right * w / 100)]
    return part.copy() if part.size else None


def same_view(a: np.ndarray, b: np.ndarray) -> float:
    """How alike two frames look (-1..1): small grey thumbnails, normalised correlation."""
    def thumb(img):
        t = cv2.resize(_grey(img), (64, 36), interpolation=cv2.INTER_AREA).astype(np.float32)
        t = cv2.GaussianBlur(t, (3, 3), 0)
        t -= t.mean()
        return t / (np.linalg.norm(t) or 1.0)
    return float((thumb(a) * thumb(b)).sum())


def to_jpeg(img: np.ndarray, quality: int = 90) -> bytes:
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise ValueError("couldn't encode the image")
    return buf.tobytes()
