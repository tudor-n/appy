"""Frames of the whiteboard from Dummy's workbench camera.

While Dummy's server runs it has the camera: `GET /frame.jpg?raw=1&full=1` gives its plain
frame at native size (1920x1080, JPEG q92; 503 without a frame). An older server ignores
`full=1` and sends its 640-wide preview: too small to read a board, so the job says Dummy needs
updating instead of fighting it for the camera. Only when Dummy's server doesn't answer at all
does Appy open the camera himself, borrowing it from presence (BenchCamera.lend) when presence
holds it.
"""
from __future__ import annotations

import time
from typing import Callable

import numpy as np

DUMMY = "http://127.0.0.1:8080"
DUMMY_FULL = DUMMY + "/frame.jpg?raw=1&full=1"
DUMMY_PREVIEW = DUMMY + "/frame.jpg?raw=1"
MIN_WIDTH = 1280      # narrower than this is a preview, not a still
FRAMES = 3            # taken over SPAN_S; the sharpest is kept (autofocus settles)
SPAN_S = 1.0
WARMUP_FRAMES = 40    # dropped after opening the camera ourselves: exposure and focus settle
FETCH_TIMEOUT_S = 3.0

PREVIEW_ONLY = ("Dummy's camera only gives me a small preview; Dummy's server needs updating "
                "for whiteboard stills.")
NO_FRAMES = "Dummy's camera isn't sending frames right now."
NO_CAMERA = "I can't find the workbench camera."
BUSY = "The workbench camera is busy; try again in a moment."


class CaptureError(Exception):
    """No usable frame; the message is a line for Tudor."""


def fetch(url: str, timeout: float = FETCH_TIMEOUT_S) -> tuple[int, bytes] | None:
    """(status, body), or None when nothing answers."""
    import httpx
    try:
        r = httpx.get(url, timeout=timeout)
        return r.status_code, r.content
    except httpx.HTTPError:
        return None


def _decode(data: bytes) -> np.ndarray | None:
    import cv2
    if not data:
        return None
    return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)


def _open_full(device: str, size: tuple[int, int]):
    import cv2
    cap = cv2.VideoCapture(device, cv2.CAP_V4L2)
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))  # 1080p needs MJPG over USB 2
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, size[0])
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, size[1])
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    return cap


def grab_device(device: str, n: int = FRAMES, span: float = SPAN_S,
                warmup: int = WARMUP_FRAMES, size: tuple[int, int] = (1920, 1080),
                min_width: int = MIN_WIDTH, open_capture: Callable = _open_full,
                sleep: Callable[[float], None] = time.sleep) -> list[np.ndarray]:
    """`n` frames over `span` seconds from the camera itself, after `warmup` dropped frames.
    Raises CaptureError."""
    cap = open_capture(device, size)
    try:
        if not cap.isOpened():
            raise CaptureError(BUSY)
        for _ in range(warmup):
            cap.read()
        got = []
        for i in range(n):
            ok, frame = cap.read()
            if ok and frame is not None:
                got.append(frame)
            if i < n - 1:
                sleep(span / (n - 1))
        if not got:
            raise CaptureError("The workbench camera gave me no picture.")
        h, w = got[0].shape[:2]
        if w < min_width:
            raise CaptureError(f"The workbench camera only gave me {w}×{h}, too small for the board.")
        return got
    finally:
        try:
            cap.release()
        except Exception:
            pass


def find_bench() -> str | None:
    from presence.cameras import find_cameras
    return find_cameras().get("bench")


class Camera:
    """`grab()`: full-size frames of the board (raises CaptureError). `preview()`: any current
    frame, for "is the camera still on the board?" (None when there's no way to look)."""

    def __init__(self, fetch: Callable[[str], tuple[int, bytes] | None] = fetch,
                 bench: Callable[[], object] = lambda: None,
                 find_device: Callable[[], str | None] = find_bench,
                 grab_device: Callable[..., list] = grab_device,
                 sleep: Callable[[float], None] = time.sleep, dummy: str = DUMMY):
        self._fetch, self._bench, self._find, self._grab = fetch, bench, find_device, grab_device
        self._sleep = sleep
        dummy = dummy.rstrip("/")
        self.full_url, self.preview_url = dummy + DUMMY_FULL[len(DUMMY):], dummy + DUMMY_PREVIEW[len(DUMMY):]

    def grab(self) -> list[np.ndarray]:
        answer = self._fetch(self.full_url)
        if answer is None:
            return self._own()
        got = []
        for i in range(FRAMES):
            if i:
                self._sleep(SPAN_S / (FRAMES - 1))
                answer = self._fetch(self.full_url)
                if answer is None:
                    break
            status, body = answer
            if status != 200:
                if got:
                    break
                raise CaptureError(NO_FRAMES if status == 503 else
                                   f"Dummy's server didn't give me a frame (HTTP {status}).")
            img = _decode(body)
            if img is None:
                continue
            if img.shape[1] < MIN_WIDTH:
                raise CaptureError(PREVIEW_ONLY)
            got.append(img)
        if not got:
            raise CaptureError("Dummy's camera sent nothing I could read.")
        return got

    def _own(self) -> list[np.ndarray]:
        bench = self._bench()
        if bench is not None:
            with bench.lend() as device:
                if device is None:  # Dummy's server just stopped: presence hasn't noticed yet
                    raise CaptureError(BUSY)
                return self._grab(device)
        device = self._find()
        if not device:
            raise CaptureError(NO_CAMERA)
        return self._grab(device)

    def preview(self) -> np.ndarray | None:
        try:
            answer = self._fetch(self.preview_url)
            if answer is not None:
                status, body = answer
                return _decode(body) if status == 200 else None
            bench = self._bench()
            if bench is not None:
                return bench.read()
            device = self._find()
            if not device:
                return None
            return self._grab(device, n=1, warmup=15, size=(640, 480), min_width=0)[0]
        except Exception as exc:  # the reminder just skips a look
            print(f"[whiteboard] no preview frame: {type(exc).__name__}: {exc}")
            return None
