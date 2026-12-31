"""Tests for the consolidator, its LLM client and its vault storage (runs on 3.9 too).

Don't import tests/fakes.py here: it uses `str | None` at runtime, which 3.9 rejects.
"""
from __future__ import annotations

import hashlib
import io
import subprocess
import json
import threading
import time
from contextlib import redirect_stdout
import tempfile
import unittest
from pathlib import Path

import httpx

from appy_memory.consolidator import (Consolidator, Rejected, Worker, correct, desk_adds, desk_texts,
                                     journal_news, rewrite, route)
from appy_memory.llm import LLM, LLMError
from appy_memory.vault import Vault


class LLMTests(unittest.TestCase):
    def make(self, handler) -> LLM:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://lm/v1")
        return LLM("http://lm/v1", "gemma", api_key="k", effort="low", http=http)  # reasons

    def test_llm_sends_json_schema_and_effort(self):
        seen = {}

        def handler(request: httpx.Request):
            seen["url"] = str(request.url)
            seen["auth"] = request.headers.get("authorization")
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json={"choices": [{"message": {"content": "{\"notes\":[]}"}}],
                                             "usage": {"total_tokens": 42}})

        text, tokens = self.make(handler).chat([{"role": "user", "content": "x"}], temperature=0.1,
                                               max_tokens=400, schema={"type": "object"})
        self.assertEqual((text, tokens), ('{"notes":[]}', 42))
        self.assertTrue(seen["url"].endswith("/v1/chat/completions"))
        self.assertEqual(seen["auth"], "Bearer k")
        body = seen["body"]
        self.assertEqual(body["model"], "gemma")
        # Forced JSON never reasons: with reasoning on, Gemma (LM Studio) loops inside the
        # JSON string until it runs out of tokens
        self.assertEqual(body["reasoning_effort"], "none")
        self.assertEqual((body["temperature"], body["max_tokens"]), (0.1, 400))
        self.assertEqual(body["response_format"]["type"], "json_schema")
        self.assertEqual(body["response_format"]["json_schema"]["schema"], {"type": "object"})

    def test_plain_request_has_no_response_format(self):
        seen = {}

        def handler(request):
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json={"choices": [{"message": {"content": "hi"}}]})

        self.assertEqual(self.make(handler).chat([], temperature=0.1, max_tokens=5), ("hi", 0))
        self.assertNotIn("response_format", seen["body"])
        # plain text (the rewrite) reasons at the configured effort, with room for it
        self.assertEqual(seen["body"]["reasoning_effort"], "low")
        self.assertEqual(seen["body"]["max_tokens"], 5 + 3000)

    def test_reasoning_gets_headroom_and_empty_output_fails(self):
        seen = []

        def handler(request):
            seen.append(json.loads(request.content))
            return httpx.Response(200, json={"choices": [{"message": {"content": ""},
                                                          "finish_reason": "length"}]})

        llm = self.make(handler)
        with self.assertRaises(LLMError):
            llm.chat([], temperature=0.1, max_tokens=400)
        self.assertEqual(seen[0]["max_tokens"], 400 + 3000)  # effort "low" reasons first
        llm.effort = "none"
        with self.assertRaises(LLMError):
            llm.chat([], temperature=0.1, max_tokens=400)
        self.assertEqual(seen[1]["max_tokens"], 400)

    def test_client_errors_are_bad_requests(self):
        from appy_memory.llm import BadRequest
        for status in (400, 404, 422):
            with self.subTest(status=status), self.assertRaises(BadRequest):
                self.make(lambda r, s=status: httpx.Response(s, text="context too long")).chat(
                    [], temperature=0.1, max_tokens=5)
        for status in (408, 429, 500, 503):  # worth retrying later: plain LLMError
            with self.subTest(status=status), self.assertRaises(LLMError) as ctx:
                self.make(lambda r, s=status: httpx.Response(s)).chat([], temperature=0.1, max_tokens=5)
            self.assertNotIsInstance(ctx.exception, BadRequest)

    def test_model_crash_is_not_a_bad_request(self):
        # LM Studio reports its own backend dying (seen live: Metal out of memory) as a 400.
        # It isn't the request's fault, so it's worth trying again later.
        from appy_memory.llm import BadRequest, ModelCrashed
        for body in (
            {"error": "Error in iterating prediction stream: Exception: Encountered fatal "
                      "exception in the backend generation thread: Traceback (most recent "
                      "call last): ... RuntimeError: [METAL] Command buffer execution failed: "
                      "Insufficient Memory (00000008:kIOGPUCommandBufferCallbackErrorOutOfMemory)."},
            {"error": "The model has crashed without additional information. (Exit code: null)"},
        ):
            with self.subTest(body=body["error"][:30]), self.assertRaises(ModelCrashed) as ctx:
                self.make(lambda r, b=body: httpx.Response(400, json=b)).chat(
                    [], temperature=0.1, max_tokens=5)
            self.assertNotIsInstance(ctx.exception, BadRequest)

    def test_route_and_rewrite_skip_bad_requests(self):
        from appy_memory.llm import BadRequest
        with self.assertRaises(Rejected):
            route(FakeLLM([BadRequest("400 context too long")]), "", "", [], "w", existing=set())
        with self.assertRaises(Rejected):
            rewrite(FakeLLM([BadRequest("400")]), "core", "", "Core", "w", [])

    def test_llm_errors(self):
        def boom(request):
            raise httpx.ConnectError("down")

        for handler in (lambda r: httpx.Response(500, text="oops"), boom,
                        lambda r: httpx.Response(200, json={"nope": 1}),
                        lambda r: httpx.Response(200, text="not json")):
            with self.subTest(handler=handler), self.assertRaises(LLMError):
                self.make(handler).chat([], temperature=0.1, max_tokens=5)


class VaultProposalTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.vault = Vault(self.root).open()

    def tearDown(self):
        self._tmp.cleanup()

    def test_note_text_and_hash(self):
        self.assertIsNone(self.vault.note_text("lab"))
        self.assertEqual(self.vault.note_hash("lab"), "")
        self.vault.remember("The printer is a Prusa.", "lab", "s1")
        text = self.vault.note_text("lab")
        self.assertEqual(self.vault.note_hash("lab"), hashlib.sha256(text.encode()).hexdigest())

    def test_save_proposal_merges_sessions(self):
        first = self.vault.save_proposal("lab", "Lab", "# Lab\n> g\n- a\n", "added a", "s1", 0)
        self.assertEqual(first["sessions"], ["s1"])
        second = self.vault.save_proposal("lab", "Lab", "# Lab\n> g\n- a\n- b\n", "added b", "s2", 1)
        self.assertEqual(second["sessions"], ["s1", "s2"])
        self.assertEqual(second["sources"], [["s1", 0], ["s2", 1]])
        self.assertEqual(second["created"], first["created"])
        self.assertEqual(second["new_text"], "# Lab\n> g\n- a\n- b\n")
        self.assertEqual(second["summary"], "added b")
        self.assertEqual(self.vault.proposal("lab"), second)
        self.assertEqual(json.loads((self.root / "pending" / "lab.json").read_text()), second)
        self.assertEqual([p["slug"] for p in self.vault.proposals()], ["lab"])

    def test_base_hash_is_the_note_the_proposal_was_first_built_on(self):
        self.assertEqual(self.vault.save_proposal("lab", "Lab", "x", "s", "s1", 0)["base_hash"], "")
        self.vault.remember("The printer is a Prusa.", "lab", "s1")
        # building on it later keeps the old base, so the change since reads as stale
        self.assertEqual(self.vault.save_proposal("lab", "Lab", "y", "s", "s1", 1)["base_hash"], "")
        (self.root / "pending" / "lab.json").unlink()
        self.assertEqual(self.vault.save_proposal("lab", "Lab", "z", "s", "s1", 2)["base_hash"],
                         self.vault.note_hash("lab"))

    def test_broken_proposal_file_is_ignored(self):
        (self.root / "pending" / "lab.json").write_text("{nope")
        self.assertIsNone(self.vault.proposal("lab"))
        self.assertEqual(self.vault.proposals(), [])

    def test_sessions_to_consolidate_skips_done(self):
        for sid in ("2026-11-27_001511", "2026-11-26_090000", "2026-11-27_001310"):
            self.vault.store_log(sid, b'{"type":"session_start"}\n')
        self.vault.set_session_state("2026-11-27_001310", windows=2, done_windows=2, done=True)
        self.vault.set_session_state("2026-11-27_001511", windows=3, done_windows=1, done=False)
        self.assertEqual(self.vault.sessions_to_consolidate(),
                         ["2026-11-26_090000", "2026-11-27_001511"])
        self.assertEqual(self.vault.session_state("2026-11-27_001511"),
                         {"windows": 3, "done_windows": 1, "done": False})
        self.assertEqual(self.vault.session_state("nope"),
                         {"windows": 0, "done_windows": 0, "done": False})

    def test_session_state_and_forgotten_share_state_json(self):
        self.vault.remember("Tudor lives in Sibiu.", None, "s1")
        self.vault.forget("core", "sibiu", "s1")
        self.vault.set_session_state("s1", windows=1, done_windows=1, done=True)
        self.assertEqual(self.vault.forgotten_lines(), ["- Tudor lives in Sibiu."])
        self.vault.remember("Tudor likes tea.", None, "s1")
        self.vault.forget("core", "tea", "s1")
        self.assertTrue(self.vault.session_state("s1")["done"])

    def test_gist_cut_at_word(self):
        fact = "The suit uses " + "very " * 30 + "strong actuators."
        self.vault.remember(fact, "suit", "s1")
        gist = self.vault.note_text("suit").splitlines()[1]
        self.assertTrue(gist.startswith("> The suit uses very"))
        self.assertTrue(gist.endswith("very…"))
        self.assertLessEqual(len(gist), 122)

    def test_open_adds_missing_gitignore_entries(self):
        (self.root / ".gitignore").write_text("logs/\npending/\n")
        Vault(self.root).open()
        lines = (self.root / ".gitignore").read_text().split()
        for entry in ("logs/", "pending/", "state.json", "settings.json", "memory/_index.md", "dumps/"):
            self.assertIn(entry, lines)
        self.assertEqual(len(lines), 6)


class NoteFormatPromptTests(unittest.TestCase):
    def test_description_must_be_specific(self):
        from appy_memory.consolidator import NOTE_FORMAT
        self.assertIn("key parts", NOTE_FORMAT)
        self.assertIn("Information regarding", NOTE_FORMAT)  # named as what not to write


class FakeLLM:
    """Stands in for LLM: replays scripted outputs and records every call."""

    def __init__(self, responses=()):
        self.responses = list(responses)
        self.calls = []

    def chat(self, messages, *, temperature, max_tokens, schema=None):
        self.calls.append({"messages": [dict(m) for m in messages], "temperature": temperature,
                           "max_tokens": max_tokens, "schema": schema})
        if not self.responses:
            raise AssertionError("FakeLLM ran out of responses")
        out = self.responses.pop(0)
        if isinstance(out, Exception):
            raise out
        return out, 100

    def prompt(self, i=-1) -> str:
        return "\n".join(m["content"] for m in self.calls[i]["messages"])


def routed(*notes) -> str:
    """route's answer: one "slug (Title): fact" line per (slug, new, title[, fact])."""
    lines = []
    for slug, _new, title, *fact in notes:
        fact = fact[0] if fact and fact[0] else f"A new fact about {title or slug}."
        lines.append(f"{slug} ({title}): {fact}" if title else f"{slug}: {fact}")
    return "\n".join(lines) or "NONE"


NOTE = "# Mark I suit\n> Iron Man style arm exoskeleton\n- The suit uses BLDC motors.\n"


