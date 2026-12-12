import threading
import json
import unittest

from robots import Robots, report_text
from robots.fifi import Fifi, OFFLINE


class FakeDummy:
    name = "Dummy"

    def __init__(self):
        self.st = {"live": True, "awake": True, "limp": False, "page_open": True}
        self.said: list[tuple[str, bool]] = []
        self.say_answer = {"id": 4, "ok": True, "result": "looking for pliers", "pending": True}
        self.wake_answer = {"ok": True, "job": 11, "steps": ["live on"]}
        self.bed_answer = {"ok": True, "job": 12}
        self.stopped = 0
        self.events: list[dict] = []
        self.on_bedtime = None
        self.link = type("L", (), {"url": "http://x"})()
        self.cancelled = threading.Event()

    def state(self):
        return self.st

    def wait_idle(self, seconds=0):
        return self.st

    def can_drive(self, st=None):
        st = self.st if st is None else st
        if "error" in st:
            return "Dummy's app isn't running"
        return None if st.get("live") else "Live is off on Dummy"

    def say(self, text, need_wake=False):
        self.said.append((text, need_wake))
        return self.say_answer

    def stop(self):
        self.stopped += 1
        return {"ok": True}

    def wake_up(self):
        return self.wake_answer

    def put_to_bed(self):
        return self.bed_answer

    def on_event(self, ev):
        self.events.append(ev)


def make(mode="banter"):
    box = {"mode": mode}
    turns: list[str] = []
    heard: list[str] = []
    dummy = FakeDummy()
    r = Robots(dummy, Fifi(None), lambda: box["mode"], turns.append, heard.append,
               run=lambda fn: fn())
    return r, dummy, turns, heard, box


class ToolTests(unittest.TestCase):
    def test_dummy_tool_relays_and_reports_when_done(self):
        r, dummy, turns, _, _ = make()
        out = json.loads(r.tool_dummy("pick up the pliers"))
        self.assertTrue(out["ok"])
        self.assertIn("don't say it's done", out["note"])
        self.assertEqual(dummy.said, [("pick up the pliers", False)])
        self.assertEqual(turns, [])
        r.on_dummy_event({"kind": "done", "id": 4, "ok": True, "result": "PICK finished", "held": "pliers"})
        self.assertEqual(len(turns), 1)
        self.assertIn("pick up the pliers", turns[0])
        self.assertIn("holding the pliers", turns[0])

    def test_the_live_gate(self):
        r, dummy, _, _, _ = make()
        dummy.st = {**dummy.st, "live": False}
        self.assertEqual(json.loads(r.tool_dummy("up")), {"error": "Live is off on Dummy"})
        self.assertEqual(dummy.said, [])

    def test_a_refusal_is_an_error(self):
        r, dummy, _, _, _ = make()
        dummy.say_answer = {"id": 5, "ok": False, "result": "refused: already holding pliers"}
        self.assertEqual(json.loads(r.tool_dummy("pick up the pen"))["error"],
                         "Dummy: refused: already holding pliers")

    def test_a_quick_command_is_done_at_once(self):
        r, dummy, turns, _, _ = make()
        dummy.say_answer = {"id": 6, "ok": True, "result": "moved up 20 mm", "pending": False}
        self.assertEqual(json.loads(r.tool_dummy("up")), {"ok": True, "done": "moved up 20 mm"})

    def test_tools_off_in_focus(self):
        r, dummy, _, _, _ = make("focus")
        for out in (r.tool_dummy("up"), r.tool_dummy_power(True), r.tool_fifi("go home")):
            self.assertIn("Focus mode", json.loads(out)["error"])
        self.assertEqual(dummy.said, [])

    def test_wake_reports_when_he_has_stretched(self):
        r, dummy, turns, _, _ = make()
        out = json.loads(r.tool_dummy_power(True))
        self.assertIn("don't say he's awake yet", out["waking"])
        r.on_dummy_event({"kind": "done", "id": 11, "ok": True, "result": "awake"})
        self.assertIn("Dummy is awake", turns[-1])

    def test_wake_failing_at_once_is_the_tool_result(self):
        r, dummy, turns, _, _ = make()
        dummy.wake_answer = {"error": "I couldn't switch the usb outlet on: strip unreachable"}
        self.assertEqual(json.loads(r.tool_dummy_power(True)),
                         {"error": "I couldn't switch the usb outlet on: strip unreachable"})
        self.assertEqual(turns, [])

    def test_already_awake(self):
        r, dummy, _, _, _ = make()
        dummy.wake_answer = {"ok": True, "already": True, "steps": []}
        self.assertIn("already awake", json.loads(r.tool_dummy_power(True))["already"])

    def test_bedtime_reported_by_the_dummy_callback(self):
        r, dummy, turns, _, _ = make()
        self.assertIn("parking", json.loads(r.tool_dummy_power(False))["going"])
        r.on_dummy_event({"kind": "done", "id": 12, "ok": True})
        self.assertEqual(turns, [])  # Dummy.on_event finishes it, then calls on_bedtime
        dummy.on_bedtime(True, "parked, limp, and his power is off")
        self.assertIn("his power is off", turns[-1])

    def test_status_and_fifi(self):
        r, dummy, _, _, _ = make()
        st = json.loads(r.tool_robot_status("dummy"))["dummy"]
        self.assertTrue(st["takes_orders"])
        self.assertEqual(json.loads(r.tool_robot_status("fifi")), {"fifi": OFFLINE})
        self.assertEqual(json.loads(r.tool_fifi("come here")), {"error": OFFLINE})


