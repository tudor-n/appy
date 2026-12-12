import contextlib
import io
import tempfile
import unittest
from pathlib import Path

import agent as agent_mod

import tools
from compaction import (
    PRESENCE_LINE, SUMMARY_ACK, SUMMARY_PREFIX, SUMMARY_TEMPLATE, compact, estimate_tokens,
    render, split,
)
from tests.fakes import FakeClient, completion

SYSTEM = {"role": "system", "content": "sys"}


def turn(i: int, size: int) -> list[dict]:
    return [
        {"role": "user", "content": f"u{i} " + "x" * size},
        {"role": "assistant", "content": f"a{i} " + "x" * size},
    ]


def tool_turn(i: int) -> list[dict]:
    return [
        {"role": "user", "content": f"u{i} " + "x" * 300},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": f"c{i}", "type": "function", "function": {"name": "get_weather", "arguments": "{}"}},
        ]},
        {"role": "tool", "tool_call_id": f"c{i}", "content": "y" * 600},
        {"role": "assistant", "content": f"a{i} " + "x" * 300},
    ]


def history(turns: int, size: int = 1200) -> list[dict]:
    msgs = [dict(SYSTEM)]
    for i in range(turns):
        msgs += turn(i, size)
    return msgs


def summary_pair(text: str) -> list[dict]:
    return [
        {"role": "user", "content": SUMMARY_PREFIX + text},
        {"role": "assistant", "content": SUMMARY_ACK},
    ]


def assert_valid(test: unittest.TestCase, msgs: list[dict]):
    test.assertEqual(msgs[0]["role"], "system")
    for prev, cur in zip(msgs, msgs[1:]):
        test.assertFalse(prev["role"] == cur["role"] == "user", "two user messages in a row")
    for i, msg in enumerate(msgs):
        if msg["role"] == "tool":
            test.assertTrue(
                any(m.get("tool_calls") for m in msgs[:i]), "tool result without its call"
            )


class EstimateTests(unittest.TestCase):
    def test_estimate_tokens(self):
        # json.dumps adds the two quotes: 33 chars / 3.2 rounds up to 11
        self.assertEqual(estimate_tokens("a" * 31), 11)


class SplitTests(unittest.TestCase):
    def test_split_returns_none_when_everything_fits(self):
        self.assertIsNone(split(history(3, size=20), tail_budget=2500))

    def test_tail_starts_at_user_and_keeps_tool_pairs(self):
        msgs = [dict(SYSTEM)]
        for i in range(10):
            msgs += tool_turn(i)
        previous, middle, tail = split(msgs, tail_budget=1000)
        self.assertIsNone(previous)
        self.assertGreater(len(middle), 0)
        self.assertEqual(tail[0]["role"], "user")
        for i, msg in enumerate(tail):
            if msg["role"] == "tool":
                self.assertTrue(any(m.get("tool_calls") for m in tail[:i]))
        self.assertEqual(middle + tail, msgs[1:])

    def test_tail_keeps_whole_last_turn_even_if_over_budget(self):
        msgs = history(4, size=200) + turn(99, 20_000)
        _, _, tail = split(msgs, tail_budget=2500)
        self.assertEqual(tail, msgs[-2:])
        self.assertEqual(tail[0]["role"], "user")

    def test_previous_summary_is_detected(self):
        msgs = [dict(SYSTEM)] + summary_pair("old facts") + history(10)[1:]
        previous, middle, _ = split(msgs, tail_budget=1000)
        self.assertEqual(previous, "old facts")
        self.assertNotIn(SUMMARY_ACK, [m["content"] for m in middle])
        self.assertFalse(any(str(m["content"]).startswith(SUMMARY_PREFIX) for m in middle))


