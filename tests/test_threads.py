"""The loose-end pass on the Mac (appy_memory/threads.py, 4.4 PR 4). Runs on the Mac's Python
3.9 too: no `X | Y` at runtime, no tests/fakes.py."""
from __future__ import annotations

import datetime
import json
import tempfile
import unittest
from pathlib import Path

from appy_memory import threads as th
from appy_memory.desk import Desk
from appy_memory.vault import VaultError

DRIFT = "Tends to drive a bit to the side; need to look into a software fix."
FELL = "Fifi fell off the table due to clumsiness; diagnostic and desk test run planned."
WIN = "Successful test drive with optical sensors."
GLARE_TASK = "Look into Dummy's hearing and glare issues"
GLARE_FIX = "Glare issues are mostly resolved after the two merged PRs."
TABLET = "Control panel interface built for an old Samsung tablet."


class FakeLLM:
    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def chat(self, messages, *, temperature, max_tokens, schema=None):
        self.calls.append(messages)
        user = messages[-1]["content"]
        for slug, answer in self.answers.items():
            if f"Project: {slug}\n" in user:
                if isinstance(answer, Exception):
                    raise answer
                return answer, 100
        return "", 10


class ThreadsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.desk = Desk(root / "desk").open()
        day = lambda d: datetime.datetime(2026, 12, d, 12, 0)  # noqa: E731
        self.desk.add("journal", WIN, project="fifi", now=day(6))
        self.desk.add("journal", DRIFT, project="fifi", now=day(6))
        self.desk.add("journal", FELL, project="fifi", now=day(8))
        self.task = self.desk.add("task", GLARE_TASK, project="dummy", now=day(4))["id"]
        self.desk.add("note", TABLET, project="dummy", now=day(4))
        self.desk.add("journal", GLARE_FIX, project="dummy", now=day(12))
        self.path = root / "threads.json"
        self.now = 1_000_000.0
        self.idle_since = 0.0
        self.llm = FakeLLM({
            "fifi": f"OPEN | {DRIFT}\nOPEN | {FELL}\nOPEN | Fifi needs new wheels.\n",
            "dummy": f"DONE? | {self.task} | {GLARE_FIX}\nOPEN | {TABLET}\n",
        })

    def threads(self, llm=None):
        return th.Threads(self.desk, llm or self.llm, self.path, idle_seconds=120,
                          last_activity=lambda: self.idle_since, clock=lambda: self.now)

    def by_line(self, t):
        return {x["line"]: x for x in t.threads()}

    def test_parse_keeps_only_real_lines(self):
        t = self.threads()
        self.assertTrue(t.run_once())
        lines = self.by_line(t)
        self.assertIn(DRIFT, lines)
        self.assertIn(FELL, lines)
        self.assertNotIn("Fifi needs new wheels.", lines)  # made up: dropped
        self.assertEqual(lines[DRIFT]["source"], "journal")
        self.assertEqual(lines[DRIFT]["project"], "fifi")
        self.assertEqual(lines[DRIFT]["date"], "2026-12-06")

    def test_parse_matches_despite_case_and_spacing(self):
        llm = FakeLLM({"fifi": "OPEN |   " + DRIFT.upper().replace(" ", "  ") + "\n"})
        t = self.threads(llm)
        t.run_once()
        self.assertIn(DRIFT, self.by_line(t))

    def test_parse_takes_bare_lines_bullets_and_dates(self):
        # live 12 Dec: Gemma sometimes drops the "OPEN |" and answers the bare lines
        llm = FakeLLM({"fifi": f"{DRIFT}\n- 2026-12-08 · {FELL}\nNONE\n"})
        t = self.threads(llm)
        t.run_once()
        lines = self.by_line(t)
        self.assertIn(DRIFT, lines)
        self.assertIn(FELL, lines)

    def test_open_tasks_are_always_threads(self):
        t = self.threads(FakeLLM({}))
        t.run_once()
        task = self.by_line(t)[GLARE_TASK]
        self.assertEqual(task["source"], f"task:{self.task}")
        self.assertEqual(task["status"], "open")

    def test_done_is_its_own_question_only_with_open_tasks(self):
        # live 12 Dec: asked together with OPEN, Gemma answered NONE for Dummy's glare task;
        # asked on its own, it found the "mostly resolved" line 2 of 2
        t = self.threads()
        t.run_once()
        prompts = [(m[0]["content"], m[-1]["content"]) for m in self.llm.calls]
        dummy = [p for p, u in prompts if "Project: dummy\n" in u]
        fifi = [p for p, u in prompts if "Project: fifi\n" in u]
        self.assertEqual(sorted(dummy), sorted([th.PROMPT, th.DONE_PROMPT]))
        self.assertEqual(fifi, [th.PROMPT])  # no open tasks: no done question

    def test_bare_lines_open_only_from_the_open_answer(self):
        lines = {th._norm(TABLET): (TABLET, "note", "2026-12-04")}
        found = th.parse_answer("dummy", "NONE", lines, {}, done=TABLET)
        self.assertEqual(found, [])
        found = th.parse_answer("dummy", TABLET, lines, {}, done="")
        self.assertEqual([x["line"] for x in found], [TABLET])

    def test_done_answer_without_prefix(self):
        llm = FakeLLM({"dummy": f"{self.task} | {GLARE_FIX}\n"})
        t = self.threads(llm)
        t.run_once()
        self.assertEqual(self.by_line(t)[GLARE_TASK]["status"], "maybe_done")

    def test_done_needs_a_real_evidence_line(self):
        t = self.threads()
        t.run_once()
        task = self.by_line(t)[GLARE_TASK]
        self.assertEqual(task["status"], "maybe_done")
        self.assertEqual(task["evidence"], GLARE_FIX)
        llm = FakeLLM({"dummy": f"DONE? | {self.task} | it got fixed somehow\n"})
        self.path.unlink()  # a fresh start: an unchanged project isn't asked again otherwise
        t = self.threads(llm)
        t.run_once()
        self.assertEqual(self.by_line(t)[GLARE_TASK]["status"], "open")

    def test_ids_stable_and_state_carries_over(self):
        t = self.threads()
        t.run_once()
        drift = self.by_line(t)[DRIFT]
        t.mark(drift["id"], "asked")
        fell = self.by_line(t)[FELL]
        t.mark(fell["id"], "dismiss")
        self.now += 4 * 3600
        t2 = self.threads()
        t2.run_once()
        again = self.by_line(t2)
        self.assertEqual(again[DRIFT]["id"], drift["id"])
        self.assertEqual(again[DRIFT]["asked_at"], self.now - 4 * 3600)
        self.assertNotIn(FELL, again)  # dismissed stays dismissed

    def test_edited_line_drops_its_thread(self):
        t = self.threads()
        t.run_once()
        self.assertIn(DRIFT, self.by_line(t))
        self.llm.answers["fifi"] = f"OPEN | {FELL}\n"  # the drift line was edited away
        self.desk.add("journal", "Drift fixed in software.", project="fifi",
                      now=datetime.datetime(2026, 12, 12, 13, 0))
        t.run_once()
        self.assertNotIn(DRIFT, self.by_line(t))

    def test_runs_on_desk_change_or_after_3h_only_when_idle(self):
        t = self.threads()
        self.assertTrue(t.run_once())
        calls = len(self.llm.calls)
        self.assertFalse(t.run_once())  # nothing changed, not 3 h yet
        self.desk.add("journal", "A new entry.", project="fifi")
        self.idle_since = self.now - 10  # he's talking to Appy
        self.assertFalse(t.run_once())
        self.idle_since = self.now - 300
        self.assertTrue(t.run_once())  # the desk changed
        self.assertFalse(t.run_once())
        self.now += 3 * 3600
        self.assertTrue(t.run_once())  # 3 h later
        self.assertGreater(len(self.llm.calls), calls)

    def test_one_project_failing_keeps_its_old_threads(self):
        t = self.threads()
        t.run_once()
        self.llm.answers["fifi"] = th.LLMError("LM Studio down")
        self.now += 4 * 3600
        t.run_once()
        lines = self.by_line(t)
        self.assertIn(DRIFT, lines)
        self.assertIn(GLARE_TASK, lines)

    def test_mark_asked_and_dismiss(self):
        t = self.threads()
        t.run_once()
        drift = self.by_line(t)[DRIFT]
        self.assertEqual(t.mark(drift["id"], "asked")["asked_at"], self.now)
        t.mark(drift["id"], "dismiss")
        self.assertNotIn(DRIFT, self.by_line(t))
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertTrue(any(x["id"] == drift["id"] and x["dismissed"] for x in saved["threads"]))

    # -- 4.4 PR 4 review --------------------------------------------------------------------

    def test_dismissed_stays_dismissed_when_a_pass_leaves_it_out(self):
        t = self.threads()
        t.run_once()
        fell = self.by_line(t)[FELL]
        t.mark(fell["id"], "dismiss")
        self.llm.answers["fifi"] = f"OPEN | {DRIFT}\n"        # one pass leaves it out
        self.now += 4 * 3600
        t.run_once()
        self.llm.answers["fifi"] = f"OPEN | {DRIFT}\nOPEN | {FELL}\n"  # and the next has it
        self.now += 4 * 3600
        t.run_once()
        self.assertNotIn(FELL, self.by_line(t))
        again = self.threads()                                 # and after a restart
        self.assertNotIn(FELL, self.by_line(again))

    def test_the_pass_stops_when_he_starts_talking(self):
        t = self.threads()
        calls = []

        class Talky:
            def chat(inner, messages, **kw):
                calls.append(1)
                self.idle_since = self.now                     # he spoke meanwhile
                return "", 10
        t.llm = Talky()
        t.run_once()
        self.assertEqual(len(calls), 1)                        # no more calls queued behind him
        self.idle_since = self.now - 300
        self.now += 1
        self.assertTrue(t.run_once())                          # it runs again once he's quiet

    def test_unchanged_projects_arent_asked_again(self):
        t = self.threads()
        t.run_once()
        calls = len(self.llm.calls)
        self.desk.add("journal", "A new Fifi entry.", project="fifi")
        self.now += 10
        t.run_once()
        asked = [m[-1]["content"] for m in self.llm.calls[calls:]]
        self.assertTrue(asked and all("Project: fifi\n" in u for u in asked))

    def test_input_is_capped_newest_kept(self):
        journal = "".join(f"## 2026-{m:02d}-01\n- entry {m} " + "x" * 3000 + "\n"
                          for m in range(1, 13))
        text = th.project_input("fifi", "", "", journal)
        self.assertLessEqual(len(text), th.INPUT_CAP + 200)
        self.assertIn("entry 12", text)
        self.assertNotIn("entry 1 ", text)

    def test_a_failing_project_still_lists_its_tasks(self):
        self.llm.answers["dummy"] = th.LLMError("too long")
        t = self.threads()
        t.run_once()
        self.assertIn(GLARE_TASK, self.by_line(t))

    def test_only_tasks_due_now_not_reminders_or_future_ones(self):
        self.desk.add("reminder", "call the supplier", project="dummy", remind="2026-12-20 10:00")
        self.desk.add("task", "Order new servos", project="dummy", due="2099-01-01")
        t = self.threads(FakeLLM({}))
        t.run_once()
        lines = self.by_line(t)
        self.assertNotIn("call the supplier", lines)
        self.assertNotIn("Order new servos", lines)
        self.assertIn(GLARE_TASK, lines)

    def test_first_seen_new_now_old_on_the_first_pass(self):
        t = self.threads()
        t.run_once()
        self.assertEqual(self.by_line(t)[GLARE_TASK]["first_seen"], 0)  # was there before
        self.desk.add("task", "Fresh task", project="dummy")
        self.now += 10
        t.run_once()
        self.assertEqual(self.by_line(t)["Fresh task"]["first_seen"], self.now)

    def test_closed_task_disappears_at_once(self):
        t = self.threads()
        t.run_once()
        self.desk.item(self.task, "done")
        self.assertNotIn(GLARE_TASK, self.by_line(t))          # before the next pass

    def test_done_claims_only_from_the_done_answer(self):
        lines = {th._norm(GLARE_FIX): (GLARE_FIX, "journal", "2026-12-12")}
        found = th.parse_answer("dummy", f"{self.task} | {GLARE_FIX}", lines,
                                {self.task: GLARE_TASK}, done="")
        self.assertEqual(found[0]["status"], "open")
        found = th.parse_answer("dummy", "", lines, {self.task: GLARE_TASK},
                                done=f"{self.task} | {GLARE_FIX}")
        self.assertEqual((found[0]["status"], found[0]["evidence_source"]),
                         ("maybe_done", "journal"))

    def test_mark_unknown_404(self):
        t = self.threads()
        t.run_once()
        with self.assertRaises(VaultError) as err:
            t.mark("nope", "asked")
        self.assertEqual(err.exception.status, 404)
        with self.assertRaises(VaultError) as err:
            t.mark(self.by_line(t)[DRIFT]["id"], "explode")
        self.assertEqual(err.exception.status, 400)

    def test_no_llm_only_tasks(self):
        t = th.Threads(self.desk, None, self.path, idle_seconds=120,
                       last_activity=lambda: 0.0, clock=lambda: self.now)
        t.run_once()
        self.assertEqual([x["line"] for x in t.threads()], [GLARE_TASK])

    def test_input_has_journal_oldest_first(self):
        text = th.project_input(
            "fifi", "", "", "# Fifi\n## 2026-12-08\n- " + FELL + "\n## 2026-12-06\n- " + DRIFT + "\n")
        self.assertLess(text.index("2026-12-06"), text.index("2026-12-08"))
        self.assertTrue(text.startswith("Project: fifi\n"))


if __name__ == "__main__":
    unittest.main()
