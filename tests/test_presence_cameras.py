import os
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np

from presence.cameras import REOPEN_S, BenchCamera, LaptopCamera, bench_finder, find_cameras

BRIGHT = np.full((480, 640, 3), 120, np.uint8)
DARK = np.full((480, 640, 3), 5, np.uint8)


def jpeg(value: int) -> bytes:
    return cv2.imencode(".jpg", np.full((360, 640, 3), value, np.uint8))[1].tobytes()


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class FakeCap:
    def __init__(self, script):
        self.script, self.released = script, False

    def read(self):
        item = self.script() if callable(self.script) else self.script
        return (item is not None), item

    def set(self, *a):
        return True

    def isOpened(self):
        return True

    def release(self):
        self.released = True


class Opener:
    def __init__(self, script):
        self.script, self.caps = script, []

    def __call__(self, device):
        cap = FakeCap(self.script)
        self.caps.append(cap)
        return cap

    def open_now(self):
        return [c for c in self.caps if not c.released]


def fake_sysfs(root: Path, cams):
    """cams: (node, name, index, usb port, removable)"""
    for node, name, index, port, removable in cams:
        usb = root / "usb" / port
        iface = usb / f"{port}:1.0"
        iface.mkdir(parents=True, exist_ok=True)
        (usb / "removable").write_text(removable + "\n")
        dev = root / "video4linux" / f"video{node}"
        dev.mkdir(parents=True)
        (dev / "name").write_text(name + "\n")
        (dev / "index").write_text(f"{index}\n")
        os.symlink(iface, dev / "device")
    return root / "video4linux"


class OthersTests(unittest.TestCase):
    def test_pipewire_holding_the_camera_does_not_count(self):
        from presence.cameras import others_using
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp)
            dev = proc / "dev" / "video0"
            dev.parent.mkdir()
            dev.write_text("")
            for pid, comm, fd_target in ((10, "pipewire", dev), (11, "zoom", dev),
                                         (12, "firefox", proc / "elsewhere")):
                (proc / str(pid) / "fd").mkdir(parents=True)
                (proc / str(pid) / "comm").write_text(comm + "\n")
                os.symlink(fd_target, proc / str(pid) / "fd" / "3")
            self.assertTrue(others_using(str(dev), proc=proc, me=99))
            self.assertFalse(others_using(str(dev), proc=proc, me=11))  # only Appy itself
            (proc / "11" / "fd" / "3").unlink()
            self.assertFalse(others_using(str(dev), proc=proc, me=99))  # only PipeWire


class FindCameraTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_cameras_are_found_by_name_and_usb_port(self):
        sysfs = fake_sysfs(self.root, [
            (0, "Integrated Camera: Integrated C", 0, "1-6", "fixed"),
            (1, "Integrated Camera: Integrated C", 1, "1-6", "fixed"),
            (2, "USB 2.0 Camera: USB Camera", 0, "1-9", "removable"),
            (3, "USB 2.0 Camera: USB Camera", 1, "1-9", "removable")])
        self.assertEqual(find_cameras(sysfs, env={}),
                         {"laptop": "/dev/video0", "bench": "/dev/video2"})

    def test_swapped_numbers_are_still_found(self):
        sysfs = fake_sysfs(self.root, [
            (0, "USB 2.0 Camera: USB Camera", 0, "1-9", "removable"),
            (1, "USB 2.0 Camera: USB Camera", 1, "1-9", "removable"),
            (2, "Integrated Camera: Integrated C", 0, "1-6", "fixed"),
            (3, "Integrated Camera: Integrated C", 1, "1-6", "fixed")])
        self.assertEqual(find_cameras(sysfs, env={}),
                         {"laptop": "/dev/video2", "bench": "/dev/video0"})

    def test_a_missing_camera_is_left_out_and_env_wins(self):
        sysfs = fake_sysfs(self.root, [(0, "Integrated Camera: Integrated C", 0, "1-6", "fixed")])
        self.assertEqual(find_cameras(sysfs, env={}), {"laptop": "/dev/video0"})
        self.assertEqual(find_cameras(sysfs, env={"APPY_CAMERA_BENCH": "/dev/video7",
                                                  "APPY_CAMERA_LAPTOP": "/dev/video5"}),
                         {"laptop": "/dev/video5", "bench": "/dev/video7"})
        self.assertEqual(find_cameras(self.root / "nothing", env={}), {})

    def test_the_bench_camera_is_found_once_it_is_plugged_in(self):
        # live 2026-12-20: unplugged when Appy started, plugged in an hour later
        laptop = (0, "Integrated Camera: Integrated C", 0, "1-6", "fixed")
        sysfs = fake_sysfs(self.root, [laptop])
        find = bench_finder(sysfs, env={})
        self.assertIsNone(find())
        fake_sysfs(self.root, [(2, "USB 2.0 Camera: USB Camera", 0, "1-9", "removable")])
        bench = find()
        self.assertIsInstance(bench, BenchCamera)
        self.assertEqual(bench._device, "/dev/video2")

    def test_no_bench_finder_when_presence_uses_the_laptop_only(self):
        sysfs = fake_sysfs(self.root, [(0, "Integrated Camera: Integrated C", 0, "1-6", "fixed")])
        self.assertIsNone(bench_finder(sysfs, env={"APPY_PRESENCE_CAMERAS": "laptop"}))


class LaptopCameraTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.frame = BRIGHT
        self.call = False  # another program (a video call) has the camera open
        self.opener = Opener(lambda: self.frame)
        self.cam = LaptopCamera("/dev/video0", open_capture=self.opener, clock=self.clock,
                                others=lambda device: self.call)

    def run_for(self, seconds, step=0.2):
        end = self.clock.t + seconds
        while self.clock.t < end - 1e-9:
            self.clock.t += step
            self.cam.read()

    def test_it_starts_healthy_and_gives_frames(self):
        self.assertIsNotNone(self.cam.read())
        self.assertTrue(self.cam.ok())

    def test_failed_reads_for_5_s_make_it_unhealthy(self):
        self.cam.read()
        self.frame = None  # another app took the camera
        self.run_for(4.8)
        self.assertTrue(self.cam.ok())
        self.run_for(0.4)
        self.assertFalse(self.cam.ok())
        self.assertGreater(len(self.opener.caps), 1)  # it keeps trying to get it back

    def test_a_dark_room_for_10_s_is_blind_not_empty(self):
        self.frame = DARK
        self.run_for(9.8)
        self.assertTrue(self.cam.ok())
        self.run_for(0.6)
        self.assertFalse(self.cam.ok())

    def test_two_good_seconds_make_it_healthy_again(self):
        self.frame = DARK
        self.run_for(10.4)
        self.frame = BRIGHT
        self.run_for(1.8)
        self.assertFalse(self.cam.ok())
        self.run_for(0.6)
        self.assertTrue(self.cam.ok())

    def test_a_video_call_gets_the_camera(self):
        # only one program can stream a webcam: Appy holding it would break Tudor's calls
        self.run_for(2)
        self.call = True
        self.run_for(1.2)
        self.assertEqual(self.opener.open_now(), [])  # let go
        self.assertFalse(self.cam.ok())               # blind, so no bye or hello meanwhile
        self.run_for(30)
        self.assertEqual(self.opener.open_now(), [])  # never grabs it back mid-call
        self.call = False
        self.run_for(5)
        self.assertEqual(len(self.opener.open_now()), 1)
        self.run_for(3)
        self.assertTrue(self.cam.ok())

    def test_close_releases(self):
        self.cam.read()
        self.cam.close()
        self.assertEqual(self.opener.open_now(), [])


class BenchCameraTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.answer = None  # what Dummy's server says: None = not running
        self.opener = Opener(lambda: BRIGHT)
        self.cam = BenchCamera("/dev/video2", fetch=lambda: self.answer,
                               open_capture=self.opener, clock=self.clock)

    def poll_for(self, seconds):
        end = self.clock.t + seconds
        while self.clock.t < end - 1e-9:
            self.clock.t += 0.5
            self.cam.poll()

    def test_a_capture_that_never_opened_is_opened_again(self):
        # review of the hot-plug pickup: opened the moment it's plugged in, before the device is
        # ready, the capture never reads; it must be reopened, not read from forever
        self.opener.script = lambda: BRIGHT if len(self.opener.caps) > 1 else None  # the 1st is dead
        self.cam.poll()
        self.assertIsNone(self.cam.read())
        self.clock.t += REOPEN_S
        self.cam.read()                         # still the dead capture: released now
        self.assertEqual(self.cam.read().shape, BRIGHT.shape)
        self.assertEqual(len(self.opener.caps), 2)
        self.assertEqual(len(self.opener.open_now()), 1)

    def test_replugged_under_another_number_it_is_found_again(self):
        there, opened = ["/dev/video2"], []

        def open_capture(device):
            opened.append(device)
            return self.opener(device)
        self.opener.script = lambda: BRIGHT if opened[-1] == there[0] else None
        self.cam = BenchCamera("/dev/video2", fetch=lambda: None, open_capture=open_capture, clock=self.clock,
                               locate=lambda: there[0])
        self.assertIsNotNone(self.cam.read())
        there[0] = "/dev/video4"
        for _ in range(3):
            self.clock.t += REOPEN_S
            frame = self.cam.read()
        self.assertIsNotNone(frame)
        there[0] = None  # not plugged in: the last one known, as before
        self.clock.t += REOPEN_S
        self.assertIsNone(self.cam.read())

    def test_a_good_capture_is_never_reopened(self):
        self.cam.poll()
        for _ in range(10):
            self.clock.t += REOPEN_S
            self.cam.read()
        self.assertEqual(len(self.opener.caps), 1)

    def test_without_dummy_appy_holds_the_camera(self):
        self.cam.poll()
        self.assertEqual(self.cam.mode, "own")
        self.assertEqual(self.cam.read().shape, BRIGHT.shape)
        self.assertEqual(len(self.opener.open_now()), 1)

    def test_dummy_starting_gets_the_bench_camera(self):
        self.cam.poll()
        self.cam.read()
        self.answer = (200, jpeg(90))
        self.cam.poll()
        self.assertEqual(self.cam.mode, "dummy")
        self.assertEqual(self.opener.open_now(), [])
        frame = self.cam.read()
        self.assertEqual(frame.shape, (360, 640, 3))
        self.assertAlmostEqual(float(frame.mean()), 90, delta=3)

    def test_dummy_sending_frames_keeps_it(self):
        self.cam.poll()
        for i in range(40):  # 20 s of changing frames
            self.answer = (200, jpeg(60 + i))
            self.poll_for(0.5)
        self.assertEqual(self.cam.mode, "dummy")
        self.assertEqual(self.opener.open_now(), [])

    def test_dummy_without_vision_gives_it_back_after_10_s(self):
        self.cam.poll()
        self.answer = (503, b"no frame")
        self.poll_for(9.5)
        self.assertEqual(self.cam.mode, "dummy")
        self.poll_for(1.0)
        self.assertEqual(self.cam.mode, "dummy-no-frames")
        self.assertEqual(len(self.opener.open_now()), 1)
        self.poll_for(45)
        self.assertEqual(self.cam.mode, "dummy-no-frames")  # no flapping
        self.assertEqual(len(self.opener.open_now()), 1)
        self.answer = None
        self.poll_for(0.5)
        self.assertEqual(self.cam.mode, "own")
        self.assertEqual(len(self.opener.open_now()), 1)

    def test_a_slow_dummy_gets_another_go_every_minute(self):
        # Dummy answers 503 both with vision off and before its first frame: if its camera
        # took over 10 s to start, it must not stay blind for the whole session (review)
        self.cam.poll()
        self.answer = (503, b"no frame")
        self.poll_for(10.5)
        self.assertEqual(self.cam.mode, "dummy-no-frames")
        self.poll_for(50)
        self.assertEqual(self.cam.mode, "dummy-no-frames")
        self.poll_for(10.5)
        self.assertEqual(self.cam.mode, "dummy")              # handed back for another try
        self.assertEqual(self.opener.open_now(), [])
        for i in range(60):                                   # this time its camera starts
            self.answer = (200, jpeg(60 + i))
            self.poll_for(0.5)
        self.assertEqual(self.cam.mode, "dummy")

    def test_lending_the_camera_to_the_whiteboard(self):
        self.cam.poll()
        self.cam.read()
        with self.cam.lend() as device:
            self.assertEqual(device, "/dev/video2")
            self.assertEqual(self.opener.open_now(), [])   # presence let go
            self.assertIsNone(self.cam.read())
            self.poll_for(1.0)
            self.assertEqual(self.opener.open_now(), [])   # and doesn't take it back meanwhile
        self.assertEqual(self.cam.read().shape, BRIGHT.shape)  # reopened at its own size
        self.assertEqual(len(self.opener.open_now()), 1)

    def test_nothing_to_lend_while_dummy_has_it(self):
        self.cam.poll()
        self.answer = (200, jpeg(90))
        self.cam.poll()
        with self.cam.lend() as device:
            self.assertIsNone(device)

    def test_a_frozen_dummy_frame_is_no_frame(self):
        self.cam.poll()
        self.answer = (200, jpeg(70))
        self.poll_for(10.5)
        self.assertEqual(self.cam.mode, "dummy-no-frames")

    def test_dummy_stopping_returns_the_camera(self):
        self.cam.poll()
        self.answer = (200, jpeg(90))
        self.cam.poll()
        self.answer = None
        self.cam.poll()
        self.assertEqual(self.cam.mode, "own")
        self.assertEqual(len(self.opener.open_now()), 1)

    def test_before_dummys_first_frame_there_is_none(self):
        self.cam.poll()
        self.answer = (503, b"no frame")
        self.cam.poll()
        self.assertIsNone(self.cam.read())


if __name__ == "__main__":
    unittest.main()
