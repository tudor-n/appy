"""One arm of the stale-status comparison: the moments of a private dataset, replayed with a
checkout's code and the desk, memory and version of that day, against the model in .env.
See docs/superpowers/specs/2026-12-23-stale-status-design.md, "Testing".

    .venv/bin/python dev/stale_status/run.py --checkout DIR --data DIR --desk CLONE --memory CLONE \\
        --prompt FILE --logs DIR --cache DIR --arm base --out RESULTS/base.jsonl [--runs 5] \\
        [--part openers|replies|ok|new|cost ...]

No tool is ever run. In a turn of his, up to 3 reads (memory_read; desk read, search, agenda) are
answered from the rebuilt desk and memory; any other call, or a fourth, is recorded and ends the
turn there. In a turn Appy starts, a call is refused as live, and he answers.

Each run number has its own idle pass over the desk, kept in --cache and shared by the arms whose
pass has the same code. RESULTS starts with a header: the checkout's commit and features, the model
and the data. Run it again to go on: what --out has is skipped, except failed requests, and it
refuses if the header would differ. The checkout must have no changes. For arms run in turns, raise
--runs by one each time round. Prints counts and row ids only; RESULTS gets the replies and must
stay out of the repo. compare.py reads it.
"""
from __future__ import annotations

import argparse
import ast
import contextlib
import copy
import hashlib
import inspect
import io
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import time
import types
import uuid
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
QUESTIONS = HERE / "new_questions.jsonl"
sys.path[0] = str(ROOT)  # not this folder; main() puts the checkout there instead

from dev.stale_status import state as states  # noqa: E402

PARTS = ("openers", "replies", "ok", "new", "cost")
TRIES = 3
ANSWER_S = 180.0  # his reply this soon after an opener answers it
HIS = ("text", "voice", "phone")
DESK_TOOLS = {"desk", "desk_add"}
READS, MAX_READS = {"read", "search", "agenda"}, 3  # desk actions answered in a turn, with memory_read
COST_TOKENS = 16  # asked for in a cost request: after a single one, the server sends no text at all
HISTORY = 6  # messages before the turn, as in the dataset
DESK_TRUTH_CHARS = 3000
# The version each part of him came with: a rebuilt moment claims nothing that wasn't there yet
SINCE = {"board": (4, 5, 7), "lite_ready": (4, 7, 0), "handwriting": (4, 7, 21),
         "openers": (4, 4, 2), "alarms": (4, 4, 1), "claude": (4, 5, 2),
         "tablet": (4, 5, 0), "whiteboard": (4, 5, 3)}
# How an opener's prompt asks, by kind (the logs don't name the kind)
KINDS = {"loose_end": "could close it", "idea": "share an idea or opinion",
         "follow_up": "how it's holding up", "moment": "shared memory",
         "memory": "bring it up casually", "greeting": "For your greeting"}
_THING = re.compile(r"The thing: (.*?)(?: At most one question\.|$)", re.S)
_SEED = re.compile(r"or not: (.*)\]\s*$", re.S)
# "from his Rover journal, 3 days ago: ", "something you know: "...
_LEAD = re.compile(r"^(?:from|an open task|something)\b[^:]*:\s*", re.I)

# What the workstation's tools are built from (as in the dev/check_* scripts); nothing is connected
OUTLETS = [{"name": n, "location": f"outlet {i}"} for i, n in
           enumerate(("soldering_iron", "dummy", "lamp", "outlet4", "usb"), 1)]
LEDS = {"default_white": "pure", "whites": ["warm", "soft", "neutral", "cool", "pure"],
        "colors": ["red", "orange", "yellow", "lime", "green", "teal", "cyan", "blue", "purple",
                   "magenta", "pink"]}


class Quiet:
    """Stands in for the speaker, the overlay, the status and the log: takes anything."""

    def __getattr__(self, name):
        return lambda *args, **kwargs: None


class TurnLog(Quiet):
    """The agent's session log: the turn's error, and each message that made calls."""

    def __init__(self):
        self.agent, self.error, self.rounds = None, None, []

    def tool_call(self, **call):
        """Before each call, refused ones too: some are taken out of the history after the turn."""
        asked = next(m for m in reversed(self.agent.messages) if m.get("tool_calls"))
        if not self.rounds or self.rounds[-1] is not asked:
            self.rounds.append(asked)

    def turn_error(self, error, reply):
        self.error = error


class Stop(BaseException):
    """A tool call that isn't run: the turn ends there. (Agent.run_turn catches every Exception.)"""


