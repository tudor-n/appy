import contextlib
import inspect
import io
import json
import socket
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

import httpx
import openai

import agent as agent_mod
import tools
import compaction
from agent import FACTS_ACK, FACTS_HEAD, NEVER_ANSWERED, RECORD_MAX, RECORD_REPLY, Agent, prune_old_tool_outputs
from status import SpeechActivity, StatusTracker
from compaction import estimate_tokens
from tools import ForcedCall
from tests.fakes import (
    FakeClient, FakeSpeaker, FakeUi, RecordingLogger, completion, finish_chunk, stalled,
    text_chunk, tool_chunk, usage_chunk,
)


def make_agent(scripts, run_tool=None, log=None, client=None, **agent_kwargs):
    client = client or FakeClient(scripts)
    speaker = FakeSpeaker()
    ui = FakeUi()
    agent = Agent(
        client,
        model="test-model",
        temperature=0.0,
        system_prompt="sys",
        speaker=speaker,
        ui=ui,
        status=StatusTracker(lambda state: ui.events.append(("status", state))),
        run_tool=run_tool or (lambda name, args: '{"ok":true}'),
        log=log,
        **agent_kwargs,
    )
    return agent, client, speaker, ui


def run_quietly(agent: Agent, text: str, **kwargs):
    with contextlib.redirect_stdout(io.StringIO()):
        agent.run_turn(text, **kwargs)


class FactsAfterToolsTests(unittest.TestCase):
    PAIR = [{"role": "user", "content": FACTS_HEAD + "LIKES-TEA"}, {"role": "assistant", "content": FACTS_ACK}]

    def test_the_facts_go_right_after_the_system_message_and_not_in_the_history(self):
        agent, *_ = make_agent([[text_chunk("Hi.")]], facts="LIKES-TEA")
        run_quietly(agent, "hey")
        self.assertEqual(agent.request_messages()[1:3], self.PAIR)
        self.assertNotIn("LIKES-TEA", str(agent.messages))
        agent.set_facts("")
        self.assertEqual(agent.request_messages(), agent.messages)

    def test_every_request_of_a_turn_has_them_once(self):
        agent, client, *_ = make_agent([[tool_chunk(0, "c1", "x", "{}")], [text_chunk("Done.")]], facts="LIKES-TEA")
        run_quietly(agent, "hey")
        self.assertEqual([str(c["messages"]).count("LIKES-TEA") for c in client.calls], [1, 1])

    def test_the_preheat_starts_like_the_first_turn(self):
        agent, client, *_ = make_agent([RuntimeError("only the request matters"), [text_chunk("Hi.")]], facts="LIKES-TEA")
        agent.preheat()
        run_quietly(agent, "hey")
        warm, turn = client.calls
        self.assertEqual(warm["messages"][:-1], turn["messages"][:3])
        self.assertEqual(warm["tools"], turn["tools"])

    def test_they_survive_a_summary_and_never_reach_it(self):
        agent, client, *_ = make_agent([[text_chunk("One.")], [text_chunk("Two.")], completion("GOAL: x"),
                                        [text_chunk("Three.")]], facts="LIKES-TEA")
        run_quietly(agent, "a")
        run_quietly(agent, "b")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(agent.maybe_compact(force=True))
        self.assertNotIn("LIKES-TEA", str(client.calls[2]["messages"]))
        run_quietly(agent, "c")
        self.assertEqual(client.calls[3]["messages"][1:3], self.PAIR)

    def test_the_ring_counts_them_as_fixed(self):
        plain, *_ = make_agent([])
        full, *_ = make_agent([], facts="FACT " * 200)
        self.assertGreater(full.fixed_tokens(), plain.fixed_tokens())
        self.assertEqual(full.conversation_tokens(), plain.conversation_tokens())


class LaunchTests(unittest.TestCase):
    def test_told_once_the_model_has_read_it_and_only_if_it_did(self):
        for reply, told in ((completion("x"), 1), (RuntimeError("away"), 0)):
            agent, *_ = make_agent([reply])
            calls = []
            agent.on_preheated = lambda: calls.append(1)
            agent.preheat()
            self.assertEqual(len(calls), told)

    def test_the_first_word_is_told_once_with_the_wait_for_the_preheat(self):
        agent, *_ = make_agent([[text_chunk("One. ")], [text_chunk("Two. ")]])
        waits = []
        agent.on_first_word = waits.append
        agent._preheated = SimpleNamespace(wait=lambda s: time.sleep(0.05))
        run_quietly(agent, "a", speak_aloud=True)
        run_quietly(agent, "b", speak_aloud=True)
        self.assertEqual(len(waits), 1)
        self.assertGreaterEqual(waits[0], 0.05)

    def test_a_callback_that_fails_costs_nothing(self):
        agent, _, speaker, *_ = make_agent([completion("x"), [text_chunk("Hi there. ")]])
        agent.on_preheated = agent.on_first_word = mock.Mock(side_effect=RuntimeError("no"))
        with contextlib.redirect_stdout(io.StringIO()):
            agent.preheat()
        run_quietly(agent, "a", speak_aloud=True)
        self.assertTrue(agent.last_turn_ok)


class ShortenWhenQuietTests(unittest.TestCase):
    """A long talk is shortened while Tudor's quiet; he never waits for it unless it's nearly full."""

    def setUp(self):
        self.bodies, self.during = [], lambda body, cancelled: None
        self.agent, self.client, _, self.ui = make_agent(
            [[text_chunk("One.")], [text_chunk("Two."), usage_chunk(9000, 10)], [text_chunk("Three.")]],
            compact_at=9500, log=(log := RecordingLogger()), facts="LIKES-TEA")
        self.log = log
        run_quietly(self.agent, "a")
        run_quietly(self.agent, "b")
        self.agent.tail_budget = 0
        self.agent.quiet_model = self.quiet
        self.before = list(self.agent.messages)
        patch = mock.patch.object(agent_mod, "QUIET_S", 0.0)
        patch.start()
        self.addCleanup(patch.stop)

    def quiet(self, body, cancelled):
        self.bodies.append(body)
        self.during(body, cancelled)
        if cancelled.is_set():
            raise agent_mod.Cancelled()
        return "GOAL: x"

    def shorten(self):
        started = []
        real = Agent.shorten_when_quiet
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(
                Agent, "shorten_when_quiet", lambda agent: started.append(real(agent))):
            self.assertFalse(self.agent.maybe_compact())
            for thread in started:
                thread.join(3)
        return started

    def test_it_happens_in_the_background_and_the_model_reads_the_result(self):
        self.assertTrue(self.shorten())  # 9000 of 9500: early, there's a pause now
        self.assertEqual(self.agent.messages[1]["content"], compaction.SUMMARY_PREFIX + "GOAL: x")
        self.assertEqual(self.log.events[-1], ("compaction", {"summary": "GOAL: x"}))
        self.assertNotIn("LIKES-TEA", str(self.bodies[0]))
        warm = self.bodies[1]
        self.assertEqual(warm["messages"][:-1], self.agent.request_messages())
        self.assertEqual((warm["max_tokens"], warm["tools"]), (1, self.agent.tools))
        self.assertNotIn("compacting", statuses(self.ui))

    def test_a_turn_drops_it_and_nothing_is_lost(self):
        self.during = lambda body, cancelled: self.agent._not_quiet()  # what every turn does first
        self.shorten()
        self.assertEqual(self.agent.messages, self.before)
        self.assertEqual(len(self.bodies), 1)
        self.during = lambda body, cancelled: None
        self.shorten()
        self.assertTrue(self.agent.messages[1]["content"].startswith(compaction.SUMMARY_PREFIX))

    def test_every_change_of_the_history_drops_it(self):
        for change in (lambda: run_quietly(self.agent, "c"),
                       lambda: self.agent.record_said("bye", "Bye.", "neutral"),
                       lambda: self.agent.take_over([{"who": "you", "at": 0, "text": "hi"}])):
            cancel = self.agent._quiet_cancel = threading.Event()
            change()
            self.assertTrue(cancel.is_set())

    def test_he_speaks_before_the_quiet_is_over(self):
        with mock.patch.object(agent_mod, "QUIET_S", 30.0):
            thread = self.agent.shorten_when_quiet()
            run_quietly(self.agent, "c")
            thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.bodies, [])

    def test_a_failure_keeps_the_talk(self):
        def fail(body, cancelled): raise RuntimeError("HTTP 500")
        self.during = fail
        self.shorten()
        self.assertEqual(self.agent.messages, self.before)

    def test_a_short_talk_is_left_alone_and_a_nearly_full_one_isnt_put_off(self):
        self.agent.last_usage = 7000
        self.assertEqual(self.shorten(), [])
        self.agent.last_usage = self.agent.context_limit - compaction.TURN_RESERVE + 500
        self.client.scripts = [completion("GOAL: y")]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(self.agent.maybe_compact())
        self.assertEqual(self.bodies, [])


class MeanwhileTests(unittest.TestCase):
    """A slow tool isn't six seconds of silence."""

    def run_it(self, after, slow_s=0.0, first=(), aloud=True, call="look"):
        def tool(name, args):
            time.sleep(slow_s)
            return '{"seen": "an error"}'
        agent, client, speaker, _ = make_agent(
            [[*first, tool_chunk(0, "c1", call, "{}")], [text_chunk("It's an error. ")]], run_tool=tool)
        agent.meanwhile = lambda name: (after, "Let me look.") if name == "look" else None
        run_quietly(agent, "what's this?", speak_aloud=aloud)
        return speaker.spoken, client.calls[1]["messages"][-1]["content"], agent

    def test_said_at_once_and_the_model_knows(self):
        spoken, result, agent = self.run_it(0.0)
        self.assertEqual(spoken, ["Let me look.", "It's an error."])
        self.assertIn("Let me look.", result)
        self.assertEqual(agent.last_reply(), "It's an error.")

    def test_only_if_it_takes_that_long(self):
        self.assertEqual(self.run_it(0.2)[0], ["It's an error."])
        self.assertEqual(self.run_it(0.05, slow_s=0.3)[0], ["Let me look.", "It's an error."])

    def test_not_after_he_said_something_or_silently_or_for_other_tools(self):
        self.assertEqual(self.run_it(0.0, first=[text_chunk("On it. ")])[0], ["On it.", "It's an error."])
        self.assertEqual(self.run_it(0.0, aloud=False)[0], [])
        self.assertEqual(self.run_it(0.0, call="desk")[0], ["It's an error."])


class TakeOverTests(unittest.TestCase):
    def entries(self, *said):
        at = time.mktime((2026, 12, 22, 14, 5, 0, 0, 0, -1))
        return [{"who": who, "at": at + 60 * i, "text": text} for i, (who, text) in enumerate(said)]

    def test_its_a_record_not_turns(self):
        # as turns, "The LEDs are off, sir." with no tool call taught him to say it and not do it
        agent, _, _, _ = make_agent([])
        agent.take_over(self.entries(("you", "leds off"), ("appy", "The LEDs\nare off.")))
        _, record, reply = agent.messages
        self.assertEqual((record["role"], reply), ("user", {"role": "assistant", "content": RECORD_REPLY}))
        self.assertTrue(record["content"].startswith("[Earlier, on the lab board or here: a record"))
        self.assertTrue(record["content"].endswith("]\nTue 22 Dec 14:05 Tudor: leds off\nTue 22 Dec 14:06 You: The LEDs are off."))
        agent.take_over([])
        self.assertEqual(len(agent.messages), 3)

    def test_a_question_he_never_answered_says_so(self):
        agent, _, _, _ = make_agent([])
        agent.take_over(self.entries(("you", "add solder to my list")))
        self.assertTrue(agent.messages[1]["content"].endswith("add solder to my list\n" + NEVER_ANSWERED))

    def test_records_in_a_row_are_one_up_to_a_size(self):
        agent, _, _, _ = make_agent([])
        for i in range(3):
            agent.take_over(self.entries(("appy", f"line {i}")))
        self.assertEqual(len(agent.messages), 3)
        self.assertEqual(agent.messages[1]["content"].count("\n"), 3)
        agent.take_over(self.entries(("appy", "x" * RECORD_MAX)))
        agent.take_over(self.entries(("appy", "after")))
        agent.take_over(self.entries(("appy", "elsewhere")), where="on the workstation")
        self.assertEqual([m["role"] for m in agent.messages[1:]], ["user", "assistant"] * 3)


