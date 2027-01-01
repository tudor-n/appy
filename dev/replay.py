"""Puts moments that went wrong through Appy again, before a release: the real model, prompt,
tool schemas, forced calls and guards, with a pretend desk, player, lights, apps and board behind
the tools. Nothing real is touched and nothing is said.

    .venv/bin/python dev/replay.py [CASES.jsonl] [--only ID] [--reps N] [-v]

The cases quote Tudor, so they stay out of the (public) repo: by default
~/.local/share/appy/datasets/replay/cases.jsonl. One JSON object a line:

    {"id": "bambu-yes", "log": "2026-12-26_105139", "before": "11:17:56", "why": "...",
     "turns": [{"say": "open Bamboo Studio", "calls": [["apps", {"action": "open"}]],
                "never": ["desk_add"], "said": "regex", "not_said": "regex", "slower_than": 6}]}

`log` + `before`: the talk up to that time (HH:MM:SS) comes first, as he remembered it (without
the notes from memory that came along then). `calls`: each must be made this turn and succeed,
with at least these arguments (a string may be "/regex/"). `turns` go in order, in one talk. A
case can set "mode" and "open" (the project open on the desk).
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import sys
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

import openai  # noqa: E402

import apps as apps_mod  # noqa: E402
import desk_names  # noqa: E402
import tools  # noqa: E402
from agent import Agent  # noqa: E402
from claims import REDO, ClaimCheck  # noqa: E402
from session_log import default_logs_dir  # noqa: E402
from status import StatusTracker  # noqa: E402
from tests.fakes import FakeSpeaker, FakeUi  # noqa: E402

CASES = Path("~/.local/share/appy/datasets/replay/cases.jsonl").expanduser()
PROJECTS = [{"slug": "mark-2---ninurta", "title": "Mark 2 - Ninurta"}, {"slug": "appy", "title": "Appy"},
            {"slug": "dummy", "title": "Dummy"}, {"slug": "fifi", "title": "Fifi"},
            {"slug": "smart-board", "title": "Smart board"}, {"slug": "workshop", "title": "Workshop"}]
HISTORY = 24  # messages from before the moment


class World:
    """What's behind the tools: it agrees to everything and remembers the state."""

    names = ("dummy", "soldering_iron", "usb", "lamp")

    def __init__(self, open_project=None):
        self.opened, self.led = open_project, {"on": True, "mode": "white", "brightness": 100, "white": "pure"}
        self.outlets = dict.fromkeys(self.names, False)
        self.playing = {"title": "Kiss", "artist": "Prince"}
        self.index = apps_mod.AppIndex([])
        self.index.entries = {n: {"id": n, "name": n, "generic": "", "keywords": [], "wmclass": ""}
                              for n in ("BambuStudio", "Firefox", "Spectacle", "Dolphin", "Visual Studio Code")}

    # the desk (desk_view.DeskView)
    def is_open(self):
        return self.opened is not None

    def open_project(self):
        return self.opened

    def open_spec(self):
        return None

    def add(self, **f):
        return json.dumps({"id": "t-1a2b", "kind": f.get("kind"), "project": f.get("project") or "general",
                           "line": f"- [ ] {f.get('text')}", "created_project": False})

    def file_note(self, text, body, project, said=""):
        return self.add(kind="note", text=text, project=project)

    def run(self, action, **a):
        if action == "open":
            self.opened = a.get("project")
            return json.dumps({"shown": self.opened, "part": a.get("part") or "overview", "open_items": 2, "card": "open"})
        if action == "close":
            self.opened = None
            return json.dumps({"card": "closed"})
        if action == "projects":
            return json.dumps({"shown": "projects", "projects": [p["slug"] for p in PROJECTS], "card": "open"})
        if action == "agenda":
            return json.dumps({"shown": "agenda", "items": ["Order more filament #t-1111",
                                                            "Label the drawers #t-2222"], "card": "open"})
        if action == "delete_project":
            return json.dumps({"deleted": a.get("project"), "undo": "the pill's Undo brings it back"})
        if action == "rename":
            return json.dumps({"renamed": a.get("project"), "title": a.get("text")})
        return json.dumps({"ok": True, "action": action})

    # the player (dj.DJ)
    def riff_state(self):
        return "playing"

    def play_music(self, query="", kind="track", queue=False):
        self.playing = {"title": query or "a song", "artist": "someone"}
        return json.dumps({"playing": query or kind, "queued": queue, **self.playing})

    def music_control(self, action="", value=None):
        if action == "now_playing":
            return json.dumps({"state": "playing", **self.playing})
        return json.dumps({"ok": True, "state": "paused" if action in ("pause", "stop") else "playing", **self.playing})

    def music_dislike(self, target="song"):
        return json.dumps({"ok": True, "skipped": True})

    def music_playlist(self, **_):
        return json.dumps({"ok": True})

    # the LED strip, the power strip
    def led(self, **changes):
        self.led.update({k: v for k, v in changes.items() if v is not None})
        return json.dumps(self.led)

    # apps.Apps
    def run_app(self, action, name):
        if action == "open":
            entry, score, _ = self.index.find(name)
            if entry is None:
                return json.dumps({"error": f"No app called {name}."})
            if score < apps_mod.CONFIDENT and not self.index.misheard(name):
                return json.dumps({"did_you_mean": entry["name"], "note": "ask before opening it"})
            return json.dumps({"opening": entry["name"], "note": "It's starting; that can take a few seconds."})
        return json.dumps({"closed": name} if action == "close" else {"open": ["the Claude app"]})


