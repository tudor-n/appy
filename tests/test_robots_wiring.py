import threading
import inspect
import io
import json
import unittest
import unittest.mock

from robots import LIVE_LOST_GAP_S, Robots, report_text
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
        self.link = type("L", (), {"url": "http://x", "takes_follow_up": False})()
        self.follow_ups: list[str] = []  # the ones of `said` sent as a follow-up
        self.cancelled = threading.Event()
        self.forgot = 0

    def state(self):
        return self.st

    def wait_idle(self, seconds=0):
        return self.st

    def can_drive(self, st=None):
        st = self.st if st is None else st
        if "error" in st:
            return "Dummy's app isn't running"
        return None if st.get("live") else "Live is off on Dummy"

    def say(self, text, need_wake=False, follow_up=False):
        self.said.append((text, need_wake))
        if follow_up:
            self.follow_ups.append(text)
        return self.say_answer

    def stop(self):
        self.stopped += 1
        return {"ok": True}

    def wake_up(self):
        return self.wake_answer

    def put_to_bed(self, tudor_says_parked=False):
        self.bed_word = tudor_says_parked
        return self.bed_answer

    def on_event(self, ev):
        self.events.append(ev)

    def forget_jobs(self, breaks=0):
        self.forgot += 1
        return False


DOWN_STATE = {"error": "Dummy isn't answering"}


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
        got = json.loads(r.tool_dummy("up"))
        self.assertEqual(got["error"], "Live is off on Dummy")
        self.assertIn("Offer to wake Dummy up", got["note"])
        self.assertEqual(dummy.said, [])

    def test_two_orders_in_one(self):
        r, dummy, _, _, _ = make()
        dummy.say = lambda text, **kw: {"ok": False, "kind": "unknown", "result": "DUMMY doesn't know that command"}
        self.assertIn("one order at a time", json.loads(r.tool_dummy("pick up the pen and then put it down"))["error"])
        self.assertIn("one order at a time", json.loads(r.tool_dummy("wave, drop it"))["error"])
        for one in ("juggle", "juggle, please", "juggle, Dummy"):
            self.assertIn("doesn't know", json.loads(r.tool_dummy(one))["error"], one)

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

    def test_the_hubs_wake_runs_to_the_end_and_reports_like_the_tool(self):
        r, dummy, turns, _, box = make("focus")  # a tap is Tudor's hand: focus doesn't stop it
        self.assertEqual(r.wake_for_hub(), {"ok": True, "job": 11, "steps": ["live on"]})
        r.on_dummy_event({"kind": "done", "id": 11, "ok": True, "result": "awake"})
        self.assertIn("Dummy is awake", turns[-1])
        dummy.wake_answer = {"error": "Dummy's app didn't come up within 90 s"}
        self.assertEqual(r.wake_for_hub()["error"], "Dummy's app didn't come up within 90 s")
        self.assertIn("90 s", turns[-1])

    def test_the_hubs_wake_says_nothing_when_he_was_up_or_it_was_busy(self):
        r, dummy, turns, _, _ = make()
        dummy.wake_answer = {"ok": True, "already": True, "steps": []}
        self.assertTrue(r.wake_for_hub()["already"])
        dummy.wake_answer = {"error": "I'm already waking him up or putting him to bed"}
        self.assertTrue(r.wake_for_hub()["busy"])
        self.assertEqual(turns, [])
        self.assertFalse(r.dummy_busy())  # no lock: not busy
        dummy.lock = threading.Lock()
        with dummy.lock:
            self.assertTrue(r.dummy_busy())
        self.assertFalse(r.dummy_busy())

    def test_the_hubs_wake_never_raises(self):
        r, dummy, turns, _, _ = make()
        dummy.wake_up = lambda: 1 / 0
        self.assertEqual(r.wake_for_hub(), {"error": "ZeroDivisionError: division by zero"})
        r.dummy = None
        self.assertEqual(r.wake_for_hub(), {"error": "Dummy isn't set up."})

    def test_tudors_word_that_hes_parked_reaches_the_bedtime(self):
        r, dummy, _, _, _ = make()
        r.turn_started("he's not running, he's parked. cut his power off", "text")
        r.tool_dummy_power(False)
        self.assertFalse(dummy.bed_word)
        r.tool_dummy_power(False, tudor_says_parked="true")  # a string, as a model may send it
        self.assertTrue(dummy.bed_word)
        r.tool_dummy_power(False, tudor_says_parked="false")
        self.assertFalse(dummy.bed_word)

    def test_the_model_cant_say_hes_parked_for_tudor(self):
        # 16 Dec replay (real Gemma): "you can turn him off for now" got tudor_says_parked=true 3/4
        r, dummy, _, _, _ = make()
        for text, source in [("usbs not plugged in, you can turn him off for now", "text"),
                             ("he isn't parked yet, turn him off", "voice"),
                             ("he's not limp", "text"),
                             ("he's parked", "robot"),  # Dummy's report, not Tudor
                             ("", "")]:
            r.turn_started(text, source)
            dummy.bed_word = None
            r.tool_dummy_power(False, tudor_says_parked=True)
            self.assertFalse(dummy.bed_word, text)
        for text in ["he's parked, cut it", "he's limp", "he is resting, kill his power",
                     "he's not running, he's parked. cut his power off"]:
            r.turn_started(text, "voice")
            r.tool_dummy_power(False, tudor_says_parked=True)
            self.assertTrue(dummy.bed_word, text)

    def test_a_refused_word_says_why(self):
        r, dummy, _, _, _ = make()
        dummy.bed_answer = {"error": "Nothing was switched: his outlet is still on."}
        r.turn_started("turn him off", "text")
        err = json.loads(r.tool_dummy_power(False, tudor_says_parked=True))["error"]
        self.assertIn("his outlet is still on", err)
        self.assertIn("only counts when Tudor himself says", err)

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


class LostArmWiringTests(unittest.TestCase):
    """Live 13 Dec: the wake's "done" said awake while his state said arm "lost"; Appy said
    "Dummy's awake"."""

    def test_a_wake_done_with_the_arm_lost_isnt_reported_awake(self):
        r, dummy, turns, _, _ = make()
        r.tool_dummy_power(True)
        dummy.st = {**dummy.st, "arm": "lost"}
        r.on_dummy_event({"kind": "done", "id": 11, "ok": True, "result": "awake, at his perch, stretched"})
        self.assertNotIn("Dummy is awake", turns[-1])
        self.assertIn("didn't work", turns[-1])
        self.assertIn("arm", turns[-1])

    def test_a_wake_done_with_the_arm_up_is_awake(self):
        r, dummy, turns, _, _ = make()
        r.tool_dummy_power(True)
        dummy.st = {**dummy.st, "arm": "up"}
        r.on_dummy_event({"kind": "done", "id": 11, "ok": True, "result": "awake"})
        self.assertIn("Dummy is awake", turns[-1])

    def test_status_with_the_arm_lost_isnt_awake(self):
        r, dummy, _, _, _ = make()
        dummy.st = {**dummy.st, "arm": "lost"}
        st = json.loads(r.tool_robot_status("dummy"))["dummy"]
        self.assertFalse(st["awake"])
        self.assertFalse(st["takes_orders"])
        self.assertEqual(st["arm"], "not connected")
        self.assertIn("wake", st["note"])


