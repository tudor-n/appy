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

    def test_state_keeps_whether_live_is_on(self):
        # 14 Dec: Live flapped off with the arm link; Appy holds its lines to him while it's off
        self.assertIsNone(self.link.live)  # not known yet
        self.robot.answers["/appy/state"] = {"live": False}
        self.link.state()
        self.assertIs(self.link.live, False)
        self.robot.answers["/appy/state"] = {"live": True}
        self.link.state()
        self.assertIs(self.link.live, True)
        self.robot.answers["/appy/state"] = {"awake": True}  # doesn't say: not known
        self.link.state()
        self.assertIsNone(self.link.live)

    def test_state_keeps_the_last_answer_for_the_lab_hub(self):
        clock = [50.0]
        link = RobotLink("Dummy", self.robot.url, monotonic=lambda: clock[0])
        self.assertIsNone(link.last_state)
        state = {"live": True, "uptime_s": 120, "arm_link": "usb", "arm_up_s": 30}
        self.robot.answers["/appy/state"] = state
        link.state()
        self.assertEqual(link.last_state, (state, 50.0))
        self.robot.answers["/appy/state"] = (500, {"result": "busy"})
        clock[0] = 60.0
        link.state()  # an error isn't a state: the last one stays
        self.assertEqual(link.last_state, (state, 50.0))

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

    def test_the_poll_says_there_is_an_ear(self):
        self.robot.answers["/appy/events"] = {"seq": 0, "events": []}
        for ear in (True, False):
            self.link.events(7, "focus", wait=0, ear=ear)
            self.assertEqual("ear=1" in self.robot.requests[-1][1], ear)
        self.assertNotIn("ear", self.robot.requests[-1][1])
        ear = [False]
        pump = EventPump(self.link, lambda: "focus", lambda ev: None, wait=0, ear=lambda: ear[0])
        for ear[0] in (True, False):  # asked at each poll
            pump.poll_once()
            polls = [r[1] for r in self.robot.requests if r[1].startswith("/appy/events")]
            self.assertEqual("ear=1" in polls[-1], ear[0])

    def test_say_leaves_follow_up_out_when_unset(self):
        self.link.say("Dummy, up", need_wake=True)  # an old Dummy sees the same body as before
        self.assertEqual(self.robot.requests[-1][2],
                         {"text": "Dummy, up", "need_wake": True, "intent": "tudor_asked"})
        self.link.say("a bit more", follow_up=True)
        self.assertIs(self.robot.requests[-1][2]["follow_up"], True)

    def test_takes_follow_up_is_what_his_state_says(self):
        self.assertFalse(self.link.takes_follow_up)  # not known yet
        for state, takes in [({"follow_up": True}, True), ({"live": True}, False), ({"follow_up": "no"}, False)]:
            self.robot.answers["/appy/state"] = state
            self.link.state()
            self.assertIs(self.link.takes_follow_up, takes, state)


