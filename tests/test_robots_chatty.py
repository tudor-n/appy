"""APPY_ROBOTS_CHATTY=1: a testing switch to watch Appy and Dummy interact without waiting 15-60
min. Only the gaps shrink; every safety rule is the same either way."""
import contextlib
import io
import json
import unittest

import presence
import robots as robots_pkg
import tools
from robots import CHATTY_REPORT_GAP_S, REPORT_GAP_S, Robots
from robots.banter import (CHATTY_NO_TEASE_AFTER_REPORT_S, CHATTY_OWN_GAP_S, CHATTY_PRAISE_GAP_S,
                           CHATTY_TEASE_GAP_S, NO_TEASE_AFTER_REPORT_S, OWN_GAP_S, PRAISE_GAP_S,
                           TEASE_GAP_S, Banter)
from robots.fifi import Fifi
from presence.remarks import CHATTY_IDLE_S, LIVELY
from tests.test_robots_wiring import FakeDummy, FakeLink

TEASE = "Done, sir. Dummy got there eventually, the golden retriever."
PRAISE = "Not bad, Dummy. I'll give him that."
OWN = "Right. Dummy, take a bow."


class Clock:
    def __init__(self):
        self.t = 10000.0

    def __call__(self):
        return self.t


def robots(chatty, mode="banter"):
    box, turns, clock = {"mode": mode}, [], Clock()
    dummy = FakeDummy()
    dummy.link = FakeLink()
    r = Robots(dummy, Fifi(None), lambda: box["mode"], turns.append, lambda t: None, clock=clock,
               run=lambda fn: fn(), chatty=chatty)
    r.pump.up = True
    return r, dummy, turns, box, clock


class GapTests(unittest.TestCase):
    def test_the_values(self):
        # lively, not spammy: a dig at most every 45 s, an order or praise every minute
        self.assertEqual((CHATTY_TEASE_GAP_S, CHATTY_OWN_GAP_S, CHATTY_PRAISE_GAP_S,
                          CHATTY_NO_TEASE_AFTER_REPORT_S, CHATTY_REPORT_GAP_S, CHATTY_IDLE_S),
                         (45.0, 60.0, 60.0, 10.0, 10.0, 90.0))
        # off: the design's gaps, untouched
        self.assertEqual((TEASE_GAP_S, OWN_GAP_S, PRAISE_GAP_S, NO_TEASE_AFTER_REPORT_S, REPORT_GAP_S),
                         (900.0, 1800.0, 3600.0, 120.0, 60.0))

    def test_banter_gaps_change_only_when_on(self):
        for chatty, gap in ((False, TEASE_GAP_S), (True, CHATTY_TEASE_GAP_S)):
            c = Clock()
            b = Banter(c, chatty)
            self.assertEqual(b.tag(TEASE)[0], "appy_tease")
            c.t += CHATTY_TEASE_GAP_S + 1
            self.assertEqual(b.tease_ok(), chatty, chatty)  # the gap shapes the hint; every dig still goes
            self.assertEqual(b.tag(TEASE)[0], "appy_tease")
            c.t += gap
            self.assertTrue(b.tease_ok())
        for chatty in (False, True):
            c = Clock()
            b = Banter(c, chatty)
            self.assertEqual(b.tag(PRAISE)[0], "appy_praise")
            self.assertEqual(b.tag(OWN)[0], "appy_own")
            c.t += CHATTY_OWN_GAP_S + 1
            self.assertEqual(b.tag(PRAISE)[0], "appy_praise")  # praise always goes
            self.assertEqual(b.tag(OWN) is not None, chatty, chatty)
            b.report_came()
            c.t += CHATTY_NO_TEASE_AFTER_REPORT_S + 1
            self.assertEqual(b.tease_ok(), chatty, chatty)

    def test_report_gap_changes_only_when_on(self):
        for chatty in (False, True):
            r, _, turns, _, clock = robots(chatty)
            r.on_dummy_event({"kind": "report", "did": "waved at you"})
            clock.t += CHATTY_REPORT_GAP_S + 1
            r.on_dummy_event({"kind": "report", "did": "nodded"})
            self.assertEqual(len(turns), 2 if chatty else 1, chatty)

    def test_switched_by_the_env_and_logged_once(self):
        for env, on in (({}, False), ({"APPY_ROBOTS_CHATTY": "0"}, False), ({"APPY_ROBOTS_CHATTY": "1"}, True)):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                r = Robots.build(None, lambda: "banter", lambda t: None, env={"DUMMY_URL": "", **env})
            self.assertEqual((r.chatty, r.report_gap), (on, CHATTY_REPORT_GAP_S if on else REPORT_GAP_S))
            self.assertEqual(out.getvalue().count("chatty test mode on"), 1 if on else 0)

    def test_dummys_idle_line_comes_within_a_minute_or_two(self):
        def timings(env):
            with contextlib.redirect_stdout(io.StringIO()):
                r = presence.remarks_for(lambda s, t: None, lambda: "banter", None, env)
            return r._t
        self.assertEqual(timings({}), LIVELY)
        on = timings({"APPY_ROBOTS_CHATTY": "1"})
        self.assertEqual(on.idle_s, CHATTY_IDLE_S)
        self.assertEqual(on, LIVELY.__class__(**{**LIVELY.__dict__, "idle_s": CHATTY_IDLE_S}))  # only that

    def test_main_wiring(self):
        import inspect
        import main
        self.assertEqual(main.CHATTY_DEVICES_EVERY_S, 30.0)
        src = inspect.getsource(main.main)
        self.assertIn("CHATTY_DEVICES_EVERY_S if robots.chatty else DEVICES_EVERY_S", src)
        self.assertIn("if robots.chatty:", src)
        self.assertIn("robots_pkg.CHATTY_PROMPT", src)
        self.assertIn("say chatty test mode is on", robots_pkg.CHATTY_PROMPT)


