"""The camera loop: each camera's frames go through the person detector, the face check (only
when a track needs one), its own tracker, and into the place machine. One thread per camera,
plus a 0.5 s loop for Dummy's handover and the place machine's timers."""
from __future__ import annotations

import threading
import time
from typing import Callable

from presence.models import attach_faces
from presence.scene import Furniture, past_the_door
from presence.tracker import Box, Tracker, inside, merge_nested

FPS = {"laptop": 5.0, "bench": 2.0}
# The bench camera looks down at the table: from above, Tudor working there scored 0.07-0.76
# and the empty bench 0.01 (live, 2026-12-04), so it takes a lower bar and no face check
CONF = {"laptop": 0.45, "bench": 0.20}
CPU_FPS = 2.0       # without CUDA, both cameras at this rate
HOUSEKEEPING_S = 0.5
JOIN_S = 1.0        # how long stop() waits for each thread
BENCH_NOW_S = 1.0   # the bench camera (2 fps) "sees him now": a sighting this recent
# Where he surely isn't in front of the camera, so what it sees is furniture. The bench camera
# has a chair too (live 2026-12-12: the empty one scored 0.39-0.58 against its 0.20 bar, so he
# was "at the workbench" whenever the laptop lost him at the whiteboard corner)
LEARN_IN = {"laptop": ("workbench", "out"), "bench": ("desk", "out")}
# Without a bench camera (unplugged when Appy started), look for it this often, so plugging it
# in later is enough (live 2026-12-20: it never was, and Dummy never heard he was at the bench)
BENCH_LOOK_S = 5.0


