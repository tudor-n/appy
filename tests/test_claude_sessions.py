import os
import tempfile
import time
import unittest
from pathlib import Path

import claude_sessions
from claude_sessions import Sessions, clean_name, project_of, read_branch


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def ev(name, sid="s1", **kw):
    return {"hook_event_name": name, "session_id": sid, **kw}


class RepoTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.main = root / "appy"
        (self.main / ".git" / "worktrees" / "appy-44").mkdir(parents=True)
        (self.main / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
        self.wt = root / "appy-44"
        (self.wt / "sub").mkdir(parents=True)
        gitdir = self.main / ".git" / "worktrees" / "appy-44"
        (gitdir / "HEAD").write_text("ref: refs/heads/feat/x\n")
        (gitdir / "commondir").write_text("../..\n")
        (self.wt / ".git").write_text(f"gitdir: {gitdir}\n")
        self.plain = root / "notes"
        self.plain.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_worktree_project_repo_and_branch(self):
        self.assertEqual(project_of(str(self.wt / "sub")), ("appy-44", "appy"))
        self.assertEqual(read_branch(str(self.wt / "sub")), "feat/x")
        self.assertEqual(project_of(str(self.main)), ("appy", "appy"))
        self.assertEqual(read_branch(str(self.main)), "main")

    def test_not_a_repo(self):
        self.assertEqual(project_of(str(self.plain)), ("notes", "notes"))
        self.assertIsNone(read_branch(str(self.plain)))
        self.assertEqual(project_of(""), ("", ""))

    def test_session_gets_project_and_branch(self):
        s = Sessions(clock=Clock())
        s.event(ev("UserPromptSubmit", cwd=str(self.wt)))
        row = s.get("s1")
        self.assertEqual((row.project, row.repo, row.branch), ("appy-44", "appy", "feat/x"))


class CleanNameTests(unittest.TestCase):
    def test_cleaned_and_cut(self):
        out = clean_name("appy; rm -rf /\n" + "x" * 80)
        self.assertLessEqual(len(out), 40)
        self.assertNotIn(";", out)
        self.assertNotIn("\n", out)
        self.assertTrue(out.startswith("appy rm -rf /"))
        self.assertEqual(clean_name(None), "")
        self.assertEqual(clean_name("feat/vision-claude"), "feat/vision-claude")


class StateTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.changes = []
        self.s = Sessions(on_change=lambda row, before: self.changes.append((row.state, before)),
                          clock=self.clock)

    def test_prompt_runs_and_starts_the_turn(self):
        self.s.event(ev("UserPromptSubmit", cwd="/tmp"))
        row = self.s.get("s1")
        self.assertEqual(row.state, "running")
        self.assertEqual(row.turn_started, self.clock.t)
        self.assertEqual(self.changes, [("running", None)])

    def test_wait_notifications(self):
        self.s.event(ev("UserPromptSubmit", cwd="/tmp"))
        for kind in claude_sessions.WAIT_NOTIFICATIONS:
            self.s.event(ev("Notification", notification_type=kind))
            self.assertEqual(self.s.get("s1").state, "waiting")
            self.assertEqual(self.s.get("s1").kind, kind)

    def test_a_second_wait_in_the_same_turn_is_a_new_wait(self):
        # review: a second permission prompt (or a question) in the same turn was swallowed
        self.s.event(ev("UserPromptSubmit", cwd="/tmp"))
        self.s.event(ev("Notification", notification_type="permission_prompt"))
        first = self.s.get("s1").since
        self.clock.t += 30
        self.assertTrue(self.s.event(ev("Notification", notification_type="elicitation_dialog")))
        row = self.s.get("s1")
        self.assertEqual((row.state, row.kind), ("waiting", "elicitation_dialog"))
        self.assertGreater(row.since, first)
        self.assertEqual(self.changes[-1], ("waiting", "waiting"))

    def test_idle_prompt_changes_nothing(self):
        self.s.event(ev("UserPromptSubmit", cwd="/tmp"))
        self.s.event(ev("Notification", notification_type="idle_prompt"))
        self.assertEqual(self.s.get("s1").state, "running")
        self.assertEqual(len(self.changes), 1)

    def test_an_unknown_notification_makes_no_row(self):
        self.assertFalse(self.s.event(ev("Notification", notification_type="idle_prompt")))
        self.assertIsNone(self.s.get("s1"))

    def test_stop_finishes_and_keeps_the_turn_start(self):
        self.s.event(ev("UserPromptSubmit", cwd="/tmp"))
        started = self.clock.t
        self.clock.t += 90
        self.s.event(ev("Notification", notification_type="permission_prompt"))
        self.clock.t += 30
        self.s.event(ev("Stop"))
        row = self.s.get("s1")
        self.assertEqual(row.state, "finished")
        self.assertEqual(row.turn_started, started)
        self.assertEqual(self.changes[-1], ("finished", "waiting"))

    def test_stop_failure_fails(self):
        self.s.event(ev("UserPromptSubmit", cwd="/tmp"))
        self.s.event(ev("StopFailure"))
        self.assertEqual(self.s.get("s1").state, "failed")

    def test_session_end_is_gone(self):
        self.s.event(ev("UserPromptSubmit", cwd="/tmp"))
        self.s.event(ev("SessionEnd", reason="exit"))
        self.assertIsNone(self.s.get("s1"))
        self.assertEqual(self.changes[-1], ("gone", "running"))
        self.assertFalse(self.s.event(ev("SessionEnd")))  # unknown: nothing

    def test_session_start(self):
        self.s.event(ev("SessionStart", cwd="/tmp", source="startup"))
        self.assertEqual(self.s.get("s1").state, "idle")
        self.s.event(ev("UserPromptSubmit"))
        self.s.event(ev("Stop"))
        self.s.event(ev("SessionStart", source="resume"))
        self.assertEqual(self.s.get("s1").state, "finished")

    def test_required_fields(self):
        with self.assertRaises(ValueError):
            self.s.event({"hook_event_name": "Stop"})
        with self.assertRaises(ValueError):
            self.s.event({"session_id": "x"})
        with self.assertRaises(ValueError):
            self.s.event([])

    def test_pid(self):
        self.s.event(ev("UserPromptSubmit", cwd="/tmp", claude_pid=4242))
        self.assertEqual(self.s.get("s1").pid, 4242)
        self.s.event(ev("UserPromptSubmit", claude_pid="12"))
        self.assertEqual(self.s.get("s1").pid, 4242)  # a string isn't taken
        self.s.event(ev("UserPromptSubmit", sid="s2", claude_pid=-3))
        self.assertIsNone(self.s.get("s2").pid)

    def test_needing_and_all(self):
        self.s.event(ev("UserPromptSubmit", sid="a", cwd="/tmp"))
        self.s.event(ev("Notification", sid="a", notification_type="permission_prompt"))
        self.s.event(ev("UserPromptSubmit", sid="b", cwd="/tmp"))
        self.s.event(ev("StopFailure", sid="b"))
        self.s.event(ev("UserPromptSubmit", sid="c", cwd="/tmp"))
        self.assertEqual({r.id for r in self.s.needing()}, {"a", "b"})
        self.assertEqual(len(self.s.all()), 3)

    def test_get_is_a_copy(self):
        self.s.event(ev("UserPromptSubmit", cwd="/tmp"))
        self.s.get("s1").state = "x"
        self.assertEqual(self.s.get("s1").state, "running")

    def test_prune_forgets_old_rows(self):
        self.s.event(ev("UserPromptSubmit", cwd="/tmp"))
        self.clock.t += 13 * 3600
        self.s.prune()
        self.assertIsNone(self.s.get("s1"))


class AnsweredTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / ".claude"
        (self.root / "projects").mkdir(parents=True)
        self.transcript = self.root / "projects" / "t.jsonl"
        self.transcript.write_text("{}\n")
        self.clock = Clock(time.time())
        self.s = Sessions(clock=self.clock, claude_root=self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def _wait(self, path):
        os.utime(path, (self.clock.t - 10, self.clock.t - 10))
        self.s.event(ev("UserPromptSubmit", cwd="/tmp", transcript_path=str(path)))
        self.s.event(ev("Notification", notification_type="permission_prompt"))

    def test_untouched_transcript_is_still_waiting(self):
        self._wait(self.transcript)
        self.assertFalse(self.s.answered("s1"))
        self.assertEqual(self.s.get("s1").state, "waiting")

    def test_written_after_the_wait_means_answered(self):
        self._wait(self.transcript)
        os.utime(self.transcript, (self.clock.t + 20, self.clock.t + 20))
        changes = []
        self.s.on_change = lambda row, before: changes.append(row.state)
        self.assertTrue(self.s.answered("s1"))
        self.assertEqual(self.s.get("s1").state, "running")
        self.assertEqual(changes, ["running"])

    def test_a_transcript_outside_claude_is_not_read(self):
        other = Path(self.tmp.name) / "elsewhere.jsonl"
        other.write_text("{}\n")
        self._wait(other)
        os.utime(other, (self.clock.t + 20, self.clock.t + 20))
        self.assertFalse(self.s.answered("s1"))

    def test_unknown_session(self):
        self.assertFalse(self.s.answered("nope"))


if __name__ == "__main__":
    unittest.main()
