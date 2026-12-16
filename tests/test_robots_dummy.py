import json
import unittest

from robots.dummy import Dummy


class FakeLink:
    def __init__(self, states):
        self.states = list(states)  # state() answers, in turn (the last one repeats)
        self.calls: list[str] = []
        self.wake_answer = {"ok": True, "id": 7, "pending": True}
        self.sleep_answer = {"ok": True, "id": 9, "pending": True}

    def state(self):
        self.calls.append("state")
        return self.states.pop(0) if len(self.states) > 1 else self.states[0]

    def wake(self):
        self.calls.append("wake")
        return self.wake_answer

    def sleep(self):
        self.calls.append("sleep")
        return self.sleep_answer

    def say(self, text, need_wake=False, intent="tudor_asked"):
        self.calls.append(f"say:{text}")
        return {"ok": True}

    def stop(self):
        self.calls.append("stop")
        return {"ok": True}


class FakeStrip:
    def __init__(self, log, error=None):
        self.log, self.error = log, error

    def switch(self, outlet, on=True):
        self.log.append(f"{outlet} {'on' if on else 'off'}")
        if self.error:
            return json.dumps({"error": self.error})
        return json.dumps({"outlets": {outlet: on}})


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


DOWN = {"error": "Dummy isn't answering"}
UP_NO_PAGE = {"live": False, "awake": False, "limp": True, "page_open": False}
UP = {"live": False, "awake": False, "limp": True, "page_open": True}
AWAKE = {"live": True, "awake": True, "limp": False, "page_open": True}


def make(states, present=True, strip_error=None):
    log: list[str] = []
    clock = Clock()
    link = FakeLink(states)
    d = Dummy(link, FakeStrip(log, strip_error), launch=lambda: log.append("launch"),
              close=lambda: log.append("close"), arm_present=lambda: present,
              clock=clock, sleep=clock.sleep)
    d.background = lambda f: f()
    return d, link, log, clock


class WakeTests(unittest.TestCase):
    def test_wake_full_sequence_order(self):
        d, link, log, _ = make([DOWN, DOWN, UP])
        r = d.wake_up()
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["job"], 7)
        self.assertEqual(log, ["usb on", "dummy on", "launch"])
        self.assertEqual(link.calls[-1], "wake")
        self.assertEqual(r["steps"], ["power on", "arm found", "app opened", "live on"])

    def test_wake_skips_done_steps(self):
        d, link, log, _ = make([AWAKE])
        r = d.wake_up()
        self.assertEqual(r, {"ok": True, "already": True, "steps": []})
        self.assertEqual(log, [])
        self.assertNotIn("wake", link.calls)

    def test_wake_with_the_app_open_only_turns_live_on(self):
        d, link, log, _ = make([UP])
        r = d.wake_up()
        self.assertTrue(r["ok"])
        self.assertEqual(log, [])
        self.assertEqual(link.calls, ["state", "wake"])

    def test_wake_with_the_server_but_no_page_opens_the_app(self):
        d, link, log, _ = make([UP_NO_PAGE, UP_NO_PAGE, UP])
        r = d.wake_up()
        self.assertTrue(r["ok"], r)
        self.assertEqual(log, ["launch"])

    def test_wake_timeout_names_step(self):
        d, _, log, clock = make([DOWN], present=False)
        r = d.wake_up()
        self.assertIn("didn't show up within 20 s", r["error"])
        self.assertEqual(log[:2], ["usb on", "dummy on"])
        self.assertNotIn("launch", log)  # never opened the app on no arm
        d, _, log, clock = make([DOWN])
        r = d.wake_up()
        self.assertIn("app didn't come up", r["error"])
        self.assertGreaterEqual(clock.t, 90)

    def test_no_arm_switches_his_outlet_back_off(self):
        # 16 Dec: woken with the ESP32 unplugged, the wake gave up but left his outlet on, and then
        # nothing would cut it (no app to say he's limp). The arm never came up, so nothing holds it.
        d, _, log, _ = make([DOWN], present=False)
        r = d.wake_up()
        self.assertEqual(log, ["usb on", "dummy on", "dummy off"])  # USB stays, as at bedtime
        self.assertIn("switched his outlet back off", r["error"])

    def test_no_arm_and_the_outlet_wont_go_off_says_its_still_on(self):
        log: list[str] = []
        clock = Clock()

        class OnlyOn(FakeStrip):
            def switch(self, outlet, on=True):
                self.error = None if on else "strip unreachable"
                return super().switch(outlet, on)
        d = Dummy(FakeLink([DOWN]), OnlyOn(log), launch=lambda: log.append("launch"),
                  arm_present=lambda: False, clock=clock, sleep=clock.sleep)
        r = d.wake_up()
        self.assertEqual(log, ["usb on", "dummy on", "dummy off"])
        self.assertIn("his outlet is still on", r["error"])
        self.assertIn("strip unreachable", r["error"])

    def test_a_strip_error_stops_the_wake(self):
        d, _, log, _ = make([DOWN], strip_error="strip unreachable")
        r = d.wake_up()
        self.assertEqual(r["error"], "I couldn't switch the usb outlet on: strip unreachable")
        self.assertEqual(log, ["usb on"])

    def test_a_refused_wake_says_why(self):
        d, link, _, _ = make([UP])
        link.wake_answer = {"ok": False, "result": "refused: no page is open (open the DUMMY app first)"}
        self.assertIn("no page is open", d.wake_up()["error"])

    def test_can_drive_is_the_live_gate(self):
        d, _, _, _ = make([AWAKE])
        self.assertIsNone(d.can_drive())
        self.assertIn("Live is off", d.can_drive(UP))
        self.assertIn("isn't running", d.can_drive(DOWN))


