"""The two cameras: the laptop's built-in one (the desk and the doorway) and the workbench
webcam, which Dummy's server also uses.

Cameras are found by name and USB port, not /dev/videoN (the numbers change between boots).
The laptop camera reports its health: failing reads (another app took it) or a dark room make
it blind, and a blind camera means "in the room", never "gone". The workbench camera goes to
Dummy whenever Dummy's server sends fresh frames; then Appy reads them over HTTP instead.
"""
from __future__ import annotations

import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Protocol

import numpy as np

SYSFS = Path("/sys/class/video4linux")
WIDTH, HEIGHT = 640, 480

READ_FAIL_S = 5.0   # reads failing this long: the camera is blind (another app has it)
REOPEN_S = 2.0      # while failing, try to open it again this often
DARK_MEAN = 20      # a frame darker than this (mean grey, 0-255) sees nothing
DARK_S = 10.0       # dark this long: blind
GOOD_S = 2.0        # good frames this long: healthy again
OTHERS_CHECK_S = 1.0  # how often Appy checks whether another program (a video call) wants the camera
# Always holding the camera without streaming: not a reason to let go
CAMERA_SERVICES = {"pipewire", "wireplumber", "pipewire-media-session", "xdg-desktop-portal"}

POLL_S = 0.5        # how often Appy asks Dummy's server for the workbench frame
TAKEBACK_S = 10.0   # Dummy answers but sends no fresh frame this long: Appy takes the camera back
RETRY_DUMMY_S = 60.0  # ...and hands it back this often, in case Dummy's camera was just slow to start
DUMMY_FRAME = "http://127.0.0.1:8080/frame.jpg?raw=1"


def _read(p: Path) -> str:
    try:
        return p.read_text().strip()
    except OSError:
        return ""


def find_cameras(sysfs: Path = SYSFS, env=os.environ) -> dict[str, str]:
    """{"laptop": "/dev/videoN", "bench": "/dev/videoM"}, leaving out any not found.
    The laptop camera by its name ("Integrated Camera"); the workbench one by Dummy's rule:
    the first camera on a removable USB port. Only capture nodes count (index 0; each camera
    also has a metadata-only node). APPY_CAMERA_LAPTOP / APPY_CAMERA_BENCH override."""
    found = []
    for dev in sysfs.glob("video*") if sysfs.is_dir() else ():
        num = dev.name[len("video"):]
        if not num.isdigit() or _read(dev / "index") not in ("", "0"):
            continue
        usb = (dev / "device").resolve().parent
        found.append((int(num), _read(dev / "name"), _read(usb / "removable")))
    found.sort()
    out = {}
    laptop = next((n for n, name, _ in found if "integrated camera" in name.lower()), None)
    if laptop is not None:
        out["laptop"] = f"/dev/video{laptop}"
    bench = next((n for n, _, rem in found if rem == "removable" and n != laptop), None)
    if bench is not None:
        out["bench"] = f"/dev/video{bench}"
    for key, var in (("laptop", "APPY_CAMERA_LAPTOP"), ("bench", "APPY_CAMERA_BENCH")):
        if env.get(var, "").strip():
            out[key] = env[var].strip()
    return out


def others_using(device: str, proc: Path = Path("/proc"), me: int | None = None) -> bool:
    """Whether a program other than Appy (and PipeWire, which always holds it) has the camera
    open: only one program can stream a webcam, so Appy lets a video call have it."""
    me = os.getpid() if me is None else me
    targets = {device, os.path.realpath(device)}
    try:
        pids = [e for e in os.scandir(proc) if e.name.isdigit() and int(e.name) != me]
    except OSError:
        return False
    for pid in pids:
        try:
            fds = os.scandir(f"{pid.path}/fd")
        except OSError:
            continue  # not ours to read, or gone
        with fds:
            if not any(_link(fd.path) in targets for fd in fds):
                continue
        if _read(Path(pid.path) / "comm") not in CAMERA_SERVICES:
            return True
    return False


def _link(path: str) -> str:
    try:
        return os.readlink(path)
    except OSError:
        return ""


def _open_cv(device: str):
    import cv2
    cap = cv2.VideoCapture(device, cv2.CAP_V4L2)
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, WIDTH)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, HEIGHT)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)  # the newest frame, not one from a second ago
    return cap


class Frames(Protocol):
    def read(self) -> np.ndarray | None: ...
    def ok(self) -> bool: ...
    def close(self) -> None: ...


class LaptopCamera:
    def __init__(self, device: str, open_capture: Callable = _open_cv,
                 clock: Callable[[], float] = time.monotonic,
                 others: Callable[[str], bool] = others_using):
        self._device, self._open, self._clock, self._others = device, open_capture, clock, others
        self._busy = False
        self._checked_at: float | None = None
        self._cap = None
        self._opened_at = 0.0
        self._healthy = True
        self._fail_since: float | None = None
        self._dark_since: float | None = None
        self._good_since: float | None = None

    def read(self) -> np.ndarray | None:
        now = self._clock()
        if self._checked_at is None or now - self._checked_at >= OTHERS_CHECK_S:
            self._checked_at = now
            try:
                self._busy = self._others(self._device)
            except Exception:
                self._busy = False
        if self._busy:  # a video call has it: let go, and count as blind until it's done
            self._release()
            self._healthy, self._good_since, self._fail_since = False, None, None
            return None
        if self._cap is None:
            self._cap, self._opened_at = self._open(self._device), now
        try:
            ok, frame = self._cap.read()
        except Exception:
            ok, frame = False, None
        if not ok or frame is None:
            self._fail_since = self._fail_since if self._fail_since is not None else now
            self._good_since = None
            if now - self._fail_since >= READ_FAIL_S:
                self._healthy = False
            if now - self._opened_at >= REOPEN_S:
                self._release()
            return None
        self._fail_since = None
        if float(frame.mean()) < DARK_MEAN:
            self._dark_since = self._dark_since if self._dark_since is not None else now
            self._good_since = None
            if now - self._dark_since >= DARK_S:
                self._healthy = False
            return frame
        self._dark_since = None
        self._good_since = self._good_since if self._good_since is not None else now
        if not self._healthy and now - self._good_since >= GOOD_S:
            self._healthy = True
        return frame

    def ok(self) -> bool:
        return self._healthy

    def _release(self) -> None:
        if self._cap is not None:
            try:
                self._cap.release()
            except Exception:
                pass
            self._cap = None

    def close(self) -> None:
        self._release()