class RouteRewriteTests(unittest.TestCase):
    def test_route_files_each_fact_under_a_note(self):
        llm = FakeLLM(["- core: Tudor's full name is Tudor-Ioan.\n"
                       "mark-i-suit: The suit gets a helmet HUD.\n"
                       "Bad Slug: dropped\n"
                       "`mark-i-suit`: The HUD shows text and a few gauges.\n"
                       "lumen (Lumen BI): Lumen uses DuckDB.\n"
                       "mark-i-suit: The suit gets a helmet HUD.\n"  # said twice
                       "extra-one: e\nextra-two: f\n"])
        with redirect_stdout(io.StringIO()) as out:
            notes, tokens = route(llm, "idx", "", [], "U: hi", existing={"mark-i-suit"})
        self.assertIn("dropped extra-one: e", out.getvalue())
        self.assertEqual(tokens, 100)
        self.assertEqual(notes, [
            {"slug": "core", "new": False, "title": "Core",
             "facts": ["Tudor's full name is Tudor-Ioan."], "fixes": []},
            {"slug": "mark-i-suit", "new": False, "title": "Mark i suit",
             "facts": ["The suit gets a helmet HUD.", "The HUD shows text and a few gauges."],
             "fixes": []},
            {"slug": "lumen", "new": True, "title": "Lumen BI", "facts": ["Lumen uses DuckDB."],
             "fixes": []},
        ])  # three notes at most: the rest is dropped, and logged

    def test_route_titles_a_new_note_from_its_slug(self):
        notes, _ = route(FakeLLM(["workbench-prints: Tudor is designing a magnifier clamp."]),
                         "", "", [], "w", existing=set())
        self.assertEqual((notes[0]["new"], notes[0]["title"]), (True, "Workbench prints"))

    def test_route_answers_in_plain_lines_not_json(self):
        # under LM Studio's JSON grammar Gemma looped inside a free-text field
        # ("wayte-1234567890: ..."), so route had no room to say which fact goes where
        llm = FakeLLM([routed()])
        route(llm, "idx-line", "- core fact", [], "U: window text", existing=set())
        call = llm.calls[0]
        self.assertIsNone(call.get("schema"))
        self.assertEqual(call["temperature"], 0.1)
        for text in ("idx-line", "- core fact", "U: window text", "NONE"):
            self.assertIn(text, llm.prompt())

    def test_route_prompt_counts_hypothetical_project_ideas(self):
        llm = FakeLLM([routed()])
        route(llm, "", "", [], "w", existing=set())
        self.assertIn("hypothetical", llm.prompt())
        self.assertIn("list it anyway", llm.prompt())  # the code drops what memory has

    def test_desk_texts_pull_the_text_of_desk_add_calls(self):
        window = ('U: the wrist servo is an MG996R\n'
                  '[21:01] A called desk_add({"kind": "spec", "text": "Wrist servo: MG996R", "project": "dummy"})\n'
                  '  -> {"id": "s-1"}\n'
                  '[21:02] A called desk({"query": "wrist servo: nothing"})\n'
                  '[21:03] A called desk_add({"kind": "task", "text": "Say \\"hi\\" to Dummy", "due": "20')
        self.assertEqual(desk_texts(window), ["Wrist servo: MG996R", "Say \"hi\" to Dummy"])
        # cut before the closing quote (a transcript before desk_add calls were kept whole):
        # what's there still counts
        cut = '[21:03] A called desk_add({"kind": "task", "text": "Print the clamp\\nand the arm…)'
        self.assertEqual(desk_texts(cut), ["Print the clamp\nand the arm"])
        self.assertEqual(desk_texts("U: hi"), [])

    def test_route_drops_facts_the_live_model_filed_in_the_desk(self):
        window = ('U: the wrist servo is an MG996R\n'
                  '[21:01] A called desk_add({"kind": "spec", "text": "Wrist servo: MG996R", "project": "dummy-tech"})')
        llm = FakeLLM(["dummy-tech: Dummy's wrist servo is an MG996R.\n"
                       "dummy-tech: Tudor wants Dummy to feel alive."])
        with redirect_stdout(io.StringIO()) as out:
            notes, _ = route(llm, "", "", [], window, existing={"dummy-tech"})
        self.assertEqual([n["facts"] for n in notes], [["Tudor wants Dummy to feel alive."]])
        self.assertIn("in the desk", out.getvalue())
        llm = FakeLLM(["dummy-tech: Dummy's wrist servo is an MG996R."])
        with redirect_stdout(io.StringIO()):
            self.assertEqual(route(llm, "", "", [], window, existing={"dummy-tech"})[0], [])

    def test_route_drops_a_spec_list_the_live_model_filed(self):
        # 2026-12-04: Tudor filed Fifi's 8 spec lines in one desk_add; the transcript cut the
        # call at 200 characters, desk_texts skipped it, and all 7 facts went to a proposal
        spec = ("Motors: 2x N20 motors\\nChassis: 2 casters on flexible arms for suspension\\n"
                "Microcontroller: Raspberry Pi Pico\\nSensors: 4x optical sensors (2 per encoder "
                "disc)\\nPower: 2S 18650 batteries with USB-C charging and BMS module\\nDriver: "
                "Motor driver module on powerboard\\nVoltage Regulation: Buck converter (8.4V to "
                "5.1V)\\nIMU: For position data")
        window = ('U: write down some specs\n'
                  '[10:12] A called desk_add({"kind":"spec","project":"fifi","text":"' + spec + '"})')
        facts = ["Fifi's chassis uses 2 casters on flexible arms for suspension.",
                 "Fifi uses 2 N20 motors.", "Fifi's microcontroller is a Raspberry Pi Pico.",
                 "Fifi uses 4 optical sensors, with 2 for each of the 2 encoder discs.",
                 "Fifi is powered by 2S 18650 batteries with USB-C charging and a BMS module.",
                 "Fifi's power setup includes a motor driver module on the powerboard and a buck "
                 "converter to step down from 8.4V to approximately 5.1V.",
                 "Fifi uses an IMU to read position data.",
                 "Tudor wants Fifi to map his room one day."]
        llm = FakeLLM(["".join(f"fifi: {f}\n" for f in facts)])
        with redirect_stdout(io.StringIO()):
            notes, _ = route(llm, "", "", [], window, existing={"fifi"})
        self.assertEqual([n["facts"] for n in notes], [["Tudor wants Fifi to map his room one day."]])

    def test_route_passes_specs_on_for_the_rewrite_to_leave_out(self):
        # dropping a whole fact for its value lost the idea with it ("the HUD will run on a
        # Pi Zero 2 W" lost the HUD): the rewrite keeps the idea and leaves the value out
        llm = FakeLLM(["mark-i-suit: The HUD runs on a Raspberry Pi Zero 2 W.\n"])
        notes, _ = route(llm, "", "", [], "w", existing={"mark-i-suit"})
        self.assertEqual(notes[0]["facts"], ["The HUD runs on a Raspberry Pi Zero 2 W."])

    def test_route_keeps_a_reason_or_an_idea_that_holds_a_value(self):
        # memory keeps ideas and the reasons for them, numbers and all
        facts = ["Tudor wants the suit under 5 kg so he can wear it all day.",
                 "Appy's memory stays Python 3.9 compatible because the Mac runs it.",
                 "Tudor got the idea for Dummy from a PS5 controller."]
        llm = FakeLLM(["".join(f"mark-i-suit: {f}\n" for f in facts)])
        notes, _ = route(llm, "", "", [], "w", existing={"mark-i-suit"})
        self.assertEqual(notes[0]["facts"], facts)

    def test_route_prompt_example_is_not_a_spec(self):
        llm = FakeLLM([routed()])
        route(llm, "", "", [], "w", existing=set())
        self.assertNotIn("KA3005P", llm.prompt())

    def test_route_none_and_garbage(self):
        self.assertEqual(route(FakeLLM(["NONE"]), "", "", [], "w", existing=set())[0], [])
        self.assertEqual(route(FakeLLM(["None."]), "", "", [], "w", existing=set())[0], [])
        with self.assertRaises(Rejected):
            route(FakeLLM(["I think the conversation is about music."]), "", "", [], "w",
                  existing=set())

    def test_prompts_carry_forgotten_lines(self):
        forgotten = ["- Tudor lives in Sibiu.", "- The PSU is a Riden."]
        r = FakeLLM([routed()])
        route(r, "", "", forgotten, "w", existing=set())
        w = FakeLLM(["- Tudor likes tea.\nSUMMARY: tea"])
        rewrite(w, "core", "", "Core", "w", forgotten)
        for llm in (r, w):
            for line in forgotten:
                self.assertIn(line, llm.prompt())

    def test_rewrite_new_note_ok(self):
        llm = FakeLLM(["# Lumen\n> Tudor's BI app\n- Lumen uses DuckDB.\n\nSUMMARY: new note for Lumen"])
        text, summary, _ = rewrite(llm, "lumen", None, "Lumen", "w", [], facts=["Lumen uses DuckDB."])
        self.assertEqual(text, "# Lumen\n> Tudor's BI app\n- Lumen uses DuckDB.\n")
        self.assertEqual(summary, "new note for Lumen")
        self.assertIn("- Lumen uses DuckDB.", llm.prompt())
        self.assertEqual((llm.calls[0]["temperature"], llm.calls[0]["max_tokens"]), (0.1, 1200))
        self.assertIsNone(llm.calls[0]["schema"])

    def test_rewrite_strips_fences_and_long_gist(self):
        llm = FakeLLM(["```markdown\n# Mark I suit\n> " + "g " * 80 + "\n- The suit uses BLDC motors.\n"
                       "- The HUD runs on a Pi Zero.\n```\nSUMMARY: added HUD"])
        text, summary, _ = rewrite(llm, "mark-i-suit", NOTE, "Mark I suit", "w", [])
        lines = text.splitlines()
        self.assertEqual(lines[0], "# Mark I suit")
        self.assertLessEqual(len(lines[1]), 122)
        self.assertEqual(lines[-1], "- The HUD runs on a Pi Zero.")
        self.assertEqual(summary, "added HUD")

    def test_rewrite_rejects_lost_title(self):
        llm = FakeLLM(["- The suit uses BLDC motors.\n- New fact.\nSUMMARY: x"])
        with self.assertRaises(Rejected) as ctx:
            rewrite(llm, "mark-i-suit", NOTE, "Mark I suit", "w", [])
        self.assertIn("title", ctx.exception.reason)

    def test_rewrite_rejects_renamed_title(self):
        llm = FakeLLM(["# Iron suit\n> g\n- The suit uses BLDC motors.\n- New.\nSUMMARY: x"])
        with self.assertRaises(Rejected):
            rewrite(llm, "mark-i-suit", NOTE, "Mark I suit", "w", [])

    def test_rewrite_accepts_title_case_fix(self):
        note = "# Mark i suit\n> g\n- The suit uses BLDC motors.\n"
        llm = FakeLLM(["# Mark I Suit\n> g\n- The suit uses BLDC motors.\n- New.\nSUMMARY: x"])
        text, _, _ = rewrite(llm, "mark-i-suit", note, "Mark i suit", "w", [])
        self.assertTrue(text.startswith("# Mark I Suit\n"))

    def test_rewrite_rejects_non_bullet_lines(self):
        llm = FakeLLM(["# Mark I suit\n> g\nThe suit has a new HUD now.\nSUMMARY: x"])
        with self.assertRaises(Rejected) as ctx:
            rewrite(llm, "mark-i-suit", NOTE, "Mark I suit", "w", [])
        self.assertIn("bullet", ctx.exception.reason)

    def test_rewrite_rejects_unchanged(self):
        llm = FakeLLM([NOTE.replace("motors.", "motors. ") + "SUMMARY: nothing new"])
        with self.assertRaises(Rejected) as ctx:
            rewrite(llm, "mark-i-suit", NOTE, "Mark I suit", "w", [])
        self.assertIn("no change", ctx.exception.reason)

    def test_rewrite_retries_once_when_too_long(self):
        long_note = "# Mark I suit\n> g\n" + "- A fact that takes room in the note.\n" * 80
        llm = FakeLLM([long_note + "SUMMARY: x", "# Mark I suit\n> g\n- Short.\nSUMMARY: y"])
        text, summary, tokens = rewrite(llm, "mark-i-suit", NOTE, "Mark I suit", "w", [])
        self.assertEqual((text, summary, tokens), ("# Mark I suit\n> g\n- Short.\n", "y", 200))
        self.assertIn("shorter", llm.calls[1]["messages"][-1]["content"])
        llm = FakeLLM([long_note + "SUMMARY: x", long_note + "SUMMARY: x"])
        with self.assertRaises(Rejected) as ctx:
            rewrite(llm, "mark-i-suit", NOTE, "Mark I suit", "w", [])
        self.assertIn("over cap", ctx.exception.reason)

    def test_rewrite_is_asked_once_to_leave_new_specs_out(self):
        # seen live: route filed only the HUD idea, the rewrite took the Pi Zero spec from the window
        llm = FakeLLM([NOTE + "- The suit gets a helmet HUD on a Raspberry Pi Zero 2 W with a 1.3 inch OLED.\n"
                       "SUMMARY: x",
                       NOTE + "- The suit gets a helmet HUD for gauges.\nSUMMARY: y"])
        text, summary, _ = rewrite(llm, "mark-i-suit", NOTE, "Mark I suit", "w", [],
                                   facts=["Tudor wants a helmet HUD."])
        self.assertEqual(text, NOTE + "- The suit gets a helmet HUD for gauges.\n")
        self.assertEqual(summary, "y")
        asked = llm.calls[1]["messages"][-1]["content"]
        self.assertIn("(Raspberry Pi Zero 2 W, 1.3)", asked)
        self.assertIn("- The suit gets a helmet HUD on a Raspberry Pi Zero 2 W with a 1.3 inch OLED.",
                      asked)

    def test_rewrite_drops_specs_it_keeps_putting_back(self):
        note = ("# Dummy tech\n> Tudor's robot arm: ESP32, MG996R servos\n"
                "- Dummy's servos are MG996Rs.\n")
        out = ("# Dummy tech\n> Tudor's robot arm: ESP32, MG996R servos, 20kg base servo\n"
               "- The wrist servo is an MG996R and the base uses a 20 kg servo.\n"
               "- Tudor wants Dummy to feel alive, like a pet.\n"
               "- Tudor wants it under 2 kg so he can carry it.\nSUMMARY: x")
        llm = FakeLLM([out, out])
        with redirect_stdout(io.StringIO()) as log:
            text, _, _ = rewrite(llm, "dummy-tech", note, "Dummy tech", "w", [],
                                 facts=["Tudor wants Dummy to feel alive, like a pet."])
        # (the old spec line the new one replaced stays out: specs live in the desk)
        self.assertEqual(text, "# Dummy tech\n> Tudor's robot arm: ESP32, MG996R servos\n"
                               "- Tudor wants Dummy to feel alive, like a pet.\n"
                               "- Tudor wants it under 2 kg so he can carry it.\n")
        self.assertIn("specs left to the desk", log.getvalue())

    def test_rewrite_keeps_values_the_note_already_had(self):
        note = "# Mark I suit\n> g\n- An STM32 runs the loops at 1 kHz.\n"
        llm = FakeLLM([note + "- The suit gets a HUD.\nSUMMARY: x"])
        text, _, _ = rewrite(llm, "mark-i-suit", note, "Mark I suit", "w", [])
        self.assertIn("1 kHz", text)
        self.assertEqual(len(llm.calls), 1)

    def test_core_rewrite_keeps_its_numbers(self):
        llm = FakeLLM(["- Tudor's laptop has 32 GB of RAM.\nSUMMARY: x"])
        text, _, _ = rewrite(llm, "core", None, "Core", "w", [])
        self.assertIn("32 GB", text)
        self.assertEqual(len(llm.calls), 1)

    def test_rewrite_core_has_no_header(self):
        llm = FakeLLM(["# Core\n- Tudor lives in Sibiu.\nSUMMARY: x"])
        with self.assertRaises(Rejected):
            rewrite(llm, "core", "", "Core", "w", [])
        llm = FakeLLM(["- Tudor lives in Sibiu.\n"])  # no SUMMARY line
        self.assertEqual(rewrite(llm, "core", "", "Core", "w", [])[:2],
                         ("- Tudor lives in Sibiu.\n", "updated core"))

    def test_dump_files_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            r, w = Path(tmp) / "r.txt", Path(tmp) / "w.txt"
            route(FakeLLM([routed()]), "", "", [], "WINDOW", existing=set(), dump=r)
            rewrite(FakeLLM(["- x\nSUMMARY: s"]), "core", "", "Core", "WINDOW", [], dump=w)
            for path in (r, w):
                text = path.read_text()
                self.assertIn("WINDOW", text)
                self.assertIn("--- output", text)


