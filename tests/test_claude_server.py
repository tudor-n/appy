import http.client
import json
import socket
import threading
import time
import unittest

from claude_server import guard, serve


class GuardTests(unittest.TestCase):
    def ok(self, **kw):
        args = {"method": "POST", "path": "/api/claude/event", "peer": "127.0.0.1",
                "host": "127.0.0.1:8004", "origin": None, "content_type": "application/json"}
        args.update(kw)
        return guard(**args)

    def test_loopback_json_passes(self):
        self.assertIsNone(self.ok())
        self.assertIsNone(self.ok(host="localhost:8004"))
        self.assertIsNone(self.ok(peer="::1", host="[::1]:8004"))

    def test_refused(self):
        self.assertEqual(self.ok(peer="192.168.0.20")[0], 403)
        self.assertEqual(self.ok(host="evil.example:8004")[0], 403)
        self.assertEqual(self.ok(origin="http://127.0.0.1:8004")[0], 403)
        self.assertEqual(self.ok(content_type="text/plain")[0], 415)
        self.assertEqual(self.ok(method="GET")[0], 405)


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.events, self.usage = [], []

        def on_event(d):
            if d.get("boom"):
                raise ValueError("bad event")
            self.events.append(d)

        self.server = serve(on_event, self.usage.append, port=0)
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def post(self, path, body, ctype="application/json"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        conn.request("POST", path, body=raw, headers={"Content-Type": ctype})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, data

    def test_event_and_usage_reach_their_callbacks(self):
        self.assertEqual(self.post("/api/claude/event", {"session_id": "s"})[0], 200)
        self.assertEqual(self.events, [{"session_id": "s"}])
        self.assertEqual(self.post("/api/claude/usage", {"rate_limits": {}})[0], 200)
        self.assertEqual(self.usage, [{"rate_limits": {}}])

    def test_bad_input(self):
        self.assertEqual(self.post("/api/claude/event", b"{nope")[0], 400)
        self.assertEqual(self.post("/api/claude/event", [1, 2])[0], 400)
        self.assertEqual(self.post("/api/claude/event", {"boom": True})[0], 400)
        self.assertEqual(self.post("/api/claude/event", b"x" * (70 * 1024))[0], 413)
        self.assertEqual(self.post("/api/claude/nope", {})[0], 404)
        self.assertEqual(self.post("/api/claude/event", {}, ctype="text/plain")[0], 415)
        self.assertEqual(self.events, [])

    def raw(self, head: bytes, port=None) -> bytes:
        with socket.create_connection(("127.0.0.1", port or self.port), timeout=3) as s:
            s.sendall(head)
            return s.recv(200)

    def test_a_negative_length_is_refused(self):
        # review (neg.py): read(-1) waited for EOF, past BODY_MAX
        began = time.monotonic()
        resp = self.raw(b"POST /api/claude/event HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                        b"Content-Type: application/json\r\nContent-Length: -1\r\n\r\n")
        self.assertTrue(resp.startswith(b"HTTP/1.0 400"), resp)
        self.assertLess(time.monotonic() - began, 2)
        self.assertEqual(self.events, [])

    def test_a_length_is_required(self):
        resp = self.raw(b"POST /api/claude/event HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                        b"Content-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\n")
        self.assertTrue(resp.startswith(b"HTTP/1.0 411"), resp)

    def test_a_stalled_request_is_dropped(self):
        import claude_server
        self.assertEqual(claude_server.HANDLER_TIMEOUT_S, 5)
        server = serve(self.events.append, self.usage.append, port=0, timeout=0.3)
        try:
            with socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=3) as s:
                s.sendall(b"POST /api/claude/event HTTP/1.1\r\n")  # and never the rest
                began = time.monotonic()
                self.assertEqual(s.recv(200), b"")  # closed by the server
                self.assertLess(time.monotonic() - began, 2)
        finally:
            server.shutdown()
            server.server_close()

    def test_a_failing_callback_is_a_500_and_the_server_lives(self):
        def broken(d):
            raise RuntimeError("x")
        server = serve(broken, broken, port=0)
        try:
            conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
            conn.request("POST", "/api/claude/usage", body=b"{}",
                         headers={"Content-Type": "application/json"})
            self.assertEqual(conn.getresponse().status, 500)
            conn.close()
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(self.post("/api/claude/event", {"session_id": "s"})[0], 200)

    def test_requests_are_handled_concurrently(self):
        threads = [threading.Thread(target=self.post, args=("/api/claude/event", {"n": i}))
                   for i in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(self.events), 5)


if __name__ == "__main__":
    unittest.main()
