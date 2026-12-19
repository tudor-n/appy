"""Chatty test mode starts things (Tudor, 19 Dec: "does chatty mode actually work?"). Live on 19 Dec
neither side ever started a spar: Appy sent Dummy a line only on a turn of Tudor's naming him, and
Dummy reports only his reactions to Appy, so with both chatty switches on nothing happened for five
minutes until Tudor said "talk with dummy". Now, in chatty mode, after a quiet spell (SPAR_QUIET_S
for the level) Appy opens one himself; and a rally report whose roll misses is left unanswered
instead of answered with a line that never reaches him ("Fine, have it your way..." went nowhere)."""
import unittest

from robots import SPAR_QUIET_S, SPAR_STALE_S, Robots
from robots.banter import HINT
from robots.fifi import Fifi
from tests.test_robots_rally import Link, report
from tests.test_robots_wiring import FakeDummy


class Rng:
    """random() from a list (then 0.0), choice() the first allowed, uniform() the low end."""

    def __init__(self, rolls=()):
        self.rolls = list(rolls)

    def random(self):
        return self.rolls.pop(0) if self.rolls else 0.0

    def choice(self, seq):
        return seq[0]

    def uniform(self, a, b):
        return a


def make(level="test", mode="banter", place="desk", rolls=()):
    box, turns, now = {"mode": mode}, [], [1000.0]
    dummy = FakeDummy()
    dummy.link = Link()
    r = Robots(dummy, Fifi(None), lambda: box["mode"], turns.append, lambda t: None,
               clock=lambda: now[0], run=lambda fn: fn(), chatty=level)
    r.pump.up = True
    r.rng = Rng(rolls)
    r.place = lambda: box.get("place", place)
    return r, dummy, turns, box, now


def quiet(r, now, extra=1.0):
    """Let the level's quiet spell (its low end) go by."""
    now[0] += SPAR_QUIET_S[r.chatty_level][0] + extra


def answer(r, turn, reply):
    r.turn_started(turn, "robot")
    r.turn_done(reply)