MUSIC = ('# Music\n> What Tudor plays and never wants\n'
         '- "Decadence" by Disturbed is one of Tudor\'s favorite songs.\n'
         '- Dislike: Tudor doesn\'t like "Slayer".\n')


class FocusTests(unittest.TestCase):
    """Seen live 2026-12-03: one window became three junk proposals. Every rewrite got the
    whole window and no topic (route's schema has no free-text field, so `why` is always
    empty): Dummy's notes took Appy's "jv" and the workbench prints, a new note took the
    Slayer dislike music already had, and music came back reworded ("Tudor's" -> "his")
    with "SUMMARY: No changes to the note."."""

    def test_the_prompt_names_the_note_s_topic_and_the_other_notes(self):
        llm = FakeLLM([NOTE + "- The HUD runs on a Pi Zero.\nSUMMARY: added HUD"])
        rewrite(llm, "mark-i-suit", NOTE, "Mark I suit", "w", [],
                about="Iron Man style arm exoskeleton",
                others=["music (Music): What Tudor plays and never wants"])
        prompt = llm.prompt()
        self.assertIn("This note is about: Iron Man style arm exoskeleton", prompt)
        self.assertIn("music (Music): What Tudor plays and never wants", prompt)
        self.assertIn("core note", prompt)  # facts about Tudor himself go there

    def test_the_prompt_lists_the_note_s_facts_to_add(self):
        llm = FakeLLM([NOTE + "- The HUD runs on a Pi Zero.\nSUMMARY: added HUD"])
        rewrite(llm, "mark-i-suit", NOTE, "Mark I suit", "w", [],
                facts=["The HUD runs on a Pi Zero.", "The HUD uses a small OLED."])
        prompt = llm.prompt()
        self.assertIn("- The HUD runs on a Pi Zero.\n- The HUD uses a small OLED.", prompt)
        self.assertIn("add only these", prompt)
        # 2026-12-03 replay: "jv stands for Jarvis Version" took "Appy is on jv4.1.3" with it
        self.assertIn("unless one of the new facts above changes", prompt)

    def test_an_old_fact_the_new_ones_don_t_replace_is_put_back(self):
        # replayed 2026-12-03: "jv stands for Jarvis Version" took "Appy is on jv4.1.3" with it
        note = ("# Appy tech\n> Appy's stack: Rust overlay, Python brain\n"
                "- Appy's overlay is written in Rust.\n- Appy is on version jv4.1.2.\n")
        llm = FakeLLM(["# Appy tech\n> Appy's stack: Rust overlay, Python brain\n"
                       "- Appy's overlay is written in Rust.\n"
                       "- The jv in Appy's version stands for Jarvis Version.\nSUMMARY: jv"])
        text, _, _ = rewrite(llm, "appy-tech", note, "Appy tech", "w", [],
                             facts=["The jv in Appy's version stands for Jarvis Version."])
        self.assertEqual(text.splitlines()[2:], [
            "- Appy's overlay is written in Rust.", "- Appy is on version jv4.1.2.",
            "- The jv in Appy's version stands for Jarvis Version."])

    def test_a_replaced_fact_stays_replaced(self):
        note = "# Bench\n> Tudor's lab bench\n- Tudor's bench PSU is a Riden.\n- The scope is a Rigol.\n"
        llm = FakeLLM(["# Bench\n> Tudor's lab bench\n- Tudor's bench PSU is a Korad.\n"
                       "- The scope is a Rigol.\nSUMMARY: Korad"])
        text, _, _ = rewrite(llm, "bench", note, "Bench", "w", [],
                             facts=["Tudor replaced his Riden bench PSU with a Korad."])
        self.assertNotIn("Riden", text)
        note = "# Mark I suit\n> g\n- The suit has 2 arms.\n"
        llm = FakeLLM(["# Mark I suit\n> g\n- The suit has 4 arms.\nSUMMARY: 4 arms"])
        text, _, _ = rewrite(llm, "mark-i-suit", note, "Mark I suit", "w", [],
                             facts=["The suit has 4 arms now."])
        self.assertNotIn("2 arms", text)

    def test_a_changed_spec_leaves_memory(self):
        # specs live in the desk: an old one memory still had doesn't stay once it changed
        note = "# Mark I suit\n> g\n- The suit uses 12 V motors.\n- The suit is for both arms.\n"
        out = "# Mark I suit\n> g\n- The suit uses 24 V motors.\n- The suit is for both arms.\nSUMMARY: 24 V"
        llm = FakeLLM([out, out])
        with redirect_stdout(io.StringIO()):
            text, _, _ = rewrite(llm, "mark-i-suit", note, "Mark I suit", "w", [],
                                 facts=["The suit's motors are 24 V now."])
        self.assertEqual(text, "# Mark I suit\n> g\n- The suit is for both arms.\n")

    def test_a_reworded_copy_is_rejected(self):
        llm = FakeLLM([MUSIC.replace("Tudor's favorite", "his favorite")
                       + "SUMMARY: No changes to the note."])
        with self.assertRaises(Rejected) as ctx:
            rewrite(llm, "music", MUSIC, "Music", "w", [])
        self.assertIn("rewording", ctx.exception.reason)

    def test_a_changed_number_is_a_real_change(self):
        note = "# Mark I suit\n> g\n- The suit has 2 arms.\n"
        llm = FakeLLM(["# Mark I suit\n> g\n- The suit has 4 arms.\nSUMMARY: 4 now"])
        text, _, _ = rewrite(llm, "mark-i-suit", note, "Mark I suit", "w", [])
        self.assertIn("4 arms", text)

    def test_a_new_line_another_note_already_has_is_dropped(self):
        llm = FakeLLM([NOTE + "- The HUD runs on a Pi Zero.\n"
                       "- Tudor doesn't like \"Slayer\".\nSUMMARY: added HUD"])
        text, _, _ = rewrite(llm, "mark-i-suit", NOTE, "Mark I suit", "w", [],
                             elsewhere=['- Dislike: Tudor doesn\'t like "Slayer".'])
        self.assertIn("Pi Zero", text)
        self.assertNotIn("Slayer", text)

    def test_a_rewrite_with_only_lines_from_elsewhere_is_rejected(self):
        llm = FakeLLM([NOTE + "- Tudor doesn't like Slayer.\nSUMMARY: added a dislike"])
        with self.assertRaises(Rejected) as ctx:
            rewrite(llm, "mark-i-suit", NOTE, "Mark I suit", "w", [],
                    elsewhere=['- Dislike: Tudor doesn\'t like "Slayer".'])
        self.assertIn("no change", ctx.exception.reason)

    def test_a_more_detailed_fact_than_another_note_s_is_kept(self):
        # Only a line that adds nothing to the other note's is a copy of it
        note = "# Dummy tech\n> Tudor's robot arm\n- Dummy uses a PCA9685 driver.\n"
        llm = FakeLLM([note + "- Dummy uses metal-gear servos for the joints.\nSUMMARY: servos"])
        text, _, _ = rewrite(llm, "dummy-tech", note, "Dummy tech", "w", [],
                             elsewhere=["- Dummy uses servos."])
        self.assertIn("metal-gear servos for the joints", text)

    def test_curly_apostrophes_match_straight_ones(self):
        llm = FakeLLM([NOTE + "- The HUD runs on a Pi Zero.\n"
                       "- Tudor doesn\u2019t like Slayer.\nSUMMARY: added HUD"])
        text, _, _ = rewrite(llm, "mark-i-suit", NOTE, "Mark I suit", "w", [],
                             elsewhere=['- Dislike: Tudor doesn\'t like "Slayer".'])
        self.assertNotIn("Slayer", text)

    def test_a_similar_fact_about_something_else_is_kept(self):
        note = "# Dummy tech\n> Tudor's robot arm\n- Dummy uses a PCA9685 driver.\n"
        llm = FakeLLM([note + "- Dummy uses hobby servos.\nSUMMARY: servos"])
        text, _, _ = rewrite(llm, "dummy-tech", note, "Dummy tech", "w", [],
                             elsewhere=["- Fifi uses hobby servos."])
        self.assertIn("Dummy uses hobby servos.", text)


def log_bytes(*turns, crashed=False) -> bytes:
    """A session log: each turn is (user text, assistant reply)."""
    events = [{"v": 1, "seq": 1, "ts": "2026-11-27T00:13:10+02:00", "type": "session_start"}]
    for user, reply in turns:
        events.append({"ts": "2026-11-27T00:14:00+02:00", "type": "user", "text": user})
        events.append({"ts": "2026-11-27T00:14:05+02:00", "type": "assistant", "text": reply})
    if not crashed:
        events.append({"ts": "2026-11-27T00:20:00+02:00", "type": "session_end", "reason": "quit"})
    return "".join(json.dumps(e) + "\n" for e in events).encode()


S1, S2 = "2026-11-27_001310", "2026-11-27_101500"
HUD = "# Mark i suit\n> The suit uses BLDC motors.\n- The suit uses BLDC motors.\n- The HUD runs on a Pi Zero.\n"


class RunBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.vault = Vault(self.root).open()
        self.vault.remember("The suit uses BLDC motors.", "mark-i-suit", "s0")
        self.llm = FakeLLM()
        self.now = [1000.0]
        self.slept = []
        self.activity = [0.0]

    def tearDown(self):
        self._tmp.cleanup()

    def consolidator(self, **kw) -> Consolidator:
        def sleep(seconds):
            self.slept.append(seconds)
            self.now[0] += seconds

        kw.setdefault("window_tokens", 5000)
        return Consolidator(self.vault, self.llm, threading.Lock(), clock=lambda: self.now[0],
                            sleep=sleep, last_activity=lambda: self.activity[0], **kw)

    def run_quietly(self, c=None):
        with redirect_stdout(io.StringIO()) as out:
            stats = (c or self.consolidator()).run_pending()
        return stats, out.getvalue()