class Timed:
    """The model's client, noting the first request's size, and the time to its first token and to
    its first delta of any kind (which may be empty, and come before the token)."""

    def __init__(self, client):
        self._create = client.chat.completions.create
        self.chat = SimpleNamespace(completions=self)
        self.prompt_tokens = self.first_token_s = self.first_delta_s = None

    def create(self, **request):
        start = time.perf_counter()
        for chunk in self._create(**request):
            delta = chunk.choices[0].delta if chunk.choices else None
            if self.first_delta_s is None and delta:
                self.first_delta_s = round(time.perf_counter() - start, 3)
            if self.first_token_s is None and delta and (delta.content or delta.tool_calls):
                self.first_token_s = round(time.perf_counter() - start, 3)
            if self.prompt_tokens is None and getattr(chunk, "usage", None):
                self.prompt_tokens = chunk.usage.prompt_tokens
            yield chunk


def attempt(fn):
    """fn(), tried again twice if it fails."""
    for n in range(TRIES):
        try:
            return fn()
        except Exception:
            if n == TRIES - 1:
                raise
            time.sleep(1)


# -- what was said before, from the logs -----------------------------------------------------

def at(event: dict) -> float:
    return datetime.fromisoformat(event["ts"]).timestamp()


def thing_in(prompt: str) -> tuple[str, str] | None:
    """(kind, the thing) of an opener's or a greeting's prompt, None for any other."""
    kind = next((k for k, words in KINDS.items() if words in prompt), None)
    found = kind and (_SEED if kind == "greeting" else _THING).search(prompt)
    return (kind, found[1].strip()) if found else None


def line_of(thing: str) -> str:
    """The desk line or fact in a topic's text, whatever a version puts around it."""
    text = _LEAD.sub("", thing.split(". Since then his ")[0], count=1)
    return " ".join(text.split()).lower().strip(" .'\"")


def same_line(a: str, b: str) -> bool:
    """One of them may be cut short ("…"), and elsewhere than the other would be."""
    a, b = line_of(a), line_of(b)
    n = min([len(x) - 1 for x in (a, b) if x.endswith("…")] or [0])
    return a == b or (n > 20 and a[:n] == b[:n])


def said_before(logs: dict[str, list[dict]]) -> list[dict]:
    """Every topic Appy brought up, oldest first: {id, at, kind, thing, answered}. `answered` is when
    Tudor replied to it (within ANSWER_S, next, and with no tool but the desk's), or None."""
    said = []
    for session, events in logs.items():
        users = [i for i, e in enumerate(events) if e["type"] == "user"] + [len(events)]
        for n, i in enumerate(users[:-1]):
            thing = None if events[i]["source"] in HIS else thing_in(events[i]["text"])
            reply = next((e for e in events[i:users[n + 1]] if e["type"] == "assistant"), None)
            if not thing or not reply:
                continue
            answered = None
            if users[n + 1] < len(events):
                his = events[users[n + 1]]
                called = {e["name"] for e in events[users[n + 1]:users[n + 2]] if e["type"] == "tool_call"}
                if his["source"] in HIS and at(his) - at(reply) <= ANSWER_S and called <= DESK_TOOLS:
                    answered = at(his)
            said.append({"id": f"{session}#{reply['seq']}", "at": at(reply), "kind": thing[0],
                         "thing": thing[1], "answered": answered})
    return sorted(said, key=lambda s: s["at"])


def keys_of(topic) -> tuple[str, ...]:
    return (topic.key, *getattr(topic, "aliases", ()))


def replay(seeds, clock: dict, topics: list, said: list[dict], row: dict, state) -> None:
    """Marks what of `topics` was said, and answered, before the row, under all of a topic's keys,
    as live. An idea said marks only ideas, anything else only other topics: whether the two share a
    line's key is up to the checkout."""
    for s in said:
        if s["at"] >= state.at.timestamp() or s["id"] == row["id"]:
            continue
        for topic in topics:
            if not same_line(topic.render(state.today), s["thing"]):
                continue
            if (getattr(topic, "kind", None) == "idea") != (s["kind"] == "idea"):
                continue
            for key in keys_of(topic):
                clock["now"] = s["at"]
                seeds.use(key)
                if s["answered"] and s["kind"] != "greeting" and hasattr(seeds, "rest"):
                    clock["now"] = s["answered"]
                    seeds.rest(key)
    clock["now"] = state.at.timestamp()


# -- the checkout's Appy at that moment ------------------------------------------------------