class RenderTests(unittest.TestCase):
    def test_render(self):
        text = render([
            {"role": "user", "content": "my cat is Pixel"},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "get_weather", "arguments": "{}"}},
            ]},
            {"role": "tool", "tool_call_id": "c1", "content": "z" * 500},
            {"role": "assistant", "content": "Sunny."},
        ])
        self.assertIn("User: my cat is Pixel", text)
        self.assertIn("Appy called get_weather({})", text)
        self.assertIn("Appy: Sunny.", text)
        tool_line = next(line for line in text.splitlines() if line.startswith("Tool:"))
        self.assertLessEqual(len(tool_line), 206)


    def test_render_skips_pruned_tool_output(self):
        text = render([
            {"role": "user", "content": "weather?"},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "get_weather", "arguments": "{}"}},
            ]},
            {"role": "tool", "tool_call_id": "c1", "content": agent_mod.PRUNED_TOOL_OUTPUT},
            {"role": "assistant", "content": "Sunny."},
        ])
        self.assertNotIn("pruned", text)
        self.assertNotIn("Tool:", text)
        self.assertIn("Appy called get_weather({})", text)

    def test_render_drops_the_already_said_note(self):
        note = agent_mod.ALREADY_SAID_NOTE.format(said="Let me check.")
        text = render([{"role": "tool", "tool_call_id": "c1", "content": '{"temp_c":3}' + note}])
        self.assertEqual(text, 'Tool: {"temp_c":3}')


class ModeLeftOutTests(unittest.TestCase):
    """The mode lives in tools; a summary that mentions it goes stale after a switch."""

    def tearDown(self):
        tools.reset_mode()

    def test_render_strips_the_turn_stamp(self):
        for mode in tools.VALID_MODES:
            tools.set_mode(mode)
            for stamp in (tools.turn_stamp("10:32 PM"),
                          tools.turn_stamp("10:32 PM", "Thu 3 Dec 2026")):
                text = render([{"role": "user", "content": f"{stamp} lock in, servo jitter"}])
                self.assertEqual(text, "User: lock in, servo jitter")

    def test_render_keeps_other_brackets(self):
        text = render([{"role": "user", "content": "[Memory changed since your last reply: a]\n\nhi"}])
        self.assertIn("[Memory changed", text)

    def test_render_leaves_out_set_mode(self):
        text = render([
            {"role": "user", "content": "lock in and what's the weather"},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "set_mode", "arguments": '{"mode":"focus"}'}},
                {"id": "c2", "type": "function", "function": {"name": "get_weather", "arguments": "{}"}},
            ]},
            {"role": "tool", "tool_call_id": "c1", "content": '{"mode": "focus", "note": "Mode is now FOCUS."}'},
            {"role": "tool", "tool_call_id": "c2", "content": '{"temp_c":3}'},
            {"role": "assistant", "content": "Three degrees."},
        ])
        self.assertNotIn("set_mode", text)
        self.assertNotIn("FOCUS", text)
        self.assertIn("Appy called get_weather({})", text)
        self.assertIn('Tool: {"temp_c":3}', text)

    def test_template_says_to_leave_out_the_mode(self):
        self.assertIn("Appy's mode", SUMMARY_TEMPLATE)