class AgentTurnTests(unittest.TestCase):
    def test_pinned_expression_overrides_the_tag(self):
        agent, _, _, ui = make_agent([[text_chunk("[happy] Done.")]], pinned_expression=lambda: "focused")
        run_quietly(agent, "hi")
        self.assertIn(("response", "Done.", "focused"), ui.events)

    def test_a_stray_tag_is_never_shown_spoken_or_kept(self):
        # Seen live 2026-12-02: "[soft] Set to soft white." after setting soft white
        agent, _, speaker, ui = make_agent([
            [tool_chunk(0, "c1", "led_strip_set", '{"white":"soft"}')],
            [text_chunk("[soft] Set to soft white.")],
        ])
        run_quietly(agent, "make it a tad warmer")
        self.assertIn(("response", "Set to soft white.", "neutral"), ui.events)
        self.assertNotIn("[soft]", " ".join(speaker.spoken))
        self.assertEqual(agent.messages[-1], {"role": "assistant", "content": "Set to soft white."})

    def test_hidden_channel_is_never_shown_spoken_or_kept(self):
        # Seen live: Gemma opened its hidden channel before a play_music call, and the
        # half-thought was shown, spoken and resent with every later request
        leak = "<|channel>[happy] Playing Kenny Loggins. way back in the 80s, right? way back. (Wait, I'll just play it.)"
        agent, client, speaker, ui = make_agent([
            [text_chunk(leak), tool_chunk(0, "c1", "play_music", '{"kind":"artist","query":"Kenny Loggins"}')],
            [text_chunk("[happy] Footloose is playing.")],
        ])
        run_quietly(agent, "play some kenny loggins")
        shown = [e[1] for e in ui.events if e[0] == "response"]
        self.assertEqual(shown, ["Footloose is playing."])
        self.assertNotIn("channel", " ".join(speaker.spoken))
        call_msg = next(m for m in agent.messages if m.get("tool_calls"))
        self.assertIsNone(call_msg["content"])

    def test_a_reply_that_was_only_a_hidden_channel_still_ends_the_turn(self):
        # review: with nothing visible and no call, no assistant message was added, so the
        # next turn had two user messages in a row, which Gemma's template rejects
        agent, client, speaker, ui = make_agent([
            [text_chunk("<|channel>[happy] Playing Kenny Loggins. way back in the 80s")],
            [text_chunk("[happy] Sure.")],
        ])
        run_quietly(agent, "hey")
        self.assertEqual(agent.messages[-1],
                         {"role": "assistant", "content": agent_mod.EMPTY_REPLY_FALLBACK})
        self.assertIn(("response", agent_mod.EMPTY_REPLY_FALLBACK, "skeptical"), ui.events)
        run_quietly(agent, "again")
        roles = [m["role"] for m in client.calls[1]["messages"]]
        self.assertFalse(any(a == b == "user" for a, b in zip(roles, roles[1:])), roles)

    def test_no_pin_keeps_the_tag(self):
        agent, _, _, ui = make_agent([[text_chunk("[happy] Done.")]], pinned_expression=lambda: None)
        run_quietly(agent, "hi")
        self.assertIn(("response", "Done.", "happy"), ui.events)

    def test_pin_is_read_after_the_tool_round(self):
        # set_mode runs in round 0; the reply in round 1 must already use the new mode
        mode = {"pin": None}
        def run_tool(name, args):
            mode["pin"] = "focused"
            return "{}"
        agent, _, _, ui = make_agent([
            [tool_chunk(0, "c1", "set_mode", '{"mode":"focus"}')],
            [text_chunk("[neutral] Locked in.")],
        ], run_tool=run_tool, pinned_expression=lambda: mode["pin"])
        run_quietly(agent, "lock in")
        self.assertIn(("response", "Locked in.", "focused"), ui.events)

    def test_plain_reply_is_spoken_shown_and_recorded(self):
        agent, _, speaker, ui = make_agent([[
            text_chunk("[happy] Hello"),
            text_chunk(" there, my good friend. How are"),
            text_chunk(" you?"),
        ]])
        run_quietly(agent, "hi")
        self.assertTrue(agent.last_turn_ok)

        self.assertEqual(speaker.spoken, ["Hello there, my good friend.", "How are you?"])
        self.assertIn(("response", "Hello there, my good friend. How are you?", "happy"), ui.events)
        self.assertEqual(agent.messages[-1], {
            "role": "assistant",
            "content": "Hello there, my good friend. How are you?",
        })

    def test_tool_call_round_trip(self):
        seen = []

        def run_tool(name, args):
            seen.append((name, args))
            return '{"temp_c":21}'

        agent, client, speaker, ui = make_agent([
            [
                tool_chunk(0, "call_1", "get_", None),
                tool_chunk(0, None, "weather", "{}"),
            ],
            [text_chunk("[neutral] It's 21 degrees.")],
        ], run_tool=run_tool)
        run_quietly(agent, "weather?")

        self.assertEqual(seen, [("get_weather", "{}")])
        roles = [m["role"] for m in agent.messages]
        self.assertEqual(roles, ["system", "user", "assistant", "tool", "assistant"])
        self.assertEqual(agent.messages[2]["tool_calls"][0]["function"]["name"], "get_weather")
        self.assertEqual(agent.messages[3]["tool_call_id"], "call_1")
        self.assertEqual(speaker.spoken, ["It's 21 degrees."])
        self.assertEqual(len(client.calls), 2)

    def test_empty_reply_ends_on_the_fallback(self):
        # Ending the turn on the user's message would put two user messages in a row on the
        # next turn, which Gemma's template rejects (breaking every request after it)
        agent, _, _, ui = make_agent([[text_chunk("   ")]])
        run_quietly(agent, "hi")
        self.assertEqual([m["role"] for m in agent.messages], ["system", "user", "assistant"])
        self.assertIn(("response", agent_mod.EMPTY_REPLY_FALLBACK, "skeptical"), ui.events)

    def test_usage_only_chunks_are_ignored(self):
        from types import SimpleNamespace

        agent, _, _, ui = make_agent([[SimpleNamespace(choices=[]), text_chunk("Okay then.")]])
        run_quietly(agent, "hi")
        self.assertIn(("response", "Okay then.", "neutral"), ui.events)


    def test_status_sequence_for_tool_turn(self):
        agent, _, speaker, ui = make_agent([
            [text_chunk("Let me check, one moment please. "), tool_chunk(0, "c1", "get_weather", "{}")],
            [text_chunk("Sunny and warm.")],
        ])
        activity = SpeechActivity(agent.status.set_audio)
        speaker.on_speak = lambda: (activity.add(), activity.playing(), activity.done())  # instant playback
        run_quietly(agent, "weather?")
        statuses = [e[1] for e in ui.events if e[0] == "status"]
        # thinking -> talking -> back to thinking while the tool runs -> talking -> idle
        self.assertEqual(statuses, ["thinking", "speaking", "thinking", "speaking", "idle"])

    def test_llm_error_rolls_back_and_reports(self):
        agent, _, _, ui = make_agent([ConnectionError("server down")])
        run_quietly(agent, "hi")  # must not raise
        self.assertFalse(agent.last_turn_ok)  # 4.4 PR 3 review: main.py doesn't count it said

        self.assertEqual([m["role"] for m in agent.messages], ["system"])
        responses = [e for e in ui.events if e[0] == "response"]
        self.assertEqual(len(responses), 1)
        self.assertIn("ConnectionError", responses[0][1])
        self.assertEqual(ui.events[-1], ("status", "idle"))

    def test_error_mid_tool_loop_rolls_back_whole_turn(self):
        agent, _, _, _ = make_agent([
            [text_chunk("[happy] Hello friend, nice to see you.")],
            [tool_chunk(0, "c1", "get_weather", "{}")],
            TimeoutError("slow"),
        ])
        run_quietly(agent, "first")
        before = [dict(m) for m in agent.messages]
        run_quietly(agent, "second")
        self.assertEqual(agent.messages, before)

    def test_tool_rounds_are_capped(self):
        looping = [[tool_chunk(0, f"c{i}", "get_weather", "{}")] for i in range(agent_mod.MAX_TOOL_ROUNDS)]
        final = [tool_chunk(0, "cx", "get_weather", "{}"), text_chunk("Fine, it's sunny.")]
        calls = []
        agent, client, _, ui = make_agent(
            looping + [final], run_tool=lambda n, a: calls.append(n) or "{}"
        )
        run_quietly(agent, "weather?")

        self.assertEqual(len(calls), agent_mod.MAX_TOOL_ROUNDS)
        self.assertEqual(len(client.calls), agent_mod.MAX_TOOL_ROUNDS + 1)
        self.assertNotIn("tool_choice", client.calls[0])
        self.assertEqual(client.calls[-1]["tool_choice"], "none")
        self.assertEqual(agent.messages[-1], {"role": "assistant", "content": "Fine, it's sunny."})

    def test_first_status_is_still_thinking(self):
        agent, _, _, ui = make_agent([[text_chunk("Okay.")]])
        run_quietly(agent, "hi")
        self.assertEqual(ui.events[0], ("status", "thinking"))  # no "compacted for 0s" pill

    def test_no_idle_while_last_sentence_is_still_queued(self):
        # Regression: the last sentence is only queued when the stream ends, so the
        # turn finishes before its audio starts. That must not flash "idle".
        agent, _, speaker, ui = make_agent([[text_chunk("Sure, it's 14 degrees in Sibiu.")]])
        activity = SpeechActivity(agent.status.set_audio)
        speaker.on_speak = activity.add
        run_quietly(agent, "temp?")

        statuses = lambda: [e[1] for e in ui.events if e[0] == "status"]
        self.assertEqual(statuses(), ["thinking"])  # not "speaking" until it's audible
        activity.playing()
        self.assertEqual(statuses(), ["thinking", "speaking"])
        activity.done()  # audio finished
        self.assertEqual(statuses(), ["thinking", "speaking", "idle"])

    def test_capped_round_with_only_tool_calls_still_answers(self):
        looping = [[tool_chunk(0, f"c{i}", "get_weather", "{}")] for i in range(agent_mod.MAX_TOOL_ROUNDS + 1)]
        agent, _, _, ui = make_agent(looping)
        run_quietly(agent, "weather?")
        self.assertIn(("response", agent_mod.TOOL_LOOP_FALLBACK, "skeptical"), ui.events)
        self.assertEqual(agent.messages[-1]["content"], agent_mod.TOOL_LOOP_FALLBACK)

    def test_preamble_is_noted_in_the_tool_result(self):
        # Regression: "hi there. what's the weather" produced the greeting twice,
        # because the model can't see text it wrote alongside a tool call.
        agent, client, _, _ = make_agent([
            [text_chunk("[happy] Good afternoon, sir."), tool_chunk(0, "c1", "get_weather", "{}")],
            [text_chunk("It's 3 degrees.")],
        ], run_tool=lambda n, a: '{"temp_c":3}')
        seen = []
        agent.on_tool_result = lambda name, result: seen.append(result)
        run_quietly(agent, "hi there. what's the weather btw")

        tool_msg = client.calls[1]["messages"][-1]
        self.assertEqual(tool_msg["role"], "tool")
        self.assertTrue(tool_msg["content"].startswith('{"temp_c":3}'))
        self.assertIn('You already told the user: "Good afternoon, sir."', tool_msg["content"])
        self.assertEqual(seen, ['{"temp_c":3}'])  # the UI hook still gets the raw result

    def test_a_sentence_said_before_the_tool_call_is_not_said_again(self):
        # seen live: the model repeated its pre-tool sentence after the result, note or not
        said = "I'm assuming you meant more heavy and not a typo for something else."
        agent, _, speaker, ui = make_agent([
            [text_chunk(f"[skeptical] {said}"), tool_chunk(0, "c1", "play_music", "{}")],
            [text_chunk(f"[surprised] Waiting for the End by Linkin Park is playing. {said}")],
        ], run_tool=lambda n, a: '{"playing":"Waiting for the End by Linkin Park"}')
        run_quietly(agent, "can you play something more heavy")
        self.assertEqual(sum(said in chunk for chunk in speaker.spoken), 1)
        responses = [e[1] for e in ui.events if e[0] == "response"]
        self.assertEqual(responses[-1], "Waiting for the End by Linkin Park is playing.")
        self.assertEqual(agent.messages[-1]["content"], "Waiting for the End by Linkin Park is playing.")

    def test_a_reply_that_only_repeats_itself_says_nothing_more(self):
        agent, _, speaker, ui = make_agent([
            [text_chunk("Done."), tool_chunk(0, "c1", "get_weather", "{}")],
            [text_chunk("Done!")],
        ], run_tool=lambda n, a: '{"temp_c":3}')
        run_quietly(agent, "weather?")
        self.assertEqual(speaker.spoken, ["Done."])
        self.assertEqual([e[1] for e in ui.events if e[0] == "response"], ["Done."])
        # the exchange still ends on Appy's words, not on the tool result
        self.assertEqual(agent.messages[-1], {"role": "assistant", "content": "Done."})

    def test_no_note_without_a_preamble(self):
        agent, client, _, _ = make_agent([
            [tool_chunk(0, "c1", "get_weather", "{}")],
            [text_chunk("It's 3 degrees.")],
        ], run_tool=lambda n, a: '{"temp_c":3}')
        run_quietly(agent, "weather?")
        self.assertEqual(client.calls[1]["messages"][-1]["content"], '{"temp_c":3}')

    def test_forced_tool_round(self):
        agent, client, _, _ = make_agent([
            [tool_chunk(0, "c1", "get_weather", '{"day":0}')],
            [text_chunk("It'll be 5 degrees.")],
        ])
        agent.tools = [
            {"type": "function", "function": {"name": "get_weather"}},
            {"type": "function", "function": {"name": "other"}},
        ]
        run_quietly(agent, "and in 3 hours?", force=ForcedCall("get_weather", {"day": 0}))

        first, second = client.calls
        self.assertEqual(first["tool_choice"], "required")
        # every tool, as on any other round: the same prompt prefix, so the server's cache holds
        self.assertEqual(first["tools"], agent.tools)
        self.assertNotIn("tool_choice", second)  # only the first round is forced
        self.assertEqual(len(second["tools"]), 2)
        self.assertEqual(agent.recent_tools, frozenset({"get_weather"}))

    def test_recent_tools_cover_the_last_few_turns(self):
        agent, _, _, _ = make_agent(
            [[tool_chunk(0, "c1", "get_weather", "{}")], [text_chunk("Rain.")]]
            + [[text_chunk("Sure.")]] * agent_mod.RECENT_TURNS
        )
        self.assertEqual(agent.last_turn_tools, frozenset())
        run_quietly(agent, "weather?")
        self.assertEqual(agent.last_turn_tools, frozenset({"get_weather"}))
        for _ in range(agent_mod.RECENT_TURNS - 1):
            run_quietly(agent, "thanks!")
            self.assertEqual(agent.last_turn_tools, frozenset())
            self.assertEqual(agent.recent_tools, frozenset({"get_weather"}))
        run_quietly(agent, "ok")
        self.assertEqual(agent.recent_tools, frozenset())

    def test_skipped_forced_call_is_made_by_the_agent(self):
        # Regression: LM Studio's tool_choice="required" is only a hint; the model's
        # made-up answer must never be spoken or shown, and the call happens anyway.
        ran = []
        agent, client, speaker, ui = make_agent([
            [text_chunk("It's still raining, sir.")],   # ignored the requirement
            [text_chunk("It'll clear up by five.")],    # answers from the real data
        ], run_tool=lambda n, a: ran.append((n, a)) or '{"temp_c":5}')
        run_quietly(agent, "and saturday?", force=ForcedCall("get_weather", {"day": 2}))

        self.assertEqual(ran, [("get_weather", '{"day": 2}')])
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(client.calls[0]["tool_choice"], "required")
        self.assertNotIn("It's still raining, sir.", " ".join(speaker.spoken))
        self.assertNotIn(("response", "It's still raining, sir.", "neutral"), ui.events)
        self.assertEqual(speaker.spoken, ["It'll clear up by five."])
        # The second round saw a well-formed call/result pair
        sent = client.calls[1]["messages"]
        self.assertEqual(sent[-2]["tool_calls"][0]["id"], sent[-1]["tool_call_id"])

    def _desk_agent(self, scripts, ran):
        agent, client, speaker, ui = make_agent(
            scripts, run_tool=lambda n, a: ran.append((n, a)) or '{"ok":true}')
        agent.tools = [{"type": "function", "function": {"name": "desk_add"}},
                       {"type": "function", "function": {"name": "desk"}}]
        return agent, client, speaker, ui

    def test_a_call_written_as_text_is_never_spoken_and_is_made_with_its_arguments(self):
        ran = []
        agent, client, speaker, ui = self._desk_agent([
            [text_chunk("[neutral] desk_add(kind='spec', project='dummy', text='MG996R')")],
            [text_chunk("[happy] Filed.")],
        ], ran)
        run_quietly(agent, "Dummy's wrist servo is an MG996R now")

        self.assertEqual([(n, json.loads(a)) for n, a in ran],
                         [("desk_add", {"kind": "spec", "project": "dummy", "text": "MG996R"})])
        self.assertEqual(speaker.spoken, ["Filed."])
        self.assertNotIn("desk_add(", " ".join(speaker.spoken))
        self.assertEqual(len(client.calls), 2)

    def test_a_loose_written_call_is_never_spoken_and_is_made(self):
        # seen live: "desk agenda" as the whole reply; before, that was spoken aloud
        ran = []
        agent, client, speaker, ui = self._desk_agent([
            [text_chunk("[neutral] desk "), text_chunk("agenda")],
            [text_chunk("[happy] Two things today.")],
        ], ran)
        agent.tools = tools.DESK_TOOL_SCHEMAS
        run_quietly(agent, "anything due this week?")
        self.assertEqual([(n, json.loads(a)) for n, a in ran], [("desk", {"action": "agenda"})])
        self.assertEqual(speaker.spoken, ["Two things today."])

    def test_a_reply_starting_with_desk_is_still_spoken(self):
        ran = []
        agent, client, speaker, ui = self._desk_agent([[text_chunk("desk is clear, go play")]], ran)
        agent.tools = tools.DESK_TOOL_SCHEMAS
        run_quietly(agent, "anything due?")
        self.assertEqual(ran, [])
        self.assertEqual(speaker.spoken, ["desk is clear, go play"])

    def test_a_written_call_it_cant_read_is_retried_forced(self):
        ran = []
        agent, client, speaker, ui = self._desk_agent([
            [text_chunk("[neutral] desk_add(kind='spec', text='Dummy's servo is an MG996R')")],
            [tool_chunk(0, "c1", "desk_add", '{"kind":"spec","text":"MG996R"}')],
            [text_chunk("[happy] Filed.")],
        ], ran)
        run_quietly(agent, "Dummy's wrist servo is an MG996R now")

        self.assertEqual(ran, [("desk_add", '{"kind":"spec","text":"MG996R"}')])
        self.assertEqual(speaker.spoken, ["Filed."])
        self.assertEqual(client.calls[1]["tool_choice"], "required")
        self.assertEqual(client.calls[1]["tools"], agent.tools)

    def test_a_forced_round_written_as_text_is_made_with_its_arguments(self):
        # Seen live 3/3: even forced (only desk_add offered, tool_choice required) Gemma
        # writes the call out as text
        ran = []
        agent, client, speaker, ui = self._desk_agent([
            [text_chunk("[neutral] desk_add(kind='spec', project='dummy', text='wrist servo: MG996R')")],
            [text_chunk("[happy] Filed.")],
        ], ran)
        run_quietly(agent, "Dummy's wrist servo is an MG996R now",
                    force=ForcedCall("desk_add", None))

        self.assertEqual([(n, json.loads(a)) for n, a in ran],
                         [("desk_add", {"kind": "spec", "project": "dummy",
                                        "text": "wrist servo: MG996R"})])
        self.assertEqual(speaker.spoken, ["Filed."])
        self.assertEqual(len(client.calls), 2)

    def test_a_forced_written_call_keeps_the_pinned_arguments(self):
        ran = []
        agent, client, speaker, ui = self._desk_agent([
            [text_chunk("desk(action='open', project='fifi')")],
            [text_chunk("Here.")],
        ], ran)
        run_quietly(agent, "bring up dummy", force=ForcedCall(
            "desk", {"action": "open", "project": "dummy"}, pinned=("project",)))
        self.assertEqual(json.loads(ran[0][1])["project"], "dummy")

    def test_a_written_call_repeated_every_round_is_made_once(self):
        # review: Gemma can stay in "write calls as text" mode round after round
        ran = []
        written = "[neutral] desk_add(kind='spec', project='dummy', text='wrist servo: MG996R')"
        agent, client, speaker, ui = self._desk_agent(
            [[text_chunk(written)] for _ in range(agent_mod.MAX_TOOL_ROUNDS + 1)], ran)
        run_quietly(agent, "Dummy's wrist servo is an MG996R now",
                    force=ForcedCall("desk_add", None))
        self.assertEqual(len(ran), 1)
        self.assertEqual(speaker.spoken, [agent_mod.WRITTEN_AGAIN_REPLY])
        self.assertEqual(len(client.calls), 2)

    def test_a_written_call_that_doesnt_fit_the_schema_uses_the_fallback(self):
        ran = []
        agent, client, speaker, ui = make_agent([
            [text_chunk("get_weather(location='Sibiu', date='saturday')")],
            [text_chunk("Sunny.")],
        ], run_tool=lambda n, a: ran.append((n, a)) or '{"ok":true}')
        agent.tools = [{"type": "function", "function": {
            "name": "get_weather",
            "parameters": {"type": "object", "properties": {"day": {"type": "integer"}}}}}]
        run_quietly(agent, "and saturday?", force=ForcedCall("get_weather", {"day": 2}))
        self.assertEqual(ran, [("get_weather", '{"day": 2}')])

    def test_a_call_written_as_text_twice_says_it_wasnt_done(self):
        ran = []
        agent, client, speaker, ui = self._desk_agent([
            [text_chunk("desk_add(kind='spec', text=")],
            [text_chunk("desk_add(kind='spec', text=")],
        ], ran)
        run_quietly(agent, "Appy is on 4.2")

        self.assertEqual(ran, [])
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(" ".join(speaker.spoken), agent_mod.SKIPPED_FORCED_REPLY["desk_add"])

    def test_a_call_written_in_pieces_is_held_back_too(self):
        ran = []
        agent, client, speaker, _ = self._desk_agent([
            [text_chunk("[neutral] des"), text_chunk("k"), text_chunk("_add(kind='spec', text='x')")],
            [text_chunk("Filed.")],
        ], ran)
        run_quietly(agent, "Appy is on 4.2")
        self.assertEqual(speaker.spoken, ["Filed."])
        self.assertEqual(len(ran), 1)

    def test_a_written_call_next_to_a_real_one_is_never_shown(self):
        ran = []
        agent, client, speaker, ui = self._desk_agent([
            [text_chunk("desk_add(kind='spec', text='x') "),
             tool_chunk(0, "c1", "desk_add", '{"kind":"spec","text":"x"}')],
            [text_chunk("Filed.")],
        ], ran)
        run_quietly(agent, "Appy is on 4.2")
        self.assertEqual(len(ran), 1)
        self.assertEqual(speaker.spoken, ["Filed."])
        self.assertFalse([e for e in ui.events if e[0] == "response" and "desk_add(" in e[1]])

    def test_a_written_call_is_logged_with_what_happened(self):
        log = RecordingLogger()
        agent, _, _, _ = make_agent([
            [text_chunk("desk_add(kind=")], [text_chunk("desk_add(kind='spec')")], [text_chunk("Ok.")],
        ], log=log, run_tool=lambda n, a: '{"ok":true}')
        agent.tools = [{"type": "function", "function": {"name": "desk_add"}}]
        run_quietly(agent, "Appy is on 4.2")
        self.assertEqual([(kw["retried"], kw["ran"]) for n, kw in log.events if n == "written_call"],
                         [(True, False), (False, True)])

    def test_a_lowercase_reply_that_starts_like_a_tool_name_is_spoken(self):
        ran = []
        agent, client, speaker, _ = self._desk_agent([[text_chunk("desk work is dull")]], ran)
        run_quietly(agent, "hi")
        self.assertEqual(" ".join(speaker.spoken), "desk work is dull")

    def test_a_reply_that_merely_starts_like_a_tool_name_is_spoken(self):
        ran = []
        agent, client, speaker, _ = self._desk_agent([[text_chunk("Desk work is dull, sir.")]], ran)
        run_quietly(agent, "hi")
        self.assertEqual(speaker.spoken, ["Desk work is dull, sir."])
        self.assertEqual(len(client.calls), 1)

    def test_a_written_call_after_a_line_of_talk_is_made_not_shown(self):
        # live 20 Dec: "I'll get something going for you, sir.\n\nplay_music kind:vibe
        # query:chill" was shown and kept as is, and nothing played
        for pieces in (["[happy] I'll get something going for you, sir.\n\nplay_music kind:vibe query:chill"],
                       ["[happy] I'll get something going for you, sir.", "\n", "\npla",
                        "y_music kind:", "vibe query:", "chill"]):
            with self.subTest(pieces):
                ran = []
                agent, client, speaker, ui = make_agent(
                    [[text_chunk(p) for p in pieces], [text_chunk("[happy] Chill it is.")]],
                    run_tool=lambda n, a: ran.append((n, json.loads(a))) or '{"ok":true}')
                agent.tools = tools.TOOL_SCHEMAS
                run_quietly(agent, "you can play some music")
                self.assertEqual(ran, [("play_music", {"kind": "vibe", "query": "chill"})])
                self.assertEqual(speaker.spoken, ["I'll get something going for you, sir.", "Chill it is."])
                shown = " ".join(e[1] for e in ui.events if e[0] == "response")
                self.assertNotIn("play_music", shown)
                call_msg = next(m for m in agent.messages if m.get("tool_calls"))
                self.assertEqual(call_msg["content"], "I'll get something going for you, sir.")
                self.assertFalse(any("play_music kind" in (m.get("content") or "") for m in agent.messages))

    def _music_agent(self, rounds):
        ran = []
        agent, client, speaker, ui = make_agent(
            [[text_chunk(p) for p in r] for r in rounds],
            run_tool=lambda n, a: ran.append((n, json.loads(a))) or '{"ok":true}')
        agent.tools = tools.TOOL_SCHEMAS + tools.DESK_TOOL_SCHEMAS
        return agent, client, speaker, ui, ran

    @staticmethod
    def _shown(ui):
        return [e[1] for e in ui.events if e[0] == "response"]

    def test_a_written_call_that_ends_the_reply_keeps_the_talk_before_it(self):
        # review: one that's only clear at the end of the stream lost what was said before it
        for text, call in (("On it, sir.\nplay_music query:chill", ("play_music", {"query": "chill"})),
                           ("Sure thing, sir.\ndesk agenda", ("desk", {"action": "agenda"}))):
            with self.subTest(text):
                agent, client, speaker, ui, ran = self._music_agent([[text], ["Done."]])
                run_quietly(agent, "x")
                self.assertEqual(ran, [call])
                said = text.split("\n")[0]
                self.assertEqual(speaker.spoken, [said, "Done."])
                self.assertEqual(self._shown(ui), [said, "Done."])
                self.assertEqual(next(m for m in agent.messages if m.get("tool_calls"))["content"], said)

    def test_the_live_reply_when_the_call_is_forced(self):
        # review: "you can play some music" is forced now, and a forced round is held and
        # parsed whole: the call it wrote on the third line is the one made
        agent, client, speaker, ui, ran = self._music_agent([
            ["[happy] I'll get something going for you, sir.\n\nplay_music kind:vibe query:chill"], ["Chill it is."]])
        run_quietly(agent, "you can play some music", force=tools.music_call("you can play some music"))
        self.assertEqual(ran, [("play_music", {"kind": "vibe", "query": "chill"})])
        self.assertNotIn("play_music", " ".join(self._shown(ui) + speaker.spoken))

    def test_a_written_call_after_a_tagged_line_is_caught(self):
        agent, client, speaker, ui, ran = self._music_agent([
            ["[happy] On it, sir.\n[neutral] play_music kind:vibe query:chill"], ["Done."]])
        run_quietly(agent, "x")
        self.assertEqual(ran, [("play_music", {"kind": "vibe", "query": "chill"})])
        self.assertEqual(self._shown(ui), ["On it, sir.", "Done."])

    def test_talk_already_said_this_turn_is_not_shown_twice(self):
        agent, client, speaker, ui, ran = self._music_agent([[], ["On it, sir.\nplay_music kind:vibe query:chill"], ["Done."]])
        client.scripts[0] = [text_chunk("On it, sir."), tool_chunk(0, "c1", "desk", '{"action":"agenda"}')]
        run_quietly(agent, "x")
        self.assertEqual(self._shown(ui), ["On it, sir.", "Done."])

    def test_talk_before_a_written_call_it_gives_up_on_is_shown_and_kept(self):
        agent, client, speaker, ui, ran = self._music_agent([
            ["Right.\ndesk_add(kind="], ["desk_add(kind="]])
        run_quietly(agent, "x")
        skip = agent_mod.SKIPPED_FORCED_REPLY["desk_add"]
        self.assertEqual(" ".join(speaker.spoken), f"Right. {skip}")
        self.assertEqual(self._shown(ui), [f"Right. {skip}"])
        self.assertEqual(agent.messages[-1]["content"], f"Right. {skip}")

    def test_talk_before_a_written_call_it_cant_read_is_not_said_again_on_the_retry(self):
        ran = []
        agent, client, speaker, ui = self._desk_agent([
            [text_chunk("[neutral] Let me file that.\ndesk_add(kind='spec', text='Dummy's servo')")],
            [text_chunk("Let me file that."), tool_chunk(0, "c1", "desk_add", '{"kind":"spec","text":"x"}')],
            [text_chunk("[happy] Filed.")],
        ], ran)
        run_quietly(agent, "Dummy's wrist servo is an MG996R now")
        self.assertEqual(len(ran), 1)
        self.assertEqual(client.calls[1]["tool_choice"], "required")
        self.assertEqual(speaker.spoken, ["Let me file that.", "Filed."])
        # review: it was spoken but never shown or kept
        self.assertEqual(self._shown(ui), ["Let me file that.", "Filed."])
        self.assertEqual(next(m for m in agent.messages if m.get("tool_calls"))["content"], "Let me file that.")

    def test_later_lines_that_only_start_like_a_tool_are_spoken(self):
        ran = []
        agent, client, speaker, ui = self._desk_agent(
            [[text_chunk("All quiet today.\n"), text_chunk("desk is clear, go play")]], ran)
        agent.tools = tools.DESK_TOOL_SCHEMAS
        run_quietly(agent, "anything due?")
        self.assertEqual(ran, [])
        self.assertEqual(agent.messages[-1]["content"], "All quiet today.\ndesk is clear, go play")
        self.assertEqual(len(client.calls), 1)

    def test_a_brace_form_written_call_is_never_spoken_and_is_made(self):
        # QA 9 Dec (R15): unforced, Gemma wrote desk_add{...} as text, then claimed it was
        # done; the whole reply was spoken and nothing was saved (10/10, then 9/50)
        ran = []
        agent, client, speaker, ui = self._desk_agent([
            [text_chunk("[neutral] desk_add{kind: 'reminder', remind: '2026-12-09 00:30', "
                        "text: 'Turn off the soldering iron'}\n\n"
                        "[happy] I've added that to your desk.")],
            [text_chunk("[happy] Set for half past midnight.")],
        ], ran)
        agent.tools = tools.DESK_TOOL_SCHEMAS
        run_quietly(agent, "remind me in 2 hours to turn off the soldering iron")

        self.assertEqual([(n, json.loads(a)) for n, a in ran],
                         [("desk_add", {"kind": "reminder", "remind": "2026-12-09 00:30",
                                        "text": "Turn off the soldering iron"})])
        self.assertEqual(speaker.spoken, ["Set for half past midnight."])
        self.assertFalse([e for e in ui.events if e[0] == "response" and "desk_add" in e[1]])
        self.assertEqual(len(client.calls), 2)

    def test_a_brace_form_call_with_gemmas_quote_tokens_streamed_in_pieces_is_made(self):
        # seen live in the QA harness: desk_add{due:<|"|>...<|"|>,kind:<|"|>reminder<|"|>,...}
        ran = []
        agent, client, speaker, ui = self._desk_agent([
            [text_chunk("desk_add"), text_chunk('{due:<|"|>2026-12-09 00:30<|"|>,'),
             text_chunk('kind:<|"|>reminder<|"|>,text:<|"|>Turn off the soldering iron<|"|>}')],
            [text_chunk("Done.")],
        ], ran)
        agent.tools = tools.DESK_TOOL_SCHEMAS
        run_quietly(agent, "remind me in 2 hours to turn off the soldering iron")

        self.assertEqual([(n, json.loads(a)) for n, a in ran],
                         [("desk_add", {"due": "2026-12-09 00:30", "kind": "reminder",
                                        "text": "Turn off the soldering iron"})])
        self.assertEqual(speaker.spoken, ["Done."])

    def test_a_brace_form_call_streamed_one_character_at_a_time_is_made(self):
        # review: HiddenChannelFilter holds back a "<|" that could open <|channel>; the
        # <|"|> tokens must still come through whole, wherever the chunks split
        written = ('[neutral] desk_add{kind:<|"|>reminder<|"|>,remind:<|"|>2026-12-09 00:30<|"|>,'
                   'text:<|"|>Turn off the soldering iron<|"|>}\n\n[happy] Added.')
        ran = []
        agent, client, speaker, ui = self._desk_agent([
            [text_chunk(c) for c in written],
            [text_chunk("Done.")],
        ], ran)
        agent.tools = tools.DESK_TOOL_SCHEMAS
        run_quietly(agent, "remind me in 2 hours to turn off the soldering iron")

        self.assertEqual([(n, json.loads(a)) for n, a in ran],
                         [("desk_add", {"kind": "reminder", "remind": "2026-12-09 00:30",
                                        "text": "Turn off the soldering iron"})])
        self.assertEqual(speaker.spoken, ["Done."])

    def test_a_brace_form_call_it_cant_read_is_retried_forced(self):
        ran = []
        agent, client, speaker, ui = self._desk_agent([
            [text_chunk("desk_add{kind: 'reminder', text: ")],
            [tool_chunk(0, "c1", "desk_add", '{"kind":"reminder","text":"iron"}')],
            [text_chunk("Set.")],
        ], ran)
        agent.tools = tools.DESK_TOOL_SCHEMAS
        run_quietly(agent, "remind me in 2 hours to turn off the soldering iron")

        self.assertEqual(ran, [("desk_add", '{"kind":"reminder","text":"iron"}')])
        self.assertEqual(speaker.spoken, ["Set."])
        self.assertEqual(client.calls[1]["tool_choice"], "required")

    def test_a_forced_round_written_in_brace_form_is_made(self):
        ran = []
        agent, client, speaker, ui = self._desk_agent([
            [text_chunk("desk_add{kind: 'task', text: 'order flux'}")],
            [text_chunk("Added.")],
        ], ran)
        agent.tools = tools.DESK_TOOL_SCHEMAS
        run_quietly(agent, "add order flux to my list", force=ForcedCall("desk_add", None))

        self.assertEqual([(n, json.loads(a)) for n, a in ran],
                         [("desk_add", {"kind": "task", "text": "order flux"})])
        self.assertEqual(speaker.spoken, ["Added."])

    def test_a_reply_with_braces_in_prose_is_still_spoken(self):
        ran = []
        agent, client, speaker, _ = self._desk_agent(
            [[text_chunk("{kind: reminder} is how the desk files it, sir.")]], ran)
        agent.tools = tools.DESK_TOOL_SCHEMAS
        run_quietly(agent, "how do reminders work?")
        self.assertEqual(ran, [])
        self.assertEqual(speaker.spoken, ["{kind: reminder} is how the desk files it, sir."])

    def test_skipped_forced_call_without_fallback_says_it_wasnt_done(self):
        # "remember it": only the model knows what to save. If it skips the call anyway,
        # its "I've saved it" must not reach Tudor (seen live: three false claims in a row)
        agent, client, speaker, ui = make_agent([[text_chunk("[focused] I've saved the UI bug.")],
                                                 [text_chunk("[focused] Saved it, sir.")]])
        run_quietly(agent, "remember it", force=ForcedCall("memory_remember", None))

        self.assertEqual(len(client.calls), 2)  # retried once with only memory_remember
        self.assertNotIn("Saved it, sir", " ".join(speaker.spoken))
        self.assertNotIn("saved the UI bug", " ".join(speaker.spoken))
        self.assertIn(("response", agent_mod.SKIPPED_FORCED_REPLY["memory_remember"], "skeptical"),
                      ui.events)
        self.assertEqual(agent.messages[-1],
                         {"role": "assistant", "content": agent_mod.SKIPPED_FORCED_REPLY["memory_remember"]})

    def test_pinned_forced_args_win_over_the_models(self):
        # seen live: "add this to my qwerty bench test playlist" -> the model called create
        ran = []
        agent, _, _, _ = make_agent([
            [tool_chunk(0, "c1", "music_playlist",
                        '{"action":"create","name":"Qwerty Bench Test","vibe":"chill"}')],
            [text_chunk("Added.")],
        ], run_tool=lambda n, a: ran.append((n, json.loads(a))) or '{"added":"x"}')
        force = ForcedCall("music_playlist", {"action": "add", "name": "qwerty bench test"},
                           pinned=("action",))
        run_quietly(agent, "add this to my qwerty bench test playlist", force=force)
        self.assertEqual(ran, [("music_playlist", {"action": "add", "name": "Qwerty Bench Test",
                                                   "vibe": "chill"})])
        call = next(m for m in agent.messages if m.get("tool_calls"))["tool_calls"][0]
        self.assertEqual(json.loads(call["function"]["arguments"])["action"], "add")

    def test_a_pinned_call_without_a_name_gets_the_forced_one(self):
        ran = []
        agent, _, _, _ = make_agent([
            [tool_chunk(0, "c1", "music_playlist", '{"action":"create"}')],
            [text_chunk("Added.")],
        ], run_tool=lambda n, a: ran.append(json.loads(a)) or '{"added":"x"}')
        force = ForcedCall("music_playlist", {"action": "add", "name": "gym"}, pinned=("action",))
        run_quietly(agent, "add this to my gym playlist", force=force)
        self.assertEqual(ran, [{"action": "add", "name": "gym"}])

    def test_unpinned_or_agreeing_calls_are_left_as_the_model_made_them(self):
        for force, args in ((ForcedCall("get_weather", {"day": 0}), '{"day":2}'),
                            (ForcedCall("music_playlist", {"action": "add", "name": "gym"},
                                        pinned=("action",)), '{"action":"add","name":"Gym Mix"}')):
            with self.subTest(force=force.name):
                ran = []
                agent, _, _, _ = make_agent([
                    [tool_chunk(0, "c1", force.name, args)], [text_chunk("Done.")],
                ], run_tool=lambda n, a: ran.append(a) or "{}")
                run_quietly(agent, "x", force=force)
                self.assertEqual(ran, [args])

    def pinned_run(self, chunks, name="qwerty bench test"):
        """A turn forced as music_playlist add to `name` (as tools.forced_call makes it)."""
        ran, log = [], RecordingLogger()
        agent, _, _, _ = make_agent([chunks, [text_chunk("Done.")]],
                                    run_tool=lambda n, a: ran.append(json.loads(a)) or "{}", log=log)
        force = ForcedCall("music_playlist", {"action": "add", "name": name}, pinned=("action",))
        run_quietly(agent, f"add this to my {name} playlist", force=force)
        return ran, [kw for kind, kw in log.events if kind == "tool_call"]

    def test_a_pin_rewrite_is_in_the_session_log(self):
        ran, logged = self.pinned_run(
            [tool_chunk(0, "c1", "music_playlist", '{"action":"create","name":"Qwerty Bench Test"}')])
        self.assertEqual(ran, [{"action": "add", "name": "Qwerty Bench Test"}])
        self.assertEqual(logged[0]["pinned_from"], {"action": "create"})
        self.assertEqual(json.loads(logged[0]["args"])["action"], "add")

    def test_two_playlist_calls_are_left_alone(self):
        # "add this to my gym playlist and make me a chill one": both calls are meant
        ran, logged = self.pinned_run(
            [tool_chunk(0, "c1", "music_playlist", '{"action":"add","name":"gym"}'),
             tool_chunk(1, "c2", "music_playlist", '{"action":"create","vibe":"chill"}')],
            name="gym")
        self.assertEqual(ran, [{"action": "add", "name": "gym"}, {"action": "create", "vibe": "chill"}])
        self.assertTrue(all("pinned_from" not in kw for kw in logged))

    def test_a_call_for_another_playlist_is_left_alone(self):
        ran, logged = self.pinned_run(
            [tool_chunk(0, "c1", "music_playlist", '{"action":"create","name":"Chill Mix","vibe":"chill"}')],
            name="gym")
        self.assertEqual(ran, [{"action": "create", "name": "Chill Mix", "vibe": "chill"}])
        self.assertNotIn("pinned_from", logged[0])

    def test_forced_round_preamble_is_spoken_once_the_call_is_confirmed(self):
        agent, _, speaker, ui = make_agent([
            [text_chunk("Let me check, sir."), tool_chunk(0, "c1", "get_weather", "{}")],
            [text_chunk("It's 3 degrees.")],
        ])
        run_quietly(agent, "weather?", force=ForcedCall("get_weather", {"day": 0}))
        self.assertEqual(speaker.spoken, ["Let me check, sir.", "It's 3 degrees."])
        self.assertIn(("response", "Let me check, sir.", "neutral"), ui.events)

    def test_stale_tool_exchanges_are_dropped_after_the_turn(self):
        # Regression: with an old weather exchange in the history, Gemma answered weather
        # follow-ups from it (no tool call, no card) and LM Studio ignored
        # tool_choice="required".
        agent, client, _, _ = make_agent([
            [text_chunk("Let me check, sir."), tool_chunk(0, "c1", "get_weather", "{}"),
             tool_chunk(1, "c2", "other_tool", "{}")],
            [text_chunk("It's 3 degrees.")],
        ], run_tool=lambda n, a: f'{{"from":"{n}"}}')
        agent.stale_tools = frozenset({"get_weather"})
        run_quietly(agent, "weather?")

        # The follow-up round within the turn still saw the real result...
        self.assertIn('{"from":"get_weather"}', client.calls[1]["messages"][-2]["content"])
        # ...but afterwards only the other tool's exchange remains
        tool_msgs = [m for m in agent.messages if m["role"] == "tool"]
        self.assertEqual([m["tool_call_id"] for m in tool_msgs], ["c2"])
        calls = agent.messages[2]["tool_calls"]
        self.assertEqual([c["function"]["name"] for c in calls], ["other_tool"])

    def test_dropping_an_exchange_folds_the_preamble_into_the_answer(self):
        agent, _, _, _ = make_agent([
            [text_chunk("Good afternoon, sir."), tool_chunk(0, "c1", "get_weather", "{}")],
            [text_chunk("It's 3 degrees.")],
        ])
        agent.stale_tools = frozenset({"get_weather"})
        run_quietly(agent, "hi, what's the weather")
        self.assertEqual(agent.messages[1:], [
            {"role": "user", "content": "hi, what's the weather"},
            {"role": "assistant", "content": "Good afternoon, sir. It's 3 degrees."},
        ])

    def test_tool_results_reach_the_hook(self):
        seen = []
        agent, _, _, _ = make_agent([
            [tool_chunk(0, "c1", "get_weather", "{}")],
            [text_chunk("Sunny.")],
        ], run_tool=lambda n, a: '{"temp_c":21}')
        agent.on_tool_result = lambda name, result: seen.append((name, result))
        run_quietly(agent, "weather?")
        self.assertEqual(seen, [("get_weather", '{"temp_c":21}')])

    def test_broken_hook_does_not_break_the_turn(self):
        agent, _, _, ui = make_agent([
            [tool_chunk(0, "c1", "get_weather", "{}")],
            [text_chunk("Sunny.")],
        ])
        agent.on_tool_result = lambda name, result: 1 / 0
        run_quietly(agent, "weather?")
        self.assertIn(("response", "Sunny.", "neutral"), ui.events)

    def test_error_messages(self):
        import httpx
        import openai

        req = httpx.Request("POST", "http://x")
        conn = openai.APIConnectionError(request=req)
        status = openai.APIStatusError("bad", response=httpx.Response(500, request=req), body=None)
        self.assertIn("couldn't reach", agent_mod.describe_error(conn))
        self.assertIn("500", agent_mod.describe_error(status))
        self.assertIn("ValueError", agent_mod.describe_error(ValueError("x")))