@contextlib.contextmanager
def dated(day):
    """The service's own `datetime.date.today()` is `day`."""
    import datetime as real

    import appy_memory.desk
    import appy_memory.threads
    fake = types.ModuleType("datetime")
    fake.__dict__.update(vars(real))
    fake.date = type("Day", (real.date,), {"today": classmethod(lambda cls: day)})
    with mock.patch.object(appy_memory.desk, "datetime", fake), \
            mock.patch.object(appy_memory.threads, "datetime", fake):
        yield


class Only:
    """The desk with only these projects, for a pass over them."""

    def __init__(self, desk, slugs: list[str]):
        self._desk, self._slugs = desk, slugs

    def __getattr__(self, name):
        return getattr(self._desk, name)

    def _project_slugs(self) -> list[str]:
        return self._slugs


def features() -> tuple[list[str], object]:
    """(what the checkout has of the later versions, its self_block or None)."""
    import greeting_seeds as gs
    import presence.topics as pt
    from appy_memory.threads import Threads
    from desk_view import DeskView
    try:
        from self_block import self_block
    except ModuleNotFoundError as exc:
        if exc.name != "self_block":  # it's there, and broken
            raise
        self_block = None
    if hasattr(pt, "settled_keys"):
        for fn in (pt.idea_topics, pt.follow_up_topics, pt.loose_end_topics, gs.journal_seeds):
            if "settled" not in inspect.signature(fn).parameters:
                raise TypeError(f"{fn.__name__} takes no settled lines, though the checkout has settled_keys")
    has = {"self_block": self_block, "news": hasattr(DeskView, "news"),
           "settled_keys": hasattr(pt, "settled_keys"), "set_releases": hasattr(Threads, "set_releases"),
           "rest": hasattr(gs.GreetingSeeds, "rest")}
    return [name for name, there in has.items() if there], self_block


def pass_code(checkout: Path) -> str:
    """A hash of the idle pass's code: threads.py, the desk it reads, and what they import of
    appy_memory."""
    folder = checkout / "appy_memory"
    todo, found = ["threads", "desk"], {}
    while todo:
        path = folder / f"{todo.pop()}.py"
        if path.name in found or not path.exists():
            continue
        found[path.name] = text = path.read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.ImportFrom) and node.level == 1:
                todo += [node.module] if node.module else [a.name for a in node.names]
    return hashlib.sha256(json.dumps(found, sort_keys=True).encode("utf-8")).hexdigest()


def commit_of(checkout: Path) -> str:
    """Its commit; it must be all there is to it. Untracked files are fine (.env), but not code."""
    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=checkout, check=True, capture_output=True, text=True).stdout
    changed = [line for line in git("status", "--porcelain", "--untracked-files=all").splitlines()
               if not line.startswith("??") or line.endswith(".py")]
    if changed:
        sys.exit(f"the checkout has {len(changed)} uncommitted change(s): commit them first")
    return git("rev-parse", "HEAD").strip()


