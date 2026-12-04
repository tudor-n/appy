import io
import unittest
from contextlib import redirect_stdout

import numpy as np

from presence.tracker import Person
from presence.watcher import Watcher

FRAME = np.zeros((480, 640, 3), np.uint8)
HIM = (0.30, 0.20, 0.60, 1.00)
FACE = (0.40, 0.25, 0.50, 0.40)


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class FakeFrames:
    def __init__(self, ok=True):
        self.healthy = ok

    def read(self):
        return FRAME

    def ok(self):
        return self.healthy

    def close(self):
        pass


class FakeDetector:
    on_gpu = True

    def __init__(self, boxes):
        self.boxes, self.fail, self.confs = boxes, 0, []

    def detect(self, frame, conf=0.45):
        self.confs.append(conf)
        if self.fail:
            self.fail -= 1
            raise RuntimeError("CUDA hiccup")
        return list(self.boxes)


class FakeFaces:
    def __init__(self, faces):
        self.result, self.calls = faces, 0

    def faces(self, frame):
        self.calls += 1
        return list(self.result)


class FakePlaces:
    def __init__(self):
        self.seen, self.ticks = [], 0

    def observe(self, camera, box):
        self.seen.append((camera, box))

    def tick(self):
        self.ticks += 1


class FakeHub:
    def __init__(self):
        self.health = []

    def camera_ok(self, ok):
        self.health.append(ok)


class WatcherTests(unittest.TestCase):
    def make(self, boxes=(HIM,), faces=((FACE, True),), cameras=None):
        self.clock = Clock()
        self.detector, self.faces = FakeDetector(boxes), FakeFaces(faces)
        self.places, self.hub = FakePlaces(), FakeHub()
        self.cams = cameras or {"laptop": FakeFrames()}
        return Watcher(self.cams, self.detector, self.faces, self.places, self.hub,
                       clock=self.clock)

    def test_a_face_check_runs_only_when_the_tracker_needs_one(self):
        w = self.make()
        w.step("laptop")
        self.assertEqual(self.faces.calls, 1)
        for t in (2.0, 4.0, 6.0, 8.0, 10.0):
            self.clock.t = t
            w.step("laptop")
        self.assertEqual(self.faces.calls, 1)
        self.clock.t = 10.1
        w.step("laptop")
        self.assertEqual(self.faces.calls, 2)

    def test_a_new_person_gets_a_face_check(self):
        w = self.make()
        w.step("laptop")
        self.detector.boxes = [HIM, (0.0, 0.2, 0.15, 1.0)]
        self.clock.t = 0.2
        w.step("laptop")
        self.assertEqual(self.faces.calls, 2)

    def test_his_box_reaches_the_places(self):
        w = self.make()
        w.step("laptop")
        self.assertEqual(self.places.seen, [("laptop", HIM)])

    def test_a_stranger_only_is_no_sighting(self):
        w = self.make(faces=((FACE, False),))
        w.step("laptop")
        self.assertEqual(self.places.seen, [("laptop", None)])

    def test_the_laptop_cameras_health_reaches_the_hub(self):
        w = self.make(cameras={"laptop": FakeFrames(ok=False)})
        w.step("laptop")
        self.assertEqual(self.hub.health, [False])

    def test_the_bench_has_its_own_tracker_and_no_health(self):
        w = self.make(cameras={"laptop": FakeFrames(), "bench": FakeFrames(ok=False)})
        w.step("bench")
        self.assertEqual(self.places.seen, [("bench", HIM)])
        self.assertEqual(self.hub.health, [])

    def test_the_bench_looks_down_at_the_table_so_no_faces_and_a_lower_bar(self):
        # live 2026-12-04: from above, Tudor at the bench scored 0.07-0.76 (empty: 0.01)
        w = self.make(faces=(), cameras={"laptop": FakeFrames(), "bench": FakeFrames()})
        for t in (0.0, 0.5, 11.0):
            self.clock.t = t
            w.step("bench")
        self.assertEqual(self.faces.calls, 0)
        self.assertEqual(self.places.seen[-1], ("bench", HIM))   # a body there counts
        self.assertEqual(self.detector.confs, [0.2, 0.2, 0.2])
        w.step("laptop")
        self.assertEqual(self.detector.confs[-1], 0.45)

    def test_a_stranger_known_from_before_is_never_him_at_the_bench(self):
        w = self.make(cameras={"laptop": FakeFrames(), "bench": FakeFrames()})
        w._trackers["bench"].update([Person(HIM, False)], 0.0)   # named "other" earlier
        self.clock.t = 0.5
        w.step("bench")
        self.assertEqual(self.places.seen[-1], ("bench", None))

    def test_a_missing_bench_camera_is_fine(self):
        w = self.make()
        self.assertEqual(w.cameras(), ["laptop"])

    def test_a_model_error_skips_the_frame_not_the_thread(self):
        w = self.make()
        self.detector.fail = 1
        with redirect_stdout(io.StringIO()):
            w.step("laptop")
        self.assertEqual(self.places.seen, [])
        w.step("laptop")
        self.assertEqual(self.places.seen, [("laptop", HIM)])

    def test_summary_says_who_each_camera_sees(self):
        w = self.make(cameras={"laptop": FakeFrames(), "bench": FakeFrames()})
        w.step("laptop")
        self.assertEqual(w.summary(), "laptop: 1 tudor | bench: nobody")

    def test_stopping_never_closes_a_camera_still_being_read(self):
        # releasing a capture inside another thread's read() can crash natively (review)
        import threading

        import presence.watcher as watcher_mod
        release, closed = threading.Event(), []

        class Stuck(FakeFrames):
            def read(self):
                release.wait(5)
                return None

            def close(self):
                closed.append("stuck")

        class Fine(FakeFrames):
            def close(self):
                closed.append("fine")

        w = self.make(cameras={"laptop": Fine(), "bench": Stuck()})
        old = watcher_mod.JOIN_S
        watcher_mod.JOIN_S = 0.2
        try:
            w.start()
            import time
            time.sleep(0.3)
            w.stop()
        finally:
            watcher_mod.JOIN_S = old
            release.set()
        self.assertEqual(closed, ["fine"])

    def test_rates(self):
        w = self.make(cameras={"laptop": FakeFrames(), "bench": FakeFrames()})
        self.assertEqual((w.fps("laptop"), w.fps("bench")), (5.0, 2.0))
        self.detector.on_gpu = False
        self.assertEqual((w.fps("laptop"), w.fps("bench")), (2.0, 2.0))


if __name__ == "__main__":
    unittest.main()