class ReviewFixTests(unittest.TestCase):
    def test_a_stop_in_the_dummy_tool_goes_out_without_waiting(self):
        r, dummy, _, _, _ = make()
        dummy.wait_idle = lambda seconds=0: self.fail("a stop waited for him")
        self.assertEqual(json.loads(r.tool_dummy("no, stop")), {"ok": True, "done": "stopped"})
        self.assertEqual(dummy.stopped, 1)
        self.assertTrue(dummy.cancelled.is_set())
        self.assertEqual(dummy.said, [])

    def test_still_busy_after_the_wait_is_refused_not_cut_off(self):
        r, dummy, _, _, _ = make()
        dummy.st = {**dummy.st, "busy": True}
        self.assertIn("still busy", json.loads(r.tool_dummy("wave"))["error"])
        self.assertEqual(dummy.said, [])

    def test_outlet_guard_reads_string_false_and_refuses_when_unsure(self):
        r, dummy, _, _, _ = make()
        self.assertIn("drop the arm", r.outlet_guard("dummy", "false"))
        self.assertIsNone(r.outlet_guard("dummy", "true"))
        dummy.st = {"error": "Dummy isn't answering"}
        self.assertIn("can't tell whether he's limp", r.outlet_guard("dummy", False))
        dummy.st = {"limp": True}
        self.assertIsNone(r.outlet_guard("all", False))


class HeardNowTests(unittest.TestCase):
    def test_a_stop_goes_out_the_moment_it_is_heard(self):
        r, dummy, _, _, _ = make()
        self.assertTrue(r.heard_now("Dummy, no, stop!", "voice"))
        self.assertEqual(dummy.stopped, 1)
        self.assertFalse(r.heard_now("Dummy, pick up the pliers", "voice"))
        self.assertEqual(dummy.stopped, 1)

    def test_dummys_mic_hearing_appy_say_stop_is_not_a_stop(self):
        r, dummy, _, _, _ = make()
        r.router.turn_started()
        self.assertFalse(r.heard_now("stop", "dummy_ear"))
        self.assertEqual(dummy.stopped, 0)
        self.assertTrue(r.heard_now("stop", "voice"))


class TalkingTests(unittest.TestCase):
    def test_dummy_is_told_when_appy_talks_in_order(self):
        r, dummy, _, _, _ = make()
        told = []
        done = threading.Event()
        dummy.link.talking = lambda on: (told.append(on), len(told) == 2 and done.set())
        r.pump.up = True
        r.turn_started()
        r.turn_done()
        self.assertTrue(done.wait(2))
        self.assertEqual(told, [True, False])
        self.assertTrue(r.router.quiet_from > r.router.talk_from)  # the router's echo window too

    def test_not_told_while_he_is_away(self):
        r, dummy, _, _, _ = make()
        dummy.link.talking = lambda on: self.fail("told while away")
        r.pump.up = False
        r.turn_started()
        r.turn_done()