class ReviewFixTests(unittest.TestCase):
    def test_a_stop_in_the_dummy_tool_goes_out_without_waiting(self):
        r, dummy, _, _, _ = make()
        dummy.wait_idle = lambda seconds=0: self.fail("a stop waited for him")
        self.assertEqual(json.loads(r.tool_dummy("no, stop")), {"ok": True, "done": "stopped"})
        self.assertEqual(dummy.stopped, 1)
        self.assertTrue(dummy.cancelled.is_set())
        self.assertEqual(dummy.said, [])

    def test_a_stop_with_a_scold_goes_out_without_waiting(self):
        # QA 13 Dec (e2e): dummy("stop, bad boy") waited for the dance to finish, then was unknown
        r, dummy, _, _, _ = make()
        dummy.wait_idle = lambda seconds=0: self.fail("a stop waited for him")
        for say in ["stop, bad boy", "stop thanks", "stop, good boy", "stop, you idiot", "stop you stupid robot",
                    "stop, well done"]:
            self.assertEqual(json.loads(r.tool_dummy(say)), {"ok": True, "done": "stopped"}, say)
        self.assertEqual(dummy.said, [])
        self.assertTrue(r.heard_now("dummy stop, bad boy", "voice"))

    def test_a_cheer_while_he_is_busy_still_reaches_him(self):
        # QA 13 Dec (sim): "good boy" mid-job waited for it, then was refused as "still busy"
        r, dummy, turns, _, _ = make()
        dummy.st = {**dummy.st, "busy": True}
        dummy.wait_idle = lambda seconds=0: self.fail("a cheer waited for his job")
        dummy.say_answer = {"id": 7, "ok": False, "kind": "command", "cmd": "praise",
                            "result": "didn't dance: a pick is running"}
        out = json.loads(r.tool_dummy("good boy"))
        self.assertTrue(out["ok"], out)
        self.assertIn("a pick is running", out["heard"])
        self.assertEqual(dummy.said, [("good boy", False)])

    def test_a_cheer_is_no_job_of_tudors(self):
        # QA 13 Dec (sim): "good boy" came back as "Dummy finished what Tudor asked (good boy)", a
        # second line from Appy for every thank-you
        r, dummy, turns, _, _ = make()
        dummy.say_answer = {"id": 8, "ok": True, "kind": "command", "cmd": "praise", "result": "perked up",
                            "pending": True}
        self.assertEqual(json.loads(r.tool_dummy("Thank you!")), {"ok": True, "done": "perked up"})
        r.on_dummy_event({"kind": "done", "id": 8, "ok": True, "result": "perked up"})
        self.assertEqual(turns, [])
        self.assertEqual(r.jobs, {})

    def test_the_models_wording_goes_as_he_knows_it(self):
        # QA 13 Dec (live Gemma): dummy("you did great") was unknown to him; an order with a thanks
        # on it lost the order
        r, dummy, _, _, _ = make()
        dummy.say_answer = {"id": 9, "ok": True, "result": "perked up", "pending": False}
        r.tool_dummy("you did great")
        r.tool_dummy("pick up the pliers, thanks")
        self.assertEqual([s for s, _ in dummy.said], ["good job", "pick up the pliers"])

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
        unsure = r.outlet_guard("dummy", False)
        self.assertIn("can't tell whether he's limp", unsure)
        # 16 Dec: refused three times, the model said it had cut him; say what's true, and the way out
        self.assertIn("his outlet is still on", unsure)
        self.assertIn("tudor_says_parked=true", unsure)
        dummy.st = {"limp": True}
        self.assertIsNone(r.outlet_guard("all", False))

    def test_outlet_guard_takes_tudors_word_only_with_the_app_closed(self):
        # 16 Dec replay: told "he's parked", Gemma went for the strip and stopped at the refusal
        r, dummy, _, _, _ = make()
        r.turn_started("he's not running, he's parked. cut his power off", "text")
        dummy.st = {"error": "Dummy isn't answering"}
        self.assertIsNone(r.outlet_guard("dummy", False))
        dummy.st = {"live": True, "awake": True, "limp": False}  # his app sees him holding
        self.assertIn("drop the arm", r.outlet_guard("dummy", False))
        dummy.st = {"error": "Dummy isn't answering"}
        r.turn_started("cut his power off", "text")
        self.assertIn("still on", r.outlet_guard("dummy", False))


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


class Line(str):
    """A line from the ear, with when he began saying it (hearing.Heard, without its imports)."""
    began = None


def said(text, began):
    line = Line(text)
    line.began = began
    return line


