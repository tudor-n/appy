"""Looking at the screen (look.py): capture, crop, the side call, what's kept. A fake Spectacle
and a fake model; never a real screenshot or the Mac."""
import base64
import json
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np

import look
from tests.fakes import capture_stdout

SCREENS = [{"name": "eDP-1", "x": 0, "y": 216, "w": 1536, "h": 864, "scale": 1.25},
           {"name": "HDMI-A-3", "x": 1536, "y": 0, "w": 1920, "h": 1080, "scale": 1}]

KSCREEN = """\x1b[01;32mOutput: \x1b[0;0m1 eDP-1 9dd04fde
\tenabled
\tconnected
\tModes:  1:1920x1080@144.00*!  2:1920x1080@60.00
\tGeometry: 0,216 1536x864
\tScale: 1.25
\tRotation: 1
Output: 2 HDMI-A-3 c092b0cc
\tenabled
\tconnected
\tGeometry: 1536,0 1920x1080
\tScale: 1
Output: 3 DP-1 1234
\tdisabled
\tdisconnected
"""


class FakeClient:
    def __init__(self, reply="A terminal running the test suite. It says 'all green'.", error=None,
                 finish="stop"):
        self.reply, self.error, self.finish = reply, error, finish
        self.calls, self.options = [], None
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def with_options(self, **options):
        self.options = options
        return self

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        msg = SimpleNamespace(content=self.reply)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason=self.finish)])


class FakeActivity:
    def __init__(self, output="HDMI-A-3", screens=SCREENS, app="the terminal"):
        self.output, self._screens, self.app = output, screens, app

    def active_output(self):
        return self.output

    def screens(self):
        return list(self._screens)

    def current(self):
        return {"app": self.app} if self.app else None


class FakeStore:
    def __init__(self, fail=False):
        self.added, self.fail = [], fail

    def add_image(self, kind, image, caption="", show=True, group=None):
        if self.fail:
            raise OSError("disk full")
        self.added.append((kind, Path(image), caption, show))
        return {"id": "x"}


class CropTests(unittest.TestCase):
    def test_measured_desktop(self):
        img = np.zeros((2160, 6912, 3), np.uint8)  # what spectacle -f gave on 12 Dec (scale 2)
        img[:, 3072:] = 200  # the HDMI part
        hdmi = look.crop_output(img, SCREENS, "HDMI-A-3")
        self.assertEqual(hdmi.shape[:2], (1080, 1920))
        self.assertEqual(int(hdmi.min()), 200)
        img[432:, :3072] = 50  # the laptop part, below its 216 offset
        edp = look.crop_output(img, SCREENS, "eDP-1")
        self.assertEqual(edp.shape[:2], (1080, 1920))
        self.assertEqual(int(edp.max()), 50)

    def test_unknown_output_is_the_whole_image(self):
        img = np.zeros((100, 200, 3), np.uint8)
        self.assertEqual(look.crop_output(img, SCREENS, "DP-9").shape, img.shape)

    def test_kscreen(self):
        self.assertEqual(look.kscreen_screens(KSCREEN), SCREENS)


class CutTests(unittest.TestCase):
    # Review finding 5: the side call mustn't retry (3 x 20 s, the image posted 3 times)
    def test_the_side_call_doesnt_retry(self):
        client = FakeClient()
        look.describe(client, "gemma", b"jpeg", "the screen", None)
        self.assertEqual(client.options, {"max_retries": 0, "timeout": look.TIMEOUT_S})

    def test_describe_takes_another_prompt(self):
        client = FakeClient()
        look.describe(client, "gemma", b"jpeg", "a photo", None, prompt="PHOTO {what}{app}")
        self.assertEqual(client.calls[0]["messages"][0]["content"][0]["text"], "PHOTO a photo")

    def test_a_model_that_never_answers_is_asked_once(self):
        import openai
        server = socket.socket()
        self.addCleanup(server.close)
        server.bind(("127.0.0.1", 0))
        server.listen(8)
        conns = []

        def accept():
            try:
                while True:
                    conns.append(server.accept()[0])
            except OSError:
                pass
        threading.Thread(target=accept, daemon=True).start()
        self.addCleanup(lambda: [c.close() for c in conns])
        client = openai.OpenAI(base_url=f"http://127.0.0.1:{server.getsockname()[1]}/v1", api_key="x")
        self.addCleanup(client.close)
        old, look.TIMEOUT_S = look.TIMEOUT_S, 0.5
        self.addCleanup(setattr, look, "TIMEOUT_S", old)
        began = time.monotonic()
        with self.assertRaises(look.LookError):
            look.describe(client, "gemma", b"jpeg", "the screen", None)
        self.assertLess(time.monotonic() - began, 1.5)
        self.assertEqual(len(conns), 1)

    def test_short_stays(self):
        self.assertEqual(look.cut_words("One. Two.", 120), "One. Two.")

    def test_long_is_cut_at_a_sentence(self):
        text = " ".join(["Word"] * 100) + ". " + " ".join(["more"] * 200) + "."
        cut = look.cut_words(text, 120)
        self.assertLessEqual(len(cut.split()), 120)
        self.assertTrue(cut.endswith("."))