def fetch_dummy(url: str = DUMMY_FRAME) -> tuple[int, bytes] | None:
    """Dummy's frame: (status, body), or None when its server doesn't answer."""
    import httpx
    try:
        r = httpx.get(url, timeout=0.3)
        return r.status_code, r.content
    except httpx.HTTPError:
        return None


class BenchCamera:
    """mode: "own" (Appy holds the camera), "dummy" (frames from Dummy's server), or
    "dummy-no-frames" (Dummy's server answers without fresh frames, so Appy holds it again
    until that server stops)."""

    def __init__(self, device: str, fetch: Callable[[], tuple[int, bytes] | None] = fetch_dummy,
                 open_capture: Callable = _open_cv, clock: Callable[[], float] = time.monotonic,
                 locate: Callable[[], str | None] = lambda: None):
        """`locate()`: where the camera is now; replugged, its /dev/videoN can be another one."""
        self._device, self._fetch, self._open, self._clock = device, fetch, open_capture, clock
        self._locate = locate
        self._lock = threading.Lock()
        self.mode = "own"
        self._cap = None
        self._jpg: bytes | None = None
        self._fresh_at = 0.0
        self._last_frame_at: float | None = None
        self._took_back_at = 0.0
        self._opened_at = 0.0
        self._lent = False  # the whiteboard has the camera for a full-size still (lend)

    def poll(self) -> None:
        answer = self._fetch()
        now = self._clock()
        with self._lock:
            if self.mode == "own":
                if answer is not None:
                    self._release()
                    self.mode, self._jpg, self._fresh_at = "dummy", None, now
                    self._take(answer, now)
            elif self.mode == "dummy":
                if answer is None:
                    self.mode = "own"
                elif not self._take(answer, now) and now - self._fresh_at >= TAKEBACK_S:
                    self.mode, self._jpg, self._took_back_at = "dummy-no-frames", None, now
                    self._ensure_open()
            elif answer is None:
                self.mode = "own"
            elif now - self._took_back_at >= RETRY_DUMMY_S:  # dummy-no-frames: another go
                self._release()
                self.mode, self._fresh_at = "dummy", now
                self._take(answer, now)
            if self.mode != "dummy":
                self._ensure_open()

    @contextmanager
    def lend(self):
        """The camera for someone else for a moment (the whiteboard's full-size still): yields
        its device with presence's capture closed, or None while Dummy's server has it.
        Presence reads nothing meanwhile (a blind bench camera, harmless) and reopens it at
        its own size afterwards."""
        with self._lock:
            if self.mode == "dummy" or self._lent:
                device = None
            else:
                self._lent = True
                self._release()
                device = self._device
        try:
            yield device
        finally:
            if device is not None:
                with self._lock:
                    self._lent = False

    def _take(self, answer: tuple[int, bytes], now: float) -> bool:
        status, body = answer
        if status == 200 and body and body != self._jpg:
            self._jpg, self._fresh_at = body, now
            return True
        return False

    def read(self) -> np.ndarray | None:
        with self._lock:
            if self.mode == "dummy":
                jpg = self._jpg
                frame = None
                if jpg:
                    import cv2
                    frame = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)
            elif self._lent:
                frame = None
            else:
                self._ensure_open()
                try:
                    ok, frame = self._cap.read()
                except Exception:
                    ok, frame = False, None
                frame = frame if ok else None
                # a capture that doesn't read (opened before a just-plugged device was ready,
                # or the camera was replugged): open it again, as the laptop camera does
                if frame is None and self._clock() - self._opened_at >= REOPEN_S:
                    self._release()
                    self._device = self._locate() or self._device
        if frame is not None:
            self._last_frame_at = self._clock()
        return frame

    def ok(self) -> bool:
        return self._last_frame_at is not None and self._clock() - self._last_frame_at < READ_FAIL_S

    def _ensure_open(self) -> None:
        if self._cap is None and not self._lent:
            self._cap, self._opened_at = self._open(self._device), self._clock()

    def _release(self) -> None:
        if self._cap is not None:
            try:
                self._cap.release()
            except Exception:
                pass
            self._cap = None

    def close(self) -> None:
        with self._lock:
            self._release()


def bench_finder(sysfs: Path = SYSFS, env=os.environ) -> Callable[[], BenchCamera | None] | None:
    """For a start without the workbench camera: a call that returns it (a BenchCamera) once
    it's plugged in, None until then. None itself when presence uses the laptop only
    (APPY_PRESENCE_CAMERAS=laptop)."""
    if env.get("APPY_PRESENCE_CAMERAS", "").strip() == "laptop":
        return None

    def find() -> BenchCamera | None:
        def locate() -> str | None:
            return find_cameras(sysfs, env).get("bench")
        device = locate()
        return BenchCamera(device, locate=locate) if device is not None else None
    return find