class PresenceLeftOutTests(unittest.TestCase):
    """A self-started turn's "user" message is Appy's own prompt ("[presence] Tudor just
    settled at the desk... Greet him"), not something Tudor said. In the summary it became
    his GOAL in 9/10 compactions (QA 2026-12-09, report 1 R7). The consolidator leaves these
    prompts out too (appy_memory/transcript.py)."""

    def test_every_presence_prompt_is_recognised(self):
        from types import SimpleNamespace

        from presence.turns import (
            break_turn, bye_turn, hello_turn, hello_with_news, printer_turn, remark_turn,
        )
        event = SimpleNamespace(kind="finished", file="bracket.3mf", reason="", minutes_left=0)
        prompts = [
            hello_turn(None, True, "desk", "banter", 9),
            hello_with_news(600, False, "desk", "banter", 15, lambda: "the print is at 60%"),
            bye_turn("banter"),
            remark_turn("desk", 10, {"led": False}),
            remark_turn("desk", 10, {}, back=("workbench", 20)),
            break_turn("desk", 61, 16),
            printer_turn(event, 15, ["Dummy"], False),
        ]
        stamp = tools.turn_stamp("10:32 PM", "Thu 3 Dec 2026", "at the desk for 12 min")
        for prompt in prompts:
            text = render([{"role": "user", "content": f"{stamp} {prompt}"}])
            self.assertEqual(text, PRESENCE_LINE, prompt)

    def test_presence_prompt_left_out_and_reply_kept(self):
        stamp = tools.turn_stamp("03:20 PM")
        text = render([
            {"role": "user", "content": f"{stamp} my cat is Pixel"},
            {"role": "assistant", "content": "Cute name."},
            {"role": "user", "content": f"{stamp} [presence] Tudor just settled at the desk, "
                                        "and it's afternoon. Greet him in one short line, casual."},
            {"role": "assistant", "content": "Back at it, boss."},
            {"role": "user", "content": f"{stamp} [presence] Tudor just walked out of the room. "
                                        "Say one short, casual bye (a few words), no question."},
            {"role": "assistant", "content": "Later, boss."},
        ])
        self.assertNotIn("[presence]", text)
        self.assertNotIn("settled at the desk", text)
        self.assertNotIn("walked out", text)
        self.assertEqual(text.splitlines(), [
            "User: my cat is Pixel",
            "Appy: Cute name.",
            PRESENCE_LINE,
            "Appy: Back at it, boss.",
            PRESENCE_LINE,
            "Appy: Later, boss.",
        ])

    def test_presence_prompt_with_memory_notes_in_front(self):
        # run_turn puts memory notes and attached notes before the prompt, after the stamp:
        # only the prompt (the last paragraph) is replaced, the notes stay
        stamp = tools.turn_stamp("03:20 PM")
        content = (f"{stamp} [Memory changed since your last reply: a]\n\n"
                   "[presence] Tudor just came back into the room. Greet him in one short line.")
        self.assertEqual(render([{"role": "user", "content": content}]).splitlines(),
                         ["User: [Memory changed since your last reply: a]", PRESENCE_LINE])

    def test_a_tablet_note_riding_on_a_self_started_turn_is_kept(self):
        from tablet.voice import note_line, request_turn
        stamp = tools.turn_stamp("03:20 PM")
        note = note_line({"text": "the bracket is 42 mm", "at": "2026-12-12T15:19:00"})
        for prompt in (request_turn({"items": ["a", "b"], "project": "arm"}),
                       "[presence] Tudor just came back into the room. Greet him in one short line."):
            text = render([{"role": "user", "content": f"{stamp} {note}\n\n{prompt}"}])
            self.assertEqual(text.splitlines(), [f"User: {note}", PRESENCE_LINE], prompt)

    def test_the_tablet_request_prompt_is_recognised(self):
        from tablet.voice import request_turn
        stamp = tools.turn_stamp("03:20 PM")
        for req in ({"items": ["a"]}, {"items": ["a", "b", "c"], "project": "arm"}):
            text = render([{"role": "user", "content": f"{stamp} {request_turn(req)}"}])
            self.assertEqual(text, PRESENCE_LINE)

    def test_tudor_saying_presence_is_kept(self):
        text = render([{"role": "user", "content": "what does the presence thing do?"}])
        self.assertEqual(text, "User: what does the presence thing do?")

    def test_memory_note_quoting_a_presence_prompt_keeps_his_question(self):
        # only the last paragraph is the turn's own text (agent.run_turn)
        stamp = tools.turn_stamp("03:20 PM")
        content = (f"{stamp} [From your memory (already read for you):\n"
                   "appy/notes: Appy got this prompt:\n\n"
                   "[presence] Tudor just walked out of the room. Say one short bye.]\n\n"
                   "what's my professor called?")
        text = render([{"role": "user", "content": content}])
        self.assertNotEqual(text, PRESENCE_LINE)
        self.assertTrue(text.startswith("User: "))
        self.assertIn("what's my professor called?", text)

    def test_pasted_appy_log_line_then_his_question_is_kept(self):
        content = ("[presence] Tudor just walked out of the room. Say one short bye.\n\n"
                   "why did you get told this?")
        text = render([{"role": "user", "content": f"{tools.turn_stamp('03:20 PM')} {content}"}])
        self.assertEqual(text, f"User: {content}")


    def test_template_says_goal_comes_from_tudor(self):
        # with the prompts gone, Appy's own "Settled in at the desk, I see" still became the
        # GOAL in 3/5 harness runs; this line brought it to 1/5
        self.assertIn("not from what Appy said on its own", SUMMARY_TEMPLATE)

    def test_tool_turns_unchanged(self):
        text = render([
            {"role": "user", "content": "[03:20 PM] weather?"},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "get_weather", "arguments": "{}"}},
            ]},
            {"role": "tool", "tool_call_id": "c1", "content": '{"temp_c":3}'},
            {"role": "assistant", "content": "Three degrees."},
        ])
        self.assertEqual(text.splitlines(), [
            "User: weather?",
            "Appy called get_weather({})",
            'Tool: {"temp_c":3}',
            "Appy: Three degrees.",
        ])


