#!/usr/bin/env python3
"""Print the change to ~/.claude/settings.json that points Claude Code's hooks and status line
at Appy's bin/appy-hook (4.5 piece 3). It only reads the file and prints a diff: it never
writes. Tudor applies it by hand, after a backup (README, "Claude Code").

    python dev/claude_settings.py [--settings PATH] [--hook PATH] [--python PATH] [--json]

--json prints the whole proposed file instead of the diff.
Every other key in the file stays as it is. PostToolUse is dropped: it fires on every tool
call and Appy doesn't need it.
"""
import argparse
import copy
import difflib
import json
import sys
from pathlib import Path

HOOK = "/home/tudor/dev/appy-main/bin/appy-hook"
PYTHON = "/usr/bin/python3"
# (event, async): as ATLAS had them. The prompt and the notifications go async (they must never
# hold Claude up); Stop and the rest stay in order behind them
EVENTS = (("SessionStart", False), ("UserPromptSubmit", True), ("Notification", True),
          ("Stop", False), ("StopFailure", False), ("SessionEnd", False))
DROPPED = ("PostToolUse",)


def hook_entry(python: str, hook: str, run_async: bool) -> list:
    command = {"type": "command", "command": python, "args": ["-I", "-S", hook, "event"],
               "timeout": 5}
    if run_async:
        command["async"] = True
    return [{"hooks": [command]}]


def proposed_settings(current: dict, hook: str = HOOK, python: str = PYTHON) -> dict:
    out = copy.deepcopy(current)
    hooks = out.get("hooks") if isinstance(out.get("hooks"), dict) else {}
    for name in DROPPED:
        hooks.pop(name, None)
    for name, run_async in EVENTS:
        hooks[name] = hook_entry(python, hook, run_async)
    out["hooks"] = hooks
    out["statusLine"] = {"type": "command", "command": f"{python} -I -S {hook} statusline"}
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--settings", default=str(Path.home() / ".claude" / "settings.json"))
    ap.add_argument("--hook", default=HOOK)
    ap.add_argument("--python", default=PYTHON)
    ap.add_argument("--json", action="store_true", help="print the whole proposed file")
    args = ap.parse_args(argv)
    path = Path(args.settings)
    try:
        current = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        current = {}
    new = proposed_settings(current, args.hook, args.python)
    after = json.dumps(new, indent=2) + "\n"
    if args.json:
        sys.stdout.write(after)
        return 0
    before = json.dumps(current, indent=2) + "\n"
    sys.stdout.writelines(difflib.unified_diff(before.splitlines(True), after.splitlines(True),
                                               f"{path} (now)", f"{path} (proposed)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