class LostArmTests(unittest.TestCase):
    """Live 13 Dec: "power everything down" cut his outlet with the app left open; at "wake dummy up"
    the app said live+awake but arm "lost", and the wake went straight to /appy/wake against nothing."""

    LOST = {**AWAKE, "arm": "lost"}  # the 17:33 /appy/state
    BACK = {**UP, "arm": "up"}  # reconnected: his server turns Live off on a reconnect

    def test_a_lost_arm_is_not_already_awake(self):
        d, link, log, _ = make([self.LOST, self.BACK])
        r = d.wake_up()
        self.assertNotIn("already", r)

    def test_a_lost_arm_powers_on_and_waits_for_the_app_to_get_it_back(self):
        d, link, log, _ = make([self.LOST, self.LOST, self.LOST, self.BACK])
        r = d.wake_up()
        self.assertTrue(r["ok"], r)
        self.assertEqual(log, ["usb on", "dummy on"])  # the app is open: not launched again
        self.assertEqual(link.calls[-1], "wake")
        self.assertEqual(r["steps"], ["power on", "arm reconnected", "live on"])

    def test_the_arm_on_usb_isnt_enough_the_app_must_reconnect(self):
        d, link, log, clock = make([self.LOST], present=True)
        r = d.wake_up()
        self.assertIn("arm", r["error"])
        self.assertIn("20 s", r["error"])
        self.assertEqual(log, ["usb on", "dummy on"])
        self.assertNotIn("wake", link.calls)
        self.assertGreaterEqual(clock.t, 20)

    def test_a_strip_error_stops_a_lost_arm_wake(self):
        d, link, log, _ = make([self.LOST], strip_error="strip unreachable")
        r = d.wake_up()
        self.assertEqual(r["error"], "I couldn't switch the usb outlet on: strip unreachable")
        self.assertNotIn("wake", link.calls)

    def test_a_stop_while_the_arm_reconnects_keeps_live_off(self):
        d, link, log, _ = make([self.LOST])
        d.sleep = lambda s: d.cancelled.set()  # "Dummy, stop" while waiting for the arm
        r = d.wake_up()
        self.assertIn("stopped before Live", r["error"])
        self.assertNotIn("wake", link.calls)

    def test_a_simulated_arm_is_as_before(self):
        d, link, log, _ = make([{**AWAKE, "arm": "sim"}])
        self.assertTrue(d.wake_up()["already"])
        d, link, log, _ = make([{**UP, "arm": "sim"}])
        self.assertTrue(d.wake_up()["ok"])
        self.assertEqual(log, [])
        self.assertEqual(link.calls, ["state", "wake"])

    def test_cant_drive_a_lost_arm(self):
        d, _, _, _ = make([self.LOST])
        self.assertIn("arm isn't connected", d.can_drive())
        self.assertIsNone(d.can_drive({**AWAKE, "arm": "up"}))