def arrange(world: World) -> list[dict]:
    """The world behind the real tools; the schemas the model gets."""
    from led_strip import LedStrip
    from power_strip import PowerStrip

    def cli(argv, **_):
        words = [str(w) for w in argv]
        if "light" in words:
            rest = words[words.index("light") + 1:]
            for i, w in enumerate(rest):
                if w in ("on", "off"):
                    world.led["on"] = w == "on"
                elif w.isdigit():
                    world.led["brightness"] = int(w)
                elif w in ("warm", "neutral", "cool", "cold", "pure"):
                    world.led["white"] = w
            out = world.led
        else:
            verb = next((w for w in words if w in ("on", "off")), None)
            if verb and words[-1] in world.outlets:
                world.outlets[words[-1]] = verb == "on"
            out = world.outlets
        return SimpleNamespace(returncode=0, stdout=json.dumps(out), stderr="")
    power = PowerStrip("strip", [{"name": n} for n in world.names], run=cli)
    led = LedStrip("strip", {"whites": ["warm", "neutral", "cool", "pure"], "colors": ["red", "blue", "green"]}, run=cli)
    tools.set_desk(world)
    tools.set_desk_projects(PROJECTS)
    tools.set_dj(world)
    tools.set_power_strip(power)
    tools.set_led_strip(led)
    tools.set_apps(SimpleNamespace(run=world.run_app, watching=True, index=world.index,
                                   is_open=lambda name, strong=False: False))
    return (tools.TOOL_SCHEMAS + tools.MEMORY_TOOL_SCHEMAS + tools.DESK_TOOL_SCHEMAS + power.schemas()
            + led.schemas() + tools.SCREENSHOT_TOOL_SCHEMAS + tools.LOOK_TOOL_SCHEMAS
            + tools.APPS_TOOL_SCHEMAS + tools.CLAUDE_TOOL_SCHEMAS + tools.COLORS_TOOL_SCHEMAS)


PRETEND = {  # tools whose own code would reach out, or need more than the world above
    "get_weather": {"city": "Sibiu", "day": 0, "current": {"temp_c": 7.2, "condition": "overcast"},
                    "today": {"high_c": 12.5, "low_c": 3.0, "condition": "rain showers"}},
    "look": {"looked_at": "the Claude app window", "description": "A 3D model of a helmet in a browser."},
    "send_screenshot": {"sent": "smartboard", "note": "It's on the smartboard now."},
    "screenshots_panel": {"open": True, "count": 6},
    "claude_usage": {"five_hour_window": {"used": "5%"}, "weekly_window": {"used": "42%"}, "card": "shown to him"},
    "memory_remember": {"ok": True}, "memory_forget": {"ok": True}, "memory_search": {"notes": []},
    "memory_read": {"text": ""}, "memory_undo": {"ok": True},
}


