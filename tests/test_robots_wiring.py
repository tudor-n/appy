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


class FakeLink:
    url = "http://x"

    def __init__(self):
        self.said, self.places = [], []
        self.talk_intents = ("appy_tease", "appy_praise", "appy_about")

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
        self.assertIn('robots.heard_now(spoken, "voice")', src)
        self.assertIn('robots.heard_now(text, "dummy_ear")', src)
        self.assertIn('source != "dummy_ear"', src)
        self.assertLess(src.index('robots.heard_now(spoken, "voice")'), src.index('turn_queue.put(("voice"'))

    def test_turns_tell_robots_what_was_said_and_presence_is_wired(self):
        import inspect
        import main
        src = inspect.getsource(main.main)
        self.assertEqual(src.count("robots.turn_started(user_input, source)"), 2)  # his turns, self-started
        self.assertIn("robots.turn_done(agent.last_reply())", src)
        self.assertIn("robots.hint(user_input, source)", src)
        self.assertIn("presence.on_place(robots.place_changed)", src)
        self.assertIn("robots.place = presence.place", src)

    def test_ready_made_lines_open_dummys_echo_window_too(self):
        # QA 12 Dec: say_ready ("copy that", "pair the tablet") spoke without telling the robots,
        # so Dummy's mic took Appy's voice for Tudor's
        import inspect
        import main
        src = inspect.getsource(main.main)
        body = src[src.index("    def say_ready("):src.index("\n\n", src.index("    def say_ready("))]
        self.assertLess(body.index("ear.pause()"), body.index("robots.turn_started()"))
        self.assertLess(body.index("robots.turn_started()"), body.index("speaker.speak(line)"))
        self.assertLess(body.index("ear.resume("), body.index("robots.turn_done()"))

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
