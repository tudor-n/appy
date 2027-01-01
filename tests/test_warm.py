"""appy_memory/warm.py: Appy's prompt kept in the model's cache (runs on the Mac's Python 3.9 too)."""
from __future__ import annotations

import contextlib
import http.server
import io
import json
import socket
import stat
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from appy_memory.consolidator import Worker
from appy_memory.server import create_app
from appy_memory.vault import Vault
from appy_memory.warm import Cancelled, LMStudio, Warmer

BODY = {"model": "m", "system": "You are Appy.", "tools": [{"type": "function"}]}


class WarmTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "warm.json"
        self.now, self.active, self.loaded, self.sent, self.fail = 10_000.0, 0.0, True, [], None
        self.warmer = self.make()
        quiet = contextlib.redirect_stdout(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def make(self):
        return Warmer(self.path, self.send, lambda: self.loaded, last_activity=lambda: self.active,
                      clock=lambda: self.now)

    def send(self, body, cancelled):
        self.sent.append(body)
        if self.fail:
            raise self.fail

    def test_sends_the_fixed_part_with_one_token(self):
        self.assertTrue(self.warmer.keep(BODY))
        self.warmer.ask()
        self.assertTrue(self.warmer.run_once())
        self.assertEqual(self.sent, [{
            "model": "m", "tools": BODY["tools"], "max_tokens": 1, "reasoning_effort": "none",
            "messages": [{"role": "system", "content": "You are Appy."}, {"role": "user", "content": "."}]}])

    def test_nothing_to_send_yet(self):
        self.warmer.ask()
        self.assertFalse(self.warmer.run_once())

    def test_waits_for_quiet(self):
        self.warmer.keep(BODY)
        self.warmer.ask()
        self.active = self.now - 119
        self.assertFalse(self.warmer.run_once())
        self.now += 1
        self.assertTrue(self.warmer.run_once())
        self.assertFalse(self.warmer.run_once())  # once
        self.assertEqual(len(self.sent), 1)

    def test_after_a_pass_or_every_half_hour(self):
        self.warmer.keep(BODY)  # he has just read it himself
        self.now += 1799
        self.assertFalse(self.warmer.run_once())
        self.now += 1
        self.assertTrue(self.warmer.run_once())
        self.now += 60
        self.assertFalse(self.warmer.run_once())
        self.warmer.ask()
        self.assertTrue(self.warmer.run_once())

    def test_after_the_model_was_away(self):
        self.warmer.keep(BODY)
        self.loaded = False
        self.warmer.ask()
        self.assertFalse(self.warmer.run_once())  # sending it would load the model
        self.assertEqual(self.sent, [])
        self.loaded = True
        self.assertTrue(self.warmer.run_once())
        self.loaded = False
        self.warmer.run_once()
        self.loaded = True
        self.assertTrue(self.warmer.run_once())

    def test_after_the_service_restarted(self):
        self.warmer.keep(BODY)
        self.warmer = self.make()
        self.assertTrue(self.warmer.run_once())

    def test_activity_cancels_it_and_its_still_due(self):
        self.warmer.keep(BODY)
        self.warmer.ask()

        def send(body, cancelled):
            self.warmer.cancel()
            self.assertTrue(cancelled.is_set())
            raise Cancelled()
        self.warmer._send = send
        self.assertFalse(self.warmer.run_once())
        self.warmer._send = self.send
        self.assertTrue(self.warmer.run_once())
        self.warmer.cancel()  # nothing running: nothing happens

    def test_never_two_at_once(self):
        self.warmer.keep(BODY)
        self.warmer.ask()
        second = []

        def send(body, cancelled):
            self.warmer.ask()
            second.append(self.warmer.run_once())
        self.warmer._send = send
        self.assertTrue(self.warmer.run_once())
        self.assertEqual(second, [False])

    def test_a_failure_is_tried_again_and_never_raises(self):
        self.warmer.keep(BODY)
        self.warmer.ask()
        self.fail = RuntimeError("HTTP 500")
        self.assertFalse(self.warmer.run_once())
        self.fail = None
        self.assertFalse(self.warmer.run_once())  # not at once
        self.now += 300
        self.assertTrue(self.warmer.run_once())

    def test_one_private_copy(self):
        self.assertTrue(self.warmer.keep(BODY))
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertFalse(self.warmer.keep(dict(BODY)))
        self.assertTrue(self.warmer.keep({**BODY, "system": "You are Appy 2."}))
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["warm.json"])
        self.assertEqual(json.loads(self.path.read_text())["system"], "You are Appy 2.")

    def test_a_broken_file_is_ignored(self):
        for text in ("{", "[]", '{"model": 1, "system": "", "tools": []}'):
            self.path.write_text(text)
            self.warmer = self.make()
            self.warmer.ask()
            self.assertFalse(self.warmer.run_once(), text)