class SaidBeforeAStopTests(unittest.TestCase):
    """A stop skips the turn queue; a line said before it, still waiting there, never moves a robot
    after it."""

    def setUp(self):
        self.r, self.dummy, _, _, self.box = make("focus")
        self.now = 100.0
        self.r.clock = self.r.router.clock = lambda: self.now
        self.fifi_said = []
        self.r.fifi.takes_orders = True  # as she will with /appy/say
        self.r.fifi.link = type("L", (), {
            "say": lambda _, text, **kw: self.fifi_said.append(text) or {"ok": True},
            "stop": lambda _: {"ok": True}})()

    def send(self, text, began, heard, now):
        """As main does with a line taken off the queue at `now`."""
        self.now = now
        with unittest.mock.patch("builtins.print") as printed:
            self.r.to_robot(self.r.route(text, "voice", heard, began), text, heard, began)
        self.printed = " ".join(str(c.args[0]) for c in printed.call_args_list)

    def stop(self, text, began, heard):
        self.now = heard
        self.assertTrue(self.r.heard_now(said(text, began), "voice"))

    def test_a_line_said_before_the_stop_is_dropped(self):
        for stop in ("Dummy, stop!", "stop", "everyone stop"):
            self.setUp()
            self.stop(stop, 105.0, 106.0)
            self.send("Dummy, up", 100.0, 106.5, 107.0)  # transcribed after it, even
            self.assertEqual(self.dummy.said, [], stop)
            self.assertIn("Dummy, up", self.printed)
            self.assertIn("stop", self.printed)

    def test_a_line_said_after_the_stop_goes(self):
        self.stop("Dummy, stop!", 105.0, 107.0)
        self.send("Dummy, up", 106.2, 107.5, 107.6)  # begun while the stop was still transcribed
        self.assertEqual(self.dummy.said, [("Dummy, up", True)])

    def test_a_bare_stop_coming_off_the_queue_is_no_new_stop(self):
        self.stop("stop", 105.0, 106.0)
        self.now = 109.0
        self.r.route("stop", "voice", 106.0, 105.0)
        self.assertEqual(self.dummy.stopped, 2)  # sent again: fine
        self.send("Dummy, up", 107.0, 108.0, 109.1)
        self.assertEqual(self.dummy.said, [("Dummy, up", True)])

    def test_a_stop_for_one_robot_leaves_the_others_line(self):
        self.stop("Dummy, stop!", 105.0, 106.0)
        self.send("fifi, come here", 104.0, 105.5, 106.5)
        self.assertEqual(self.fifi_said, ["fifi, come here"])
        self.stop("stop", 108.0, 109.0)
        self.send("fifi, come here", 107.0, 108.5, 109.5)
        self.assertEqual(self.fifi_said, ["fifi, come here"])

    def test_an_older_stop_doesnt_take_back_a_newer_one(self):
        self.stop("Dummy, stop!", 105.0, 106.0)
        self.r.stop(["dummy"], 101.0)
        self.send("Dummy, up", 103.0, 106.5, 107.0)
        self.assertEqual(self.dummy.said, [])

    def test_a_line_that_waited_too_long_is_dropped(self):
        self.send("Dummy, up", 100.0, 102.0, 117.0)  # behind a long turn
        self.assertEqual(self.dummy.said, [])
        self.assertIn("Dummy, up", self.printed)
        self.assertIn("15 s", self.printed)

    def test_a_slow_whisper_is_not_waiting(self):
        self.send("Dummy, up", 100.0, 109.0, 109.1)  # a long line, and seconds of transcribing
        self.assertEqual(self.dummy.said, [("Dummy, up", True)])

    def test_waiting_for_the_line_before_it_is_not_too_long(self):
        from robots.link import TIMEOUT_S
        self.send("Dummy, up", 100.0, 101.0, 101.0 + TIMEOUT_S + 0.5)  # a robot that didn't answer
        self.assertEqual(self.dummy.said, [("Dummy, up", True)])

    def test_a_dropped_wake_up_wakes_nobody(self):
        self.dummy.say_answer = {"error": "Dummy isn't answering"}
        self.stop("stop", 105.0, 106.0)
        with unittest.mock.patch.object(self.r, "_start_wake") as wake:
            self.send("Dummy, wake up", 100.0, 101.0, 107.0)
        wake.assert_not_called()

    # ---------- a stop only Dummy heard: his own ear, or STOP on his page ----------
    def dummy_stopped(self, now, **ev):
        self.now = now
        self.r.on_dummy_event({"kind": "stopped", "by": "dummy", **ev})

    def test_a_stop_dummy_heard_drops_a_waiting_line(self):
        for ev in ({"ago": 1.5}, {"by": "page", "ago": 0.0}, {}):  # {}: a Dummy that doesn't say how long ago
            self.setUp()
            self.dummy_stopped(106.0, **ev)
            self.assertEqual(self.dummy.stopped, 0)  # he has stopped: nothing goes back
            self.assertTrue(self.dummy.cancelled.is_set())  # nor does a wake-up go on
            self.send("fifi, come here", 103.0, 105.5, 106.4)
            self.assertEqual(self.fifi_said, ["fifi, come here"])  # it was Dummy's stop
            self.send("Dummy, up", 103.0, 105.5, 106.5)
            self.assertEqual(self.dummy.said, [], ev)

    def test_a_line_right_after_a_stop_dummy_heard_goes(self):
        self.dummy_stopped(106.0, ago=1.5)  # said at 104.5
        self.send("Dummy, up", 105.2, 106.5, 106.6)
        self.assertEqual(self.dummy.said, [("Dummy, up", True)])

    def test_appys_own_stop_coming_back_is_no_new_one(self):
        self.stop("Dummy, stop!", 100.0, 101.0)
        self.dummy_stopped(103.0, by="appy")
        self.send("Dummy, up", 101.5, 103.0, 103.1)
        self.assertEqual(self.dummy.said, [("Dummy, up", True)])

    def test_a_stop_dummy_heard_drops_what_the_model_asks(self):
        self.box["mode"] = "banter"
        self.now = 101.0
        self.r.turn_started("tell dummy to go up", "voice", 100.0)
        self.dummy_stopped(106.0, ago=1.0)
        self.assertIn("said stop", json.loads(self.r.tool_dummy("up"))["error"])
        self.r.turn_started("tell dummy to go up", "voice", 105.5)  # asked right after it
        self.assertTrue(json.loads(self.r.tool_dummy("up"))["ok"])
        self.assertEqual(self.dummy.said, [("up", False)])

    def test_a_stop_dummy_heard_while_the_request_waits_for_him(self):
        self.box["mode"] = "banter"
        self.r.turn_started("tell dummy to go up", "voice", 100.0)

        def wait_idle(seconds=0):
            self.dummy_stopped(105.0, by="page", ago=0.0)
            return self.dummy.st
        self.dummy.wait_idle = wait_idle
        self.assertIn("said stop", json.loads(self.r.tool_dummy("up"))["error"])
        self.assertEqual(self.dummy.said, [])

    def test_a_stop_while_he_is_asked_to_wake_wakes_nobody(self):
        for stopped in (False, True):
            self.setUp()

            def say(text, **kw):  # his app isn't there: up to 3 s before that's known
                if stopped:
                    self.stop("Dummy, stop!", 102.0, 103.0)
                return {"error": "Dummy isn't answering"}
            self.dummy.say = say
            with unittest.mock.patch.object(self.r, "_start_wake") as wake:
                self.send("Dummy, wake up", 100.0, 101.0, 101.1)
            self.assertEqual(wake.called, not stopped)

    # ---------- banter: what Appy's model asks for in a turn of his ----------
    def test_a_request_from_a_line_said_before_a_stop_is_dropped(self):
        self.box["mode"] = "banter"
        for call in (lambda: self.r.tool_dummy("up"), lambda: self.r.tool_dummy_power(True),
                     lambda: self.r.tool_dummy_power(False), lambda: self.r.tool_fifi("come here")):
            self.now = 110.0
            self.r.turn_started("tell them", "voice", 100.0)
            self.stop("stop", 105.0, 106.0)  # before this turn, or while the model is still thinking
            with unittest.mock.patch.object(self.r, "_start_wake") as wake, \
                    unittest.mock.patch.object(self.dummy, "put_to_bed") as bed:
                self.assertIn("said stop", json.loads(call())["error"])
            wake.assert_not_called()
            bed.assert_not_called()
        self.assertEqual((self.dummy.said, self.fifi_said), ([], []))

    def test_a_stop_while_the_request_waits_for_him_drops_it(self):
        self.box["mode"] = "banter"
        self.r.turn_started("tell dummy to go up", "voice", 100.0)

        def wait_idle(seconds=0):
            self.stop("stop", 105.0, 106.0)
            return self.dummy.st
        self.dummy.wait_idle = wait_idle
        self.assertIn("said stop", json.loads(self.r.tool_dummy("up"))["error"])
        self.assertEqual(self.dummy.said, [])

    def test_stop_and_then_wave_in_one_turn_still_waves(self):
        self.box["mode"] = "banter"
        self.now = 102.0
        self.r.turn_started("tell dummy to stop, then to wave", "voice", 100.0)
        self.r.tool_dummy("stop")
        self.r.tool_dummy("wave")
        self.assertEqual((self.dummy.stopped, self.dummy.said), (1, [("wave", False)]))

    def test_a_request_said_after_the_stop_goes(self):
        self.box["mode"] = "banter"
        self.stop("stop", 100.0, 101.0)
        self.now = 104.0
        self.r.turn_started("tell dummy to wave", "voice", 102.0)
        self.r.tool_dummy("wave")
        self.assertEqual(self.dummy.said, [("wave", False)])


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


class FakeLink:
    url = "http://x"

    def __init__(self):
        self.said, self.places = [], []
        self.talk_intents = ("appy_tease", "appy_praise", "appy_about")
        self.live = None  # not known (RobotLink.live)

    def say(self, text, need_wake=False, intent="tudor_asked"):
        self.said.append((text, intent))
        return {"ok": True}

    def presence(self, body):
        self.places.append(body)
        return {"ok": True}

    def talking(self, on):
        return {"ok": True}


def make_with_link(mode="banter"):
    r, dummy, turns, heard, box = make(mode)
    dummy.link = FakeLink()
    r.pump.up = True
    return r, dummy, turns, box