class SparTests(unittest.TestCase):
    def test_quiet_spell_in_chatty_mode_starts_a_spar(self):
        r, dummy, turns, _, now = make()
        quiet(r, now)
        r.spar_tick()
        self.assertEqual(len(turns), 1)
        self.assertIn("start something", turns[0].lower())
        self.assertTrue(r.hint(turns[0], "robot").startswith(HINT))  # who Dummy is to him
        self.assertIn("start something", r.hint(turns[0], "robot").lower())
        self.assertTrue(r.answers_dummy(turns[0], "robot"))  # said to him: no "sir" note
        answer(r, turns[0], "Dummy, you overeager toaster, still on that perch?")
        self.assertEqual(dummy.link.said,
                         [("Dummy, you overeager toaster, still on that perch?", "appy_tease", None)])

    def test_not_before_the_quiet_spell(self):
        r, _, turns, _, now = make()
        now[0] += SPAR_QUIET_S["test"][0] - 1.0
        r.spar_tick()
        self.assertEqual(turns, [])

    def test_max_is_quicker_than_test(self):
        self.assertLess(SPAR_QUIET_S["max"][1], SPAR_QUIET_S["test"][0])
        self.assertNotIn("off", SPAR_QUIET_S)

    def test_never_with_chatty_off(self):
        r, _, turns, _, now = make(level="off")
        now[0] += 3600.0
        r.spar_tick()
        self.assertEqual(turns, [])

    def test_switching_chatty_on_starts_the_quiet_spell_then(self):
        r, _, turns, _, now = make(level="off")
        now[0] += 3600.0
        r.set_chatty("test")
        r.spar_tick()
        self.assertEqual(turns, [])  # not straight away
        quiet(r, now)
        r.spar_tick()
        self.assertEqual(len(turns), 1)

    def test_one_at_a_time(self):
        r, _, turns, _, now = make()
        quiet(r, now)
        r.spar_tick()
        now[0] += SPAR_STALE_S - 1.0
        r.spar_tick()  # the first one isn't said yet
        self.assertEqual(len(turns), 1)

    def test_one_main_dropped_as_stale_doesnt_block_the_next(self):
        r, _, turns, _, now = make()
        quiet(r, now)
        r.spar_tick()  # queued, never said (main drops a robot turn waiting over 120 s)
        now[0] += SPAR_STALE_S + 1.0
        r.spar_tick()
        self.assertEqual(len(turns), 2)
        self.assertNotIn(turns[0], r.rally_turns)  # the old one forgotten
        self.assertEqual(r.rally_turns[turns[1]], [(None, "appy_praise")])  # never the same kind twice

    def test_the_next_one_waits_a_quiet_spell_after_the_last_line(self):
        r, _, turns, _, now = make()
        quiet(r, now)
        r.spar_tick()
        answer(r, turns[0], "Dummy, you clumsy goofball.")
        quiet(r, now, extra=-1.0)
        r.spar_tick()
        self.assertEqual(len(turns), 1)
        now[0] += 2.0
        r.spar_tick()
        self.assertEqual(len(turns), 2)

    def test_his_report_or_any_turn_resets_the_quiet_spell(self):
        for poke in ("report", "turn"):
            r, _, turns, _, now = make(rolls=[0.99])  # a report: the rally roll misses
            quiet(r, now, extra=-5.0)
            if poke == "report":
                r.on_dummy_event(report(4, 1))
            else:
                r.turn_started("what's the weather?", "voice")
                r.turn_done("Sunny, sir.")
            now[0] += 10.0
            r.spar_tick()
            self.assertEqual(turns, [], poke)

    def test_not_while_a_turn_is_running(self):
        r, _, turns, _, now = make()
        r.turn_started("tell me a long story", "voice")
        quiet(r, now)  # still talking a quiet spell later
        r.spar_tick()
        self.assertEqual(turns, [])

    def test_not_when_he_cant_take_it(self):
        cases = {
            "focus": dict(mode="focus"),
            "Tudor out": dict(place="out"),
        }
        for name, kw in cases.items():
            r, _, turns, _, now = make(**kw)
            quiet(r, now)
            r.spar_tick()
            self.assertEqual(turns, [], name)
        r, dummy, turns, _, now = make()
        dummy.link.live = False
        quiet(r, now)
        r.spar_tick()
        self.assertEqual(turns, [], "Live off")
        r, _, turns, _, now = make()
        r.pump.up = False
        quiet(r, now)
        r.spar_tick()
        self.assertEqual(turns, [], "his app not up")
        r, _, turns, _, now = make()
        r.jobs[1] = ("pick", "the pliers", now[0], 0)
        quiet(r, now)
        r.spar_tick()
        self.assertEqual(turns, [], "a job of Tudor's running")

    def test_in_the_room_without_a_place_still_spars(self):
        r, _, turns, _, now = make(place=None)  # the laptop camera blind: in the room
        quiet(r, now)
        r.spar_tick()
        self.assertEqual(len(turns), 1)

    def test_plain_talk_only_to_a_dummy_who_takes_it(self):
        r, dummy, turns, _, now = make()
        dummy.link.talk_intents = ("appy_tease", "appy_praise")
        r.rally_kinds = ("appy_about",)
        quiet(r, now)
        r.spar_tick()
        self.assertNotIn("dry remark", turns[0])  # never asked for what he can't take


class RallyMissTests(unittest.TestCase):
    """Live 19 Dec: round 2's roll missed, the report went the plain way, and Appy's "Fine, have it
    your way. I'll just leave you to your sulking." was said to the room, never sent to him."""

    def test_a_missed_roll_in_chatty_mode_says_nothing(self):
        for rep in (report(22, 2), report(23, 3, ended=True)):
            r, dummy, turns, _, now = make(rolls=[0.99])
            r.on_dummy_event(rep)
            self.assertEqual(turns, [], rep)

    def test_a_report_without_rounds_is_still_answered_the_old_way(self):
        r, _, turns, _, _ = make()
        r.on_dummy_event({"kind": "report", "seq": 3, "did": "shook his head", "at": "appy"})
        self.assertEqual(len(turns), 1)


if __name__ == "__main__":
    unittest.main()
