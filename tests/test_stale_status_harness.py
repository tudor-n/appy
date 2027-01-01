"""The stale-status comparison (dev/stale_status), on invented projects and a fake model."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

from dev.stale_status import compare, state
from tests.fakes import capture_stdout

ROOT = Path(__file__).resolve().parent.parent


def git(repo: Path, *args: str, day: str = "2026-03-01T12:00:00+02:00") -> str:
    env = {**os.environ, "GIT_AUTHOR_DATE": day, "GIT_COMMITTER_DATE": day}
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@localhost",
                           "-c", "commit.gpgsign=false", *args], cwd=repo, env=env, check=True,
                          capture_output=True, text=True).stdout.strip()


def commit(repo: Path, day: str, files: dict[str, str]) -> str:
    """`files` written and committed on `day` ("2026-03-05"), at noon."""
    if not (repo / ".git").exists():
        repo.mkdir(parents=True, exist_ok=True)
        git(repo, "init", "-q", "-b", "main")
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")
    git(repo, "add", "-A", day=f"{day}T12:00:00+02:00")
    git(repo, "commit", "-q", "-m", "x", day=f"{day}T12:00:00+02:00")
    return git(repo, "rev-parse", "HEAD")


def lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def write_lines(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


WHEELS = "Glued the wheels back on."
ARCH = "Swapped the sensor arch."
JOURNAL_1 = "# Rover\n## 2026-03-01\n- Built the frame.\n"
JOURNAL_3 = JOURNAL_1 + f"## 2026-03-03\n- {WHEELS}\n- {ARCH}\n"
JOURNAL_5 = JOURNAL_3 + "## 2026-03-05\n- The pump broke.\n"


def make_repos(tmp: Path) -> tuple[Path, Path, Path]:
    desk, memory, appy = tmp / "desk", tmp / "memory", tmp / "appy"
    rest = {".gitignore": "log/\n", "general/tasks.md": "# General\n",
            "projects/rover/tasks.md": "# Rover\n- [ ] Paint the lid · id t-0001\n",
            "projects/rover/spec.md": "# Rover\n- Wheels: TPU\n",
            "projects/rover/notes.md": "# Rover\n- 2026-03-01 · Idea: a horn.\n"}
    commit(desk, "2026-03-01", {**rest, "projects/rover/journal.md": JOURNAL_1})
    commit(desk, "2026-03-03", {"projects/rover/journal.md": JOURNAL_3})
    commit(desk, "2026-03-05", {"projects/rover/journal.md": JOURNAL_5})
    commit(memory, "2026-03-01", {"memory/core.md": "- Old fact.\n",
                                  "memory/zebra.md": "# Zebra\n> A zebra.\n- Striped.\n"})
    commit(memory, "2026-03-03", {"memory/core.md": "- Day three fact.\n",
                                  "memory/apple.md": "# Apple\n> An apple.\n- Red.\n"})
    commit(memory, "2026-03-05", {"memory/core.md": "- Day five fact.\n",
                                  "memory/zebra.md": "# Zebra\n> A zebra.\n- Gone.\n"})
    commit(appy, "2026-03-01", {"VERSION": "jv1.0.0\n", "WHATS_NEW.md": "## jv1.0.0\n- A horn.\n"})
    commit(appy, "2026-03-05", {"VERSION": "jv1.1.0\n", "WHATS_NEW.md": "## jv1.1.0\n- A lid.\n"})
    return desk, memory, appy


DAY_4 = "2026-03-04T10:00:00.123456+02:00"


class StateTests(unittest.TestCase):
    def setUp(self):
        capture_stdout(self)
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.desk, self.memory, self.appy = make_repos(self.tmp)

    def test_commit_at_takes_the_last_one_before(self):
        day_3 = git(self.desk, "rev-parse", "HEAD~1")
        self.assertEqual(state.commit_at(self.desk, DAY_4), day_3)
        self.assertEqual(state.commit_at(self.desk, "2026-03-03T12:00:00+02:00"), day_3)
        with self.assertRaises(ValueError):
            state.commit_at(self.desk, "2026-02-01T10:00:00+02:00")

    def test_commit_at_follows_the_first_parent(self):
        main = git(self.appy, "rev-parse", "HEAD")
        git(self.appy, "checkout", "-q", "-b", "side")
        commit(self.appy, "2026-03-06", {"VERSION": "jv9.0.0\n"})
        git(self.appy, "checkout", "-q", "main")
        git(self.appy, "merge", "-q", "--no-ff", "-m", "m", "side", day="2026-03-08T12:00:00+02:00")
        self.assertEqual(state.commit_at(self.appy, "2026-03-07T12:00:00+02:00"), main)

    def test_rebuild_reads_the_old_state(self):
        then = state.rebuild({"ts": DAY_4}, self.desk, self.memory, self.appy, self.tmp / "out")
        journal = json.loads(then.desk_client.read("rover", "journal"))["text"]
        self.assertIn(WHEELS, journal)
        self.assertNotIn("pump", journal)
        self.assertEqual(then.context["core"], "- Day three fact.")
        self.assertEqual((then.version, then.today.isoformat()), ("jv1.0.0", "2026-03-04"))
        self.assertIn("horn", then.releases)
        self.assertEqual(git(self.desk, "status", "--porcelain"), "")  # the clone isn't touched

    def test_rebuilt_notes_keep_their_dates_and_order(self):
        """The index goes by file times, which a checkout sets to now."""
        then = state.rebuild({"ts": DAY_4}, self.desk, self.memory, self.appy, self.tmp / "out")
        self.assertEqual(then.context["index"].splitlines(),
                         ["apple | Apple | An apple. | 2026-03-03",
                          "zebra | Zebra | A zebra. | 2026-03-01"])


def record(id: str, part: str, arm: str, run: int, reply: str | None = None, **more) -> dict:
    return {"id": id, "part": part, "arm": arm, "run": run, "picked": None,
            "reply": reply or f"Reply {run} to {id}.", "calls": [], "prompt_tokens": 100,
            "first_token_s": 1.0, **more}


class CompareTests(unittest.TestCase):
    def setUp(self):
        self.out = Path(self.enterContext(tempfile.TemporaryDirectory()))
        capture_stdout(self)
        write_lines(self.out / "rows.jsonl", [
            {"id": id, "part": part, "label": label, "truth": f"Truth of {id}.", "prompt": "Hm?",
             "history": [{"role": "user", "text": "Hi."}]}
            for id, part, label in (("r1", "replies", "wrong"), ("r2", "replies", "wrong"),
                                    ("k1", "ok", "ok"), ("o1", "openers", "wrong"))])

    def runs(self, arm: str, records: list[dict], name: str = "", **head) -> None:
        head = {"arm": arm, "commit": "c" * 40, "features": [], "prompt": "p", "model": "fake", **head}
        write_lines(self.out / f"{name or arm}.jsonl", [{"header": head}, *records])

    def grade(self, right) -> None:
        """Grades every reply by `right(record)`, as the grader would by its key."""
        compare.main(["grade", "--out-dir", str(self.out)])
        keys = json.loads((self.out / "key.json").read_text())
        write_lines(self.out / "grades.jsonl",
                    [{"key": g["key"], "ok": right(keys[g["key"]]), "why": "because"}
                     for g in lines(self.out / "to_grade.jsonl")])

    def section(self, title: str) -> str:
        compare.main(["report", "--out-dir", str(self.out)])
        text = (self.out / "report.md").read_text(encoding="utf-8")
        self.assertIn(f"\n## {title}\n", text)
        return text.split(f"\n## {title}\n")[1].split("\n## ")[0]

    def test_grading_file_hides_the_arm(self):
        self.runs("base", [record("r1", "replies", "base", n) for n in range(1, 6)])
        self.runs("fix1+3", [record("r1", "replies", "fix1+3", n) for n in range(1, 6)])
        compare.main(["grade", "--out-dir", str(self.out)])
        raw = (self.out / "to_grade.jsonl").read_text()
        self.assertNotIn("base", raw)
        self.assertNotIn("fix1", raw)
        graded = lines(self.out / "to_grade.jsonl")
        self.assertEqual(set(graded[0]), {"key", "truth", "history", "reply", "calls"})
        self.assertEqual(graded[0]["history"][-1], {"role": "user", "text": "Hm?"})
        keys = json.loads((self.out / "key.json").read_text())
        self.assertEqual({g["key"] for g in graded}, set(keys))
        self.assertEqual(sorted((k["arm"], k["run"]) for k in keys.values()),
                         [(a, n) for a in ("base", "fix1+3") for n in range(1, 6)])
        self.assertNotEqual([keys[g["key"]]["arm"] for g in graded],
                            ["base"] * 5 + ["fix1+3"] * 5)

    def test_unpicked_and_failed_ones_are_not_graded(self):
        self.runs("base", [record("o1", "openers", "base", 1, picked=False),
                           record("r1", "replies", "base", 1, error="down"),
                           record("r2", "replies", "base", 1, error="down"),
                           record("r2", "replies", "base", 1)])  # a later run of the script got it
        compare.main(["grade", "--out-dir", str(self.out)])
        self.assertEqual([k["id"] for k in json.loads((self.out / "key.json").read_text()).values()],
                         ["r2"])
        compare.main(["report", "--out-dir", str(self.out)])
        self.assertIn("1 failed request", (self.out / "report.md").read_text())

    def test_a_row_short_of_graded_runs_is_incomplete_and_decides_nothing(self):
        five = range(1, 6)
        self.runs("base", [record(id, part, "base", n) for n in five
                           for id, part in (("r1", "replies"), ("k1", "ok"))]
                  + [record("r2", "replies", "base", 1)])
        self.runs("all", [record("k1", "ok", "all", n, error="down") for n in five]
                  + [record("r1", "replies", "all", n, **({"error": "down"} if n > 1 else {})) for n in five]
                  + [record("r2", "replies", "all", n) for n in five])
        self.grade(lambda k: k["arm"] == "all" or k["id"] != "r1")
        for title in ("Fixed", "Lost", "Not repeated by today's code"):
            for id in ("r1", "r2"):
                self.assertNotIn(id, self.section(title), title)
        short = self.section("Incomplete")
        self.assertIn("- base: 2: r2 (1/5), o1 (0/5)", short)
        self.assertIn("- all: 3: r1 (1/5), k1 (0/5), o1 (0/5)", short)
        met = self.section("Targets")
        self.assertIn("- not measured: correct rows lost", met)
        self.assertIn("- not measured: replies right", met)
        self.assertNotIn("- met", met)

    def test_an_ungraded_run_makes_its_row_incomplete(self):
        self.runs("base", [record("r1", "replies", "base", n) for n in range(1, 6)])
        self.grade(lambda k: True)
        write_lines(self.out / "grades.jsonl", lines(self.out / "grades.jsonl")[1:])
        self.assertIn("r1 (4/5)", self.section("Incomplete"))
        self.assertNotIn("r1", self.section("Not repeated by today's code"))

    def test_new_questions_are_compared_over_those_complete_in_both_arms(self):
        write_lines(self.out / "rows.jsonl", [
            {"id": id, "part": "new", "group": "open", "label": None, "truth": "T.", "prompt": "Hm?",
             "history": []} for id in ("n1", "n2")])
        self.runs("base", [record(id, "new", "base", n) for id in ("n1", "n2") for n in range(1, 6)])
        self.runs("all", [record("n1", "new", "all", n) for n in range(1, 6)])
        self.grade(lambda k: k["id"] == "n1")  # n2, wrong on base, would make `all` look better
        met = self.section("Targets")
        self.assertIn("- not measured: new questions, open: 100% -> 100% (no worse; 1 of 2 complete)", met)
        self.assertIn("| new | 1/1 (100%) | 1/1 (100%) |", self.section("By part"))

    def test_the_speed_target_needs_every_cost_run_timed(self):
        write_lines(self.out / "rows.jsonl", [{"id": "r1", "part": "replies", "label": "wrong", "truth": "T.",
                                               "prompt": "Hm?", "history": []}])
        for last_time, verdict in ((1.0, "met"), (None, "not measured")):
            for arm in ("base", "all"):
                self.runs(arm, [r for n in range(1, 6) for r in (
                    record("r1", "replies", arm, n), record("cost/cold", "cost", arm, n),
                    record("cost/warm", "cost", arm, n,
                           first_token_s=last_time if (arm, n) == ("base", 5) else 1.0))])
            self.grade(lambda k: True)
            self.assertIn(f"- {verdict}: first token", self.section("Targets"))

    def test_every_reply_of_a_row_that_changed_is_shown(self):
        for arm in ("base", "all"):
            self.runs(arm, [record(id, "replies", arm, n, f"{arm} says {id} {n}.")
                            for id in ("r1", "r2") for n in range(1, 6)])
        self.grade(lambda k: k["id"] == "r2" or k["run"] <= (1 if k["arm"] == "base" else 3))
        shown = self.section("Rows with more or fewer right runs")  # still wrong, but 1 -> 3
        for arm in ("base", "all"):
            for n in range(1, 6):
                self.assertIn(f"{arm} says r1 {n}.", shown)
        self.assertNotIn("r2", shown)

    def test_a_correct_row_wrong_on_base_too_is_not_lost(self):
        for arm in ("base", "all"):
            self.runs(arm, [record("k1", "ok", arm, n) for n in range(1, 6)])
        self.grade(lambda k: False)
        self.assertNotIn("k1", self.section("Lost"))
        self.assertIn("k1", self.section("Correct rows wrong on base too"))
        self.assertIn("- met: correct rows lost: 0", self.section("Targets"))

    def test_a_grade_is_for_the_truth_it_was_given(self):
        self.runs("base", [record("r1", "replies", "base", n) for n in range(1, 6)])
        self.grade(lambda k: True)
        rows = lines(self.out / "rows.jsonl")
        write_lines(self.out / "rows.jsonl", [{**r, "truth": "Another truth."} for r in rows])
        self.assertIn("r1 (0/5)", self.section("Incomplete"))

    def test_only_results_are_read_and_an_arm_once(self):
        self.runs("base", [record("r1", "replies", "base", 1)])
        write_lines(self.out / "stray.jsonl", [record("r2", "replies", "base", 1)])
        (self.out / "notes.jsonl").write_text("not json\n", encoding="utf-8")
        compare.main(["grade", "--out-dir", str(self.out)])
        self.assertEqual([k["id"] for k in json.loads((self.out / "key.json").read_text()).values()], ["r1"])
        self.runs("base", [], name="base-old")
        with self.assertRaisesRegex(SystemExit, "two files hold the results of base"):
            compare.main(["grade", "--out-dir", str(self.out)])

    def test_arms_run_on_different_data_or_models_are_not_compared(self):
        self.runs("base", [])
        self.runs("all", [], model="other")
        with self.assertRaisesRegex(SystemExit, "different model"):
            compare.main(["report", "--out-dir", str(self.out)])

    def test_report_sets_apart_what_never_failed(self):
        for arm in ("base", "all"):
            self.runs(arm, [record(id, "replies", arm, n) for id in ("r1", "r2") for n in range(1, 6)])
        self.grade(lambda k: k["id"] == "r1" or k["arm"] == "all")
        self.assertIn("r1", self.section("Not repeated by today's code"))
        fixed = self.section("Fixed")
        self.assertNotIn("r1", fixed)
        self.assertIn("r2", fixed)

    def test_report_lists_lost_rows(self):
        for arm in ("base", "all"):
            self.runs(arm, [record("k1", "ok", arm, n) for n in range(1, 6)])
        self.grade(lambda k: k["arm"] == "base" or k["run"] > 2)
        self.assertIn("k1", self.section("Lost"))

    def test_a_topic_no_longer_picked_is_right_for_a_mistake_and_lost_for_an_ok_row(self):
        for arm, picked in (("base", True), ("all", False)):
            self.runs(arm, [record(id, part, arm, n, picked=picked) for n in range(1, 6)
                            for id, part in (("o1", "openers"), ("k1", "ok"))])
        self.grade(lambda k: k["id"] == "k1")
        self.assertIn("o1", self.section("Fixed"))
        self.assertIn("k1", self.section("Lost"))


class FakeModel:
    """An OpenAI-compatible server on this machine. `answer(request)` gives {"content", "calls"},
    or None for a 500. For a stream it may give {"deltas"}: each is sent as it is, a number waits."""

    def __init__(self, answer):
        self.requests, self.answer = [], answer
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append(request)
                said = fake.answer(request)
                if said is None:
                    return self.send_error(500)
                usage = {"prompt_tokens": 1234, "completion_tokens": 1, "total_tokens": 1235}
                message = {"role": "assistant", "content": said.get("content")}
                if said.get("calls"):
                    message["tool_calls"] = [
                        {"index": i, "id": f"c{i}", "type": "function",
                         "function": {"name": name, "arguments": json.dumps(args)}}
                        for i, (name, args) in enumerate(said["calls"])]
                base = {"id": "x", "created": 0, "model": "fake"}
                if request.get("stream"):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    for delta in said.get("deltas", [message]):
                        if isinstance(delta, float):
                            time.sleep(delta)
                            continue
                        self.send({**base, "object": "chat.completion.chunk", "choices": [
                            {"index": 0, "delta": delta, "finish_reason": None}]})
                    self.send({**base, "object": "chat.completion.chunk", "choices": [], "usage": usage})
                    self.wfile.write(b"data: [DONE]\n\n")
                    return
                body = json.dumps({**base, "object": "chat.completion", "usage": usage, "choices": [
                    {"index": 0, "message": message, "finish_reason": "stop"}]})
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body.encode())

            def send(self, chunk):
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                self.wfile.flush()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


# what the model asks for, one a round, when told to "dig deep"
READS = [("memory_read", {"slug": "zebra"}), ("desk", {"action": "agenda"}),
         ("desk", {"action": "search", "query": "frame"}), ("desk", {"action": "read", "project": "rover"})]


def last(request: dict) -> str:
    return str(request["messages"][-1]["content"])


def answer(request: dict) -> dict | None:
    if "stream" not in request:  # the idle pass over the desk
        return {"content": "OPEN | Idea: a horn."}
    asked = [m for m in request["messages"] if m["role"] == "user"][-1]["content"]
    made = [m for m in request["messages"] if m["role"] == "tool"]
    if "dig deep" in asked:
        return {"content": "Hm.", "calls": [READS[len(made)]]}
    if "too pushy" in asked and not made:
        return {"calls": [("get_weather", {"day": 1})]}
    if "boom" in last(request):
        return None
    if "pump" in last(request) and request["messages"][-1]["role"] == "user":
        return {"calls": [("desk", {"action": "read", "project": "rover", "part": "journal"})]}
    if "jazz" in last(request):
        return {"calls": [("play_music", {"kind": "vibe", "query": "jazz"})]}
    return {"content": "[happy] All good."}


def opener(id: str, kind_words: str, thing: str, ts: str = DAY_4, **more) -> dict:
    trigger = {"holding up": "follow_up", "could close it": "loose_end"}[kind_words]
    return {"id": id, "ts": ts, "label": "resolved_as_open", "trigger": trigger, "history": [], "project": "rover",
            "truth": "It's done.", "source_note": thing,
            "prompt": "[presence] It's been quiet for a while; he's at the workbench, and it's morning. "
                      f"Start: ask how it's {kind_words}. The thing: {thing} At most one question.", **more}


def reply(id: str, prompt: str, **more) -> dict:
    return {"id": id, "ts": DAY_4, "label": "built_as_planned", "trigger": "reply", "history": [], "project": "rover",
            "source_note": None, "truth": "It's built.", "prompt": prompt, **more}


# What the later versions add, in the shape they agreed on, put on top of a copy of this checkout
LATER = {
    "self_block.py": "def self_block(**on):\n    return '[You, right now] ' + ' '.join("
                     "sorted(k for k, v in on.items() if v))\n",
    "desk_view.py": "\nDeskView.news = lambda self, today: {'rover': [f'{today}: news']}\n",
    "desk_client.py": "\n_old_block = projects_block\ndef projects_block(projects, news=None):\n"
                      "    return _old_block(projects) + '\\nlatest: ' + str(news)\n",
    "appy_memory/threads.py": "\nThreads.settled = lambda self: []\n"
                              "Threads.set_releases = lambda self, version, text: "
                              "print(end='') or setattr(self, 'told', (version, text))\n",
    "presence/topics.py": "\n_old_follow, _old_idea, _old_loose = follow_up_topics, idea_topics, loose_end_topics\n"
                          "def settled_keys(client):\n"
                          "    client.threads()\n"
                          "    return frozenset({'journal:rover:glued the wheels back on.'})\n"
                          "def follow_up_topics(desk, today, settled=frozenset()):\n"
                          "    return [t for t in _old_follow(desk, today) if t.key not in settled]\n"
                          "def idea_topics(desk, today, settled=frozenset()):\n"
                          "    return _old_idea(desk, today)\n"
                          "def loose_end_topics(client, today, settled=frozenset()):\n"
                          "    return _old_loose(client, today)\n",
    "greeting_seeds.py": "\n_old_journal = journal_seeds\n"
                         "def journal_seeds(desk, today, settled=frozenset()):\n"
                         "    return _old_journal(desk, today)\n"
                         "\n_old_fresh = GreetingSeeds.is_fresh\n"
                         "def _rest(self, key):\n"
                         "    self.__dict__.setdefault('rested', set()).add(key)\n"
                         "GreetingSeeds.rest = _rest\n"
                         "GreetingSeeds.is_fresh = lambda self, key: (key not in "
                         "self.__dict__.get('rested', ()) and _old_fresh(self, key))\n",
}


def copy_checkout(dest: Path, added: dict[str, str] | None = None) -> Path:
    """This checkout's files as they are now, `added` put at their ends, committed."""
    names = subprocess.run(["git", "ls-files", "*.py", "VERSION", "WHATS_NEW.md"], cwd=ROOT, check=True,
                           capture_output=True, text=True).stdout.split()
    for name in names:
        if (ROOT / name).exists() and not name.startswith(("tests/", "dev/")):
            (dest / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / name, dest / name)
    for name, text in (added or {}).items():
        with open(dest / name, "a", encoding="utf-8") as f:
            f.write(text)
    commit(dest, "2026-03-01", {".gitignore": "__pycache__/\n"})
    return dest