class Watcher:
    def __init__(self, cameras: dict, detector, faces, places, hub,
                 fps: dict[str, float] | None = None, clock: Callable[[], float] = time.monotonic,
                 door: Box | None = None, furniture: Furniture | None = None,
                 bench_furniture: Furniture | None = None, debug: bool = False,
                 find_bench: Callable[[], object | None] | None = None):
        self._debug, self._debug_at = debug, 0.0
        # the bench camera's frame source once it's plugged in, or None: asked while there's none
        self._find_bench = find_bench if "bench" not in cameras else None
        self._bench_looked_at: float | None = None
        self._started = False
        self._adding = threading.Lock()  # adding the bench camera vs stop(): one at a time
        self._cams, self._detector, self._faces = cameras, detector, faces
        self._door = door
        self._furniture = {"laptop": furniture, "bench": bench_furniture}
        self._held_back: int | None = None  # the track last held back (printed once)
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

    def camera(self, name: str):
        """One camera's frame source (LaptopCamera, BenchCamera), or None."""
        return self._cams.get(name)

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
        furniture = self._furniture.get(camera)
        learning = furniture is not None and self._places.place() in LEARN_IN.get(camera, ())
        try:
            with self._model_lock:
                found = merge_nested(self._detector.detect(frame, CONF.get(camera, 0.45)))
                if camera == "laptop":
                    found = [b for b in found if not past_the_door(b, self._door)]
                boxes = found
                if furniture is not None:
                    boxes = [b for b in found if not furniture.matches(b)]
                faces = []
                if camera != "bench" and ((learning and found) or (boxes and (
                        tracker.needs_faces(now) or len(boxes) > tracker.visible(now)))):
                    faces = self._faces.faces(frame)
        except Exception as exc:
            if camera not in self._warned:  # once per camera: a broken model would flood
                self._warned.add(camera)
                print(f"[presence] {camera} frame skipped: {type(exc).__name__}: {exc}")
            return
        if learning:  # a box with a face in it is never furniture
            furniture.learn([b for b in boxes
                             if not any(inside(f, b) >= 0.5 for f, _ in faces)], now)
        elif furniture is not None:
            furniture.stop_learning()
        # the bench camera only sees him sitting right at the bench: while it sees someone (no
        # face check there), a newcomer in the laptop's view isn't him. The bench is in that view
        # too, but the laptop can lose him there. Seen just now, not a track lingering LOST_S
        bench = self._trackers.get("bench") if camera == "laptop" else None
        elsewhere = bench is not None and any(now - t.last_seen <= BENCH_NOW_S
                                              for t in bench.visible_tracks(now))
        seen = tracker.update(attach_faces(boxes, faces), now, elsewhere=elsewhere)
        tudor = tracker.tudor()
        box = tudor.box if tudor and tudor.last_seen == now else None
        # Coming in needs his face: a name picked up without it (a lone box right after he was
        # lost) is no arrival. Live 2026-12-04/05, nobody there: the bye, then 1 s later the
        # pushed-out chair took his name and got a hello. Inside the room a pickup still counts
        if box is not None and tudor.picked_up_at is not None \
                and self._places.place() in ("out", "unknown"):
            if self._held_back != tudor.id:
                self._held_back = tudor.id
                print(f"[presence] held back an arrival without his face (box "
                      f"{','.join(f'{v:.2f}' for v in box)})", flush=True)
            box = None
        if camera == "bench" and box is None:  # no faces there: anyone not known as someone else
            box = next((t.box for t in seen if t.identity != "other"), None)
        self._places.observe(camera, box)

    def summary(self) -> str:
        """One line per camera for dev/watch_presence.py: who it sees right now."""
        now = self._clock()
        parts = []
        for name, tracker in list(self._trackers.items()):  # the bench may be added meanwhile
            ids = tracker.identities(now)
            seen = ", ".join(f"{n} {who}" for who, n in sorted(ids.items())) or "nobody"
            parts.append(f"{name}: {seen}")
        return " | ".join(parts)

    def detail(self) -> str:
        """Every visible track with its name and box, per camera (APPY_PRESENCE_DEBUG=1)."""
        now = self._clock()
        parts = []
        for name in ("laptop", "bench"):
            tracker = self._trackers.get(name)
            tracks = tracker.visible_tracks(now) if tracker else []
            parts.append(f"{name}: " + (" ".join(
                f"{t.identity}({','.join(f'{v:.2f}' for v in t.box)})" for t in tracks) or "-"))
        # the last face check's score and light (dark-mode calibration, see models.DARK_LIGHT)
        reads = getattr(self._faces, "last", None) or []
        if reads:
            parts.append(" ".join(f"face {c:.2f} light {l:.0f}" for c, l in reads))
        return " | ".join(parts)

    def start(self) -> None:
        self._started = True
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
                self.housekeep()
            except Exception as exc:
                print(f"[presence] housekeeping: {type(exc).__name__}: {exc}")

    def housekeep(self) -> None:
        """One round: the bench camera's hand-back, time-based moves, then the remark rules."""
        self._look_for_bench()
        bench = self._cams.get("bench")
        if bench is not None and hasattr(bench, "poll"):
            bench.poll()
        self._places.tick()
        self._hub.tick()
        if self._debug and time.monotonic() - self._debug_at >= 1.0:
            self._debug_at = time.monotonic()
            print(f"[presence:debug] {self.detail()} | {self._places.place()}", flush=True)

    def _look_for_bench(self) -> None:
        """No bench camera yet: every BENCH_LOOK_S, see whether it's been plugged in, and watch
        it from then on."""
        if self._find_bench is None:
            return
        now = self._clock()
        if self._bench_looked_at is not None and now - self._bench_looked_at < BENCH_LOOK_S:
            return
        self._bench_looked_at = now
        frames = self._find_bench()
        if frames is None:
            return
        with self._adding:  # stop() is either done with the cameras or hasn't started on them
            if self._stop.is_set():
                return
            self._find_bench = None
            self._trackers["bench"] = Tracker()
            self._cams["bench"] = frames
            if self._started:
                self._camera_threads["bench"] = self._spawn(self._camera_loop, "bench")
        print("[presence] the workbench camera is plugged in now: watching laptop + bench",
              flush=True)

    def stop(self) -> None:
        with self._adding:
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