class BanterWiringTests(unittest.TestCase):
    def test_a_dig_goes_to_dummy_after_the_reply(self):
        r, dummy, _, _ = make_with_link()
        r.turn_started("how's dummy", "voice")
        r.turn_done("Dummy? Still an overeager puppy, sir.")
        self.assertEqual(dummy.link.said, [("Dummy? Still an overeager puppy, sir.", "appy_tease")])

    def test_a_dig_that_says_he_in_a_turn_about_dummy_goes_too(self):
        # live 13 Dec: "Dummy, you're a good boy" got "He's definitely more of a high-maintenance pet
        # ... an overeager puppy" and Dummy never heard it (no name in it)
        r, dummy, _, _ = make_with_link()
        r.turn_started("Dummy, you're a good boy.", "voice")
        line = "He's definitely more of a high-maintenance pet, sir. An overeager puppy."
        r.turn_done(line)
        self.assertEqual(dummy.link.said, [(line, "appy_tease")])
        r.turn_started("what's the weather", "voice")
        r.turn_done("Sunny, sir. Unlike that overeager puppy's mood.")  # not a turn about him, no name
        self.assertEqual(len(dummy.link.said), 1)

    def test_appy_about_only_to_a_dummy_who_takes_it_as_talk(self):
        # QA 13 Dec (e2e, Dummy master): "Dummy's up." / "Dummy, home." as appy_about moved the arm
        r, dummy, _, _ = make_with_link()
        dummy.link.talk_intents = ()  # an older Dummy: his /appy/state names none
        r.turn_started("how's dummy", "voice")
        r.turn_done("Dummy's up, sir.")
        r.turn_started("how's dummy", "voice")
        r.turn_done("Dummy? Still an overeager puppy, sir.")  # digs go as before
        self.assertEqual(dummy.link.said, [("Dummy? Still an overeager puppy, sir.", "appy_tease")])
        dummy.link.talk_intents = ("appy_tease", "appy_praise", "appy_about")
        r.turn_started("how's dummy", "voice")
        r.turn_done("Dummy's up, sir.")
        self.assertEqual(dummy.link.said[-1], ("Dummy's up, sir.", "appy_about"))

    def test_two_reports_that_read_the_same_are_both_answered_quietly(self):
        # QA 13 Dec: report_turns was a set: the answer to the second same-text report went to Dummy
        r, dummy, turns, _ = make_with_link()
        r.report_gap = 0
        ev = {"kind": "report", "did": "tilted his head at you", "at": "appy", "mood": {}}
        r.on_dummy_event(dict(ev))
        r.on_dummy_event(dict(ev))
        self.assertEqual(len(turns), 2)
        for t in turns:
            r.turn_started(t, "robot")
            r.turn_done("Nice one, Dummy.")
        self.assertEqual(dummy.link.said, [])
        self.assertFalse(r.report_turns)

    def test_a_job_report_turn_sends_no_plain_talk(self):
        r, dummy, _, _ = make_with_link()
        r.turn_started("[robot] Dummy finished what Tudor asked (put it down): done.", "robot")
        r.turn_done("Dummy put it down, sir.")
        self.assertEqual(dummy.link.said, [])

    def test_never_in_focus_and_never_answering_a_report(self):
        r, dummy, turns, box = make_with_link("focus")
        r.turn_started("how's dummy", "voice")
        r.turn_done("Dummy? Still an overeager puppy, sir.")
        box["mode"] = "banter"
        r.on_dummy_event({"kind": "report", "did": "turned his back on you", "why": "you called him a puppy",
                          "at": "appy", "mood": {"grudge": 0.8}})
        self.assertEqual(len(turns), 1)
        r.turn_started(turns[0], "robot")
        r.turn_done("Dummy, you big puppy, turn around.")
        self.assertEqual(dummy.link.said, [])
        self.assertIn("Don't tease", r.hint("dummy", "voice"))  # 2 min after a report

    def test_an_order_of_tudors_is_not_also_appys_own(self):
        r, dummy, _, _ = make_with_link()
        r.turn_started("tell dummy to wave", "voice")
        r.tool_dummy("wave")
        r.turn_done("On it, sir. Dummy, give us a wave, good boy.")
        self.assertEqual(dummy.link.said, [])  # Tudor's request's turn: no wave, dig or praise of Appy's on top

    def test_the_hint_only_on_turns_about_dummy_while_he_is_there(self):
        r, dummy, _, box = make_with_link()
        self.assertIn("overeager puppy", r.hint("is dummy awake", "voice"))
        self.assertIn("overeager puppy", r.hint("[robot] Dummy finished", "robot"))
        self.assertEqual(r.hint("what's the weather", "voice"), "")
        self.assertEqual(r.hint("my regression needs a dummy variable", "text"), "")  # the common word
        # QA 12 Dec: Appy's own openers and news lines that name Dummy got the banter framing
        for source in ("proactive", "startup", "presence", "whiteboard", "tablet"):
            self.assertEqual(r.hint("[presence] Switched on at the workbench: Dummy and the USB ports.",
                                    source), "", source)
        self.assertIn("overeager puppy", r.hint("tell dummy to wave", "text"))
        r.pump.up = False
        self.assertEqual(r.hint("is dummy awake", "voice"), "")
        r.pump.up, box["mode"] = True, "focus"
        self.assertEqual(r.hint("is dummy awake", "voice"), "")

    def test_report_text_reads_his_mood(self):
        text = report_text("report", "", {"did": "turned his back on you", "why": "a puppy joke", "at": "appy",
                                          "mood": {"grudge": 0.7, "score": -0.5, "energy": 0.2},
                                          "ok": False})
        self.assertNotIn("you at you", text)  # QA 13 Dec: his "did" already says who
        for part in ["turned his back on you (a puppy joke", "still sulking", "upset him", "sleepy",
                     "say nothing about it working", "don't give him another order or tease him"]:
            self.assertIn(part, text)
        plain = report_text("report", "", {"did": "nodded", "at": "tudor", "mood": {"energy": 0.9}})
        self.assertNotIn("sleepy", plain)
        self.assertIn("nodded at Tudor", plain)


class PresenceWiringTests(unittest.TestCase):
    def test_moves_go_to_dummy_without_waiting_and_only_while_he_is_there(self):
        r, dummy, _, _ = make_with_link()
        r.place_changed("workbench", True, 3600.04)
        for _ in range(100):
            if dummy.link.places:
                break
            threading.Event().wait(0.01)
        body = dummy.link.places[0]
        self.assertEqual({k: body[k] for k in ("place", "first_today", "away_s")},
                         {"place": "workbench", "first_today": True, "away_s": 3600.0})
        r.pump.up = False
        r.place_changed("out")
        threading.Event().wait(0.05)
        self.assertEqual(len(dummy.link.places), 1)


