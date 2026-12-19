"""The model judges what each of Appy's lines about Dummy is to him (robots/tone.py), in context; the
regexes are only the fallback. Live 18 Dec: roasts the patterns didn't know went as praise ("you're
just a collection of servos and attitude"), digs on his job's result never went at all ("he looks
like he's waiting for a treat"), and lines to Tudor that named him went as talk about him."""
import unittest

from robots import Robots
from robots.banter import Banter
from robots.fifi import Fifi
from robots.tone import ABOUT, MAX_TOKENS, NOT_ABOUT, PRAISE, SCHEMA, TEASE, IntentClassifier
from tests.test_robots_rally import Link, Rng, report
from tests.test_robots_wiring import FakeDummy


class FakeLLM:
    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def complete_json(self, prompt, schema, timeout=None, images=None):
        self.calls.append((prompt, schema, timeout))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class Verdicts:
    """A classifier that answers from a dict (line -> verdict), else `default`; records its calls."""

    def __init__(self, verdicts=None, default=None):
        self.verdicts, self.default, self.calls = verdicts or {}, default, []

    def __call__(self, line, context=""):
        self.calls.append((line, context))
        return self.verdicts.get(line, self.default)


class IntentClassifierTests(unittest.TestCase):
    def test_the_verdicts(self):
        def got(about, jab, kind):
            return {"about_dummy": about, "put_down": jab, "compliment_or_thanks": kind}
        for answer, verdict in ((got(True, True, False), TEASE),
                                (got(True, True, True), TEASE),  # a jab wins: "nice bow, shame about the rest"
                                (got(True, False, True), PRAISE),
                                (got(True, False, False), ABOUT),
                                (got(False, True, False), NOT_ABOUT)):
            self.assertEqual(IntentClassifier(FakeLLM(answer), log=lambda m: None)("Dummy, hi."), verdict)

    def test_no_answer_is_none_so_the_patterns_take_over(self):
        logs = []
        for answer in (TimeoutError("8 s"), {"about_dummy": "yes", "put_down": True, "compliment_or_thanks": False},
                       {"about_dummy": True, "put_down": True}, {}):
            self.assertIsNone(IntentClassifier(FakeLLM(answer), log=logs.append)("Dummy, hi."), answer)
        self.assertEqual(len(logs), 4)
        self.assertTrue(all("using the patterns" in m for m in logs), logs)
        self.assertIsNone(IntentClassifier(FakeLLM({"about_dummy": True, "put_down": True, "compliment_or_thanks": False}))("  "))

    def test_the_call_has_the_line_its_context_and_a_timeout(self):
        llm = FakeLLM({"about_dummy": True, "put_down": True, "compliment_or_thanks": False})
        IntentClassifier(llm, timeout=5.0)("He looks like he's waiting for a treat now.",
                                           "[robot] Dummy finished going to the start pose")
        prompt, schema, timeout = llm.calls[0]
        self.assertIn("He looks like he's waiting for a treat now.", prompt)
        self.assertIn("[robot] Dummy finished going to the start pose", prompt)
        self.assertEqual((schema, timeout), (SCHEMA, 5.0))
        IntentClassifier(llm)("Dummy, hi.")
        self.assertNotIn("What Appy was answering", llm.calls[1][0])

    def test_built_on_a_client_that_doesnt_retry(self):
        # review: the shared client retries twice, so the 8 s timeout was ~25 s live (one call: 25.5 s)
        class Client:
            def with_options(self, **kw):
                self.options = kw
                return "side"
        client = Client()
        c = IntentClassifier.build(client, "gemma")
        self.assertEqual(client.options, {"max_retries": 0})
        self.assertEqual((c.llm._client, c.llm._model, c.llm._max_tokens), ("side", "gemma", MAX_TOKENS))


class BanterWithTheModelTests(unittest.TestCase):
    def setUp(self):
        self.c = Clock()

    def banter(self, **kw):
        return Banter(self.c, "max", Verdicts(**kw))

    def test_the_model_wins_over_the_patterns(self):
        roast = "Don't kid yourself, Dummy, a desk fan has more ambition."  # no pattern knows it
        b = self.banter(verdicts={roast: TEASE, "Good boy, Dummy.": PRAISE})
        self.assertEqual(b.tag(roast), (TEASE, roast))
        self.assertEqual(b.tag("Good boy, Dummy."), (PRAISE, "Good boy, Dummy."))  # the pattern says dig
        self.assertEqual(Banter(self.c, "max").tag(roast), (ABOUT, roast))  # what the patterns alone did

    def test_a_line_to_tudor_that_names_him_isnt_sent(self):
        line = "It's just Dummy and the USB ports running at the workbench. Should I shut them down?"
        self.assertIsNone(self.banter(default=NOT_ABOUT).tag(line))

    def test_no_verdict_falls_back_to_the_patterns(self):
        b = self.banter(default=None)
        self.assertEqual(b.tag("Dummy, you clumsy goofball.")[0], TEASE)
        self.assertEqual(b.tag("Not bad, Dummy.")[0], PRAISE)
        self.assertEqual(b.tag("Dummy's at his perch.")[0], ABOUT)
        self.assertIsNone(b.tag("Sunny, 12 degrees, sir.", about_turn=True))

        def boom(line, context=""):
            raise RuntimeError("model server gone")
        self.assertEqual(Banter(self.c, "max", boom).tag("Dummy, you clumsy goofball.")[0], TEASE)

    def test_no_call_for_a_line_not_about_him(self):
        v = Verdicts(default=TEASE)
        b = Banter(self.c, "max", v)
        self.assertIsNone(b.tag("The printer's at 40 percent, sir."))
        self.assertIsNone(b.tag("Told Dummy he's a good boy, sir.", tudor_asked=True))
        self.assertEqual(v.calls, [])

    def test_the_context_goes_with_the_line(self):
        v = Verdicts(default=TEASE)
        Banter(self.c, "max", v).tag("He looks pleased with himself.", about_turn=True,
                                     context="dummy's a great member of the lab isn't he?")
        self.assertEqual(v.calls, [("He looks pleased with himself.", "dummy's a great member of the lab isn't he?")])

    def test_the_old_rules_hold_with_the_model(self):
        b = self.banter(default=TEASE)
        b.after_report = 120.0
        b.report_came()
        self.assertIsNone(b.tag("Dummy, you menace."))  # no dig answering his report
        b = self.banter(default=ABOUT)
        self.assertIsNone(b.tag("He put it down.", about_turn=True, robot_turn=True))  # no plain talk on a job
        self.assertIsNone(b.tag("Dummy, pick up the pen."))  # an order is never plain talk
        v = Verdicts(default=TEASE)
        self.assertEqual(Banter(self.c, "max", v).tag("Dummy, give us a wave."), ("appy_own", "Dummy, wave"))
        self.assertEqual(v.calls, [])  # his own order first: found in code


