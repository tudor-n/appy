import tempfile
import unittest
from pathlib import Path

from printer import Event, Told
from printer_news import HELLO_WAIT_S, SETTLE_S, PrinterNews

STARTED = Event("started", "J1", "dummy_gripper_v3", 134, None)
FINISHED = Event("finished", "J1", "dummy_gripper_v3", 0, None)
FAILED = Event("failed", "J1", "dummy_gripper_v3", 0, "out of filament")
PAUSED = Event("paused", "J1", "dummy_gripper_v3", 40, "out of filament")


class NewsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.told = Told(Path(self._tmp.name) / "told.json")
        self.t, self.mode, self.here, self.queued = 1000.0, "banter", True, []
        self.now = None  # the printer's summary right now (None: not checked)
        self.news = PrinterNews(lambda source, text: self.queued.append((source, text)),
                                lambda: self.mode, lambda: self.here, self.told,
                                projects=lambda: ["Appy", "DUMMY"], quiet_s=5.0,
                                clock=lambda: self.t, current=lambda: self.now)

    def tearDown(self):
        self._tmp.cleanup()

    def run_for(self, seconds, step=0.5):
        end = self.t + seconds
        while self.t < end - 1e-9:
            self.t += step
            self.news.tick()

    def test_said_after_the_quiet_window(self):
        self.news.turn_done()
        self.news.event(FINISHED)
        self.run_for(4.5)
        self.assertEqual(self.queued, [])
        self.run_for(0.5)
        self.assertEqual(len(self.queued), 1)
        source, text = self.queued[0]
        self.assertEqual(source, "printer")
        self.assertIn("dummy_gripper_v3", text)

    def test_news_another_appy_kept_is_told_here_once(self):
        raw = {"kind": "finished", "job": "J1", "file": "gripper", "reason": None, "at": 5.0}
        self.news.take_over(raw)
        self.news.take_over(raw)
        self.run_for(10)
        self.assertEqual(len(self.queued), 1)
        self.news.result(True)
        self.news.take_over(raw)  # told by now
        self.assertEqual(self.news.untold(), [])

    def test_a_kept_pause_that_is_over_or_told_isnt_news(self):
        raw = {"kind": "paused", "job": "J1", "file": "gripper", "reason": "out of filament", "at": 5.0}
        self.now = {"job": "J1", "state": "printing"}
        self.news.take_over(raw)
        self.assertEqual(self.news.untold(), [])
        self.now = {"job": "J1", "state": "paused"}
        self.news.take_over(raw)
        self.assertEqual([(e["kind"], e["at"]) for e in self.news.untold()], [("paused", 5.0)])
        self.news.told("J1", "paused@6")
        self.news.take_over(raw)
        self.assertEqual(self.news.untold(), [])

    def test_a_start_kept_through_focus_is_old_news(self):
        # said three hours later: "just started, about 2 h to go", and of a print he'd cancelled too
        for state, wait, said in (("cancelled", 60, 0), ("printing", 60, 1), ("printing", 3600, 0)):
            self.setUp()
            self.addCleanup(self._tmp.cleanup)
            self.mode, self.now = "focus", {"job": "J1", "state": "printing"}
            self.news.event(STARTED)
            self.run_for(wait)
            self.now, self.mode = {"job": "J1", "state": state}, "banter"
            self.run_for(10)
            self.assertEqual(len(self.queued), said, (state, wait))

    def test_a_line_the_model_couldnt_say_waits_before_the_next_try(self):
        # the model's server down: every try shut the ear for 30 s, one after the other
        self.news.event(FINISHED)
        self.run_for(10)
        self.news.recheck()  # main: about to say it
        self.news.result(False)
        self.run_for(50)
        self.assertEqual(len(self.queued), 1)
        self.run_for(20)
        self.assertEqual(len(self.queued), 2)
        self.news.recheck()
        self.news.result(False)
        self.run_for(280)
        self.assertEqual(len(self.queued), 2)
        self.run_for(30)
        self.news.result(False)  # dropped, he spoke: that's no failure
        self.run_for(10)
        self.assertEqual(len(self.queued), 4)

    def test_new_news_doesnt_wait_for_an_older_lines_next_try(self):
        # a finish that failed three times held back the next print's failure for 15 minutes
        self.news.event(FINISHED)
        for _ in range(3):
            self.run_for(1000)
            self.news.recheck()
            self.news.result(False)
        said = len(self.queued)
        self.news.event(Event("failed", "J2", "plate", 0, "out of filament"))
        self.run_for(60)
        self.assertEqual(len(self.queued), said + 1)

    def test_a_line_he_talked_over_is_no_failure(self):
        self.news.event(FINISHED)
        self.run_for(10)
        self.news.recheck()
        self.news.result(False, cut=True)
        self.run_for(20)
        self.assertEqual(len(self.queued), 2)

    def test_a_line_he_was_told_to_stop_waits_five_minutes(self):
        self.news.event(FINISHED)
        self.run_for(10)
        self.news.recheck()
        self.news.result(False, cut=True, hushed=True)
        self.run_for(100)
        self.news.event(Event("finished", "J9", "other_part", 0, None))  # that one's news, by itself
        self.run_for(10)
        self.assertEqual(len(self.queued), 2)
        self.assertIn("other_part", self.queued[1][1])
        self.assertNotIn("dummy_gripper_v3", self.queued[1][1])
        self.news.result(True)
        self.run_for(180)
        self.assertEqual(len(self.queued), 2)
        self.run_for(20)
        self.assertIn("dummy_gripper_v3", self.queued[2][1])

    def test_so_does_news_in_a_hello_that_was_hushed(self):
        self.here = False
        self.news.event(FINISHED)
        self.run_for(5)
        self.here = True
        self.assertIn("dummy_gripper_v3", self.news.take_kept())
        self.news.hello_result(False, hushed=True)
        self.run_for(290)
        self.assertEqual(self.queued, [])
        self.run_for(20)
        self.assertEqual(len(self.queued), 1)

    def test_the_same_pause_again_at_once_waits_and_is_said_once_more_if_it_lasts(self):
        self.now = {"job": "J1", "state": "paused"}
        self.news.event(PAUSED)
        self.run_for(10)
        self.news.result(True)
        self.news.event(PAUSED)  # he tried to resume it, and it stopped again
        self.run_for(560)
        self.assertEqual(len(self.queued), 1)
        self.run_for(60)
        self.assertEqual(len(self.queued), 2)

    def test_the_same_pause_again_is_over_by_then(self):
        self.now = {"job": "J1", "state": "paused"}
        self.news.event(PAUSED)
        self.run_for(10)
        self.news.result(True)
        self.news.event(PAUSED)
        self.now = {"job": "J1", "state": "printing"}
        self.run_for(700)
        self.assertEqual(len(self.queued), 1)

    def test_another_reason_or_a_later_pause_is_said(self):
        for reason, wait in (("the printer reports an error", 10), ("out of filament", 200)):
            self.now = {"job": "J1", "state": "paused"}
            self.news.event(PAUSED)
            self.run_for(10)
            self.news.result(True)
            self.run_for(wait)
            said = len(self.queued)
            self.news.event(Event("paused", "J1", "dummy_gripper_v3", 40, reason))
            self.run_for(10)
            self.assertEqual(len(self.queued), said + 1, reason)
            self.news.result(True)
            self.run_for(1000)

    def test_a_pause_told_by_the_hello_isnt_said_again(self):
        self.now = {"job": "J1", "state": "paused"}
        self.here = False
        self.news.event(PAUSED)
        self.run_for(5)
        self.here = True
        self.assertIn("out of filament", self.news.take_kept())
        self.news.hello_result(True)
        self.news.event(PAUSED)
        self.run_for(100)
        self.assertEqual(self.queued, [])

    def test_several_finishes_are_one_line(self):
        jobs = [Event("finished", f"J{n}", f"part_{n}", 0, None) for n in range(3)]
        for event in jobs:
            self.news.event(event)
        self.run_for(10)
        self.assertEqual(len(self.queued), 1)
        for n in range(3):
            self.assertIn(f"part_{n}", self.queued[0][1])
        self.news.result(False)  # he spoke: all of them come again
        self.run_for(10)
        self.assertEqual(len(self.queued), 2)
        self.news.result(True)
        self.assertTrue(all(self.told.has(f"J{n}", "finished") for n in range(3)))
        self.run_for(300)
        self.assertEqual(len(self.queued), 2)

    def test_a_finish_in_the_queued_line_is_told_once(self):
        for n in range(3):
            self.news.event(Event("finished", f"J{n}", f"part_{n}", 0, None))
        self.run_for(10)
        self.news.take_over({"kind": "finished", "job": "J2", "file": "part_2", "reason": None, "at": 5.0})
        self.assertEqual(self.news.untold(), [])  # it's in the line that's about to be said
        self.news.told("J2", "finished")          # the board's Appy said that one meanwhile
        line = self.news.recheck()
        self.assertIn("part_1", line)
        self.assertNotIn("part_2", line)
        self.news.result(True)
        self.assertIsNone(self.news.recheck())
        self.run_for(300)
        self.assertEqual(len(self.queued), 1)

    def test_a_malformed_one_is_ignored(self):
        for raw in ({}, {"kind": "started", "job": "J", "file": "f", "at": 1}, {"kind": "failed", "job": 3, "file": "f", "at": 1},
                    {"kind": "failed", "job": "J", "file": "f", "at": True}):
            self.news.take_over(raw)
        self.assertEqual(self.news.untold(), [])

    def test_never_over_him(self):
        self.run_for(10)
        self.news.turn_started()
        self.news.event(FINISHED)
        self.run_for(60)
        self.assertEqual(self.queued, [])
        self.news.turn_done()
        self.run_for(5)
        self.assertEqual(len(self.queued), 1)

    def test_a_queued_line_told_elsewhere_is_withdrawn(self):
        # the board's lite Appy told it while this one was starting (handover.py)
        self.run_for(10)
        self.news.event(FINISHED)
        self.run_for(1)
        self.assertTrue(self.news.waiting())
        self.news.told("J1", "finished")
        self.assertFalse(self.news.waiting())
        self.news.result(False)  # dropped as stale: it doesn't come back either
        self.run_for(200)
        self.assertEqual(len(self.queued), 1)

    def test_a_hello_dropped_after_it_was_told_elsewhere_keeps_nothing(self):
        self.here = False
        self.news.event(FINISHED)
        self.run_for(1)
        self.assertIsNotNone(self.news.take_kept())
        self.news.told("J1", "finished")
        self.news.hello_result(False)
        self.here = True
        self.run_for(HELLO_WAIT_S + 10)
        self.assertEqual(self.queued, [])

    def test_dropped_comes_again_said_is_done(self):
        self.run_for(10)
        self.news.event(FINISHED)
        self.run_for(1)
        self.assertEqual(len(self.queued), 1)
        self.run_for(10)
        self.assertEqual(len(self.queued), 1)            # one at a time: waits for the answer
        self.news.result(False)                          # he spoke meanwhile
        self.run_for(1)
        self.assertEqual(len(self.queued), 2)
        self.news.result(True)
        self.assertTrue(self.told.has("J1", "finished"))
        self.run_for(30)
        self.assertEqual(len(self.queued), 2)

    def test_an_answer_that_never_comes_frees_it(self):
        self.run_for(10)
        self.news.event(FINISHED)
        self.run_for(1)
        self.run_for(121)
        self.assertEqual(len(self.queued), 2)

    def test_one_at_a_time_latest_per_print(self):
        self.news.turn_started()
        self.news.event(STARTED)
        self.news.event(FINISHED)
        self.news.turn_done()
        self.run_for(10)
        self.assertEqual(len(self.queued), 1)
        self.assertIn("finished", self.queued[0][1])

    def test_out_of_the_room_it_waits_for_the_hello(self):
        self.here = False
        self.news.event(FINISHED)
        self.run_for(30)
        self.assertEqual(self.queued, [])
        self.here = True
        kept = self.news.take_kept()
        self.assertIn("finished dummy_gripper_v3 while he was out", kept)
        self.assertFalse(self.told.has("J1", "finished"))        # not before the hello is said
        self.news.hello_result(True)
        self.assertTrue(self.told.has("J1", "finished"))
        self.run_for(30)
        self.assertEqual(self.queued, [])
        self.assertIsNone(self.news.take_kept())

    def test_a_dropped_hello_keeps_the_news(self):    # final review I-1
        self.here = False
        self.news.event(FAILED)
        self.run_for(5)
        self.here = True
        self.assertIn("out of filament", self.news.take_kept())
        self.news.hello_result(False)                          # the hello went stale
        self.assertFalse(self.told.has("J1", "failed"))
        self.run_for(HELLO_WAIT_S + 1)
        self.assertEqual(len(self.queued), 1)
        self.assertIn("out of filament", self.queued[0][1])

    def test_a_hello_never_reported_frees_the_news(self):
        self.here = False
        self.news.event(FINISHED)
        self.run_for(1)
        self.here = True
        self.news.take_kept()
        self.run_for(125)
        self.assertEqual(len(self.queued), 1)

    def test_a_failure_that_turned_out_a_cancel_is_dropped(self):    # final review I-3
        self.run_for(10)
        self.news.event(FAILED)
        self.now = {"state": "cancelled", "job": "J1"}           # the cancel code came next
        self.run_for(10)
        self.assertEqual(self.queued, [])

    def test_a_pause_resumed_before_it_was_said_is_dropped(self):
        self.news.turn_started()
        self.news.event(PAUSED)
        self.now = {"state": "printing", "job": "J1"}
        self.news.turn_done()
        self.run_for(10)
        self.assertEqual(self.queued, [])

    def test_a_failure_waits_a_moment_for_the_cancel_code(self):
        self.run_for(10)
        self.news.event(FAILED)
        self.now = {"state": "failed", "job": "J1"}
        self.run_for(SETTLE_S - 0.5)
        self.assertEqual(self.queued, [])
        self.run_for(1)
        self.assertEqual(len(self.queued), 1)

    def test_back_without_a_hello_says_it_itself(self):
        self.here = False
        self.news.event(FAILED)
        self.run_for(5)
        self.here = True
        self.run_for(HELLO_WAIT_S - 1)
        self.assertEqual(self.queued, [])
        self.run_for(2)
        self.assertEqual(len(self.queued), 1)
        self.assertIn("out of filament", self.queued[0][1])

    def test_focus(self):
        self.mode = "focus"
        self.run_for(10)
        self.news.event(FINISHED)
        self.run_for(30)
        self.assertEqual(self.queued, [])                # waits for banter
        self.news.event(Event("failed", "J2", "plate", 0, "out of filament"))
        self.run_for(SETTLE_S + 0.5)
        self.assertEqual(len(self.queued), 1)            # a failure is said in focus
        self.assertIn("plate", self.queued[0][1])
        self.news.result(True)
        self.mode = "banter"
        self.run_for(1)
        self.assertEqual(len(self.queued), 2)
        self.assertIn("dummy_gripper_v3", self.queued[1][1])

    def test_paused_in_focus(self):
        self.mode = "focus"
        self.run_for(10)
        self.news.event(PAUSED)
        self.run_for(SETTLE_S + 0.5)
        self.assertEqual(len(self.queued), 1)

    def test_told_elsewhere_drops_it(self):
        self.news.turn_started()
        self.news.event(FINISHED)
        self.news.told("J1", "finished")                 # the corner remark said it
        self.news.turn_done()
        self.run_for(10)
        self.assertEqual(self.queued, [])

    def test_already_told_isnt_queued(self):
        self.told.add("J1", "finished")
        self.run_for(10)
        self.news.event(FINISHED)
        self.run_for(10)
        self.assertEqual(self.queued, [])

    def test_started_asks_once(self):
        self.run_for(10)
        self.news.event(STARTED)
        self.run_for(1)
        self.assertIn("Appy, DUMMY", self.queued[0][1])
        self.news.result(True)
        self.assertTrue(self.told.has("J1", "asked"))
        self.assertTrue(self.told.has("J1", "started"))

    def test_a_broken_projects_reader_is_no_crash(self):
        def broken():
            raise RuntimeError("desk down")
        news = PrinterNews(lambda s, t: self.queued.append((s, t)), lambda: "banter",
                           lambda: True, self.told, projects=broken, clock=lambda: self.t)
        self.run_for(10)
        news.event(STARTED)
        self.t += 10
        news.tick()
        self.assertEqual(len(self.queued), 1)


if __name__ == "__main__":
    unittest.main()