class EventPumpTests(unittest.TestCase):
    def setUp(self):
        self.robot = FakeRobot()
        self.addCleanup(self.robot.close)
        self.got: list[dict] = []
        self.restarts: list[bool] = []
        self.pump = EventPump(RobotLink("Dummy", self.robot.url), lambda: "banter",
                              self.got.append, wait=0, on_restart=lambda: self.restarts.append(True))

    def feed(self, events, boot=None):
        """/appy/events answers from `events` (all past `since`), as the robot does."""
        def answer(path, body):
            since = int(path.split("since=")[1].split("&")[0])
            got = {"seq": max([e["seq"] for e in events], default=0),
                   "events": [e for e in events if e["seq"] > since]}
            return {**got, "boot": boot} if boot else got
        self.robot.answers["/appy/events"] = answer

    def polls(self) -> list[str]:
        """The /appy/events paths asked so far (a pump also reads /appy/state when he comes up)."""
        return [r[1] for r in self.robot.requests if r[1].startswith("/appy/events")]

    def test_pump_delivers_in_order(self):
        self.pump.synced = True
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

    def test_events_that_change_his_state_read_it_again(self):
        # the Lab Hub's DUMMY card shows his arm link from the last state. RobotArmControl's own
        # event shapes: Live switched, the arm link changed (a Dummy that reports its runtime), a
        # wake-up or bedtime finished (a "done" for cmd "wake" / "relax"); nothing else re-reads it
        self.pump.synced = True
        self.pump._state_read = True
        self.robot.answers["/appy/state"] = {"live": False, "arm_link": None}
        cases = [
            ({"kind": "heard", "text": "hi"}, False),
            ({"kind": "report", "text": "wrist at 40"}, False),
            ({"kind": "stopped"}, False),
            ({"kind": "done", "id": 3, "cmd": "wave", "ok": True}, False),
            ({"kind": "live", "on": False, "why": "link_lost"}, True),
            ({"kind": "arm", "link": "wifi"}, True),
            ({"kind": "arm", "link": None}, True),
            ({"kind": "done", "id": 4, "cmd": "wake", "ok": True}, True),
            ({"kind": "done", "id": 5, "cmd": "relax", "ok": True}, True),
        ]
        for seq, (ev, reads) in enumerate(cases, start=1):
            before = len([r for r in self.robot.requests if r[1] == "/appy/state"])
            self.robot.answers["/appy/events"] = {"seq": seq, "events": [{"seq": seq, **ev}]}
            self.pump.poll_once()
            after = len([r for r in self.robot.requests if r[1] == "/appy/state"])
            self.assertEqual(after - before, int(reads), ev)
        self.assertEqual(self.pump.link.last_state[0], {"live": False, "arm_link": None})

    def test_a_robot_that_stops_answering_forgets_its_state(self):
        self.robot.answers["/appy/state"] = {"uptime_s": 5}
        self.pump.link.state()
        self.robot.answers["/appy/events"] = (503, {})
        self.pump.poll_once()
        self.assertIsNone(self.pump.link.last_state)

    def test_a_restarted_robot_starts_over(self):
        self.pump.synced, self.pump.since = True, 40
        self.robot.answers["/appy/events"] = {"seq": 1, "events": [{"seq": 1, "kind": "live"}]}
        self.pump.poll_once()
        self.assertEqual(self.pump.since, 1)
        self.assertEqual(len(self.got), 1)
        self.assertEqual(self.restarts, [True])  # his old job ids mean nothing now

    # a fresh Appy never acts on what the robot heard before it started (13 Dec 23:14: the whole
    # feed of the day came back as new orders, the soldering iron went on)
    BACKLOG = [{"seq": 1, "kind": "heard", "text": "Appy, start up my soldering iron"},
               {"seq": 2, "kind": "heard", "text": "Open up the FIFI project"},
               {"seq": 3, "kind": "heard", "text": "Dummy, roll left"},
               {"seq": 4, "kind": "done", "id": 2, "ok": True},
               {"seq": 5, "kind": "live", "on": True}]

    def test_first_contact_skips_the_backlog(self):
        self.pump.wait = 1.5
        self.feed(self.BACKLOG)
        self.assertTrue(self.pump.poll_once())
        self.assertEqual([e["seq"] for e in self.got], [4])  # a done only claims a job of ours
        self.assertEqual(self.pump.since, 5)
        self.assertIn("wait=0", self.polls()[0])  # a line said meanwhile isn't skipped
        self.assertEqual(self.restarts, [])

    def test_after_first_contact_the_pump_long_polls(self):
        self.pump.wait = 1.5
        events = list(self.BACKLOG)
        self.feed(events)
        self.pump.poll_once()
        events.append({"seq": 6, "kind": "heard", "text": "Appy, what time is it"})
        self.pump.poll_once()
        path = self.polls()[1]
        self.assertIn("wait=1.5", path)
        self.assertIn("since=5", path)
        self.assertEqual([e["seq"] for e in self.got], [4, 6])

    def test_first_contact_after_the_robot_was_down(self):
        self.robot.answers["/appy/events"] = (500, {"ok": False})
        self.assertFalse(self.pump.poll_once())
        self.assertFalse(self.pump.synced)
        self.feed(self.BACKLOG)
        self.assertTrue(self.pump.poll_once())
        self.assertEqual([e["seq"] for e in self.got], [4])
        self.assertEqual(self.pump.since, 5)

    def test_a_new_boot_rereads_from_zero(self):
        # restarted and already past our since (seq 1..4 of the new run would be skipped by seq)
        self.pump.synced, self.pump.boot, self.pump.since = True, "a", 4
        events = [{"seq": n, "kind": "live", "on": True} for n in range(1, 6)]
        self.feed(events, boot="b")
        self.assertTrue(self.pump.poll_once())
        self.assertEqual(self.got, [])
        self.assertEqual(self.pump.since, 0)
        self.assertEqual(self.restarts, [True])
        self.pump.poll_once()
        self.assertIn("since=0", self.polls()[-1])
        self.assertEqual([e["seq"] for e in self.got], [1, 2, 3, 4, 5])
        self.assertEqual(self.restarts, [True])

    def test_same_boot_after_an_outage_delivers_what_came(self):
        self.pump.synced, self.pump.boot, self.pump.since = True, "a", 4
        self.robot.answers["/appy/events"] = (500, {"ok": False})
        self.assertFalse(self.pump.poll_once())
        self.assertTrue(self.pump.synced)
        self.feed([{"seq": 5, "kind": "done", "id": 3, "ok": True},
                   {"seq": 6, "kind": "heard", "text": "Dummy, up"}], boot="a")
        self.pump.poll_once()
        self.assertIn("since=4", self.polls()[-1])
        self.assertEqual([e["seq"] for e in self.got], [5, 6])
        self.assertEqual(self.restarts, [])

    def test_a_robot_with_a_boot_id_first_contact_still_skips(self):
        self.feed(self.BACKLOG, boot="a")
        self.pump.poll_once()
        self.assertEqual([e["seq"] for e in self.got], [4])
        self.assertEqual(self.pump.boot, "a")

    def test_a_robot_without_a_boot_id(self):
        events = list(self.BACKLOG)
        self.feed(events)
        self.pump.poll_once()
        self.assertIsNone(self.pump.boot)
        events.append({"seq": 6, "kind": "heard", "text": "Appy, lights off"})
        self.pump.poll_once()
        self.pump.poll_once()  # nothing new: nothing again
        self.assertEqual([e["seq"] for e in self.got], [4, 6])
        self.assertEqual(self.restarts, [])

    def test_a_failing_handler_doesnt_stop_the_pump(self):
        self.pump.synced = True
        self.robot.answers["/appy/events"] = {"seq": 2, "events": [{"seq": 1}, {"seq": 2}]}
        seen = []

        def handler(ev):
            seen.append(ev["seq"])
            raise RuntimeError("boom")
        self.pump.on_event = handler
        with unittest.mock.patch("builtins.print"):
            self.assertTrue(self.pump.poll_once())
        self.assertEqual(seen, [1, 2])

    def test_a_failing_restart_handler_doesnt_stop_the_pump(self):
        def boom():
            raise RuntimeError("boom")
        self.pump.on_restart = boom
        self.pump.synced, self.pump.since = True, 40
        self.robot.answers["/appy/events"] = {"seq": 1, "events": [{"seq": 1, "kind": "live"}]}
        with unittest.mock.patch("builtins.print"):
            self.assertTrue(self.pump.poll_once())
        self.assertEqual([e["seq"] for e in self.got], [1])
        self.assertEqual(self.pump.since, 1)

    def test_breaks_count_each_time_contact_is_lost(self):
        self.robot.answers["/appy/events"] = (500, {"ok": False})
        self.pump.poll_once()
        self.assertEqual(self.pump.breaks, 0)  # never had contact: nothing lost
        self.feed(self.BACKLOG)
        self.pump.poll_once()
        self.robot.answers["/appy/events"] = (500, {"ok": False})
        self.pump.poll_once()
        self.pump.poll_once()
        self.assertEqual(self.pump.breaks, 1)  # one outage, however many polls fail in it
        self.feed(self.BACKLOG)
        self.pump.poll_once()
        self.robot.answers["/appy/events"] = (500, {"ok": False})
        self.pump.poll_once()
        self.assertEqual(self.pump.breaks, 2)

    def test_a_restart_seen_while_up_is_a_break_too(self):
        # his window closed: the old run answered its last poll, the next answer is the new run's
        self.feed(self.BACKLOG, boot="a")
        self.pump.poll_once()
        self.feed([], boot="b")
        with unittest.mock.patch("builtins.print"):
            self.pump.poll_once()
        self.assertEqual(self.pump.breaks, 1)
        self.robot.answers["/appy/events"] = (500, {"ok": False})
        self.pump.poll_once()  # gone for a while: one break
        self.robot.answers["/appy/events"] = {"seq": 0, "events": []}  # back, seq below since
        self.pump.since = 3
        with unittest.mock.patch("builtins.print"):
            self.pump.poll_once()
        self.assertEqual(self.pump.breaks, 2)  # the failed poll was the break: not counted twice
        self.assertEqual(len(self.restarts), 2)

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

    def test_live_is_not_known_while_he_is_gone(self):
        self.robot.answers["/appy/events"] = {"seq": 0, "events": []}
        self.robot.answers["/appy/state"] = {"live": True}
        self.pump.poll_once()
        self.assertIs(self.pump.link.live, True)
        self.robot.answers["/appy/events"] = (500, {})
        self.pump.poll_once()
        self.assertIsNone(self.pump.link.live)

    def test_a_new_boot_reads_what_he_takes_as_talk_again(self):
        # a quick close and reopen fails no poll: the new run (perhaps updated) is asked afresh
        self.robot.answers["/appy/state"] = {"talk_intents": ["appy_about"]}
        self.feed([], boot="a")
        self.pump.poll_once()
        self.assertEqual(self.pump.link.talk_intents, ("appy_about",))
        self.robot.answers["/appy/state"] = {"talk_intents": []}
        self.feed([], boot="b")
        with unittest.mock.patch("builtins.print"):
            self.pump.poll_once()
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