class MemoryNoteTests(unittest.TestCase):
    NOTE = "saved to lumen-project: first KPI is MRR"

    def user_contents(self, client):
        return [[m["content"] for m in call["messages"] if m["role"] == "user"][-1]
                for call in client.calls]

    def test_memory_notes_prefix_the_next_user_message(self):
        agent, client, _, _ = make_agent([[text_chunk("MRR, sir.")], [text_chunk("Anytime.")]])
        agent.note_memory_change(self.NOTE)
        run_quietly(agent, "what's my first KPI?")
        self.assertEqual(self.user_contents(client)[0],
                         "[Memory changed since your last reply: saved to lumen-project: "
                         "first KPI is MRR]\n\nwhat's my first KPI?")
        run_quietly(agent, "thanks")  # used once
        self.assertEqual(self.user_contents(client)[1], "thanks")

    def test_several_notes_are_joined(self):
        agent, client, _, _ = make_agent([[text_chunk("ok")]])
        agent.note_memory_change("a")
        agent.note_memory_change("b")
        run_quietly(agent, "hi")
        self.assertEqual(self.user_contents(client)[0],
                         "[Memory changed since your last reply: a | b]\n\nhi")

    def test_attached_notes_come_after_memory_changes(self):
        class Attacher:
            released = []

            def attach(self, text):
                return ("[From your memory, note 'dummy-robot':\n- PCA9685]", ["dummy-robot"])

            def release(self, slugs):
                self.released.extend(slugs)

        att = Attacher()
        agent, client, _, _ = make_agent([[text_chunk("ok")], ConnectionError("down")],
                                         note_attacher=att)
        agent.note_memory_change("a")
        run_quietly(agent, "dummy?")
        self.assertEqual(self.user_contents(client)[0],
                         "[Memory changed since your last reply: a]\n\n"
                         "[From your memory, note 'dummy-robot':\n- PCA9685]\n\ndummy?")
        run_quietly(agent, "dummy again")  # fails: the note goes back for the next turn
        self.assertEqual(att.released, ["dummy-robot"])

    def test_stamp_comes_first(self):
        agent, client, _, _ = make_agent([[text_chunk("ok")]])
        run_quietly(agent, "hi", stamp="[10:32 PM \u00b7 FOCUS]")
        self.assertEqual(self.user_contents(client)[0], "[10:32 PM \u00b7 FOCUS] hi")

    def test_notes_match_the_message_not_the_stamp(self):
        # A note keyed "focus" must not attach just because the stamp says FOCUS
        class Attacher:
            seen = []

            def attach(self, text):
                self.seen.append(text)
                return ("[From your memory, note 'dummy-robot':\n- PCA9685]", ["dummy-robot"])

            def release(self, slugs):
                pass

        att = Attacher()
        agent, client, _, _ = make_agent([[text_chunk("ok")]], note_attacher=att)
        agent.note_memory_change("a")
        run_quietly(agent, "dummy?", stamp="[10:32 PM \u00b7 FOCUS]")
        self.assertEqual(att.seen, ["dummy?"])
        self.assertEqual(self.user_contents(client)[0],
                         "[10:32 PM \u00b7 FOCUS] [Memory changed since your last reply: a]\n\n"
                         "[From your memory, note 'dummy-robot':\n- PCA9685]\n\ndummy?")

    def test_memory_notes_survive_a_failed_turn(self):
        agent, client, _, _ = make_agent([ConnectionError("down"), [text_chunk("ok")]])
        agent.note_memory_change("a")
        run_quietly(agent, "hi")
        agent.note_memory_change("b")
        run_quietly(agent, "again")
        self.assertEqual(self.user_contents(client)[1],
                         "[Memory changed since your last reply: a | b]\n\nagain")

    def test_a_tablet_note_rides_on_the_next_turn_and_stays(self):
        line = '[Tudor typed on the tablet at 14:02: "M3 x 12, four of them"]'
        agent, client, _, _ = make_agent([[text_chunk("Got it.")], [text_chunk("M3.")]])
        agent.note_memory_change("a")
        agent.note_for_next_turn(line)
        run_quietly(agent, "hi", hint="[a seed]")
        self.assertEqual(self.user_contents(client)[0],
                         f"[Memory changed since your last reply: a]\n\n{line}\n\nhi\n\n[a seed]")
        run_quietly(agent, "what did I just write?")
        self.assertEqual(self.user_contents(client)[1], "what did I just write?")
        history = [m["content"] for m in agent.messages if m["role"] == "user"]
        self.assertIn(line, history[0])  # the hint went, the note stayed
        self.assertNotIn("[a seed]", history[0])

    def test_a_tablet_note_survives_a_failed_turn(self):
        agent, client, _, _ = make_agent([ConnectionError("down"), [text_chunk("ok")]])
        agent.note_for_next_turn("[n]")
        run_quietly(agent, "hi")
        run_quietly(agent, "again")
        self.assertEqual(self.user_contents(client)[1], "[n]\n\nagain")


