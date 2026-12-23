"""The loose-end pass on the Mac (appy_memory/threads.py, 4.4 PR 4). Runs on the Mac's Python
3.9 too: no `X | Y` at runtime, no tests/fakes.py."""
from __future__ import annotations

import contextlib
import datetime
import hashlib
import io
import json
import tempfile
import types
import unittest
import unittest.mock
from pathlib import Path

import httpx

from appy_memory import threads as th
from appy_memory.desk import Desk
from appy_memory.llm import LLM, Answer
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
        self.assertEqual(dummy, [th.PROMPT, th.DONE_PROMPT, th.SETTLED_PROMPT])
        self.assertEqual(fifi, [th.PROMPT, th.SETTLED_PROMPT])  # no open tasks: no done question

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


JAMS = "The rover's arm jams when it lifts."
FIXED = "Arm greased and tested: it lifts fine now."
AGAIN = "The arm jams again after ten lifts."
IDEA = "Idea: a drawing board on the wall screen, with handwriting."
BUILT = ("The wall screen has a drawing board now, and he reads what is written on it. "
         "It comes to him like anything typed, and the text can be checked before it is sent.")
OTHER = "The wall screen has a drawing board now, and it can be cleared with one tap."


def notes_of(version, *lines):
    return f"## {version}\n" + "".join(f"- {line}\n" for line in lines)


class AskedLLM:
    """Answers by question and project; keeps what it was asked."""

    def __init__(self):
        self.open, self.settled, self.calls = {}, {}, []
        self.verdicts, self.checked = {}, []  # (line, evidence) -> the answer, SAME if not here

    def chat(self, messages, *, temperature, max_tokens, schema=None):
        prompt, user = messages[0]["content"], messages[-1]["content"]
        if prompt == th.VERDICT_PROMPT:
            pair = tuple(user[len("NOTE: "):].split("\nLATER: "))
            self.checked.append(pair)
            self.limits = (temperature, max_tokens)
            answer = self.verdicts.get(pair, "It asks.\nIt was done.\nVERDICT: SAME")
            if isinstance(answer, Exception):
                raise answer
            return answer, 50
        slug = user.splitlines()[0][len("Project: "):]
        self.calls.append((slug, prompt, user))
        answer = {th.PROMPT: self.open, th.SETTLED_PROMPT: self.settled}.get(prompt, {}).get(slug, "NONE")
        if isinstance(answer, Exception):
            raise answer
        return answer, 100

    def asked(self, slug, prompt=None):
        return [user for s, p, user in self.calls if s == slug and prompt in (None, p)]