class IdleTests(unittest.TestCase):
    def test_wait_idle_waits_for_the_move_to_end(self):
        busy = {**AWAKE, "busy": True}
        d, link, _, clock = make([busy, {**AWAKE, "moving": True}, AWAKE])
        self.assertEqual(d.wait_idle(), AWAKE)
        self.assertLess(clock.t, 1)

    def test_wait_idle_gives_up(self):
        d, _, _, clock = make([{**AWAKE, "busy": True}])
        self.assertTrue(d.wait_idle(5)["busy"])
        self.assertGreaterEqual(clock.t, 5)


class CancelTests(unittest.TestCase):
    def test_a_stop_while_booting_keeps_live_off(self):
        d, link, log, _ = make([DOWN, DOWN, UP_NO_PAGE])
        d.launch = lambda: d.cancelled.set()  # "Dummy, stop" while the app comes up
        r = d.wake_up()
        self.assertIn("stopped before Live", r["error"])
        self.assertNotIn("wake", link.calls)

    def test_a_new_wake_up_clears_an_old_stop(self):
        d, link, _, _ = make([UP])
        d.cancelled.set()
        self.assertTrue(d.wake_up()["ok"])


class SleepTests(unittest.TestCase):
    def test_sleep_parks_then_cuts_power(self):
        d, link, log, _ = make([AWAKE, {**AWAKE, "live": True, "limp": True, "awake": False}, DOWN])
        told = []
        d.on_bedtime = lambda ok, what: told.append((ok, what))
        r = d.put_to_bed()
        self.assertEqual(r, {"ok": True, "job": 9})
        self.assertEqual(log, [])  # nothing cut while he's still parking
        d.on_event({"kind": "done", "id": 9, "cmd": "relax", "ok": True,
                    "result": "Voice: relaxed in the rest pose"})
        self.assertEqual(log, ["close", "dummy off"])
        self.assertEqual(told, [(True, "parked, limp, and his power is off")])

    def test_sleep_refuses_power_cut_when_not_limp(self):
        d, link, log, _ = make([{**AWAKE, "live": False}])
        r = d.put_to_bed()
        self.assertIn("left his power on", r["error"])
        self.assertEqual(log, [])
        self.assertNotIn("sleep", link.calls)

    def test_a_park_that_fails_leaves_the_power_on(self):
        d, _, log, _ = make([AWAKE])
        told = []
        d.on_bedtime = lambda ok, what: told.append((ok, what))
        d.put_to_bed()
        d.on_event({"kind": "done", "id": 9, "cmd": "relax", "ok": False,
                    "result": "stopped before it finished"})
        self.assertEqual(log, [])
        self.assertFalse(told[0][0])
        self.assertIn("stays on", told[0][1])

    def test_already_limp_goes_straight_to_power_off(self):
        d, link, log, _ = make([{**UP, "limp": True}, DOWN])
        r = d.put_to_bed()
        self.assertEqual(r, {"ok": True, "done": "parked, limp, and his power is off"})
        self.assertEqual(log, ["close", "dummy off"])

    def test_no_server_cuts_power_only_if_just_seen_limp(self):
        d, link, log, clock = make([DOWN])
        self.assertIn("can't park him", d.put_to_bed()["error"])
        d.last_state, d.last_state_at = {"limp": True}, clock.t - 3600  # limp an hour ago: unknown now
        self.assertIn("can't park him", d.put_to_bed()["error"])
        self.assertEqual(log, [])
        d.last_state_at = clock.t - 5
        self.assertTrue(d.put_to_bed()["ok"])
        self.assertEqual(log, ["dummy off"])

    def test_no_server_says_the_outlet_is_still_on(self):
        # 16 Dec: refused, the model said "I'll cut it now", then "I did": say plainly it's on
        d, _, log, _ = make([DOWN])
        err = d.put_to_bed()["error"]
        self.assertIn("his outlet is still on", err)
        self.assertIn("tudor_says_parked", err)
        self.assertEqual(log, [])

    def test_no_server_cuts_power_on_tudors_word(self):
        d, _, log, _ = make([DOWN])
        r = d.put_to_bed(tudor_says_parked=True)
        self.assertEqual(r, {"ok": True, "done": "parked, limp, and his power is off"})
        self.assertEqual(log, ["dummy off"])

    def test_tudors_word_doesnt_outrank_an_app_that_sees_him_holding(self):
        d, link, log, _ = make([AWAKE])
        r = d.put_to_bed(tudor_says_parked=True)
        self.assertEqual(r, {"ok": True, "job": 9})  # parks first, as without it
        self.assertIn("sleep", link.calls)
        self.assertEqual(log, [])
        d, link, log, _ = make([{**AWAKE, "live": False}])
        self.assertIn("isn't parked", d.put_to_bed(tudor_says_parked=True)["error"])
        self.assertEqual(log, [])

    def test_a_done_that_beats_the_sleep_reply_still_finishes_bedtime(self):
        d, link, log, _ = make([AWAKE, {**AWAKE, "limp": True, "awake": False}, DOWN])
        told = []
        d.on_bedtime = lambda ok, what: told.append((ok, what))
        sleep = link.sleep

        def fast_sleep():
            d.on_event({"kind": "done", "id": 9, "cmd": "relax", "ok": True})  # the pump got it first
            return sleep()
        link.sleep = fast_sleep
        d.put_to_bed()
        self.assertEqual(log, ["close", "dummy off"])
        self.assertTrue(told[0][0])

    def test_other_events_are_ignored(self):
        d, _, log, _ = make([AWAKE])
        d.put_to_bed()
        d.on_event({"kind": "done", "id": 3, "ok": True})
        d.on_event({"kind": "live", "on": False})
        self.assertEqual(log, [])
        self.assertEqual(d.bed_job, 9)

    def test_a_bedtime_finishes_only_on_its_own_command(self):
        # a stale id (his app restarted, ids start over) on another job mustn't cut his power
        d, _, log, _ = make([AWAKE, {**AWAKE, "limp": True, "awake": False}, DOWN])
        d.put_to_bed()
        d.on_event({"kind": "done", "id": 9, "cmd": "wave", "ok": True})
        self.assertEqual(log, [])
        self.assertEqual(d.bed_job, 9)
        d.on_event({"kind": "done", "id": 9, "cmd": "relax", "ok": True})
        self.assertEqual(log, ["close", "dummy off"])


