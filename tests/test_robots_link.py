import json
import socket
import threading
import time
import unittest
import unittest.mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from robots.link import EventPump, RobotLink


class FakeRobot:
    """A robot's /appy API in a thread: records requests, answers from `answers`."""

    def __init__(self):
        self.requests: list[tuple[str, str, dict]] = []
        self.answers: dict[str, object] = {}
        robot = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _answer(self, method):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}") if n else {}
                robot.requests.append((method, self.path, body))
                path = self.path.split("?")[0]
                answer = robot.answers.get(path, {"ok": True})
                if callable(answer):
                    answer = answer(self.path, body)
                status = 200
                if isinstance(answer, tuple):
                    status, answer = answer
                data = json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self._answer("GET")

            def do_POST(self):
                self._answer("POST")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class RobotLinkTests(unittest.TestCase):
    def setUp(self):
        self.robot = FakeRobot()
        self.addCleanup(self.robot.close)
        self.link = RobotLink("Dummy", self.robot.url)

    def test_say_posts_json(self):
        self.robot.answers["/appy/say"] = {"id": 3, "ok": True, "result": "looking for pliers",
                                           "pending": True}
        got = self.link.say("pick up the pliers")
        self.assertEqual(got["id"], 3)
        method, path, body = self.robot.requests[-1]
        self.assertEqual((method, path), ("POST", "/appy/say"))
        self.assertEqual(body, {"text": "pick up the pliers", "need_wake": False,
                                "intent": "tudor_asked"})

    def test_state_and_stop(self):
        self.robot.answers["/appy/state"] = {"live": True}
        self.assertEqual(self.link.state(), {"live": True})
        self.link.stop()
        self.assertEqual(self.robot.requests[-1][:2], ("POST", "/appy/stop"))

    def test_state_keeps_what_he_takes_as_talk(self):
        # QA 13 Dec: an older Dummy acted on command phrases in appy_about lines; his /appy/state says
        # which intents he takes as talk, never as orders
        self.assertEqual(self.link.talk_intents, ())  # not known yet: none
        self.robot.answers["/appy/state"] = {"live": True, "talk_intents": ["appy_tease", "appy_praise", "appy_about"]}
        self.link.state()
        self.assertEqual(self.link.talk_intents, ("appy_tease", "appy_praise", "appy_about"))
        self.robot.answers["/appy/state"] = {"live": True}  # an older Dummy
        self.link.state()
        self.assertEqual(self.link.talk_intents, ())
        self.robot.answers["/appy/state"] = {"live": True, "talk_intents": "appy_about"}  # not a list
        self.link.state()
        self.assertEqual(self.link.talk_intents, ())

    def test_an_http_error_is_an_error_with_the_robots_words(self):
        self.robot.answers["/appy/wake"] = (403, {"ok": False, "result": "Appy only, from this computer"})
        self.assertEqual(self.link.wake(), {"error": "Appy only, from this computer"})

    def test_unreachable_is_an_error(self):
        link = RobotLink("Dummy", f"http://127.0.0.1:{free_port()}", timeout=0.5)
        t0 = time.monotonic()
        self.assertEqual(link.say("up"), {"error": "Dummy isn't answering"})
        self.assertEqual(link.state(), {"error": "Dummy isn't answering"})
        self.assertLess(time.monotonic() - t0, 2.0)

    def test_events_query(self):
        self.robot.answers["/appy/events"] = {"seq": 0, "events": []}
        self.link.events(7, "focus", wait=0)
        path = self.robot.requests[-1][1]
        self.assertIn("since=7", path)
        self.assertIn("mode=focus", path)


class EventPumpTests(unittest.TestCase):
    def setUp(self):
        self.robot = FakeRobot()
        self.addCleanup(self.robot.close)
        self.got: list[dict] = []
        self.pump = EventPump(RobotLink("Dummy", self.robot.url), lambda: "banter",
                              self.got.append, wait=0)

    def test_pump_delivers_in_order(self):
        def feed(path, body):
            since = int(path.split("since=")[1].split("&")[0])
            evs = [{"seq": 1, "kind": "live", "on": True}, {"seq": 2, "kind": "done", "id": 1}]
            return {"seq": 2, "events": [e for e in evs if e["seq"] > since]}
        self.robot.answers["/appy/events"] = feed
        self.assertTrue(self.pump.poll_once())
        self.assertTrue(self.pump.poll_once())
        self.assertEqual([e["seq"] for e in self.got], [1, 2])
        self.assertEqual(self.pump.since, 2)
        self.assertIn("mode=banter", self.robot.requests[-1][1])

    def test_a_restarted_robot_starts_over(self):
        self.pump.since = 40
        self.robot.answers["/appy/events"] = {"seq": 1, "events": [{"seq": 1, "kind": "live"}]}
        self.pump.poll_once()
        self.assertEqual(self.pump.since, 1)
        self.assertEqual(len(self.got), 1)

    def test_a_failing_handler_doesnt_stop_the_pump(self):
        self.robot.answers["/appy/events"] = {"seq": 2, "events": [{"seq": 1}, {"seq": 2}]}
        seen = []

        def handler(ev):
            seen.append(ev["seq"])
            raise RuntimeError("boom")
        self.pump.on_event = handler
        with unittest.mock.patch("builtins.print"):
            self.assertTrue(self.pump.poll_once())
        self.assertEqual(seen, [1, 2])

    def test_what_he_takes_as_talk_is_read_when_he_comes_up(self):
        self.robot.answers["/appy/events"] = {"seq": 0, "events": []}
        self.robot.answers["/appy/state"] = {"talk_intents": ["appy_about"]}
        self.pump.poll_once()
        self.assertEqual(self.pump.link.talk_intents, ("appy_about",))
        self.pump.poll_once()
        self.assertEqual(sum(r[1] == "/appy/state" for r in self.robot.requests), 1)  # once, not every poll
        # gone (perhaps for an update): not known until he's back, then read again
        self.robot.answers["/appy/events"] = (500, {})
        self.pump.poll_once()
        self.assertEqual(self.pump.link.talk_intents, ())
        self.robot.answers["/appy/events"] = {"seq": 0, "events": []}
        self.robot.answers["/appy/state"] = {"live": True}
        self.pump.poll_once()
        self.assertEqual(sum(r[1] == "/appy/state" for r in self.robot.requests), 2)
        self.assertEqual(self.pump.link.talk_intents, ())

    def test_unreachable_marks_down(self):
        pump = EventPump(RobotLink("Dummy", f"http://127.0.0.1:{free_port()}", timeout=0.3),
                         lambda: "banter", self.got.append, wait=0)
        self.assertFalse(pump.poll_once())
        self.assertFalse(pump.up)



if __name__ == "__main__":
    unittest.main()