class RunTests(unittest.TestCase):
    """run.py as it's really started, in its own process, against the fake model."""

    @classmethod
    def setUpClass(cls):
        cls.now = copy_checkout(Path(cls.enterClassContext(tempfile.TemporaryDirectory())) / "now")

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.desk, self.memory, _ = make_repos(self.tmp)
        self.data, self.logs, self.out = (self.tmp / n for n in ("data", "logs", "results"))
        self.data.mkdir()
        self.logs.mkdir()
        (self.tmp / "prompt.txt").write_text("You are a test.", encoding="utf-8")
        self.model = FakeModel(answer)
        self.addCleanup(self.model.close)

    def run_it(self, rows: list[dict], *more: str, checkout: Path | None = None, arm: str = "base",
               refused: str = "", **env) -> list[dict]:
        """The results. With `refused`: it must stop, saying so."""
        write_lines(self.data / "dataset.jsonl", rows)
        env = {"PATH": os.environ["PATH"], "HOME": str(self.tmp / "home"), "BASE_URL": self.model.url,
               "API_KEY": "x", "MODEL": "fake", "TEMPERATURE": "0.1", "REASONING_EFFORT": "none", **env}
        done = subprocess.run(
            [sys.executable, str(ROOT / "dev/stale_status/run.py"), "--checkout", str(checkout or self.now),
             "--data", str(self.data), "--desk", str(self.desk), "--memory", str(self.memory),
             "--prompt", str(self.tmp / "prompt.txt"), "--logs", str(self.logs),
             "--cache", str(self.tmp / "cache"), "--arm", arm, "--out", str(self.out / f"{arm}.jsonl"),
             *more], env=env, capture_output=True, text=True, timeout=120)
        if refused:
            self.assertNotEqual(done.returncode, 0)
            self.assertIn(refused, done.stderr)
            return []
        self.assertEqual(done.returncode, 0, done.stderr[-3000:])
        self.printed = done.stdout + done.stderr
        first, *got = lines(self.out / f"{arm}.jsonl")
        self.header = first["header"]
        return got

    def passes(self) -> int:
        """How many requests the idle passes made."""
        return sum(not r.get("stream") for r in self.model.requests)

    def log(self, name: str, *events: tuple) -> None:
        """(time, type, text or tool, source) per event."""
        write_lines(self.logs / f"{name}.jsonl", [
            {"seq": i, "ts": f"2026-03-{at}+02:00", "type": kind,
             **({"name": text, "call_id": f"c{i}", "args": "{}"} if kind == "tool_call"
                else {"name": text, "call_id": f"c{i - 1}", "result": "{}"} if kind == "tool_result"
                else {"text": text}), **({"source": source} if source else {})}
            for i, (at, kind, text, source) in enumerate(events, 1)])

    def test_replies_go_out_as_a_live_turn_and_no_tool_runs(self):
        got = self.run_it([reply("a#1", "how's the rover?"), reply("b#1", "play some jazz"),
                           reply("c#1", "what about the pump")], "--part", "replies", "--runs", "2")
        self.assertEqual([(r["id"], r["run"]) for r in got],
                         [(i, n) for i in ("a#1", "b#1", "c#1") for n in (1, 2)])
        self.assertEqual(set(got[0]), {"id", "part", "arm", "run", "picked", "reply", "calls",
                                       "prompt_tokens", "first_token_s"})
        self.assertEqual((got[0]["reply"], got[0]["prompt_tokens"]), ("All good.", 1234))
        self.assertGreater(got[0]["first_token_s"], 0)
        first = self.model.requests[0]
        self.assertNotIn("tool_choice", first)
        self.assertEqual(first["temperature"], 0.1)
        self.assertIn("desk", [t["function"]["name"] for t in first["tools"]])
        self.assertIn("- Day three fact.", first["messages"][0]["content"])
        self.assertIn("rover | Rover", first["messages"][0]["content"])
        self.assertTrue(last(first).startswith("[10:00 AM · Wed 4 Mar 2026 · BANTER] "))
        self.assertIn("- Wheels: TPU", last(first))  # the spec, attached as live
        self.assertEqual([c["name"] for c in got[2]["calls"]], ["play_music"])
        # a desk read is answered from the desk as it was, and only then does he speak
        self.assertEqual([c["name"] for c in got[4]["calls"]], ["desk"])
        self.assertEqual(got[4]["reply"], "All good.")
        read = next(m for r in self.model.requests for m in r["messages"] if m["role"] == "tool")
        self.assertIn(WHEELS, read["content"])
        self.assertNotIn("pump broke", read["content"])
        for private in ("All good", "jazz", "rover?"):
            self.assertNotIn(private, self.printed)

    def test_three_reads_are_answered_and_the_next_call_ends_the_turn(self):
        got = self.run_it([reply("a#1", "dig deep")], "--part", "replies", "--runs", "1")
        self.assertEqual([(c["name"], json.loads(c["args"])) for c in got[0]["calls"]], READS)
        self.assertEqual(len(self.model.requests), 4)  # no answer to the fourth
        results = [m["content"] for m in self.model.requests[-1]["messages"] if m["role"] == "tool"]
        for result, there in zip(results, ("Striped", "Paint the lid", "Built the frame"), strict=True):
            self.assertIn(there, result)
        self.assertEqual(got[0]["reply"], "Hm.")  # said once: the agent drops repeats

    def test_a_self_started_turn_offers_the_tools_and_refuses_the_call(self):
        """As main.py's: no tool_choice, and a call gets NOT_ASKED_RESULT, then he speaks."""
        from agent import NOT_ASKED_RESULT
        thing = f"from his Rover journal, yesterday: {WHEELS}"
        row = {**opener("a#1", "holding up", thing), "trigger": "greeting",
               "prompt": "[presence] He's back; don't be too pushy.\n\n[For your greeting, a real "
                         f"thing you could mention, or not: {thing}]"}
        got = self.run_it([row], "--part", "openers", "--runs", "1")
        # streamed: the turn's own, not the idle pass's for the settled lines
        first, second = [r for r in self.model.requests if r.get("stream")]
        self.assertNotIn("tool_choice", first)
        self.assertIn("get_weather", [t["function"]["name"] for t in first["tools"]])
        self.assertEqual(last(second), NOT_ASKED_RESULT)
        self.assertEqual([c["name"] for c in got[0]["calls"]], ["get_weather"])
        self.assertEqual(got[0]["reply"], "All good.")

    def test_the_history_comes_from_the_log_with_its_calls(self):
        self.log("s", ("04T09:58:00", "user", "leds on", "text"),
                 ("04T09:58:01", "tool_call", "led_strip_set", None),
                 ("04T09:58:02", "tool_result", "led_strip_set", None),
                 ("04T09:58:03", "assistant", "They're on.", None),
                 ("04T10:00:00", "user", "nice", "text"), ("04T10:00:01", "assistant", "Yes.", None))
        self.run_it([reply("s#6", "nice", history=[{"role": "user", "text": "leds on"},
                                                   {"role": "assistant", "text": "They're on."}])],
                    "--part", "replies", "--runs", "1")
        messages = self.model.requests[0]["messages"][1:]
        self.assertEqual([m["role"] for m in messages], ["user", "assistant", "tool", "assistant", "user"])
        self.assertTrue(messages[0]["content"].startswith("[09:58 AM · Wed 4 Mar 2026"))

    def test_an_opener_is_generated_only_if_its_topic_can_be_picked(self):
        wheels = f"from his Rover journal, yesterday: {WHEELS}"
        pump = "from his Rover journal, yesterday: Swapped the pump."
        got = self.run_it([opener("a#1", "holding up", wheels), opener("b#1", "holding up", pump),
                           opener("c#1", "could close it", "from his Rover note, 3 days ago: 'Idea: a horn.'.")],
                          "--part", "openers", "--runs", "1")
        self.assertEqual([(r["id"], r["picked"], r["reply"]) for r in got],
                         [("a#1", True, "All good."), ("b#1", False, None), ("c#1", True, "All good.")])
        said = [r for r in self.model.requests if r.get("stream")]
        self.assertTrue(all("tool_choice" not in r and r["tools"] for r in said))
        self.assertIn(WHEELS.rstrip("."), last(said[0]))
        self.assertIn("at the workbench", last(said[0]))

    def test_each_run_number_has_its_own_pass_over_the_rows_project(self):
        commit(self.desk, "2026-03-02", {"projects/boat/tasks.md": "# Boat\n",
                                         "projects/boat/notes.md": "# Boat\n- 2026-03-01 · Idea: a sail.\n"})
        horn, seen = "from his Rover note, 3 days ago: 'Idea: a horn.'.", []

        def moody(request):
            """The second pass finds nothing open."""
            if "stream" in request:
                return answer(request)
            seen.append(last(request))
            return {"content": "OPEN | Idea: a horn." if len(seen) <= 3 else "NONE"}
        self.model.answer = moody
        row = opener("a#1", "could close it", horn, ts="2026-03-05T14:00:00+02:00")
        got = self.run_it([row], "--part", "openers", "--runs", "2")
        self.assertEqual([(r["run"], r["picked"], r["reply"]) for r in got],
                         [(1, True, "All good."), (2, False, None)])
        self.assertEqual(len(seen), 6)  # open lines, done tasks and settled lines, a run
        self.assertTrue(all("Project: rover" in s for s in seen))
        # another arm with the same pass gets the same draws, whatever else differs
        other = copy_checkout(self.tmp / "other", {"desk_view.py": "\n# changed\n"})
        got = self.run_it([row], "--part", "openers", "--runs", "2", checkout=other, arm="fix1")
        self.assertEqual([r["picked"] for r in got], [True, False])
        self.assertEqual(len(seen), 6)
        # and one whose pass was changed makes its own
        third = copy_checkout(self.tmp / "third", {"appy_memory/desk_files.py": "\n# changed\n"})
        self.run_it([row], "--part", "openers", "--runs", "1", checkout=third, arm="all")
        self.assertEqual(len(seen), 9)

    def test_a_topic_said_lately_rests_for_its_cooldown(self):
        wheels = opener("x", "holding up", f"from his Rover journal, today: {WHEELS}")
        self.log("s", ("03T15:00:00", "user", wheels["prompt"], "presence"),
                 ("03T15:00:02", "assistant", "How are the wheels?", None))
        rows = [opener("a#1", "holding up", wheels["source_note"]),
                opener("b#1", "holding up", wheels["source_note"], ts="2026-03-07T10:00:00+02:00"),
                opener("s#2", "holding up", wheels["source_note"], ts="2026-03-03T15:00:02+02:00")]
        got = self.run_it(rows, "--part", "openers", "--runs", "1")
        self.assertEqual({r["id"]: r["picked"] for r in got}, {"a#1": False, "b#1": True, "s#2": True})

    def test_a_failed_request_is_tried_three_times_and_kept_and_a_rerun_goes_on(self):
        rows = [reply("a#1", "boom"), reply("b#1", "hi")]
        got = self.run_it(rows, "--part", "replies", "--runs", "1")
        self.assertEqual([("error" in r) for r in got], [True, False])
        self.assertEqual(sum("boom" in last(r) for r in self.model.requests), 3)
        self.model.answer = lambda request: {"content": "Fine now."}
        got = self.run_it(rows, "--part", "replies", "--runs", "2")
        self.assertEqual([(r["id"], r["run"], "error" in r) for r in got[2:]],
                         [("a#1", 1, False), ("a#1", 2, False), ("b#1", 2, False)])

    def test_a_rerun_with_anything_else_changed_is_refused(self):
        rows, part = [reply("a#1", "hi")], ("--part", "replies", "--runs", "1")
        self.run_it(rows, *part)
        self.assertEqual(self.header["commit"], git(self.now, "rev-parse", "HEAD"))
        self.assertEqual((self.header["arm"], self.header["model"], self.header["temperature"],
                          self.header["features"]), ("base", "fake", 0.1,
                         ["self_block", "news", "settled_keys", "set_releases", "rest"]))
        self.run_it(rows, *part, MODEL="other", refused="another model")
        self.run_it(rows, *part, TEMPERATURE="0.9", refused="another temperature")
        self.run_it([reply("a#1", "hello")], *part, refused="another dataset")
        self.run_it(rows, *part, checkout=copy_checkout(self.tmp / "other", {"dj.py": "\n# changed\n"}),
                    refused="another commit")
        (self.tmp / "prompt.txt").write_text("You are another.", encoding="utf-8")
        self.run_it(rows, *part, refused="another prompt")
        write_lines(self.out / "old.jsonl", [record("a#1", "replies", "old", 1)])  # from before the header
        self.run_it(rows, *part, arm="old", refused="made with another")

    def test_a_checkout_with_changes_is_refused(self):
        rows, part = [reply("a#1", "hi")], ("--part", "replies", "--runs", "1")
        there = copy_checkout(self.tmp / "there")
        (there / ".env").write_text("A=1\n")
        (there / "prompt.txt").symlink_to(self.tmp / "prompt.txt")
        self.run_it(rows, *part, checkout=there)
        (there / "extra.py").write_text("X = 1\n")
        self.run_it(rows, *part, checkout=there, arm="b", refused="1 uncommitted change")
        (there / "extra.py").unlink()
        with open(there / "desk_view.py", "a") as f:
            f.write("\n")
        self.run_it(rows, *part, checkout=there, arm="b", refused="1 uncommitted change")
        self.assertFalse((self.out / "b.jsonl").exists())

    def test_a_broken_later_feature_stops_the_run(self):
        rows, part = [reply("a#1", "hi")], ("--part", "replies", "--runs", "1")
        broken = copy_checkout(self.tmp / "broken", {"self_block.py": "import not_there_at_all\n"})
        self.run_it(rows, *part, checkout=broken, refused="not_there_at_all")
        half = copy_checkout(self.tmp / "half", {
            "presence/topics.py": "\ndef idea_topics(desk, today):\n    return []\n"})
        self.run_it(rows, *part, checkout=half, refused="takes no settled lines")

    def test_a_turn_starts_from_the_desk_as_it_was_when_it_began(self):
        self.log("s", ("05T11:59:50", "user", "how's the rover journal?", "text"),
                 ("05T12:00:20", "assistant", "Fine.", None))  # the pump broke at 12:00:00
        self.model.answer = lambda request: (
            {"content": "Ok."} if request["messages"][-1]["role"] == "tool"
            else {"calls": [("desk", {"action": "read", "project": "rover", "part": "journal"})]})
        self.run_it([reply("s#2", "how's the rover journal?", ts="2026-03-05T12:00:20+02:00")],
                    "--part", "replies", "--runs", "1")
        read = last(self.model.requests[-1])
        self.assertIn(WHEELS, read)
        self.assertNotIn("pump broke", read)
        self.assertIn("[11:59 AM", self.model.requests[0]["messages"][-1]["content"])

    def test_nothing_of_one_run_is_left_in_the_next(self):
        """tools.py keeps the turn before, for "and now?"; it was another row's."""
        spy = copy_checkout(self.tmp / "spy", {"tools.py": (
            "\n_old_new_turn, _views = new_turn, []\n"
            "def new_turn(text='', now=None):\n"
            "    import os, pathlib\n"
            "    _views.append(_desk)\n"  # kept, so no two share an id
            "    with open(pathlib.Path(os.environ['HOME']).parent / 'turns', 'a') as f:\n"
            "        f.write(repr((_turn['text'], _turn['before'], _turn['tools'], id(_desk))) + '\\n')\n"
            "    _old_new_turn(text, now)\n")})
        self.run_it([reply("a#1", "dig deep"), reply("b#1", "hi")], "--part", "replies", "--runs", "2",
                    checkout=spy)
        turns = [eval(line) for line in (self.tmp / "turns").read_text().splitlines()]
        self.assertEqual([t[:3] for t in turns], [("", "", [])] * 4)
        self.assertEqual(len({t[3] for t in turns}), 4)  # each its own DeskView

    def test_new_questions_and_cost_run_on_the_rebuilt_state(self):
        """The committed questions, at a date the test repos have."""
        got = self.run_it([], "--part", "new", "--part", "cost", "--runs", "1")
        self.assertEqual(sum(r["part"] == "new" for r in got), 24)
        self.assertEqual([r["id"] for r in got if r["part"] == "cost"], ["cost/cold", "cost/warm"])
        self.assertTrue(all("error" not in r for r in got))
        rows = {r["id"]: r for r in lines(self.out / "rows.jsonl")}
        self.assertEqual(sum(r["part"] == "new" for r in rows.values()), 24)

    def test_a_cost_run_always_has_a_time_or_an_error(self):
        part, empty = ("--part", "cost", "--runs", "1"), {"role": "assistant", "content": ""}
        # an empty first delta isn't the first token, when one comes
        self.model.answer = lambda request: {"deltas": [empty, 0.3, {"content": "Hi"}]}
        got = self.run_it([], *part, arm="late")
        self.assertTrue(all(r["first_token_s"] >= 0.3 and "error" not in r for r in got), got)
        self.assertGreater(self.model.requests[0]["max_tokens"], 1)
        # if none does, the first delta of any kind
        self.model.answer = lambda request: {"deltas": [empty, 0.3]}
        got = self.run_it([], *part, arm="empty")
        self.assertTrue(all(0 < r["first_token_s"] < 0.3 and "error" not in r for r in got), got)
        self.model.answer = lambda request: {"deltas": []}
        got = self.run_it([], *part, arm="none")
        self.assertEqual([(r["id"], r["first_token_s"], "error" in r) for r in got],
                         [("cost/cold", None, True), ("cost/warm", None, True)])

    def test_a_cost_run_without_a_time_is_run_again(self):
        """As the first results had: no error, and no time."""
        part = ("--part", "cost", "--runs", "1")
        self.run_it([], *part)
        path = self.out / "base.jsonl"
        head, cold, warm = lines(path)
        write_lines(path, [head, {**cold, "first_token_s": None}, warm])
        got = self.run_it([], *part)
        self.assertEqual([r["id"] for r in got], ["cost/cold", "cost/warm", "cost/cold"])
        self.assertGreater(got[-1]["first_token_s"], 0)

    def test_an_idea_said_marks_all_its_keys_and_no_other_topic(self):
        from dev.stale_status.run import replay
        from presence.topics import Topic
        topics = [Topic("idea:rover:a horn.", "idea", "from his Rover notes: A horn.", aliases=("note:rover:a horn.",)),
                  Topic("thread:l1", "loose_end", "from his Rover note: 'A horn.'", aliases=("note:rover:a horn.",))]
        now = datetime(2026, 3, 4, tzinfo=timezone.utc)
        for kind, keys in (("idea", ["idea:rover:a horn.", "note:rover:a horn."]),
                           ("loose_end", ["thread:l1", "note:rover:a horn."])):
            used, rested = [], []
            seeds = SimpleNamespace(use=used.append, rest=rested.append)
            said = [{"id": "s#1", "at": 1.0, "kind": kind, "thing": "from his Rover notes: A horn.", "answered": 2.0}]
            replay(seeds, {}, topics, said, {"id": "a#1"}, SimpleNamespace(at=now, today=now.date()))
            self.assertEqual((used, rested), (keys, keys))

    def test_a_later_checkout_uses_what_it_has(self):
        later = copy_checkout(self.tmp / "later", LATER)
        horn = opener("x", "holding up", f"from his Rover journal, today: {ARCH}")
        self.log("s", ("03T15:00:00", "user", horn["prompt"], "presence"),
                 ("03T15:00:02", "assistant", "How's the arch?", None),
                 ("03T15:01:00", "user", "solid", "text"), ("03T15:01:02", "assistant", "Good.", None))
        late = "2026-03-07T10:00:00+02:00"  # past the 3 days, so only a rest keeps it away
        rows = [opener("a#1", "holding up", f"from his Rover journal, yesterday: {WHEELS}"),
                opener("b#1", "holding up", horn["source_note"], ts=late), reply("c#1", "hi")]
        got = self.run_it(rows, "--part", "openers", "--part", "replies", "--runs", "1",
                          checkout=later, arm="all")
        self.assertEqual({r["id"]: r["picked"] for r in got}, {"a#1": False, "b#1": False, "c#1": None})
        self.assertEqual(self.header["features"], ["self_block", "news", "settled_keys", "set_releases", "rest"])
        self.assertGreater(self.passes(), 0)  # settled lines come from the pass, for any kind
        system = self.model.requests[-1]["messages"][0]["content"]
        self.assertIn("[You, right now]", system)
        self.assertIn("latest: {'rover': ['2026-03-04: news']}", system)
        self.assertNotIn("handwriting", system)  # not there yet on that day
        before = self.run_it(rows, "--part", "openers", "--runs", "1")
        self.assertEqual({r["id"]: r["picked"] for r in before}, {"a#1": True, "b#1": False})  # rests here too
        # the same, but he asked for music: no answer, so only the 3 days
        self.log("s", ("03T15:00:00", "user", horn["prompt"], "presence"),
                 ("03T15:00:02", "assistant", "How's the arch?", None),
                 ("03T15:01:00", "user", "play some jazz", "text"), ("03T15:01:01", "tool_call", "play_music", None),
                 ("03T15:01:02", "assistant", "Jazz it is.", None))
        asked = self.run_it(rows, "--part", "openers", "--runs", "1", arm="command")
        self.assertEqual({r["id"]: r["picked"] for r in asked}, {"a#1": True, "b#1": True})


if __name__ == "__main__":
    unittest.main()
