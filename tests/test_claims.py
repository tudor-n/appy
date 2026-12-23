"""claims.py: replies that say Appy did or will do something when no tool was called."""
import contextlib
import io
import unittest

from claims import ClaimCheck, Judge, sounds_like_claim
from tests.fakes import RecordingLogger, text_chunk, tool_chunk
from tests.test_agent import make_agent, run_quietly

# Said live in December 2026 with no tool call in the turn
LIVE = ("Playing The Red by Chevelle. That's a much more intense vibe for the afternoon.",
        "Just a moment, sir. I'm looking into it.",
        "I'll get the music going again. One second.",
        "Playing your liked songs now, sir.",
        "I'll get the lamp turned on for you.",
        "I'll check the desk, sir.",
        "The LEDs are off, sir.",
        "So it's for my ears after all. I'll add the Re-speaker 3800 to the Appy tech specs.",
        "I'll find that specific soundtrack for you, sir. It should be in the library somewhere.",
        "You're right, my mistake. I'll keep it looping for you, sir.",
        "Noted. I'll make sure he stays off the playlist from now on.",
        "I\u2019ve added that to the workshop notes.",
        # review of #143
        "Sure, turning it off now.", "Okay, playing it.", "Got it, playing The Red.",
        "Sure thing \u2014 playing it now.", "Lamp's off.", "I'm going to check.",
        "I've gone ahead and turned it off.", "You're all set.")
CHAT = ("That's a solid choice for audio processing. Is it going into one of the current projects?",
        "Hell yeah indeed. That's the spirit we need for the lab, sir.",
        "Hello again, sir. Ready to get back into it?",
        "I can't check Claude usage. You'll have to look at the dashboard for that one, boss.",
        "Want me to turn the lights on, play some music, or maybe look into those weather bugs?",
        "It means optimizing how I process the information we're discussing.")
TOOLS = [{"type": "function", "function": {"name": "play_music", "description": "Play\n  music.",
          "parameters": {"type": "object", "properties": {"kind": {"type": "string", "enum": ["track", "vibe"]}}}}}]


class FakeLLM:
    def __init__(self, *answers):
        self.answers, self.prompts = list(answers), []

    def complete_json(self, prompt, schema, timeout=None):
        self.prompts.append(prompt)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def now(fn):
    fn()


class FilterTests(unittest.TestCase):
    def test_live_claims_are_looked_at(self):
        for line in LIVE:
            self.assertTrue(sounds_like_claim(line), line)

    def test_plain_chat_costs_no_model_call(self):
        for line in CHAT:
            self.assertFalse(sounds_like_claim(line), line)


class JudgeTests(unittest.TestCase):
    def test_what_the_model_is_asked(self):
        llm = FakeLLM({"why": "no call", "unbacked": True, "claim": "Playing The Red"})
        got = Judge(llm, TOOLS)("play the red", "Playing The Red.", "Hi, sir.")
        self.assertEqual(got, {"why": "no call", "unbacked": True, "claim": "Playing The Red"})
        for part in ("- play_music: Play music (kind: track|vibe)", 'Tudor said: "play the red"',
                     'Reply: "Playing The Red."', 'Before that, Appy said: "Hi, sir."'):
            self.assertIn(part, llm.prompts[0])

    def test_a_failure_or_an_odd_answer_is_none(self):
        for answer in (RuntimeError("down"), {"unbacked": "yes"}, {}):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertIsNone(Judge(FakeLLM(answer), TOOLS)("x", "Done.", ""))


class CheckTests(unittest.TestCase):
    def check(self, *answers):
        log, llm = RecordingLogger(), FakeLLM(*answers)
        return ClaimCheck(Judge(llm, TOOLS), log, start=now), log, llm

    def run_it(self, check, *args):
        with contextlib.redirect_stdout(io.StringIO()):
            check(*args)

    def test_every_verdict_is_logged(self):
        for unbacked in (True, False):
            check, log, _ = self.check({"why": "w", "unbacked": unbacked, "claim": "c"})
            self.run_it(check, "play it", LIVE[0], "")
            self.assertEqual(log.named("claim"), [{"unbacked": unbacked, "claim": "c", "why": "w",
                                                   "user": "play it", "reply": LIVE[0]}])

    def test_chat_is_not_judged(self):
        check, log, llm = self.check()
        self.run_it(check, "hi", CHAT[2], "")
        self.assertEqual((llm.prompts, log.named("claim")), ([], []))

    def test_one_at_a_time(self):
        # they share the one model server with his next turn
        waiting = []
        llm = FakeLLM(*[{"why": "", "unbacked": False, "claim": ""}] * 2)
        check = ClaimCheck(Judge(llm, TOOLS), RecordingLogger(), start=waiting.append)
        check("a", LIVE[0], "")
        check("b", LIVE[0], "")
        self.assertEqual(len(waiting), 1)
        waiting.pop()()
        check("c", LIVE[0], "")
        self.assertEqual(len(waiting), 1)

    def test_a_failed_judge_logs_nothing(self):
        check, log, _ = self.check(RuntimeError("down"))
        self.run_it(check, "x", LIVE[0], "")
        self.assertEqual(log.named("claim"), [])


class AgentTests(unittest.TestCase):
    def turn(self, scripts, text="play it", **kwargs):
        got = []
        agent, *_ = make_agent(scripts, on_no_call=lambda *a: got.append(a))
        run_quietly(agent, text, **kwargs)
        return got, agent

    def test_a_reply_with_no_call_is_handed_over(self):
        got, agent = self.turn([[text_chunk("[happy] Playing it.")], [text_chunk("Done.")]])
        self.assertEqual(got, [("play it", "Playing it.", "")])
        run_quietly(agent, "you didn't", stamp="[10:00 AM]")
        self.assertEqual(got[1], ("you didn't", "Done.", "Playing it."))

    def test_a_turn_with_a_call_is_not(self):
        got, _ = self.turn([[tool_chunk(0, "c1", "play_music", "{}")], [text_chunk("Playing it.")]])
        self.assertEqual(got, [])

    def test_a_turn_he_started_himself_is_not(self):
        self.assertEqual(self.turn([[text_chunk("Playing it.")]], act=False)[0], [])
        self.assertEqual(self.turn([[text_chunk("Playing it.")]], "[presence] He's back.")[0], [])

    def test_a_failing_check_never_reaches_the_turn(self):
        def boom(*_):
            raise RuntimeError("x")
        agent, *_ = make_agent([[text_chunk("Playing it.")]], on_no_call=boom)
        run_quietly(agent, "play it")
        self.assertTrue(agent.last_turn_ok)
        self.assertEqual(agent.last_reply(), "Playing it.")


if __name__ == "__main__":
    unittest.main()