def before(log: Path, until: str) -> list[dict]:
    """The talk in `log` up to `until`, in the shape the agent keeps it."""
    msgs: list[dict] = []
    for e in map(json.loads, log.open()):
        if e["ts"][11:19] >= until:
            break
        kind = e["type"]
        if kind == "user":
            if msgs and msgs[-1]["role"] == "user":
                msgs.pop()  # a turn that never got its answer
            msgs.append({"role": "user", "content": e["text"]})
        elif kind == "tool_call" and msgs:
            msgs.append({"role": "assistant", "content": None, "tool_calls": [
                {"id": e["call_id"], "type": "function", "function": {"name": e["name"], "arguments": e["args"]}}]})
        elif kind == "tool_result" and msgs:
            msgs.append({"role": "tool", "tool_call_id": e["call_id"], "content": str(e["result"])[:600]})
        elif kind == "assistant":
            if not msgs or msgs[-1]["role"] == "assistant":
                msgs.append({"role": "user", "content": "[presence] (Appy's own line)"})
            msgs.append({"role": "assistant", "content": e["text"]})
    while msgs and msgs[-1]["role"] != "assistant" or msgs and msgs[-1].get("tool_calls"):
        msgs.pop()
    start = max(0, len(msgs) - HISTORY)
    while start < len(msgs) and msgs[start]["role"] != "user":
        start += 1
    return msgs[start:]


def fits(want: dict, args: dict) -> bool:
    for key, value in want.items():
        got = args.get(key)
        if isinstance(value, str) and len(value) > 1 and value[0] == value[-1] == "/":
            if not re.search(value[1:-1], str(got or ""), re.I):
                return False
        elif str(got).lower() != str(value).lower():
            return False
    return True


def problems(turn: dict, calls: list[tuple[str, dict, str]], reply: str, took: float) -> list[str]:
    """What this turn got wrong. `calls`: (name, args, result)."""
    out = []
    made = [(n, a) for n, a, r in calls if '"error"' not in r[:12] and '"say"' not in r[:8]]
    for name, want in turn.get("calls", []):
        if not any(n == name and fits(want, a) for n, a in made):
            out.append(f"no {name}{json.dumps(want)}")
    out += [f"called {n}" for n in turn.get("never", []) if any(n == name for name, _ in made)]
    if turn.get("said") and not re.search(turn["said"], reply, re.I):
        out.append(f"didn't say /{turn['said']}/")
    if turn.get("not_said") and (m := re.search(turn["not_said"], reply, re.I)):
        out.append(f"said {m.group(0)!r}")
    if took > turn.get("slower_than", 1e9):
        out.append(f"took {took:.1f}s")
    return out