class RunTests(RunBase):
    def test_small_talk_marks_done_without_proposals(self):
        self.vault.store_log(S1, log_bytes(("hey, how's it going?", "Fine, sir.")))
        self.llm.responses = [routed()]
        self.run_quietly()
        self.assertEqual(self.vault.proposals(), [])
        self.assertEqual(self.vault.session_state(S1), {"windows": 1, "done_windows": 1, "done": True})
        self.assertEqual(self.vault.sessions_to_consolidate(), [])

    def test_project_update_creates_one_proposal(self):
        before = self.vault.note_text("mark-i-suit")
        self.vault.store_log(S1, log_bytes(("the helmet HUD will run on a Pi Zero", "Nice.")))
        self.llm.responses = [routed(("mark-i-suit", False, "", "HUD hardware")), HUD + "SUMMARY: added the HUD"]
        stats, out = self.run_quietly()
        [item] = self.vault.proposals()
        self.assertEqual(item["slug"], "mark-i-suit")
        self.assertEqual(item["new_text"], HUD)
        self.assertEqual(item["summary"], "added the HUD")
        self.assertEqual(item["sessions"], [S1])
        self.assertEqual(item["sources"], [[S1, 0]])
        self.assertEqual(item["base_hash"], self.vault.note_hash("mark-i-suit"))
        self.assertEqual(item["title"], "Mark i suit")
        self.assertEqual(self.vault.note_text("mark-i-suit"), before)  # memory/ untouched
        self.assertIn("Pi Zero", self.llm.prompt(1))
        self.assertIn(before, self.llm.prompt(1))
        self.assertEqual(stats[0]["proposals"], 1)

    def test_second_session_builds_on_pending(self):
        self.vault.store_log(S1, log_bytes(("the helmet HUD will run on a Pi Zero", "ok")))
        self.vault.store_log(S2, log_bytes(("the HUD shows text and gauges", "ok")))
        both = HUD + "- The HUD shows text and gauges.\n"
        self.llm.responses = [routed(("mark-i-suit", False, "", "HUD")), HUD + "SUMMARY: a",
                              routed(("mark-i-suit", False, "", "OLED size")), both + "SUMMARY: b"]
        self.run_quietly()
        self.assertIn(HUD, self.llm.prompt(3))  # the second rewrite starts from the pending text
        [item] = self.vault.proposals()
        self.assertEqual(item["new_text"], both)
        self.assertEqual(item["sessions"], [S1, S2])

    def test_new_note_proposal(self):
        self.vault.store_log(S1, log_bytes(("my BI app Lumen uses DuckDB", "ok")))
        self.llm.responses = [routed(("lumen", True, "Lumen BI app", "stack")),
                              "# Lumen BI app\n> Tudor's BI app\n- Lumen uses DuckDB.\nSUMMARY: new"]
        self.run_quietly()
        [item] = self.vault.proposals()
        self.assertEqual((item["slug"], item["title"], item["base_hash"]), ("lumen", "Lumen BI app", ""))
        self.assertIn("(this is a new note)", self.llm.prompt(1))

    def test_long_session_one_proposal_over_windows(self):
        turns = [(f"suit detail number {i}: " + "x" * 300, "ok") for i in range(6)]
        self.vault.store_log(S1, log_bytes(*turns))
        texts = [HUD.replace("Pi Zero", f"Pi Zero rev {i}") for i in range(3)]
        self.llm.responses = []
        for t in texts:
            self.llm.responses += [routed(("mark-i-suit", False, "", "detail")), t + "SUMMARY: s"]
        stats, _ = self.run_quietly(self.consolidator(window_tokens=250))
        self.assertEqual(stats[0]["windows"], 3)
        [item] = self.vault.proposals()
        self.assertEqual(item["sources"], [[S1, 0], [S1, 1], [S1, 2]])
        self.assertEqual(item["new_text"], texts[-1])

    def test_crashed_session_processed(self):
        self.vault.store_log(S1, log_bytes(("hello", "hi"), crashed=True))
        self.llm.responses = [routed()]
        self.run_quietly()
        self.assertTrue(self.vault.session_state(S1)["done"])

    def test_empty_session_is_done_without_llm(self):
        self.vault.store_log(S1, b'{"type":"session_start"}\n{"type":"session_end"}\n')
        self.run_quietly()
        self.assertEqual(self.llm.calls, [])
        self.assertEqual(self.vault.session_state(S1), {"windows": 0, "done_windows": 0, "done": True})

    def test_activity_pauses_before_llm_calls(self):
        self.vault.store_log(S1, log_bytes(("hello", "hi")))
        self.activity[0] = self.now[0] - 30  # a turn started 30 s ago
        self.llm.responses = [routed()]
        self.run_quietly(self.consolidator(idle_seconds=120))
        self.assertGreaterEqual(sum(self.slept), 90)
        self.assertTrue(all(s <= 10 for s in self.slept))
        self.assertEqual(len(self.llm.calls), 1)

    def test_llm_error_resumes_at_same_window(self):
        turns = [(f"suit detail {i}: " + "x" * 300, "ok") for i in range(4)]
        self.vault.store_log(S1, log_bytes(*turns))
        self.llm.responses = [routed(), LLMError("connection refused")]
        with self.assertRaises(LLMError), redirect_stdout(io.StringIO()):
            self.consolidator(window_tokens=250).run_pending()
        self.assertEqual(self.vault.session_state(S1), {"windows": 2, "done_windows": 1, "done": False})
        self.llm.responses = [routed()]
        self.run_quietly(self.consolidator(window_tokens=250))
        self.assertEqual(len(self.llm.calls), 3)  # window 0 isn't routed again
        self.assertTrue(self.vault.session_state(S1)["done"])

    def test_rejected_rewrite_does_not_block_session(self):
        self.vault.store_log(S1, log_bytes(("the HUD uses a Pi Zero", "ok")))
        self.llm.responses = [routed(("mark-i-suit", False, "", "HUD")), "not a note at all"]
        stats, out = self.run_quietly()
        self.assertEqual(self.vault.proposals(), [])
        self.assertTrue(self.vault.session_state(S1)["done"])
        self.assertIn("rejected", out)
        self.assertEqual(len(stats[0]["rejected"]), 1)

    def test_note_changed_during_call_retries_rewrite(self):
        self.vault.store_log(S1, log_bytes(("the HUD uses a Pi Zero", "ok")))
        vault = self.vault

        class Racing(FakeLLM):
            def chat(inner, messages, **kw):
                if len(inner.calls) == 1:  # while the first rewrite runs, the user remembers a fact
                    vault.remember("The suit has a 6S LiPo.", "mark-i-suit", "live")
                return FakeLLM.chat(inner, messages, **kw)

        self.llm = Racing([routed(("mark-i-suit", False, "", "HUD")), HUD + "SUMMARY: a",
                           HUD + "- The suit has a 6S LiPo.\nSUMMARY: b"])
        self.run_quietly()
        self.assertIn("6S LiPo", self.llm.prompt(2))  # redone against the changed note
        [item] = self.vault.proposals()
        self.assertEqual(item["summary"], "b")
        self.assertEqual(item["base_hash"], self.vault.note_hash("mark-i-suit"))

    def test_building_on_pending_keeps_its_base_hash(self):
        # review #1: a remember between two sessions must leave the proposal stale
        self.vault.store_log(S1, log_bytes(("the helmet HUD will run on a Pi Zero", "ok")))
        self.llm.responses = [routed(("mark-i-suit", False, "", "")), HUD + "SUMMARY: a"]
        self.run_quietly()
        first_base = self.vault.proposal("mark-i-suit")["base_hash"]
        self.vault.remember("The DMM is a Fluke 87V.", "mark-i-suit", "live")
        self.vault.store_log(S2, log_bytes(("the HUD shows text and gauges", "ok")))
        self.llm.responses = [routed(("mark-i-suit", False, "", "")),
                              HUD + "- The HUD shows text and gauges.\nSUMMARY: b"]
        self.run_quietly()
        item = self.vault.proposal("mark-i-suit")
        self.assertEqual(item["base_hash"], first_base)
        self.assertNotEqual(item["base_hash"], self.vault.note_hash("mark-i-suit"))

    def test_forget_during_run_reaches_the_rewrite(self):
        # review #2: forgotten lines are re-read right before each rewrite
        self.vault.remember("The PSU is a Riden.", "mark-i-suit", "s0")
        self.vault.store_log(S1, log_bytes(("the HUD uses a Pi Zero", "ok")))
        vault = self.vault

        class ForgetsDuringRoute(FakeLLM):
            def chat(inner, messages, **kw):
                out = FakeLLM.chat(inner, messages, **kw)
                if len(inner.calls) == 1:
                    vault.forget("mark-i-suit", "riden", "live")
                return out

        self.llm = ForgetsDuringRoute([routed(("mark-i-suit", False, "", "")), HUD + "SUMMARY: a"])
        self.run_quietly()
        self.assertIn("- The PSU is a Riden.", self.llm.prompt(1).split("CURRENT NOTE")[0])

    def test_note_deleted_during_run_is_not_recreated(self):
        self.vault.store_log(S1, log_bytes(("the HUD uses a Pi Zero", "ok")))
        vault = self.vault

        class DeletesDuringRoute(FakeLLM):
            def chat(inner, messages, **kw):
                out = FakeLLM.chat(inner, messages, **kw)
                if len(inner.calls) == 1:  # forgetting the only fact deletes the note
                    vault.forget("mark-i-suit", "bldc", "live")
                return out

        self.llm = DeletesDuringRoute([routed(("mark-i-suit", False, "", ""))])
        stats, _ = self.run_quietly()
        self.assertEqual(self.vault.proposals(), [])
        self.assertEqual(len(self.llm.calls), 1)
        self.assertIn("deleted", stats[0]["rejected"][0])

    def test_window_that_keeps_crashing_is_skipped(self):
        # review #3: a bug (not an LLM outage) in one window must not block every session
        self.vault.store_log(S1, log_bytes(("hello", "hi")))
        self.vault.store_log(S2, log_bytes(("hello again", "hi")))
        c = self.consolidator()
        real = c._window
        calls = []

        def broken(sid, k, window, stats):
            calls.append(sid)
            if sid == S1:
                raise RuntimeError("a bug")
            return real(sid, k, window, stats)

        c._window = broken
        self.llm.responses = [routed()]
        stats, out = self.run_quietly(c)
        self.assertTrue(self.vault.session_state(S1)["done"])
        self.assertTrue(self.vault.session_state(S2)["done"])
        self.assertIn("RuntimeError", out)

    def test_stats_line_printed(self):
        self.vault.store_log(S1, log_bytes(("the HUD uses a Pi Zero", "ok")))
        self.llm.responses = [routed(("mark-i-suit", False, "", "HUD")), HUD + "SUMMARY: a"]
        _, out = self.run_quietly()
        self.assertRegex(out, r"\[consolidator\] 2026-11-27_001310: 1 windows?, routed \[mark-i-suit\], "
                              r"1 proposals?, 0 rejected, 200 tokens, [0-9.]+ s")

    def test_dumps_written_per_window(self):
        self.vault.store_log(S1, log_bytes(("the HUD uses a Pi Zero", "ok")))
        self.llm.responses = [routed(("mark-i-suit", False, "", "HUD")), HUD + "SUMMARY: a"]
        self.run_quietly(self.consolidator(dump_dir=self.root / "dumps"))
        names = sorted(p.name for p in (self.root / "dumps").iterdir())
        self.assertEqual(names, [f"{S1}-w0-rewrite-mark-i-suit.txt", f"{S1}-w0-route.txt"])


class ModelCrashTests(RunBase):
    def crash(self, message="HTTP 400: [METAL] Command buffer execution failed: Insufficient Memory"):
        from appy_memory.llm import ModelCrashed
        return ModelCrashed(message)

    def test_crash_leaves_the_window_for_later(self):
        self.vault.store_log(S1, log_bytes(("hey, how's it going?", "Fine, sir.")))
        self.llm.responses = [self.crash()]
        c = self.consolidator()
        with self.assertRaises(LLMError), redirect_stdout(io.StringIO()):
            c.run_pending()
        self.assertEqual(self.vault.sessions_to_consolidate(), [S1])  # not marked done
        self.llm.responses = [routed()]
        self.run_quietly(c)
        self.assertEqual(self.vault.sessions_to_consolidate(), [])

    def test_window_that_keeps_crashing_the_model_is_skipped(self):
        # A window that crashes the model every time mustn't block every later session
        self.vault.store_log(S1, log_bytes(("hey, how's it going?", "Fine, sir.")))
        self.vault.store_log(S2, log_bytes(("all good", "ok")))
        c = self.consolidator()
        for _ in range(2):
            self.llm.responses = [self.crash()]
            with self.assertRaises(LLMError), redirect_stdout(io.StringIO()):
                c.run_pending()
        self.llm.responses = [self.crash(), routed()]
        stats, out = self.run_quietly(c)
        self.assertEqual(self.vault.sessions_to_consolidate(), [])
        self.assertIn("crashed the model 3 times", stats[0]["rejected"][0])
        self.assertEqual(stats[1]["rejected"], [])


    def test_the_crash_report_after_a_crash_never_skips_a_window(self):
        # "The model has crashed" is what LM Studio says on the request after one died,
        # which may have been live chat's: like unreachable, it's retried without a count
        self.vault.store_log(S1, log_bytes(("hey, how's it going?", "Fine, sir.")))
        c = self.consolidator()
        for _ in range(4):
            self.llm.responses = [self.crash("HTTP 400: The model has crashed without additional "
                                             "information. (Exit code: null)")]
            with self.assertRaises(LLMError), redirect_stdout(io.StringIO()):
                c.run_pending()
        self.assertEqual(self.vault.sessions_to_consolidate(), [S1])

    def test_a_stale_proposal_redo_that_keeps_crashing_skips_that_source(self):
        # review: the redo runs before every session, so a source that always crashes the
        # model mustn't hold everything up either
        RefreshTests.stale_proposal(self)
        c = self.consolidator()
        for _ in range(2):
            self.llm.responses = [self.crash()]
            with self.assertRaises(LLMError), redirect_stdout(io.StringIO()):
                c.refresh("mark-i-suit")
        self.llm.responses = [self.crash()]
        with redirect_stdout(io.StringIO()):
            self.assertEqual(c.refresh("mark-i-suit"), "deleted")  # nothing new was left


class WorkerTests(unittest.TestCase):
    def test_runs_on_kick_and_survives_errors(self):
        runs = []
        done = threading.Event()

        class Stub:
            def run_pending(self):
                runs.append(1)
                if len(runs) == 1:
                    raise LLMError("LM Studio is down")
                if len(runs) == 2:
                    raise RuntimeError("a bug")
                done.set()
                return []

        worker = Worker(Stub(), retry_seconds=0.05)
        with redirect_stdout(io.StringIO()) as out:
            worker.start()
            worker.kick()
            self.assertTrue(done.wait(3))
            worker.stop()
        self.assertEqual(len(runs), 3)  # retried after each failure without a new kick
        self.assertIn("LLM unavailable", out.getvalue())
        self.assertIn("crashed", out.getvalue())


