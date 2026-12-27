"""bug_report.py: what counts as one, and what's kept."""
import json
import stat
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bug_report import reported, save

NOW = datetime(2026, 12, 28, 10, 30, tzinfo=timezone(timedelta(hours=2)))


class ReportedTests(unittest.TestCase):
    def test_what_he_says(self):
        for text, about in (("That was a bug.", ""), ("appy, that's a bug", ""), ("log that as a bug", ""),
                            ("No, that was a bug, I asked for the lamp", "I asked for the lamp"),
                            ("Happy, report a bug: you went quiet", "you went quiet"),
                            ("That\u2019s definitely a bug in you", "in you")):
            self.assertEqual(reported(text), about, text)

    def test_what_isnt_one(self):
        for text in ("file a bug for fifi: the left motor stalls", "report a bug to the dummy project",
                     "log this as a bug in appy's tasks", "that's a bug I need to fix, add it to his tasks",
                     "that was a bug, add it to the list"):
            self.assertIsNone(reported(text), text)
        for text in ("that's a bug in fifi's code", "is that a bug?", "that was a bug?", "i'm looking at this bug",
                     "add task: fix the weather bug", "that's a bugatti", "log that", "", None):
            self.assertIsNone(reported(text), text)


class SaveTests(unittest.TestCase):
    def test_the_last_minutes_and_a_case_to_fill_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "2026-12-28_100000.jsonl"
            def at(minutes): return (NOW - timedelta(minutes=minutes)).isoformat()
            events = [{"type": "user", "source": "voice", "text": "old", "ts": at(20)},
                      {"type": "user", "source": "voice", "text": "lamp on", "ts": at(2)},
                      {"type": "assistant", "text": "It's on.", "ts": at(1.9)},
                      {"type": "user", "source": "presence", "text": "[presence] x", "ts": at(1)}]
            log.write_text("\n".join(map(json.dumps, events)) + "\n{broken")
            path = save(log, "that was a bug, it wasn't", "it wasn't", {"version": "jv0"}, Path(tmp) / "bugs", NOW)
            kept = json.loads(path.read_text())
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual([e["ts"] for e in kept["events"]], [e["ts"] for e in events[1:]])
        self.assertEqual(kept["case"], {"id": "bug-1228-1030", "log": "2026-12-28_100000", "before": "10:28:00",
                                        "why": "it wasn't", "turns": [{"say": "lamp on"}]})
        self.assertEqual(kept["version"], "jv0")


if __name__ == "__main__":
    unittest.main()
