"""The two models: a person detector (YOLO11n, ONNX, on the GPU when CUDA works) that finds
bodies even from behind, and a face check (OpenCV's YuNet to find faces, SFace to tell whether
one is Tudor's). The models are downloaded by `appy --setup-presence` into MODELS_DIR, never
committed (the YOLO weights are AGPL: fine for Tudor's own use, not for shipping in the repo).
"""
from __future__ import annotations

import subprocess
import urllib.request
from pathlib import Path
from typing import Callable

import numpy as np

from presence.tracker import Box, Person, iou

MODELS_DIR = Path.home() / ".local/share/appy/models"
FILES = {"yolo": "yolo11n.onnx", "yunet": "face_detection_yunet_2023mar.onnx",
         "sface": "face_recognition_sface_2021dec.onnx"}
ZOO = "https://github.com/opencv/opencv_zoo/raw/main/models"
URLS = {"yunet": f"{ZOO}/face_detection_yunet/{FILES['yunet']}",
        "sface": f"{ZOO}/face_recognition_sface/{FILES['sface']}"}
YOLO_EXPORT = ["uv", "run", "--no-project", "--with", "ultralytics", "--with", "onnx",
               "--with", "onnxslim", "python", "-c",
               "from ultralytics import YOLO; YOLO('yolo11n.pt').export(format='onnx', imgsz=640)"]

INPUT = 640
PERSON_CONF = 0.45
NMS_IOU = 0.5
FACE_SCORE = 0.8
MATCH_COSINE = 0.363  # SFace's own threshold for "the same person" (cosine similarity)
# Darker than this (mean grey of the face, 0-255) and a face that doesn't match is "can't tell",
# not "someone else" (live test 2026-12-04: lit only by the LED strip, one check misread him and
# the bye never came). A first guess: APPY_PRESENCE_DEBUG=1 shows each check's score and light
DARK_LIGHT = 60.0
MIN_FACE_PX = 40      # a face shorter than this can't be judged (his ~20 px face at the door
                      # was read as someone else, walk test 2026-12-04)


def _download(url: str, path: Path) -> None:
    tmp = path.with_suffix(".part")
    urllib.request.urlretrieve(url, tmp)
    tmp.replace(path)


def _run(cmd: list[str], cwd: Path) -> None:
    subprocess.run(cmd, cwd=cwd, check=True)


def ensure_models(models_dir: Path = MODELS_DIR, say: Callable[[str], None] = print,
                  download: Callable[[str, Path], None] = _download,
                  run: Callable[[list[str], Path], None] = _run) -> dict[str, Path]:
    """The three model files, fetched the first time only."""
    models_dir.mkdir(parents=True, exist_ok=True)
    paths = {key: models_dir / name for key, name in FILES.items()}
    for key in ("yunet", "sface"):
        if not paths[key].exists():
            say(f"Downloading {FILES[key]}...")
            download(URLS[key], paths[key])
    if not paths["yolo"].exists():
        say("Exporting the person detector (YOLO11n to ONNX). The first time, this downloads "
            "PyTorch into uv's cache: a few minutes.")
        run(YOLO_EXPORT, models_dir)
        for leftover in ("yolo11n.pt",):
            (models_dir / leftover).unlink(missing_ok=True)
    return paths


def letterbox(frame: np.ndarray, size: int = INPUT) -> tuple[np.ndarray, float, tuple[float, float]]:
    """The frame scaled to fit size x size, padded with grey: (image, scale, (pad_x, pad_y))."""
    import cv2
    h, w = frame.shape[:2]
    scale = min(size / w, size / h)
    nw, nh = round(w * scale), round(h * scale)
    pad_x, pad_y = (size - nw) / 2, (size - nh) / 2
    out = np.full((size, size, 3), 114, np.uint8)
    resized = frame if (nw, nh) == (w, h) else cv2.resize(frame, (nw, nh))
    out[int(pad_y):int(pad_y) + nh, int(pad_x):int(pad_x) + nw] = resized
    return out, scale, (pad_x, pad_y)


def _nms(boxes: list[Box], scores: list[float], threshold: float) -> list[int]:
    order = sorted(range(len(boxes)), key=lambda i: -scores[i])
    keep: list[int] = []
    for i in order:
        if all(iou(boxes[i], boxes[k]) < threshold for k in keep):
            keep.append(i)
    return keep


def decode_yolo(output: np.ndarray, frame_w: int, frame_h: int, scale: float,
                pad: tuple[float, float], conf: float = PERSON_CONF) -> list[Box]:
    """YOLO11's (1, 84, N) output → person boxes (class 0), normalised to the frame."""
    rows = output[0]
    scores = rows[4:].T                      # (N, 80)
    best = scores.argmax(axis=1)
    keep = (best == 0) & (scores[:, 0] >= conf)
    boxes, confs = [], []
    for cx, cy, w, h, s in zip(*rows[:4, keep], scores[keep, 0]):
        x1 = (cx - w / 2 - pad[0]) / scale / frame_w
        y1 = (cy - h / 2 - pad[1]) / scale / frame_h
        x2 = (cx + w / 2 - pad[0]) / scale / frame_w
        y2 = (cy + h / 2 - pad[1]) / scale / frame_h
        boxes.append(tuple(float(min(1.0, max(0.0, v))) for v in (x1, y1, x2, y2)))
        confs.append(float(s))
    return [boxes[i] for i in _nms(boxes, confs, NMS_IOU)]


