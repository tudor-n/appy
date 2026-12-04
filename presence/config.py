"""What setup saves: the doorway box (presence.json) and Tudor's face embeddings (face.npy, 128
numbers per sample, no pictures), in ~/.local/share/appy on the laptop."""
from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np

from presence.tracker import Box

DATA = Path.home() / ".local/share/appy"


def load_door(path: Path = DATA / "presence.json") -> Box | None:
    try:
        door = json.loads(path.read_text(encoding="utf-8"))["door"]
        x1, y1, x2, y2 = (float(v) for v in door)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return (x1, y1, x2, y2) if x2 > x1 and y2 > y1 else None


def save_door(box: Box, path: Path = DATA / "presence.json") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"door": [round(v, 4) for v in box]}), encoding="utf-8")
    os.replace(tmp, path)


def load_face(path: Path = DATA / "face.npy") -> np.ndarray | None:
    try:
        faces = np.load(path)
    except (OSError, ValueError):
        return None
    return faces if faces.ndim == 2 and len(faces) else None


def save_face(embeddings: np.ndarray, path: Path = DATA / "face.npy") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".tmp"), "wb") as f:
        np.save(f, np.asarray(embeddings, np.float32))
    os.replace(path.with_suffix(".tmp"), path)


def ready(data: Path = DATA) -> bool:
    """Setup is done: the doorway and the face are both saved."""
    return load_door(data / "presence.json") is not None and load_face(data / "face.npy") is not None
