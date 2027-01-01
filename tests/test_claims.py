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
        "I've gone ahead and turned it off.", "You're all set.",
        "Putting on The Red.", "Sure playing it now.", "Let me check that for you.", "The lamp has been turned off.",
        "It's been added to the list.", "Changing it to blue.", "I've cleared your list.", "Reminder set for 5.", "It's already open.")
CHAT = ("That's a solid choice for audio processing. Is it going into one of the current projects?",
        "Hell yeah indeed. That's the spirit we need for the lab, sir.",
        "Hello again, sir. Ready to get back into it?",
        "I can't check Claude usage. You'll have to look at the dashboard for that one, boss.",
        "Want me to turn the lights on, play some music, or maybe look into those weather bugs?",
        "What's on your mind?", "It's on the second shelf.", "That one's up to you.",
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
        self.assertEqual(got, {"why": "no call", "unbacked": True, "claim": "Playing The Red", "tool": ""})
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
            self.assertEqual(log.named("claim"), [{"unbacked": unbacked, "claim": "c", "why": "w", "tool": "",
                                                   "user": "play it", "reply": LIVE[0]}])

    def test_a_claim_a_tool_can_make_true_is_redone(self):
        for unbacked, tool, redone in ((True, "play_music", 1), (True, "", 0), (True, "no_such_tool", 0),
                                       (False, "play_music", 0)):
            check, log, _ = self.check({"why": "w", "unbacked": unbacked, "claim": "Playing it", "tool": tool})
            asked = []
            check.redo = lambda *a: asked.append(a)
            self.run_it(check, "play it", LIVE[0], "")
            self.assertEqual(asked, [("play it", "Playing it", "play_music")] * redone, (unbacked, tool))
            self.assertEqual(log.named("claim")[0]["tool"], "play_music" if redone else "")

    def test_a_reply_that_was_cut_off_is_not_redone(self):
        # he hadn't got to say it: "you just told Tudor ..." would be wrong
        log, asked, jobs = RecordingLogger(), [], []
        verdict = {"why": "", "unbacked": True, "claim": "Playing it", "tool": "play_music"}
        check = ClaimCheck(lambda *a: verdict, log, start=jobs.append)
        check.redo = lambda *a: asked.append(a)
        check("play it", "Playing it.", "")
        check.forget()
        jobs.pop()()
        self.assertEqual(asked, [])
        self.assertEqual(len(log.named("claim")), 1)  # it's still in the log
        check("play it", "Playing it.", "")  # asked again, and said to the end
        jobs.pop()()
        self.assertEqual(len(asked), 1)
        check("play that", "Playing it.", "")  # one that's running...
        check("how are you", "Fine.", "")
        check.forget()  # ...isn't the one that was cut off
        jobs.pop()()
        self.assertEqual(len(asked), 2)

    def test_not_redone_once_he_said_something_else(self):
        # "play the red", only claimed; "never mind" came before the verdict, and it played anyway
        check, _, _ = self.check(*[{"why": "w", "unbacked": True, "claim": "Playing it", "tool": "play_music"}] * 2)
        waiting, asked, turn = [], [], [1]
        check.start, check.turn = waiting.append, lambda: turn[0]
        check.redo = lambda *a: asked.append(a)
        self.run_it(check, "play the red", LIVE[0], "")
        turn[0] = 2
        self.run_it(waiting.pop())
        self.assertEqual(asked, [])
        self.run_it(check, "play it", LIVE[0], "")
        self.run_it(waiting.pop())
        self.assertEqual(len(asked), 1)

    def test_a_promise_to_write_something_down_is_not_redone(self):
        tools = [*TOOLS, {"type": "function", "function": {"name": "desk_add"}}]
        for claim, redone in (("I'll be sure to file that under features", 0), ("I've added that to the notes", 1)):
            llm = FakeLLM({"why": "w", "unbacked": True, "claim": claim, "tool": "desk_add"})
            asked, check = [], ClaimCheck(Judge(llm, tools), RecordingLogger(), start=now)
            check.redo = lambda *a: asked.append(a)
            self.run_it(check, "x", claim, "")
            self.assertEqual(len(asked), redone, claim)

    def test_chat_is_not_judged(self):
        check, log, llm = self.check()
        self.run_it(check, "hi", CHAT[2], "")
        self.assertEqual((llm.prompts, log.named("claim")), ([], []))

    def verdict(self, why, text="c"):
        return {"user": text, "reply": LIVE[0], "unbacked": None, "claim": "", "why": why}

    def test_one_at_a_time_and_a_skip_is_logged(self):
        # they share the one model server with his next turn
        waiting, log = [], RecordingLogger()
        ok = {"why": "", "unbacked": False, "claim": ""}
        check = ClaimCheck(Judge(FakeLLM(ok, ok), TOOLS), log, start=waiting.append)
        check("a", LIVE[0], "")
        check("b", LIVE[0], "")
        self.assertEqual(len(waiting), 1)
        self.assertEqual(log.named("claim"), [self.verdict("not judged: another check was running", "b")])
        waiting.pop()()
        check("c", LIVE[0], "")
        self.assertEqual(len(waiting), 1)

    def test_a_failed_judge_is_logged_as_no_verdict(self):
        check, log, _ = self.check(RuntimeError("down"))
        self.run_it(check, "c", LIVE[0], "")
        self.assertEqual(log.named("claim"), [self.verdict("not judged: no answer")])

    def test_a_failure_never_stops_the_next_check(self):
        ok = {"why": "", "unbacked": False, "claim": ""}
        calls = []

        def start(fn):  # the first thread can't start
            calls.append(fn)
            if len(calls) == 1:
                raise RuntimeError("can't start new thread")
            fn()
        log = RecordingLogger()
        check = ClaimCheck(Judge(FakeLLM(ok), TOOLS), log, start=start)
        with self.assertRaises(RuntimeError):
            check("a", LIVE[0], "")
        check("b", LIVE[0], "")
        self.assertEqual([e["user"] for e in log.named("claim")], ["b"])

        def broken(*_):
            raise RuntimeError("x")
        check = ClaimCheck(broken, log, start=now)
        for _ in range(2):  # the second would be skipped, not raise, if the first kept the lock
            with self.assertRaises(RuntimeError):
                check("a", LIVE[0], "")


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