class PersonDetector:
    def __init__(self, path: Path, providers: list[str] | None = None):
        import onnxruntime as ort
        ort.set_default_logger_severity(4)  # a CUDA that can't load falls back to the CPU quietly
        # (build() prints GPU or CPU once)
        wanted = providers or ["CUDAExecutionProvider", "CPUExecutionProvider"]
        available = ort.get_available_providers()
        self._session = ort.InferenceSession(str(path), providers=[p for p in wanted if p in available])
        self._input = self._session.get_inputs()[0].name
        self.on_gpu = "CUDAExecutionProvider" in self._session.get_providers()

    def detect(self, frame: np.ndarray, conf: float = PERSON_CONF) -> list[Box]:
        img, scale, pad = letterbox(frame)
        blob = img[:, :, ::-1].transpose(2, 0, 1)[None].astype(np.float32) / 255.0
        output = self._session.run(None, {self._input: np.ascontiguousarray(blob)})[0]
        h, w = frame.shape[:2]
        return decode_yolo(output, w, h, scale, pad, conf)


class FaceId:
    def __init__(self, yunet: Path, sface: Path, enrolled: np.ndarray | None):
        import cv2
        self._cv2 = cv2
        try:  # OpenCV 5's DNN warns about every face model it loads
            cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_ERROR)
        except AttributeError:
            pass
        self._detector = cv2.FaceDetectorYN.create(str(yunet), "", (320, 320), FACE_SCORE)
        self._recognizer = cv2.FaceRecognizerSF.create(str(sface), "")
        self._enrolled = None if enrolled is None or not len(enrolled) else _unit(enrolled)
        self.last: list[tuple[float, float]] = []  # (cosine, light) of the last frame's faces

    def _detect(self, frame: np.ndarray) -> np.ndarray:
        h, w = frame.shape[:2]
        self._detector.setInputSize((w, h))
        _, faces = self._detector.detect(frame)
        return np.empty((0, 15), np.float32) if faces is None else faces

    def _feature(self, frame: np.ndarray, face: np.ndarray) -> np.ndarray:
        crop = self._recognizer.alignCrop(frame, face)
        return self._recognizer.feature(crop).reshape(-1)

    def faces(self, frame: np.ndarray) -> list[tuple[Box, bool | None]]:
        """Every face in the frame, and whether it's Tudor's (None: too small to tell)."""
        h, w = frame.shape[:2]
        out, last = [], []
        for face in self._detect(frame):
            x, y, fw, fh = (float(v) for v in face[:4])
            box = (max(0.0, x / w), max(0.0, y / h), min(1.0, (x + fw) / w), min(1.0, (y + fh) / h))
            cosine, light = -1.0, face_light(frame, (x, y, fw, fh))
            if self._enrolled is not None and fh >= MIN_FACE_PX:
                cosine = float((self._enrolled @ _unit(self._feature(frame, face))).max())
                last.append((cosine, light))
            out.append((box, face_verdict(fh, cosine, light)))
        self.last = last
        return out

    def embed(self, frame: np.ndarray) -> np.ndarray | None:
        """The embedding of the only face in the frame (None for none or several): setup."""
        faces = self._detect(frame)
        return self._feature(frame, faces[0]) if len(faces) == 1 else None


def _unit(v: np.ndarray) -> np.ndarray:
    v = np.asarray(v, np.float32)
    return v / np.maximum(np.linalg.norm(v, axis=-1, keepdims=True), 1e-9)


def face_light(frame: np.ndarray, face_px: tuple[float, float, float, float]) -> float:
    """How lit a face is: the mean grey (0-255) of its box (x, y, w, h in pixels)."""
    x, y, w, h = face_px
    crop = frame[max(0, int(y)):max(0, int(y + h)), max(0, int(x)):max(0, int(x + w))]
    return float(crop.mean()) if crop.size else 0.0


def face_verdict(height_px: float, cosine: float, light: float = 255.0) -> bool | None:
    """Tudor's face, someone else's, or None: too small to tell, or too dark to say it isn't
    him (a match still counts in the dark)."""
    if height_px < MIN_FACE_PX:
        return None
    if cosine >= MATCH_COSINE:
        return True
    return None if light < DARK_LIGHT else False


def attach_faces(people: list[Box], faces: list[tuple[Box, bool]]) -> list[Person]:
    """Each face goes to the body holding its centre (the smallest, if several do)."""
    result = [Person(box, None) for box in people]
    for (x1, y1, x2, y2), mine in faces:
        cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
        holders = [i for i, b in enumerate(people) if b[0] <= cx <= b[2] and b[1] <= cy <= b[3]]
        if holders:
            i = min(holders, key=lambda k: (people[k][2] - people[k][0]) * (people[k][3] - people[k][1]))
            result[i].face = mine
    return result