class RefreshTests(RunBase):
    """A stale proposal (its note changed before review) is redone from its sources."""

    def stale_proposal(self):
        self.vault.store_log(S1, log_bytes(("the helmet HUD will run on a Pi Zero", "ok")))
        self.llm.responses = [routed(("mark-i-suit", False, "", "")), HUD + "SUMMARY: a"]
        self.run_quietly()
        self.vault.remember("The suit has a 6S LiPo.", "mark-i-suit", "live")
        self.vault.mark_stale("mark-i-suit")

    def test_refresh_rewrites_sources_against_current(self):
        self.stale_proposal()
        current = self.vault.note_text("mark-i-suit")
        redone = current + "- The HUD runs on a Pi Zero.\n"
        self.llm.responses = [redone + "SUMMARY: added the HUD again"]
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.consolidator().refresh("mark-i-suit"), "updated")
        self.assertIn("6S LiPo", self.llm.prompt(-1))  # rewritten against the current note
        self.assertIn("Pi Zero", self.llm.prompt(-1))  # with the source window
        item = self.vault.proposal("mark-i-suit")
        self.assertEqual(item["new_text"], redone)
        self.assertFalse(item.get("stale"))
        self.assertEqual(item["base_hash"], self.vault.note_hash("mark-i-suit"))
        self.assertEqual(item["sessions"], [S1])

    def test_a_redo_adds_the_facts_the_window_had_for_the_note(self):
        self.vault.store_log(S1, log_bytes(("the helmet HUD will show a few gauges", "ok")))
        self.llm.responses = [routed(("mark-i-suit", False, "", "The HUD shows a few gauges.")),
                              HUD.replace("runs on a Pi Zero", "shows a few gauges") + "SUMMARY: a"]
        self.run_quietly()
        self.assertEqual(self.vault.proposal("mark-i-suit")["facts"],
                         {f"{S1}/0": ["The HUD shows a few gauges."]})
        self.vault.remember("The suit has a 6S LiPo.", "mark-i-suit", "live")
        self.vault.mark_stale("mark-i-suit")
        self.llm.responses = [self.vault.note_text("mark-i-suit")
                              + "- The HUD shows a few gauges.\nSUMMARY: r"]
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.consolidator().refresh("mark-i-suit"), "updated")
        self.assertIn("add only these", self.llm.prompt(-1))
        self.assertIn("- The HUD shows a few gauges.", self.llm.prompt(-1))
        self.assertIn("facts", self.vault.proposal("mark-i-suit"))  # kept for the next redo

    def test_refresh_cuts_the_log_as_the_proposal_was_cut(self):
        # review: the window size changed (5000 -> 2500); a proposal's sources are window
        # numbers, so a redo has to cut the log the same way or it reads the wrong stretch
        turns = [(f"suit detail number {i}: " + "x" * 300, "ok") for i in range(6)]
        self.vault.store_log(S1, log_bytes(*turns))
        self.llm.responses = [routed(), routed(("mark-i-suit", False, "", "detail")),
                              HUD + "SUMMARY: s", routed()]
        self.run_quietly(self.consolidator(window_tokens=250))
        self.assertEqual(self.vault.proposal("mark-i-suit")["sources"], [[S1, 1]])
        self.vault.remember("The suit has a 6S LiPo.", "mark-i-suit", "live")
        self.vault.mark_stale("mark-i-suit")
        self.llm.responses = [self.vault.note_text("mark-i-suit") + HUD.splitlines()[-1] + "\nSUMMARY: r"]
        with redirect_stdout(io.StringIO()):
            self.consolidator(window_tokens=2500).refresh("mark-i-suit")
        redo = self.llm.prompt(-1)
        self.assertIn("suit detail number 2", redo)
        self.assertNotIn("suit detail number 0", redo)

    def test_refresh_deletes_when_nothing_new(self):
        self.stale_proposal()
        self.llm.responses = [self.vault.note_text("mark-i-suit") + "SUMMARY: nothing"]
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.consolidator().refresh("mark-i-suit"), "deleted")
        self.assertIsNone(self.vault.proposal("mark-i-suit"))

    def test_refresh_does_not_bring_back_a_denied_proposal(self):
        self.stale_proposal()
        vault = self.vault

        class DeniesDuringRewrite(FakeLLM):
            def chat(inner, messages, **kw):
                vault.delete_proposal("mark-i-suit")  # Tudor denies it meanwhile
                return FakeLLM.chat(inner, messages, **kw)

        self.llm = DeniesDuringRewrite([self.vault.note_text("mark-i-suit") + "- new\nSUMMARY: x"])
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.consolidator().refresh("mark-i-suit"), "missing")
        self.assertIsNone(self.vault.proposal("mark-i-suit"))

    def test_refresh_of_a_proposal_put_back_by_undo_keeps_it(self):
        # Undo of an approval puts the proposal back without sources (no window to redo)
        self.vault.save_proposal("mark-i-suit", "Mark i suit", HUD, "added the HUD", S1, 0)
        self.vault.apply_note("mark-i-suit", HUD, "memory: added the HUD [approved]",
                              f"sessions={S1}")
        self.vault.undo()
        self.assertEqual(self.vault.proposal("mark-i-suit")["sources"], [])
        self.vault.remember("The suit has a 6S LiPo.", "mark-i-suit", "live")
        self.vault.mark_stale("mark-i-suit")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.consolidator().refresh("mark-i-suit"), "updated")
        self.assertEqual(self.llm.calls, [])  # merged in code, not rewritten
        item = self.vault.proposal("mark-i-suit")
        self.assertEqual(item["new_text"], HUD + "- The suit has a 6S LiPo.\n")
        self.assertEqual((item["summary"], item["sessions"]), ("added the HUD", [S1]))
        self.assertFalse(item.get("stale"))
        self.assertEqual(item["base_hash"], self.vault.note_hash("mark-i-suit"))

    def test_stale_slugs_lists_stale_proposals(self):
        self.stale_proposal()
        self.assertEqual(self.consolidator().stale_slugs(), ["mark-i-suit"])

    def test_refresh_missing(self):
        self.assertEqual(self.consolidator().refresh("mark-i-suit"), "missing")

    def test_worker_runs_queued_refreshes(self):
        done = threading.Event()
        seen = []

        class Stub:
            def refresh(self, slug):
                seen.append(slug)
                return "updated"

            def run_pending(self):
                done.set()
                return []

        worker = Worker(Stub(), retry_seconds=0.05)
        worker.start()
        worker.refresh("bench")
        self.assertTrue(done.wait(3))
        worker.stop()
        self.assertEqual(seen, ["bench"])

    def test_still_stale_refresh_is_requeued_and_startup_queues_stale(self):
        results = ["stale", "stale", "updated"]
        seen = []
        done = threading.Event()

        class Stub:
            def stale_slugs(self):
                return ["bench"]

            def refresh(self, slug):
                seen.append(slug)
                return results.pop(0)

            def run_pending(self):
                if not results:
                    done.set()
                return []

        worker = Worker(Stub(), retry_seconds=0.05)
        with redirect_stdout(io.StringIO()):
            worker.start()  # queues the stale proposal left by an earlier run
            self.assertTrue(done.wait(3))
            worker.stop()
        self.assertEqual(seen, ["bench", "bench", "bench"])

    def test_crashing_refresh_is_dropped(self):
        done = threading.Event()

        class Stub:
            def stale_slugs(self):
                return []

            def refresh(self, slug):
                raise RuntimeError("a bug")

            def run_pending(self):
                done.set()
                return []

        worker = Worker(Stub(), retry_seconds=60)
        with redirect_stdout(io.StringIO()) as out:
            worker.start()
            worker.refresh("bench")
            self.assertTrue(done.wait(3))  # the queue moves on
            worker.stop()
        self.assertIn("refresh bench crashed", out.getvalue())


class AutoApproveRunTests(RunBase):
    def test_auto_approve_commits_new_proposals(self):
        self.vault.set_settings(auto_approve=True)
        self.vault.store_log(S1, log_bytes(("the helmet HUD will run on a Pi Zero", "Nice.")))
        self.llm.responses = [routed(("mark-i-suit", False, "", "HUD")), HUD + "SUMMARY: added the HUD"]
        self.run_quietly()
        self.assertEqual(self.vault.proposals(), [])
        self.assertEqual(self.vault.note_text("mark-i-suit"), HUD)
        log = subprocess.run(["git", "log", "-1", "--format=%s"], cwd=self.root,
                             capture_output=True, text=True).stdout.strip()
        self.assertEqual(log, "memory: added the HUD [auto]")

    def test_auto_approve_commits_a_refreshed_proposal(self):
        self.vault.store_log(S1, log_bytes(("the helmet HUD will run on a Pi Zero", "ok")))
        self.llm.responses = [routed(("mark-i-suit", False, "", "")), HUD + "SUMMARY: a"]
        self.run_quietly()
        self.vault.remember("The suit has a 6S LiPo.", "mark-i-suit", "live")
        self.vault.mark_stale("mark-i-suit")
        self.vault.set_settings(auto_approve=True)
        redone = self.vault.note_text("mark-i-suit") + "- The HUD runs on a Pi Zero.\n"
        self.llm.responses = [redone + "SUMMARY: added the HUD again"]
        with redirect_stdout(io.StringIO()):
            self.consolidator().refresh("mark-i-suit")
        self.assertIsNone(self.vault.proposal("mark-i-suit"))
        self.assertEqual(self.vault.note_text("mark-i-suit"), redone)

class FocusRunTests(RunBase):
    def test_a_fact_the_memory_has_is_dropped_before_any_rewrite(self):
        # 2026-12-02: the Slayer dislike (already saved by music_dislike) sent music to a
        # rewrite, and "jv = Jarvis Version" went nowhere
        self.vault.remember('Dislike: Tudor doesn\'t like "Slayer".', "music", "s0")
        self.vault.store_log(S1, log_bytes(("don't like slayer. and jv means jarvis version", "Ha.")))
        self.llm.responses = [
            "music: Tudor doesn't like Slayer.\n"
            "appy-tech (Appy tech): The jv in Appy's version names stands for Jarvis Version.",
            "# Appy tech\n> Appy's tech\n- The jv in Appy's version names stands for Jarvis "
            "Version.\nSUMMARY: jv",
        ]
        self.run_quietly()
        self.assertEqual(len(self.llm.calls), 2)  # route + appy-tech; music never rewritten
        self.assertIn("- The jv in Appy's version names stands for Jarvis Version.", self.llm.prompt(1))
        self.assertEqual([p["slug"] for p in self.vault.proposals()], ["appy-tech"])

    def test_each_rewrite_knows_its_topic_the_other_notes_and_what_they_hold(self):
        self.vault.remember('Dislike: Tudor doesn\'t like "Slayer".', "music", "s0")
        self.vault.store_log(S1, log_bytes(("the HUD runs on a Pi Zero. and i hate slayer", "Noted.")))
        self.llm.responses = [
            routed(("mark-i-suit", False, "Mark I suit"), ("workbench-prints", True, "Workbench prints")),
            HUD + "- Tudor doesn't like \"Slayer\".\nSUMMARY: added the HUD",
            "# Workbench prints\n> Tudor's 3D-printed workbench parts\n- A clamp is planned.\nSUMMARY: new",
        ]
        self.run_quietly()
        suit, prints = self.llm.prompt(1), self.llm.prompt(2)
        self.assertIn("- workbench-prints \u2014 Workbench prints\n", suit)
        self.assertIn("- mark-i-suit \u2014 Mark i suit: The suit uses BLDC motors.\n", prints)
        # its title and gist, without a doubled full stop
        self.assertIn("This note is about: Mark i suit: The suit uses BLDC motors. Only", suit)
        item = next(p for p in self.vault.proposals() if p["slug"] == "mark-i-suit")
        self.assertNotIn("Slayer", item["new_text"])  # music already has it
        self.assertIn("Pi Zero", item["new_text"])


def filed(kind: str, text: str) -> str:
    return f'[21:01] A called desk_add({{"kind": "{kind}", "project": "rover", "text": "{text}"}})'


ROVER = ("# Rover\n> Tudor's plant watering robot\n- The rover has four wheels.\n"
         "- The pump is finished.\n- The rover drives.\n- Its tank is an old Jam jar\n")
BROKEN = "The rover's pump is broken."


class CorrectionRouteTests(unittest.TestCase):
    """A fact filed in a project's journal may correct what memory says, never add to it."""

    def route(self, answer, window, existing=("rover",)):
        with redirect_stdout(io.StringIO()):
            return route(FakeLLM([answer]), "", "", [], window, existing=set(existing))[0]

    def test_desk_adds_name_the_kind(self):
        window = (filed("journal", "Pump is broken.") + "\n" + filed("spec", "Tank: 1 l") + "\n"
                  '[21:02] A called desk_add({"text": "No \\"kind\\": \\"journal\\" here')
        self.assertEqual(desk_adds(window), [
            ("journal", "Pump is broken."), ("spec", "Tank: 1 l"),
            ("", 'No "kind": "journal" here')])
        self.assertEqual(desk_texts(window), [t for _, t in desk_adds(window)])

    def test_journal_news_is_a_correction_for_a_note_that_exists(self):
        window = filed("journal", "Pump is broken; ordered another.")
        notes = self.route(f"rover: {BROKEN}\nrover: {BROKEN}", window)
        self.assertEqual(notes, [{"slug": "rover", "new": False, "title": "Rover",
                                  "facts": [], "fixes": [BROKEN]}])
        self.assertEqual(self.route(f"rover: {BROKEN}", window, existing=()), [])
        # nor does it come along with the facts that make a new note
        notes = self.route(f"rover: {BROKEN}\nrover: Tudor named it after a dog.", window,
                           existing=())
        self.assertEqual((notes[0]["new"], notes[0]["fixes"]), (True, []))

    def test_other_kinds_are_dropped(self):
        journal = filed("journal", "Pump is broken; ordered another.")
        for kind in ("spec", "task", "reminder", "note"):
            other = filed(kind, "Pump is broken; ordered another.")
            for window in (other, journal + "\n" + other, other + "\n" + journal):
                with self.subTest(kind=kind, window=window):
                    self.assertEqual(self.route(f"rover: {BROKEN}", window), [])

    def test_facts_come_before_corrections_when_there_are_too_many_notes(self):
        answer = (f"rover: {BROKEN}\na: Alpha is a kite.\nb: Beta is a boat.\n"
                  "c: Gamma is a drum.\n")
        window = filed("journal", "Pump is broken; ordered another.")
        self.assertEqual([n["slug"] for n in self.route(answer, window)], ["a", "b", "c"])
        notes = self.route(answer.replace("c: Gamma is a drum.\n", ""), window)
        self.assertEqual([n["slug"] for n in notes], ["a", "b", "rover"])


