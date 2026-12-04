import time
import unittest
from datetime import date

from presence.state import led_on, outlet_on, project_names, read_state, today_tasks

TODAY = date(2026, 12, 4)


def item(text, due=None, remind=None, overdue=False):
    return {"text": text, "due": due, "remind": remind, "overdue": overdue}


class StateTests(unittest.TestCase):
    def test_parts_are_collected(self):
        self.assertEqual(read_state({"lamp": lambda: True, "music": lambda: False}),
                         {"lamp": True, "music": False})

    def test_a_failing_part_is_left_out(self):
        def broken():
            raise RuntimeError("strip unreachable")
        self.assertEqual(read_state({"lamp": broken, "music": lambda: True}), {"music": True})

    def test_a_none_part_is_left_out(self):
        self.assertEqual(read_state({"lamp": lambda: None}), {})

    def test_a_slow_part_is_left_out(self):
        started = time.monotonic()
        got = read_state({"led": lambda: time.sleep(0.5) or True, "music": lambda: False},
                         limit_s=0.1)
        self.assertEqual(got, {"music": False})
        self.assertLess(time.monotonic() - started, 0.3)

    def test_outlet_on(self):
        status = '{"outlets":{"lamp":true,"dummy":false}}'
        self.assertIs(outlet_on(status, "lamp"), True)
        self.assertIs(outlet_on(status, "dummy"), False)
        self.assertIsNone(outlet_on(status, "usb"))
        self.assertIsNone(outlet_on('{"error":"x"}', "lamp"))
        self.assertIsNone(outlet_on("not json", "lamp"))

    def test_led_on(self):
        self.assertIs(led_on('{"on":false,"mode":"white"}'), False)
        self.assertIs(led_on('{"on":true}'), True)
        self.assertIsNone(led_on('{"error":"x"}'))
        self.assertIsNone(led_on("not json"))

    def test_project_names(self):
        projects = [{"slug": "fifi", "title": "Fifi"}, {"slug": "appy"}, {"title": "no slug"}]
        self.assertEqual(project_names(projects), ["Fifi", "appy", "no slug"])
        self.assertEqual(project_names([{"slug": str(i)} for i in range(9)]), ["0", "1", "2", "3", "4"])
        self.assertIsNone(project_names(None))          # the Mac unreachable: left out
        self.assertEqual(project_names([]), [])

    def test_today_tasks(self):
        agenda = {"items": [item("Tomorrow thing", due="2026-12-05"),
                            item("Due today", due="2026-12-04"),
                            item("Late one", due="2026-12-01", overdue=True),
                            item("Call at six", remind="2026-12-04 18:00"),
                            item("Another today", due="2026-12-04"),
                            item("Undated")]}
        self.assertEqual(today_tasks(agenda, TODAY), ["Late one", "Due today", "Call at six"])
        self.assertIsNone(today_tasks(None, TODAY))
        self.assertIsNone(today_tasks({"error": "desk down"}, TODAY))
        self.assertEqual(today_tasks({"items": [item("Tomorrow", due="2026-12-05")]}, TODAY), [])


if __name__ == "__main__":
    unittest.main()