class ForgetJobsTests(unittest.TestCase):
    """His app restarted: his job ids start over at 1."""

    def test_a_pending_bedtime_is_forgotten(self):
        d, _, log, _ = make([AWAKE])
        d.put_to_bed()
        self.assertTrue(d.forget_jobs(0))
        self.assertIsNone(d.bed_job)
        self.assertFalse(d.forget_jobs(0))

    def test_an_old_runs_early_done_is_forgotten(self):
        d, _, log, _ = make([AWAKE, {**AWAKE, "limp": True, "awake": False}, DOWN])
        d.early_done = {9: {"kind": "done", "id": 9, "cmd": "relax", "ok": True}}  # the old run's 9
        d.forget_jobs(0)
        d.put_to_bed()  # the new run's job 9
        self.assertEqual(log, [])
        self.assertEqual(d.bed_job, 9)

    def test_a_bedtime_sent_after_contact_was_lost_is_the_new_runs(self):
        d, _, log, _ = make([AWAKE])
        breaks = {"n": 1}
        d.breaks = lambda: breaks["n"]
        d.put_to_bed()  # the pump had lost contact once: this went to whoever answers now
        self.assertFalse(d.forget_jobs(1))
        self.assertEqual(d.bed_job, 9)
        self.assertTrue(d.forget_jobs(2))  # sent before the last break: the old run's
        self.assertIsNone(d.bed_job)


if __name__ == "__main__":
    unittest.main()


class RunDetachedTests(unittest.TestCase):
    """The command Appy opens Dummy's app with (live 13 Dec: "wake him" never reached the launcher)."""

    def test_a_tilde_inside_the_command_is_expanded(self):
        import os
        from unittest import mock
        from robots import dummy
        with mock.patch.object(dummy.subprocess, "Popen") as popen:
            dummy.run_detached(dummy.DEFAULT_APP_CMD)()
        argv = popen.call_args.args[0]
        self.assertEqual(argv[:3], ["/usr/bin/python3", "-I", "-S"])
        self.assertEqual(argv[3], os.path.expanduser("~/.local/share/dummy/app/desktop/launcher.py"))
        self.assertNotIn("~", " ".join(argv))

    def test_a_leading_tilde_still_works(self):
        import os
        from unittest import mock
        from robots import dummy
        with mock.patch.object(dummy.subprocess, "Popen") as popen:
            dummy.run_detached("~/bin/thing --flag")()
        self.assertEqual(popen.call_args.args[0], [os.path.expanduser("~/bin/thing"), "--flag"])