def result(**data) -> str:
    return "\n  -> " + json.dumps(data)


def journaled(text: str) -> str:
    """A journal entry the desk took."""
    return filed("journal", text) + result(id=None, kind="journal", project="rover")


class JournalNewsTests(unittest.TestCase):
    """What was filed in a journal reaches its note by code, whatever route answers."""
    NEWS = "Pump is broken; ordered another."

    def news(self, *lines, existing=("rover", "smart-board", "general")):
        return journal_news("\n".join(lines), set(existing))

    def test_journal_news_goes_to_its_project_s_note(self):
        self.assertEqual(self.news("[21:00] U: hi", journaled(self.NEWS)), {"rover": [self.NEWS]})
        self.assertEqual(self.news("[21:00] U: hi"), {})
        self.assertEqual(self.news(journaled(self.NEWS), existing=("other",)), {})

    def test_a_ticked_task_is_news_to_its_project_s_note(self):
        def tick(action, text, **answer):
            word = {"done": "Done", "undone": "Reopened"}[action]
            return ('[21:01] A called desk({"action":"%s","query":"clamp"})' % action
                    + result(ok=True, **answer, summary=f"{word}: {text}"))
        done = 'Tudor finished this task: "Reprint the clamp"'
        self.assertEqual(self.news(tick("done", "Reprint the clamp", project="rover")), {"rover": [done]})
        self.assertEqual(self.news(tick("done", "Reprint the clamp")), {})  # no project, or an older Appy
        self.assertEqual(self.news(tick("done", "Reprint the clamp", project="rover"),
                                   tick("undone", "Reprint the clamp", project="rover")), {})
        self.assertEqual(self.news(journaled(self.NEWS), tick("done", "Reprint the clamp", project="rover")),
                         {"rover": [self.NEWS, done]})
        self.assertEqual(self.news('[21:01] A called desk({"action":"done"})' + result(error="no item")), {})

    def test_only_what_the_desk_took_is_news(self):
        for kind in ("spec", "task", "reminder", "note"):
            with self.subTest(kind=kind):
                self.assertEqual(self.news(filed(kind, self.NEWS) + result(
                    id=None, kind=kind, project="rover")), {})
        call = filed("journal", self.NEWS)
        for after in ("", "\n  -> ", '\n  -> {"id": nu\u2026', "\n[21:02] A: Noted.",
                      "\n[21:02] A called desk({})" + result(kind="journal", project="rover"),
                      result(error="the desk is unreachable right now"),
                      result(error="no", status=400, filed_before_it=0),
                      # filed as a spec after all (a project's description)
                      result(id=None, kind="spec", project="rover")):
            with self.subTest(after=after):
                self.assertEqual(self.news(call + after), {})
        # one failed, then done again; and a line that only quotes an error
        self.assertEqual(self.news(call + result(error="no"), journaled(self.NEWS)),
                         {"rover": [self.NEWS]})
        self.assertEqual(self.news(call + result(kind="journal", project="rover",
                                                 line='- it says "error": 5')), {"rover": [self.NEWS]})

    def test_a_call_that_is_only_quoted_is_no_call(self):
        call = filed("journal", self.NEWS)[len("[21:01] "):]
        for start in ("[21:01] U: you wrote ", "[21:01] A: I'd write ", "  -> ", "",
                      "[21:01] (summary of earlier conversation) ", "[21:01] U: [21:01] "):
            with self.subTest(start=start):
                line = start + call
                self.assertEqual(self.news(line + result(kind="journal", project="rover")), {})
                self.assertEqual((desk_adds(line), desk_texts(line)), ([], []))
        self.assertEqual(desk_texts("[--:--] " + call), [self.NEWS])  # an event without a time

    def test_the_project_is_the_one_the_desk_filed_it_under(self):
        def call(sent, **answer):
            return (filed("journal", self.NEWS).replace('"project": "rover"', sent)
                    + result(kind="journal", **answer))
        self.assertEqual(self.news(call('"project": "rover-robot"', project="rover")),
                         {"rover": [self.NEWS]})
        for name in ("Smart Board", "smart board", "Smart-board", " smart_board "):
            with self.subTest(name=name):
                self.assertEqual(self.news(call(f'"project": "{name}"')), {"smart-board": [self.NEWS]})
        for other in ('"project": "general"', '"project": ""', '"x": "rover"', '"project": "core"',
                      '"project": "unknown"', '"project": null'):
            with self.subTest(other=other):
                self.assertEqual(self.news(call(other)), {})

    def test_each_entry_is_a_line_of_news_but_not_a_spec_line(self):
        self.assertEqual(self.news(
            journaled("Pump broke.\\n- Tank leaks.\\nspec: Tank 1 l \u2192 2 l\\n"),
            journaled("Spec: Pump A \u2192 B"), journaled("It says \\u201cno\\u201d.")),
            {"rover": ["Pump broke.", "Tank leaks.", "It says \u201cno\u201d."]})

    def test_news_said_again_counts_where_it_was_said_last(self):
        self.assertEqual(self.news(journaled("The pump broke."), journaled("Fixed the pump."),
                                   journaled("the pump broke")),
                         {"rover": ["Fixed the pump.", "the pump broke"]})
        for pair in (["Swapped motor A2 for B2.", "Swapped motor B2 for A2."],
                     ["The pump is not working.", "The pump is working."]):
            with self.subTest(pair=pair):
                self.assertEqual(self.news(*map(journaled, pair)), {"rover": pair})


