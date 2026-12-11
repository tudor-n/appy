from __future__ import annotations

import unittest
from datetime import date

from appy_memory.desk_files import (
    Item, agenda_key, append_dated, check_when, format_item, label, parse_item,
    parse_journal, parse_notes, parse_spec, remove_spec_line, set_spec_line, spec_lines,
    when_date,
)


class DeskFilesTest(unittest.TestCase):
    SPEC = "# Dummy\n- Wrist servo: MG996R\n- Power: 6 V\n- PETG gripper\n## Old\n- power: 5 V\n"

    def test_remove_spec_line_by_key_any_case_everywhere(self):
        text, gone = remove_spec_line(self.SPEC, "power")
        self.assertEqual(gone, ["Power: 6 V", "power: 5 V"])
        self.assertEqual(text, "# Dummy\n- Wrist servo: MG996R\n- PETG gripper\n## Old\n")

    def test_remove_spec_line_by_the_whole_line_or_a_plain_bullet(self):
        self.assertEqual(remove_spec_line(self.SPEC, "- Wrist servo: something else")[1],
                         ["Wrist servo: MG996R"])
        text, gone = remove_spec_line(self.SPEC, "petg GRIPPER")
        self.assertEqual(gone, ["PETG gripper"])
        self.assertNotIn("PETG", text)

    def test_remove_spec_line_that_isnt_there(self):
        for which in ("Frame", "", "  ", "Dummy", "Old"):  # (nor the title or a heading)
            with self.subTest(which):
                self.assertEqual(remove_spec_line(self.SPEC, which), (self.SPEC, []))
    def test_item_round_trip(self):
        line = "- [ ] Order two more servos · due 2026-12-05 · prio high · id t-3f2a"
        item = parse_item(line)
        self.assertEqual((item.kind, item.text, item.due, item.prio, item.id, item.done),
                         ("task", "Order two more servos", "2026-12-05", "high", "t-3f2a", False))
        self.assertEqual(format_item(item), line)

    def test_reminder_and_done(self):
        r = parse_item("- [x] Call the dentist · remind 2026-12-05 10:00 · id r-91c0 · done 2026-12-05")
        self.assertEqual((r.kind, r.remind, r.done, r.done_on), ("reminder", "2026-12-05 10:00", True, "2026-12-05"))
        self.assertEqual(format_item(r), "- [x] Call the dentist · remind 2026-12-05 10:00 · id r-91c0 · done 2026-12-05")

    def test_normal_prio_is_not_written(self):
        self.assertNotIn("prio", format_item(Item("t-0001", "task", "x", False, None, None)))

    def test_non_items_are_none(self):
        for line in ("# Dummy", "", "- a note", "- [ ] no id here", "random text"):
            self.assertIsNone(parse_item(line))

    def test_windows_line_ending_still_parses(self):
        self.assertEqual(parse_item("- [ ] x · id t-00a1\r").id, "t-00a1")

    def test_check_when(self):
        self.assertEqual(check_when("2026-12-05"), "2026-12-05")
        self.assertEqual(check_when("2026-12-05 9:00"), "2026-12-05 09:00")
        for bad in ("Friday", "2026-13-01", "05/12/2026", "2026-12-05T10:00", "2026-12-05 25:00"):
            with self.assertRaisesRegex(ValueError, "YYYY-MM-DD or YYYY-MM-DD HH:MM"):
                check_when(bad)

    def test_when_date(self):
        self.assertEqual(when_date("2026-12-05 10:00"), date(2026, 12, 5))

    def test_spec_replaces_by_key_anywhere(self):
        text = "# Dummy\n## Hardware\n- Wrist servo: MG90S\n## General\n- Version: v0.8\n"
        new, old = set_spec_line(text, "Dummy", "wrist servo: MG996R")
        self.assertIn("- wrist servo: MG996R", new.split("## General")[0])
        self.assertEqual(old, "MG90S")

    def test_a_spec_is_one_list(self):
        # Tudor (2026-12-04): one list, no sections (Gemma made up "Hardware Specs")
        new, old = set_spec_line("", "Dummy", "Controller: ESP32-S3")
        self.assertEqual(new, "# Dummy\n- Controller: ESP32-S3\n")
        self.assertIsNone(old)
        new, _ = set_spec_line(new, "Dummy", "Frame: aluminium")
        self.assertEqual(new, "# Dummy\n- Controller: ESP32-S3\n- Frame: aluminium\n")

    def test_an_old_file_with_sections_gets_new_lines_above_them(self):
        text = "# Dummy\n## Hardware\n- A: 1\n## General\n- B: 2\n"
        new, _ = set_spec_line(text, "Dummy", "C: 3")
        self.assertEqual(new, "# Dummy\n- C: 3\n## Hardware\n- A: 1\n## General\n- B: 2\n")
        new, _ = set_spec_line(new, "Dummy", "D: 4")
        self.assertTrue(new.startswith("# Dummy\n- C: 3\n- D: 4\n## Hardware"))

    def test_parse_spec(self):
        text = "# Dummy\n- Frame: aluminium\n## Hardware\n- Wrist servo: MG90S\n- Runs on the laptop\n"
        self.assertEqual(parse_spec(text), [
            {"name": "", "lines": [{"key": "Frame", "value": "aluminium"}]},
            {"name": "Hardware", "lines": [
                {"key": "Wrist servo", "value": "MG90S"}, {"key": "", "value": "Runs on the laptop"}]}])
        self.assertEqual(parse_spec("# Dummy\n"), [])

    def test_spec_lines_splits_several_facts(self):
        self.assertEqual(spec_lines("Servos: 5x MG996R\nFrame: aluminium\n\n- PSU box: PETG"),
                         ["Servos: 5x MG996R", "Frame: aluminium", "PSU box: PETG"])
        self.assertEqual(spec_lines("Frame: aluminium; PSU box: PETG"),
                         ["Frame: aluminium", "PSU box: PETG"])
        # a semicolon inside one value stays
        self.assertEqual(spec_lines("Power: 5 V; 3 A max"), ["Power: 5 V; 3 A max"])
        self.assertEqual(spec_lines("Runs on the laptop"), ["Runs on the laptop"])
        # review: an escaped example copied by the model
        self.assertEqual(spec_lines("Servos: 5x MG996R\\nFrame: aluminium"),
                         ["Servos: 5x MG996R", "Frame: aluminium"])

    def test_journal_and_notes(self):
        j = append_dated("", "Dummy", date(2026, 12, 3), "v4.2 shipped", journal=True)
        j = append_dated(j, "Dummy", date(2026, 12, 4), "gripper fixed", journal=True)
        self.assertEqual(parse_journal(j)[0], {"date": "2026-12-04", "entries": ["gripper fixed"]})
        n = append_dated("", "Fifi", date(2026, 12, 3), "try bigger wheels", journal=False)
        self.assertEqual(n, "# Fifi\n- 2026-12-03 · try bigger wheels\n")

    def test_journal_same_day_appends_to_heading(self):
        j = append_dated("", "Dummy", date(2026, 12, 3), "one", journal=True)
        j = append_dated(j, "Dummy", date(2026, 12, 3), "two", journal=True)
        self.assertEqual(j, "# Dummy\n## 2026-12-03\n- one\n- two\n")
        self.assertEqual(parse_journal(j), [{"date": "2026-12-03", "entries": ["one", "two"]}])

    def test_parse_notes_newest_first(self):
        n = append_dated("", "Fifi", date(2026, 12, 3), "a", journal=False)
        n = append_dated(n, "Fifi", date(2026, 12, 4), "b", journal=False)
        self.assertEqual(parse_notes(n), [{"date": "2026-12-04", "text": "b"},
                                          {"date": "2026-12-03", "text": "a"}])

    def test_labels(self):
        today = date(2026, 12, 3)  # a Thursday
        mk = lambda **kw: Item("t-1", "task", "x", False, kw.get("due"), kw.get("remind"))
        self.assertEqual(label(mk(remind="2026-12-03 10:00"), today), ("10:00", False))
        self.assertEqual(label(mk(due="2026-12-03"), today), ("today", False))
        self.assertEqual(label(mk(due="2026-12-04"), today), ("tomorrow", False))
        self.assertEqual(label(mk(due="2026-12-05"), today), ("Sat", False))
        self.assertEqual(label(mk(due="2026-12-20"), today), ("20 Dec", False))
        self.assertEqual(label(mk(due="2026-12-01"), today), ("1 Dec", True))
        self.assertEqual(label(mk(), today), ("", False))

    def test_agenda_order(self):
        today = date(2026, 12, 3)
        items = [Item("t-a", "task", "low later", False, None, None, "low"),
                 Item("t-b", "task", "high undated", False, None, None, "high"),
                 Item("t-c", "task", "next week", False, "2026-12-08", None),
                 Item("t-d", "task", "overdue", False, "2026-12-01", None),
                 Item("t-e", "reminder", "today", False, None, "2026-12-03 10:00"),
                 Item("t-f", "task", "in 3 days", False, "2026-12-06", None)]
        ordered = sorted(items, key=lambda i: agenda_key(i, today, items.index(i)))
        self.assertEqual([i.id for i in ordered], ["t-d", "t-e", "t-f", "t-c", "t-b", "t-a"])

    def test_label_and_order_with_due_and_remind_same_day(self):
        today = date(2026, 12, 3)
        both = Item("t-1", "task", "x", False, "2026-12-03", "2026-12-03 10:00")
        self.assertEqual(label(both, today), ("10:00", False))
        dateonly = Item("t-2", "task", "y", False, "2026-12-03", None)
        timed = Item("t-3", "reminder", "z", False, None, "2026-12-03 18:00")
        ordered = sorted([dateonly, timed], key=lambda i: agenda_key(i, today, 0))
        self.assertEqual([i.id for i in ordered], ["t-3", "t-2"])
