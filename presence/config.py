"""What setup saves: the doorway box and the furniture (presence.json) and Tudor's face
embeddings (face.npy, 128 numbers per sample, no pictures), in ~/.local/share/appy on the laptop."""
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


def _update(path: Path, key: str, value) -> None:
    """presence.json holds the doorway and each camera's furniture: change one, keep the rest."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        data = data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        data = {}
    data[key] = value
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


def save_door(box: Box, path: Path = DATA / "presence.json") -> None:
    _update(path, "door", [round(v, 4) for v in box])


LAPTOP_FURNITURE = "furniture"
BENCH_FURNITURE = "bench_furniture"  # the workbench camera's own spots (its chair)


def load_furniture(path: Path = DATA / "presence.json", key: str = LAPTOP_FURNITURE) -> list[Box]:
    """Spots the detector takes for a person in an empty room (presence.scene), per camera."""
    try:
        spots = json.loads(path.read_text(encoding="utf-8")).get(key, [])
        return [tuple(float(v) for v in s) for s in spots if len(s) == 4]
    except (OSError, ValueError, AttributeError, TypeError):
        return []


def save_furniture(boxes: list[Box], path: Path = DATA / "presence.json",
                   key: str = LAPTOP_FURNITURE) -> None:
    _update(path, key, [[round(v, 4) for v in b] for b in boxes])


def furniture(path: Path = DATA / "presence.json", key: str = LAPTOP_FURNITURE):
    """The furniture from setup, saving what Appy learns on top of it."""
    from presence.scene import Furniture
    return Furniture(load_furniture(path, key),
                     save=lambda boxes: save_furniture(boxes, path, key))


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


def add_face(embeddings: np.ndarray, path: Path = DATA / "face.npy") -> None:
    """More samples of his face (`--face-dark`: in the evening light), kept with the others."""
    old = load_face(path)
    new = np.asarray(embeddings, np.float32)
    save_face(new if old is None else np.concatenate([old, new]), path)


def ready(data: Path = DATA) -> bool:
    """Setup is done: the doorway and the face are both saved."""
    return load_door(data / "presence.json") is not None and load_face(data / "face.npy") is not None
