"""bin/appy-request: a Claude Code session asks Tudor for measurements on the tablet. Talks to
a real tablet server on a free loopback port (no Appy, no tablet)."""
import contextlib
import importlib.machinery
import importlib.util
import io
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tablet.hub import Tablet

BIN = Path(__file__).resolve().parent.parent / "bin" / "appy-request"


def load():
    loader = importlib.machinery.SourceFileLoader("appy_request", str(BIN))
    spec = importlib.util.spec_from_loader("appy_request", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class AppyRequestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.port = free_port()
        self.posted = []
        self.tablet = Tablet(Path(self.tmp.name), on_request=self.posted.append, probe=lambda url: False)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(self.tablet.start("127.0.0.1", self.port))

    def tearDown(self):
        self.tablet.stop()
        self.tmp.cleanup()

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.mod.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_is_executable_and_stdlib_only(self):
        self.assertTrue(os.access(BIN, os.X_OK))
        src = BIN.read_text()
        self.assertTrue(src.startswith("#!/usr/bin/env python3"))
        imports = {line.split()[1].split(".")[0] for line in src.splitlines()
                   if line.startswith(("import ", "from "))}
        self.assertLessEqual(imports, {"http", "json", "os", "sys", "time", "__future__"})

    def test_usage(self):
        for argv in ([], ["only a title"], ["-h"], ["--port", "x", "t", "i"]):
            code, _, err = self.run_main(*argv)
            self.assertEqual(code, 2, argv)
            self.assertIn("usage: appy-request", err)

    def test_sends_a_request(self):
        code, out, _ = self.run_main("--port", str(self.port), "Arm geometry", "ArUco ID 3 to arm base",
                                     "Gripper open width")
        self.assertEqual(code, 0)
        self.assertIn("Sent to the workbench tablet", out)
        (req,) = self.tablet.requests.open()
        self.assertEqual(req["title"], "Arm geometry")
        self.assertEqual(req["items"], ["ArUco ID 3 to arm base", "Gripper open width"])
        self.assertEqual(len(self.posted), 1)

    def test_appy_not_running(self):
        code, _, err = self.run_main("--port", str(free_port()), "t", "i")
        self.assertEqual(code, 1)
        self.assertIn("Appy isn't running; nothing was sent.", err)

    def test_a_bad_request_says_why(self):
        code, _, err = self.run_main("--port", str(self.port), "t", "x" * 500)
        self.assertEqual(code, 2)
        self.assertIn("nothing was sent", err)

    def test_wait_prints_the_answer(self):
        def answer():
            for _ in range(100):
                reqs = self.tablet.requests.open()
                if reqs:
                    self.tablet.answer(reqs[0]["id"], {"0": "212 mm"}, "client-0001")
                    return
                time.sleep(0.05)

        threading.Thread(target=answer, daemon=True).start()
        with mock.patch.object(self.mod, "POLL_S", 1), mock.patch.object(self.mod, "WAIT_S", 10):
            code, out, _ = self.run_main("--port", str(self.port), "--wait", "Arm geometry",
                                         "ArUco ID 3 to arm base", "Gripper open width")
        self.assertEqual(code, 0)
        self.assertIn("Measurements: Arm geometry", out)
        self.assertIn("- ArUco ID 3 to arm base: 212 mm", out)
        self.assertIn("(not answered: Gripper open width)", out)

    def test_wait_gives_up(self):
        with mock.patch.object(self.mod, "POLL_S", 0.2), mock.patch.object(self.mod, "WAIT_S", 0.5):
            code, _, err = self.run_main("--port", str(self.port), "--wait", "t", "i")
        self.assertEqual(code, 3)
        self.assertIn("No answer within", err)

    def test_wait_skipped(self):
        def skip():
            for _ in range(100):
                reqs = self.tablet.requests.open()
                if reqs:
                    self.tablet.dismiss_request(reqs[0]["id"])
                    return
                time.sleep(0.05)

        threading.Thread(target=skip, daemon=True).start()
        with mock.patch.object(self.mod, "POLL_S", 1), mock.patch.object(self.mod, "WAIT_S", 10):
            code, _, err = self.run_main("--port", str(self.port), "--wait", "t", "i")
        self.assertEqual(code, 4)
        self.assertIn("skipped", err)

    def test_usage_names_the_bash_timeout(self):
        self.assertIn("600000", self.mod.USAGE)
        self.assertIn("--wait-for", self.mod.USAGE)

    def test_the_id_is_printed_with_how_to_resume(self):
        with mock.patch.object(self.mod, "POLL_S", 0.2), mock.patch.object(self.mod, "WAIT_S", 0.5):
            code, out, err = self.run_main("--port", str(self.port), "--wait", "t", "i")
        self.assertEqual(code, 3)
        (req,) = self.tablet.requests.open()
        self.assertIn(req["id"], out)
        self.assertIn(f"--wait-for {req['id']}", err)

    def test_wait_for_resumes_without_posting_again(self):
        req = self.tablet.post_request("Arm geometry", ["ArUco ID 3 to arm base"], None)
        threading.Timer(0.2, lambda: self.tablet.answer(req["id"], {"0": "212 mm"},
                                                        "client-0002")).start()
        with mock.patch.object(self.mod, "POLL_S", 1), mock.patch.object(self.mod, "WAIT_S", 10):
            code, out, _ = self.run_main("--port", str(self.port), "--wait-for", req["id"])
        self.assertEqual(code, 0)
        self.assertIn("- ArUco ID 3 to arm base: 212 mm", out)
        self.assertEqual(len(self.posted), 1)  # only the post_request above
        # already answered: printed at once
        code, out, _ = self.run_main("--port", str(self.port), "--wait-for", req["id"])
        self.assertEqual(code, 0)
        self.assertIn("212 mm", out)

    def test_wait_for_bad_or_unknown_id(self):
        for argv in (["--wait-for"], ["--wait-for", "../x"], ["--wait-for", "r-1", "extra"]):
            code, _, err = self.run_main("--port", str(self.port), *argv)
            self.assertEqual(code, 2, argv)
            self.assertIn("usage: appy-request", err)
        code, _, err = self.run_main("--port", str(self.port), "--wait-for", "r-nope")
        self.assertEqual(code, 1)
        self.assertIn("r-nope", err)
        code, _, err = self.run_main("--port", str(free_port()), "--wait-for", "r-nope")
        self.assertEqual(code, 1)
        self.assertIn("Appy isn't running", err)

if __name__ == "__main__":
    unittest.main()
