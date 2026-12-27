import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import last_time

NOW = datetime(2026, 12, 28, 9, 0, tzinfo=timezone.utc)


class LastTimeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def log(self, name, *events, day=27):
        rows = [json.dumps({"ts": f"2026-12-{day}T23:{i:02}:00+00:00", "type": t, "text": x, "source": s})
                for i, (t, x, s) in enumerate(events)]
        path = self.dir / f"{name}.jsonl"
        path.write_text("\n".join(rows) + "\n{half a li")
        return path

    def block(self, **kw):
        return last_time.block(self.dir, NOW, env=kw.pop("env", {}), **kw)

    def test_what_was_said_last(self):
        self.log("2026-12-27_2300", ("user", "let's do the gripper", "voice"), ("assistant", "On it.", None),
                 ("user", "[presence] He left.", "presence"), ("assistant", "Later!", None))
        text = self.block()
        self.assertIn("yesterday at 23:01", text)
        self.assertIn("- Tudor: let's do the gripper\n- you: On it.", text)
        self.assertNotIn("Later!", text)
        self.assertNotIn("[presence]", text)

    def test_runs_where_nobody_spoke_are_passed_over(self):
        self.log("2026-12-26_1000", ("user", "print the hinge", "text"), day=26)
        self.log("2026-12-27_1000", ("user", "[presence] Just started.", "presence"))
        now = self.log("2026-12-28_0900", ("user", "hey", "voice"), day=28)
        self.assertIn("2 days ago", self.block(current=now))
        self.assertIn("print the hinge", self.block(current=now))

    def test_short_and_only_when_recent(self):
        self.log("2026-12-27_1000", *[("user", f"{n} " + "word " * 200, "text") for n in range(20)])
        self.assertLess(len(self.block()), 1500)
        self.assertEqual(self.block().count("- Tudor:"), last_time.LINES)
        self.assertEqual(last_time.block(self.dir, NOW.replace(year=2027), env={}), "")

    def test_off_or_nothing_there(self):
        self.assertEqual(self.block(), "")
        self.log("2026-12-27_1000", ("user", "hey", "text"))
        self.assertEqual(self.block(env={"APPY_LAST_TIME": "0"}), "")
        self.assertEqual(last_time.block(self.dir / "none", NOW, env={}), "")
