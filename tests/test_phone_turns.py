"""A phone turn in the brain (phone/turns.py's run_phone_turn): silent, every tool for his own
words, talk only for a whiteboard result, and the phone always hears back."""
import io
import unittest
from contextlib import redirect_stdout

from phone.turns import PHONE_LEAD, PhoneTurn, his_words, photo_message, run_phone_turn


class FakeAgent:
    def __init__(self, reply="On it.", ok=True, error=None):
        self.calls, self._reply, self._ok, self._error = [], reply, ok, error
        self.last_turn_ok = True

    def run_turn(self, text, **kwargs):
        self.calls.append((text, kwargs))
        if self._error:
            raise self._error
        self.last_turn_ok = self._ok

    def last_reply(self):
        return self._reply


class RunPhoneTurnTests(unittest.TestCase):
    def run_one(self, turn, agent, force="FORCED"):
        logged, replies = [], []
        run_phone_turn(turn, agent=agent, stamp="[10:00 AM]", hint="(sir)", effort="none",
                       force=force, log_user=lambda text, source: logged.append((text, source)),
                       reply=lambda t, text: replies.append((t, text)))
        return logged, replies

    def test_user_turn_is_silent_and_acts(self):
        turn, agent = PhoneTurn("user", "turn the lamp on", "m1", "t1", False), FakeAgent()
        logged, replies = self.run_one(turn, agent)
        ((text, kwargs),) = agent.calls
        self.assertEqual(text, "turn the lamp on")
        self.assertEqual(kwargs, {"hint": "(sir)", "stamp": "[10:00 AM]", "effort": "none",
                                  "force": "FORCED", "act": True, "speak_aloud": False,
                                  "lead": "[from his phone] "})
        self.assertEqual(PHONE_LEAD, "[from his phone] ")  # he's away from the laptop
        self.assertEqual(logged, [("turn the lamp on", "phone")])
        self.assertEqual(replies, [(turn, "On it.")])

    def test_a_photo_turn_is_marked_too(self):
        text = photo_message("a cat", "whose?")
        _, _ = self.run_one(PhoneTurn("user", text, "m1", "t1", False), agent := FakeAgent())
        ((said, kwargs),) = agent.calls
        self.assertEqual((said, kwargs["lead"]), (text, PHONE_LEAD))

    def test_result_turn_only_talks(self):
        turn, agent = PhoneTurn("result", "[whiteboard] filed 3 to-dos", "m2", "t1", True), FakeAgent()
        logged, replies = self.run_one(turn, agent)
        ((text, kwargs),) = agent.calls
        self.assertEqual(text, "[whiteboard] filed 3 to-dos")
        self.assertFalse(kwargs["act"])
        self.assertIsNone(kwargs["force"])  # a forced call would act
        self.assertFalse(kwargs["speak_aloud"])
        self.assertNotIn("lead", kwargs)  # Appy's own prompt, not something he sent
        self.assertEqual(logged, [("[whiteboard] filed 3 to-dos", "presence")])  # Appy's own prompt
        self.assertEqual(replies, [(turn, "On it.")])

    def test_a_failed_turn_tells_the_phone(self):
        turn = PhoneTurn("user", "hi", "m3", "t1", False)
        _, replies = self.run_one(turn, FakeAgent(ok=False))  # an LLM error, rolled back
        self.assertEqual(replies, [(turn, "")])
        out = io.StringIO()
        with redirect_stdout(out):  # a bug in the turn: logged, and Appy runs on
            _, replies = self.run_one(turn, FakeAgent(error=RuntimeError("boom")))
        self.assertEqual(replies, [(turn, "")])
        self.assertIn("RuntimeError: boom", out.getvalue())


class HisWordsTests(unittest.TestCase):
    def test_his_words_or_photo(self):
        self.assertEqual(his_words("hello there"), "hello there")
        self.assertEqual(his_words(photo_message("a cat on a desk", "")), "(photo)")
        self.assertEqual(his_words(photo_message(None, "")), "(photo)")
        self.assertEqual(his_words(photo_message("a cat on a desk", "whose is it?")), "whose is it?")
        self.assertEqual(his_words(photo_message(None, "what's this?")), "what's this?")


if __name__ == "__main__":
    unittest.main()