class HangUpTests(unittest.TestCase):
    def test_it_hangs_up_before_the_server_said_anything(self):
        server = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(server.close)
        gone = threading.Event()

        def serve():
            conn, _ = server.accept()
            with conn:
                conn.settimeout(5)
                while conn.recv(65536):  # reads the request, never answers
                    pass
                gone.set()
        threading.Thread(target=serve, daemon=True).start()
        cancelled = threading.Event()
        threading.Timer(0.3, cancelled.set).start()
        began = time.monotonic()
        with self.assertRaises(Cancelled):
            LMStudio(f"http://127.0.0.1:{server.getsockname()[1]}/v1", "m").send(dict(BODY), cancelled)
        self.assertLess(time.monotonic() - began, 3)
        self.assertTrue(gone.wait(3))

    def test_a_server_thats_away_isnt_loaded(self):
        with socket.create_server(("127.0.0.1", 0)) as s:
            port = s.getsockname()[1]
        self.assertFalse(LMStudio(f"http://127.0.0.1:{port}/v1", "m").loaded())


class AnswerTests(unittest.TestCase):
    def serve(self, status, body):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.server.got = (self.path, self.headers["Authorization"],
                                   json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(status)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args): pass
        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.handle_request, daemon=True).start()
        return server, f"http://127.0.0.1:{server.server_port}/v1"

    def test_the_request_gets_there(self):
        server, url = self.serve(200, b"{}")
        LMStudio(url, "m", api_key="k").send(dict(BODY), threading.Event())
        self.assertEqual(server.got, ("/v1/chat/completions", "Bearer k", BODY))

    def test_a_refusal_is_an_error(self):
        _, url = self.serve(400, b"no")
        with self.assertRaisesRegex(RuntimeError, "HTTP 400"):
            LMStudio(url, "m").send(dict(BODY), threading.Event())


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.cancelled = []
        self.warmer = Warmer(root / "warm.json", lambda *a: None, lambda: True)
        self.warmer.cancel = lambda: self.cancelled.append(1)
        self.app = create_app(Vault(root / "vault").open(), "t", warmer=self.warmer)
        self.http = TestClient(self.app, headers={"Authorization": "Bearer t"})
        quiet = contextlib.redirect_stdout(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def test_it_takes_the_fixed_part_only(self):
        self.assertEqual(TestClient(self.app).post("/warm", json=BODY).status_code, 401)
        self.assertEqual(self.http.post("/warm", json={**BODY, "memory": "x"}).status_code, 422)
        self.assertEqual(self.http.post("/warm", json={**BODY, "system": "x" * 300_000}).status_code, 413)
        self.assertFalse(self.warmer.path.exists())
        self.assertEqual(self.http.post("/warm", json=BODY).json(), {"kept": True})
        self.assertEqual(self.http.post("/warm", json=BODY).json(), {"kept": False})
        self.app.state.warmer = None
        self.assertEqual(self.http.post("/warm", json=BODY).status_code, 404)

    def test_his_start_drops_it(self):
        self.http.post("/activity")
        self.assertEqual(self.cancelled, [1])


class AfterAPassTests(unittest.TestCase):
    def passes(self, ran):
        asked, done = [], threading.Event()

        def run_pending():
            done.set()
            return ran
        worker = Worker(SimpleNamespace(run_pending=run_pending, stale_slugs=lambda: []),
                        on_done=lambda: asked.append(1))
        worker.start()
        worker.kick()
        self.assertTrue(done.wait(3))
        worker.stop()
        return asked

    def test_only_a_pass_that_used_the_model_asks(self):
        self.assertEqual(self.passes([{"session": "a"}]), [1])
        self.assertEqual(self.passes([]), [])


if __name__ == "__main__":
    unittest.main()