class LookTests(unittest.TestCase):
    def setUp(self):
        capture_stdout(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.shots = []
        self.size = (216, 692)  # a small stand-in for the 2160 x 6912 desktop
        self.small = [{**s, "x": s["x"] // 10, "y": s["y"] // 10, "w": s["w"] // 10,
                       "h": s["h"] // 10} for s in SCREENS]

    def capture(self, flag, path):
        self.shots.append(flag)
        h, w = self.size
        cv2.imwrite(str(path), np.full((h, w, 3), 120, np.uint8))

    def make(self, client=None, activity="default", store=None, **kw):
        if activity == "default":
            activity = FakeActivity(screens=self.small)
        self.client = client or FakeClient()
        self.store = store if store is not None else FakeStore()
        n = [0]

        def clock():
            n[0] += 1
            return 1_765_000_000 + n[0]
        return look.Look(self.client, "gemma", root=self.root, activity=activity, store=self.store,
                         capture=self.capture, screens_reader=lambda: self.small, clock=clock, **kw)

    def test_a_look(self):
        result = json.loads(self.make().look("screen"))
        self.assertEqual(self.shots, ["-f"])
        self.assertEqual(result["looked_at"], "the monitor")
        self.assertIn("all green", result["description"])
        call = self.client.calls[0]
        self.assertEqual(call["max_tokens"], 250)
        self.assertEqual(self.client.options["timeout"], 20)
        self.assertEqual(call["reasoning_effort"], "none")
        parts = call["messages"][0]["content"]
        prompt = next(p["text"] for p in parts if p["type"] == "text")
        self.assertIn("mascot", prompt)
        self.assertIn("chat bubbles", prompt)
        self.assertIn("the terminal", prompt)
        url = next(p["image_url"]["url"] for p in parts if p["type"] == "image_url")
        self.assertTrue(url.startswith("data:image/jpeg;base64,"))
        img = cv2.imdecode(np.frombuffer(base64.b64decode(url.split(",", 1)[1]), np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(img.shape[:2], (108, 192))  # the monitor's part, at its own size
        kept = sorted(self.root.glob("*.jpg"))
        self.assertEqual(len(kept), 1)
        self.assertEqual(self.store.added, [("look", kept[0], self.store.added[0][2], False)])
        self.assertIn("the monitor", self.store.added[0][2])
        self.assertEqual(list(self.root.glob("*.png")), [])  # the raw capture is gone

    def test_the_window_and_both_screens(self):
        lk = self.make()
        self.assertEqual(json.loads(lk.look("window"))["looked_at"], "the terminal window")
        self.assertEqual(json.loads(lk.look("screens"))["looked_at"], "both screens")
        self.assertEqual(self.shots, ["-a", "-f"])

    def test_both_screens_are_scaled_to_fit(self):
        self.size = (2160, 6912)
        lk = self.make()
        lk.look("screens")
        url = next(p["image_url"]["url"] for p in self.client.calls[0]["messages"][0]["content"]
                   if p["type"] == "image_url")
        img = cv2.imdecode(np.frombuffer(base64.b64decode(url.split(",", 1)[1]), np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(img.shape[1], 3840)

    def test_without_the_watcher_the_mouse_decides(self):
        result = json.loads(self.make(activity=None).look("screen"))
        self.assertEqual(self.shots, ["-m"])
        self.assertEqual(result["looked_at"], "the screen")

    def test_keeps_the_last_twenty(self):
        lk = self.make()
        for _ in range(25):
            lk.look("screen")
        self.assertEqual(len(list(self.root.glob("*.jpg"))), 20)

    def test_a_long_description_is_cut(self):
        reply = " ".join(f"Sentence number {i} is here." for i in range(80))
        result = json.loads(self.make(client=FakeClient(reply=reply)).look())
        self.assertLessEqual(len(result["description"].split()), 120)

    def test_failures_are_errors_not_exceptions(self):
        result = json.loads(self.make(client=FakeClient(error=TimeoutError("slow"))).look())
        self.assertIn("error", result)
        self.assertEqual(len(list(self.root.glob("*.jpg"))), 1)  # the screenshot is still kept

        def broken(flag, path):
            raise look.LookError("spectacle isn't installed")
        lk = look.Look(FakeClient(), "gemma", root=self.root, capture=broken)
        self.assertIn("error", json.loads(lk.look()))
        self.assertIn("error", json.loads(self.make().look("the fridge")))
        self.assertIn("error", json.loads(self.make(client=FakeClient(reply="  ")).look()))

    def test_a_store_failing_doesnt_lose_the_look(self):
        result = json.loads(self.make(store=FakeStore(fail=True)).look())
        self.assertIn("description", result)


class BuildTests(unittest.TestCase):
    def test_off(self):
        capture_stdout(self)
        self.assertIsNone(look.build(FakeClient(), "gemma", env={"APPY_LOOK": "0"}))
        self.assertIsInstance(look.build(FakeClient(), "gemma", env={}), look.Look)


if __name__ == "__main__":
    unittest.main()