class MainWiringSourceTests(unittest.TestCase):
    """main() is one long loop: its robot wiring is checked in the source."""

    def test_stops_are_sent_from_the_ears_and_dummys_mic_cannot_quit(self):
        import inspect
        import main
        src = inspect.getsource(main.main)
        self.assertIn('sort_heard(spoken, own_words, robots.heard_now, only_stop)', src)
        self.assertIn('robots.heard_now(text, "dummy_ear")', src)
        self.assertFalse(main.says_quit("quit", "dummy_ear", False))
        self.assertLess(src.index('sort_heard(spoken, own_words, robots.heard_now, only_stop)'), src.index('turn_queue.put(("voice"'))

    def test_a_spoken_quit(self):
        from main import says_quit
        # (line, focus, before the routing, after it)
        for text, focus, before, after in [
                ("quit", False, True, True), ("Exit.", False, True, True),  # banter: as it always was
                ("Appy, quit", False, False, False), ("quit, Appy", False, False, False),
                ("Appy, quit", True, True, True), ("quit, Appy", True, True, True),
                ("Hey Appy, shutdown!", True, True, True),
                ("quit", True, False, True),  # focus, no name: only once it's his turn
                ("Dummy, quit", True, False, False), ("Appy, quit the music", True, False, False),
                ("quit it", True, False, False), ("Appy", True, False, False)]:
            self.assertEqual(says_quit(text, "voice", focus), before, (text, focus))
            self.assertEqual(says_quit(text, "voice", focus, his_turn=True), after, (text, focus))
        for focus in (True, False):
            self.assertTrue(says_quit("Quit!", "text", focus))
            self.assertFalse(says_quit("Appy, quit", "text", focus))
            for text in ("quit", "Appy, quit"):
                self.assertFalse(says_quit(text, "dummy_ear", focus, his_turn=True))

    def test_quit_is_checked_before_and_after_the_routing(self):
        import inspect
        import main
        src = inspect.getsource(main.main)
        before = src.index("says_quit(user_input, source, focus)")
        after = src.index("says_quit(user_input, source, focus, his_turn=True)")
        self.assertLess(before, src.index("robots.route(user_input"))
        self.assertLess(src.index('if route.action != "turn":'), after)

    def test_listening_ends_unless_something_began(self):
        import time
        from main import listen_for_him
        for later, ends in ((0, 1), (1, 0)):  # speech or a turn began meanwhile
            begun, ended = [5], []

            def show():
                begun[0] += 1  # on_speech_start counts too
            timer = listen_for_him(show, lambda: ended.append(1), lambda: begun[0], 0.05)
            self.assertTrue(timer.daemon)
            begun[0] += later
            timer.join(2)
            self.assertEqual(len(ended), ends)

    def test_focus_wiring(self):
        import inspect
        import main
        src = inspect.getsource(main.main)
        self.assertIn("robots.one_ear = ear.on_respeaker", src)
        self.assertIn('focus = tools.current_mode() == "focus"', src)
        self.assertIn("robots_too=focus", src)
        self.assertIn("robots.route(user_input, source, heard_at, began)", src)
        self.assertIn("tell_robot(robots, route, user_input, heard_at, began, count,", src)
        self.assertIn("said_at = heard_at if began is None else began", src)
        self.assertIn('turn_queue.put(("text", text, time.monotonic()))', src)  # typed: when, as Dummy's mic's
        self.assertIn('if source in ("dummy_ear", "text"):', src)
        self.assertIn("robots.turn_started(user_input, source, said_at)", src)

    def test_the_lab_hub_gets_the_robots(self):
        import inspect
        import main
        self.assertIn("power_strip=power_strip, robots=robots)", inspect.getsource(main.main))

    def test_turns_tell_robots_what_was_said_and_presence_is_wired(self):
        import inspect
        import main
        src = inspect.getsource(main.main)
        self.assertEqual(src.count("robots.turn_started(user_input, source"), 2)  # his turns, self-started
        self.assertIn("robots.turn_done(agent.last_reply()\n", src)
        self.assertIn("robots.hint(user_input, source)", src)
        self.assertIn("presence.on_place(robots.place_changed)", src)
        self.assertIn("robots.place = presence.place", src)

    def test_a_turn_answering_dummy_gets_no_title(self):
        # live 18 Dec: the "call him 'sir'" note on a rally's turn read as Dummy ("..., sir.")
        import inspect
        import main
        src = inspect.getsource(main.main)
        self.assertIn('"" if source == "redo" or robots.answers_dummy(text, source)', src)

    def test_ready_made_lines_open_dummys_echo_window_too(self):
        # QA 12 Dec: say_ready ("copy that", "pair the tablet") spoke without telling the robots,
        # so Dummy's mic took Appy's voice for Tudor's
        import inspect
        import main
        src = inspect.getsource(main.main)
        body = src[src.index("    def say_ready("):src.index("\n\n", src.index("    def say_ready("))]
        self.assertLess(body.index("ear.pause()"), body.index("robots.turn_started("))
        self.assertLess(body.index("robots.turn_started("), body.index("speaker.speak(line)"))
        self.assertLess(body.index("ear.resume("), body.index("robots.turn_done("))

    def test_dummys_mic_is_tudor_talking_too(self):
        # QA 12 Dec: a line from Dummy's mic didn't end the quiet before an opener, and a news
        # line didn't wait for it like for his own ear's
        import inspect
        import main
        src = inspect.getsource(main.main)
        self.assertIn("if not robots.hears_appy():", src)
        hook = src[src.index("    def on_dummy_heard("):src.index("\n\n", src.index("    def on_dummy_heard("))]
        self.assertIn('presence.heard_speech(music_now["playing"])', hook)
        self.assertTrue(main.self_started_waits(["dummy_ear"], None, 1000.0))


REFUSED_LIVE = {"ok": False, "kind": "command", "result": "refused: Live is off"}


class RefusalTests(unittest.TestCase):
    """Focus: a line that named a robot he can't do is answered by Appy (live 23 Dec: "refused:
    Live is off" was only in the log)."""

    def setUp(self):
        self.r, self.dummy, _, _, _ = make("focus")
        self.now = 100.0
        self.r.clock = self.r.router.clock = lambda: self.now
        self.dummy.say_answer = REFUSED_LIVE

    def send(self, text, source="voice", began=None):
        with unittest.mock.patch("sys.stdout", io.StringIO()):
            return self.r.to_robot(self.r.route(text, source, self.now, began), text, self.now, began)

    def answer(self, result, kind="command", **extra):
        self.r.refusals.clear()
        self.dummy.say_answer = {"ok": False, "kind": kind, "result": result, **extra}
        return self.send("Dummy, wave")

    def test_live_off_is_said(self):
        self.assertEqual(self.send("Dummy, wave"), "Dummy's Live is off.")

    def test_his_reasons_as_sentences(self):
        for result, line in (
                ("didn't nod: Live is off", "Dummy's Live is off."),
                ("refused: no page is open", "Dummy's app page isn't open."),
                ("refused: the arm is relaxed (say wake up first)",
                 "Dummy's arm is relaxed, so wake him up first."),
                ("didn't dance: the arm is relaxed (Start pose or Wake all first)",
                 "Dummy's arm is relaxed, so wake him up first."),
                ("refused: already holding pliers (put it down first)", "Dummy's already holding the pliers."),
                ("refused: already holding something (put it down first)", "Dummy's already holding something."),
                ("didn't wave: a pick is running", "Dummy's busy with a pick."),
                ("didn't wave: busy relaxing", "Dummy's busy relaxing."),
                ("busy", "Dummy's busy right now."),
                ("didn't wave: the arm is still moving", "Dummy's still moving."),
                ("didn't wave: personality is off", "Dummy's personality is off."),
                ("refused: picking needs the camera", "Dummy can't use his camera right now."),
                ("refused: no camera", "Dummy can't use his camera right now."),
                ("refused: putting it down needs the camera (the table height)",
                 "Dummy can't use his camera right now."),
                ("refused: Detect is off (say pick up the ... and a name)", "Dummy's Detect is off."),
                ("Detect is off (say find the ... and a name)", "Dummy's Detect is off."),
                ("can't go up 20 mm from here (reach or a joint limit)", "Dummy can't go any further that way."),
                ("can't tilt up here (reach or a joint limit)", "Dummy can't go any further that way."),
                ("can't turn left 10°: the base limit", "Dummy's base can't turn any further."),
                ("can't roll left 15°: the roll limit", "Dummy's wrist can't roll any further."),
                ("no room to nod here (too close to the table)", "Dummy has no room for that here."),
                ("no room to nod at the perch (joint 2)", "Dummy has no room for that here."),
                ("nothing to undo", "Dummy has nothing to undo."),
                ("nothing to repeat", "Dummy has nothing to repeat."),
                ("nothing to put back", "Dummy has nothing to put back."),
                ("not done: DUMMY's voice is in dry run (his voice settings)", "Dummy's voice is in dry run."),
                ("refused: the hand tracker did not start (no module)",
                 "Dummy says the hand tracker did not start.")):
            with self.subTest(result):
                self.assertEqual(self.answer(result), line)

    def test_he_cannot_be_reached(self):
        for error, line in (("Dummy isn't answering", "Dummy isn't answering."),
                            ("Dummy answered 500", "Dummy's app ran into an error."),
                            ("refused: Live is off", "Dummy's Live is off.")):
            self.r.refusals.clear()
            self.dummy.say_answer = {"error": error}
            self.assertEqual(self.send("Dummy, wave"), line)

    def test_fifi_is_named(self):
        self.assertEqual(self.send("fifi, come here"), "fifi isn't online yet.")

    def test_nothing_to_say(self):
        for result, kind in (("", "command"), ("only his name", "wake"), ("didn't nod: Live is off", "wake"),
                             ("didn't tilt his head: Live is off", "unknown"),
                             ("DUMMY doesn't know that command", "unknown"),
                             ("not for DUMMY (his name wasn't said)", "nowake"), ("nothing to do", "empty"),
                             ("didn't wave: busy", "command"), ("already done: both ears heard it", "command"),
                             ("nothing to confirm", "command"), ("nothing detected", "command"),
                             ("the camera pose is not OK: moved", "command")):
            with self.subTest(result, kind=kind):
                self.assertIsNone(self.answer(result, kind))

    def test_a_success_says_nothing(self):
        self.dummy.say_answer = {"ok": True, "kind": "command", "result": "going to the start pose"}
        self.assertIsNone(self.send("Dummy, go home"))

    def test_a_follow_up_says_nothing(self):
        self.dummy.link.takes_follow_up = True
        self.send("Dummy, up")
        self.r.refusals.clear()
        self.assertIsNone(self.send("a bit more"))
        self.assertEqual(self.dummy.follow_ups, ["a bit more"])

    def test_waking_him_says_nothing(self):
        self.dummy.say_answer = {"error": "Dummy isn't answering"}
        with unittest.mock.patch.object(self.r, "_start_wake") as wake:
            self.assertIsNone(self.send("Dummy, wake up"))
        wake.assert_called_once()

    def test_a_line_from_before_a_stop_says_nothing(self):
        self.r._note_stop(["dummy"], 100.0)
        self.assertIsNone(self.send("Dummy, wave", began=99.0))

    def test_a_stop_while_he_was_asked_drops_it(self):
        def stopped_meanwhile(text, **kw):
            self.r._note_stop(["dummy"], self.now + 1)
            return REFUSED_LIVE
        self.dummy.say = stopped_meanwhile
        self.assertIsNone(self.send("Dummy, wave"))

    def test_the_same_reason_once_in_30_s(self):
        line = self.send("Dummy, wave")
        self.r.refusal_said(line)
        self.now += 29.0
        self.assertIsNone(self.send("Dummy, up"))
        self.dummy.say_answer = {"ok": False, "kind": "command", "result": "nothing to undo"}
        self.assertEqual(self.send("Dummy, undo"), "Dummy has nothing to undo.")
        self.dummy.say_answer = REFUSED_LIVE
        self.now += 2.0
        self.assertEqual(self.send("Dummy, home"), line)

    def test_one_that_was_not_said_may_be_said_next_time(self):
        line = self.send("Dummy, wave")
        self.now += 5.0
        self.assertEqual(self.send("Dummy, up"), line)

    def test_saying_it_opens_no_window_for_appy_and_tells_dummy_nothing(self):
        self.dummy.link.takes_follow_up = True
        self.send("Dummy, up")
        self.now += 1.0
        with unittest.mock.patch.object(self.r.banter, "tag") as tag:
            self.r.turn_started(follow=False)
            self.assertTrue(self.r.hears_appy())  # Dummy's mic is hearing Appy
            began = self.now + 0.5
            self.now += 2.0
            over = self.r.router.route("quit", "voice", self.now, began)  # said over him
            self.r.turn_done(follow=False)
        tag.assert_not_called()
        self.assertEqual((over.action, over.robot, over.follow_up), ("robot", "dummy", True))
        self.now += 1.0
        route = self.r.route("a bit more", "voice")
        self.assertEqual((route.action, route.robot), ("robot", "dummy"))

    def test_just_his_name_says_nothing_whatever_the_answer(self):
        # the sentence shuts the ear, and the "wake up" said right after the name would be lost
        for line in ("Dummy?", "hey Dummy", "Dummy, Dummy", "fifi"):
            for answer in ({"error": "Dummy isn't answering"}, REFUSED_LIVE):
                with self.subTest(line, answer=answer):
                    self.setUp()
                    self.dummy.say_answer = answer
                    self.assertIsNone(self.send(line))

    def test_his_voice_module_not_loaded_is_said(self):
        self.assertEqual(self.answer("DUMMY's voice module didn't load", "error"),
                         "Dummy's voice module didn't load.")

    def test_main_tells_the_robot_through_tell_robot(self):
        import main
        src = inspect.getsource(main.main)
        self.assertIn("tell_robot(robots, route, user_input, heard_at, began, count,", src)
        self.assertIn('source="voice", follow=False', src)


