"""bin/appy-hook: Claude Code's hooks and status line, posted to Appy. A real claude_server on a
free loopback port stands in for Appy; nothing reads the real ~/.claude or /proc of Claude."""
import importlib.machinery
import importlib.util
import io
import json
import os
import socket
import subprocess
import sys
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from claude_server import serve

BIN = Path(__file__).resolve().parent.parent / "bin" / "appy-hook"


def load():
    loader = importlib.machinery.SourceFileLoader("appy_hook", str(BIN))
    spec = importlib.util.spec_from_loader("appy_hook", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Stdin:
    def __init__(self, data: bytes):
        self.buffer = io.BytesIO(data)


class Stdout:
    def __init__(self):
        self.buffer = io.BytesIO()

    def text(self):
        return self.buffer.getvalue().decode()


RESET = int(datetime(2026, 12, 12, 16, 40).timestamp())
STATUS = {"session_id": "s1", "model": {"display_name": "Opus"},
          "workspace": {"current_dir": "/home/tudor/dev/appy-44"},
          "rate_limits": {"five_hour": {"used_percentage": 42.4, "resets_at": RESET},
                          "seven_day": {"used_percentage": 13, "resets_at": RESET + 86400}}}


class HookTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load()

    def test_filter_event_keeps_only_what_appy_reads(self):
        out = self.mod.filter_event({
            "hook_event_name": "Notification", "session_id": "s", "cwd": "/x",
            "notification_type": "permission_prompt", "message": "secret stuff",
            "prompt": "my prompt", "transcript_path": "/home/t/.claude/p/t.jsonl",
            "source": 5, "tool_input": {"a": 1}})
        self.assertEqual(out, {"hook_event_name": "Notification", "session_id": "s", "cwd": "/x",
                               "notification_type": "permission_prompt"})
        sub = self.mod.filter_event({"hook_event_name": "PostToolUse", "session_id": "s",
                                     "agent_id": "a1", "tool_name": "Bash",
                                     "tool_input": {"command": "rm"}, "tool_response": "x"})
        self.assertEqual(sub, {"hook_event_name": "PostToolUse", "session_id": "s",
                               "agent_id": "a1"})

    def test_claude_pid_walks_up(self):
        procs = {500: (400, "python3", ["python3"]), 400: (300, "sh", ["sh"]),
                 300: (200, "claude", ["claude"]), 200: (1, "konsole", ["konsole"])}
        self.assertEqual(self.mod.claude_pid(500, read=procs.get), 300)
        node = {500: (300, "sh", ["sh"]), 300: (1, "node", ["node", "/usr/lib/bin/claude"])}
        self.assertEqual(self.mod.claude_pid(500, read=node.get), 300)
        none = {500: (400, "sh", ["sh"]), 400: (1, "bash", ["bash"])}
        self.assertIsNone(self.mod.claude_pid(500, read=none.get))
        loop = {i: (i + 1, "sh", ["sh"]) for i in range(10, 40)}
        self.assertIsNone(self.mod.claude_pid(10, read=loop.get))

    def test_statusline_text(self):
        line = self.mod.statusline_text(STATUS)
        self.assertEqual(line, "appy-44 · Opus · 5h 42% ↻16:40 · 7d 13%")
        self.assertEqual(self.mod.statusline_text({}), "Claude Code")

    def test_event_with_appy_down_is_silent_and_quick(self):
        out, err = Stdout(), Stdout()
        began = time.monotonic()
        code = self.mod.main(["event", "--port", str(free_port())],
                             stdin=Stdin(b'{"hook_event_name": "Stop", "session_id": "s"}'),
                             stdout=out, stderr=err)
        self.assertEqual(code, 0)
        self.assertLess(time.monotonic() - began, 2.0)
        self.assertEqual(out.text(), "")
        self.assertEqual(err.text(), "")

    def test_bad_input_still_exits_0(self):
        for argv in (["event"], ["statusline", "--port", "x"], [], ["nonsense"]):
            out = Stdout()
            with mock.patch.dict(os.environ, APPY_CLAUDE_PORT=str(free_port())):  # never the real one
                self.assertEqual(self.mod.main(argv, stdin=Stdin(b"{not json"), stdout=out,
                                               stderr=Stdout()), 0)

    def test_statusline_prints_with_appy_down(self):
        out = Stdout()
        self.assertEqual(self.mod.main(["statusline", "--port", str(free_port())],
                                       stdin=Stdin(json.dumps(STATUS).encode()), stdout=out,
                                       stderr=Stdout()), 0)
        self.assertEqual(out.text(), "appy-44 · Opus · 5h 42% ↻16:40 · 7d 13%\n")


class HookToAppyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load()

    def setUp(self):
        self.events, self.usage = [], []
        self.server = serve(self.events.append, self.usage.append, port=0)
        self.port = str(self.server.server_address[1])

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_event_is_posted_with_the_pid(self):
        self.mod.main(["event", "--port", self.port],
                      stdin=Stdin(b'{"hook_event_name": "Stop", "session_id": "s", "message": "m"}'),
                      stdout=Stdout(), stderr=Stdout())
        self.assertEqual(len(self.events), 1)
        self.assertEqual(self.events[0]["hook_event_name"], "Stop")
        self.assertNotIn("message", self.events[0])
        self.assertIn("claude_pid", self.events[0])  # None here: no claude above the test

    def test_the_entrypoint_is_sent(self):
        self.mod.main(["event", "--port", self.port],
                      stdin=Stdin(b'{"hook_event_name": "Stop", "session_id": "s"}'),
                      stdout=Stdout(), stderr=Stdout(), env={"CLAUDE_CODE_ENTRYPOINT": "sdk-py"})
        self.assertEqual(self.events[0]["entrypoint"], "sdk-py")
        self.mod.main(["event", "--port", self.port],
                      stdin=Stdin(b'{"hook_event_name": "Stop", "session_id": "s"}'),
                      stdout=Stdout(), stderr=Stdout(), env={})
        self.assertNotIn("entrypoint", self.events[1])

    def test_statusline_posts_the_limits(self):
        out = Stdout()
        self.mod.main(["statusline", "--port", self.port], stdin=Stdin(json.dumps(STATUS).encode()),
                      stdout=out, stderr=Stdout())
        self.assertEqual(self.usage, [{"rate_limits": STATUS["rate_limits"], "session_id": "s1"}])
        self.assertTrue(out.text().startswith("appy-44"))

    def test_port_from_the_environment(self):
        env = {**os.environ, "APPY_CLAUDE_PORT": self.port}
        proc = subprocess.run([sys.executable, "-I", "-S", str(BIN), "event"],
                              input=b'{"hook_event_name": "Stop", "session_id": "s"}',
                              capture_output=True, env=env, timeout=10)
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout, b"")
        self.assertEqual(proc.stderr, b"")
        self.assertEqual(len(self.events), 1)


if __name__ == "__main__":
    unittest.main()