class GreetingSeedLeftOutTests(unittest.TestCase):
    """The greeting seed (PR #47) is a hint for Appy's hello, appended to Tudor's first
    message; in the summary it would read as something he said (GOAL / FACTS)."""

    SEED = "\n\n[For your greeting, a real thing you could mention, or not: Fifi drifts left]"

    def test_seed_is_left_out(self):
        content = f"{tools.turn_stamp('09:10 AM')} hi there bud{self.SEED}"
        self.assertEqual(render([{"role": "user", "content": content}]), "User: hi there bud")

    def test_seed_after_memory_notes_is_left_out(self):
        content = (f"{tools.turn_stamp('09:10 AM')} [Memory changed since your last reply: a]"
                   f"\n\nmorning{self.SEED}")
        self.assertEqual(render([{"role": "user", "content": content}]),
                         "User: [Memory changed since your last reply: a]\n\nmorning")

    def test_his_words_about_a_greeting_are_kept(self):
        text = render([{"role": "user", "content": "line one\n\n[For your greeting, say hi] is odd"}])
        self.assertIn("[For your greeting, say hi] is odd", text)


class CompactTests(unittest.TestCase):
    def pixel_history(self) -> list[dict]:
        msgs = history(10)
        msgs[1] = {"role": "user", "content": "my cat is Pixel"}
        return msgs

    def test_dump_shows_exact_prompt_and_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            dump = Path(tmp) / "s.compaction-1.txt"
            client = FakeClient([completion("FACTS: cat is Pixel")])
            compact(client, "m", self.pixel_history(), tail_budget=1000, dump_path=dump)
            text = dump.read_text(encoding="utf-8")
        self.assertIn(client.calls[0]["messages"][0]["content"], text)
        self.assertIn("User: my cat is Pixel", text)
        self.assertIn("FACTS: cat is Pixel", text)

    def test_dump_records_a_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            dump = Path(tmp) / "s.compaction-1.txt"
            with contextlib.redirect_stdout(io.StringIO()):
                compact(FakeClient([ConnectionError("down")]), "m", self.pixel_history(),
                        tail_budget=1000, dump_path=dump)
            self.assertIn("ConnectionError: down", dump.read_text(encoding="utf-8"))

    def test_unwritable_dump_never_breaks_compaction(self):
        msgs = self.pixel_history()
        with contextlib.redirect_stdout(io.StringIO()):
            summary = compact(FakeClient([completion("FACTS: x")]), "m", msgs, tail_budget=1000,
                              dump_path=Path("/nonexistent/dir/x.txt"))
        self.assertEqual(summary, "FACTS: x")

    def test_compact_rebuilds_history(self):
        msgs = self.pixel_history()
        system = dict(msgs[0])
        client = FakeClient([completion("FACTS: cat is Pixel")])
        self.assertEqual(compact(client, "m", msgs, tail_budget=1000), "FACTS: cat is Pixel")

        self.assertEqual(msgs[0], system)
        self.assertEqual([m["role"] for m in msgs[:4]], ["system", "user", "assistant", "user"])
        self.assertEqual(msgs[1]["content"], SUMMARY_PREFIX + "FACTS: cat is Pixel")
        self.assertEqual(msgs[2]["content"], "Got it.")
        self.assertEqual(msgs[-1]["content"], self.pixel_history()[-1]["content"])
        assert_valid(self, msgs)

    def test_compact_request_settings(self):
        client = FakeClient([completion("FACTS: cat is Pixel")])
        compact(client, "m", self.pixel_history(), tail_budget=1000)
        call = client.calls[0]
        self.assertEqual(call["temperature"], 0.2)
        self.assertEqual(call["reasoning_effort"], "none")
        self.assertEqual(call["max_tokens"], 800)
        self.assertNotIn("stream", call)
        prompt = call["messages"][0]["content"]
        self.assertIn("User: my cat is Pixel", prompt)
        self.assertIn("Previous summary:\nnone", prompt)
        # Weather/time answers stay in the history as Appy's words; they must not be
        # carried into the summary as lasting facts
        self.assertIn("Leave out live data that goes stale, like weather or the time.", prompt)

    def test_second_compaction_folds_previous_summary(self):
        msgs = [dict(SYSTEM)] + summary_pair("FACTS: cat is Pixel") + history(10)[1:]
        client = FakeClient([completion("FACTS: cat is Pixel; dog is Rex")])
        compact(client, "m", msgs, tail_budget=1000)

        self.assertIn("Previous summary:\nFACTS: cat is Pixel\n", client.calls[0]["messages"][0]["content"])
        prefixed = [m for m in msgs if str(m.get("content")).startswith(SUMMARY_PREFIX)]
        self.assertEqual(len(prefixed), 1)
        self.assertEqual(msgs[1]["content"], SUMMARY_PREFIX + "FACTS: cat is Pixel; dog is Rex")

    def test_nothing_to_fold_makes_no_request(self):
        msgs = history(2, size=20)
        before = [dict(m) for m in msgs]
        client = FakeClient([])
        self.assertIsNone(compact(client, "m", msgs, tail_budget=2500))
        self.assertEqual(client.calls, [])
        self.assertEqual(msgs, before)

    def test_failed_summary_still_shrinks(self):
        msgs = self.pixel_history()
        before = len(msgs)
        with contextlib.redirect_stdout(io.StringIO()):
            result = compact(FakeClient([ConnectionError("down")]), "m", msgs, tail_budget=1000, drop_on_failure=True)
        self.assertIsNone(result)
        self.assertLess(len(msgs), before)
        self.assertEqual(msgs[1]["role"], "user")
        assert_valid(self, msgs)

    def test_failed_summary_keeps_previous_summary(self):
        msgs = [dict(SYSTEM)] + summary_pair("FACTS: cat is Pixel") + history(10)[1:]
        with contextlib.redirect_stdout(io.StringIO()):
            compact(FakeClient([ConnectionError("down")]), "m", msgs, tail_budget=1000, drop_on_failure=True)
        self.assertEqual(msgs[1]["content"], SUMMARY_PREFIX + "FACTS: cat is Pixel")
        self.assertEqual(msgs[2]["content"], SUMMARY_ACK)
        assert_valid(self, msgs)

    def test_failed_summary_keeps_history_by_default(self):
        # A blip with headroom left: keep everything and try again next turn
        msgs = self.pixel_history()
        before = [dict(m) for m in msgs]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(compact(FakeClient([ConnectionError("down")]), "m", msgs, tail_budget=1000))
        self.assertEqual(msgs, before)

    def test_blank_summary_counts_as_failure(self):
        msgs = self.pixel_history()
        before = len(msgs)
        self.assertIsNone(
            compact(FakeClient([completion("   ")]), "m", msgs, tail_budget=1000, drop_on_failure=True)
        )
        self.assertLess(len(msgs), before)
        self.assertFalse(any(str(m.get("content")).startswith(SUMMARY_PREFIX) for m in msgs))
        assert_valid(self, msgs)


if __name__ == "__main__":
    unittest.main()