class CorrectTests(unittest.TestCase):
    """The model names line edits; code makes them, and nothing else changes."""

    def correct(self, answer, note=ROVER, fixes=(BROKEN,), slug="rover", **kw) -> str:
        self.llm = FakeLLM([answer])
        with redirect_stdout(io.StringIO()) as out:
            text, self.tokens = correct(self.llm, slug, note, list(fixes), **kw)
        self.log = out.getvalue()
        return text

    def unchanged(self, answer, why="", note=ROVER, **kw):
        self.assertEqual(self.correct(answer, note=note, **kw), note)
        self.assertIn(why, self.log)

    def test_lines_the_news_contradicts_are_replaced(self):
        for old, new in (
            ("The rover is in progress.", "The rover is finished and drives."),
            ("Tudor plans to build the rover.", "The rover is built and driving."),
            ("The rover is not installed yet.", "The rover is mounted on the wall and in use."),
            ("The rover is planned for next month.", "The rover was finished today."),
            ("The rover is a prototype.", "The rover is finished."),
            ("The rover is still being built.", "The rover is finished."),
            ("The pump is finished.", "The pump is broken and being replaced."),
        ):
            with self.subTest(old=old):
                note = ROVER.replace("The pump is finished.", old)
                self.assertEqual(self.correct(f"REPLACE | 1 | {old} | {new}", note=note),
                                 note.replace(old, new))
                self.assertEqual(self.tokens, 100)

    def test_the_prompt_has_the_note_and_the_numbered_news(self):
        self.unchanged("NONE", fixes=[BROKEN, "The tank leaks."])
        prompt = self.llm.prompt()
        self.assertIn("> Tudor's plant watering robot\n- The rover has four wheels.\n", prompt)
        self.assertIn(f"1. {BROKEN}\n2. The tank leaks.", prompt)
        self.assertIn("a later one counts over an earlier one", prompt)

    def test_a_line_is_removed(self):
        self.assertEqual(self.correct("REMOVE | 1 | The pump is finished."),
                         ROVER.replace("- The pump is finished.\n", ""))

    def test_the_old_line_may_differ_in_case_dash_quotes_and_full_stop(self):
        for old in ("- The pump is finished.", "the pump is finished", '"The pump is finished."',
                    '- "The pump is finished".', "  The pump is finished.  "):
            with self.subTest(old=old):
                self.assertEqual(self.correct(f"REPLACE | 1 | {old} | - The pump is broken."),
                                 ROVER.replace("pump is finished", "pump is broken"))

    def test_other_lines_stay_byte_for_byte(self):
        note = ("# rover\r\n> A  robot\n\n- the  pump is OK \n- One  odd   line!! \r\n"
                "- The pump is finished.\r\n- last, without an ending")
        self.assertEqual(self.correct("REPLACE | 1 | The pump is finished. | The pump is broken.",
                                      note=note), note.replace("finished", "broken"))
        self.assertEqual(self.correct("REPLACE | 1 | last, without an ending | It ended well.",
                                      note=note),
                         note.replace("last, without an ending", "It ended well."))

    def test_answers_that_are_no_edits_change_nothing(self):
        for answer in ("NONE", "none.", "- NONE", "", "\n \n"):
            with self.subTest(answer=answer):
                self.unchanged(answer)
                self.assertEqual(self.log, "")
        edit = " | The pump is finished. | The pump is broken."
        for answer, why in (
            ("The pump is broken.", "not an edit"), ("- The pump is broken.", "not an edit"),
            ("WAS: The pump is finished.", "not an edit"), ("ADD | 1 | The pump broke.", "not an edit"),
            ("REMOVE The pump is finished.", "not an edit"),
            ("REMOVE | The pump is finished.", "parts"), ("REMOVE | 1" + edit, "parts"),
            ("REPLACE | 1 | The pump is finished.", "parts"),
            ("REPLACE | 1 | The pump is finished. | ", "parts"),
            ("REPLACE | 1 | The pump is finished. | The pump | is broken.", "parts"),
            ("REPLACE | one" + edit, "number"), ("REPLACE | \u00b2" + edit, "number"),
            ("REPLACE | 0" + edit, "number"), ("REPLACE | 2" + edit, "number"),
        ):
            with self.subTest(answer=answer):
                self.unchanged(answer, why)
                self.assertNotIn("pump", self.log)  # why, not what
        self.unchanged(ROVER)
        self.assertEqual(self.log.count("not an edit"), len(ROVER.splitlines()))

    def test_harmless_forms_of_an_edit_are_accepted(self):
        for start in ("- REPLACE | 1", "* REPLACE | 1", "REPLACE | 1.", "REPLACE | #1",
                      "replace | 1", "- Replace | #1."):
            with self.subTest(start=start):
                self.assertEqual(self.correct(f"{start} | The pump is finished. | The pump is broken."),
                                 ROVER.replace("pump is finished", "pump is broken"))
                self.assertEqual(self.log, "")

    def test_the_answer_s_own_words_never_become_a_line(self):
        for new in ("REMOVE this line", "REMOVE - news 1", "REPLACE: The pump is broken.",
                    "REMOVE", "NONE", "NONE needed", "(REMOVE it)", "**NONE** at all",
                    "`REMOVE` it", "_REMOVE_ this", "-- REMOVE it", "1. REMOVE it", "\u201cNONE needed",
                    "the line as it is now: The pump is broken.", "No longer applies.",
                    "The line is no longer relevant.", "It doesn't apply any more.", "the line as it is now",
                    "<the line as it is now>", "(the line as it is now)", "[The line as it is now.]",
                    "(line removed)", "Line removed.", "This line was removed.", "no longer true",
                    "This is no longer true.", "(removed, no longer true)", "remove this line",
                    "The line was removed because it is no longer true.",
                    "This line has been removed because it is no longer true.",
                    "The line was removed since it is now no longer true.",
                    "This line should be removed as it is no longer true."):
            with self.subTest(new=new):
                self.unchanged(f"REPLACE | 1 | The pump is finished. | {new}", "isn't a fact")
        for new in ("The pump was removed.", "The pump is no longer in use.", "The pump is no longer used.",
                    "The pump is gone, so this is no longer true.", "2 pumps are broken.", "None of it works.",
                    "Removed the pump."):  # these do say something
            with self.subTest(new=new):
                self.assertEqual(self.correct(f"REPLACE | 1 | The pump is finished. | {new}"),
                                 ROVER.replace("The pump is finished.", new))

    def test_a_long_repeated_answer_is_judged_at_once(self):
        # a pattern with nested repetition took seconds on these, holding up the whole service
        started = time.monotonic()
        for part in ("this line removed ", "this gone ", "the ", "is no longer true, ", "removed. ",
                     "- ", "(", "gone and ", "REMOVE ", "12 V "):
            for size in (22, 290 // len(part), 5000):
                self.correct(f"REPLACE | 1 | The pump is finished. | {part * size}x")
                self.correct(f"REPLACE | 1 | {part * size}x | The pump is broken.")
        self.assertLess(time.monotonic() - started, 5)

    def test_a_value_the_old_line_had_may_stay(self):
        old = "The pump is a 12 V MG996R and is planned."
        note = ROVER.replace("The pump is finished.", old)
        for new in ("The pump is a 12V MG996R and works.", "The 12 V pump works."):
            self.assertEqual(self.correct(f"REPLACE | 1 | {old} | {new}", note=note),
                             note.replace(old, new))
        for new in ("The pump is a 24 V MG996R.", "The pump is an MG946R.", "The pump is v2.1."):
            with self.subTest(new=new):
                self.unchanged(f"REPLACE | 1 | {old} | {new}", "spec", note=note)

    def test_the_prompt_carries_the_forgotten_lines(self):
        self.unchanged("NONE", forgotten=["The pump is cursed."])
        self.assertIn("FORGOTTEN (never add these back):\nThe pump is cursed.", self.llm.prompt())

    def test_edits_that_can_t_be_used_are_skipped(self):
        old = "REPLACE | 1 | The pump is finished. | "
        for answer, why in (
            ("REMOVE | 1 | The pump hums.", "no line"),
            ("REMOVE | 1 | The pump", "no line"),
            ("REMOVE | 1 | # Rover", "no line"),
            (old + "The rover drives", "already"),
            (old + "the pump is finished", "already"),
            (old + "Broken", "isn't a fact"),
            (old + "The pump is broken. |", "isn't a fact"),
            (old + "word " * 80, "too long"),
            (old + "The pump is a broken MG996R.", "spec"),
        ):
            with self.subTest(answer=answer):
                self.unchanged(answer, why)
                self.assertNotIn("pump", self.log)  # why, not what
                self.assertEqual(self.correct(answer + "\nREMOVE | 1 | The rover drives."),
                                 ROVER.replace("- The rover drives.\n", ""))

    def test_naming_the_wrong_line_changes_only_that_line(self):
        text = self.correct("REPLACE | 1 | The rover drives. | The pump is broken.")
        self.assertEqual(text, ROVER.replace("The rover drives.", "The pump is broken."))
        self.assertEqual(len(text.splitlines()), len(ROVER.splitlines()))

    def test_a_line_is_edited_once_and_as_it_was(self):
        text = self.correct("REPLACE | 1 | The pump is finished. | The pump is broken.\n"
                            "REPLACE | 1 | The pump is broken. | The pump is lost.")
        self.assertEqual(text, ROVER.replace("pump is finished", "pump is broken"))
        text = self.correct("REPLACE | 1 | The pump is finished. | The pump is broken.\n"
                            "REMOVE | 1 | The pump is finished.")
        self.assertEqual(text, ROVER.replace("pump is finished", "pump is broken"))
        # two edits can't make the same line twice
        text = self.correct("REPLACE | 1 | The pump is finished. | The pump is broken.\n"
                            "REPLACE | 1 | The rover drives. | The pump is broken.")
        self.assertEqual(text, ROVER.replace("pump is finished", "pump is broken"))

    def test_a_line_the_note_has_twice_is_left_alone(self):
        self.unchanged("REMOVE | 1 | The rover drives.", "more than one",
                       note=ROVER + "- the rover drives\n")

    def test_news_with_more_than_two_edits_makes_none(self):
        three = ("REMOVE | 1 | The pump is finished.\nREMOVE | 1 | The rover drives.\n"
                 "REMOVE | 1 | The rover has four wheels.\n")
        self.unchanged(three, "more than 2 edits for news 1")
        self.assertEqual(self.correct(three + "REMOVE | 2 | Its tank is an old jam jar",
                                      fixes=[BROKEN, "The tank is gone."]),
                         ROVER.replace("- Its tank is an old Jam jar\n", ""))
        self.assertEqual(self.correct(three.replace("REMOVE | 1 | The rover has four wheels.\n", "")),
                         ROVER.replace("- The pump is finished.\n- The rover drives.\n", ""))

    def test_the_description_can_be_replaced_not_removed(self):
        about = "Tudor's plant watering robot"
        self.assertEqual(self.correct(f"REPLACE | 1 | > {about} | > Tudor's broken robot"),
                         ROVER.replace(about, "Tudor's broken robot"))
        self.assertEqual(self.correct(f"REPLACE | 1 | {about} | Tudor's broken robot"),
                         ROVER.replace(about, "Tudor's broken robot"))
        self.unchanged(f"REMOVE | 1 | > {about}", "description")
        self.unchanged(f"REPLACE | 1 | > {about} | {'broken robot ' * 10}", "too long")

    def test_a_description_that_repeats_a_line_changes_with_it(self):
        note = "# Rover\n> The pump is finished.\n- The pump is finished.\n- The rover drives.\n"
        bullet = "REPLACE | 1 | The pump is finished. | The pump is broken."
        self.assertEqual(self.correct(bullet, note=note),
                         note.replace("- The pump is finished.", "- The pump is broken."))
        about = "\nREPLACE | 1 | > The pump is finished. | > The pump is broken."
        self.assertEqual(self.correct(bullet + about, note=note), note.replace("finished", "broken"))

    def test_the_last_line_stays(self):
        note = "# Rover\n> A robot\n- The pump is finished.\n- The rover drives.\n"
        text = self.correct("REMOVE | 1 | The pump is finished.\nREMOVE | 1 | The rover drives.",
                            note=note)
        self.assertEqual(text, "# Rover\n> A robot\n- The rover drives.\n")
        self.assertIn("last line", self.log)

    def test_core_has_no_description(self):
        core = "- Tudor has a cat.\n- Tudor's bike is working.\n"
        self.assertEqual(self.correct("REPLACE | 1 | Tudor's bike is working. | Tudor's bike broke.",
                                      note=core, slug="core"),
                         core.replace("bike is working", "bike broke"))
        self.assertEqual(correct(FakeLLM(), "core", "", [BROKEN]), ("", 0))  # nothing to correct

    def test_a_note_at_its_cap_doesn_t_grow(self):
        note = ROVER + "- " + "plant " * 410 + "\n"
        self.unchanged("REPLACE | 1 | The pump is finished. | The pump is " + "really " * 30
                       + "broken.", "cap", note=note)
        self.assertNotEqual(self.correct("REPLACE | 1 | The pump is finished. | The pump broke.",
                                         note=note), note)

    def test_an_answer_the_model_couldn_t_give_is_rejected(self):
        from appy_memory.llm import BadRequest, EmptyOutput
        for exc in (BadRequest("400"), EmptyOutput("nothing")):
            with self.subTest(exc=exc), self.assertRaises(Rejected):
                correct(FakeLLM([exc]), "rover", ROVER, [BROKEN])


class CorrectionRunTests(RunBase):
    FACT = "The rover is named after a dog."
    NEWS = "Pump is broken; ordered another."
    BOTH = "\n".join(("REPLACE | 1 | - The pump is finished. | The pump is broken.",
                      "REPLACE | 1 | > The pump is finished. | The pump is broken."))

    def setUp(self):
        super().setUp()
        self.vault.remember("The pump is finished.", "rover", "s0")
        self.vault.remember("The rover has four wheels.", "rover", "s0")
        self.note = self.vault.note_text("rover")
        self.fixed = self.note.replace("finished", "broken")
        events = [json.loads(l) for l in log_bytes(("the pump broke", "Noted.")).splitlines()]
        events.insert(2, {"ts": "2026-11-27T00:14:02+02:00", "type": "tool_call",
                          "name": "desk_add", "args": json.dumps(
                              {"kind": "journal", "project": "rover",
                               "text": self.NEWS})})
        events.insert(3, {"ts": "2026-11-27T00:14:03+02:00", "type": "tool_result", "name": "desk_add",
                          "result": json.dumps({"id": None, "kind": "journal", "project": "rover",
                                                "line": "- " + self.NEWS})})
        self.vault.store_log(S1, "".join(json.dumps(e) + "\n" for e in events).encode())
        self.c = self.consolidator()

    def run_with(self, *responses):
        self.llm.responses = list(responses)
        self.llm.calls = []
        stats, self.log = self.run_quietly(self.c)
        self.assertEqual(self.llm.responses, [])  # every call was made
        return stats[0], self.vault.proposal("rover")

    def with_fact(self) -> str:
        return self.note + f"- {self.FACT}\n"

    def test_a_correction_is_proposed_and_survives_a_redo(self):
        stats, item = self.run_with(f"rover: {BROKEN}", self.BOTH)
        self.assertEqual(item["new_text"], self.fixed)
        self.assertEqual(item["summary"], "Corrected from the journal: The pump is broken.")
        self.assertEqual(item["fixes"], {f"{S1}/0": [self.NEWS]})  # as filed, and once
        self.assertNotIn("facts", item)
        self.assertEqual(stats["tokens"], 200)
        self.vault.remember("The rover is red.", "rover", "live")
        self.vault.mark_stale("rover")
        now = self.vault.note_text("rover")
        self.llm.responses = [self.BOTH]
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.c.refresh("rover"), "updated")
        item = self.vault.proposal("rover")
        self.assertEqual(item["new_text"], now.replace("finished", "broken"))
        self.assertEqual(item["fixes"], {f"{S1}/0": [self.NEWS]})
        self.assertIn(f"NEWS:\n1. {self.NEWS}\n", self.llm.prompt(-1))

    def test_journal_news_alone_corrects_the_note(self):
        # seen in the live check: the routing model leaves out what's already in the desk
        for answer in ("NONE", "I found nothing."):  # the second is rejected
            with self.subTest(answer=answer):
                self.vault.delete_proposal("rover")
                self.vault.set_session_state(S1, 0, 0, False)
                stats, item = self.run_with(answer, self.BOTH)
                self.assertEqual(item["new_text"], self.fixed)
                self.assertEqual(item["fixes"], {f"{S1}/0": [self.NEWS]})
                self.assertEqual(stats["routed"], ["rover"])

    def test_a_failed_desk_add_corrects_nothing(self):
        path = self.root / "logs" / f"{S1}.jsonl"
        lines = path.read_text(encoding="utf-8").splitlines()
        at = next(i for i, l in enumerate(lines) if "tool_result" in l)
        lines[at] = json.dumps({"ts": "2026-11-27T00:14:03+02:00", "type": "tool_result",
                                "name": "desk_add", "result": json.dumps({"error": "no"})})
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        _, item = self.run_with("NONE")  # route only
        self.assertIsNone(item)

    def test_the_same_news_from_route_is_given_once(self):
        self.run_with(f"rover: {BROKEN}\nrover: The rover's pump is not broken.", "NONE")
        news = self.llm.prompt(-1).split("NEWS:\n")[1]
        # what route adds has no place in the order, so what was filed comes last and counts
        self.assertEqual(news, f"1. The rover's pump is not broken.\n2. {self.NEWS}\n")

    def given(self, routed_news, *filed_news) -> list:
        """The news of the rover's note, when route names `routed_news` too."""
        window = "\n".join(map(journaled, filed_news))
        self.llm.responses = [f"rover: {routed_news}", "NONE"]
        stats = {"routed": [], "proposals": 0, "rejected": [], "tokens": 0}
        with redirect_stdout(io.StringIO()):
            self.c._window(S1, 0, window, stats)
        news = self.llm.prompt(-1).split("NEWS:\n")[1].splitlines()
        return [l.split(". ", 1)[1] for l in news]

    def test_an_old_paraphrase_from_route_is_not_the_latest_news(self):
        filed_news = ["Pump broke; ordered another.", "Fitted the new pump; it runs well."]
        self.assertEqual(self.given("The rover's pump broke down.", *filed_news),
                         ["The rover's pump broke down."] + filed_news)

    def test_only_what_one_filed_line_says_whole_is_dropped_from_route(self):
        for said, filed_news, kept in (
            ("The rover's pump broke.", "Pump broke; ordered another.", False),
            ("The rover's right wheel motor broke.", "Left wheel motor broke.", True),
            ("The pump is working.", "The pump is broken.", True),
            ("The rover's pump is working.", "The pump is not working.", True),
        ):
            with self.subTest(said=said, filed=filed_news):
                self.assertEqual(self.given(said, filed_news), [said] * kept + [filed_news])
        both = ["Pump broke.", "Tank leaks."]  # in two lines, not in one
        said = "The rover's pump broke and its tank leaks."
        self.assertEqual(self.given(said, *both)[-2:], both)

    def test_news_still_reaches_its_note_when_three_others_have_facts(self):
        facts = "a: Alpha is a kite.\nb: Beta is a boat.\nc: Gamma is a drum."
        new = [f"# {s}\n> {d}\n- {d}\nSUMMARY: s" for s, d in
               (("A", "Alpha is a kite."), ("B", "Beta is a boat."), ("C", "Gamma is a drum."))]
        _, item = self.run_with(facts, *new, self.BOTH)
        self.assertEqual(item["new_text"], self.fixed)

    def test_a_removal_says_so(self):
        _, item = self.run_with(f"rover: {BROKEN}", "REMOVE | 1 | The pump is finished.")
        self.assertEqual(item["summary"], "Corrected from the journal, removed: The pump is finished.")

    def talks_during_the_rewrite(self, meanwhile=lambda: None):
        """He starts talking while a rewrite runs, and `meanwhile` happens in the wait after it.
        -> how long he'd been quiet at each correction."""
        quiet = []
        chat, sleep = self.llm.chat, self.c.sleep
        self.c.idle_seconds = 120

        def talking(messages, **kw):
            if "NEWS:\n1. " in messages[-1]["content"]:
                quiet.append(self.now[0] - self.activity[0])
            else:
                self.activity[0] = self.now[0]
            return chat(messages, **kw)

        def waiting(seconds):
            if self.llm.calls and "SUMMARY" in self.llm.calls[-1]["messages"][0]["content"]:
                meanwhile()
            sleep(seconds)
        self.llm.chat, self.c.sleep = talking, waiting
        return quiet

    def test_the_correction_waits_when_he_talks_during_the_rewrite(self):
        both = [self.with_fact() + "SUMMARY: s", self.BOTH]
        quiet = self.talks_during_the_rewrite()
        _, item = self.run_with(f"rover: {self.FACT}\nrover: {BROKEN}", *both)
        self.assertEqual(item["new_text"], self.fixed + f"- {self.FACT}\n")
        self.vault.mark_stale("rover")
        self.llm.responses = both
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.c.refresh("rover"), "updated")
        self.assertEqual(len(quiet), 2)
        self.assertGreaterEqual(min(quiet), 120)

    def test_a_note_changed_while_the_correction_waits_is_done_again(self):
        red = "- The rover is red.\n"
        changes = []

        def remember():
            if not changes:
                changes.append(self.vault.remember("The rover is red.", "rover", "live"))
        self.talks_during_the_rewrite(remember)
        first, again = (n + f"- {self.FACT}\nSUMMARY: s" for n in (self.note, self.note + red))
        _, item = self.run_with(f"rover: {self.FACT}\nrover: {BROKEN}",
                                first, self.BOTH, again, self.BOTH)
        self.assertEqual(item["new_text"], self.fixed + red + f"- {self.FACT}\n")
        self.vault.undo()                                          # and a redo says it has to be
        changes.clear()
        self.vault.mark_stale("rover")
        self.llm.responses = [first, self.BOTH]
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.c.refresh("rover"), "stale")

    def test_a_forget_in_another_note_while_the_correction_waits_counts(self):
        secret = "The rover belongs to Ana."
        first, again = (n + f"- {self.FACT}\nSUMMARY: s" for n in (self.note + f"- {secret}\n", self.note))
        done = []

        def forget():
            if not done:
                done.append(self.vault.forget("mark-i-suit", secret, "live"))
        self.vault.remember(secret, "mark-i-suit", "s0")
        self.talks_during_the_rewrite(forget)
        _, item = self.run_with(f"rover: {self.FACT}\nrover: {BROKEN}",
                                first, self.BOTH, again, self.BOTH)
        self.assertNotIn(secret, item["new_text"])
        self.assertIn(self.FACT, item["new_text"])
        self.assertIn(secret, self.llm.prompt(3))                  # on the redo's forgotten list
        self.vault.remember(secret, "mark-i-suit", "s0")           # and the same for a redo
        done.clear()
        self.vault.mark_stale("rover")
        self.llm.responses = [first, self.BOTH]
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.c.refresh("rover"), "stale")
        self.assertNotIn(secret, self.vault.proposal("rover")["new_text"])

    def test_a_correction_that_changes_nothing_is_no_proposal(self):
        stats, item = self.run_with(f"rover: {BROKEN}", "NONE")
        self.assertIsNone(item)
        self.assertEqual(stats["rejected"], ["rover: no change"])

    def test_news_with_the_words_of_the_line_it_corrects_still_counts(self):
        self.vault.remember("The pump is not working.", "rover", "s0")
        stats = {"routed": [], "proposals": 0, "rejected": [], "tokens": 0}
        self.llm.responses = ["rover: The pump is working.",
                              "REPLACE | 1 | The pump is not working. | The pump is working."]
        with redirect_stdout(io.StringIO()):
            self.c._window(S1, 0, filed("journal", "Pump is working."), stats)
        self.assertIn("- The pump is working.\n", self.vault.proposal("rover")["new_text"])

    def test_facts_are_added_first_then_the_note_is_corrected(self):
        stats, item = self.run_with(f"rover: {self.FACT}\nrover: {BROKEN}",
                                    self.with_fact() + "SUMMARY: the name", self.BOTH)
        self.assertEqual(item["new_text"], self.fixed + f"- {self.FACT}\n")
        self.assertEqual(item["summary"],
                         "the name; Corrected from the journal: The pump is broken.")
        self.assertEqual((item["facts"], item["fixes"]),
                         ({f"{S1}/0": [self.FACT]}, {f"{S1}/0": [self.NEWS]}))
        self.assertEqual(stats["tokens"], 300)
        self.assertNotIn(self.NEWS, self.llm.prompt(1).split("CONVERSATION:")[0])  # the rewrite is told only the facts
        self.assertIn(self.FACT, self.llm.prompt(2))
        # and a redo does the same
        self.vault.remember("The rover is red.", "rover", "live")
        self.vault.mark_stale("rover")
        now = self.vault.note_text("rover") + f"- {self.FACT}\n"
        self.llm.responses = [now + "SUMMARY: r", self.BOTH]
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.c.refresh("rover"), "updated")
        self.assertEqual(self.vault.proposal("rover")["new_text"], now.replace("finished", "broken"))

    def test_a_bad_correction_never_costs_the_facts(self):
        from appy_memory.llm import EmptyOutput
        for bad in ("NONE", "- The pump is broken.", "replace | 1 | x | REMOVE it", "REMOVE | 1 | nothing",
                    EmptyOutput("nothing"), RuntimeError("a bug")):
            with self.subTest(bad=bad):
                self.vault.delete_proposal("rover")
                self.vault.set_session_state(S1, 0, 0, False)
                _, item = self.run_with(f"rover: {self.FACT}\nrover: {BROKEN}",
                                        self.with_fact() + "SUMMARY: s", bad)
                self.assertEqual((item["new_text"], item["summary"]), (self.with_fact(), "s"))

    def test_a_rejected_rewrite_still_gets_its_correction(self):
        stats, item = self.run_with(f"rover: {self.FACT}\nrover: {BROKEN}", "no note at all",
                                    self.BOTH)
        self.assertEqual(item["new_text"], self.fixed)
        self.assertIn("lost the title line", self.log)

    def test_when_both_fail_the_rewrite_s_reason_is_reported(self):
        stats, item = self.run_with(f"rover: {self.FACT}\nrover: {BROKEN}", "no note at all", "NONE")
        self.assertIsNone(item)
        self.assertEqual(stats["rejected"], ["rover: lost the title line"])

    def test_two_notes_with_the_same_stale_line_are_both_corrected(self):
        self.vault.remember("The pump is finished.", "garden", "s0")
        self.vault.remember("The pump is not broken.", "shed", "s0")  # has all the new words
        self.run_with(f"rover: {BROKEN}\ngarden: {BROKEN}", self.BOTH, self.BOTH)
        for slug in ("rover", "garden"):
            self.assertIn("- The pump is broken.\n", self.vault.proposal(slug)["new_text"])
            self.assertNotIn("finished", self.vault.proposal(slug)["new_text"])

    def crash(self, *responses):
        """One run that ends with the model gone."""
        self.llm.responses = list(responses)
        with self.assertRaises(LLMError) as ctx, redirect_stdout(io.StringIO()):
            self.c.run_pending()
        self.assertEqual(self.llm.responses, [])
        return ctx.exception

    def test_a_correction_that_keeps_crashing_the_model_is_left_out(self):
        # LM Studio's next answer after a crash is "The model has crashed", which doesn't
        # count: going on to the next note hid the crash that did, and it retried forever
        from appy_memory.llm import ModelCrashed
        suit = self.vault.note_text("mark-i-suit") + "- The suit is named Bob.\n"
        route_all = f"rover: {self.FACT}\nrover: {BROKEN}\nmark-i-suit: The suit is named Bob."
        rewritten = self.with_fact() + "SUMMARY: s"
        for tries in (1, 2):
            exc = self.crash(route_all, rewritten, ModelCrashed("fatal exception: OutOfMemory"))
            self.assertTrue(exc.counts)
            self.assertEqual(self.c._crashes, {(S1, 0): tries})
            self.assertIsNone(self.vault.proposal("rover"))  # nothing saved before the retry
            self.crash(ModelCrashed("The model has crashed without additional information."))
            self.assertEqual(self.c._crashes, {(S1, 0): tries})
        stats, item = self.run_with(route_all, rewritten, suit + "SUMMARY: s")
        self.assertEqual(item["new_text"], self.with_fact())
        self.assertNotIn("fixes", item)
        self.assertEqual(self.vault.proposal("mark-i-suit")["new_text"], suit)
        self.assertEqual(stats["rejected"], ["rover: correction left out after 2 crashes"])
        self.assertEqual(self.vault.sessions_to_consolidate(), [])

    def test_only_a_correction_that_keeps_crashing_ends_too(self):
        from appy_memory.llm import ModelCrashed
        for _ in range(2):
            self.crash(f"rover: {BROKEN}", ModelCrashed("OutOfMemory"))
        _, item = self.run_with(f"rover: {BROKEN}")
        self.assertIsNone(item)
        self.assertEqual(self.vault.sessions_to_consolidate(), [])

    def test_a_retry_after_a_correction_failed_leaves_one_copy_of_a_fact(self):
        self.crash(f"rover: {self.FACT}\nrover: {BROKEN}", self.with_fact() + "SUMMARY: s",
                   LLMError("away"))
        self.assertIsNone(self.vault.proposal("rover"))
        again = "Tudor named his rover for the family dog."
        _, item = self.run_with(f"rover: {again}\nrover: {BROKEN}",
                                self.note + f"- {again}\nSUMMARY: s", self.BOTH)
        self.assertEqual(item["new_text"], self.fixed + f"- {again}\n")
        self.assertEqual(item["facts"], {f"{S1}/0": [again]})

    def test_a_window_stored_twice_keeps_what_it_had(self):
        def save(**kw):
            return self.vault.save_proposal("rover", "Rover", self.note, "s", S1, 0, **kw)
        save(facts=["a", "b"], fixes=["x"])
        item = save(facts=["b", "c"], fixes=["y", "x"])
        self.assertEqual((item["facts"], item["fixes"]),
                         ({f"{S1}/0": ["a", "b", "c"]}, {f"{S1}/0": ["x", "y"]}))
        self.assertEqual(save()["facts"], {f"{S1}/0": ["a", "b", "c"]})

    def test_a_redo_whose_correction_keeps_crashing_keeps_the_facts(self):
        from appy_memory.llm import ModelCrashed
        self.run_with(f"rover: {self.FACT}\nrover: {BROKEN}", self.with_fact() + "SUMMARY: s",
                      self.BOTH)
        self.vault.mark_stale("rover")
        rewritten = self.with_fact() + "SUMMARY: s"
        for _ in range(2):
            self.llm.responses = [rewritten, ModelCrashed("OutOfMemory")]
            with redirect_stdout(io.StringIO()), self.assertRaises(LLMError):
                self.c.refresh("rover")
        self.llm.responses = [rewritten]
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.c.refresh("rover"), "updated")
        self.assertEqual(self.vault.proposal("rover")["new_text"], self.with_fact())

    def test_a_redo_that_succeeds_forgets_its_crashes(self):
        from appy_memory.llm import ModelCrashed
        self.run_with(f"rover: {BROKEN}", self.BOTH)
        for _ in range(3):  # one crash each time never adds up to leaving the correction out
            self.vault.mark_stale("rover")
            self.llm.responses = [ModelCrashed("OutOfMemory")]
            with redirect_stdout(io.StringIO()), self.assertRaises(LLMError):
                self.c.refresh("rover")
            self.assertEqual(self.c._crashes, {("rover", S1, 0): 1})
            self.llm.responses = [self.BOTH]
            with redirect_stdout(io.StringIO()):
                self.assertEqual(self.c.refresh("rover"), "updated")
            self.assertEqual(self.c._crashes, {})
        self.assertEqual(self.vault.proposal("rover")["new_text"], self.fixed)

    def test_a_redo_with_only_a_crashing_correction_ends(self):
        from appy_memory.llm import ModelCrashed
        self.run_with(f"rover: {BROKEN}", self.BOTH)
        self.vault.mark_stale("rover")
        for _ in range(2):
            self.llm.responses = [ModelCrashed("OutOfMemory")]
            with redirect_stdout(io.StringIO()), self.assertRaises(LLMError):
                self.c.refresh("rover")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.c.refresh("rover"), "deleted")

    def test_without_journal_news_the_calls_are_the_same_as_before(self):
        (self.root / "logs" / f"{S1}.jsonl").write_bytes(
            log_bytes(("the pump broke, and it's named after a dog", "Noted.")))
        self.run_with(f"rover: {self.FACT}", self.with_fact() + "SUMMARY: s")
        self.assertEqual(len(self.llm.calls), 2)
        self.assertNotIn("fixes", self.vault.proposal("rover"))

    def test_other_notes_aren_t_told_about_one_with_only_news(self):
        self.run_with(f"rover: {BROKEN}\nmark-i-suit: The suit is named Bob.",
                      self.vault.note_text("mark-i-suit") + "- The suit is named Bob.\nSUMMARY: s",
                      "NONE")
        self.assertNotIn("rover", self.llm.prompt(1).split("CONVERSATION:")[0].lower())

    def test_a_proposal_from_before_corrections_still_loads(self):
        self.run_with(f"rover: {BROKEN}", self.BOTH)
        path = self.root / "pending" / "rover.json"
        item = json.loads(path.read_text(encoding="utf-8"))
        del item["fixes"]
        item["facts"] = {f"{S1}/0": [BROKEN]}
        path.write_text(json.dumps(item), encoding="utf-8")
        self.vault.mark_stale("rover")
        self.llm.responses = [self.fixed + "SUMMARY: r"]
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.c.refresh("rover"), "updated")
        self.assertNotIn("fixes", self.vault.proposal("rover"))


if __name__ == "__main__":
    unittest.main()
