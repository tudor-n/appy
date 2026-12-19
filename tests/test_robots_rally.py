"""Rallies (Tudor, 14 Dec): Appy and Dummy keep going at it for a while, not scripted. Dummy's
reports carry "round" and "ended"; Appy answers one with reply_to=<its seq> by a chance that drops
each round and grows with the chatty level, and sometimes has the last word once he's ended it."""
import json
import random
import unittest

from robots import RALLY_CHANCE, Robots
from robots.fifi import Fifi
from tests.test_robots_wiring import FakeDummy


class Link:
    url = "http://x"

    def __init__(self):
        self.said = []
        self.talk_intents = ("appy_tease", "appy_praise", "appy_about")
        self.live = True

    def say(self, text, need_wake=False, intent="tudor_asked", reply_to=None):
        self.said.append((text, intent, reply_to))
        return {"ok": True}

    def presence(self, body):
        return {"ok": True}

    def talking(self, on):
        return {"ok": True}


class Rng:
    """random() answers from a list (then 0.0); choice() takes the first allowed."""

    def __init__(self, rolls=()):
        self.rolls = list(rolls)

    def random(self):
        return self.rolls.pop(0) if self.rolls else 0.0

    def choice(self, seq):
        return seq[0]


def make(level="max", mode="banter", rolls=()):
    box, turns = {"mode": mode}, []
    dummy = FakeDummy()
    dummy.link = Link()
    r = Robots(dummy, Fifi(None), lambda: box["mode"], turns.append, lambda t: None,
               run=lambda fn: fn(), chatty=level)
    r.pump.up = True
    r.rng = Rng(rolls)
    return r, dummy, turns, box


def report(seq, rnd, ended=False, did="shook his head", at="appy", **extra):
    return {"kind": "report", "seq": seq, "round": rnd, "ended": ended, "did": did, "at": at,
            "why": "you teased him", "mood": {"grudge": 0.4}, **extra}


def answer(r, turn, reply):
    r.turn_started(turn, "robot")
    r.turn_done(reply)


