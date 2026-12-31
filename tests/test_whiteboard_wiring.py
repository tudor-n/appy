"""main.py's side of the whiteboard: the "whiteboard" self-started source and its rules. main()
is one long loop with no seam to drive a turn through, so its wiring is checked in the source,
as tests/test_tablet_wiring.py does."""
import inspect
import unittest

import main


class SourceTests(unittest.TestCase):
    def test_the_source(self):
        self.assertIn("whiteboard", main.SELF_STARTED)
        self.assertIn("whiteboard", main.TALK_ONLY)       # it only talks
        self.assertEqual(main.NEVER_STALE, ("whiteboard",))  # asked for: never dropped as stale

    def test_other_sources_keep_the_stale_rule(self):
        for source in main.SELF_STARTED:
            if source != "whiteboard":
                self.assertNotIn(source, main.NEVER_STALE)
        self.assertTrue(main.self_started_is_stale("remark", 10.0, 11.0, 12.0))  # unchanged

    def test_it_waits_behind_his_turn(self):
        now = 100.0
        self.assertTrue(main.self_started_waits(["voice"], None, now))   # his turn is queued
        self.assertTrue(main.self_started_waits(["text"], None, now))
        self.assertTrue(main.self_started_waits([], now - 5, now))       # he's talking
        self.assertFalse(main.self_started_waits([], now - 30, now))     # that was a while ago
        self.assertFalse(main.self_started_waits([], None, now))
        self.assertFalse(main.self_started_waits(["remark"], None, now))  # only his turns

    def test_talking_holds_it_a_minute_at_most(self):
        """Song lyrics start the ear too: the line mustn't wait for ever."""
        now = 1000.0
        self.assertTrue(main.self_started_waits([], now - 5, now, queued_at=now - 30))
        self.assertFalse(main.self_started_waits([], now - 5, now, queued_at=now - 61))
        self.assertTrue(main.self_started_waits(["voice"], None, now, queued_at=now - 300))

    def test_everything_he_starts_waits_while_tudor_talks(self):
        now = 1000.0
        for source in main.SELF_STARTED:
            self.assertTrue(main.held_back(source, [], now - 3, now, now - 1), source)
            self.assertTrue(main.held_back(source, ["voice"], None, now, now - 1), source)
            self.assertFalse(main.held_back(source, ["remark"], None, now, now - 1), source)
            # a song's vocals start the ear again and again: said while it's still worth saying
            waited = next(s for s in range(200) if not main.held_back(source, [], now - 1, now, now - s))
            self.assertLessEqual(waited, main.TALKING_WAIT_MAX_S + 1, source)
            if source not in main.NEVER_STALE:
                self.assertFalse(main.self_started_is_stale(source, now - waited, 0.0, now), source)
        self.assertFalse(main.self_started_is_stale("alarm", now - 9999, now, now))  # never lost
        src = inspect.getsource(main.main)
        block = src[src.index("            if source in SELF_STARTED:\n"):src.index("                turn_started()\n                redo_said")]
        self.assertLess(block.index("held_back("), block.index("self_started_is_stale("))
        self.assertNotIn("if source in NEVER_STALE:", block)

    def test_wiring(self):
        src = inspect.getsource(main.main)
        self.assertIn("source not in NEVER_STALE and self_started_is_stale(", src)
        self.assertIn("tools.set_whiteboard(", src)
        self.assertIn("tools.WHITEBOARD_TOOL_SCHEMAS if board_job else []", src)
        self.assertIn("board_job.stop()", src)
        self.assertIn("bench=presence.bench_camera", src)
        self.assertIn('dummy=os.getenv("DUMMY_URL", "")', src)  # the one setting for Dummy (QA 12 Dec)
        # its prompt is Appy's own, not Tudor's words: logged as presence, like the remark
        self.assertIn("whiteboard", main.LOGGED_AS_PRESENCE)
        self.assertIn("source in LOGGED_AS_PRESENCE", src)


if __name__ == "__main__":
    unittest.main()
