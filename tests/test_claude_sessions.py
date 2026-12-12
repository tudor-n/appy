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

    def test_stop_after_a_wait_finishes(self):
        self.s.event(ev("UserPromptSubmit", cwd="/tmp"))
        started = self.clock.t
        self.clock.t += 90
        self.s.event(ev("Notification", notification_type="permission_prompt"))
        self.clock.t += 30
        self.s.event(ev("Stop"))
        row = self.s.get("s1")
        self.assertEqual(row.state, "finished")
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

    def test_sdk_sessions_are_ignored(self):
        # ATLAS's agents._ignored: the Agent SDK's own sessions aren't Tudor's
        self.assertFalse(self.s.event(ev("UserPromptSubmit", cwd="/tmp", entrypoint="sdk-py")))
        self.assertFalse(self.s.event(ev("Notification", notification_type="permission_prompt",
                                         entrypoint="sdk-ts")))
        self.assertIsNone(self.s.get("s1"))
        self.assertTrue(self.s.event(ev("UserPromptSubmit", cwd="/tmp", entrypoint="cli")))

    def test_stop_ends_the_turn(self):
        seen = []
        self.s.on_change = lambda row, before: seen.append(row.turn_started)
        self.s.event(ev("UserPromptSubmit", cwd="/tmp"))
        started = self.clock.t
        self.clock.t += 90
        self.s.event(ev("Stop"))
        self.assertEqual(seen[-1], started)  # the change still tells how long it ran
        self.assertIsNone(self.s.get("s1").turn_started)
        self.s.event(ev("UserPromptSubmit"))
        self.s.event(ev("StopFailure"))
        self.assertIsNone(self.s.get("s1").turn_started)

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


class DeadSessionTests(unittest.TestCase):
    """A claude process that crashed or was closed without SessionEnd (review)."""
    def setUp(self):
        self.clock = Clock()
        self.alive = {100, 200}
        self.changes = []
        self.s = Sessions(on_change=lambda row, before: self.changes.append((row.id, row.state, before)),
                          clock=self.clock, pid_alive=lambda pid: pid in self.alive)
        for sid, pid in (("a", 100), ("b", 200), ("c", None)):
            self.s.event(ev("UserPromptSubmit", sid=sid, cwd="/tmp",
                            **({"claude_pid": pid} if pid else {})))
            self.s.event(ev("Notification", sid=sid, notification_type="permission_prompt"))

    def test_needing_skips_a_dead_claude(self):
        self.assertEqual({r.id for r in self.s.needing()}, {"a", "b", "c"})
        self.alive.discard(100)
        self.assertEqual({r.id for r in self.s.needing()}, {"b", "c"})  # no pid: can't tell
        self.assertFalse(self.s.is_alive("a"))
        self.assertTrue(self.s.is_alive("b"))
        self.assertTrue(self.s.is_alive("c"))
        self.assertFalse(self.s.is_alive("nope"))

    def test_prune_drops_dead_ones_and_says_gone(self):
        self.alive.discard(100)
        self.changes.clear()
        self.assertEqual(self.s.prune(), 1)
        self.assertIsNone(self.s.get("a"))
        self.assertEqual(self.changes, [("a", "gone", "waiting")])
        self.assertEqual(self.s.prune(), 0)

    def test_the_real_check(self):
        import os
        self.assertFalse(claude_sessions.pid_alive(2 ** 31 - 1))
        # alive, but not a claude: a reused pid doesn't count
        self.assertFalse(claude_sessions.pid_alive(os.getpid()))


class AnsweredTests(unittest.TestCase):
    """A wait is answered by the session's next PostToolUse (the tool ran), prompt or stop.
    No transcript is read (review: its mtime was unreliable both ways)."""
    def setUp(self):
        self.clock = Clock()
        self.changes = []
        self.s = Sessions(on_change=lambda row, before: self.changes.append((row.state, before)),
                          clock=self.clock)
        self.s.event(ev("UserPromptSubmit", cwd="/tmp"))
        self.s.event(ev("Notification", notification_type="permission_prompt"))

    def test_post_tool_use_answers_a_wait(self):
        self.clock.t += 2
        self.assertTrue(self.s.event(ev("PostToolUse")))
        self.assertEqual(self.s.get("s1").state, "running")
        self.assertEqual(self.changes[-1], ("running", "waiting"))

    def test_a_prompt_or_a_stop_answers_it_too(self):
        for name, state in (("UserPromptSubmit", "running"), ("Stop", "finished"),
                            ("StopFailure", "failed")):
            self.s.event(ev("Notification", notification_type="permission_prompt"))
            self.s.event(ev(name))
            self.assertEqual(self.s.get("s1").state, state, name)

    def test_post_tool_use_while_running_changes_nothing(self):
        self.s.event(ev("PostToolUse"))
        n = len(self.changes)
        for _ in range(50):
            self.assertFalse(self.s.event(ev("PostToolUse")))
        self.assertEqual(len(self.changes), n)
        self.assertFalse(self.s.event(ev("PostToolUse", sid="unknown")))
        self.assertIsNone(self.s.get("unknown"))  # never makes a row

    def test_post_tool_use_is_cheap(self):
        # it fires on every tool call: no repo lookups, nothing read from disk
        real = claude_sessions.project_of
        claude_sessions.project_of = lambda cwd: (_ for _ in ()).throw(AssertionError("disk"))
        try:
            self.s.event(ev("PostToolUse", cwd="/tmp/elsewhere"))
            self.s.event(ev("PostToolUse", cwd="/tmp/elsewhere"))
        finally:
            claude_sessions.project_of = real

    def test_a_subagents_tool_doesnt_answer_the_main_threads_wait(self):
        # a background subagent keeps calling tools while the main thread waits on him
        self.assertFalse(self.s.event(ev("PostToolUse", agent_id="a1")))
        self.assertEqual(self.s.get("s1").state, "waiting")
        self.s.event(ev("PostToolUse"))
        self.assertEqual(self.s.get("s1").state, "running")

    def test_a_subagents_wait_is_answered_by_its_own_tool(self):
        self.s.event(ev("Notification", notification_type="permission_prompt", agent_id="a1"))
        self.assertFalse(self.s.event(ev("PostToolUse", agent_id="a2")))
        self.assertFalse(self.s.event(ev("PostToolUse")))
        self.assertEqual(self.s.get("s1").state, "waiting")
        self.assertTrue(self.s.event(ev("PostToolUse", agent_id="a1")))
        self.assertEqual(self.s.get("s1").state, "running")

    def test_no_transcript_is_kept(self):
        self.s.event(ev("UserPromptSubmit", transcript_path="/home/t/.claude/p/t.jsonl"))
        self.assertFalse(hasattr(self.s.get("s1"), "transcript"))
        self.assertFalse(hasattr(self.s, "answered"))


if __name__ == "__main__":
    unittest.main()
