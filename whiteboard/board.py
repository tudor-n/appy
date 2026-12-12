"""The whiteboard photo's own steps, pure OpenCV: which frame is sharpest, whether it shows a
board, the board's four corners, flattening it, the standard whiteboard cleanup (divide by a
heavily blurred copy, then stretch), crops of a diagram's area, and whether two frames show
the same view (the "camera still on the board?" check)."""
from __future__ import annotations

import cv2
import numpy as np

MIN_BOARD = 0.15       # the board's bright region covers at least this much of the frame
MAX_SATURATION = 70    # a board is white or grey, not coloured (HSV, 0-255)
MIN_BRIGHT = 90        # and not dark (HSV value), whatever the threshold says
# ...and solid: its bright pixels fill most of its convex hull. Dummy's white bench passes the
# rest, but the black mat in its middle leaves it ~0.5 (live frame, 12 Dec); a board is ~1
MIN_SOLID = 0.8
CROP_PAD = 3.0         # percent of the side added around a diagram's area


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
    return biggest if solid >= MIN_SOLID else None


def looks_like_board(img: np.ndarray) -> bool:
    """A large bright, colourless region: the cheap check before asking the model."""
    return _largest(img) is not None


def _order(pts: np.ndarray) -> np.ndarray:
    """Top-left, top-right, bottom-right, bottom-left."""
    pts = pts.reshape(4, 2).astype(np.float32)
    s, d = pts.sum(axis=1), np.diff(pts, axis=1).ravel()
    return np.float32([pts[np.argmin(s)], pts[np.argmin(d)], pts[np.argmax(s)], pts[np.argmax(d)]])


def board_region(img: np.ndarray) -> np.ndarray | None:
    """The board's four corners (4x2 float32, clockwise from top-left), or None when there's
    no clean quadrilateral (then the whole frame is used)."""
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