class TellRobotTests(unittest.TestCase):
    """main.tell_robot: whether the reason a robot couldn't is said at all."""

    def setUp(self):
        self.r, self.dummy, _, _, _ = make("focus")
        self.now = 100.0
        self.r.clock = self.r.router.clock = lambda: self.now
        self.dummy.say_answer = REFUSED_LIVE
        self.utterance = 7
        self.said = []

    def tell(self, count=7, asked=lambda: None, settled=lambda: None, text="Dummy, wave"):
        """`asked`: what happens while he is asked; `settled`: between that and speaking."""
        import main

        def say(line, **kw):
            asked()
            return REFUSED_LIVE
        self.dummy.say = say
        with unittest.mock.patch("sys.stdout", io.StringIO()):
            main.tell_robot(self.r, self.r.route(text, "voice", self.now), text, self.now, None, count,
                            lambda: self.utterance, settled, self.said.append)
        return self.said

    def talk(self):
        self.utterance += 1

    def stop(self):
        self.r._note_stop(["dummy"], self.now + 1)

    def test_it_is_said_and_not_again(self):
        for count in (7, None):  # Appy's mic, Dummy's
            self.setUp()
            self.assertEqual(self.tell(count), ["Dummy's Live is off."])
            self.now += 5.0
            self.assertEqual(self.tell(count), ["Dummy's Live is off."])

    def test_not_over_what_tudor_started_saying_while_he_was_asked(self):
        for count in (7, None):
            self.setUp()
            self.assertEqual(self.tell(count, asked=self.talk), [], count)

    def test_not_over_what_he_started_saying_before_he_was_asked(self):
        self.utterance = 8
        self.assertEqual(self.tell(count=7), [])

    def test_one_not_said_may_be_said_next_time(self):
        self.tell(asked=self.talk)
        self.now += 5.0
        self.assertEqual(self.tell(count=8), ["Dummy's Live is off."])

    def test_a_stop_that_lands_just_before_speaking_drops_it(self):
        for count in (7, None):
            self.setUp()
            self.assertEqual(self.tell(count, settled=self.stop), [], count)

    def test_the_listening_face_is_settled_before_speaking(self):
        order = []
        self.said = type("S", (list,), {"append": lambda _, line: order.append("said")})()
        self.tell(settled=lambda: order.append("settled"))
        self.assertEqual(order, ["settled", "said"])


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

    def test_the_clean_line_goes_to_dummy(self):
        r, dummy, _, _, _ = make("focus")
        r.to_robot(r.route("wave, Dumby", "voice"), "wave, Dumby")
        self.assertEqual((dummy.said, dummy.follow_ups), ([("Dummy, wave", True)], []))

    def test_a_follow_up_needs_a_dummy_that_takes_them(self):
        r, dummy, _, _, _ = make("focus")
        r.route("Dummy, up", "voice")
        with unittest.mock.patch("builtins.print") as said:
            r.to_robot(r.route("a bit more", "voice"), "a bit more")
        self.assertEqual(dummy.said, [])  # his own ear has it
        said.assert_called_once()
        dummy.link.takes_follow_up = True
        r.to_robot(r.route("a bit more", "voice"), "a bit more")
        self.assertEqual((dummy.said, dummy.follow_ups), ([("a bit more", False)], ["a bit more"]))

    def test_an_accepted_follow_up_opens_the_window_again(self):
        for ok in (True, False):
            r, dummy, _, _, _ = make("focus")
            dummy.link.takes_follow_up = True
            dummy.say_answer = {"ok": ok}
            r.route("Dummy, up", "voice")
            route = r.route("a bit more", "voice")
            with unittest.mock.patch.object(r.router, "exchanged") as exchanged:
                r.to_robot(route, "a bit more")
            self.assertEqual(exchanged.call_args_list, [unittest.mock.call("dummy")] if ok else [])

    def test_fifi_always_gets_follow_ups(self):
        r, _, _, _, _ = make("focus")
        said = []
        r.fifi.takes_orders = True  # as she will with /appy/say
        r.fifi.link = type("L", (), {"say": lambda self, text, **kw: said.append((text, kw)) or {"ok": True}})()
        r.route("fifi, come here", "voice")
        r.to_robot(r.route("closer", "voice"), "closer")
        self.assertEqual(said, [("closer", {"need_wake": False, "follow_up": True})])

    def test_the_pump_asks_whether_there_is_an_ear(self):
        r, _, _, _, _ = make()
        self.assertFalse(r.pump.ear())
        r.one_ear = lambda: True  # main sets it once the ear is made
        self.assertTrue(r.pump.ear())

    def test_focus_wake_with_no_app_starts_the_wake_up(self):
        for lines in (["Dummy, wake up"], ["can you wake up Dummy"], ["please wake Dummy up"],  # as heard
                      ["Dummy?", "wake up"], ["wake up, Dummy, please"]):  # as he's sent it
            with self.subTest(lines):
                r, dummy, turns, _, _ = make("focus")
                dummy.say_answer = {"error": "Dummy isn't answering"}
                for line in lines:
                    r.to_robot(r.route(line, "voice"), line)
                r.on_dummy_event({"kind": "done", "id": 11, "ok": True})
                self.assertIn("Dummy is awake", (turns or [""])[-1])

    def test_focus_another_line_with_no_app_starts_no_wake_up(self):
        r, dummy, _, _, _ = make("focus")
        dummy.say_answer = {"error": "Dummy isn't answering"}
        with unittest.mock.patch.object(r, "_start_wake") as wake:
            r.to_robot(r.route("Dummy, wave", "voice"), "Dummy, wave")
        wake.assert_not_called()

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