def replay(case: dict, client, model: str, logs: Path, system: str) -> list[dict]:
    """One go at a case: for each turn {"say", "reply", "calls", "problems", "secs"}."""
    world = World(case.get("open"))
    schemas = arrange(world)
    tools.new_turn("(before)")
    tools.new_turn("")
    tools.reset_mode()
    if case.get("mode"):
        tools.set_mode(case["mode"])
    calls: list[tuple[str, dict, str]] = []
    last_send: list[float] = []

    def run(name: str, arguments: str) -> str:
        if name == "send_screenshot":  # the real guard, on what he said
            to = json.loads(arguments or "{}").get("to", "")
            said = tools.turn_text()
            ok = tools._PLACE_NAMED.get(to) and tools._PLACE_NAMED[to].search(said)
            if not ok and not getattr(tools, "_sent_there_just_now", lambda *_: False)(to, said):
                result = json.dumps({"error": f"He didn't ask to send anything to the {to}: nothing was sent."})
            else:
                tools._last_send = {"to": to, "at": time.monotonic()}
                result = json.dumps(PRETEND[name])
            last_send.append(time.monotonic())
        elif name in PRETEND:
            result = json.dumps(PRETEND[name])
        else:
            result = tools.run_tool(name, arguments)
        try:
            args = json.loads(arguments or "{}")
        except ValueError:
            args = {}
        args = args if isinstance(args, dict) else {}
        for key in ("project", "move_to"):  # what the tools took it for, not how the model wrote it
            if args.get(key):
                args[key] = desk_names.resolve(args[key], PROJECTS)[0] or args[key]
        calls.append((name, args, result))
        return result
    ui = FakeUi()
    agent = Agent(client, model=model, temperature=float(os.getenv("TEMPERATURE", "0.6")), system_prompt=system,
                  speaker=FakeSpeaker(), ui=ui, status=StatusTracker(lambda s: None), tools=schemas, run_tool=run,
                  stale_tools=tools.STALE_TOOLS, pinned_expression=tools.pinned_expression)
    try:
        import quick_say
        agent.quick_say = lambda n, a, r: quick_say.line(n, a, r, tools.turn_text(), tools.current_mode())
    except ImportError:
        pass
    redo: list[tuple[str, str, str]] = []
    agent.on_no_call = ClaimCheck.build(client, model, schemas, SimpleNamespace(claim=lambda **_: None))
    agent.on_no_call.start = lambda fn: fn()
    agent.on_no_call.redo = lambda *a: redo.append(a)
    agent.messages += before(logs / f"{case['log']}.jsonl", case["before"]) if case.get("log") else []
    out = []
    for turn in case["turns"]:
        calls.clear()
        redo.clear()
        said = turn["say"]
        tools.new_turn(said)
        force = tools.forced_call(said, agent.recent_tools, last_reply=agent.last_reply())
        t = time.monotonic()
        mark = len(ui.events)
        agent.run_turn(said, stamp=tools.turn_stamp("10:32 PM"), force=force)
        took, reply = time.monotonic() - t, agent.last_reply()
        if redo:
            user, claim, tool = redo[0]
            tools.new_turn(user, redo=True)
            agent.run_turn(REDO.format(claim=claim, user=user), stamp=tools.turn_stamp("10:32 PM"),
                           force=tools.ForcedCall(tool, None))
            reply += " / " + agent.last_reply()
        errors = [e for e in ui.events[mark:] if e[0] == "turn_error"]
        wrong = problems(turn, calls, reply, took) + (["the turn failed"] if errors or not agent.last_turn_ok else [])
        out.append({"say": said, "reply": reply, "calls": [(n, a) for n, a, _ in calls], "problems": wrong, "secs": took})
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cases", nargs="?", type=Path, default=CASES)
    ap.add_argument("--logs", type=Path, default=default_logs_dir())
    ap.add_argument("--only")
    ap.add_argument("--reps", type=int, default=1)
    ap.add_argument("-v", action="store_true", help="every turn, not just the wrong ones")
    args = ap.parse_args()
    client = openai.OpenAI(base_url=os.getenv("BASE_URL") or "http://127.0.0.1:1234/v1",
                           api_key=os.getenv("API_KEY") or "lm-studio", timeout=120, max_retries=0)
    model = os.getenv("MODEL", "google/gemma-4-26b-a4b")
    system = (ROOT / os.getenv("PROMPT_FILE", "prompt.txt")).read_text()
    good = total = 0
    for case in (json.loads(line) for line in args.cases.open() if line.strip()):
        if args.only and args.only not in case["id"]:
            continue
        wins = 0
        shown = io.StringIO()
        for _ in range(args.reps):
            with contextlib.redirect_stdout(io.StringIO()) as noise:
                turns = replay(case, client, model, args.logs, system)
            wrong = [t for t in turns if t["problems"]]
            wins += not wrong
            for t in turns if args.v else wrong:
                shown.write(f"     {t['say']!r} -> {t['reply']!r} {t['secs']:.1f}s\n"
                            f"       calls: {t['calls']}\n" + "".join(f"       ! {p}\n" for p in t["problems"]))
            if args.v and wrong:
                shown.write("       " + " ".join(noise.getvalue().split())[:600] + "\n")
        good, total = good + wins, total + args.reps
        print(f"{'ok ' if wins == args.reps else 'BAD'} {wins}/{args.reps} {case['id']}: {case.get('why', '')}")
        print(shown.getvalue(), end="", flush=True)
    print(f"\n{good} of {total} right")
    return 0 if good == total else 1


if __name__ == "__main__":
    sys.exit(main())