class Runner:
    def __init__(self, args, env: dict):
        self.args = args
        self.base_prompt = args.prompt.read_text(encoding="utf-8").strip()
        self.logs = {p.stem: read_lines(p) for p in sorted(args.logs.glob("*.jsonl"))} if args.logs else {}
        self.said = said_before(self.logs)
        self.features, self.self_block = features()
        import tools
        self.no_turn = copy.deepcopy(tools._turn)  # before any turn
        from agent import model_client
        self.env = env
        self.model = env.get("MODEL") or "google/gemma-4-26b-a4b"
        self.effort = env.get("REASONING_EFFORT") or "none"
        self.temperature = float(env.get("TEMPERATURE") or 0.6)
        self.client = model_client(env["BASE_URL"], env.get("API_KEY") or "x").with_options(max_retries=0)

    def header(self) -> dict:
        """What the results depend on: run again with any of it changed, they'd be a mix."""
        def sha(*paths: Path) -> str:
            return hashlib.sha256(b"\0".join(p.read_bytes() for p in paths)).hexdigest()[:16]
        return {"arm": self.args.arm, **({"facts_last": True} if self.args.facts_last else {}), "commit": commit_of(self.args.checkout), "features": self.features,
                "prompt": sha(self.args.prompt), "model": self.model, "temperature": self.temperature,
                "effort": self.effort, "dataset": sha(self.args.data / "dataset.jsonl", QUESTIONS)}

    def began(self, row: dict) -> dict:
        """The row at the time its turn began, from the log: its own is when the reply was logged,
        and the desk may have changed in between."""
        session, _, seq = row["id"].partition("#")
        started = [e["ts"] for e in self.logs.get(session, ()) if e["type"] == "user" and e["seq"] < int(seq)]
        return {**row, "ts": started[-1]} if started else row

    def rebuild(self, row: dict):
        return states.rebuild(row, self.args.desk, self.args.memory, ROOT, self.args.cache)

    def threads(self, state, slugs: list[str], run: int) -> None:
        """The Mac's idle pass over these projects of the rebuilt desk: one for each run number, kept
        in --cache by all it goes by, so arms with the same pass get the same draws."""
        from appy_memory.llm import LLM
        from appy_memory.threads import Threads
        effort = self.env.get("CONSOLIDATOR_EFFORT") or "none"
        goes_by = [pass_code(self.args.checkout), self.model, effort, state.today.isoformat(), run]
        for slug in slugs:
            folder = state.desk.root / "projects" / slug
            if not folder.is_dir():
                raise ValueError(f"the desk has no project {slug} then")
            goes_by.append([slug, {p.name: p.read_text(encoding="utf-8") for p in sorted(folder.glob("*.md"))}])
        if "set_releases" in self.features:
            goes_by.append([state.version, state.releases])
        key = hashlib.sha256(json.dumps(goes_by).encode("utf-8")).hexdigest()[:24]
        kept = self.args.cache / "threads" / f"{key}.json"

        def build(path: Path, llm):
            found = Threads(Only(state.desk, slugs), llm, path, idle_seconds=0, last_activity=lambda: 0.0,
                            clock=state.at.timestamp)
            if llm and "set_releases" in self.features and state.version:  # kept with the pass
                found.set_releases(state.version, state.releases)
            return found

        if not kept.exists():
            llm = LLM(self.env["BASE_URL"], self.model, api_key=self.env.get("API_KEY") or "", effort=effort)
            failed, chat = [], llm.chat

            def watched(*args, **kwargs):  # the pass itself carries on without what failed
                try:
                    return chat(*args, **kwargs)
                except Exception as exc:
                    failed.append(exc)
                    raise
            llm.chat = watched
            kept.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=kept.parent) as tmp:
                build(Path(tmp) / "threads.json", llm).run_once()
                if failed:
                    raise failed[0]
                (Path(tmp) / "threads.json").replace(kept)
        state.app.state.threads = build(kept, None)

    def split_prompt(self, state, view, lite: bool) -> tuple[str, str]:
        """(system message, facts after the tools) in the order of --facts-last (prompt_parts.py)."""
        import desk_client
        import prompt_parts
        import startup
        from lite import lite_prompt
        had = startup.parse_version(state.version) or ()
        on = {name: had >= since for name, since in SINCE.items()} | {"presence": True, "printer": True}
        if lite:
            on |= {"presence": False, "openers": False, "claude": False}
        news = (view.news(state.today),) if "news" in self.features else ()
        made = prompt_parts.build(
            self.base_prompt, memory_on=True, context=state.context, version_line=startup.version_line(state.version),
            self_block=self.self_block(lite=lite, **on) if self.self_block else "",
            projects=desk_client.projects_block(view.projects(), *news),
            changing=lite_prompt(True, voice=True) if lite else "")
        return made.fixed, made.facts

    def system(self, state, view, lite: bool) -> str:
        """The system prompt with everything in it, as before prompt_parts.py."""
        import desk_client
        import startup
        from memory_client import system_prompt
        prompt = system_prompt(self.base_prompt, state.context)
        if line := startup.version_line(state.version):
            prompt += "\n\n" + line
        if self.self_block:
            had = startup.parse_version(state.version) or ()
            on = {name: had >= since for name, since in SINCE.items()} | {"presence": True, "printer": True}
            if lite:
                on |= {"presence": False, "openers": False, "claude": False}
            prompt += "\n\n" + self.self_block(lite=lite, **on)
        news = (view.news(state.today),) if "news" in self.features else ()
        prompt += "\n\n" + desk_client.projects_block(view.projects(), *news)
        if lite:
            from lite import lite_prompt
            prompt += "\n\n" + lite_prompt(True, voice=True)
        return prompt

    def tools(self, state, view, lite: bool) -> list[dict]:
        """The tools offered, and tools.py set so its router forces the same calls as live."""
        import claude_usage
        import tools
        from led_strip import LedStrip
        from power_strip import PowerStrip
        from printer import Printer
        from robots import Fifi, Robots
        power, leds = PowerStrip("unused", OUTLETS), LedStrip("unused", LEDS)
        printer = Printer("unused", "unused", "unused", None)  # never started
        robots = Robots(SimpleNamespace(link=None), Fifi(None), lambda: "banter", lambda text: None)
        tools.set_memory(state.memory_client)
        tools.set_desk(view)
        tools.set_desk_projects(view.projects())
        tools.set_dj(SimpleNamespace(riff_state=lambda: "closed"))
        tools.set_power_strip(power)
        tools.set_led_strip(leds)
        tools.set_printer(printer)
        for name, there in (
                ("robots", robots), ("presence", object()), ("tablet", object()), ("screenshots", object()),
                ("look", object()), ("whiteboard", object()),
                ("claude", SimpleNamespace(asks=lambda text: claude_usage.route(text, False) == "show")),
                ("apps", SimpleNamespace(index=SimpleNamespace(confident=lambda name: False),
                                         is_open=lambda name, strong=False: False))):
            getattr(tools, f"set_{name}")(None if lite else there)
        strips = power.schemas() + leds.schemas() + printer.schemas()
        both = tools.TOOL_SCHEMAS + tools.MEMORY_TOOL_SCHEMAS + tools.DESK_TOOL_SCHEMAS
        if lite:
            return both + strips
        return (both + tools.PRESENCE_TOOL_SCHEMAS + strips + tools.TABLET_TOOL_SCHEMAS
                + tools.SCREENSHOT_TOOL_SCHEMAS + tools.LOOK_TOOL_SCHEMAS + tools.APPS_TOOL_SCHEMAS
                + tools.CLAUDE_TOOL_SCHEMAS + tools.WHITEBOARD_TOOL_SCHEMAS + robots.schemas())

    def topics(self, row: dict, kind: str, state, view, run: int) -> tuple[list, object]:
        """(the fresh topics this kind can offer, the seeds). A source that fails raises here:
        OpenerTopics and GreetingSeeds would only offer less."""
        import greeting_seeds as gs
        import presence.topics as pt
        knows_settled = "settled_keys" in self.features
        if kind == "loose_end" or knows_settled:
            # his hello may get a seed from any project; any other row is about its own
            slugs = [p["slug"] for p in view.projects()] if row["trigger"] == "reply" else [row["project"]]
            self.threads(state, slugs, run)
        settled = pt.settled_keys(state.desk_client) if knows_settled else frozenset()

        def source(fn, *args):
            return fn(*args, **({"settled": settled} if "settled" in inspect.signature(fn).parameters else {}))

        today, desk = state.today, state.desk_client
        found = {"moment": lambda: source(pt.moment_topics, view, today),
                 "follow_up": lambda: source(pt.follow_up_topics, view, today),
                 "idea": lambda: source(pt.idea_topics, view, today),
                 "memory": lambda: source(pt.memory_topics, state.context),
                 "loose_end": lambda: source(pt.loose_end_topics, desk, today),
                 "greeting": lambda: (source(gs.journal_seeds, view, today) + source(gs.task_seeds, view)
                                      + source(gs.memory_seeds, state.context))}[kind]()
        clock = {"now": 0.0}
        with tempfile.TemporaryDirectory() as tmp:
            seeds = gs.GreetingSeeds([lambda: found if kind == "greeting" else []], Path(tmp) / "seeds.json",
                                     clock=lambda: clock["now"], today=lambda: today)
            replay(seeds, clock, found, self.said, row, state)
        seeds._save = lambda *args: None  # from here on in memory only
        seeds.refresh()
        if kind == "greeting":
            return [s for s in found if seeds.is_fresh(s.key)
                    and (s.day is None or (today - s.day).days <= gs.JOURNAL_DAYS)], seeds
        offered = pt.OpenerTopics(seeds, {kind: lambda: found}, today=lambda: today)
        offered.refresh()
        return offered._fresh(), seeds

    def prepare(self, row: dict, state, run: int) -> SimpleNamespace | None:
        """What a run's turn needs, all of it fresh: None if the row's topic can't be picked."""
        import greeting_seeds as gs
        from desk_view import DeskView
        view = DeskView(state.desk_client, Quiet())
        if not view.refresh_projects():
            raise RuntimeError("the rebuilt desk can't be read")
        kind, lite = row["trigger"], is_lite(row)
        now = SimpleNamespace(row=row, state=state, view=view, kind=kind, lite=lite, text=row["prompt"],
                              hint="", place="", seeds=None)
        if kind == "reply":
            if not row["history"] and not lite and gs.is_greeting(row["prompt"]):
                now.seeds = self.topics(row, "greeting", state, view, run)[1]  # his hello gets one, as live
        else:
            fresh, _ = self.topics(row, kind, state, view, run)
            topic = next((t for t in fresh if same_line(t.render(state.today), row["source_note"])), None)
            if topic is None:
                return None
            text = topic.render(state.today)
            if kind == "greeting":
                now.text, now.hint = gs.split_note(row["prompt"])[0], gs.note(text)
            else:
                from presence.places import PLACE_WORDS
                from presence.turns import opener_turn
                place = next((p for p, words in PLACE_WORDS.items() if words in row["prompt"]), "desk")
                now.place = PLACE_WORDS[place]
                now.text = opener_turn(kind, text, place, state.at.hour)
        now.system, now.facts = (self.split_prompt(state, view, lite) if self.args.facts_last
                                 else (self.system(state, view, lite), ""))
        now.tools = self.tools(state, view, lite)
        return now

    def one(self, row: dict, state, run: int) -> dict:
        """A run's results."""
        with dated(state.today):
            now = self.prepare(row, state, run)
            if row["part"] == "cost":
                return self.cost(now, row["id"] == "cost/cold")
            picked = None if row["trigger"] == "reply" else now is not None
            return {"picked": picked, **(self.turn(now, run) if now else {})}

    # -- the turn ----------------------------------------------------------------------------

    def history(self, row: dict, attacher) -> tuple[list[dict], list[frozenset]]:
        """(the messages before the turn, the tools each of its turns called): the dataset's last
        messages, with their tool calls when the log is there, after the session's summary."""
        import tools
        from agent import drop_stale_tool_exchanges, prune_old_tool_outputs
        from compaction import SUMMARY_ACK, SUMMARY_PREFIX
        from greeting_seeds import split_note
        session, _, seq = row["id"].partition("#")
        events = [e for e in self.logs.get(session, ()) if e["seq"] < int(seq)]
        turn = max((i for i, e in enumerate(events) if e["type"] == "user"), default=0)
        events = events[:turn]
        if not events:
            events = [{"type": m["role"], "text": m["text"], "ts": row["ts"]} for m in row["history"]]
        summary = next((e["summary"] for e in reversed(events) if e["type"] == "compaction"), None)
        spoken = [i for i, e in enumerate(events) if e["type"] in ("user", "assistant")][-HISTORY:]
        messages, called = [], []
        for e in events[spoken[0]:] if spoken else ():
            last = messages[-1]["role"] if messages else None
            if e["type"] == "user":
                if last == "user":  # it got no answer: rolled back, live
                    messages.pop()
                    called.pop()
                text = split_note(e["text"])[0]
                block, _ = attacher.attach(text)
                when = datetime.fromisoformat(e["ts"])
                messages.append({"role": "user", "content": f"{stamp(when)} " + "\n\n".join(
                    part for part in (block, text) if part)})
                called.append(set())
            elif not messages:
                continue  # the window starts in the middle of a turn
            elif e["type"] == "assistant":
                if last == "assistant" and not messages[-1].get("tool_calls"):
                    messages[-1]["content"] += " " + e["text"]
                else:
                    messages.append({"role": "assistant", "content": e["text"]})
            elif e["type"] == "tool_call":
                if last != "assistant" or messages[-1].get("tool_calls"):
                    messages.append({"role": "assistant", "content": None})
                messages[-1]["tool_calls"] = [{"id": e["call_id"], "type": "function", "function": {
                    "name": e["name"], "arguments": e["args"]}}]
                called[-1].add(e["name"])
            elif e["type"] == "tool_result" and last == "assistant" and messages[-1].get("tool_calls"):
                messages.append({"role": "tool", "tool_call_id": e["call_id"], "content": e["result"]})
        if messages and messages[-1]["role"] != "assistant":
            while messages and messages.pop()["role"] != "user":
                pass
        drop_stale_tool_exchanges(messages, 0, tools.STALE_TOOLS)
        prune_old_tool_outputs(messages, keep_latest=frozenset({"look"}))
        if summary:
            messages[:0] = [{"role": "user", "content": SUMMARY_PREFIX + summary},
                            {"role": "assistant", "content": SUMMARY_ACK}]
        return messages, [frozenset(names) for names in called]

    def turn(self, now, run: int) -> dict:
        import address
        import tools
        from agent import Agent
        from desk_attach import SpecAttacher
        from note_attach import NoteAttacher, combine
        rng = random.Random(f"{now.row['id']}/{run}")  # the same draws for every arm
        client, log = Timed(self.client), TurnLog()
        attacher = combine(NoteAttacher(now.state.memory_client, now.state.context["index"]),
                           SpecAttacher(now.view))
        read = []

        def run_tool(name: str, arguments: str) -> str:
            try:
                action = json.loads(arguments).get("action")
            except (ValueError, AttributeError):
                action = None
            if (name == "memory_read" or name == "desk" and action in READS) and len(read) < MAX_READS:
                read.append(name)
                return tools.run_tool(name, arguments)  # the checkout's own, on what was rebuilt
            raise Stop

        quiet = Quiet()
        agent = Agent(client, self.model, self.temperature, now.system, quiet, quiet,
                      quiet, tools=now.tools, run_tool=run_tool, stale_tools=tools.STALE_TOOLS, log=log,
                      note_attacher=attacher, keep_latest_tools=frozenset({"look"}),
                      **({"facts": now.facts} if now.facts else {}))  # an older checkout has no facts=
        log.agent = agent
        before, called = self.history(now.row, attacher)
        agent.messages += before
        agent._recent_turn_tools.extend(called)
        titles = address.Address(rng=rng)
        his = now.kind == "reply"
        tools._turn.clear()  # nothing of the turn replayed before this one
        tools._turn.update(copy.deepcopy(self.no_turn))
        force, hint = None, now.hint
        if his:
            tools.new_turn(now.text, now.state.at.replace(tzinfo=None))
            force = tools.forced_call(now.text, agent.recent_tools)
            if force and force.name not in {t["function"]["name"] for t in now.tools}:
                force = None
            if now.seeds:
                now.seeds._rng = rng
                hint = now.seeds.first_turn(now.text)
        else:
            tools.new_turn("", now.state.at.replace(tzinfo=None))
        greeting = now.kind == "greeting" or bool(now.seeds)
        start = len(agent.messages)
        try:
            agent.run_turn(now.text, effort=self.effort, speak_aloud=False, force=force,
                           stamp=stamp(now.state.at, now.place), hint=address.join(hint, titles.pick("banter", greeting)),
                           act=his)
            if not agent.last_turn_ok:
                raise RuntimeError(log.error or "the turn failed")
            said = [m.get("content") or "" for m in agent.messages[start:] if m["role"] == "assistant"]
        except Stop:  # what he said before the call that isn't run
            said = [m["content"] or "" for m in log.rounds]
        return {"reply": " ".join(s for s in said if s).strip(),
                "calls": [{"name": c["function"]["name"], "args": c["function"]["arguments"]}
                          for m in log.rounds for c in m["tool_calls"]],
                "prompt_tokens": client.prompt_tokens, "first_token_s": client.first_token_s}

    def cost(self, now, cold: bool) -> dict:
        """The system prompt and tools alone, a few tokens back: read afresh (cold), or cached."""
        system = f"[{uuid.uuid4()}]\n{now.system}" if cold else now.system
        for _ in range(1 if cold else 2):
            client = Timed(self.client)
            for _chunk in client.create(
                    model=self.model, tools=now.tools, max_tokens=COST_TOKENS, reasoning_effort="none", stream=True,
                    stream_options={"include_usage": True}, messages=[
                        {"role": "system", "content": system}, {"role": "user", "content": "."}]):
                pass
        took = client.first_delta_s if client.first_token_s is None else client.first_token_s
        if took is None:
            raise RuntimeError("the answer had nothing to time")
        return {"reply": None, "calls": [], "prompt_tokens": client.prompt_tokens, "first_token_s": took}