class DummyRestartTests(unittest.TestCase):
    """His ids start over at 1 when his app restarts: Appy's old ones mustn't claim the new jobs."""

    def test_a_dummy_restart_forgets_old_job_ids(self):
        r, dummy, turns, _, _ = make()
        r.tool_dummy("pick up the pliers")  # job 4, of the old process
        r.dummy_restarted()
        self.assertEqual(dummy.forgot, 1)
        r.on_dummy_event({"kind": "done", "id": 4, "ok": True, "result": "nodded"})  # a new job 4
        self.assertEqual(turns, [])
        self.assertIn(4, r.unclaimed)

    def test_a_dummy_restart_mid_bedtime_keeps_his_power_on(self):
        from tests.test_robots_dummy import AWAKE, make as make_dummy
        d, _, log, _ = make_dummy([AWAKE])
        turns: list[str] = []
        r = Robots(d, Fifi(None), lambda: "banter", turns.append, run=lambda fn: fn())
        with unittest.mock.patch("builtins.print"):
            self.assertEqual(d.put_to_bed(), {"ok": True, "job": 9})
            r.dummy_restarted()
        self.assertIsNone(d.bed_job)
        self.assertEqual(len(turns), 1)
        self.assertIn("power stays on", turns[0])
        r.on_dummy_event({"kind": "done", "id": 9, "cmd": "relax", "ok": True})  # the new run's 9
        self.assertEqual(log, [])  # no close, no outlet off
        self.assertEqual(len(turns), 1)

    def with_robot(self):
        """Robots whose pump polls a FakeRobot; the robot's answers are set by the test."""
        from robots.link import RobotLink
        from tests.test_robots_link import FakeRobot
        robot = FakeRobot()
        self.addCleanup(robot.close)
        dummy = FakeDummy()
        dummy.link = RobotLink("Dummy", robot.url)
        turns: list[str] = []
        r = Robots(dummy, Fifi(None), lambda: "banter", turns.append, run=lambda fn: fn())
        r.pump.wait = 0
        return r, robot, dummy, turns

    def restart_after_an_outage(self, boot: bool, register):
        """Old run at seq 2; his app goes away (the poll fails); `register()` runs while the pump is
        down; the new run answers and the restart is seen; then the new run's job 1 finishes."""
        r, robot, dummy, turns = self.with_robot()
        b = {"boot": "old"} if boot else {}
        robot.answers["/appy/events"] = {"seq": 2, "events": [], **b}
        r.pump.poll_once()
        robot.answers["/appy/events"] = (500, {"ok": False})
        self.assertFalse(r.pump.poll_once())
        register(r, dummy)
        b = {"boot": "new"} if boot else {}
        robot.answers["/appy/events"] = {"seq": 1, "events": [{"seq": 1, "kind": "live", "on": True}], **b}
        with unittest.mock.patch("builtins.print"):
            r.pump.poll_once()
        self.assertEqual(dummy.forgot, 1)  # the restart was seen
        robot.answers["/appy/events"] = {"seq": 2, **b, "events": [
            {"seq": 1, "kind": "live", "on": True},
            {"seq": 2, "kind": "done", "id": 1, "cmd": "wake", "ok": True, "result": "awake, stretched"}]}
        r.pump.poll_once()
        return r, turns

    def test_a_wake_up_sent_while_contact_was_lost_is_reported(self):
        # his app was closed, Appy wakes him: /appy/wake is job 1 of the new run, registered
        # before the pump sees the restart (verify 14 Dec: the report was lost 4 of 4)
        def wake(r, dummy):
            dummy.wake_answer = {"ok": True, "job": 1, "steps": ["app", "live on"]}
            r.tool_dummy_power(True)
        for boot in (False, True):
            with self.subTest(boot=boot):
                r, turns = self.restart_after_an_outage(boot, wake)
                self.assertEqual(len(turns), 1)
                self.assertIn("Dummy is awake", turns[0])

    def test_a_job_sent_before_contact_was_lost_is_forgotten(self):
        def nothing(r, dummy):
            pass
        for boot in (False, True):
            with self.subTest(boot=boot):
                r, robot, dummy, turns = self.with_robot()
                robot.answers["/appy/events"] = {"seq": 2, "events": []}
                r.pump.poll_once()
                dummy.say_answer = {"id": 1, "ok": True, "result": "picking", "pending": True}
                r.tool_dummy("pick up the pliers")  # the old run's job 1
                self.assertIn(1, r.jobs)
                robot.answers["/appy/events"] = (500, {"ok": False})
                r.pump.poll_once()
                b = {"boot": "new"} if boot else {}
                robot.answers["/appy/events"] = {"seq": 1, "events": [], **b}
                r.pump.boot = "old" if boot else None
                with unittest.mock.patch("builtins.print"):
                    r.pump.poll_once()
                self.assertEqual(r.jobs, {})
                robot.answers["/appy/events"] = {"seq": 2, **b, "events": [
                    {"seq": 2, "kind": "done", "id": 1, "cmd": "wake", "ok": True}]}
                r.pump.poll_once()
                self.assertEqual(turns, [])  # the new run's job 1 isn't the old pick
                self.assertIn(1, r.unclaimed)

    def with_real_dummy(self):
        """Robots with a real Dummy (FakeLink: sleep() is job 9) whose pump polls a FakeRobot."""
        from tests.test_robots_dummy import AWAKE, make as make_dummy
        from robots.link import RobotLink
        from tests.test_robots_link import FakeRobot
        robot = FakeRobot()
        self.addCleanup(robot.close)
        d, _, log, _ = make_dummy([AWAKE, {**AWAKE, "limp": True, "awake": False}, DOWN_STATE])
        turns: list[str] = []
        r = Robots(d, Fifi(None), lambda: "banter", turns.append, run=lambda fn: fn())
        r.pump.link, r.pump.wait = RobotLink("Dummy", robot.url), 0
        return r, robot, d, log, turns

    def test_a_quick_close_and_reopen_forgets_the_old_runs_jobs(self):
        # closing his window is a SIGTERM: the old run still answers the poll in flight, so no
        # poll fails before the new run answers (reverify 14 Dec: a later "Dummy, relax" in the
        # new run, job 9 too, finished the old bedtime and cut his power)
        for boot in (False, True):
            with self.subTest(boot=boot):
                r, robot, d, log, turns = self.with_real_dummy()
                old = {"boot": "a"} if boot else {}
                robot.answers["/appy/events"] = {"seq": 2, "events": [], **old}
                r.pump.poll_once()
                robot.answers["/appy/events"] = (500, {"ok": False})
                r.pump.poll_once()  # an earlier outage (last night's bedtime): breaks 1
                robot.answers["/appy/events"] = {"seq": 2, "events": [], **old}
                r.pump.poll_once()
                r._register(4, "do", "pick up the pliers")  # the old run's job 4
                r.tool_dummy_power(False)  # the old run's bedtime, job 9
                self.assertEqual(d.bed_job, 9)
                new = {"boot": "b"} if boot else {}
                robot.answers["/appy/events"] = {"seq": 0, "events": [], **new}
                with unittest.mock.patch("builtins.print"):
                    self.assertTrue(r.pump.poll_once())  # the new run, no failed poll between
                self.assertEqual(r.jobs, {})
                self.assertIsNone(d.bed_job)
                self.assertEqual(len(turns), 1)
                self.assertIn("power stays on", turns[0])
                d.on_event({"kind": "done", "id": 9, "cmd": "relax", "ok": True})  # "Dummy, relax"
                self.assertEqual(log, [])

    def test_a_bedtime_is_stamped_with_the_pumps_breaks(self):
        r, robot, d, log, turns = self.with_real_dummy()
        r.pump.breaks = 3
        r.tool_dummy_power(False)
        self.assertEqual(d.bed_break, 3)

    def test_the_restart_log_says_what_was_kept_and_forgotten(self):
        r, dummy, turns, _, _ = make()
        r.tool_dummy("pick up the pliers")
        with unittest.mock.patch("builtins.print") as said:
            r.dummy_restarted()
        line = " ".join(str(a) for c in said.call_args_list for a in c.args)
        self.assertIn("1 old job forgotten", line)
        self.assertIn("0 kept", line)

    def test_the_pump_tells_robots_when_dummys_app_restarted(self):
        from tests.test_robots_dummy import AWAKE, make as make_dummy
        from robots.link import RobotLink
        from tests.test_robots_link import FakeRobot
        robot = FakeRobot()
        self.addCleanup(robot.close)
        d, _, log, _ = make_dummy([AWAKE])
        d.link = RobotLink("Dummy", robot.url)
        turns: list[str] = []
        r = Robots(d, Fifi(None), lambda: "banter", turns.append, run=lambda fn: fn())
        r.pump.synced, r.pump.since, d.bed_job = True, 40, 7
        robot.answers["/appy/events"] = {"seq": 1, "events": [{"seq": 1, "kind": "live", "on": True}]}
        with unittest.mock.patch("builtins.print"):
            self.assertTrue(r.pump.poll_once())
        self.assertIsNone(d.bed_job)
        self.assertEqual(len(turns), 1)
        self.assertIn("power stays on", turns[0])

    def test_a_fresh_appy_never_replays_dummys_heard_lines(self):
        from robots.dummy import Dummy
        from robots.link import RobotLink
        from tests.test_robots_link import FakeRobot
        robot = FakeRobot()
        self.addCleanup(robot.close)
        events = [{"seq": 1, "kind": "heard", "text": "Appy, can you start up my soldering iron?"},
                  {"seq": 2, "kind": "heard", "text": "Open up the FIFI project"},
                  {"seq": 3, "kind": "heard", "text": "Dummy, roll left"},
                  {"seq": 4, "kind": "done", "id": 2, "ok": True, "result": "rolled"}]

        def feed(path, body):
            since = int(path.split("since=")[1].split("&")[0])
            return {"seq": events[-1]["seq"], "events": [e for e in events if e["seq"] > since]}
        robot.answers["/appy/events"] = feed
        heard: list[str] = []
        turns: list[str] = []
        r = Robots(Dummy(RobotLink("Dummy", robot.url)), Fifi(None), lambda: "banter", turns.append,
                   heard.append, run=lambda fn: fn())
        r.pump.wait = 0
        self.assertTrue(r.pump.poll_once())
        self.assertEqual(heard, [])
        self.assertEqual(turns, [])
        events.append({"seq": 5, "kind": "heard", "text": "Appy, what time is it?"})
        r.pump.poll_once()
        self.assertEqual(heard, ["Appy, what time is it?"])


