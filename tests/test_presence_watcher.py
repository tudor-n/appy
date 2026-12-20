import io
import unittest
from contextlib import redirect_stdout

import numpy as np

from presence.scene import FURNITURE_S, Furniture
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
        self.seen, self.ticks, self.where = [], 0, "desk"

    def place(self):
        return self.where

    def observe(self, camera, box):
        self.seen.append((camera, box))

    def tick(self):
        self.ticks += 1


class FakeHub:
    def __init__(self):
        self.health = []
        self.ticks = 0

    def tick(self):
        self.ticks += 1

    def camera_ok(self, ok):
        self.health.append(ok)


class WatcherTests(unittest.TestCase):
    def make(self, boxes=(HIM,), faces=((FACE, True),), cameras=None, door=None, furniture=None,
             bench_furniture=None):
        self.clock = Clock()
        self.detector, self.faces = FakeDetector(boxes), FakeFaces(faces)
        self.places, self.hub = FakePlaces(), FakeHub()
        self.cams = cameras or {"laptop": FakeFrames()}
        return Watcher(self.cams, self.detector, self.faces, self.places, self.hub,
                       clock=self.clock, door=door, furniture=furniture,
                       bench_furniture=bench_furniture)

    def test_detail_lists_each_track_with_its_box(self):
        # APPY_PRESENCE_DEBUG=1 prints this every second in Appy's terminal
        w = self.make()
        w.step("laptop")
        self.assertEqual(w.detail(), "laptop: tudor(0.30,0.20,0.60,1.00) | bench: -")

    def test_the_hallway_is_not_the_room(self):
        door = (0.2844, 0.4208, 0.4328, 0.7854)
        w = self.make(boxes=[(0.34, 0.48, 0.40, 0.73)], faces=(), door=door)
        w.step("laptop")
        self.assertEqual(self.places.seen, [("laptop", None)])
        self.assertEqual(w.summary(), "laptop: nobody")

    def test_furniture_is_nobody(self):
        chair = (0.41, 0.49, 0.70, 0.99)
        w = self.make(boxes=[chair], faces=(), furniture=Furniture([chair]))
        w.step("laptop")
        self.assertEqual(w.summary(), "laptop: nobody")
        self.assertEqual(self.faces.calls, 0)

    def test_the_chair_cannot_take_his_name_when_he_walks_off(self):
        # a lone person right after losing him is him: the empty chair must not be that person
        chair = (0.41, 0.49, 0.70, 0.99)
        w = self.make(furniture=Furniture([chair]))
        w.step("laptop")
        self.detector.boxes, self.faces.result = [], []
        for t in (0.5, 1.0, 1.5, 2.1):
            self.clock.t = t
            w.step("laptop")
        self.detector.boxes = [chair]
        self.clock.t = 2.5
        w.step("laptop")
        self.assertEqual(self.places.seen[-1], ("laptop", None))

    def test_coming_in_needs_his_face(self):
        # live 2026-12-04 and 12-05, nobody in the room: the bye, then 1 s later "out -> desk"
        # and a hello. Losing him on the way out, the lone pushed-out chair (not where the
        # furniture was learned) was picked up as him; an arrival must show his face
        moved_chair = (0.45, 0.50, 0.75, 0.99)
        w = self.make()
        w.step("laptop")
        self.detector.boxes, self.faces.result = [], []
        for t in (0.5, 1.0, 1.5, 2.1):
            self.clock.t = t
            w.step("laptop")
        self.places.where = "out"                       # the bye went
        self.detector.boxes = [moved_chair]
        with redirect_stdout(io.StringIO()) as out:
            for t in (2.5, 3.0):
                self.clock.t = t
                w.step("laptop")
        self.assertEqual(self.places.seen[-1], ("laptop", None))
        self.assertIn("without his face", out.getvalue())
        self.assertEqual(out.getvalue().count("without his face"), 1)   # said once, not per frame
        self.detector.boxes, self.faces.result = [HIM], [(FACE, True)]   # he really comes in
        self.clock.t = 30.0
        w.step("laptop")
        self.assertEqual(self.places.seen[-1], ("laptop", HIM))

    def test_inside_the_room_a_pickup_still_counts(self):
        # walking off with his back turned (walk test 4): inside the room he's still followed
        w = self.make()
        w.step("laptop")
        self.detector.boxes, self.faces.result = [], []
        for t in (0.5, 1.0, 1.5, 2.1):
            self.clock.t = t
            w.step("laptop")
        away = (0.70, 0.30, 0.85, 0.95)
        self.detector.boxes = [away]
        self.clock.t = 2.5
        w.step("laptop")
        self.assertEqual(self.places.seen[-1], ("laptop", away))

    def test_followed_into_the_hallway_he_is_lost_at_the_door(self):
        # walk test 2, 2026-12-04: his track followed him out into the hallway, every sighting
        # there counted as "passing the doorway", and the bye never came
        door = (0.2844, 0.4208, 0.4328, 0.7854)
        in_door = (0.33, 0.43, 0.42, 0.77)
        w = self.make(boxes=[in_door], faces=(((0.36, 0.45, 0.38, 0.48), True),), door=door)
        w.step("laptop")
        self.assertEqual(self.places.seen[-1], ("laptop", in_door))
        self.detector.boxes = [(0.34, 0.48, 0.40, 0.73)]
        self.clock.t = 0.5
        w.step("laptop")
        self.assertEqual(self.places.seen[-1], ("laptop", None))

    def test_it_learns_furniture_while_he_is_at_the_workbench_or_out(self):
        chair = (0.41, 0.49, 0.70, 0.99)
        furniture = Furniture([])
        w = self.make(boxes=[chair], faces=(), furniture=furniture)
        self.places.where = "workbench"
        for t in range(int(FURNITURE_S) + 1):
            self.clock.t = float(t)
            w.step("laptop")
        self.assertTrue(furniture.matches(chair))

    def test_it_learns_nothing_while_he_could_be_at_the_desk(self):
        chair = (0.41, 0.49, 0.70, 0.99)
        furniture = Furniture([])
        w = self.make(boxes=[chair], faces=(), furniture=furniture)
        self.places.where = "corner"
        for t in range(int(FURNITURE_S) + 1):
            self.clock.t = float(t)
            w.step("laptop")
        self.assertFalse(furniture.matches(chair))

    # The bench camera's chair (live 2026-12-12): the empty orange chair scored 0.39-0.58 in
    # every frame, over the bench's 0.20 bar. Each time the laptop lost him (the whiteboard
    # corner) he was "at the workbench", never in the corner, and got the soldering remark.
    BENCH_CHAIR = (0.73, 0.34, 1.0, 0.77)

    def bench(self, **kw):
        return self.make(boxes=[self.BENCH_CHAIR], faces=(),
                         cameras={"laptop": FakeFrames(), "bench": FakeFrames()}, **kw)

    def test_the_bench_chair_is_nobody(self):
        self.bench(bench_furniture=Furniture([self.BENCH_CHAIR])).step("bench")
        self.assertEqual(self.places.seen, [("bench", None)])

    def test_the_bench_learns_its_furniture_while_he_is_at_the_desk_or_out(self):
        for where in ("desk", "out"):
            furniture = Furniture([])
            w = self.bench(bench_furniture=furniture)
            self.places.where = where
            for t in range(int(FURNITURE_S) + 1):
                self.clock.t = float(t)
                w.step("bench")
            self.assertTrue(furniture.matches(self.BENCH_CHAIR), where)
            self.clock.t += 0.5   # the next frame: the chair is nobody
            w.step("bench")
            self.assertEqual(self.places.seen[-1], ("bench", None), where)

    def test_the_bench_learns_nothing_while_he_could_be_at_the_bench(self):
        for where in ("workbench", "corner", "unknown"):
            furniture = Furniture([])
            w = self.bench(bench_furniture=furniture)
            self.places.where = where
            for t in range(int(FURNITURE_S) + 1):
                self.clock.t = float(t)
                w.step("bench")
            self.assertFalse(furniture.matches(self.BENCH_CHAIR), where)
            self.assertEqual(self.places.seen[-1], ("bench", self.BENCH_CHAIR))

    def test_each_camera_keeps_its_own_furniture(self):
        laptop, bench = Furniture([]), Furniture([])
        w = self.bench(furniture=laptop, bench_furniture=bench)
        self.places.where = "desk"
        for t in range(int(FURNITURE_S) + 1):
            self.clock.t = float(t)
            w.step("bench")
            w.step("laptop")   # at the desk the laptop camera learns nothing
        self.assertTrue(bench.matches(self.BENCH_CHAIR))
        self.assertEqual(laptop.boxes(), [])

    def test_while_the_bench_camera_has_him_a_lone_newcomer_is_not_him(self):
        # the laptop loses him as he sits down at the bench; someone comes in the door
        w = self.bench()
        self.detector.boxes, self.faces.result = [HIM], [(FACE, True)]
        w.step("laptop")
        self.assertEqual(self.places.seen[-1], ("laptop", HIM))
        self.detector.boxes, self.faces.result = [(0.10, 0.20, 0.40, 0.90)], []
        for t in (0.5, 1.0, 1.5, 2.0):
            self.clock.t = t
            w.step("bench")
        self.detector.boxes = []
        self.clock.t = 2.1
        w.step("laptop")
        self.detector.boxes = [(0.10, 0.20, 0.40, 0.90)]
        self.clock.t = 2.5
        w.step("bench")
        self.detector.boxes = [(0.29, 0.54, 0.36, 0.84)]
        self.clock.t = 3.0
        w.step("laptop")
        self.assertEqual(self.places.seen[-1], ("laptop", None))

    def test_once_the_bench_camera_stops_seeing_him_he_can_be_picked_up(self):
        # its track lingers 2 s after its last sighting: that's not "sees him now"
        w = self.bench()
        self.detector.boxes, self.faces.result = [HIM], [(FACE, True)]
        w.step("laptop")
        self.detector.boxes, self.faces.result = [(0.10, 0.20, 0.40, 0.90)], []
        for t in (0.5, 1.0, 1.5):
            self.clock.t = t
            w.step("bench")
        self.detector.boxes = []
        self.clock.t = 2.1
        w.step("laptop")
        self.clock.t = 2.5
        w.step("bench")
        self.detector.boxes = [(0.29, 0.54, 0.36, 0.84)]
        self.clock.t = 3.0
        w.step("laptop")
        self.assertEqual(self.places.seen[-1], ("laptop", (0.29, 0.54, 0.36, 0.84)))

    def test_a_face_is_never_furniture(self):
        # someone sitting still at the desk while he's out, facing the camera
        furniture = Furniture([])
        w = self.make(furniture=furniture, faces=((FACE, False),))
        self.places.where = "out"
        for t in range(int(FURNITURE_S) + 1):
            self.clock.t = float(t)
            w.step("laptop")
        self.assertFalse(furniture.matches(HIM))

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


