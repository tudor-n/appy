#!/usr/bin/env python3
"""Replay a few Claude Code hook and status line payloads (their recorded shapes) through the real
bin/appy-hook into a test instance of Appy's endpoint, and print what Appy would do: the
sessions' states, the tablet badge, the self-started prompts and the usage card.

    .venv/bin/python dev/check_claude_hooks.py [--port N]

The endpoint runs here, on a free loopback port (or --port), with a fake overlay and tablet and a
throwaway usage file: it doesn't touch a running Appy, ~/.claude or the real tablet. It takes
~15 s (the lines settle and merge in real time).
"""
import argparse
import json
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import claude_watch  # noqa: E402
import claude_news  # noqa: E402

HOOK = ROOT / "bin" / "appy-hook"


class Ui:
    open = False

    def usage_card(self, card):
        self.open = True
        print(f"  overlay <- usage card {json.dumps(card)}")

    def usage_card_close(self):
        self.open = False
        print("  overlay <- usage_card_close")

    def usage_card_open(self):
        return self.open


class Tablet:
    def set_badge(self, key, text, attention=False):
        print(f"  tablet badge {key}: {text!r}")


class Presence:
    def is_present(self):
        return True

    def place(self):
        return "desk"


def run_hook(port: int, mode: str, payload: dict) -> str:
    proc = subprocess.run([sys.executable, "-I", "-S", str(HOOK), mode, "--port", str(port)],
                          input=json.dumps(payload).encode(), capture_output=True, timeout=5)
    assert proc.returncode == 0, proc
    return proc.stdout.decode().strip()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=0)
    args = ap.parse_args()
    claude_news.FINISH_MIN_S = 2.0  # so a replayed turn counts as long
    with tempfile.TemporaryDirectory() as tmp:
        watch = claude_watch.build(
            env={}, ui=Ui(), tablet=Tablet(), presence=Presence(), activity=None,
            mode=lambda: "banter", queue=lambda source, text: print(f"  queued {source!r}: {text}"),
            usage_path=Path(tmp) / "usage.json", port=args.port)
        port = watch.port
        print(f"endpoint on 127.0.0.1:{port}")
        cwd = str(ROOT)
        base = {"session_id": "0b6e-replay", "cwd": cwd,
                "transcript_path": f"{tmp}/.claude/projects/x/0b6e-replay.jsonl"}  # not sent
        steps = [
            ("event", {**base, "hook_event_name": "SessionStart", "source": "startup"}),
            ("event", {**base, "hook_event_name": "UserPromptSubmit", "prompt": "build PR 3",
                       "permission_mode": "default"}),
            ("event", {**base, "hook_event_name": "Notification",
                       "message": "Claude needs your permission to use Bash",
                       "notification_type": "permission_prompt"}),
        ]
        for mode, payload in steps:
            print(f"{mode}: {payload.get('hook_event_name')}")
            run_hook(port, mode, payload)
        print("waiting for the needs-you line to settle...")
        time.sleep(claude_news.SETTLE_S + claude_news.MERGE_S + 1)
        if watch.news:
            watch.news.result(True)
        print("event: PostToolUse (he approved it; the tool ran)")
        run_hook(port, "event", {**base, "hook_event_name": "PostToolUse", "tool_name": "Bash",
                                 "tool_input": {"command": "ls"}, "tool_response": {}})
        print(f"  state: {watch.sessions.get(base['session_id']).state}")
        print("event: Notification, answered at once (PostToolUse 1 s later): nothing is said")
        run_hook(port, "event", {**base, "hook_event_name": "Notification",
                                 "notification_type": "permission_prompt"})
        time.sleep(1)
        run_hook(port, "event", {**base, "hook_event_name": "PostToolUse", "tool_name": "Edit"})
        time.sleep(claude_news.SETTLE_S + claude_news.MERGE_S)
        print("event: Stop")
        run_hook(port, "event", {**base, "hook_event_name": "Stop", "stop_hook_active": False})
        time.sleep(claude_news.MERGE_S + 1)
        if watch.news:
            watch.news.result(True)
        resets = int((datetime.now() + timedelta(hours=2)).timestamp())
        status = {"session_id": base["session_id"], "model": {"id": "claude-opus", "display_name": "Opus"},
                  "workspace": {"current_dir": cwd, "project_dir": cwd},
                  "rate_limits": {"five_hour": {"used_percentage": 83.0, "resets_at": resets},
                                  "seven_day": {"used_percentage": 41.5, "resets_at": resets + 4 * 86400}}}
        print(f"statusline prints: {run_hook(port, 'statusline', status)!r}")
        time.sleep(claude_news.MERGE_S + 1)
        if watch.news and watch.news.in_flight_hot():
            watch.show_hot_card()
            watch.news.result(True)
        print(f"route 'show my usage': {watch.route('show my usage')}")
        print(f"route 'put it away': {watch.route('put it away')}")
        run_hook(port, "event", {**base, "hook_event_name": "SessionEnd", "reason": "exit"})
        print(f"sessions left: {[s.state for s in watch.sessions.all()]}")
        watch.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
