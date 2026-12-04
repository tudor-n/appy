import tempfile
import unittest
from pathlib import Path

import numpy as np

from presence.models import MODELS_DIR, FILES, PersonDetector, attach_faces, decode_yolo, \
    ensure_models, face_light, face_verdict, letterbox
from presence.tracker import Person


def yolo_output(dets):
    """dets: (cx, cy, w, h, class, score) in the 640x640 input → a (1, 84, N) YOLO11 output."""
    out = np.zeros((1, 84, len(dets)), np.float32)
    for i, (cx, cy, w, h, cls, score) in enumerate(dets):
        out[0, :4, i] = (cx, cy, w, h)
        out[0, 4 + cls, i] = score
    return out


class DecodeTests(unittest.TestCase):
    # a 640x480 frame letterboxed into 640x640: scale 1, 80 px of padding above and below
    SCALE, PAD = 1.0, (0.0, 80.0)

    def test_decode_yolo_keeps_confident_people_and_drops_the_rest(self):
        out = yolo_output([(320, 320, 160, 320, 0, 0.9),   # a person
                           (100, 300, 50, 100, 0, 0.3),    # an unsure one
                           (500, 300, 80, 80, 15, 0.9)])   # a cat
        boxes = decode_yolo(out, 640, 480, self.SCALE, self.PAD)
        self.assertEqual(len(boxes), 1)
        x1, y1, x2, y2 = boxes[0]
        self.assertAlmostEqual(x1, 240 / 640, places=3)
        self.assertAlmostEqual(y1, (160 - 80) / 480, places=3)
        self.assertAlmostEqual(x2, 400 / 640, places=3)
        self.assertAlmostEqual(y2, (480 - 80) / 480, places=3)

    def test_overlapping_detections_of_one_person_are_merged(self):
        out = yolo_output([(320, 320, 160, 320, 0, 0.9), (325, 322, 160, 320, 0, 0.8),
                           (100, 320, 100, 300, 0, 0.7)])
        self.assertEqual(len(decode_yolo(out, 640, 480, self.SCALE, self.PAD)), 2)

    def test_boxes_stay_inside_the_frame(self):
        out = yolo_output([(20, 320, 100, 700, 0, 0.9)])
        (x1, y1, x2, y2), = decode_yolo(out, 640, 480, self.SCALE, self.PAD)
        self.assertGreaterEqual(min(x1, y1), 0.0)
        self.assertLessEqual(max(x2, y2), 1.0)

    def test_letterbox(self):
        img, scale, pad = letterbox(np.zeros((480, 640, 3), np.uint8))
        self.assertEqual(img.shape, (640, 640, 3))
        self.assertEqual((scale, pad), (1.0, (0.0, 80.0)))
        img, scale, pad = letterbox(np.zeros((1080, 1920, 3), np.uint8))
        self.assertAlmostEqual(scale, 1 / 3)
        self.assertEqual(pad, (0.0, 140.0))


class VerdictTests(unittest.TestCase):
    def test_a_face_too_small_to_judge_is_no_verdict(self):
        # at the door his face is ~20 px and was read as someone else (walk test 2026-12-04)
        self.assertIsNone(face_verdict(22, 0.1))
        self.assertIsNone(face_verdict(22, 0.9))
        self.assertTrue(face_verdict(80, 0.5))
        self.assertFalse(face_verdict(80, 0.2))

    def test_in_the_dark_no_match_is_no_verdict(self):
        # live test 2026-12-04, room lit only by the LED strip: one check read his face as
        # someone else's and the bye never came. A match still counts in the dark
        self.assertIsNone(face_verdict(80, 0.2, light=30))
        self.assertTrue(face_verdict(80, 0.5, light=30))
        self.assertFalse(face_verdict(80, 0.2, light=150))

    def test_face_light_is_the_mean_grey_of_the_face(self):
        frame = np.full((100, 200, 3), 200, np.uint8)
        frame[10:50, 20:60] = 20                     # a dim face in a bright picture
        self.assertAlmostEqual(face_light(frame, (20, 10, 40, 40)), 20, delta=1)
        self.assertAlmostEqual(face_light(frame, (100, 60, 40, 30)), 200, delta=1)
        self.assertGreaterEqual(face_light(frame, (190, 90, 40, 40)), 0)   # off the edge: no crash


class AttachTests(unittest.TestCase):
    def test_faces_go_to_the_body_they_sit_on(self):
        left, right = (0.0, 0.1, 0.4, 1.0), (0.5, 0.1, 0.9, 1.0)
        people = attach_faces([left, right], [((0.6, 0.15, 0.7, 0.3), True)])
        self.assertEqual(people, [Person(left, None), Person(right, True)])

    def test_a_face_goes_to_the_smallest_body_holding_it(self):
        big, small = (0.0, 0.0, 1.0, 1.0), (0.4, 0.1, 0.7, 1.0)
        people = attach_faces([big, small], [((0.5, 0.15, 0.6, 0.3), False)])
        self.assertEqual(people, [Person(big, None), Person(small, False)])

    def test_a_face_without_a_body_is_ignored(self):
        self.assertEqual(attach_faces([], [((0.5, 0.15, 0.6, 0.3), True)]), [])


class EnsureModelsTests(unittest.TestCase):
    def test_models_are_not_fetched_twice(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in FILES.values():
                (Path(tmp) / name).write_bytes(b"x")
            calls = []
            paths = ensure_models(Path(tmp), say=lambda *_: None,
                                  download=lambda *a: calls.append(a), run=lambda *a: calls.append(a))
            self.assertEqual(calls, [])
            self.assertEqual(set(paths), {"yolo", "yunet", "sface"})

    def test_missing_models_are_fetched(self):
        with tempfile.TemporaryDirectory() as tmp:
            got = []

            def download(url, path):
                got.append(path.name)
                path.write_bytes(b"x")

            def run(cmd, cwd):
                got.append("export")
                (Path(cwd) / FILES["yolo"]).write_bytes(b"x")

            ensure_models(Path(tmp), say=lambda *_: None, download=download, run=run)
            self.assertEqual(sorted(got), sorted([FILES["yunet"], FILES["sface"], "export"]))


@unittest.skipUnless((MODELS_DIR / FILES["yolo"]).exists(), "the YOLO model isn't downloaded")
class DetectorSmokeTests(unittest.TestCase):
    def test_a_blank_frame_has_nobody(self):
        det = PersonDetector(MODELS_DIR / FILES["yolo"], providers=["CPUExecutionProvider"])
        self.assertEqual(det.detect(np.zeros((480, 640, 3), np.uint8)), [])


if __name__ == "__main__":
    unittest.main()