class ContextSizeTests(unittest.TestCase):
    def test_usage_chunk_sets_context_tokens(self):
        agent, client, _, _ = make_agent([[text_chunk("Hi."), usage_chunk(9000, 50)]])
        run_quietly(agent, "hi")
        # The server's prompt count plus the reply appended after it, scaled by the ratio
        # (within rounding: estimating a list isn't exactly additive)
        reply = estimate_tokens([{"role": "assistant", "content": "Hi."}])
        self.assertAlmostEqual(agent.context_tokens(), 9000 + agent.token_ratio * reply, delta=3)
        self.assertEqual(client.calls[0]["stream_options"], {"include_usage": True})

    def test_reasoning_tokens_do_not_count(self):
        # At high effort completion_tokens includes thinking that never enters the history
        agent, _, _, _ = make_agent([[text_chunk("Hi."), usage_chunk(6000, 3600)]], compact_at=9500)
        run_quietly(agent, "hi")
        self.assertLess(agent.context_tokens(), 6100)

    def test_context_tokens_falls_back_to_estimate(self):
        agent, _, _, _ = make_agent([[text_chunk("Hi.")]])
        run_quietly(agent, "hi")
        self.assertIsNone(agent.last_usage)
        self.assertEqual(
            agent.context_tokens(),
            estimate_tokens(agent.messages) + estimate_tokens(agent.tools),
        )

    def test_ratio_is_learned_from_the_server(self):
        agent, client, _, _ = make_agent([])

        def responder(kwargs):  # the server counts 80% of what the estimate says was sent
            sent = estimate_tokens(kwargs["messages"]) + estimate_tokens(kwargs["tools"])
            return iter([text_chunk("Hi."), usage_chunk(round(sent * 0.8), 5)])

        client.responder = responder
        run_quietly(agent, "hi")
        self.assertAlmostEqual(agent.token_ratio, 0.8, places=2)

    def test_count_drops_when_the_history_shrinks(self):
        agent, _, _, _ = make_agent([[text_chunk("Hi."), usage_chunk(9000, 5)]])
        prefill(agent, 2)
        run_quietly(agent, "hi")
        before = agent.context_tokens()
        removed = estimate_tokens(agent.messages[1:3])
        del agent.messages[1:3]
        # within rounding: estimating a list isn't exactly additive
        self.assertAlmostEqual(before - agent.context_tokens(),
                               agent.token_ratio * removed, delta=3)

    def test_stale_tool_exchange_is_not_counted_after_the_turn(self):
        # get_weather is stale: its big result leaves the history once the turn is over
        agent, _, _, _ = make_agent(
            [[tool_chunk(0, "c1", "get_weather", "{}"), usage_chunk(5000, 5)],
             [text_chunk("Sunny."), usage_chunk(8000, 5)]],
            run_tool=lambda name, args: "w" * 6000,
            stale_tools=frozenset({"get_weather"}),
        )
        run_quietly(agent, "weather?")
        self.assertLess(agent.context_tokens(), 8000)

    def test_forced_round_counts_every_tool_once(self):
        # A forced request sends every schema, as the next normal one does: none to add back
        agent, client, _, _ = make_agent([[text_chunk("Hi."), usage_chunk(3000, 5)],
                                          [text_chunk("Mild."), usage_chunk(3000, 5)]])
        run_quietly(agent, "hi", force=ForcedCall("get_weather", {"day": 0}))  # answered with text
        self.assertTrue(agent.last_turn_ok)
        self.assertEqual(client.calls[0]["tools"], agent.tools)
        self.assertLess(agent.context_tokens() - agent.last_usage,
                        estimate_tokens(agent.tools) // 2)

    def test_a_narrowed_retry_counts_the_schemas_it_left_out(self):
        # the retry of a skipped forced call sends one tool; the next request sends them all
        agent, client, _, _ = make_agent([[text_chunk("Hi."), usage_chunk(3000, 5)],
                                          [text_chunk("Hi."), usage_chunk(2000, 5)]])
        run_quietly(agent, "hi", force=ForcedCall("get_weather", None))
        self.assertEqual(len(client.calls[1]["tools"]), 1)
        left_out = estimate_tokens(agent.tools) - estimate_tokens(client.calls[1]["tools"])
        self.assertGreater(agent.context_tokens() - agent.last_usage, left_out // 2)

    def test_rolled_back_turn_leaves_the_count_as_it_was(self):
        agent, _, _, _ = make_agent([[text_chunk("Hi."), usage_chunk(5000, 5)],
                                     ConnectionError("down")])
        run_quietly(agent, "hi")
        before = agent.context_tokens()
        run_quietly(agent, "again")
        self.assertEqual(agent.context_tokens(), before)

    def test_tools_off_round_counts_the_schemas_it_did_not_send(self):
        # With tool_choice "none" the server leaves the tool schemas out of the prompt
        # (measured on LM Studio: 26 tokens instead of 1175); the next normal request has them
        agent, client, _, _ = make_agent([])

        def responder(kwargs):  # counted at 80% of the messages alone
            return iter([text_chunk("Hi."),
                         usage_chunk(round(0.8 * estimate_tokens(kwargs["messages"])), 5)])

        client.responder = responder
        run_quietly(agent, "hi", tools=False)
        self.assertEqual(client.calls[-1]["tool_choice"], "none")
        self.assertEqual(agent.token_ratio, 1.0)  # a prompt without tools says nothing about them
        self.assertGreater(agent.context_tokens() - agent.last_usage,
                           estimate_tokens(agent.tools) // 2)

    @staticmethod
    def preheat_estimate(agent) -> int:
        return (estimate_tokens([agent.messages[0], {"role": "user", "content": "."}])
                + estimate_tokens(agent.tools))

    def test_preheat_measures_the_fixed_part(self):
        agent, client, _, ui = make_agent([], compact_at=16000)
        client.scripts = [completion("", prompt_tokens=round(self.preheat_estimate(agent) * 0.8))]
        agent.preheat()
        self.assertEqual(agent.base_tokens, round(self.preheat_estimate(agent) * 0.8))
        self.assertAlmostEqual(agent.token_ratio, 0.8, places=2)
        self.assertEqual(ui.contexts[-1], (0, 16000 - agent.base_tokens))

    def test_preheat_keeps_a_ratio_measured_in_conversation(self):
        agent, client, _, _ = make_agent([])

        def responder(kwargs):  # a turn the server counts at 80% of the estimate
            sent = estimate_tokens(kwargs["messages"]) + estimate_tokens(kwargs["tools"])
            return iter([text_chunk("Hi."), usage_chunk(round(sent * 0.8), 5)])

        client.responder = responder
        run_quietly(agent, "hi")
        client.responder = None  # then a late preheat that would say 1.2
        client.scripts = [completion("", prompt_tokens=round(self.preheat_estimate(agent) * 1.2))]
        agent.preheat()
        self.assertAlmostEqual(agent.token_ratio, 0.8, places=2)

    def test_the_first_turn_waits_for_the_preheat(self):
        # Seen live 11 Dec: the hello was sent beside the preheat, both read the whole prompt
        # at once on a cold cache and the hello took 30 s; after the preheat it's ~17 s
        agent, client, _, _ = make_agent([])
        release, order = threading.Event(), []

        def responder(kwargs):
            if kwargs.get("max_tokens") == 1:
                release.wait(5)
                order.append("preheat")
                return completion("", prompt_tokens=100)
            order.append("turn")
            return iter([text_chunk("Hi."), usage_chunk(120, 5)])

        client.responder = responder
        agent.preheat_async()
        turn = threading.Thread(target=run_quietly, args=(agent, "hi"))
        turn.start()
        time.sleep(0.05)
        self.assertEqual(order, [])  # the turn is held while the preheat runs
        release.set()
        turn.join(5)
        self.assertEqual(order, ["preheat", "turn"])

    def test_a_turn_waits_for_the_preheat_only_so_long(self):
        agent, client, _, _ = make_agent([])
        release = threading.Event()
        self.addCleanup(release.set)

        def responder(kwargs):
            if kwargs.get("max_tokens") == 1:
                release.wait(5)
                return completion("", prompt_tokens=100)
            return iter([text_chunk("Hi."), usage_chunk(120, 5)])

        client.responder = responder
        with mock.patch("agent.PREHEAT_WAIT_S", 0.05):
            agent.preheat_async()
            started = time.monotonic()
            run_quietly(agent, "hi")
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(agent.last_reply(), "Hi.")

    def test_a_turn_without_a_preheat_does_not_wait(self):
        agent, _, _, _ = make_agent([[text_chunk("Hi.")]])
        with mock.patch("agent.PREHEAT_WAIT_S", 60):
            started = time.monotonic()
            run_quietly(agent, "hi")
        self.assertLess(time.monotonic() - started, 1)

    def test_failed_preheat_falls_back_to_the_estimate(self):
        agent, _, _, ui = make_agent([ConnectionError("down")], compact_at=16000)
        agent.preheat()
        self.assertIsNone(agent.base_tokens)
        fixed = estimate_tokens(agent.messages[:1]) + estimate_tokens(agent.tools)
        agent.report_context()
        self.assertEqual(ui.contexts[-1], (0, 16000 - fixed))

    def test_ring_counts_only_the_conversation(self):
        agent, _, _, ui = make_agent([completion("", prompt_tokens=4000),
                                      [text_chunk("Hi."), usage_chunk(4600, 5)]])
        agent.preheat()
        run_quietly(agent, "hi")
        self.assertEqual(ui.contexts[-1][0], agent.context_tokens() - 4000)

    def test_ring_is_full_when_the_fixed_part_exceeds_compact_at(self):
        agent, _, _, ui = make_agent([], compact_at=10)
        agent.report_context()  # no conversation yet: still full, compaction is due
        tokens, limit = ui.contexts[-1]
        self.assertEqual(limit, 1)
        self.assertGreaterEqual(tokens, limit)

    def test_preheat_racing_a_turn_keeps_the_turns_ratio(self):
        # The turn's usage lands while the preheat is working out its own ratio
        agent, client, _, _ = make_agent([])
        preheat_sent = self.preheat_estimate(agent)

        def responder(kwargs):
            if kwargs.get("stream"):  # the turn, counted at 0.8
                sent = estimate_tokens(kwargs["messages"]) + estimate_tokens(kwargs["tools"])
                return iter([text_chunk("Hi."), usage_chunk(round(sent * 0.8), 5)])
            return completion("", prompt_tokens=round(preheat_sent * 1.2))

        client.responder = responder
        real_estimate = agent_mod.estimate_tokens
        turned = []

        def estimate_during_preheat(obj):
            # the preheat's first estimate: the whole turn runs right here
            # only the preheat's own thread: a thread left over from an earlier test (or the
            # turn's own) calling estimate_tokens first made this flake in full-suite runs
            if threading.current_thread() is preheater and not turned:
                turned.append(True)
                runner = threading.Thread(target=run_quietly, args=(agent, "hi"))
                runner.start()
                runner.join(timeout=0.3)
            return real_estimate(obj)

        preheater = threading.Thread(target=agent.preheat)
        agent_mod.estimate_tokens = estimate_during_preheat
        try:
            preheater.start()
            preheater.join(timeout=5)
        finally:
            agent_mod.estimate_tokens = real_estimate
        self.assertTrue(turned)
        self.assertAlmostEqual(agent.token_ratio, 0.8, places=2)

    def test_a_late_report_never_overwrites_a_newer_one(self):
        # The preheat's report and the end of a turn's report race: the last one sent
        # must be the current figure
        agent, client, _, ui = make_agent([completion("", prompt_tokens=4000),
                                           [text_chunk("Hi."), usage_chunk(4600, 5)]])
        record = ui.context
        runner = threading.Thread(target=run_quietly, args=(agent, "hi"))

        def context(tokens, limit):
            if threading.current_thread() is not threading.main_thread() and not runner.is_alive() \
                    and not ui.contexts:  # the preheat's report: the turn finishes meanwhile
                runner.start()
                runner.join(timeout=0.3)
            record(tokens, limit)

        ui.context = context
        preheater = threading.Thread(target=agent.preheat)
        preheater.start()
        preheater.join(timeout=5)
        runner.join(timeout=5)
        self.assertEqual(ui.contexts[-1], (agent.conversation_tokens(), agent.compact_at - 4000))


class AgentLoggingTests(unittest.TestCase):
    def test_plain_reply_is_logged(self):
        log = RecordingLogger()
        agent, _, _, _ = make_agent([[text_chunk("[happy] Hello there.")]], log=log)
        run_quietly(agent, "hi")
        self.assertEqual(log.events, [("assistant", {"text": "Hello there.", "expression": "happy"})])

    def test_tool_turn_is_logged_in_order(self):
        log = RecordingLogger()
        agent, _, _, _ = make_agent([
            [text_chunk("Let me check."), tool_chunk(0, "c1", "get_weather", "{}")],
            [text_chunk("It's 3 degrees.")],
        ], run_tool=lambda n, a: '{"temp_c":3}', log=log)
        run_quietly(agent, "weather?")

        self.assertEqual([e[0] for e in log.events], ["assistant", "tool_call", "tool_result", "assistant"])
        self.assertEqual(log.events[1][1], {"call_id": "c1", "name": "get_weather", "args": "{}"})
        self.assertEqual(log.events[2][1]["result"], '{"temp_c":3}')  # raw, no ALREADY_SAID_NOTE
        self.assertEqual(log.events[3][1]["text"], "It's 3 degrees.")

    def test_failed_turn_is_logged(self):
        log = RecordingLogger()
        agent, _, _, _ = make_agent([ConnectionError("down")], log=log)
        run_quietly(agent, "hi")
        self.assertEqual(log.events, [("turn_error", {
            "error": "ConnectionError: down",
            "reply": agent_mod.describe_error(ConnectionError("down")),
        })])

    def test_turn_failing_after_a_tool_marks_the_rollback(self):
        log = RecordingLogger()
        agent, _, _, _ = make_agent([
            [tool_chunk(0, "c1", "get_weather", "{}")],
            TimeoutError("slow"),
        ], log=log)
        run_quietly(agent, "weather?")
        self.assertEqual([e[0] for e in log.events], ["tool_call", "tool_result", "turn_error"])


def statuses(ui) -> list[str]:
    return [e[1] for e in ui.events if e[0] == "status"]


def prefill(agent: Agent, turns: int, size: int = 1200):
    for i in range(turns):
        agent.messages.append({"role": "user", "content": f"u{i} " + "x" * size})
        agent.messages.append({"role": "assistant", "content": f"a{i} " + "x" * size})


class MaybeCompactTests(unittest.TestCase):
    def test_maybe_compact_noop_under_threshold(self):
        agent, client, _, ui = make_agent([[text_chunk("Okay.")]])
        run_quietly(agent, "hi")
        self.assertFalse(agent.maybe_compact())
        self.assertEqual(len(client.calls), 1)
        self.assertNotIn("compacting", statuses(ui))

    def test_maybe_compact_over_threshold(self):
        log = RecordingLogger()
        agent, client, _, ui = make_agent(
            [[text_chunk("Okay."), usage_chunk(9600, 10)], completion("FACTS: x")],
            log=log, compact_at=9500,
        )
        prefill(agent, 12)
        run_quietly(agent, "hi")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(agent.maybe_compact())

        self.assertEqual(statuses(ui)[-2:], ["compacting", "idle"])
        self.assertEqual(log.events[-1], ("compaction", {"summary": "FACTS: x"}))
        self.assertLess(agent.context_tokens(), 9500)
        self.assertEqual(agent.messages[1]["content"], compaction.SUMMARY_PREFIX + "FACTS: x")

    def test_context_is_reported_after_each_turn_and_compaction(self):
        agent, _, _, ui = make_agent(
            [[text_chunk("Okay."), usage_chunk(9600, 10)], completion("FACTS: x")],
            compact_at=9500,
        )
        prefill(agent, 12)
        run_quietly(agent, "hi")
        before = agent.conversation_tokens()
        self.assertEqual(ui.contexts[-1], (before, 9500 - agent.fixed_tokens()))
        with contextlib.redirect_stdout(io.StringIO()):
            agent.maybe_compact()
        tokens, limit = ui.contexts[-1]
        self.assertEqual(limit, 9500 - agent.fixed_tokens())
        self.assertLess(tokens, before)  # the ring drops once the history is folded

    def test_failed_summary_keeps_history_under_the_limit(self):
        agent, _, _, _ = make_agent(
            [[text_chunk("Okay."), usage_chunk(9600, 10)], ConnectionError("down")],
            compact_at=9500, context_limit=16384,
        )
        prefill(agent, 12)
        run_quietly(agent, "hi")
        before = len(agent.messages)
        with contextlib.redirect_stdout(io.StringIO()):
            agent.maybe_compact()
        self.assertEqual(len(agent.messages), before)

    def test_failed_summary_drops_near_the_limit(self):
        agent, _, _, _ = make_agent(
            [[text_chunk("Okay."), usage_chunk(14000, 10)], ConnectionError("down")],
            compact_at=9500, context_limit=16384,
        )
        prefill(agent, 12)
        run_quietly(agent, "hi")
        before = len(agent.messages)
        with contextlib.redirect_stdout(io.StringIO()):
            agent.maybe_compact()
        self.assertLess(len(agent.messages), before)
        self.assertEqual(agent.messages[1]["role"], "user")

    def test_compaction_dumps_are_numbered(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            prefix = Path(tmp) / "2026-11-26_153012"
            agent, _, _, _ = make_agent(
                [[text_chunk("Okay."), usage_chunk(9600, 10)], completion("FACTS: x")],
                compact_at=9500, compaction_dump=prefix,
            )
            prefill(agent, 12)
            run_quietly(agent, "hi")
            with contextlib.redirect_stdout(io.StringIO()):
                agent.maybe_compact()
            self.assertTrue((Path(tmp) / "2026-11-26_153012.compaction-1.txt").exists())

    def test_manual_compaction_ignores_the_threshold(self):
        agent, client, _, ui = make_agent(
            [[text_chunk("Okay.")], completion("FACTS: x")], compact_at=9500,
        )
        prefill(agent, 3, size=100)
        run_quietly(agent, "latest")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(agent.maybe_compact(force=True))
        # Everything but the latest exchange is folded into the summary
        self.assertEqual([m["role"] for m in agent.messages],
                         ["system", "user", "assistant", "user", "assistant"])
        self.assertEqual(agent.messages[3]["content"], "latest")
        self.assertEqual(statuses(ui)[-2:], ["compacting", "idle"])

    def test_manual_compaction_with_a_single_turn_does_nothing(self):
        agent, client, _, ui = make_agent([[text_chunk("Okay.")]])
        run_quietly(agent, "hi")
        self.assertFalse(agent.maybe_compact(force=True))
        self.assertEqual(len(client.calls), 1)
        self.assertNotIn("compacting", statuses(ui))

    def test_nothing_to_fold_means_no_pill(self):
        agent, client, _, ui = make_agent([[text_chunk("Okay.")]], compact_at=10)
        run_quietly(agent, "hi")
        self.assertFalse(agent.maybe_compact())
        self.assertEqual(len(client.calls), 1)
        self.assertNotIn("compacting", statuses(ui))

    def test_long_conversation_stays_bounded(self):
        def responder(kwargs):
            if kwargs.get("stream"):
                return iter([text_chunk("r" * 600)])  # no usage chunk: exercises the estimate
            return completion("FACTS: " + "s" * 300)

        agent, client, _, _ = make_agent([], client=FakeClient(responder=responder), compact_at=9500)
        system = dict(agent.messages[0])
        compactions = 0
        for i in range(60):
            run_quietly(agent, f"turn {i} " + "q" * 600)
            with contextlib.redirect_stdout(io.StringIO()):
                compactions += agent.maybe_compact()
            size = estimate_tokens(agent.messages) + estimate_tokens(agent.tools)
            self.assertLess(size, 9500 + 1000)
            self.assertEqual(agent.messages[0], system)
            for prev, cur in zip(agent.messages, agent.messages[1:]):
                self.assertFalse(prev["role"] == cur["role"] == "user")
        self.assertGreaterEqual(compactions, 1)

    def test_defaults_leave_room_for_a_turn(self):
        from agent import REASONING_HEADROOM, REPLY_MAX_TOKENS
        self.assertEqual((compaction.COMPACT_AT, compaction.CONTEXT_TOKENS, compaction.TAIL_BUDGET),
                         (16000, 24576, 3500))
        # compaction point + a reply with thinking + ~2k of user message and tool results
        self.assertLessEqual(compaction.COMPACT_AT + REPLY_MAX_TOKENS + REASONING_HEADROOM + 2000,
                             compaction.CONTEXT_TOKENS)

    def test_turn_reserve_covers_a_thinking_turn(self):
        # Near the limit a failed summary drops old turns instead of retrying; the room it
        # keeps must fit a whole turn: input, a reply and its thinking
        from agent import REASONING_HEADROOM, REPLY_MAX_TOKENS
        self.assertGreaterEqual(compaction.TURN_RESERVE, REPLY_MAX_TOKENS + REASONING_HEADROOM + 2000)
        # and the drop point stays above the compaction point, so a summary gets retried first
        self.assertLess(compaction.COMPACT_AT, compaction.CONTEXT_TOKENS - compaction.TURN_RESERVE)

    def test_compaction_frees_at_least_half_the_conversation(self):
        def responder(kwargs):
            if kwargs.get("stream"):
                return iter([text_chunk("r" * 600)])
            return completion("FACTS: " + "s" * 300)

        agent, _, _, _ = make_agent([], client=FakeClient(responder=responder))  # defaults
        for i in range(200):
            run_quietly(agent, f"turn {i} " + "q" * 600)
            before = agent.conversation_tokens()
            with contextlib.redirect_stdout(io.StringIO()):
                if agent.maybe_compact():
                    break
        else:
            self.fail("never compacted")
        self.assertLessEqual(agent.conversation_tokens(), before / 2)


class PruneTests(unittest.TestCase):
    def test_prunes_only_old_tool_outputs(self):
        msgs = [{"role": "tool", "content": "old"}] + [{"role": "user", "content": "x"}] * 6
        msgs.append({"role": "tool", "content": "new"})
        prune_old_tool_outputs(msgs, keep_recent=6)
        self.assertEqual(msgs[0]["content"], "[pruned]")
        self.assertEqual(msgs[-1]["content"], "new")

    def test_the_newest_look_is_kept(self):
        def call(cid, name):
            return [{"role": "assistant", "content": None,
                     "tool_calls": [{"id": cid, "type": "function",
                                     "function": {"name": name, "arguments": "{}"}}]},
                    {"role": "tool", "tool_call_id": cid, "content": f"{name} {cid}"}]
        msgs = call("a", "look") + call("b", "look") + call("c", "get_weather")
        msgs += [{"role": "user", "content": "x"}] * 6
        prune_old_tool_outputs(msgs, keep_recent=6, keep_latest=frozenset({"look"}))
        self.assertEqual(msgs[1]["content"], "[pruned]")  # an older look
        self.assertEqual(msgs[3]["content"], "look b")  # the newest look
        self.assertEqual(msgs[5]["content"], "[pruned]")


def model_timeout():
    return openai.APITimeoutError(request=httpx.Request("POST", "http://model/v1/chat/completions"))


class RunawayGuardTests(unittest.TestCase):
    """Seen live 2026-12-02: a forced play_music round generated for 10 minutes without a
    byte reaching Appy (LM Studio holds tool-call text back until the call is done), until
    the OpenAI client's default 600 s timeout ended the turn with an apology."""

    WEEZER = ForcedCall("play_music", {"query": "your drug is a heartbreaker", "kind": "track"})

    def test_a_forced_round_is_capped_and_the_answer_round_has_its_own_cap(self):
        agent, client, _, _ = make_agent([
            [tool_chunk(0, "c1", "play_music", '{"query":"Say It Ain\'t So"}')],
            [text_chunk("Playing it.")],
        ])
        run_quietly(agent, "play the weezer one", force=self.WEEZER)

        forced, answer = client.calls
        self.assertEqual(forced["max_tokens"], agent_mod.FORCED_MAX_TOKENS)
        self.assertEqual(answer["max_tokens"], agent_mod.REPLY_MAX_TOKENS)

    def test_reasoning_gets_headroom_on_top_of_the_reply_cap(self):
        agent, client, _, _ = make_agent([[text_chunk("Hm, let me think. Yes.")]])
        run_quietly(agent, "think hard", effort="high")
        self.assertEqual(client.calls[0]["max_tokens"],
                         agent_mod.REPLY_MAX_TOKENS + agent_mod.REASONING_HEADROOM)

    def test_a_forced_round_with_reasoning_on_gets_the_headroom_too(self):
        # Gemma thinks before it calls, out of the same budget: 256 alone would cut off
        # every forced round with reasoning on
        agent, client, _, _ = make_agent([
            [tool_chunk(0, "c1", "play_music", "{}")],
            [text_chunk("Playing.")],
        ])
        run_quietly(agent, "play the weezer one", force=self.WEEZER, effort="high")
        self.assertEqual(client.calls[0]["max_tokens"],
                         agent_mod.FORCED_MAX_TOKENS + agent_mod.REASONING_HEADROOM)

    def test_a_cut_off_forced_call_is_made_by_the_agent(self):
        ran = []
        log = RecordingLogger()
        runaway = '{"kind":"track","query":"heartbreaker heartbreaker heartbreaker'
        agent, client, speaker, ui = make_agent([
            [tool_chunk(0, "c1", "play_music", runaway), finish_chunk("length")],
            [text_chunk("Say It Ain't So is playing.")],
        ], run_tool=lambda n, a: ran.append((n, json.loads(a))) or '{"playing":"Say It Ain\'t So"}',
            log=log)
        run_quietly(agent, "play the weezer one", force=self.WEEZER)

        self.assertEqual(ran, [("play_music", self.WEEZER.fallback_args)])
        self.assertEqual(speaker.spoken, ["Say It Ain't So is playing."])
        cut = [kw for name, kw in log.events if name == "forced_cut_off"]
        self.assertEqual(cut, [{"name": "play_music", "reason": "length", "output": runaway}])

    def test_a_cut_off_forced_call_without_fallback_says_it_wasnt_done(self):
        agent, client, _, ui = make_agent([
            [text_chunk("I've saved it. " * 40), finish_chunk("length")],
        ])
        run_quietly(agent, "remember it", force=ForcedCall("memory_remember", None))

        self.assertEqual(len(client.calls), 1)
        self.assertIn(("response", agent_mod.SKIPPED_FORCED_REPLY["memory_remember"], "skeptical"),
                      ui.events)

    def test_a_forced_round_that_goes_quiet_falls_back_to_the_agents_call(self):
        ran = []
        log = RecordingLogger()
        agent, client, speaker, _ = make_agent([
            stalled([], model_timeout()),
            [text_chunk("Say It Ain't So is playing.")],
        ], run_tool=lambda n, a: ran.append((n, json.loads(a))) or "{}", log=log)
        run_quietly(agent, "play the weezer one", force=self.WEEZER)

        self.assertEqual(ran, [("play_music", self.WEEZER.fallback_args)])
        self.assertEqual(speaker.spoken, ["Say It Ain't So is playing."])
        self.assertNotIn("turn_error", [name for name, _ in log.events])
        cut = [kw for name, kw in log.events if name == "forced_cut_off"]
        self.assertEqual(cut, [{"name": "play_music", "reason": "timeout", "output": ""}])

    def test_a_forced_request_that_times_out_before_streaming_falls_back_too(self):
        ran = []
        agent, _, _, _ = make_agent([
            model_timeout(),
            [text_chunk("Playing.")],
        ], run_tool=lambda n, a: ran.append(n) or "{}")
        run_quietly(agent, "play the weezer one", force=self.WEEZER)
        self.assertEqual(ran, ["play_music"])

    def test_a_normal_round_that_goes_quiet_still_ends_the_turn_with_an_apology(self):
        log = RecordingLogger()
        agent, _, _, ui = make_agent([stalled([text_chunk("Well, ")], model_timeout())], log=log)
        run_quietly(agent, "hi")
        self.assertEqual([m["role"] for m in agent.messages], ["system"])
        self.assertIn("turn_error", [name for name, _ in log.events])
        self.assertIn("couldn't reach my model", [e for e in ui.events if e[0] == "response"][-1][1])


class ModelClientTests(unittest.TestCase):
    def test_the_client_gives_up_after_a_quiet_spell_not_ten_minutes(self):
        client = agent_mod.model_client("http://model:1234/v1", "key")
        self.assertEqual(client.timeout.read, agent_mod.MODEL_IDLE_TIMEOUT_S)
        self.assertLessEqual(agent_mod.MODEL_IDLE_TIMEOUT_S, 120)
        self.assertEqual(str(client.base_url), "http://model:1234/v1/")

    def test_a_server_that_is_away_is_given_up_on_within_seconds(self):
        client = agent_mod.model_client("http://model:1234/v1", "key")
        self.assertLessEqual(client.timeout.connect * (client.max_retries + 1), 6)

    def server(self, answer):
        """A model server on this machine: `answer(connection, its number)` sees to each request."""
        listening = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listening.close)
        self.asked = []

        def serve():
            while True:
                try:
                    connection, _ = listening.accept()
                except OSError:
                    return
                self.addCleanup(connection.close)
                connection.recv(65536)
                self.asked.append(connection)
                answer(connection, len(self.asked))
        threading.Thread(target=serve, daemon=True).start()
        return agent_mod.model_client(f"http://127.0.0.1:{listening.getsockname()[1]}/v1", "key")

    def test_a_server_that_hangs_is_waited_for_once(self):
        # the client's own retries asked three times: his ear was shut for 4.5 minutes
        with mock.patch.object(agent_mod, "FIRST_WORD_S", 0.3):
            agent, _, speaker, ui = make_agent([], client=self.server(lambda connection, n: None))
            run_quietly(agent, "hi")
        self.assertEqual(len(self.asked), 1)
        self.assertFalse(agent.last_turn_ok)
        self.assertEqual(speaker.spoken, [agent_mod.NO_MODEL_LINE])
        self.assertIn("couldn't reach my model", [e for e in ui.events if e[0] == "response"][-1][1])

    def test_a_connection_that_had_gone_stale_is_tried_once_more(self):
        body = b'{"id":"x","object":"chat.completion","created":1,"model":"m","choices":[]}'

        def answer(connection, n):
            if n > 1:
                connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                                   + str(len(body)).encode() + b"\r\n\r\n" + body)
            connection.shutdown(socket.SHUT_RDWR)
        client = self.server(answer)
        got = client.chat.completions.create(model="m", messages=[{"role": "user", "content": "hi"}])
        self.assertEqual((got.id, len(self.asked)), ("x", 2))

    def test_a_turn_leaves_room_for_a_cold_prompt_and_a_summary_for_its_writing(self):
        agent, client, _, _ = make_agent([[text_chunk("Hi.")]])
        run_quietly(agent, "hi")
        self.assertTrue(45 <= client.calls[0]["timeout"].read <= 60)


class NoAnswerTests(unittest.TestCase):
    """He couldn't answer: until 31 Dec that was only shown, and he seemed deaf."""

    def test_he_says_so_once_until_it_works_again(self):
        agent, _, speaker, _ = make_agent([model_timeout(), model_timeout(), [text_chunk("Hi.")], model_timeout()])
        run_quietly(agent, "hi")
        run_quietly(agent, "are you there?")  # maybe his own line, heard: never a loop
        self.assertEqual(speaker.spoken, [agent_mod.NO_MODEL_LINE])
        run_quietly(agent, "and now?")
        run_quietly(agent, "what time is it?")
        self.assertEqual(speaker.spoken, [agent_mod.NO_MODEL_LINE, "Hi.", agent_mod.NO_MODEL_LINE])

    def test_he_says_so_again_much_later(self):
        agent, _, speaker, _ = make_agent([model_timeout(), model_timeout()])
        run_quietly(agent, "hi")
        agent._no_answer_said -= agent_mod.NO_ANSWER_AGAIN_S
        run_quietly(agent, "morning")
        self.assertEqual(speaker.spoken, [agent_mod.NO_MODEL_LINE] * 2)

    def test_another_error_has_its_own_line(self):
        agent, _, speaker, _ = make_agent([ValueError("x")])
        run_quietly(agent, "hi")
        self.assertEqual(speaker.spoken, [agent_mod.NO_ANSWER_LINE])

    def test_a_turn_he_starts_himself_fails_in_silence(self):
        agent, _, speaker, _ = make_agent([model_timeout(), model_timeout(), model_timeout()])
        run_quietly(agent, "[presence] Tudor is back.")
        run_quietly(agent, "[alarm] Reminders are due.")
        self.assertEqual(speaker.spoken, [])
        run_quietly(agent, "hi")  # and doesn't use up the line for his
        self.assertEqual(speaker.spoken, [agent_mod.NO_MODEL_LINE])


if __name__ == "__main__":
    unittest.main()


class RecordSaidTests(unittest.TestCase):
    def test_a_line_said_without_the_model_joins_the_history(self):
        # presence's bye is a ready-made line, said at once (the model took 1-11 s and Tudor
        # was out of earshot); Appy still needs to know it said it
        log = RecordingLogger()
        agent, client, speaker, ui = make_agent([], log=log)
        agent.record_said("[presence] Tudor just walked out of the room.", "Later, boss.",
                          "neutral", stamp="[03:20 PM · BANTER]")
        self.assertEqual(agent.messages[1:], [
            {"role": "user", "content": "[03:20 PM · BANTER] [presence] Tudor just walked out of the room."},
            {"role": "assistant", "content": "Later, boss."}])
        self.assertEqual(ui.events, [("response", "Later, boss.", "neutral")])
        self.assertIn(("assistant", {"text": "Later, boss.", "expression": "neutral"}), log.events)
        self.assertEqual(speaker.spoken, [])   # the caller plays the ready-made audio
        self.assertEqual(client.calls, [])


class NoToolsTurnTests(unittest.TestCase):
    def test_a_turn_without_tools_says_so_to_the_model(self):
        # presence turns (live test 2026-12-04): "No tool calls." in their text made the model
        # skip the tool on Tudor's "sure" to the offer; the API's tool_choice does it instead
        agent, client, _, _ = make_agent([[text_chunk("[happy] Back at the bench, sir?")]])
        run_quietly(agent, "[presence] Tudor just settled at the workbench.", tools=False)
        self.assertEqual(client.calls[0]["tool_choice"], "none")
        self.assertEqual(agent.messages[-1]["content"], "Back at the bench, sir?")

    def test_tools_are_on_by_default(self):
        agent, client, _, _ = make_agent([[text_chunk("Hi.")]])
        run_quietly(agent, "hi")
        self.assertNotIn("tool_choice", client.calls[0])


class CacheFriendlyRequestTests(unittest.TestCase):
    """Every request offers the same tool list: a change in it changes the prompt prefix,
    so LM Studio's cache misses and the whole ~6k-token prompt is read again (8-10 s)."""

    TOOLS = [{"type": "function", "function": {"name": "get_weather"}},
             {"type": "function", "function": {"name": "music_control"}},
             {"type": "function", "function": {"name": "memory_remember"}}]

    def _agent(self, scripts, ran):
        agent, client, speaker, ui = make_agent(
            scripts, run_tool=lambda n, a: ran.append((n, json.loads(a))) or f'{{"from":"{n}"}}')
        agent.tools = list(self.TOOLS)
        return agent, client, speaker, ui

    def test_a_forced_round_learns_the_ratio_from_every_tool_it_sent(self):
        agent, client, _, _ = self._agent([], [])
        learnt = []

        def responder(kwargs):  # counted at 80% of the messages and the full tool list
            real = round(0.8 * (estimate_tokens(kwargs["messages"]) + estimate_tokens(agent.tools)))
            if kwargs.get("tool_choice") == "required":
                return iter([tool_chunk(0, "c1", "get_weather", '{"day":0}'), usage_chunk(real, 5)])
            learnt.append(agent.token_ratio)  # what the forced round taught
            return iter([text_chunk("Cold.")])

        client.responder = responder
        run_quietly(agent, "weather?", force=ForcedCall("get_weather", {"day": 0}))
        self.assertAlmostEqual(learnt[0], 0.8, delta=0.01)

    def test_another_tool_instead_of_the_forced_one_is_a_skip(self):
        # Offered every tool, the model could call another one: only the forced call is made
        # (its fallback). Both would double the action: music_dislike already skips the song,
        # so the model's music_control next would skip a second one
        ran, log = [], RecordingLogger()
        agent, client, speaker, _ = make_agent([
            [text_chunk("Skipping, sir."), tool_chunk(0, "c1", "music_control", '{"action":"next"}')],
            [text_chunk("Noted, and skipped.")],
        ], run_tool=lambda n, a: ran.append((n, json.loads(a))) or '{"ok":true}', log=log)
        agent.tools = list(self.TOOLS)
        run_quietly(agent, "I hate this song", force=ForcedCall("music_dislike", {"target": "song"}))

        self.assertEqual(ran, [("music_dislike", {"target": "song"})])
        self.assertEqual(speaker.spoken, ["Noted, and skipped."])  # the held text isn't
        self.assertIn(("forced_cut_off", {"name": "music_dislike", "reason": "other_tool",
                                          "output": 'music_control({"action":"next"})'}), log.events)

    def test_another_tool_instead_of_a_forced_one_with_no_fallback(self):
        # Nothing to fall back on: the realistic confusion is desk_add for memory_remember.
        # The desk_add isn't made, so he hears one coherent line, never "That didn't get
        # saved" and then "Filed on the desk" (and repeating it would file it twice)
        ran = []
        agent, client, speaker, ui = self._agent([
            [tool_chunk(0, "c1", "desk_add", '{"kind":"note","text":"hubs: +0.2 mm"}')],
            [text_chunk("Filed it.")],  # the retry, offered only memory_remember, skips again
        ], ran)
        run_quietly(agent, "remember that the hubs need 0.2 mm more clearance",
                    force=ForcedCall("memory_remember", None))

        skipped = agent_mod.SKIPPED_FORCED_REPLY["memory_remember"]
        self.assertEqual(ran, [])
        self.assertEqual(" ".join(speaker.spoken), skipped)
        self.assertEqual([e for e in ui.events if e[0] == "response"], [("response", skipped, "skeptical")])
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(agent.messages[-1], {"role": "assistant", "content": skipped})

    def test_a_skip_with_nothing_to_fall_back_on_is_retried_with_only_that_tool(self):
        # Offered all 18 tools, LM Studio doesn't hold Gemma to "required": on "remember i
        # like this one" it wrote "I've added it" with no call, 19/50 in the mock-main run
        # (11% before, with only the forced tool offered). Retried with only that tool, the
        # save isn't lost; the cache misses only on this rare retry
        ran = []
        agent, client, speaker, _ = self._agent([
            [text_chunk("[happy] I've added it to your music list.")],
            [tool_chunk(0, "c1", "memory_remember", '{"slug":"music","text":"Tudor likes Call My Name."}')],
            [text_chunk("Saved.")],
        ], ran)
        run_quietly(agent, "remember i like this one", force=ForcedCall("memory_remember", None))

        self.assertEqual(ran, [("memory_remember", {"slug": "music", "text": "Tudor likes Call My Name."})])
        self.assertEqual(speaker.spoken, ["Saved."])
        retry = client.calls[1]
        self.assertEqual([t["function"]["name"] for t in retry["tools"]], ["memory_remember"])
        self.assertEqual(retry["tool_choice"], "required")
        self.assertEqual(len(client.calls[0]["tools"]), len(self.TOOLS))  # the first round: all
        self.assertEqual(len(client.calls[2]["tools"]), len(self.TOOLS))  # and after it: all again

    def test_a_retried_skip_that_skips_again_says_it_wasnt_done(self):
        ran = []
        agent, client, speaker, _ = self._agent([
            [text_chunk("I've added it.")], [text_chunk("Added it, sir.")],
        ], ran)
        run_quietly(agent, "remember i like this one", force=ForcedCall("memory_remember", None))

        self.assertEqual(ran, [])
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(" ".join(speaker.spoken), agent_mod.SKIPPED_FORCED_REPLY["memory_remember"])

    def test_a_guess_skipped_twice_keeps_the_models_answer(self):
        # live 16 Dec: a remark about fifi read as a spec; Gemma rightly didn't file it, twice,
        # and its answer was thrown away for "That didn't get filed. Tell me again?"
        ran = []
        agent, client, speaker, ui = self._agent([
            [text_chunk("[neutral] Waiting on parts is the worst. Nearly there, though.")],
            [text_chunk("Hm.")],
        ], ran)
        run_quietly(agent, "fifi v1 is nearly done", force=ForcedCall("desk_add", None, guess=True))

        self.assertEqual(ran, [])
        self.assertEqual(len(client.calls), 2)  # still retried: "Fifi runs v2 firmware" is filed then
        self.assertEqual(" ".join(speaker.spoken), "Waiting on parts is the worst. Nearly there, though.")
        self.assertEqual(agent.messages[-1]["content"], "Waiting on parts is the worst. Nearly there, though.")

    def test_a_skipped_guess_is_still_filed_by_the_retry(self):
        ran = []
        agent, client, speaker, _ = self._agent([
            [text_chunk("V2 firmware, huh? Hopefully she behaves now.")],
            [tool_chunk(0, "c1", "desk_add", '{"kind":"spec","project":"fifi","text":"Firmware: v2"}')],
            [text_chunk("Filed.")],
        ], ran)
        run_quietly(agent, "Fifi runs v2 firmware", force=ForcedCall("desk_add", None, guess=True))
        self.assertEqual([n for n, _ in ran], ["desk_add"])
        self.assertEqual(speaker.spoken, ["Filed."])

    def test_a_skipped_guess_that_claims_its_filed_says_it_wasnt(self):
        # the reason desk_spec_call forces at all: "noted" with no call (live, 3 Dec)
        for claim in ("Noted. I've added that to fifi's spec.", "Got it, I'll put that in the spec.",
                      "Spec updated, sir.",
                      # live 16 Dec replay, on "Fifi runs v2 firmware", with no call
                      "I'll make a note of that. Fifi is officially running v2 firmware now."):
            with self.subTest(claim):
                ran = []
                agent, client, speaker, _ = self._agent([[text_chunk(claim)], [text_chunk("Done.")]], ran)
                run_quietly(agent, "fifi's amp is a MAX98357", force=ForcedCall("desk_add", None, guess=True))
                self.assertEqual(ran, [])
                self.assertEqual(" ".join(speaker.spoken), agent_mod.SKIPPED_FORCED_REPLY["desk_add"])

    def test_an_empty_skipped_guess_says_it_wasnt_done(self):
        ran = []
        agent, client, speaker, _ = self._agent([[text_chunk("")], [text_chunk("Hm.")]], ran)
        run_quietly(agent, "fifi's amp is a MAX98357", force=ForcedCall("desk_add", None, guess=True))
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(" ".join(speaker.spoken), agent_mod.SKIPPED_FORCED_REPLY["desk_add"])

    def test_the_forced_call_among_others_is_no_skip(self):
        ran = []
        agent, _, _, _ = self._agent([
            [tool_chunk(0, "c1", "music_control", '{"action":"pause"}'),
             tool_chunk(1, "c2", "get_weather", '{"day":1}')],
            [text_chunk("Paused. Rain tomorrow.")],
        ], ran)
        run_quietly(agent, "pause, and tomorrow?", force=ForcedCall("get_weather", {"day": 1}))
        self.assertEqual(ran, [("music_control", {"action": "pause"}), ("get_weather", {"day": 1})])

    def test_a_presence_turn_offers_every_tool(self):
        agent, client, _, _ = self._agent([[text_chunk("[happy] Back at the bench, sir?")]], [])
        run_quietly(agent, "[presence] Tudor just settled at the workbench.")
        self.assertEqual(client.calls[0]["tools"], agent.tools)
        self.assertNotIn("tool_choice", client.calls[0])

    def test_a_talk_only_turn_runs_no_tool(self):
        # The workbench remark offers to switch on the soldering iron's supply: offered every
        # tool (same prefix, the cache holds), the model must still not just do it
        ran, log = [], RecordingLogger()
        agent, client, speaker, ui = make_agent([
            [tool_chunk(0, "c1", "power_strip_switch", '{"outlet":"solder","on":true}')],
            [text_chunk("Want the iron's supply on, sir?")],
        ], run_tool=lambda n, a: ran.append(n) or '{"ok":true}', log=log)
        agent.tools = list(self.TOOLS) + [{"type": "function", "function": {"name": "power_strip_switch"}}]
        notified = []
        agent.on_tool_result = lambda n, r: notified.append(n)
        run_quietly(agent, "[presence] Tudor just settled at the workbench.", act=False)

        self.assertEqual(ran, [])
        self.assertEqual(notified, [])
        self.assertEqual([c["tools"] for c in client.calls], [agent.tools, agent.tools])
        self.assertNotIn("tool_choice", client.calls[0])
        # the model is told why, so it offers instead
        self.assertEqual(client.calls[1]["messages"][-1]["content"], agent_mod.NOT_ASKED_RESULT)
        self.assertIn(("tool_result", {"call_id": "c1", "name": "power_strip_switch",
                                       "result": agent_mod.NOT_ASKED_RESULT}), log.events)
        self.assertEqual(speaker.spoken, ["Want the iron's supply on, sir?"])

    def test_turns_act_by_default(self):
        ran = []
        agent, _, _, _ = self._agent([[tool_chunk(0, "c1", "get_weather", "{}")],
                                      [text_chunk("Cold.")]], ran)
        run_quietly(agent, "weather?")
        self.assertEqual(ran, [("get_weather", {})])

    def test_main_runs_presence_remark_printer_and_tablet_turns_talk_only(self):
        import main

        # 4.4 PR 2 review (and PR 3's openers, "proactive"): an alarm is talk-only too; "don't call tools" in its prompt stayed in
        # the history and could stop his "push it to 4" on the next turn; a robot report only talks
        self.assertEqual(set(main.TALK_ONLY), {"presence", "remark", "printer", "startup", "alarm",
                                                "proactive", "tablet", "claude",
                                                "whiteboard", "robot", "fifi"})
        self.assertTrue(set(main.TALK_ONLY) <= set(main.SELF_STARTED))
        # main() is one long loop with no seam to drive a turn through, so its wiring is
        # checked in the source
        self.assertIn("act=source not in TALK_ONLY", inspect.getsource(main.main))


class LastReplyTests(unittest.TestCase):
    """main.py keeps a remark's line, so a bare yes to it can do what it offered."""

    def test_the_last_text_of_the_last_turn(self):
        a = make_agent([])[0]
        self.assertEqual(a.last_reply(), "")
        a.messages += [{"role": "user", "content": "[presence] ..."},
                       {"role": "assistant", "content": None, "tool_calls": []},
                       {"role": "assistant", "content": "Want the lamp on?"}]
        self.assertEqual(a.last_reply(), "Want the lamp on?")
        a.messages.append({"role": "user", "content": "sure"})
        self.assertEqual(a.last_reply(), "")


def reasoning_chunk(content: str):
    """LM Studio's `reasoning_content` delta (what it parses as Gemma's thinking)."""
    delta = SimpleNamespace(content=None, tool_calls=None, reasoning_content=content)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)])


