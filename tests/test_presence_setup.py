import tempfile
import unittest
from pathlib import Path

import numpy as np

from presence import config
from presence.setup import collect


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_door_and_face_round_trip(self):
        door = (0.8, 0.05, 0.99, 0.95)
        config.save_door(door, self.dir / "presence.json")
        self.assertEqual(config.load_door(self.dir / "presence.json"), door)
        faces = np.random.default_rng(1).normal(size=(20, 128)).astype(np.float32)
        config.save_face(faces, self.dir / "face.npy")
        np.testing.assert_array_equal(config.load_face(self.dir / "face.npy"), faces)

    def test_dark_samples_are_added_to_the_face(self):
        # --face-dark: his face again in the evening light, kept alongside the daytime samples
        path = self.dir / "face.npy"
        config.add_face(np.ones((2, 4), np.float32), path)          # nothing learned yet
        self.assertEqual(config.load_face(path).shape, (2, 4))
        config.add_face(np.zeros((3, 4), np.float32), path)
        self.assertEqual(config.load_face(path).shape, (5, 4))

    def test_the_dark_face_flag(self):
        from presence.setup import FLAGS
        self.assertIn("--face-dark", FLAGS)

    def test_door_and_furniture_share_the_file(self):
        path = self.dir / "presence.json"
        config.save_door((0.1, 0.2, 0.3, 0.4), path)
        config.save_furniture([(0.41, 0.49, 0.7, 0.99)], path)
        config.save_door((0.2, 0.2, 0.3, 0.4), path)
        self.assertEqual(config.load_furniture(path), [(0.41, 0.49, 0.7, 0.99)])
        self.assertEqual(config.load_door(path), (0.2, 0.2, 0.3, 0.4))
        self.assertEqual(config.load_furniture(self.dir / "nope.json"), [])

    def test_the_bench_furniture_has_its_own_key(self):
        path = self.dir / "presence.json"
        config.save_door((0.1, 0.2, 0.3, 0.4), path)
        config.save_furniture([(0.41, 0.49, 0.7, 0.99)], path)
        config.save_furniture([(0.73, 0.34, 1.0, 0.77)], path, key=config.BENCH_FURNITURE)
        self.assertEqual(config.load_furniture(path), [(0.41, 0.49, 0.7, 0.99)])
        self.assertEqual(config.load_furniture(path, key=config.BENCH_FURNITURE),
                         [(0.73, 0.34, 1.0, 0.77)])
        self.assertEqual(config.load_door(path), (0.1, 0.2, 0.3, 0.4))
        learned = config.furniture(path, key=config.BENCH_FURNITURE)
        self.assertTrue(learned.matches((0.73, 0.34, 1.0, 0.77)))
        self.assertFalse(learned.matches((0.41, 0.49, 0.7, 0.99)))

    def test_missing_or_broken_files_are_none(self):
        self.assertIsNone(config.load_door(self.dir / "nope.json"))
        (self.dir / "presence.json").write_text("{bad")
        self.assertIsNone(config.load_door(self.dir / "presence.json"))
        (self.dir / "presence.json").write_text('{"door": [1, 2]}')
        self.assertIsNone(config.load_door(self.dir / "presence.json"))
        self.assertIsNone(config.load_face(self.dir / "face.npy"))

    def test_ready_needs_both(self):
        self.assertFalse(config.ready(self.dir))
        config.save_door((0.8, 0.0, 1.0, 1.0), self.dir / "presence.json")
        self.assertFalse(config.ready(self.dir))
        config.save_face(np.ones((3, 128), np.float32), self.dir / "face.npy")
        self.assertTrue(config.ready(self.dir))


class CollectTests(unittest.TestCase):
    def test_enrolment_keeps_single_face_frames_only_and_spaced(self):
        clock = Clock()
        vec = np.ones(128, np.float32)
        script = [None, vec, vec, None, vec, vec, vec]  # None: no face, or several

        def frames():
            for _ in script:
                clock.t += 0.15
                yield np.zeros((4, 4, 3), np.uint8)

        it = iter(script)
        got = collect(frames(), lambda f: next(it), clock, n=20, gap=0.2)
        # frames at 0.15 .. 1.05; single faces at 0.30, 0.45, 0.75, 0.90, 1.05: kept 0.20+ apart
        self.assertEqual(got.shape, (3, 128))

    def test_enrolment_stops_at_n(self):
        clock = Clock()

        def frames():
            while True:
                clock.t += 0.5
                yield np.zeros((4, 4, 3), np.uint8)

        got = collect(frames(), lambda f: np.ones(128, np.float32), clock, n=4, gap=0.2)
        self.assertEqual(len(got), 4)


if __name__ == "__main__":
    unittest.main()
