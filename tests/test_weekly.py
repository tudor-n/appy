import json
import tempfile
import unittest
from collections import defaultdict
from pathlib import Path

from dev import weekly


class WeeklyTests(unittest.TestCase):
    def week(self, *events):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.jsonl"
            path.write_text("\n".join(json.dumps({"ts": f"2026-12-22T10:{at // 60:02}:{at % 60:02}+02:00", **e})
                                      for at, e in events) + "\n{half")
            weeks = defaultdict(weekly.Week)
            weekly.tally(weekly.read(path), weeks)
        (key, w), = weeks.items()
        self.assertEqual(key, (2026, 52))
        return w

    def test_a_talk(self):
        he = {"type": "user", "source": "voice"}
        appy = {"type": "assistant", "text": "Done."}
        w = self.week((0, {"type": "launch", "first_word_s": 2.5}),
                      (5, {"type": "user", "source": "presence", "text": "[presence] Tudor just came back into the room."}),
                      (6, appy), (30, {**he, "text": "turn it on"}),
                      (31, {"type": "tool_result", "result": '{"error": "no"}'}), (34, appy),
                      (35, {"type": "claim", "unbacked": True}), (40, {**he, "text": "that was a bug"}), (41, appy),
                      (50, {"type": "user", "source": "presence", "text": "[presence] He just walked out of the room."}),
                      (51, appy))
        self.assertEqual((w.first, w.waits), ([2.5], [4.0, 1.0]))
        self.assertEqual((w.answers, w.calls, w.failed, w.claims, w.judged), (2, 1, 1, 1, 1))
        self.assertEqual((w.unasked, w.answered, w.byes, w.hellos, w.bugs), (2, 1, 1, 1, 1))
        self.assertEqual(len(weekly.row((2026, 52), w)), len(weekly.HEAD))