class FaceReadingDebugTests(unittest.TestCase):
    def test_the_debug_line_shows_the_last_face_reading(self):
        # dark-mode calibration: each face check's score and light, to see where dark starts
        from presence.watcher import Watcher
        faces = FakeFaces([])
        faces.last = [(0.31, 45.0)]
        w = Watcher({}, None, faces, FakePlaces(), FakeHub())
        self.assertIn("face 0.31 light 45", w.detail())


class HousekeepTests(unittest.TestCase):
    def test_housekeeping_ticks_places_then_the_hub(self):
        from presence.watcher import Watcher
        places, hub = FakePlaces(), FakeHub()
        w = Watcher({}, None, None, places, hub)
        w.housekeep()
        self.assertEqual((places.ticks, hub.ticks), (1, 1))


class BenchPluggedInLaterTests(unittest.TestCase):
    # live 2026-12-20: the workbench webcam was unplugged when Appy started, so it watched the
    # laptop only; plugged back in an hour later, it was never picked up and Dummy never heard
    # Tudor was at the workbench
    def make(self, plugged):
        from presence.watcher import Watcher
        self.clock, self.looks = Clock(), 0
        self.places = FakePlaces()

        def find_bench():
            self.looks += 1
            return plugged[0]

        return Watcher({"laptop": FakeFrames()}, FakeDetector([HIM]), FakeFaces([]),
                       self.places, FakeHub(), clock=self.clock, find_bench=find_bench)

    def test_a_bench_camera_plugged_in_later_is_watched(self):
        plugged = [None]
        w = self.make(plugged)
        w.housekeep()
        self.assertEqual(w.cameras(), ["laptop"])
        bench = FakeFrames()
        plugged[0] = bench
        self.clock.t = 60.0
        with redirect_stdout(io.StringIO()) as out:
            w.housekeep()
        self.assertEqual(w.cameras(), ["laptop", "bench"])
        self.assertIs(w.camera("bench"), bench)
        self.assertIn("workbench camera", out.getvalue())
        w.step("bench")
        self.assertEqual(self.places.seen, [("bench", HIM)])

    def test_it_looks_for_the_bench_camera_now_and_then_not_every_round(self):
        from presence.watcher import BENCH_LOOK_S
        w = self.make([None])
        for i in range(10):
            self.clock.t = i * 0.5
            w.housekeep()
        self.assertEqual(self.looks, 1 + int(4.5 // BENCH_LOOK_S))

    def test_once_found_it_stops_looking(self):
        w = self.make([FakeFrames()])
        with redirect_stdout(io.StringIO()):
            w.housekeep()
        self.clock.t = 600.0
        w.housekeep()
        self.assertEqual(self.looks, 1)

    def test_no_bench_camera_is_added_once_stopping(self):
        # review: a camera added while stop() runs could be closed under its own thread, or
        # change _cams while stop() loops over it
        w = self.make([FakeFrames()])
        w.start()
        w.stop()
        w.housekeep()
        self.assertEqual(w.cameras(), ["laptop"])

    def test_a_bench_camera_found_after_start_gets_its_own_thread(self):
        import time
        bench = FakeFrames()
        reads = []
        bench.read = lambda: reads.append(1) or FRAME
        w = self.make([bench])
        w.start()
        try:
            with redirect_stdout(io.StringIO()):
                w.housekeep()
            time.sleep(0.3)
        finally:
            w.stop()
        self.assertTrue(reads)


if __name__ == "__main__":
    unittest.main()