class MisfiledAnswerTests(unittest.TestCase):
    """Live, 12 Dec (4.5 mock main, "what apps have I got open?", 4 of 6): after a tool result
    Gemma opened with a broken channel marker ("ekthought", "ekle") and LM Studio filed the whole
    answer as reasoning_content: content came back empty and Appy said "lost my train of thought"
    instead of the answer. With reasoning off, that text is the answer."""

    def run_round(self, chunks, effort="none"):
        agent, _, speaker, _ = make_agent([chunks])
        run_quietly(agent, "what apps have I got open?", effort=effort)
        return agent, speaker

    def test_the_answer_filed_as_reasoning_is_said(self):
        agent, speaker = self.run_round([reasoning_chunk(p) for p in
                                         ("\n", "ek", "th", "ought", "\n", "[happy]", " You've got",
                                          " Firefox and Konsole open.")] + [finish_chunk("stop")])
        self.assertEqual(agent.last_reply(), "You've got Firefox and Konsole open.")
        self.assertEqual(" ".join(speaker.spoken).strip(), "You've got Firefox and Konsole open.")
        self.assertNotIn(agent_mod.EMPTY_REPLY_FALLBACK, " ".join(speaker.spoken))

    def test_other_broken_markers(self):
        for parts in (("\n", "ek", "le", "[neutral]", " Hi there."), ("ekthought", "\n", "Hi there."),
                      ("Hi there.",), ("ek<tool_call|>", "[neutral] Hi there."),  # both live
                      ("ekosystem: ", "[neutral] Hi there.")):
            agent, _ = self.run_round([reasoning_chunk(p) for p in parts] + [finish_chunk("stop")])
            self.assertEqual(agent.last_reply(), "Hi there.", parts)

    def test_content_wins(self):
        agent, speaker = self.run_round([reasoning_chunk("ekthought\n"), text_chunk("[neutral] Real answer."),
                                         finish_chunk("stop")])
        self.assertEqual(agent.last_reply(), "Real answer.")
        self.assertNotIn("ekthought", " ".join(speaker.spoken))

    def test_real_reasoning_is_never_said(self):
        # with reasoning on, reasoning_content is real thinking: never spoken, even with no answer
        agent, speaker = self.run_round([reasoning_chunk("Tudor wants the apps. I should list them."),
                                         finish_chunk("stop")], effort="low")
        self.assertNotIn("I should list them", " ".join(speaker.spoken))
        self.assertNotIn("I should list them", agent.last_reply())
