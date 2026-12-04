"""The camera loop: each camera's frames go through the person detector, the face check (only
when a track needs one), its own tracker, and into the place machine. One thread per camera,
plus a 0.5 s loop for Dummy's handover and the place machine's timers."""
from __future__ import annotations

import threading
import time
from typing import Callable

from presence.models import attach_faces
from presence.tracker import Tracker

FPS = {"laptop": 5.0, "bench": 2.0}
CPU_FPS = 2.0       # without CUDA, both cameras at this rate
HOUSEKEEPING_S = 0.5
JOIN_S = 1.0        # how long stop() waits for each thread


class Watcher:
    def __init__(self, cameras: dict, detector, faces, places, hub,
                 fps: dict[str, float] | None = None, clock: Callable[[], float] = time.monotonic):
        self._cams, self._detector, self._faces = cameras, detector, faces
        self._places, self._hub, self._clock = places, hub, clock
        self._fps = fps or FPS
        self._trackers = {name: Tracker() for name in cameras}
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._camera_threads: dict[str, threading.Thread] = {}
        self._model_lock = threading.Lock()  # the cameras' threads take turns on the models
        self._warned: set[str] = set()

    def cameras(self) -> list[str]:
        return list(self._cams)

    def fps(self, camera: str) -> float:
        return self._fps.get(camera, 2.0) if self._detector.on_gpu else CPU_FPS

    def step(self, camera: str) -> None:
        """One frame of one camera."""
        frames = self._cams[camera]
        frame = frames.read()
        if camera == "laptop":
            self._hub.camera_ok(frames.ok())
        if frame is None:
            return
        now = self._clock()
        tracker = self._trackers[camera]
        try:
            with self._model_lock:
                boxes = self._detector.detect(frame)
                faces = []
                if boxes and (tracker.needs_faces(now) or len(boxes) > tracker.visible(now)):
                    faces = self._faces.faces(frame)
        except Exception as exc:
            if camera not in self._warned:  # once per camera: a broken model would flood
                self._warned.add(camera)
                print(f"[presence] {camera} frame skipped: {type(exc).__name__}: {exc}")
            return
        tracker.update(attach_faces(boxes, faces), now)
        tudor = tracker.tudor()
        self._places.observe(camera, tudor.box if tudor and tudor.last_seen == now else None)

    def summary(self) -> str:
        """One line per camera for dev/watch_presence.py: who it sees right now."""
        now = self._clock()
        parts = []
        for name, tracker in self._trackers.items():
            ids = tracker.identities(now)
            seen = ", ".join(f"{n} {who}" for who, n in sorted(ids.items())) or "nobody"
            parts.append(f"{name}: {seen}")
        return " | ".join(parts)

    def start(self) -> None:
        for name in self._cams:
            self._camera_threads[name] = self._spawn(self._camera_loop, name)
        self._spawn(self._housekeeping)

    def _spawn(self, target, *args) -> threading.Thread:
        t = threading.Thread(target=target, args=args, name=f"presence-{args[0] if args else 'tick'}",
                             daemon=True)
        t.start()
        self._threads.append(t)
        return t

    def _camera_loop(self, camera: str) -> None:
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                self.step(camera)
            except Exception as exc:
                print(f"[presence] {camera} loop: {type(exc).__name__}: {exc}")
            self._stop.wait(max(0.0, 1.0 / self.fps(camera) - (time.monotonic() - started)))

    def _housekeeping(self) -> None:
        while not self._stop.wait(HOUSEKEEPING_S):
            try:
                bench = self._cams.get("bench")
                if bench is not None and hasattr(bench, "poll"):
                    bench.poll()
                self._places.tick()
            except Exception as exc:
                print(f"[presence] housekeeping: {type(exc).__name__}: {exc}")

    def stop(self) -> None:
        self._stop.set()
        for t in self._threads:
            t.join(timeout=JOIN_S)
        for name, cam in self._cams.items():
            thread = self._camera_threads.get(name)
            if thread is not None and thread.is_alive():
                continue  # still inside a read: releasing it under that thread can crash
            try:
                cam.close()
            except Exception:
                pass