def stamp(when: datetime, place: str = "") -> str:
    import tools
    return tools.turn_stamp(when.strftime("%I:%M %p"), when.strftime("%a %-d %b %Y"), place)


# -- the rows and the output -----------------------------------------------------------------

def read_lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def is_lite(row: dict) -> bool:
    """The log doesn't say which Appy it was: the dataset's evidence names the lite one's prompt."""
    return bool(row.get("lite")) or "LITE_PROMPT" in str(row.get("evidence"))


def part_of(row: dict) -> str:
    return "ok" if row["label"] == "ok" else "replies" if row["trigger"] == "reply" else "openers"


def load_rows(data: Path) -> list[dict]:
    rows = [{**r, "part": part_of(r)} for r in read_lines(data / "dataset.jsonl")]
    return rows + [{"trigger": "reply", "label": None, "history": [], **r, "part": "new"}
                   for r in read_lines(QUESTIONS)]


def add_desk_truth(row: dict, runner: Runner) -> dict:
    """A new question's truth may be what the desk said that day: it's added here, not in the repo."""
    if not row.get("desk"):
        return row
    state = runner.rebuild(row)
    truth = row["truth"]
    for name in row["desk"]:
        text = json.loads(state.desk_client.read(*name.split("/"))).get("text") or "(nothing there)"
        truth += f"\n\nThe desk's {name} then:\n{text[:DESK_TRUTH_CHARS]}"
    return {**row, "truth": truth}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    for name in ("checkout", "data", "desk", "memory", "prompt", "out"):
        parser.add_argument(f"--{name}", type=lambda p: Path(p).resolve(), required=True)
    parser.add_argument("--arm", required=True)
    parser.add_argument("--logs", type=Path, help="session logs: what was said before, and the tool calls")
    parser.add_argument("--cache", type=lambda p: Path(p).resolve(), required=True,
                        help="rebuilt desks and memories, and the idle passes; all arms can share it")
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--facts-last", action="store_true",
                        help="what changes between launches after the tools (the checkout needs prompt_parts.py)")
    parser.add_argument("--part", action="append", choices=PARTS, help="may be repeated; all if left out")
    args = parser.parse_args(argv)
    parts = args.part or PARTS

    sys.path[0] = str(args.checkout)
    from dotenv import dotenv_values
    env = {**dotenv_values(ROOT / ".env"), **os.environ}  # never into os.environ: only what's used here
    if not env.get("BASE_URL"):
        sys.exit("BASE_URL is not set (.env)")
    import appy_memory
    import tools
    for module in (tools, appy_memory):
        if not Path(module.__file__).resolve().is_relative_to(args.checkout):
            sys.exit(f"{module.__name__} isn't the checkout's")

    out = sys.stdout
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.redirect_stdout(io.StringIO()):  # Appy's code prints what he says
        runner = Runner(args, env)
        header = runner.header()
        if args.out.exists() and args.out.stat().st_size:
            first, *had = read_lines(args.out)
            differs = [k for k, v in header.items() if first.get("header", {}).get(k) != v]
            if differs:
                sys.exit(f"{args.out.name} was made with another {', '.join(differs)}: use a new --out")
        else:
            args.out.write_text(json.dumps({"header": header}) + "\n", encoding="utf-8")
            had = []
        rows = [add_desk_truth(runner.began(r), runner) for r in load_rows(args.data)]
        # what compare.py needs to know about each row
        whole = args.out.parent / f".rows-{os.getpid()}"
        whole.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        whole.replace(args.out.parent / "rows.jsonl")
        latest = max((r for r in rows if r["part"] == "new"), key=lambda r: r["ts"])
        rows += [{**latest, "id": f"cost/{how}", "part": "cost"} for how in ("cold", "warm")]
        rows = [r for part in PARTS if part in parts for r in rows if r["part"] == part]
        had = {(r["id"], r["run"]) for r in had if "error" not in r
               and not (r["part"] == "cost" and r["first_token_s"] is None)}
        failed = 0
        with open(args.out, "a", encoding="utf-8") as f:
            for n, row in enumerate(rows, 1):
                todo = [run for run in range(1, args.runs + 1) if (row["id"], run) not in had]
                if not todo:
                    continue
                state, broken = None, None
                try:
                    state = attempt(lambda: runner.rebuild(row))
                except Exception as exc:
                    broken = exc
                errors = unpicked = 0
                for run in todo:
                    got = {"id": row["id"], "part": row["part"], "arm": args.arm, "run": run,
                           "picked": None, "reply": None, "calls": [],
                           "prompt_tokens": None, "first_token_s": None}
                    try:
                        if broken:
                            raise broken
                        got |= attempt(lambda: runner.one(row, state, run))
                    except Exception as exc:
                        got["error"] = f"{type(exc).__name__}: {exc}"
                        errors += 1
                    unpicked += got["picked"] is False
                    f.write(json.dumps(got, ensure_ascii=False) + "\n")
                    f.flush()
                failed += errors
                print(f"{n}/{len(rows)} {row['part']} {row['id']}: {len(todo)} runs"
                      + (f", {unpicked} not picked" if unpicked else "")
                      + (f", {errors} failed" if errors else ""), file=out, flush=True)
    print(f"{args.arm}: done, {failed} failed")


if __name__ == "__main__":
    main()