class SafetyIsTheSameTests(unittest.TestCase):
    """Every rule that keeps the arm safe, run with the switch off and on: the same results."""

    def both(self, check):
        return [check(chatty) for chatty in (False, True)]

    def test_appys_own_orders_are_gestures_only(self):
        def check(chatty):
            b = Banter(Clock(), chatty)
            return [b.tag(line) for line in ("Dummy, fetch the pliers, good boy.", "Dummy, pick up the screwdriver.",
                                              "Dummy, up 3 cm.", "Dummy, bring it here.", "Dummy, go left.")]
        off, on = self.both(check)
        self.assertEqual(off, on)
        self.assertTrue(all(t is None or t[0] != "appy_own" for t in on))

    def test_never_on_top_of_tudors_request_never_in_focus_never_answering_a_report(self):
        def check(chatty):
            r, dummy, turns, box, clock = robots(chatty)
            r.turn_started("tell dummy to wave", "voice")
            r.tool_dummy("wave")
            r.turn_done(OWN)  # his request: no appy_own on top
            box["mode"] = "focus"
            clock.t += 4000
            r.turn_started("how's dummy", "voice")
            r.turn_done(TEASE)  # focus: nothing to Dummy
            box["mode"] = "banter"
            clock.t += 4000
            r.on_dummy_event({"kind": "report", "did": "turned his back on you"})
            r.turn_started(turns[-1], "robot")
            r.turn_done(TEASE)  # answering his report: nothing
            return [i for _, i in dummy.link.said], dummy.said
        off, on = self.both(check)
        self.assertEqual(off, on)
        self.assertEqual(on[0], [])  # no order on top of his request, nothing in focus or answering a report

    def test_stops_go_out_at_once_either_way(self):
        def check(chatty):
            r, dummy, _, box, _ = robots(chatty)
            routes = []
            for mode in ("banter", "focus"):
                box["mode"] = mode
                route = r.route("Dummy, stop!", "voice")
                routes.append((route.action, route.stop))
                r.router.clock = lambda: 1e9  # past the dedupe window
            return routes, dummy.stopped
        off, on = self.both(check)
        self.assertEqual(off, on)
        self.assertEqual(on[1], 2)

    def test_the_power_guard_and_the_live_and_focus_gates(self):
        class Strip:
            def __init__(self):
                self.switched = []

            def switch(self, outlet, on):
                self.switched.append((outlet, on))
                return json.dumps({"outlets": {outlet: on}})

        def check(chatty):
            r, dummy, _, box, _ = robots(chatty)
            strip = Strip()
            tools.set_robots(r)
            tools.set_power_strip(strip)
            try:
                guarded = [json.loads(tools.power_strip_switch(o, False)).get("error", "") for o in ("dummy", "all")]
                dummy.st = {**dummy.st, "live": False}
                live = json.loads(r.tool_dummy("wave"))
                dummy.st = {**dummy.st, "live": True}
                box["mode"] = "focus"
                focus = json.loads(r.tool_dummy("wave"))
            finally:
                tools.set_robots(None)
                tools.set_power_strip(None)
            return ["drop the arm" in g for g in guarded], strip.switched, "error" in live, focus, dummy.said
        off, on = self.both(check)
        self.assertEqual(off, on)
        self.assertEqual(on[:3], ([True, True], [], True))


if __name__ == "__main__":
    unittest.main()
