"""alarms.py: due desk reminders said out loud (4.4 PR 2), in focus mode too (Tudor, 12 Dec)."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import alarms


def item(id, text, remind, kind="reminder", project=None):
    return {"id": id, "text": text, "kind": kind, "remind": remind, "project": project}


class AlarmsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Path(self._tmp.name) / "alarms.json"
        self.store.write_text("{}", encoding="utf-8")  # a running Appy; first run: its own test
        self.now = datetime(2026, 12, 12, 15, 0)
        self.items = []
        self.agenda = lambda: {"items": self.items, "total": len(self.items)}
        self.present, self.mode = True, "banter"
        self.queued = []

    def alarms(self):
        return alarms.Alarms(agenda=lambda: self.agenda(), is_present=lambda: self.present,
                             mode=lambda: self.mode, queue=self.queued.append, store=self.store,
                             clock=lambda: self.now)

    def test_due_reminder_is_queued_once(self):
        self.items = [item("r-1", "call the dentist", "2026-12-12 15:00")]
        a = self.alarms()
        a.check()
        a.check()  # queued, not said yet: not queued again
        self.assertEqual(len(self.queued), 1)
        self.assertIn("call the dentist", self.queued[0])
        a.result(True)
        a.check()
        self.alarms().check()  # a restart doesn't repeat it either
        self.assertEqual(len(self.queued), 1)

    def test_a_failed_turn_says_it_again(self):
        # review: run_turn never raises; an LLM error left it marked fired and never said
        self.items = [item("r-1", "call the dentist", "2026-12-12 15:00")]
        a = self.alarms()
        a.check()
        a.result(False)
        self.now += timedelta(seconds=alarms.RETRY_S[0])
        a.check()
        self.assertEqual(len(self.queued), 2)

    def test_the_tries_are_spaced_out_while_the_model_is_away(self):
        # each try shuts the ear until the server is given up on: not at every poll
        self.items = [item("r-1", "call the dentist", "2026-12-12 15:00")]
        a = self.alarms()
        for _ in range(120):  # an hour of polls
            before = len(self.queued)
            a.check()
            if len(self.queued) > before:
                a.result(False)
            self.now += timedelta(seconds=alarms.POLL_S)
        self.assertTrue(5 <= len(self.queued) <= 15, len(self.queued))

    def test_another_reminder_does_not_wait_for_the_failed_one(self):
        self.items = [item("r-1", "call the dentist", "2026-12-12 15:00")]
        a = self.alarms()
        a.check()
        a.result(False)
        self.items.append(item("r-2", "take the pizza out", "2026-12-12 15:00"))
        a.check()
        self.assertEqual(len(self.queued), 2)
        self.assertIn("pizza", self.queued[1])
        self.assertNotIn("dentist", self.queued[1])

    def test_put_off_because_he_left_it_comes_as_soon_as_he_is_back(self):
        self.items = [item("r-1", "call the dentist", "2026-12-12 15:00")]
        a = self.alarms()
        a.check()
        self.present = False
        a.result(False)  # main.py: he left the room before it was said
        self.present = True
        a.check()
        self.assertEqual(len(self.queued), 2)

    def test_quitting_before_it_was_said_says_it_next_start(self):
        self.items = [item("r-1", "call the dentist", "2026-12-12 15:00")]
        self.alarms().check()  # queued, then Appy quit
        self.alarms().check()
        self.assertEqual(len(self.queued), 2)

    def test_first_run_doesnt_flood_old_reminders(self):
        # review: with no store yet, weeks of past reminders came due at once
        self.store.unlink()
        self.items = [item("r-old", "renew the domain", "2026-11-20 10:00"),
                      item("r-new", "call the dentist", "2026-12-12 14:30")]
        self.alarms().check()
        self.assertEqual(len(self.queued), 1)
        self.assertNotIn("renew the domain", self.queued[0])
        self.assertIn("call the dentist", self.queued[0])

    def test_hours_not_hundreds_of_minutes(self):
        text = alarms.alarm_turn([("call the dentist", None, "2026-12-12 11:00")], self.now, "banter")
        self.assertIn("11:00, about 4 h ago", text)

    def test_not_yet_due_is_not(self):
        self.items = [item("r-1", "call the dentist", "2026-12-12 15:30")]
        self.alarms().check()
        self.assertEqual(self.queued, [])

    def test_date_only_is_due_from_nine(self):
        self.items = [item("r-1", "order filament", "2026-12-12")]
        self.now = datetime(2026, 12, 12, 8, 59)
        a = self.alarms()
        a.check()
        self.assertEqual(self.queued, [])
        self.now = datetime(2026, 12, 12, 9, 0)
        a.check()
        self.assertEqual(len(self.queued), 1)

    def test_focus_mode_still_says_it(self):
        self.mode = "focus"
        self.items = [item("r-1", "call the dentist", "2026-12-12 15:00")]
        self.alarms().check()
        self.assertEqual(len(self.queued), 1)
        self.assertIn("One short line", self.queued[0])

    def test_out_of_the_room_waits_then_says_it(self):
        self.present = False
        self.items = [item("r-1", "call the dentist", "2026-12-12 14:00")]
        a = self.alarms()
        a.check()
        self.assertEqual(self.queued, [])
        self.present = True
        a.check()
        self.assertEqual(len(self.queued), 1)

    def test_pushed_reminder_fires_again(self):
        self.items = [item("r-1", "call the dentist", "2026-12-12 14:00")]
        a = self.alarms()
        a.check()
        a.result(True)
        self.items = [item("r-1", "call the dentist", "2026-12-12 14:30")]
        a.check()
        self.assertEqual(len(self.queued), 2)

    def test_several_due_are_one_turn_oldest_first(self):
        self.items = [item("r-2", "feed the cat", "2026-12-12 14:30"),
                      item("r-1", "call the dentist", "2026-12-12 13:00", project="fifi")]
        self.alarms().check()
        self.assertEqual(len(self.queued), 1)
        text = self.queued[0]
        self.assertLess(text.index("call the dentist"), text.index("feed the cat"))
        self.assertIn("fifi", text)

    def test_a_task_with_a_remind_time_counts(self):
        self.items = [item("t-1", "flash the ESP32", "2026-12-12 15:00", kind="task")]
        self.alarms().check()
        self.assertEqual(len(self.queued), 1)

    def test_agenda_unreachable_queues_nothing(self):
        def boom():
            raise OSError("mac down")
        for agenda in (lambda: None, boom, lambda: {"error": "nope"}):
            with self.subTest(agenda=agenda):
                self.agenda = agenda
                with mock.patch("builtins.print"):
                    self.alarms().check()
                self.assertEqual(self.queued, [])

    def test_broken_store_is_empty(self):
        self.store.write_text("{", encoding="utf-8")
        self.items = [item("r-1", "call the dentist", "2026-12-12 15:00")]
        a = self.alarms()
        a.check()
        a.result(True)
        self.assertEqual(len(self.queued), 1)
        self.assertEqual(json.loads(self.store.read_text(encoding="utf-8")),
                         {"r-1": "2026-12-12 15:00"})

    def test_ticked_off_items_are_forgotten(self):
        self.items = [item("r-1", "call the dentist", "2026-12-12 14:00")]
        a = self.alarms()
        a.check()
        a.result(True)
        self.items = [item("r-2", "feed the cat", "2026-12-12 14:30")]
        a.check()
        a.result(True)
        self.assertNotIn("r-1", json.loads(self.store.read_text(encoding="utf-8")))

    def test_turn_says_not_by_name_and_nothing_about_tools(self):
        # review: "don't call tools" stays in the history and stops his "push it to 4" next
        # turn; main.py runs the alarm talk-only instead
        text = alarms.alarm_turn([("call the dentist", None, "2026-12-12 15:00")],
                                 self.now, "banter")
        self.assertTrue(text.startswith("[alarm] "))
        self.assertIn("Don't call him by name.", text)
        self.assertNotIn("tool", text.lower())
        self.assertNotIn("tick", text.lower())
        self.assertIn("15:00, now", text)

    def test_yesterday_says_so(self):
        text = alarms.alarm_turn([("call the dentist", None, "2026-12-11 10:00")],
                                 self.now, "banter")
        self.assertIn("yesterday 10:00", text)


if __name__ == "__main__":
    unittest.main()