if __name__ == "__main__":
    unittest.main()


class LiveTests(unittest.TestCase):
    """14 Dec: his arm link kept dropping, and with it Live (his app never turns it back on).
    Appy's lines to him while Live is off only used up his reactions; a lost link is news."""

    def test_no_lines_to_him_while_live_is_off(self):
        r, dummy, _, _ = make_with_link()
        r.on_dummy_event({"kind": "live", "on": False})
        self.assertIs(dummy.link.live, False)
        r.turn_started("how's dummy", "voice")
        r.turn_done("Dummy? Still an overeager puppy, sir.")
        self.assertEqual(dummy.link.said, [])
        self.assertEqual(r.hint("how's dummy", "voice"), "")  # no dig invited that wouldn't reach him
        r.on_dummy_event({"kind": "live", "on": True})
        r.turn_started("how's dummy", "voice")
        r.turn_done("Dummy? Still an overeager puppy, sir.")  # the dig held back used up no gap
        self.assertEqual(dummy.link.said, [("Dummy? Still an overeager puppy, sir.", "appy_tease")])

    def test_not_known_is_not_off(self):
        r, dummy, _, _ = make_with_link()  # an older Dummy, or no state read yet
        r.turn_started("how's dummy", "voice")
        r.turn_done("Dummy? Still an overeager puppy, sir.")
        self.assertEqual(len(dummy.link.said), 1)

    def test_a_lost_arm_link_is_told_once_in_a_while(self):
        r, dummy, turns, _ = make_with_link()
        now = [1000.0]
        r.clock = lambda: now[0]
        r.on_dummy_event({"kind": "live", "on": False, "why": "link_lost"})
        self.assertEqual(len(turns), 1)
        self.assertIn("lost the link to his arm", turns[0])
        self.assertIn("Live", turns[0])
        r.on_dummy_event({"kind": "live", "on": True})
        now[0] += 60
        r.on_dummy_event({"kind": "live", "on": False, "why": "link_lost"})
        self.assertEqual(len(turns), 1)  # flapping: not every drop
        now[0] += LIVE_LOST_GAP_S
        r.on_dummy_event({"kind": "live", "on": False, "why": "link_lost"})
        self.assertEqual(len(turns), 2)

    def test_live_off_by_hand_or_at_bedtime_says_nothing(self):
        r, dummy, turns, _ = make_with_link()
        r.on_dummy_event({"kind": "live", "on": False, "why": "page"})
        dummy.st = {"live": False, "arm": "up"}
        r.on_dummy_event({"kind": "live", "on": False})  # no why, his arm still there
        self.assertEqual(turns, [])

    def test_an_older_dummy_without_why_is_asked_about_the_arm(self):
        r, dummy, turns, _ = make_with_link()
        dummy.st = {"live": False, "arm": "lost"}
        r.on_dummy_event({"kind": "live", "on": False})
        self.assertEqual(len(turns), 1)

    def test_only_in_banter(self):
        r, dummy, turns, box = make_with_link("focus")
        r.on_dummy_event({"kind": "live", "on": False, "why": "link_lost"})
        self.assertEqual(turns, [])
        self.assertIs(dummy.link.live, False)

    def test_a_restart_forgets_it(self):
        r, dummy, _, _ = make_with_link()
        r.on_dummy_event({"kind": "live", "on": False})
        r.dummy_restarted()
        self.assertIsNone(dummy.link.live)