class MainWiringSourceTests(unittest.TestCase):
    """main() is one long loop: its robot wiring is checked in the source."""

    def test_stops_are_sent_from_the_ears_and_dummys_mic_cannot_quit(self):
        import inspect
        import main
        src = inspect.getsource(main.main)
        self.assertIn('robots.heard_now(spoken, "voice")', src)
        self.assertIn('robots.heard_now(text, "dummy_ear")', src)
        self.assertIn('source != "dummy_ear"', src)
        self.assertLess(src.index('robots.heard_now(spoken, "voice")'), src.index('turn_queue.put(("voice"'))


class EventTests(unittest.TestCase):
    def test_heard_goes_to_the_queue(self):
        r, _, _, heard, _ = make()
        r.on_dummy_event({"kind": "heard", "text": "Dummy, up"})
        self.assertEqual(heard, ["Dummy, up"])

    def test_done_before_registration_is_claimed(self):
        r, dummy, turns, _, _ = make()
        r.on_dummy_event({"kind": "done", "id": 4, "ok": True, "result": "nodded"})
        self.assertEqual(turns, [])
        r.tool_dummy("nod")
        self.assertEqual(len(turns), 1)

    def test_focus_jobs_report_nothing(self):
        r, dummy, turns, _, box = make()
        r.tool_dummy("pick up the pliers")
        box["mode"] = "focus"
        r.on_dummy_event({"kind": "done", "id": 4, "ok": True, "result": "PICK finished"})
        self.assertEqual(turns, [])

    def test_reports_at_most_one_a_minute_and_only_in_banter(self):
        r, _, turns, _, box = make()
        r.clock = lambda: 1000.0
        r.on_dummy_event({"kind": "report", "did": "turned his back on you", "why": "golden retriever"})
        r.on_dummy_event({"kind": "report", "did": "shook his head"})
        self.assertEqual(len(turns), 1)
        self.assertIn("don't give him another order or tease him again", turns[0])
        box["mode"] = "focus"
        r.clock = lambda: 2000.0
        r.on_dummy_event({"kind": "report", "did": "mocked you"})
        self.assertEqual(len(turns), 1)

    def test_route_stops_at_once(self):
        r, dummy, _, _, _ = make()
        route = r.route("Dummy, stop!", "voice")
        self.assertEqual(route.action, "drop")
        self.assertEqual(dummy.stopped, 1)

    def test_focus_line_to_dummy(self):
        r, dummy, _, _, box = make("focus")
        route = r.route("Dummy, up a bit", "voice")
        r.to_robot(route, "Dummy, up a bit")
        self.assertEqual(dummy.said, [("Dummy, up a bit", True)])

    def test_focus_wake_with_no_app_starts_the_wake_up(self):
        r, dummy, turns, _, _ = make("focus")
        dummy.say_answer = {"error": "Dummy isn't answering"}
        route = r.route("Dummy, wake up", "voice")
        r.to_robot(route, "Dummy, wake up")
        r.on_dummy_event({"kind": "done", "id": 11, "ok": True})
        self.assertIn("Dummy is awake", turns[-1])

    def test_a_slow_wake_up_answers_later(self):
        import threading
        import time
        from unittest import mock
        r, dummy, turns, _, _ = make()
        r.run = lambda fn: threading.Thread(target=fn, daemon=True).start()
        gate = threading.Event()

        def slow():
            gate.wait(2)
            return {"error": "the arm didn't show up within 20 s"}
        dummy.wake_up = slow
        with mock.patch("robots.QUICK_ANSWER_S", 0.05):
            out = json.loads(r.tool_dummy_power(True))
        self.assertIn("waking", out)
        gate.set()
        for _ in range(100):
            if turns:
                break
            time.sleep(0.01)
        self.assertIn("didn't show up", turns[-1])

    def test_report_texts(self):
        self.assertIn("couldn't finish", report_text("do", "up", {"ok": False, "result": "x"}))
        self.assertIn("didn't work", report_text("wake", "", {"ok": False, "result": "x"}))


if __name__ == "__main__":
    unittest.main()