def make(verdicts=None, default=None, run=None):
    turns = []
    dummy = FakeDummy()
    dummy.link = Link()
    v = Verdicts(verdicts, default)
    r = Robots(dummy, Fifi(None), lambda: "banter", turns.append, lambda t: None,
               run=run or (lambda fn: fn()), chatty="max", classify=v)
    r.pump.up = True
    r.rng = Rng()
    return r, dummy, turns, v


def say(r, turn, source, reply):
    r.turn_started(turn, source)
    r.turn_done(reply)


class RobotsWithTheModelTests(unittest.TestCase):
    def test_a_rally_answer_goes_as_the_model_reads_it(self):
        line = "Don't act like you understand me, Dummy. You're just a collection of servos and attitude."
        for verdict, intent in ((TEASE, TEASE), (PRAISE, PRAISE), (ABOUT, ABOUT), (NOT_ABOUT, ABOUT)):
            r, dummy, turns, _ = make(default=verdict)
            r.rally_kinds = ("appy_praise",)  # asked for a compliment...
            r.on_dummy_event(report(12, 1))
            say(r, turns[-1], "robot", line)
            self.assertEqual(dummy.link.said, [(line, intent, 12)], verdict)

    def test_a_rally_without_the_model_never_sends_unread_praise(self):
        r, dummy, turns, _ = make(default=None)
        r.rally_kinds = ("appy_praise",)
        r.on_dummy_event(report(12, 1))
        say(r, turns[-1], "robot", "Well, Dummy, that was a move.")
        self.assertEqual(dummy.link.said, [("Well, Dummy, that was a move.", ABOUT, 12)])

    def test_a_dig_at_his_job_goes_without_his_name(self):
        line = "He's back in his starting pose. He looks like he's waiting for a treat now."
        r, dummy, _, v = make(default=TEASE)
        say(r, "[robot] Dummy finished: going to the start pose", "robot", line)
        self.assertEqual(dummy.link.said, [(line, TEASE, None)])
        self.assertEqual(v.calls[0][1], "[robot] Dummy finished: going to the start pose")

    def test_a_line_to_tudor_naming_him_isnt_sent(self):
        r, dummy, _, _ = make(default=NOT_ABOUT)
        say(r, "[presence] Tudor is back at the desk", "presence",
            "Want me to open up any of the project notes, like Fifi or Dummy?")
        self.assertEqual(dummy.link.said, [])

    def test_only_turns_that_get_the_dummy_hint_are_judged(self):
        # review of #92 (live): on turns without the hint the model sent 8 of 20 lines naming him that
        # weren't about him ("open the notes for Fifi or Dummy"); like the hint, Appy's own openers,
        # news lines and Tudor's turns that don't name him aren't banter
        for turn, source in (("[presence] Tudor is back at the desk", "presence"),
                             ("[proactive] Something on the bench is still on", "proactive"),
                             ("turn chatty mode on", "voice"), ("what's on at the bench?", "text")):
            r, dummy, _, v = make(default=TEASE)
            say(r, turn, source, "Dummy's still on, sir, glaring at the wall like an overeager puppy.")
            self.assertEqual((dummy.link.said, v.calls), ([], []), turn)
        # his job's result (a robot turn) and Tudor's turns naming him still are
        r, dummy, _, v = make(default=TEASE)
        say(r, "[robot] Dummy finished: going to the start pose", "robot", "He looks like he wants a treat.")
        say(r, "is dummy ok?", "voice", "Dummy? Still an overeager puppy, sir.")
        self.assertEqual(len(v.calls), 2)

    def test_the_verdict_is_off_the_turns_thread(self):
        later = []
        r, dummy, _, v = make(default=TEASE, run=later.append)
        say(r, "dummy's great, isn't he?", "text", "He's a paperweight with opinions, sir.")
        self.assertEqual((v.calls, dummy.link.said), ([], []))  # turn_done returned without the call
        for fn in later:
            fn()
        self.assertEqual(dummy.link.said, [("He's a paperweight with opinions, sir.", TEASE, None)])


if __name__ == "__main__":
    unittest.main()
