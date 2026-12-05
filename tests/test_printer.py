import tempfile
import unittest
from pathlib import Path

from printer import CANCEL_CODES, Event, PrintEvents, Told, error_words, merge, summarize

CANCEL = 0x0300400C


def report(state, job="J1", file="dummy_gripper_v3", percent=0, left=0, error=0):
    """A full `print` object as the A1 sends it (the fields Appy reads)."""
    return {"gcode_state": state, "task_id": job, "subtask_id": job + "-sub", "subtask_name": file,
            "mc_percent": percent, "mc_remaining_time": left, "print_error": error,
            "layer_num": 3, "total_layer_num": 120, "hms": [],
            "lights_report": [{"node": "chamber_light", "mode": "off"}]}


def s(state, **kw):
    return summarize(merge({}, report(state, **kw)))


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "printer_told.json"
        self.told = Told(self.path)

    def tearDown(self):
        self._tmp.cleanup()


class SummaryTests(Base):
    def test_partial_updates_merge(self):
        f = merge({}, report("RUNNING", percent=10, left=40))
        f = merge(f, {"mc_percent": 64})
        got = summarize(f)
        self.assertEqual((got["state"], got["percent"], got["minutes_left"], got["file"]),
                         ("printing", 64, 40, "dummy_gripper_v3"))
        self.assertEqual((got["layer"], got["layers"], got["job"]), (3, 120, "J1"))

    def test_states_and_cancel(self):
        self.assertIn(CANCEL, CANCEL_CODES)
        self.assertEqual(summarize(None)["state"], "off")
        self.assertEqual(s("FAILED", error=CANCEL)["state"], "cancelled")
        self.assertEqual(s("FAILED", error=0x0C0003)["state"], "failed")
        self.assertEqual(s("WEIRD")["state"], "idle")
        for raw, state in (("IDLE", "idle"), ("PREPARE", "preparing"), ("SLICING", "preparing"),
                           ("RUNNING", "printing"), ("PAUSE", "paused"), ("FINISH", "finished")):
            self.assertEqual(s(raw)["state"], state)

    def test_off_has_the_same_keys(self):
        self.assertEqual(set(summarize(None)), set(s("IDLE")))

    def test_light(self):
        self.assertIs(s("IDLE")["light"], False)
        f = merge({}, {"lights_report": [{"node": "chamber_light", "mode": "on"}]})
        self.assertIs(summarize(f)["light"], True)
        self.assertIsNone(summarize(merge({}, {"gcode_state": "IDLE"}))["light"])

    def test_the_job_falls_back(self):
        f = merge({}, {"gcode_state": "RUNNING", "subtask_id": "S9", "subtask_name": "x"})
        self.assertEqual(summarize(f)["job"], "S9")
        self.assertEqual(summarize(merge({}, {"gcode_state": "RUNNING", "subtask_name": "x"}))["job"], "x")

    def test_failure_reason(self):
        self.assertEqual(s("FAILED", error=0x0C0003)["error"], "the printer reports an error")
        self.assertIsNone(s("RUNNING")["error"])

    def test_news_and_asked_follow_told(self):
        f = merge({}, report("FINISH"))
        self.assertTrue(summarize(f, self.told)["news"])
        self.told.add("J1", "finished")
        self.assertFalse(summarize(f, self.told)["news"])
        self.assertFalse(summarize(f, self.told)["asked"])
        self.told.add("J1", "asked")
        self.assertTrue(summarize(f, self.told)["asked"])
        self.assertFalse(summarize(merge({}, report("RUNNING")), self.told)["news"])

    def test_error_words(self):
        self.assertIsNone(error_words(0, []))
        self.assertEqual(error_words(0x12345678, []), "the printer reports an error")


class ToldTests(Base):
    def test_told_survives_and_forgets_old_jobs(self):
        self.told.add("J1", "started")
        self.assertTrue(Told(self.path).has("J1", "started"))
        self.assertFalse(Told(self.path).has("J1", "finished"))
        for i in range(2, 32):
            self.told.add(f"J{i}", "started")
        again = Told(self.path)
        self.assertFalse(again.has("J1", "started"))      # the 31st job pushed the first out
        self.assertTrue(again.has("J31", "started"))

    def test_an_unreadable_file_is_empty(self):
        self.path.write_text("{not json")
        self.assertFalse(Told(self.path).has("J1", "started"))


class EventTests(Base):
    def kinds(self, ev, *summaries):
        return [e.kind for x in summaries for e in ev.update(x)]

    def test_a_print_start_to_finish(self):
        ev = PrintEvents(self.told)
        self.assertEqual(ev.update(s("IDLE")), [])                       # the baseline
        self.assertEqual(self.kinds(ev, s("PREPARE"), s("RUNNING"), s("PAUSE"), s("RUNNING"),
                                    s("FINISH")), ["started", "paused", "finished"])

    def test_the_events_carry_the_facts(self):
        ev = PrintEvents(self.told)
        ev.update(s("IDLE"))
        started = ev.update(s("RUNNING", left=134))[0]
        self.assertEqual(started, Event("started", "J1", "dummy_gripper_v3", 134, None))
        failed = ev.update(s("FAILED", error=0x0C0003))[0]
        self.assertEqual((failed.kind, failed.reason), ("failed", "the printer reports an error"))

    def test_restart_mid_print_is_no_start(self):
        self.assertEqual(PrintEvents(self.told).update(s("RUNNING")), [])

    def test_a_finish_never_seen_is_said_once(self):     # overnight, Appy off
        self.assertEqual(self.kinds(PrintEvents(self.told), s("FINISH")), ["finished"])
        self.told.add("J1", "finished")
        self.assertEqual(PrintEvents(self.told).update(s("FINISH")), [])

    def test_a_told_failure_isnt_said_again(self):
        self.told.add("J1", "failed")
        ev = PrintEvents(self.told)
        ev.update(s("RUNNING"))
        self.assertEqual(ev.update(s("FAILED", error=1)), [])

    def test_a_cancel_says_nothing(self):
        ev = PrintEvents(self.told)
        ev.update(s("IDLE"))
        self.assertEqual(self.kinds(ev, s("RUNNING"), s("FAILED", error=CANCEL)), ["started"])

    def test_power_cut_mid_print_says_nothing(self):
        ev = PrintEvents(self.told)
        ev.update(s("RUNNING"))
        self.assertEqual(self.kinds(ev, summarize(None), s("IDLE")), [])

    def test_reconnect_mid_print_is_no_new_start(self):
        ev = PrintEvents(self.told)
        ev.update(s("IDLE"))
        self.assertEqual(self.kinds(ev, s("RUNNING"), summarize(None), s("RUNNING")), ["started"])

    def test_a_told_start_isnt_said_again(self):     # Appy restarted between PREPARE and RUNNING
        self.told.add("J1", "started")
        ev = PrintEvents(self.told)
        ev.update(s("IDLE", job="J0"))
        self.assertEqual(ev.update(s("RUNNING")), [])

    def test_same_file_twice_is_two_prints(self):
        ev = PrintEvents(self.told)
        ev.update(s("IDLE"))
        got = self.kinds(ev, s("RUNNING", job="J1"), s("FINISH", job="J1"),
                         s("RUNNING", job="J2"), s("FINISH", job="J2"))
        self.assertEqual(got, ["started", "finished", "started", "finished"])

    def test_a_new_job_straight_from_finished(self):
        ev = PrintEvents(self.told)
        ev.update(s("FINISH", job="J1"))  # baseline: an untold finish
        self.assertEqual(self.kinds(ev, s("PREPARE", job="J2")), ["started"])


if __name__ == "__main__":
    unittest.main()
