import unittest
from contextlib import contextmanager

import cv2
import numpy as np

from whiteboard import frames
from whiteboard.frames import Camera, CaptureError, grab_device


def jpeg(w, h, value=200) -> bytes:
    return cv2.imencode(".jpg", np.full((h, w, 3), value, np.uint8))[1].tobytes()


class FakeBench:
    def __init__(self, device="/dev/video2", frame=None):
        self.device, self.frame, self.lent = device, frame, 0

    @contextmanager
    def lend(self):
        self.lent += 1
        yield self.device

    def read(self):
        return self.frame


class CameraTests(unittest.TestCase):
    def setUp(self):
        self.answers = []      # what Dummy's server says, in turn; None = not running
        self.urls, self.slept, self.grabbed = [], [], []
        self.bench = None
        self.device = None

    def fetch(self, url):
        self.urls.append(url)
        return self.answers.pop(0) if self.answers else None

    def grab(self, device, **kw):
        self.grabbed.append((device, kw))
        return [np.full((1080, 1920, 3), 200, np.uint8)] * kw.get("n", 3)

    def camera(self):
        return Camera(fetch=self.fetch, bench=lambda: self.bench, find_device=lambda: self.device,
                      grab_device=self.grab, sleep=self.slept.append)

    def test_dummy_full_frames(self):
        self.answers = [(200, jpeg(1920, 1080, v)) for v in (100, 150, 200)]
        got = self.camera().grab()
        self.assertEqual(len(got), 3)
        self.assertEqual(got[0].shape, (1080, 1920, 3))
        self.assertEqual(self.urls, [frames.DUMMY_FULL] * 3)
        self.assertEqual(frames.DUMMY_FULL, "http://127.0.0.1:8080/frame.jpg?raw=1&full=1")
        self.assertAlmostEqual(sum(self.slept), 1.0)
        self.assertEqual(self.grabbed, [])

    def test_an_old_dummy_server_gives_only_a_preview(self):
        self.answers = [(200, jpeg(640, 360))]
        with self.assertRaises(CaptureError) as caught:
            self.camera().grab()
        self.assertIn("only gives me a small preview", str(caught.exception))
        self.assertIn("needs updating", str(caught.exception))
        self.assertEqual(self.grabbed, [])  # never fights Dummy for the camera

    def test_dummy_without_a_frame(self):
        self.answers = [(503, b"no frame")]
        with self.assertRaises(CaptureError) as caught:
            self.camera().grab()
        self.assertIn("isn't sending frames", str(caught.exception))

    def test_without_dummy_presence_lends_its_camera(self):
        self.bench = FakeBench()
        got = self.camera().grab()
        self.assertEqual(len(got), 3)
        self.assertEqual(self.bench.lent, 1)
        self.assertEqual(self.grabbed[0][0], "/dev/video2")

    def test_without_dummy_or_presence_appy_opens_it_himself(self):
        self.device = "/dev/video4"
        self.camera().grab()
        self.assertEqual(self.grabbed[0][0], "/dev/video4")

    def test_no_camera_at_all(self):
        with self.assertRaises(CaptureError) as caught:
            self.camera().grab()
        self.assertIn("can't find the workbench camera", str(caught.exception))

    def test_preview_from_dummy_then_presence(self):
        self.answers = [(200, jpeg(640, 360, 90))]
        self.assertEqual(self.camera().preview().shape, (360, 640, 3))
        self.assertEqual(self.urls[-1], frames.DUMMY_PREVIEW)
        self.bench = FakeBench(frame=np.zeros((480, 640, 3), np.uint8))
        self.assertEqual(self.camera().preview().shape, (480, 640, 3))
        self.bench = None
        self.assertIsNone(self.camera().preview())  # nothing to look with: None, no error


class FakeCap:
    def __init__(self, frame, opened=True):
        self.frame, self.opened, self.reads, self.released, self.props = frame, opened, 0, False, {}

    def isOpened(self):
        return self.opened

    def set(self, prop, value):
        self.props[prop] = value
        return True

    def read(self):
        self.reads += 1
        return (self.frame is not None), self.frame

    def release(self):
        self.released = True


class GrabDeviceTests(unittest.TestCase):
    def test_full_size_frames_after_a_warm_up(self):
        cap = FakeCap(np.zeros((1080, 1920, 3), np.uint8))
        slept = []
        got = grab_device("/dev/video2", open_capture=lambda dev, size: cap, sleep=slept.append)
        self.assertEqual(len(got), 3)
        self.assertGreater(cap.reads, 3 + 10)  # the warm-up frames were read and dropped
        self.assertTrue(cap.released)
        self.assertAlmostEqual(sum(slept), 1.0)

    def test_open_settings(self):
        seen = {}

        class VC(FakeCap):
            def __init__(self, dev, api):
                super().__init__(None)
                seen["cap"] = self
        orig = cv2.VideoCapture
        cv2.VideoCapture = VC
        try:
            frames._open_full("/dev/video2", (1920, 1080))
        finally:
            cv2.VideoCapture = orig
        props = seen["cap"].props
        self.assertEqual(props[cv2.CAP_PROP_FRAME_WIDTH], 1920)
        self.assertEqual(props[cv2.CAP_PROP_FRAME_HEIGHT], 1080)
        self.assertEqual(props[cv2.CAP_PROP_FOURCC], cv2.VideoWriter_fourcc(*"MJPG"))

    def test_a_small_camera_mode_is_refused(self):
        cap = FakeCap(np.zeros((480, 640, 3), np.uint8))
        with self.assertRaises(CaptureError) as caught:
            grab_device("/dev/video2", open_capture=lambda dev, size: cap, sleep=lambda s: None)
        self.assertIn("640×480", str(caught.exception))
        self.assertTrue(cap.released)

    def test_a_camera_that_wont_open(self):
        cap = FakeCap(None, opened=False)
        with self.assertRaises(CaptureError):
            grab_device("/dev/video2", open_capture=lambda dev, size: cap, sleep=lambda s: None)


if __name__ == "__main__":
    unittest.main()
