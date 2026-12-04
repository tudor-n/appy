import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import numpy as np

import presence
import tools
from compaction import render
from presence import config
from streaming import ExpressionTagParser


class StampTests(unittest.TestCase):
    def tearDown(self):
        tools.reset_mode()

    def test_turn_stamp_carries_the_place(self):
        tools.set_mode("banter")
        self.assertEqual(tools.turn_stamp("10:32 PM", place="at the workbench since 10:20"),
                         "[10:32 PM · BANTER · at the workbench since 10:20]")
        self.assertEqual(tools.turn_stamp("10:32 PM", "Thu 3 Dec 2026", "by the printer/whiteboard since 09:05"),
                         "[10:32 PM · Thu 3 Dec 2026 · BANTER · by the printer/whiteboard since 09:05]")

    def test_turn_stamp_without_a_place_is_unchanged(self):
        tools.set_mode("focus")
        self.assertEqual(tools.turn_stamp("10:32 PM", place=""), "[10:32 PM · FOCUS]")

    def test_a_stamp_with_a_place_is_still_stripped_and_dropped(self):
        stamp = tools.turn_stamp("10:32 PM", "Thu 3 Dec 2026", "at the coding desk since 10:20")
        self.assertEqual(render([{"role": "user", "content": f"{stamp} hi"}]), "User: hi")
        p = ExpressionTagParser()
        out = p.feed(f"{stamp} [happy] Morning, sir.") + p.flush()
        self.assertEqual(out.strip(), "Morning, sir.")


class BuildTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data = Path(self._tmp.name)
        self.queued = []

    def tearDown(self):
        self._tmp.cleanup()

    def build(self, env, **kw):
        with redirect_stdout(io.StringIO()) as out:
            hub = presence.build(lambda s, t: self.queued.append((s, t)), lambda: "banter",
                                 lambda: 600.0, env=env, data=self.data,
                                 models_dir=self.data / "models", **kw)
        return hub, out.getvalue()

    def test_build_without_setup_has_no_cameras(self):
        hub, said = self.build({})
        self.assertIsNone(hub.place_line())
        self.assertTrue(hub.is_present())
        self.assertIn("--setup-presence", said)

    def test_build_with_presence_off_builds_no_cameras(self):
        config.save_door((0.8, 0, 1, 1), self.data / "presence.json")
        config.save_face(np.ones((3, 128), np.float32), self.data / "face.npy")
        hub, said = self.build({"APPY_PRESENCE": "0"})
        self.assertTrue(hub.is_present())
        self.assertIn("APPY_PRESENCE=0", said)

    def test_build_without_models_says_so(self):
        config.save_door((0.8, 0, 1, 1), self.data / "presence.json")
        config.save_face(np.ones((3, 128), np.float32), self.data / "face.npy")
        hub, said = self.build({})
        self.assertIsNone(hub.place_line())
        self.assertIn("models", said)

    def test_a_broken_model_never_crashes_appy(self):
        from tests.test_presence_cameras import fake_sysfs
        config.save_door((0.8, 0, 1, 1), self.data / "presence.json")
        config.save_face(np.ones((3, 128), np.float32), self.data / "face.npy")
        (self.data / "models").mkdir()
        for name in presence.FILES.values():
            (self.data / "models" / name).write_bytes(b"not a model")
        sysfs = fake_sysfs(self.data / "sys", [(0, "Integrated Camera: Integrated C", 0, "1-6", "fixed")])
        hub, said = self.build({}, sysfs=sysfs)
        self.assertTrue(hub.is_present())
        self.assertIsNone(hub.place_line())
        self.assertIn("cameras off", said)
        hub.stop()

    def test_the_hub_can_always_be_stopped(self):
        hub, _ = self.build({})
        hub.stop()


if __name__ == "__main__":
    unittest.main()