class SettledTests(unittest.TestCase):
    """Lines a later one, or a release note, shows as built, fixed or replaced."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.desk = Desk(self.root / "desk").open()
        self.path = self.root / "threads.json"
        self.now = 1_000_000.0
        self.llm = AskedLLM()

    def add(self, kind, line, day, project="rover"):
        self.desk.add(kind, line, project=project, now=datetime.datetime(2026, 3, day, 12, 0))

    def threads(self):
        return th.Threads(self.desk, self.llm, self.path, idle_seconds=120,
                          last_activity=lambda: 0.0, clock=lambda: self.now)

    def run_pass(self, t):
        self.now += 4 * 3600
        self.assertTrue(t.run_once())

    def settled(self, answer, project="rover", releases=None):
        self.llm.settled[project] = answer
        t = self.threads()
        if releases:
            self.assertTrue(t.set_releases("jv1.2.0", releases))
        self.run_pass(t)
        return [(x["line"], x["evidence"]) for x in t.settled()]

    def test_a_copied_line_with_copied_evidence_is_settled(self):
        self.add("note", JAMS, 1)
        self.add("journal", FIXED, 2)
        self.llm.settled["rover"] = f"SETTLED | {JAMS} | {FIXED}\n"
        t = self.threads()
        self.run_pass(t)
        want = [{"project": "rover", "source": "note", "line": JAMS,
                 "evidence": FIXED, "evidence_source": "journal"}]
        self.assertEqual(t.settled(), want)
        self.assertEqual(self.threads().settled(), want)           # and after a restart

    def test_bullets_dates_and_a_missing_prefix_are_fine(self):
        self.add("note", JAMS, 1)
        self.add("journal", FIXED, 2)
        self.assertEqual(self.settled(f"- 2026-03-01 · {JAMS} | - {FIXED.upper()} |"), [(JAMS, FIXED)])

    def test_a_line_with_a_bar_in_it(self):
        line = "Wheels: rubber | foam, still to choose."
        self.add("note", line, 1)
        self.add("journal", FIXED, 2)
        self.assertEqual(self.settled(f"SETTLED | {line} | {FIXED}"), [(line, FIXED)])

    def test_made_up_lines_and_its_own_evidence_are_ignored(self):
        self.add("journal", JAMS, 1)
        self.add("journal", FIXED, 2)
        self.assertEqual(self.settled(f"SETTLED | The rover needs a new arm. | {FIXED}\n"
                                      f"SETTLED | {JAMS} | It was fixed last week.\n"
                                      f"SETTLED | {JAMS} | {JAMS}\n"
                                      f"SETTLED | {JAMS}\nNONE\n"), [])

    def test_older_evidence_is_ignored(self):
        self.add("note", FIXED, 1)
        self.add("journal", JAMS, 2)
        self.assertEqual(self.settled(f"SETTLED | {JAMS} | {FIXED}"), [])

    def test_on_the_same_day_the_journals_order_counts(self):
        self.add("journal", FIXED, 2)
        self.add("journal", JAMS, 2)
        self.assertEqual(self.settled(f"SETTLED | {JAMS} | {FIXED}\nSETTLED | {FIXED} | {JAMS}"),
                         [(FIXED, JAMS)])

    def test_on_the_same_day_a_note_and_a_journal_line_have_no_order(self):
        self.add("journal", FIXED, 2)
        self.add("note", JAMS, 2)                                  # written after the fix
        self.assertEqual(self.settled(f"SETTLED | {JAMS} | {FIXED}\nSETTLED | {FIXED} | {JAMS}"), [])

    def test_a_line_said_twice_that_day_has_to_be_older_both_times(self):
        self.add("journal", JAMS, 2)
        self.add("journal", FIXED, 2)
        self.add("note", JAMS, 2)
        self.assertEqual(self.settled(f"SETTLED | {JAMS} | {FIXED}"), [])

    def test_evidence_thats_settled_itself_doesnt_count(self):
        self.add("journal", JAMS, 1)
        self.add("journal", FIXED, 2)
        self.add("journal", AGAIN, 3)
        self.assertEqual(self.settled(f"SETTLED | {JAMS} | {FIXED}\nSETTLED | {FIXED} | {AGAIN}"),
                         [(FIXED, AGAIN)])

    def test_two_lines_that_settle_each_other_are_both_dropped(self):
        self.add("journal", JAMS, 1)
        self.add("journal", FIXED, 2)
        with unittest.mock.patch.object(th, "_is_later", return_value=True):  # whatever the order
            self.assertEqual(self.settled(f"SETTLED | {JAMS} | {FIXED}\nSETTLED | {FIXED} | {JAMS}"), [])

    # -- every pair is checked by a call of its own ----------------------------------------------

    def test_only_a_pair_judged_the_same_counts(self):
        self.add("note", IDEA, 1, project="appy")
        self.add("note", JAMS, 1, project="appy")
        self.llm.open["appy"] = f"OPEN | {IDEA}\nOPEN | {JAMS}"
        self.llm.verdicts[(IDEA, BUILT)] = "A board.\nA board was built.\nVERDICT: SAME (all of it)"
        self.llm.verdicts[(JAMS, BUILT)] = "The arm jams.\nA board was built.\nVERDICT: OTHER"
        answer = f"SETTLED | {IDEA} | {BUILT[:60]}\nSETTLED | {JAMS} | {BUILT}"
        self.assertEqual(self.settled(answer, "appy", notes_of("jv1.2.0", BUILT)), [(IDEA, BUILT)])
        self.assertEqual(self.llm.checked, [(IDEA, BUILT), (JAMS, BUILT)])  # the whole release line
        self.assertEqual(self.llm.limits, (0.2, 90))
        self.assertEqual([x["line"] for x in self.threads().threads()], [JAMS])

    def test_the_verdict_is_the_word_after_the_last_one(self):
        for answer, want in (("VERDICT: SAME", "SAME"), ("x\nverdict: same.", "SAME"),
                             ("VERDICT: **SAME**", "SAME"), ("**VERDICT**: SAME", "SAME"), ("VERDICT: SAME\nVERDICT: PART", "PART"),
                             ("VERDICT: SAME\nVERDICT:", ""), ("SAME", ""), ("", ""),
                             ("VERDICT: SAMEISH", "SAMEISH")):
            self.assertEqual(th.parse_verdict(answer), want, answer)

    def test_a_pair_the_code_refuses_isnt_asked_about(self):
        self.add("note", FIXED, 1)
        self.add("journal", JAMS, 2)
        self.assertEqual(self.settled(f"SETTLED | {JAMS} | {FIXED}\nSETTLED | {JAMS} | made up"), [])
        self.assertEqual(self.llm.checked, [])

    def test_up_to_three_pieces_of_evidence_are_tried_in_order(self):
        self.add("note", JAMS, 1)
        later = [f"Arm work, part {n}." for n in range(1, 6)]
        for n, line in enumerate(later):
            self.add("journal", line, n + 2)
            self.llm.verdicts[(JAMS, line)] = "VERDICT: PART"
        answer = "".join(f"SETTLED | {JAMS} | {line}\n" for line in [later[0]] + later)
        self.assertEqual(self.settled(answer), [])
        self.assertEqual(self.llm.checked, [(JAMS, line) for line in later[:3]])
        self.llm.checked.clear()
        del self.llm.verdicts[(JAMS, later[1])]
        self.path.unlink()
        self.assertEqual(self.settled(answer), [(JAMS, later[1])])
        self.assertEqual(len(self.llm.checked), 3)                 # it doesn't stop at the first

    def test_only_confirmed_lines_rule_out_evidence(self):
        self.add("journal", JAMS, 1)
        self.add("journal", FIXED, 2)
        self.add("journal", WIN, 3)
        self.llm.verdicts[(FIXED, WIN)] = "VERDICT: OTHER"
        self.assertEqual(self.settled(f"SETTLED | {JAMS} | {FIXED}\nSETTLED | {FIXED} | {WIN}"),
                         [(JAMS, FIXED)])

    def test_a_judged_pair_isnt_asked_about_again(self):
        self.add("note", JAMS, 1)
        self.add("note", IDEA, 1)
        self.add("journal", FIXED, 2)
        self.llm.verdicts[(IDEA, FIXED)] = "VERDICT: OTHER"
        self.llm.settled["rover"] = f"SETTLED | {JAMS} | {FIXED}\nSETTLED | {IDEA} | {FIXED}"
        t = self.threads()
        self.run_pass(t)
        self.add("journal", WIN, 3)
        self.llm.checked.clear()
        t = self.threads()                                         # nor after a restart
        self.run_pass(t)
        self.assertEqual(self.llm.checked, [])
        self.assertEqual([(x["line"], x["evidence"]) for x in t.settled()], [(JAMS, FIXED)])

    def test_a_failing_check_keeps_the_old_marks_and_asks_again(self):
        self.add("note", JAMS, 1)
        self.add("note", IDEA, 1)
        self.add("journal", FIXED, 2)
        self.llm.settled["rover"] = f"SETTLED | {JAMS} | {FIXED}"
        t = self.threads()
        self.run_pass(t)
        self.add("journal", WIN, 3)
        self.llm.settled["rover"] = f"SETTLED | {IDEA} | {WIN}"
        self.llm.open["rover"] = f"OPEN | {IDEA}"
        self.llm.verdicts[(IDEA, WIN)] = th.LLMError("down")
        self.run_pass(t)
        self.assertEqual([x["line"] for x in t.settled()], [JAMS])
        self.assertEqual([x["line"] for x in t.threads()], [IDEA])
        del self.llm.verdicts[(IDEA, WIN)]
        self.run_pass(t)
        self.assertEqual([x["line"] for x in t.settled()], [IDEA])

    def many(self, count):
        """`count` notes, each settled by its own journal line; the pairs."""
        self.add("journal", WIN, 1)
        pairs = [(f"Build part {n}.", f"Part {n} is built.") for n in range(count)]
        for line, evidence in pairs:
            self.add("note", line, 1)
            self.add("journal", evidence, 2)
        self.llm.settled["rover"] = "".join(f"SETTLED | {a} | {b}\n" for a, b in pairs)
        return pairs

    def test_interrupted_passes_get_there(self):
        pairs = self.many(10)
        t = self.threads()
        for _ in range(4):                                         # he talks after 3 checks each time
            before = len(self.llm.checked)
            t.last_activity = lambda: self.now if len(self.llm.checked) >= before + 3 else 0.0
            self.run_pass(t)
            t = self.threads()
        self.assertEqual(self.llm.checked, pairs)                  # each asked once
        self.assertEqual(len(t.settled()), 10)

    def test_a_pair_that_always_fails_doesnt_block_the_others(self):
        pairs = self.many(6)
        self.llm.verdicts[pairs[2]] = th.LLMError("too odd")
        t = self.threads()
        self.run_pass(t)
        self.assertEqual(self.llm.checked, pairs)                  # the rest is asked all the same
        self.assertEqual(t.settled(), [])
        self.run_pass(t)
        t = self.threads()
        self.run_pass(t)
        self.assertEqual(len(t.settled()), 5)                      # the third time it's given up
        self.assertEqual(self.llm.checked.count(pairs[2]), 3)
        self.assertEqual(len(self.llm.checked), 8)
        calls = len(self.llm.calls)
        self.run_pass(t)
        self.assertEqual(len(self.llm.calls), calls)               # and the project is read

    def test_two_failures_in_a_row_stop_the_checks(self):
        pairs = self.many(6)
        for pair in pairs:
            self.llm.verdicts[pair] = th.LLMError("down")
        self.run_pass(self.threads())
        self.assertEqual(self.llm.checked, pairs[:2])

    def test_a_model_thats_down_uses_up_no_tries(self):
        pairs = self.many(2)
        self.llm.verdicts[pairs[0]] = th.LLMError("down")
        t = self.threads()
        self.run_pass(t)
        self.llm.open["rover"] = self.llm.settled["rover"] = th.LLMError("down")
        for _ in range(5):
            self.run_pass(t)
        self.llm.open["rover"] = "NONE"
        self.llm.settled["rover"] = "".join(f"SETTLED | {a} | {b}\n" for a, b in pairs)
        self.llm.verdicts.clear()
        self.run_pass(t)
        self.assertEqual(len(t.settled()), 2)

    def test_changed_evidence_is_asked_about_anew_and_the_old_verdict_forgotten(self):
        self.add("note", JAMS, 1)
        self.add("journal", FIXED, 2)
        self.llm.verdicts[(JAMS, FIXED)] = "no idea"               # an unreadable one is kept too
        self.llm.settled["rover"] = f"SETTLED | {JAMS} | {FIXED}"
        t = self.threads()
        self.run_pass(t)
        self.assertEqual(len(json.loads(self.path.read_text(encoding="utf-8"))["verdicts"]["rover"]), 1)
        journal = self.desk.root / "projects" / "rover" / "journal.md"
        changed = FIXED + " For good."
        journal.write_text(journal.read_text(encoding="utf-8").replace(FIXED, changed), encoding="utf-8")
        self.llm.settled["rover"] = f"SETTLED | {JAMS} | {changed}"
        self.run_pass(t)
        self.assertEqual(self.llm.checked, [(JAMS, FIXED), (JAMS, changed)])
        self.assertEqual([x["evidence"] for x in t.settled()], [changed])
        self.assertEqual(set(t.settled()[0]), {"project", "source", "line", "evidence", "evidence_source"})
        kept = json.loads(self.path.read_text(encoding="utf-8"))["verdicts"]["rover"]
        self.assertEqual([v["evidence"] for v in kept.values()], [th._norm(changed)])

    # -- what the settled question is asked, and answers -------------------------------------------

    def test_the_settled_question_has_no_open_tasks(self):
        self.add("note", JAMS, 1)
        self.add("task", "Order a spare arm", 1)
        self.threads().run_once()
        for prompt, there in ((th.PROMPT, True), (th.DONE_PROMPT, True), (th.SETTLED_PROMPT, False)):
            asked = self.llm.asked("rover", prompt)[0]
            self.assertEqual(("Order a spare arm" in asked, "Open tasks" in asked), (there, there))
            self.assertIn(JAMS, asked)

    def test_a_changed_task_still_reads_the_project_again(self):
        self.add("note", JAMS, 1)
        t = self.threads()
        self.run_pass(t)
        self.add("task", "Order a spare arm", 1)
        self.run_pass(t)
        self.assertEqual(len(self.llm.asked("rover", th.PROMPT)), 2)

    def test_an_answer_cut_off_counts_without_its_half_line(self):
        half = "Arm greased"                                       # a line, and the start of another
        self.add("note", JAMS, 1)
        self.add("note", IDEA, 1)
        self.add("journal", half, 2)
        self.add("journal", FIXED, 2)
        whole = f"SETTLED | {JAMS} | {FIXED}\n"
        for cut, want in ((True, [JAMS]), (False, [JAMS, IDEA])):
            answer = Answer(whole + f"SETTLED | {IDEA} | {half}")
            answer.cut = cut
            self.path.unlink(missing_ok=True)
            self.assertEqual([line for line, _ in self.settled(answer)], want)
        answer = Answer(whole)                                     # cut right after a whole line
        answer.cut = True
        self.path.unlink()
        self.assertEqual(self.settled(answer), [(JAMS, FIXED)])

    def test_the_model_client_says_when_an_answer_was_cut_off(self):
        for reason, cut in (("length", True), ("stop", False)):
            reply = {"choices": [{"message": {"content": "Hi."}, "finish_reason": reason}]}
            http = httpx.Client(base_url="http://model.test", transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json=reply)))
            said, _ = LLM("http://model.test", "m", http=http).chat([], temperature=0, max_tokens=5)
            self.assertEqual((said, said.cut), ("Hi.", cut))

    def test_lines_that_match_nothing_are_counted_in_the_log(self):
        self.add("note", JAMS, 1)
        self.add("journal", FIXED, 2)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.settled(f"SETTLED | {JAMS} | {FIXED}\nSETTLED | A secret task | done\nSETTLED | {JAMS} | nope\n")
        self.assertIn("rover: 2 of 3 settled lines offered match nothing", out.getvalue())
        self.assertNotIn("secret", out.getvalue())

    # -- evidence that's in doubt itself ---------------------------------------------------------

    def doubted(self, verdict, project="rover", by=None, passes=1):
        """What's settled when the fix is offered as settled too, with this `verdict`."""
        self.add("note", JAMS, 1, project=project)
        self.add("journal", FIXED, 2, project=project)
        self.add("journal", AGAIN, 3, project=project)
        by = by or AGAIN
        self.llm.verdicts[(FIXED, by)] = verdict
        self.llm.settled[project] = f"SETTLED | {JAMS} | {FIXED}\nSETTLED | {FIXED} | {by}"
        t = self.threads()
        t.set_releases("jv1.2.0", notes_of("jv1.2.0", BUILT))
        for _ in range(passes):
            self.run_pass(t)
        return t, [x["line"] for x in t.settled()]

    def test_evidence_in_doubt_confirms_nothing(self):
        for verdict, passes, want in (("VERDICT: OTHER", 1, [JAMS]), ("VERDICT: PART", 1, []),
                                      ("hm", 1, []), (th.LLMError("odd"), th.CALL_TRIES, [])):
            with self.subTest(verdict=verdict):
                self.setUp()
                self.assertEqual(self.doubted(verdict, passes=passes)[1], want)

    def test_a_release_that_did_part_of_it_is_no_doubt(self):
        self.assertEqual(self.doubted("VERDICT: PART", "appy", BUILT)[1], [JAMS])

    def test_an_unreadable_verdict_on_a_release_is(self):
        self.assertEqual(self.doubted("hm", "appy", BUILT)[1], [])

    def test_the_doubt_stays_when_the_pair_isnt_offered_again(self):
        t, _ = self.doubted("VERDICT: PART")
        self.add("journal", WIN, 4)
        self.llm.settled["rover"] = f"SETTLED | {JAMS} | {FIXED}"
        self.run_pass(t)
        self.assertEqual(t.settled(), [])

    def test_a_mark_goes_as_soon_as_its_evidence_is_in_doubt(self):
        for why in ("fails", "talks"):
            with self.subTest(why):
                self.setUp()
                self.add("note", JAMS, 1)
                self.add("journal", FIXED, 2)
                self.llm.settled["rover"] = f"SETTLED | {JAMS} | {FIXED}"
                t = self.threads()
                self.run_pass(t)
                self.assertEqual(len(t.settled()), 1)
                self.add("journal", AGAIN, 3)
                self.llm.settled["rover"] += f"\nSETTLED | {FIXED} | {AGAIN}"
                if why == "fails":
                    self.llm.verdicts[(FIXED, AGAIN)] = th.LLMError("odd")
                else:
                    t.last_activity = lambda: (
                        self.now if len(self.llm.asked("rover", th.SETTLED_PROMPT)) > 1 else 0.0)
                self.run_pass(t)
                self.assertEqual(t.settled(), [])

    def test_evidence_past_the_three_tries_is_in_doubt(self):
        self.add("note", JAMS, 1)
        self.add("journal", FIXED, 2)
        later = [f"Arm log {n}." for n in range(4)]
        for line in later:
            self.add("journal", line, 3)
            self.llm.verdicts[(FIXED, line)] = "VERDICT: OTHER"
        answer = f"SETTLED | {JAMS} | {FIXED}\n" + "".join(f"SETTLED | {FIXED} | {x}\n" for x in later)
        self.assertEqual(self.settled(answer), [])
        self.assertEqual(self.settled(answer), [(JAMS, FIXED)])    # the fourth is asked next time
        calls = len(self.llm.calls)
        self.settled(answer)
        self.assertEqual(len(self.llm.calls), calls)               # and then the project is read

    def test_a_pair_offered_once_is_judged_even_if_it_isnt_offered_again(self):
        for why in ("he talked first", "it failed once"):
            with self.subTest(why):
                self.setUp()
                self.add("note", JAMS, 1)
                self.add("journal", FIXED, 2)
                self.add("journal", AGAIN, 3)
                self.llm.settled["rover"] = f"SETTLED | {JAMS} | {FIXED}\nSETTLED | {FIXED} | {AGAIN}"
                t = self.threads()
                if why == "it failed once":
                    self.llm.verdicts[(FIXED, AGAIN)] = th.LLMError("odd")
                else:
                    t.last_activity = lambda: (
                        self.now if self.llm.asked("rover", th.SETTLED_PROMPT) else 0.0)
                self.run_pass(t)
                self.assertEqual(t.settled(), [])
                self.llm.settled["rover"] = f"SETTLED | {JAMS} | {FIXED}"
                self.llm.verdicts[(FIXED, AGAIN)] = "VERDICT: OTHER"
                t.last_activity = lambda: 0.0
                self.run_pass(t)
                self.assertEqual([x["line"] for x in t.settled()], [JAMS])

    def test_a_pair_thats_only_kept_settles_nothing(self):
        self.add("note", JAMS, 1)
        self.add("journal", FIXED, 2)
        self.llm.settled["rover"] = f"SETTLED | {JAMS} | {FIXED}"
        self.llm.verdicts[(JAMS, FIXED)] = th.LLMError("odd")
        t = self.threads()
        self.run_pass(t)
        self.add("journal", AGAIN, 3)
        self.llm.settled["rover"] = "NONE"                         # it has seen "jams again"
        self.llm.verdicts.clear()
        self.run_pass(t)
        self.assertEqual(self.llm.checked, [(JAMS, FIXED)] * 2)
        self.assertEqual(t.settled(), [])

    def test_fixed_broke_again_and_fixed_for_good_ends_settled(self):
        good = "New arm mounted: it lifts all day."
        steps = [JAMS, FIXED, AGAIN, good]
        for day, line in enumerate(steps, 1):
            self.add("journal", line, day)
        got = self.settled(f"SETTLED | {JAMS} | {FIXED}\nSETTLED | {FIXED} | {AGAIN}\n"
                           f"SETTLED | {JAMS} | {good}\nSETTLED | {AGAIN} | {good}")
        self.assertEqual(sorted(got), sorted([(JAMS, good), (AGAIN, good)]))

    def test_remembered_refusals_use_up_no_tries(self):
        self.add("note", JAMS, 1)
        later = [f"Arm log {n}." for n in range(5)]
        for line in later[:4]:
            self.add("journal", line, 2)
            self.llm.verdicts[(JAMS, line)] = "VERDICT: OTHER"
        self.add("journal", later[4], 2)
        answer = "".join(f"SETTLED | {JAMS} | {x}\n" for x in later)
        self.assertEqual(self.settled(answer), [])
        self.assertEqual(len(self.llm.checked), 3)
        self.assertEqual(self.settled(answer), [(JAMS, later[4])])
        self.assertEqual(len(self.llm.checked), 5)

    def test_an_older_marks_wording_isnt_served(self):
        mark = {"project": "rover", "source": "note", "line": JAMS, "evidence": FIXED,
                "evidence_source": "journal"}
        self.path.write_text(json.dumps({"settled": [{**mark, "by": "abc"}]}), encoding="utf-8")
        self.assertEqual(self.threads().settled(), [mark])

    def test_two_headings_of_one_day_count_as_one(self):
        self.add("journal", WIN, 1)
        journal = self.desk.root / "projects" / "rover" / "journal.md"
        journal.write_text(f"# Rover\n## 2026-03-02\n- {WIN}\n- {FIXED}\n## 2026-03-02\n- {JAMS}\n",
                           encoding="utf-8")
        self.assertEqual(self.settled(f"SETTLED | {JAMS} | {FIXED}\nSETTLED | {WIN} | {JAMS}"), [(WIN, JAMS)])

    def test_cut_releases_are_said_without_whats_in_them(self):
        self.add("note", IDEA, 1, project="appy")
        t = self.threads()
        t.set_releases("jv1.2.0", notes_of("jv1.2.0", BUILT, OTHER))
        room = len(th.project_input("appy", "", self.desk._file("appy", "notes"), "")) + len(BUILT) + 60
        for cap, said in ((th.INPUT_CAP, False), (room, True)):
            self.path.unlink()
            t = self.threads()
            t.set_releases("jv1.2.0", notes_of("jv1.2.0", BUILT, OTHER))
            out = io.StringIO()
            with unittest.mock.patch.object(th, "INPUT_CAP", cap), contextlib.redirect_stdout(out):
                self.run_pass(t)
            self.assertEqual("appy: 1 of 2 release lines fit" in out.getvalue(), said)
            self.assertNotIn("board", out.getvalue())

    def test_the_checks_stop_when_he_talks(self):
        self.add("note", JAMS, 1)
        self.add("note", IDEA, 1)
        self.add("journal", FIXED, 2)
        self.llm.settled["rover"] = f"SETTLED | {JAMS} | {FIXED}\nSETTLED | {IDEA} | {FIXED}"
        t = self.threads()
        t.last_activity = lambda: self.now if self.llm.checked else 0.0
        self.run_pass(t)
        self.assertEqual((len(self.llm.checked), t.settled()), (1, []))
        t.last_activity = lambda: 0.0
        self.assertTrue(t.run_once())
        self.assertEqual(len(t.settled()), 2)

    def test_a_new_wording_of_either_question_asks_again(self):
        self.add("note", JAMS, 1)
        t = self.threads()
        self.run_pass(t)
        for name in ("SETTLED_PROMPT", "VERDICT_PROMPT"):
            calls = len(self.llm.calls)
            with unittest.mock.patch.object(th, name, getattr(th, name) + "Think."):
                self.run_pass(t)
                self.assertGreater(len(self.llm.calls), calls, name)

    def test_a_new_wording_of_the_check_judges_the_confirmed_pairs_again(self):
        self.add("note", JAMS, 1)
        self.add("journal", FIXED, 2)
        self.llm.settled["rover"] = f"SETTLED | {JAMS} | {FIXED}"
        t = self.threads()
        self.run_pass(t)
        self.llm.verdicts[(JAMS, FIXED)] = "VERDICT: PART"
        with unittest.mock.patch.object(th, "VERDICT_PROMPT", th.VERDICT_PROMPT + "Think."):
            self.run_pass(t)
        self.assertEqual(t.settled(), [])

    def test_a_line_said_again_counts_from_its_last_time(self):
        self.add("note", JAMS, 1)
        self.add("journal", FIXED, 2)
        self.add("journal", JAMS, 3)
        self.assertEqual(self.settled(f"SETTLED | {JAMS} | {FIXED}"), [])

    # -- a release's day: when its line first came ------------------------------------------------

    @contextlib.contextmanager
    def on(self, day):
        """`datetime.date.today()` in the pass is that day of March."""
        fake = types.ModuleType("datetime")
        fake.__dict__.update(vars(datetime))
        fake.date = type("Day", (datetime.date,), {
            "today": classmethod(lambda cls: datetime.date(2026, 3, day))})
        with unittest.mock.patch.object(th, "datetime", fake):
            yield

    def test_a_line_written_again_after_the_release_is_open(self):
        self.add("journal", JAMS, 1, project="appy")
        self.llm.open["appy"] = f"OPEN | {JAMS}"
        self.llm.settled["appy"] = f"SETTLED | {JAMS} | {BUILT}"
        t = self.threads()
        with self.on(2):
            t.set_releases("jv1.2.0", notes_of("jv1.2.0", BUILT))
        self.run_pass(t)
        self.assertEqual([x["line"] for x in t.settled()], [JAMS])
        self.add("journal", JAMS, 10, project="appy")
        self.run_pass(t)
        self.assertEqual((t.settled(), [x["line"] for x in t.threads()]), ([], [JAMS]))

    def test_the_backlog_can_be_settled_up_to_the_day_the_release_came(self):
        for day, count in ((1, 1), (5, 1), (6, 0)):
            with self.subTest(day=day):
                self.setUp()
                self.add("note", IDEA, day, project="appy")
                with self.on(5):
                    got = self.settled(f"SETTLED | {IDEA} | {BUILT}", "appy", notes_of("jv1.2.0", BUILT))
                self.assertEqual(len(got), count)

    def test_a_release_line_keeps_its_first_day(self):
        self.add("note", IDEA, 4, project="appy")
        self.llm.settled["appy"] = f"SETTLED | {IDEA} | {BUILT}\nSETTLED | {IDEA} | {OTHER}"
        t = self.threads()
        with self.on(2):
            t.set_releases("jv1.2.0", notes_of("jv1.2.0", BUILT))
        with self.on(6):
            self.assertFalse(t.set_releases("jv1.2.0", notes_of("jv1.2.0", BUILT)))
            t = self.threads()                                     # after a restart too
            t.set_releases("jv1.3.0", notes_of("jv1.3.0", OTHER) + notes_of("jv1.2.0", BUILT))
            self.run_pass(t)
        self.assertEqual([x["evidence"] for x in t.settled()], [OTHER])
        self.assertEqual(set(t.settled()[0]), {"project", "source", "line", "evidence", "evidence_source"})

    def test_releases_from_a_file_without_days_came_the_day_its_loaded(self):
        self.path.write_text(json.dumps({"releases": {
            "version": "jv1.2.0", "text": notes_of("jv1.2.0", BUILT)}}), encoding="utf-8")
        self.add("note", IDEA, 4, project="appy")
        self.add("note", JAMS, 6, project="appy")
        self.llm.settled["appy"] = f"SETTLED | {IDEA} | {BUILT}\nSETTLED | {JAMS} | {BUILT}"
        with self.on(5):
            t = self.threads()
        self.run_pass(t)
        self.assertEqual([x["line"] for x in t.settled()], [IDEA])

    # -- a release line the model isn't shown any more ------------------------------------------

    MORE = [notes_of(f"jv1.{n}.0", f"Change {n} " + "x" * 400) for n in range(60, 2, -1)]  # past the cap

    def built(self):
        """IDEA settled by BUILT, which came on 2 March; from now on the model offers nothing."""
        self.add("note", IDEA, 1, project="appy")
        self.llm.settled["appy"] = f"SETTLED | {IDEA} | {BUILT}"
        t = self.threads()
        with self.on(2):
            t.set_releases("jv1.2.0", notes_of("jv1.2.0", BUILT))
            self.run_pass(t)
        self.assertEqual(self.lines(t), [IDEA])
        self.llm.settled["appy"] = "NONE"
        return t

    def lines(self, t):
        return [x["line"] for x in t.settled()]

    def push_out(self, t, last=notes_of("jv1.2.0", BUILT)):
        with self.on(6):
            self.assertTrue(t.set_releases("jv1.60.0", "".join(self.MORE) + last))

    def last_asked(self):
        return self.llm.asked("appy", th.SETTLED_PROMPT)[-1]

    def test_a_release_past_the_cap_still_settles_its_line(self):
        t = self.built()
        self.push_out(t)
        self.run_pass(t)
        self.assertNotIn(BUILT, self.last_asked())
        self.assertLessEqual(len(self.last_asked()), th.RELEASES_CAP + 500)
        self.assertEqual(self.lines(t), [IDEA])
        self.add("journal", WIN, 7, project="appy")                # an unrelated change
        t = self.threads()
        self.run_pass(t)
        self.assertIn(WIN, self.last_asked())
        self.assertEqual(self.lines(t), [IDEA])
        self.add("journal", IDEA, 8, project="appy")
        self.llm.open["appy"] = f"OPEN | {IDEA}"
        self.run_pass(t)
        self.assertEqual((self.lines(t), [x["line"] for x in t.threads()]), ([], [IDEA]))

    def test_the_same_when_the_projects_own_lines_leave_it_no_room(self):
        t = self.built()
        cap = len(th.project_input("appy", None, self.desk._file("appy", "notes"), "")) + 60
        with unittest.mock.patch.object(th, "INPUT_CAP", cap):
            self.run_pass(t)
        self.assertNotIn(BUILT, self.last_asked())
        self.assertLessEqual(len(self.last_asked()), cap)
        self.assertEqual(self.lines(t), [IDEA])

    def pushed_past_the_input(self, kind, line, shows, project="rover"):
        """The settled lines once 12 newer lines of `kind` left no room for what's older, and what
        the model was shown then."""
        self.llm.settled[project] = f"SETTLED | {line} | {shows}"
        t = self.threads()
        with self.on(2):
            t.set_releases("jv1.2.0", notes_of("jv1.2.0", BUILT))
            self.run_pass(t)
        self.assertEqual(self.lines(t), [line])
        self.llm.settled[project] = "NONE"
        for n in range(12):
            self.add(kind, f"Entry {n} " + "y" * 60, 3 + n, project=project)
        with unittest.mock.patch.object(th, "INPUT_CAP", 900):
            self.run_pass(t)
        return self.lines(t), self.llm.asked(project, th.SETTLED_PROMPT)[-1]

    def test_a_settled_note_pushed_out_by_newer_ones_stays_settled(self):
        for project, shows in (("rover", FIXED), ("appy", BUILT)):
            with self.subTest(shows=shows):
                self.setUp()
                self.add("note", JAMS, 1, project=project)
                self.add("journal", FIXED, 2, project=project)
                got, asked = self.pushed_past_the_input("note", JAMS, shows, project)
                self.assertNotIn(JAMS, asked)
                self.assertIn(FIXED, asked)
                self.assertEqual(got, [JAMS])

    def test_evidence_in_the_journal_pushed_out_still_settles(self):
        self.add("note", JAMS, 1)
        self.add("journal", FIXED, 2)
        got, asked = self.pushed_past_the_input("journal", JAMS, FIXED)
        self.assertIn(JAMS, asked)
        self.assertNotIn(FIXED, asked)
        self.assertEqual(got, [JAMS])

    def test_a_pair_dropped_while_its_release_was_shown_stays_dropped(self):
        t = self.built()
        self.add("journal", AGAIN, 3, project="appy")
        self.run_pass(t)
        self.assertIn(BUILT, self.last_asked())
        self.assertEqual(self.lines(t), [])
        self.push_out(t)
        self.run_pass(t)
        self.assertNotIn(BUILT, self.last_asked())
        self.assertEqual(self.lines(t), [])

    def test_a_release_removed_from_the_notes_settles_nothing(self):
        t = self.built()
        self.push_out(t, last="")
        self.run_pass(t)
        self.assertEqual(self.lines(t), [])

    def test_a_release_line_keeps_its_day_past_the_cap(self):
        t = self.built()
        self.push_out(t)
        self.add("note", JAMS, 4, project="appy")                  # after BUILT came
        self.llm.settled["appy"] = f"SETTLED | {IDEA} | {BUILT}\nSETTLED | {JAMS} | {BUILT}"
        with self.on(7):
            t.set_releases("jv1.61.0", notes_of("jv1.2.0", BUILT))  # the older notes were cut
            self.run_pass(t)
        self.assertIn(BUILT, self.last_asked())
        self.assertEqual(self.lines(t), [IDEA])

    def test_a_state_file_from_before_this_keeps_its_settled_lines(self):
        self.built()
        state = json.loads(self.path.read_text(encoding="utf-8"))
        for v in state["verdicts"]["appy"].values():
            v.pop("offered", None)
        self.path.write_text(json.dumps(state), encoding="utf-8")
        t = self.threads()
        self.push_out(t)
        self.run_pass(t)
        self.assertEqual(self.lines(t), [IDEA])

    # -- results of one text are never taken for another's ----------------------------------------

    def test_undoing_a_change_before_its_read_reads_the_project_again(self):
        for why in ("leftovers", "a failed check", "a failed question", "he talked", "he talked before"):
            with self.subTest(why):
                self.setUp()
                if why == "he talked before":                      # to a project before this one
                    self.add("note", WIN, 1, project="boat")
                self.add("note", JAMS, 1)
                self.add("journal", FIXED, 2)
                self.llm.settled["rover"] = first = f"SETTLED | {JAMS} | {FIXED}"
                t = self.threads()
                self.run_pass(t)
                self.assertEqual(len(t.settled()), 1)
                journal = self.desk.root / "projects" / "rover" / "journal.md"
                before = journal.read_text(encoding="utf-8")
                later = [f"Arm log {n}." for n in range(4)]
                for line in later:
                    self.add("journal", line, 3)
                    self.llm.verdicts[(FIXED, line)] = "VERDICT: PART"
                self.llm.settled["rover"] = first + "".join(f"\nSETTLED | {FIXED} | {x}" for x in later)
                if why == "a failed check":
                    self.llm.verdicts[(FIXED, later[0])] = th.LLMError("odd")
                elif why == "a failed question":
                    self.llm.open["rover"] = th.LLMError("down")
                    journal.write_text(journal.read_text(encoding="utf-8").replace(FIXED, WIN), encoding="utf-8")
                elif why == "he talked":
                    asked = len(self.llm.asked("rover", th.SETTLED_PROMPT))
                    t.last_activity = lambda: (
                        self.now if len(self.llm.asked("rover", th.SETTLED_PROMPT)) > asked else 0.0)
                elif why == "he talked before":
                    self.add("note", IDEA, 2, project="boat")
                    journal.write_text(journal.read_text(encoding="utf-8").replace(FIXED, WIN), encoding="utf-8")
                    calls = len(self.llm.calls)
                    t.last_activity = lambda: self.now if len(self.llm.calls) > calls else 0.0
                self.run_pass(t)
                self.assertEqual(t.settled(), [])
                if "talked" not in why:
                    self.assertFalse(t.run_once())                 # again in 3 hours, not at once
                t.last_activity = lambda: 0.0
                journal.write_text(before, encoding="utf-8")
                self.llm.open["rover"], self.llm.settled["rover"] = "NONE", first
                self.run_pass(t)
                self.assertEqual([x["line"] for x in t.settled()], [JAMS])

    def test_a_release_is_evidence_for_a_note(self):
        self.add("note", IDEA, 20, project="appy")
        self.llm.settled["appy"] = f"SETTLED | {IDEA} | {BUILT}"
        t = self.threads()
        t.set_releases("jv1.2.0", notes_of("jv1.2.0", BUILT))
        self.run_pass(t)
        self.assertEqual(t.settled(), [{"project": "appy", "source": "note", "line": IDEA,
                                        "evidence": BUILT, "evidence_source": "release"}])

    def test_the_start_of_one_long_release_line_is_enough(self):
        self.add("note", IDEA, 1, project="appy")
        releases = notes_of("jv1.2.0", BUILT, OTHER)
        start = BUILT.split(". ")[0]
        self.assertEqual(self.settled(f"SETTLED | {IDEA} | {start}.", "appy", releases), [(IDEA, BUILT)])

    def test_a_short_or_shared_start_of_a_release_isnt(self):
        self.add("note", IDEA, 1, project="appy")
        shared = "The wall screen has a drawing board now, and"
        self.assertGreaterEqual(len(shared), th.RELEASE_START)
        self.assertEqual(self.settled(f"SETTLED | {IDEA} | {BUILT[:30]}\nSETTLED | {IDEA} | {shared}",
                                      "appy", notes_of("jv1.2.0", BUILT, OTHER)), [])

    def test_the_start_of_a_project_line_isnt_enough(self):
        self.add("note", IDEA, 1)
        self.add("journal", BUILT, 2)
        self.assertEqual(self.settled(f"SETTLED | {IDEA} | {BUILT[:60]}"), [])

    def test_only_appys_own_projects_get_the_releases(self):
        for project in ("rover", "appy", "smart-board"):
            self.add("note", IDEA, 1, project=project)
            self.add("journal", JAMS, 1, project=project)
            self.llm.settled[project] = f"SETTLED | {IDEA} | {BUILT}"
        t = self.threads()
        t.set_releases("jv1.2.0", notes_of("jv1.2.0", BUILT))
        self.run_pass(t)
        self.assertEqual([x["project"] for x in t.settled()], ["appy", "smart-board"])
        self.assertIn(BUILT, self.llm.asked("appy", th.SETTLED_PROMPT)[0])
        self.assertFalse(any(BUILT in user for user in self.llm.asked("rover")))
        self.assertFalse(any(BUILT in user for user in self.llm.asked("appy", th.PROMPT)))

    def test_broke_again_is_open_again(self):
        self.add("note", JAMS, 1)
        self.add("journal", FIXED, 2)
        self.llm.settled["rover"] = f"SETTLED | {JAMS} | {FIXED}"
        t = self.threads()
        self.run_pass(t)
        self.assertEqual(len(t.settled()), 1)
        self.add("journal", AGAIN, 3)
        self.llm.settled["rover"] = "NONE"
        self.llm.open["rover"] = f"OPEN | {JAMS}"
        self.run_pass(t)
        self.assertEqual(t.settled(), [])
        self.assertEqual([x["line"] for x in t.threads()], [JAMS])

    def test_settled_wins_over_open(self):
        self.add("note", JAMS, 1)
        self.add("note", IDEA, 1)
        self.add("journal", FIXED, 2)
        self.llm.open["rover"] = f"OPEN | {JAMS}\nOPEN | {IDEA}"
        self.llm.settled["rover"] = f"SETTLED | {JAMS} | {FIXED}"
        t = self.threads()
        self.run_pass(t)
        self.assertEqual([x["line"] for x in t.settled()], [JAMS])
        self.assertEqual([x["line"] for x in t.threads()], [IDEA])

    def test_an_unchanged_project_keeps_its_settled_lines(self):
        self.add("note", JAMS, 1)
        self.add("journal", FIXED, 2)
        self.llm.settled["rover"] = f"SETTLED | {JAMS} | {FIXED}"
        t = self.threads()
        self.run_pass(t)
        calls = len(self.llm.calls)
        self.run_pass(t)
        self.assertEqual((len(self.llm.calls), len(t.settled())), (calls, 1))

    def test_a_failing_model_keeps_the_old_ones_but_not_a_line_thats_gone(self):
        self.add("note", JAMS, 1)
        self.add("note", IDEA, 1)
        self.add("journal", FIXED, 2)
        self.llm.settled["rover"] = f"SETTLED | {JAMS} | {FIXED}\nSETTLED | {IDEA} | {FIXED}"
        t = self.threads()
        self.run_pass(t)
        self.assertEqual(len(t.settled()), 2)
        notes = self.desk.root / "projects" / "rover" / "notes.md"
        notes.write_text(notes.read_text(encoding="utf-8").replace(IDEA, "Another idea."), encoding="utf-8")
        for question in (self.llm.open, self.llm.settled):         # the first call, then only the last
            self.llm.open["rover"], self.llm.settled["rover"] = "NONE", "NONE"
            question["rover"] = th.LLMError("LM Studio down")
            self.run_pass(t)
            self.assertEqual([x["line"] for x in t.settled()], [JAMS])
        self.llm.settled["rover"] = "NONE"
        self.run_pass(t)                                           # not taken as read: asked again
        self.assertEqual(t.settled(), [])

    def test_only_the_settled_question_failing_keeps_the_new_threads(self):
        self.add("note", JAMS, 1)
        self.add("journal", WIN, 1)
        self.llm.open["rover"] = f"OPEN | {JAMS}"
        self.llm.settled["rover"] = th.LLMError("too long")
        t = self.threads()
        self.run_pass(t)
        self.assertEqual([x["line"] for x in t.threads()], [JAMS])

    def settled_then(self, change, fail):
        """What's still settled, and open, after `change` and a pass that `fail`s."""
        self.add("note", JAMS, 1)
        self.add("journal", FIXED, 2)
        self.llm.settled["rover"] = f"SETTLED | {JAMS} | {FIXED}"
        t = self.threads()
        self.run_pass(t)
        self.assertEqual(len(t.settled()), 1)
        change()
        self.llm.open["rover"] = f"OPEN | {JAMS}"
        fail(t)
        self.run_pass(t)
        return [x["line"] for x in t.settled()], [x["line"] for x in t.threads()]

    def fail_settled(self, t):
        self.llm.settled["rover"] = th.LLMError("down")

    def fail_open(self, t):
        self.llm.open["rover"] = th.LLMError("down")

    def talk(self, t):
        calls = len(self.llm.calls)
        t.last_activity = lambda: self.now if len(self.llm.calls) > calls else 0.0

    def test_a_mark_carried_over_a_failure_goes_when_the_line_is_said_again(self):
        got = self.settled_then(lambda: self.add("journal", JAMS, 3), self.fail_settled)
        self.assertEqual(got, ([], [JAMS]))

    def test_the_same_when_the_first_question_fails(self):
        got = self.settled_then(lambda: self.add("journal", JAMS, 3), self.fail_open)
        self.assertEqual(got[0], [])

    def test_the_same_when_he_talks(self):
        got = self.settled_then(lambda: self.add("journal", JAMS, 3), self.talk)
        self.assertEqual(got[0], [])

    def test_a_carried_mark_goes_with_its_evidence(self):
        def undo():
            journal = self.desk.root / "projects" / "rover" / "journal.md"
            journal.write_text(journal.read_text(encoding="utf-8").replace(FIXED, WIN), encoding="utf-8")
        self.assertEqual(self.settled_then(undo, self.fail_settled), ([], [JAMS]))

    def test_a_carried_mark_stays_while_its_release_is_held(self):
        self.add("note", IDEA, 1, project="appy")
        self.llm.settled["appy"] = f"SETTLED | {IDEA} | {BUILT}"
        t = self.threads()
        t.set_releases("jv1.2.0", notes_of("jv1.2.0", BUILT))
        self.run_pass(t)
        self.llm.settled["appy"] = th.LLMError("down")
        t.set_releases("jv1.3.0", notes_of("jv1.3.0", OTHER) + notes_of("jv1.2.0", BUILT))
        self.run_pass(t)
        self.assertEqual([x["line"] for x in t.settled()], [IDEA])
        t.set_releases("jv1.4.0", notes_of("jv1.4.0", OTHER))
        self.run_pass(t)
        self.assertEqual(t.settled(), [])

    def test_him_talking_keeps_the_old_ones(self):
        self.add("note", JAMS, 1)
        self.add("journal", FIXED, 2)
        self.llm.settled["rover"] = f"SETTLED | {JAMS} | {FIXED}"
        t = self.threads()
        self.run_pass(t)
        self.add("journal", AGAIN, 3)
        t.last_activity = lambda: self.now if len(self.llm.calls) > calls else 0.0
        calls = len(self.llm.calls)
        self.run_pass(t)
        self.assertEqual(len(self.llm.calls), calls + 1)
        self.assertEqual(len(t.settled()), 1)

    # -- the release notes ------------------------------------------------------------------

    def test_new_releases_are_read_at_the_next_pass_by_appys_projects_only(self):
        self.add("note", IDEA, 1, project="appy")
        self.add("note", JAMS, 1)
        self.add("journal", WIN, 1)
        t = self.threads()
        self.run_pass(t)
        self.assertFalse(t.run_once())
        self.llm.calls.clear()
        self.assertTrue(t.set_releases("jv1.2.0", notes_of("jv1.2.0", BUILT)))
        self.assertEqual(self.llm.calls, [])                       # not at once
        t = self.threads()                                         # not forgotten by a restart
        self.assertTrue(t.run_once())                              # due, 3 hours or not
        self.assertTrue(self.llm.asked("appy"))
        self.assertEqual(self.llm.asked("rover"), [])
        self.assertFalse(t.run_once())

    def test_releases_that_come_during_a_pass_get_another(self):
        self.add("note", IDEA, 1, project="appy")
        t = self.threads()
        chat = self.llm.chat

        def meanwhile(*args, **kwargs):
            t.set_releases("jv1.2.0", notes_of("jv1.2.0", BUILT))
            return chat(*args, **kwargs)
        self.llm.chat = meanwhile
        self.run_pass(t)
        self.assertTrue(t.run_once())
        self.assertFalse(t.run_once())

    def test_only_a_newer_version_is_taken(self):
        t = self.threads()
        self.assertTrue(t.set_releases("jv1.10.0", notes_of("jv1.10.0", BUILT)))
        self.assertFalse(t.set_releases("jv1.2.0", notes_of("jv1.2.0", OTHER)))
        self.assertFalse(t.set_releases("jv1.10.0", notes_of("jv1.10.0", OTHER)))
        self.assertFalse(self.threads().set_releases("jv1.9.0", notes_of("jv1.9.0", OTHER)))
        self.assertTrue(t.set_releases("jv1.11.0", notes_of("jv1.11.0", OTHER)))

    def test_bad_releases_are_not_taken(self):
        t = self.threads()
        for version, text in (("", notes_of("jv1.0.0", BUILT)), ("1.0.0", notes_of("jv1.0.0", BUILT)),
                              ("jv1.0.0", ""), ("jv1.0.0", "# What's new\n\nNothing yet.\n")):
            self.assertFalse(t.set_releases(version, text))

    def test_sections_above_the_version_are_dropped(self):
        t = self.threads()
        self.assertFalse(t.set_releases("jv1.1.0", notes_of("jv1.2.0", OTHER)))
        self.assertTrue(t.set_releases("jv1.1.0", notes_of("jv1.2.0", OTHER) + notes_of("jv1.1.0", BUILT)))
        self.add("note", IDEA, 1, project="appy")
        self.run_pass(t)
        asked = self.llm.asked("appy", th.SETTLED_PROMPT)[0]
        self.assertIn(BUILT, asked)
        self.assertNotIn(OTHER, asked)

    def test_a_first_line_too_long_doesnt_cost_the_rest(self):
        releases = [("jv1.2.0", ["x" * 200, OTHER]), ("jv1.1.0", [BUILT])]
        self.assertEqual(th._fit_releases(releases, 150), f"## jv1.2.0\n- {OTHER}\n")
        self.assertEqual(th._fit_releases(releases, 20), "")

    def test_an_endless_version_is_none(self):
        self.assertIsNone(th.parse_version("jv" + "1" * 5000))
        self.assertEqual(th.parse_releases(notes_of("jv" + "1" * 5000, BUILT)), [])

    def test_release_lines_are_bullets_unwrapped_newest_version_first(self):
        text = ("# What's new\n\nNewest first.\n\n## jv1.2.0\n- One line\n  wrapped here.\n- Two.\n\n"
                "## jv1.10.0\n- Newest.\n\n## Notes\n- not a release\n")
        self.assertEqual(th.parse_releases(text),
                         [("jv1.10.0", ["Newest."]), ("jv1.2.0", ["One line wrapped here.", "Two."])])

    def test_long_releases_keep_the_newest(self):
        text = "".join(notes_of(f"jv1.{n}.0", f"Change {n} " + "x" * 400) for n in range(60, 0, -1))
        t = self.threads()
        t.set_releases("jv1.60.0", text)
        self.add("note", IDEA, 1, project="appy")
        self.run_pass(t)
        asked = self.llm.asked("appy", th.SETTLED_PROMPT)[0]
        self.assertIn("Change 60 ", asked)
        self.assertNotIn("Change 1 ", asked)
        self.assertLessEqual(len(asked), th.RELEASES_CAP + 500)
        self.assertGreater(len(asked), th.RELEASES_CAP - 500)

    def test_the_projects_own_lines_come_before_the_releases(self):
        for n in range(1, 24):
            for part in "ab":  # 23 days, about 22,000 characters
                self.add("journal", f"Entry {n}{part} " + "y" * 465, n, project="appy")
        t = self.threads()
        t.set_releases("jv1.9.0", "".join(notes_of(f"jv1.{n}.0", f"Change {n} " + "x" * 400)
                                          for n in range(9, 0, -1)))
        self.run_pass(t)
        asked = self.llm.asked("appy", th.SETTLED_PROMPT)[0]
        self.assertLessEqual(len(asked), th.INPUT_CAP)
        self.assertIn("Entry 1a ", asked)
        self.assertIn("Change 9 ", asked)
        self.assertNotIn("Change 1 ", asked)

    def test_an_older_state_file_loads_and_its_projects_are_asked(self):
        self.add("note", JAMS, 1)
        self.add("journal", FIXED, 2)
        t = self.threads()
        self.run_pass(t)
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        text = th.project_input("rover", "", self.desk._file("rover", "notes"),
                                self.desk._file("rover", "journal"))
        old = {k: saved[k] for k in ("threads", "marks", "head", "ran_at")}
        old["hashes"] = {"rover": hashlib.sha1(text.encode("utf-8")).hexdigest()}  # as it was made then
        self.path.write_text(json.dumps(old), encoding="utf-8")
        self.llm.settled["rover"] = f"SETTLED | {JAMS} | {FIXED}"
        t = self.threads()
        self.assertEqual(t.settled(), [])
        self.run_pass(t)
        self.assertEqual(len(t.settled()), 1)


if __name__ == "__main__":
    unittest.main()