class RallyTests(unittest.TestCase):
    def test_a_rally_answer_goes_back_with_reply_to(self):
        r, dummy, turns, _ = make()
        r.on_dummy_event(report(7, 1))
        self.assertEqual(len(turns), 1)
        self.assertIn("answer him back", turns[0].lower())
        answer(r, turns[0], "Dummy, you overeager toaster.")
        self.assertEqual(dummy.link.said, [("Dummy, you overeager toaster.", "appy_tease", 7)])

    def test_round_after_round_at_max(self):
        r, dummy, turns, _ = make()
        for seq, rnd in ((3, 1), (5, 2), (8, 3)):
            r.on_dummy_event(report(seq, rnd))
            answer(r, turns[-1], f"Dummy, round {rnd}, you clumsy goofball.")
        self.assertEqual([s[2] for s in dummy.link.said], [3, 5, 8])  # no report gap inside a rally

    def test_the_chance_drops_each_round(self):
        for level, chances in RALLY_CHANCE.items():
            self.assertEqual(list(chances), sorted(chances, reverse=True), level)
        self.assertGreater(RALLY_CHANCE["max"][0], RALLY_CHANCE["test"][0])
        self.assertGreater(RALLY_CHANCE["test"][0], RALLY_CHANCE["off"][0])
        self.assertGreater(len(RALLY_CHANCE["max"]), len(RALLY_CHANCE["off"]))
        r, dummy, turns, _ = make(level="off", rolls=[0.99])  # the roll misses: answered, not sent
        r.on_dummy_event(report(4, 1))
        self.assertEqual(len(turns), 1)
        self.assertIn("don't give him another order or tease him again", turns[0])
        answer(r, turns[0], "Dummy, you clumsy goofball.")
        self.assertEqual(dummy.link.said, [])
        r, _, turns, _ = make(level="off")
        r.on_dummy_event(report(4, len(RALLY_CHANCE["off"]) + 1))  # past the last round it has
        self.assertNotIn("answer him back", turns[-1].lower())

    def test_the_kind_varies(self):
        r, dummy, turns, _ = make()
        r.rng = random.Random(3)
        kinds = set()
        for seq in range(1, 9):
            r.rally_last = None if seq == 1 else r.rally_last
            r.on_dummy_event(report(seq, 1 + seq % 5))
            kinds.add(r.rally_last)
            answer(r, turns[-1], "Fine, Dummy.")
        self.assertGreater(len(kinds), 1)

    def test_the_last_word_after_he_ends_it(self):
        r, dummy, turns, _ = make()
        r.on_dummy_event(report(9, 4, ended=True, did="turned his back on you"))
        self.assertIn("last word", turns[-1])
        answer(r, turns[-1], "Suit yourself, Dummy, you sulky toaster.")
        self.assertEqual(dummy.link.said[-1], ("Suit yourself, Dummy, you sulky toaster.", "appy_tease", None))
        r, dummy, turns, _ = make(level="off", rolls=[0.99])
        r.on_dummy_event(report(9, 4, ended=True))
        self.assertNotIn("last word", turns[-1])

    def test_no_rally_on_an_older_dummy_in_focus_or_with_live_off(self):
        r, dummy, turns, _ = make()
        r.on_dummy_event({"kind": "report", "seq": 3, "did": "shook his head", "at": "appy"})  # no round
        answer(r, turns[-1], "Dummy, you clumsy goofball.")
        self.assertEqual(dummy.link.said, [])
        r, dummy, turns, box = make(mode="focus")
        r.on_dummy_event(report(3, 1))
        self.assertEqual(turns, [])
        r, dummy, turns, _ = make()
        dummy.link.live = False
        r.on_dummy_event(report(3, 1))
        self.assertTrue(all("answer him back" not in t.lower() for t in turns))

    def test_only_his_answers_to_appy(self):
        r, dummy, turns, _ = make()
        r.on_dummy_event(report(3, 1, at="tudor", did="waved at you"))
        self.assertNotIn("answer him back", turns[-1].lower())

    def test_plain_talk_in_a_rally_still_goes(self):
        r, dummy, turns, _ = make()
        r.rally_kinds = ("appy_about",)
        r.on_dummy_event(report(6, 1))
        answer(r, turns[-1], "He does that every time, sir.")
        self.assertEqual(dummy.link.said, [("He does that every time, sir.", "appy_about", 6)])

    def test_a_roast_asked_as_praise_never_goes_as_praise(self):
        # live 18 Dec: asked for a grudging compliment, Gemma roasted him, and the line went as
        # appy_praise (he bounced, pleased). Praise goes only when the line reads as praise.
        for line, intent in (
                ("Don't act like you understand me, Dummy. You're just a collection of servos and attitude.",
                 "appy_tease"),
                # a grudging tone around real praise isn't a dig (Tudor, 19 Dec); unread: plain talk
                ("Fine, Dummy, you've got some personality. Just don't let it go to your head.", "appy_about"),
                ("Careful, boss, or he'll start thinking he's actually useful.", "appy_tease"),
                ("Well, Dummy, that was a move.", "appy_about"),  # nothing to read: neutral, not praise
                ("Not bad, Dummy, I'll give you that.", "appy_praise")):
            r, dummy, turns, _ = make()
            r.rally_kinds = ("appy_praise",)
            r.on_dummy_event(report(9, 1))
            answer(r, turns[-1], line)
            self.assertEqual(dummy.link.said, [(line, intent, 9)], line)

    def test_unread_praise_is_dropped_for_a_dummy_without_plain_talk(self):
        r, dummy, turns, _ = make()
        dummy.link.talk_intents = ("appy_tease", "appy_praise")
        r.rally_kinds = ("appy_praise",)
        r.on_dummy_event(report(9, 1))
        answer(r, turns[-1], "Well, Dummy, that was a move.")
        self.assertEqual(dummy.link.said, [])

    def test_appy_about_only_to_a_dummy_who_takes_it(self):
        r, dummy, turns, _ = make()
        dummy.link.talk_intents = ("appy_tease", "appy_praise")
        r.rally_kinds = ("appy_about", "appy_tease")
        r.on_dummy_event(report(6, 1))
        self.assertEqual(r.rally_last, "appy_tease")

    def test_answering_him_back_may_be_an_aside_to_tudor(self):
        # Tudor, review of #92: an aside ("Careful, or he'll start thinking he's actually useful") is
        # fine. Live (exp/intent-tag): no title note on these turns is what keeps "sir" off Dummy
        # (0/58), with no "no sir or boss" line; asides to Tudor still came in 13-30%
        for ended in (False, True):
            r, _, turns, _ = make()
            r.on_dummy_event(report(7, 1, ended=ended))
            self.assertIn("said to him, or to Tudor about him", turns[-1])
            self.assertNotIn("sir or boss", turns[-1])
            self.assertNotIn("by name", turns[-1])

    def test_praise_is_asked_for_as_a_real_compliment(self):
        # live (exp/intent-tag): "a grudging compliment" got real ones on 33% of lines, this 48%
        r, _, turns, _ = make()
        r.rally_kinds = ("appy_praise",)
        r.on_dummy_event(report(7, 1))
        self.assertIn("a real compliment, grudging in tone, no jab", turns[-1])

    def test_turns_answering_him_get_no_title(self):
        # main.py leaves out address.py's "call him 'sir'" note on these: "him" read as Dummy
        r, _, turns, _ = make()
        r.on_dummy_event(report(7, 1))  # a rally's turn
        self.assertTrue(r.answers_dummy(turns[-1], "robot"))
        self.assertFalse(r.answers_dummy(turns[-1], "voice"))
        answer(r, turns[-1], "Dummy, you overeager toaster.")
        self.assertFalse(r.answers_dummy(turns[-1], "robot"))  # answered: that turn is over
        r, _, turns, _ = make(level="off", rolls=[0.99])  # a report answered, not as a rally
        r.on_dummy_event(report(4, 1))
        self.assertTrue(r.answers_dummy(turns[-1], "robot"))
        answer(r, turns[-1], "Suit yourself.")
        self.assertFalse(r.answers_dummy(turns[-1], "robot"))
        # a job's result is told to Tudor: it keeps its "sir"
        self.assertFalse(r.answers_dummy("[robot] Dummy finished what Tudor asked (wave): done.", "robot"))

    def test_status_and_the_link(self):
        from robots.link import RobotLink
        import inspect
        self.assertIn("reply_to", inspect.signature(RobotLink.say).parameters)
        r, _, _, _ = make()
        self.assertIn("max", json.loads(r.tool_robot_chatty("max"))["chatty"])


if __name__ == "__main__":
    unittest.main()
