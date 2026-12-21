"""Fitted copies of an image file: thumbnails for the panel, copies for the smartboard.

Only ever reads the source: the copy goes wherever the caller writes it (Appy's cache), never next
to Tudor's file."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

import cv2
import numpy as np


def _fitted(src: Path, max_side: int) -> np.ndarray:
    try:
        data = Path(src).read_bytes()
    except OSError as exc:
        raise ValueError(f"can't read it: {exc.strerror or exc}") from None
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR) if data else None
    if img is None:
        raise ValueError("not an image OpenCV can read")
    h, w = img.shape[:2]
    side = max(w, h)
    if side > max_side:  # never upscaled
        scale = max_side / side
        img = cv2.resize(img, (max(1, round(w * scale)), max(1, round(h * scale))),
                         interpolation=cv2.INTER_AREA)
    return img


def fitted_jpeg(src: Path, max_side: int, quality: int) -> tuple[bytes, int, int]:
    """`src` as a JPEG at most `max_side` px on its longest side: (bytes, width, height).
    ValueError if it isn't an image."""
    img = _fitted(src, max_side)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, int(quality)])
    if not ok:
        raise ValueError("couldn't encode the image")
    return buf.tobytes(), img.shape[1], img.shape[0]


def fitted_png(src: Path, max_side: int) -> tuple[bytes, int, int]:
    """`src` as a PNG at most `max_side` px on its longest side (CAD line art stays crisp):
    (bytes, width, height). ValueError if it isn't an image."""
    img = _fitted(src, max_side)
    ok, buf = cv2.imencode(".png", img, [cv2.IMWRITE_PNG_COMPRESSION, 6])
    if not ok:
        raise ValueError("couldn't encode the image")
    return buf.tobytes(), img.shape[1], img.shape[0]


def cache_name(path: Path, st: os.stat_result | None = None) -> str:
    """A name for `path`'s fitted copies that changes when the file does (its size or mtime),
    so a rewritten file gets a new thumb and an old one is never shown for it. `st`: its stat,
    when the caller has it already."""
    st = st or Path(path).stat()
    return hashlib.sha1(f"{path}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()[:16]
