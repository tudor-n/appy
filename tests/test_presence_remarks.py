import random
import unittest

from presence.remarks import LIVELY, Offers, Remarks, Timings, wants_quiet


class RemarksBase(unittest.TestCase):
    def setUp(self):
        self.t = 1000.0
        self.due = []
        self.mode = "banter"
        self.answer = True      # what main.py reports back: said (True), dropped (False), nothing (None)
        self.r = self.make()

    def make(self, timings=Timings()):
        def on_due(kind, place, minutes, *came_from):
            self.due.append((kind, place, minutes, *came_from))
            if self.answer is not None:
                self.r.result(self.answer)
        return Remarks(on_due, lambda: self.mode, timings, clock=lambda: self.t, log=lambda line: None)

    def stay(self, place, seconds, step=1.0):
        end = self.t + seconds
        while self.t < end - 1e-9:
            self.t += step
            self.r.tick(place)

    def breaks(self):
        return [d for d in self.due if d[0] == "break"]


class BackAtTheDeskTests(RemarksBase):
    """Tudor (live test 2026-12-04, option B): coming back to the desk after a while at the
    workbench or the corner gets a line; a short trip stays quiet."""

    def backs(self):
        return [d for d in self.due if d[0] == "back"]

    def test_back_at_the_desk_after_a_while_at_the_bench(self):
        self.stay("desk", 120)                          # where he arrived: nothing
        self.stay("workbench", 700)
        self.stay("desk", 120)
        self.assertEqual(self.backs(), [("back", "desk", 11, "workbench")])

    def test_a_short_trip_is_quiet(self):
        self.stay("desk", 120)
        self.stay("corner", 300)
        self.stay("desk", 300)
        self.assertEqual(self.backs(), [])

    def test_it_waits_for_him_to_settle_at_the_desk(self):
        self.stay("desk", 120)
        self.stay("workbench", 700)
        self.stay("desk", 30)
        self.assertEqual(self.backs(), [])
        self.stay("desk", 60)
        self.assertEqual(len(self.backs()), 1)

    def test_only_after_settling_somewhere(self):
        self.stay("desk", 120)
        for _ in range(35):                             # 10+ min of flicker, never settled
            self.stay("doorway", 10)
            self.stay("workbench", 10)
        self.stay("desk", 120)
        self.assertEqual(self.backs(), [])

    def test_coming_in_from_out_is_the_hello_not_a_back(self):
        self.stay("desk", 120)
        self.stay("workbench", 700)
        self.stay("out", 60)
        self.stay("doorway", 5)
        self.stay("desk", 120)
        self.assertEqual(self.backs(), [])

    def test_a_desk_flicker_on_the_way_doesnt_restart_the_trip(self):
        self.stay("desk", 120)
        self.stay("workbench", 400)
        self.stay("desk", 3)                            # passing by, not settled
        self.stay("workbench", 300)
        self.stay("desk", 120)
        self.assertEqual(self.backs(), [("back", "desk", 11, "workbench")])

    def test_every_long_trip_gets_one(self):
        self.stay("desk", 120)
        self.stay("workbench", 700)
        self.stay("desk", 600)
        self.stay("corner", 900)
        self.stay("desk", 600)
        self.assertEqual([d[3] for d in self.backs()], ["workbench", "corner"])

    def test_back_isnt_said_long_after(self):
        self.stay("desk", 120)
        self.stay("workbench", 700)
        self.r.replied("not now")                       # an hour of quiet, and he sits down meanwhile
        self.stay("desk", 3700)
        self.assertEqual(self.backs(), [])

    def test_a_dropped_back_line_comes_again(self):
        self.answer = False
        self.stay("desk", 120)
        self.stay("workbench", 700)
        self.stay("desk", 61)
        self.answer = True
        self.stay("desk", 120)
        self.assertEqual(len(self.backs()), 2)          # dropped once, then said
        self.stay("desk", 300)
        self.assertEqual(len(self.backs()), 2)

    def test_lively_short_trips_are_quiet(self):
        # QA 2026-12-09: 10 s away was enough for a "back" line, so every trip for a part got
        # one (53 on 5 Dec). A few minutes away now; a quick trip stays quiet
        self.r = self.make(LIVELY)
        self.stay("desk", 60)
        self.stay("workbench", 90)
        self.stay("desk", 120)
        self.assertEqual(self.backs(), [])
        self.r.replied("hm")  # else the remarks before it, unanswered, keep this one quiet
        self.stay("workbench", 240)
        self.stay("desk", 120)
        self.assertEqual(len(self.backs()), 1)


class BackLineCapTests(RemarksBase):
    """QA 2026-12-09: "back" lines had no limit of their own; at most one per half hour now."""

    def setUp(self):
        super().setUp()
        self.r = self.make(Timings(back_repeat_s=1800.0))

    def backs(self):
        return [d for d in self.due if d[0] == "back"]

    def test_a_second_trip_within_the_half_hour_is_quiet(self):
        self.stay("desk", 120)
        self.stay("workbench", 700)
        self.stay("desk", 300)
        self.stay("corner", 700)
        self.stay("desk", 300)
        self.assertEqual([d[3] for d in self.backs()], ["workbench"])

    def test_a_quiet_return_doesnt_come_due_later(self):
        self.stay("desk", 120)
        self.stay("workbench", 700)
        self.stay("desk", 300)
        self.stay("corner", 700)
        self.stay("desk", 1800)                          # sits on past the half hour
        self.assertEqual(len(self.backs()), 1)

    def test_after_the_half_hour_it_speaks_again(self):
        self.stay("desk", 120)
        self.stay("workbench", 700)
        self.stay("desk", 1500)
        self.stay("corner", 700)
        self.stay("desk", 120)
        self.assertEqual([d[3] for d in self.backs()], ["workbench", "corner"])

    def test_off_by_default(self):
        self.assertEqual(Timings().back_repeat_s, 0.0)


class OfferTests(unittest.TestCase):
    """QA 2026-12-09 (stress day): every remark could offer, so 71/85 lines asked something and
    the lamp was offered 5 times in one session. Code decides now: about 1 remark in 3 offers,
    never two in a row, and the same thing isn't offered again within the hour."""

    def setUp(self):
        self.t = 1000.0
        self.o = Offers(Timings(), clock=lambda: self.t, rng=random.Random(0))

    def test_about_one_in_three_never_two_in_a_row(self):
        allowed = []
        for n in range(600):
            ok, _ = self.o.plan()
            allowed.append(ok)
            self.o.said([f"thing{n}"] if ok else [])
            self.t += 60
        for one, two in zip(allowed, allowed[1:]):
            self.assertFalse(one and two)
        self.assertGreater(sum(allowed) / len(allowed), 0.25)
        self.assertLess(sum(allowed) / len(allowed), 0.42)

    def test_a_remark_with_nothing_to_offer_doesnt_count_as_one(self):
        self.o.said([])
        self.o._rng = type("Yes", (), {"random": lambda self: 0.0})()
        self.assertTrue(self.o.plan()[0])

    def test_the_same_offer_not_again_within_the_hour(self):
        self.o.said(["lamp", "music"])
        self.t += 1000
        self.assertEqual(self.o.plan()[1], {"lamp", "music"})
        self.o.said(["led"])
        self.t += 2700
        self.assertEqual(self.o.plan()[1], {"led"})
        self.t += 1000
        self.assertEqual(self.o.plan()[1], set())

    def test_no_offer_after_a_no(self):
        self.o._rng = type("Yes", (), {"random": lambda self: 0.0})()
        self.o.said([])
        self.o.replied("nah")
        self.assertEqual(self.o.plan()[0], False)
        self.t += 1900
        self.assertEqual(self.o.plan()[0], True)


class DeclineTests(RemarksBase):
    """QA 2026-12-09: after "no thanks" to an offer, the next remarks offered again (10/10 in
    the harness). A no to a remark line keeps offers out of remarks for half an hour."""

    def said_a_remark(self):
        self.stay("desk", 120)
        self.stay("workbench", 120)
        self.assertEqual(self.due[-1][0], "remark")

    def test_no_thanks_after_a_remark_stops_offers_for_half_an_hour(self):
        self.said_a_remark()
        self.assertTrue(self.r.offers_ok())
        self.t += 10
        self.r.replied("No thanks.")
        self.assertFalse(self.r.offers_ok())
        self.t += 1700
        self.assertFalse(self.r.offers_ok())
        self.t += 200
        self.assertTrue(self.r.offers_ok())

    def test_the_ways_he_says_no(self):
        for text in ("no", "nah", "nope", "no thanks", "Nah, I'm good.", "no thank you appy",
                     "not now", "I'm good, thanks"):
            self.setUp()
            self.said_a_remark()
            self.r.replied(text)
            self.assertFalse(self.r.offers_ok(), text)

    def test_a_no_said_to_appy(self):
        # review of PR #49: while music plays, only lines with "Appy" get through, so the
        # realistic no starts with his name
        from presence.remarks import is_decline
        for text in ("Appy, no thanks", "hey Appy, no thanks", "ok appy no", "Okay Appy, nah.",
                     "not right now", "maybe later", "no, I'm busy", "I'm good", "I am good",
                     "thanks but no", "nah I'm good", "Appy, maybe later"):
            self.assertTrue(is_decline(text), text)
        for text in ("no way, that's awesome", "nope, the other one", "no lights", "appy",
                     "hey appy", "appy, play some music", "maybe", "later"):
            self.assertFalse(is_decline(text), text)

    def test_a_no_with_something_else_isnt_a_decline(self):
        for text in ("no, turn on the lamp", "no, the lights", "yes please", "sure",
                     "what's the weather?", "nothing much"):
            self.setUp()
            self.said_a_remark()
            self.r.replied(text)
            self.assertTrue(self.r.offers_ok(), text)

    def test_only_his_answer_to_a_remark(self):
        self.r.replied("no")                       # no remark said yet
        self.assertTrue(self.r.offers_ok())
        self.said_a_remark()
        self.r.replied("what's the weather?")      # he moved on: a later no is about that
        self.r.replied("no")
        self.assertTrue(self.r.offers_ok())

    def test_a_dropped_remark_wasnt_heard(self):
        self.answer = False
        self.stay("desk", 120)
        self.stay("workbench", 120)
        self.r.replied("no")
        self.assertTrue(self.r.offers_ok())

    def test_too_late_to_be_an_answer(self):
        self.said_a_remark()
        self.t += 600
        self.r.replied("no")
        self.assertTrue(self.r.offers_ok())


class OnResultTests(RemarksBase):
    def test_remarks_on_result(self):
        got = []
        r = Remarks(lambda *due: None, lambda: "banter", Timings(), clock=lambda: self.t,
                    log=lambda line: None, on_result=lambda *told: got.append(told))
        r.result(True, "A line.")
        r.result(False)
        self.assertEqual(got, [(True, "A line."), (False, "")])


class PatienceTests(RemarksBase):
    """Ignored, he says less; told to be quiet, he is."""

    def setUp(self):
        super().setUp()
        self.r = self.make(Timings(repeat_s=60.0, break_s=1e9, patience_s=(0.0, 600.0, 1800.0, 3600.0)))
        self.stay("desk", 61)  # where he arrived

    def test_each_unanswered_line_makes_the_next_wait_longer(self):
        said = []
        for _ in range(4):
            before = len(self.due)
            began = self.t
            while len(self.due) == before:
                self.stay("workbench", 30)
            said.append(self.t - began)
        self.assertLess(said[0], 200)
        for waited, least in zip(said[1:], (600, 1800, 3600)):
            self.assertAlmostEqual(waited, least, delta=61)

    def test_a_turn_of_his_starts_it_over(self):
        self.stay("workbench", 200)
        self.assertEqual(len(self.due), 1)
        self.r.replied("nice")
        self.stay("workbench", 200)
        self.assertEqual(len(self.due), 2)

    def test_asked_for_quiet_he_gets_an_hour_and_talking_doesnt_end_it(self):
        self.r.replied("can you just shut up")
        self.stay("workbench", 1800)
        self.r.replied("play some music")
        self.stay("workbench", 1700)
        self.assertEqual(self.due, [])
        self.stay("workbench", 200)
        self.assertEqual(len(self.due), 1)

    def test_what_asks_for_quiet(self):
        for text in ("shut up", "Leave me alone, Appy.", "not now", "I\u2019m busy", "let me focus"):
            self.assertTrue(wants_quiet(text), text)
        for text in ("let me work out the numbers", "I'm busy tomorrow, remind me at 9", "tell dummy to shut up",
                     "did he tell you to shut up?", "let me work on the arm with you"):
            self.assertFalse(wants_quiet(text), text)
        for text in ("no thanks", "play shut up and dance",
                     "what's the time now", "are you busy"):
            self.assertFalse(wants_quiet(text), text)


class KeptQuietTests(RemarksBase):
    def test_a_silent_remark_lets_the_next_one_offer(self):
        offers = Offers(Timings(), lambda: self.t, random.Random(1))
        offers.said(["music"], "Want some music?")
        self.assertFalse(any(offers.plan()[0] for _ in range(50)))
        offers.kept_quiet()
        self.assertTrue(any(offers.plan()[0] for _ in range(50)))


class RemarksTests(RemarksBase):
    def test_no_remark_at_the_arrival_place(self):
        self.stay("desk", 600)
        self.assertEqual(self.due, [])

    def test_doorway_then_desk_then_bench(self):
        # walking in, sitting at the desk for 20 s, then the bench for good: the bench is where he
        # arrived (the desk was never settled)
        self.r.arrived()
        self.stay("doorway", 5)
        self.stay("desk", 20)
        self.stay("workbench", 600)
        self.assertEqual(self.due, [])
        self.stay("desk", 61)
        self.assertEqual(self.due, [("remark", "desk", 0)])

    def test_moving_gets_one_remark_after_settling(self):
        self.stay("desk", 61)
        self.stay("workbench", 59)
        self.assertEqual(self.due, [])
        self.stay("workbench", 2)
        self.assertEqual(self.due, [("remark", "workbench", 0)])
        self.stay("workbench", 1800)
        self.assertEqual(self.due, [("remark", "workbench", 0)])

    def test_corner_waits_two_minutes(self):
        self.stay("desk", 61)
        self.stay("corner", 119)
        self.assertEqual(self.due, [])
        self.stay("corner", 2)
        self.assertEqual(self.due, [("remark", "corner", 0)])

    def test_once_per_place_per_hour(self):
        self.stay("desk", 61)
        self.stay("workbench", 61)                  # remark, ~122 s in
        self.stay("out", 1800)
        self.r.arrived()
        self.stay("desk", 61)
        self.stay("workbench", 61)                  # half an hour later: nothing
        self.assertEqual(self.due, [("remark", "workbench", 0)])
        self.stay("out", 1500)
        self.r.arrived()
        self.stay("desk", 61)
        self.stay("workbench", 130)                 # an hour after its remark: one more
        self.assertEqual(self.due, [("remark", "workbench", 0)] * 2)

    def test_flicker_restarts_the_settle_clock(self):
        self.stay("desk", 61)
        self.stay("workbench", 40)
        self.stay("corner", 5)
        self.stay("workbench", 40)
        self.assertEqual(self.due, [])
        self.stay("workbench", 21)
        self.assertEqual(self.due, [("remark", "workbench", 0)])

    def test_quiet_window(self):
        self.stay("desk", 61)
        self.r.turn_done()
        self.stay("workbench", 30)
        self.r.turn_done()
        self.stay("workbench", 59)
        self.assertEqual(self.due, [])
        self.stay("workbench", 1)
        self.assertEqual(self.due, [("remark", "workbench", 0)])

    def test_moved_on_before_quiet_is_dropped(self):
        self.stay("desk", 61)
        self.stay("workbench", 30)
        self.r.turn_done()
        self.stay("workbench", 40)                  # settled, but they're still talking
        self.stay("desk", 600)
        self.assertEqual(self.due, [])

    def test_focus_says_nothing_and_saves_nothing(self):
        self.mode = "focus"
        self.stay("desk", 61)
        self.stay("workbench", 61)
        self.assertEqual(self.due, [])
        self.mode = "banter"
        self.stay("workbench", 60)
        self.assertEqual(self.due, [])

    def test_break_after_an_hour_across_places(self):
        self.stay("desk", 40 * 60)
        self.stay("workbench", 25 * 60)
        self.assertEqual(self.breaks(), [("break", "workbench", 60)])
        self.stay("workbench", 3300)
        self.assertEqual(len(self.breaks()), 1)
        self.stay("workbench", 1)
        self.assertEqual(len(self.breaks()), 2)

    def test_leaving_resets_the_hour(self):
        self.stay("desk", 50 * 60)
        self.stay("out", 60)
        self.r.arrived()
        self.stay("desk", 50 * 60)
        self.assertEqual(self.breaks(), [])

    def test_announced_break_silences_everything(self):
        # in bed, the laptop camera may still see him "at the desk"
        self.stay("desk", 50 * 60)
        self.r.take_break(True)
        self.stay("workbench", 30 * 60)
        self.assertEqual(self.due, [])
        self.r.take_break(False)                    # "I'm back": a fresh hour, no remark for where he is
        self.stay("workbench", 3599)
        self.assertEqual(self.due, [])
        self.stay("workbench", 1)
        self.assertEqual(self.due, [("break", "workbench", 60)])

    def test_going_out_ends_an_announced_break(self):
        self.r.take_break(True)
        self.stay("desk", 60)
        self.stay("out", 60)
        self.r.arrived()
        self.stay("desk", 3601)
        self.assertEqual(len(self.breaks()), 1)

    def test_break_beats_remark(self):
        self.stay("desk", 3540)
        self.stay("workbench", 61)                  # the hour and the bench's minute, same tick
        self.assertEqual(self.due, [("break", "workbench", 60)])
        self.stay("workbench", 120)
        self.assertEqual(self.due, [("break", "workbench", 60)])

    def test_dropped_is_still_due(self):
        self.answer = False                         # Tudor spoke: main.py dropped it
        self.stay("desk", 61)
        self.stay("workbench", 61)
        self.assertEqual(len(self.due), 1)
        self.r.turn_done()
        self.stay("workbench", 59)
        self.assertEqual(len(self.due), 1)
        self.stay("workbench", 1)
        self.assertEqual(self.due, [("remark", "workbench", 0)] * 2)

    def test_a_lost_result_times_out(self):
        self.answer = None
        self.stay("desk", 61)
        self.stay("workbench", 61)
        self.assertEqual(len(self.due), 1)
        self.stay("workbench", 119)
        self.assertEqual(len(self.due), 1)
        self.stay("workbench", 1)
        self.assertEqual(len(self.due), 2)

    def test_reset_keeps_an_announced_break(self):
        self.r.take_break(True)
        self.r.reset()
        self.stay("desk", 7200)
        self.assertEqual(self.due, [])

    def test_fast_timings(self):
        self.r = self.make(LIVELY)
        self.stay("desk", 25)
        self.stay("workbench", 25)
        self.assertEqual(self.due, [("remark", "workbench", 0)])
        # the break hour stays an hour in fast mode (Tudor, live test: a nudge every minute nagged)
        self.stay("workbench", 600)
        self.assertEqual(self.due, [("remark", "workbench", 0)])
        self.assertEqual(LIVELY.break_s, 3600.0)

    def test_lively_walking_past_says_nothing(self):
        # QA 2026-12-09: a 3 s settle made a few seconds passing the corner count as a stop
        self.r = self.make(LIVELY)
        self.stay("desk", 60)
        self.stay("corner", 8)
        self.stay("desk", 60)
        self.assertEqual(self.due, [])


class TurnInProgressTests(RemarksBase):
    """Final review 2026-12-04: the rules only knew when a turn ended."""

    def test_nothing_comes_due_during_a_turn(self):
        self.stay("desk", 61)
        self.stay("workbench", 30)
        self.r.turn_started()                       # he starts talking
        self.stay("workbench", 100)
        self.assertEqual(self.due, [])
        self.r.turn_done()
        self.stay("workbench", 60)
        self.assertEqual(self.due, [("remark", "workbench", 0)])

    def test_a_turn_that_never_ends_stops_blocking(self):
        self.stay("desk", 61)
        self.r.turn_started()                       # a voice start whose turn was thrown away
        self.stay("workbench", 121)
        self.assertEqual(self.due, [("remark", "workbench", 0)])

    def test_still_wanted(self):
        self.answer = None                          # queued, main.py hasn't run it yet
        self.stay("desk", 61)
        self.stay("workbench", 61)
        self.assertTrue(self.r.still_wanted())

    def test_not_wanted_after_a_turn_started_or_ended(self):
        self.answer = None
        self.stay("desk", 61)
        self.stay("workbench", 61)
        self.r.turn_started()
        self.assertFalse(self.r.still_wanted())
        self.r.turn_done()
        self.assertFalse(self.r.still_wanted())

    def test_not_wanted_in_focus_on_a_break_or_moved_on(self):
        for change in (lambda: setattr(self, "mode", "focus"), lambda: self.r.take_break(True),
                       lambda: self.r.tick("desk")):
            self.setUp()
            self.answer = None
            self.stay("desk", 61)
            self.stay("workbench", 61)
            change()
            self.assertFalse(self.r.still_wanted())

    def test_nothing_pending_is_not_wanted(self):
        self.assertFalse(self.r.still_wanted())

    def test_going_out_means_the_next_place_is_an_arrival(self):
        # back by voice: Places goes out -> corner with no on_arrive
        self.stay("desk", 61)
        self.stay("out", 600)
        self.stay("corner", 300)
        self.assertEqual(self.due, [])

    def test_the_nudge_comes_even_if_no_place_ever_settles(self):
        for _ in range(80):                         # desk 50 s, a 6 s flicker to the corner, for ~75 min
            self.stay("desk", 50)
            self.stay("corner", 6)
        self.assertEqual(len(self.breaks()), 1)


if __name__ == "__main__":
    unittest.main()


class OpenersInRemarksTests(RemarksBase):
    """Appy 4.4 PR 3: openers, event lines and the back-off, as new kinds of due line behind the
    same gates as remarks (docs/superpowers/specs/2026-12-12-proactivity-design.md)."""

    def setUp(self):
        self.hour = 15
        super().setUp()

    def make(self, timings=LIVELY):
        from presence.openers import OpenerClock
        self.clock = OpenerClock(clock=lambda: self.t, rng=random.Random(4),
                                 first=getattr(self, "first", (300.0, 300.0)), grow=(2.0, 2.0))

        def on_due(kind, place, minutes, *rest):
            self.due.append((kind, place, minutes, *rest))
            if self.answer is not None:
                self.r.result(self.answer)
        return Remarks(on_due, lambda: self.mode, timings, clock=lambda: self.t,
                       log=lambda line: None, openers=self.clock, hour=lambda: self.hour)

    def kinds(self, kind):
        return [d for d in self.due if d[0] == kind]

    def no_openers(self, late_jitter_s=0.0):
        """A clock whose openers never come due: for the event lines on their own."""
        from dataclasses import replace
        self.first = (1e9, 1e9)
        self.r = self.make(replace(LIVELY, late_jitter_s=late_jitter_s))

    # -- 4.4 PR 3 review -------------------------------------------------------------------

    def test_no_opener_right_after_a_remark(self):
        self.stay("desk", 280)
        self.stay("workbench", 21)                      # a remark at the bench, said
        self.assertEqual(self.due, [("remark", "workbench", 0)])
        self.stay("workbench", 230)
        self.assertEqual(self.kinds("opener"), [])      # was 30 s later
        self.stay("workbench", 20)
        self.assertEqual(len(self.kinds("opener")), 1)

    def test_no_opener_right_after_any_line_appy_says(self):
        self.stay("desk", 290)
        self.r.appy_spoke("presence")                   # the hello when he came back
        self.stay("desk", 230)
        self.assertEqual(self.kinds("opener"), [])
        self.stay("desk", 20)
        self.assertEqual(len(self.kinds("opener")), 1)

    def test_leaving_the_room_forgets_ignored_lines(self):
        self.stay("desk", 905)                          # two openers, unanswered
        self.assertEqual(len(self.kinds("opener")), 2)
        self.stay("out", 7200)                          # he walked out before they timed out
        self.stay("desk", 60)
        self.assertEqual(self.kinds("backoff"), [])     # no "no mood" right after the hello

    def test_statements_dont_lead_to_the_backoff(self):
        self.answer = None
        self.stay("desk", 301)
        self.r.result(True, "[happy] Remember when Fifi stayed on the table edge?")
        self.stay("desk", 601)
        self.r.result(True, "[neutral] The sun's been down for hours.")
        self.stay("desk", 400)
        self.assertEqual(self.kinds("backoff"), [])
        self.stay("desk", 1200)
        self.r.result(True, "[curious] How's the hot glue holding up?")
        self.assertEqual(self.kinds("backoff"), [])

    def test_late_line_isnt_on_the_hour(self):
        import random as _random
        self.no_openers(late_jitter_s=2700.0)
        self.r._rng = _random.Random(5)
        self.hour = 21
        self.stay("desk", 60)
        self.assertEqual(self.kinds("event"), [])       # not at 21:00:0x every night
        self.stay("desk", 2700)
        self.assertEqual(self.kinds("event"), [("event", "desk", 0, "late")])

    def test_music_he_stopped_himself_is_no_event(self):
        self.no_openers()
        self.r.music(True)
        self.stay("desk", 100)
        self.r.music(False, by_him=True)                # "stop the music"
        self.stay("desk", 2000)
        self.assertEqual(self.kinds("event"), [])

    def test_a_later_line_ends_an_old_offers_yes(self):
        self.r.offers.said(["lamp"], "Want the lamp on?")
        self.r.appy_spoke("alarm")                      # a reminder came in between
        self.assertEqual(self.r.replied("yes"), ([], ""))

    def test_opener_comes_after_the_quiet_gap(self):
        self.stay("desk", 290)
        self.assertEqual(self.due, [])
        self.stay("desk", 20)
        self.assertEqual(self.due, [("opener", "desk", 0)])
        self.stay("desk", 580)                          # the next gap is twice as long
        self.assertEqual(len(self.kinds("opener")), 1)
        self.stay("desk", 30)
        self.assertEqual(len(self.kinds("opener")), 2)

    def test_no_opener_without_the_clock(self):
        self.r = RemarksBase.make(self, LIVELY)
        self.stay("desk", 3000)
        self.assertEqual(self.due, [])

    def test_no_opener_in_focus_and_nothing_consumed(self):
        self.mode = "focus"
        self.stay("desk", 1000)
        self.assertEqual(self.due, [])
        self.assertTrue(self.clock.opener_due())        # still due: nothing was used up
        self.mode = "banter"
        self.stay("desk", 1)
        self.assertEqual(self.due, [("opener", "desk", 0)])

    def test_opener_waits_behind_a_pending_remark(self):
        self.answer = None                              # main.py hasn't reported back yet
        self.stay("desk", 280)
        self.stay("workbench", 21)                      # a remark at the bench comes due
        self.assertEqual(self.due, [("remark", "workbench", 0)])
        self.stay("workbench", 25)                      # the opener is due too, but waits
        self.assertEqual(self.due, [("remark", "workbench", 0)])
        self.r.result(True)
        self.stay("workbench", 1)                       # not right after it (PR 3 review)
        self.assertEqual(len(self.due), 1)
        self.stay("workbench", 240)
        self.assertEqual(self.due[-1], ("opener", "workbench", 0))
        self.assertEqual(len(self.due), 2)

    def test_opener_needs_him_settled(self):
        self.stay("desk", 290)
        for _ in range(5):                              # walking about, never settling
            self.stay("workbench", 10)
            self.stay("doorway", 5)
        self.assertEqual(self.kinds("opener"), [])

    def test_an_opener_is_wanted_anywhere(self):
        self.answer = None
        self.stay("desk", 301)
        self.assertEqual(self.due, [("opener", "desk", 0)])
        self.t += 1
        self.r.tick("workbench")
        self.assertTrue(self.r.still_wanted())

    def test_said_opener_doesnt_stand_in_for_the_places_remark(self):
        self.stay("desk", 301)
        self.stay("workbench", 21)
        self.assertEqual(self.kinds("remark"), [("remark", "workbench", 0)])

    def test_music_stopped_event_after_10_min(self):
        self.no_openers()
        self.r.music(True)
        self.stay("desk", 100)
        self.r.music(False)                             # stopped at 1100
        self.stay("desk", 150)
        self.r.music(False)                             # still off: the same stop
        self.stay("desk", 440)
        self.assertEqual(self.kinds("event"), [])
        self.stay("desk", 15)
        self.assertEqual(self.kinds("event"), [("event", "desk", 0, "music_stopped")])
        self.r.his_turn()
        self.stay("desk", 1000)
        self.assertEqual(len(self.kinds("event")), 1)  # once per stop
        self.r.music(True)
        self.r.music(False)
        self.stay("desk", 601)
        self.assertEqual(len(self.kinds("event")), 2)

    def test_no_music_event_without_music_first(self):
        self.no_openers()
        self.r.music(False)
        self.stay("desk", 2000)
        self.assertEqual(self.kinds("event"), [])

    def test_music_that_stopped_long_ago_isnt_mentioned(self):
        self.no_openers()
        self.r.music(True)
        self.stay("desk", 100)
        self.r.music(False)
        self.mode = "focus"
        self.stay("desk", 4 * 3600)
        self.mode = "banter"
        self.stay("desk", 1000)
        self.assertEqual(self.kinds("event"), [])

    def test_the_late_line_isnt_said_again_after_a_restart(self):
        self.no_openers()
        said, night = set(), ["2026-12-30"]
        self.hour = 22
        for _ in range(2):  # the second one is a fresh start, the same evening
            self.r = self.make(self.r._t)
            self.r.remember(lambda key: key not in said, said.add, night=lambda: night[0])
            self.stay("desk", 100)
        self.assertEqual(len(self.kinds("event")), 1)
        night[0] = "2026-12-31"
        self.r = self.make(self.r._t)
        self.r.remember(lambda key: key not in said, said.add, night=lambda: night[0])
        self.stay("desk", 100)
        self.assertEqual(len(self.kinds("event")), 2)

    def test_late_event_once_after_21_and_once_after_midnight(self):
        self.no_openers()
        self.hour = 20
        self.stay("desk", 100)
        self.assertEqual(self.kinds("event"), [])
        self.hour = 21
        self.stay("desk", 2)
        self.assertEqual(self.kinds("event"), [("event", "desk", 0, "late")])
        self.r.his_turn()
        self.stay("desk", 200)
        self.hour = 23
        self.stay("desk", 50)
        self.assertEqual(len(self.kinds("event")), 1)
        self.hour = 0
        self.r.his_turn()
        self.stay("desk", 50)
        self.assertEqual(len(self.kinds("event")), 2)
        self.hour = 2
        self.r.his_turn()
        self.stay("desk", 50)
        self.assertEqual(len(self.kinds("event")), 2)
        self.hour = 10                                  # a new day: the next night counts again
        self.stay("desk", 5)
        self.hour = 21
        self.r.his_turn()
        self.stay("desk", 50)
        self.assertEqual(len(self.kinds("event")), 3)

    def test_a_day_in_focus_still_resets_the_night(self):
        self.no_openers()
        self.hour = 21
        self.stay("desk", 30)
        self.assertEqual(len(self.kinds("event")), 1)
        self.mode = "focus"                             # the whole next day in focus
        self.hour = 12
        self.stay("desk", 30)
        self.hour = 21
        self.mode = "banter"
        self.r.his_turn()
        self.stay("desk", 30)
        self.assertEqual(len(self.kinds("event")), 2)

    def test_after_midnight_the_evening_one_isnt_said_late(self):
        self.no_openers()
        self.mode = "focus"
        self.hour = 22
        self.stay("desk", 100)                          # focus all evening
        self.hour = 0
        self.mode = "banter"
        self.stay("desk", 2)
        self.assertEqual(self.kinds("event"), [("event", "desk", 0, "late")])
        self.r.his_turn()
        self.stay("desk", 100)
        self.assertEqual(len(self.kinds("event")), 1)

    def test_backoff_after_two_ignored_then_quiet_for_an_hour(self):
        self.stay("desk", 301)                          # opener 1 at ~300
        self.stay("desk", 600)                          # opener 2 at ~900
        self.assertEqual(len(self.kinds("opener")), 2)
        self.assertEqual(self.kinds("backoff"), [])
        self.stay("desk", 181)                          # opener 2 ignored too
        self.assertEqual(self.kinds("backoff"), [("backoff", "desk", 0)])
        self.assertEqual(len(self.kinds("opener")), 2)
        self.hour = 21                                  # an event would be due: still quiet
        self.stay("desk", 3500)
        self.assertEqual(len(self.kinds("opener")), 2)
        self.assertEqual(self.kinds("event"), [])
        self.stay("desk", 3000)                         # after the hour, lines come again
        self.assertEqual(self.kinds("event"), [("event", "desk", 0, "late")])

    def test_speaking_first_lifts_the_backoff(self):
        self.stay("desk", 1082)
        self.assertEqual(len(self.kinds("backoff")), 1)
        self.stay("desk", 600)
        self.r.replied("hey appy, what's the weather")  # his turn: back to normal
        self.stay("desk", 301)
        self.assertEqual(len(self.kinds("opener")), 3)

    def test_existing_lines_ignore_the_backoff(self):
        self.stay("desk", 1082)
        self.assertEqual(len(self.kinds("backoff")), 1)
        self.stay("workbench", 21)                      # a remark is still said
        self.assertEqual(self.kinds("remark"), [("remark", "workbench", 0)])
        self.stay("workbench", 3600)                    # and the break nudge
        self.assertEqual(len(self.breaks()), 1)

    def test_lyrics_do_not_stop_openers(self):
        end = self.t + 3600
        while self.t < end:
            self.stay("desk", 10)
            self.r.heard_speech(True)                   # the ear hears the song
        self.assertGreaterEqual(len(self.kinds("opener")), 2)

    def test_voices_without_music_do(self):
        end = self.t + 3600
        while self.t < end:
            self.stay("desk", 10)
            self.r.heard_speech(False)                  # a call, a visitor
        self.assertEqual(self.kinds("opener"), [])

    def test_room_offers_count_once_said(self):
        self.answer = None
        self.stay("desk", 301)
        self.r.offering(["music"])
        self.r.result(True, "Quiet in here. Want some music?")
        self.t += 10
        self.assertEqual(self.r.replied("sure"), (["music"], "Quiet in here. Want some music?"))

    def test_an_opener_with_nothing_to_say_waits_the_grown_gap(self):
        self.answer = None
        self.stay("desk", 301)
        self.r.skip_opener()
        self.stay("desk", 590)
        self.assertEqual(len(self.kinds("opener")), 1)
        self.stay("desk", 20)
        self.assertEqual(len(self.kinds("opener")), 2)
        self.r.result(True)
        self.stay("desk", 2000)
        self.assertEqual(self.kinds("backoff"), [])     # the skipped one wasn't ignored

    def test_idle_devices_after_an_hour_away_from_the_bench(self):
        self.no_openers()
        self.r.devices(["usb"])                         # on from 1000
        self.stay("workbench", 1200)                    # at the bench till 2200: not idle
        self.stay("desk", 3590)
        self.assertEqual(self.kinds("event"), [])
        self.stay("desk", 15)                           # an hour since he left the bench
        self.assertEqual(self.kinds("event"), [("event", "desk", 0, "devices_idle")])
        self.assertEqual(self.r.idle_words(), "the USB ports")
        self.r.his_turn()
        self.stay("desk", 3700)
        self.assertEqual(len(self.kinds("event")), 1)  # once while they stay on
        self.r.devices([])
        self.r.devices(["dummy", "usb"])
        self.assertEqual(self.r.idle_words(), "Dummy and the USB ports")
        self.stay("desk", 3601)
        self.assertEqual(len(self.kinds("event")), 2)  # on again: a new stretch

    def test_unknown_devices_change_nothing(self):
        self.no_openers()
        self.r.devices(["usb"])
        self.r.devices(None)                            # the strip didn't answer
        self.stay("desk", 3700)
        self.assertEqual(self.kinds("event"), [("event", "desk", 0, "devices_idle")])


class YesToAnOfferTests(unittest.TestCase):
    """QA 2026-12-09 (report 4): a remark offered several things ("power up Dummy and the USB ports,
    or the soldering iron?") and his "sure" got "Which one?" (1/10 called a tool). Tudor: several
    offers stay, and a bare yes means all of them."""

    def setUp(self):
        from presence.remarks import REPLY_S
        self.reply_s = REPLY_S
        self.t = 0.0
        self.o = Offers(Timings(), clock=lambda: self.t, rng=random.Random(0))

    def test_bare_yes_words(self):
        from presence.remarks import is_accept
        for yes in ("sure", "Sure, turn it on.", "yes please", "yeah go ahead", "ok do it",
                    "Yep, thanks Appy", "hey appy, sounds good", "why not", "sure thing", "please do"):
            self.assertTrue(is_accept(yes), yes)
        for not_yes in ("no thanks", "sure, just the lights", "yes, the music", "what?", "",
                        "sure, but later", "ok so the encoder discs", "nah"):
            self.assertFalse(is_accept(not_yes), not_yes)

    def test_a_yes_right_after_a_remark_gives_what_it_offered(self):
        self.o.said(["power", "soldering_iron"], "Want Dummy and the USB ports up, and the iron on?")
        self.t += 20
        self.assertEqual(self.o.replied("sure"),
                         (["power", "soldering_iron"], "Want Dummy and the USB ports up, and the iron on?"))

    def test_only_the_first_thing_he_says_answers_it(self):
        self.o.said(["music"], "Some music?")
        self.t += 20
        self.assertEqual(self.o.replied("what's the time"), ([], ""))
        self.assertEqual(self.o.replied("sure"), ([], ""))

    def test_too_late_or_nothing_offered_gives_nothing(self):
        self.o.said(["music"], "Some music?")
        self.t += self.reply_s + 1
        self.assertEqual(self.o.replied("sure"), ([], ""))
        self.o.said([], "Evening.")
        self.t += 5
        self.assertEqual(self.o.replied("sure"), ([], ""))

    def test_a_no_still_declines(self):
        self.o.said(["music"], "Some music?")
        self.assertEqual(self.o.replied("no thanks"), ([], ""))
        self.assertFalse(self.o.ok())


class ScreenInRemarksTests(RemarksBase):
    """Appy 4.5 PR 5: screen events are 4.4 event lines, only while he's settled at the desk."""

    def make(self, timings=LIVELY):
        from datetime import date

        from presence.openers import OpenerClock
        from presence.screen import ScreenWatch
        from tests.fakes import FakeActivity
        self.clock = OpenerClock(clock=lambda: self.t, rng=random.Random(4),
                                 first=(1e9, 1e9))  # no openers: the events on their own
        self.activity = FakeActivity(lambda: self.t)

        def on_due(kind, place, minutes, *rest):
            self.due.append((kind, place, minutes, *rest))
            if self.answer is not None:
                self.r.result(self.answer)
        r = Remarks(on_due, lambda: self.mode, timings, clock=lambda: self.t,
                    log=self.logged.append, openers=self.clock, hour=lambda: 15)
        r.screen = ScreenWatch(self.activity, today=lambda: date(2026, 12, 12))
        return r

    def setUp(self):
        self.logged = []
        super().setUp()

    def screen(self):
        return [d for d in self.due if d[0] == "event" and d[3] == "screen"]

    def test_screen_event_comes_due_at_the_desk_as_an_event(self):
        self.activity.show("the terminal", "appy")
        self.stay("desk", 89 * 60)
        self.assertEqual(self.screen(), [])
        self.stay("desk", 120)
        self.assertEqual(self.screen(), [("event", "desk", 0, "screen")])
        self.stay("desk", 3600)
        self.assertEqual(len(self.screen()), 1)        # said: told, once per stretch

    def test_screen_events_only_settled_at_the_desk(self):
        self.activity.show("the terminal", "appy")
        self.stay("workbench", 2 * 3600)                # the laptop says appy; he's not there
        self.assertEqual(self.screen(), [])
        self.activity.show("KiCad", opened=True)
        self.stay("desk", 10)                           # not settled yet
        self.assertEqual(self.screen(), [])
        self.stay("desk", 60)
        self.assertEqual(len(self.screen()), 1)

    def test_time_at_the_workbench_isnt_a_stretch(self):
        # review (4.5 PR 5): 30 min at the desk, an hour at the workbench with appy still on
        # the laptop, back: the stretch starts over (it was "1 h 30 min straight")
        self.activity.show("the terminal", "appy")
        self.stay("desk", 30 * 60)
        self.stay("workbench", 3600)
        self.stay("desk", 85 * 60)
        self.assertEqual(self.screen(), [])
        self.stay("desk", 6 * 60)
        self.assertEqual(len(self.screen()), 1)

    def test_a_screen_line_isnt_wanted_away_from_the_desk(self):
        self.answer = None                              # queued, not run yet
        self.activity.show("KiCad", opened=True)
        self.stay("desk", 40)                           # due at 31; not yet given up on
        self.assertEqual(len(self.screen()), 1)
        self.assertEqual(self.r.screen_event().kind, "opened")
        self.assertTrue(self.r.still_wanted())
        self.r.tick("workbench")
        self.assertFalse(self.r.still_wanted())
        self.r.result(False)
        self.assertIsNone(self.r.screen_event())

    def test_dropped_is_still_due_and_said_is_told(self):
        self.answer = False
        self.activity.show("KiCad", opened=True)
        self.stay("desk", 60)
        self.assertGreater(len(self.screen()), 1)       # dropped: due again
        self.answer = True
        self.due.clear()
        self.stay("desk", 60)
        self.assertEqual(len(self.screen()), 1)
        self.stay("desk", 300)
        self.assertEqual(len(self.screen()), 1)         # told: not again

    def test_no_screen_event_in_focus_or_backed_off(self):
        self.activity.show("KiCad", opened=True)
        self.mode = "focus"
        self.stay("desk", 120)
        self.assertEqual(self.screen(), [])
        self.mode = "banter"
        self.clock.said("backoff")
        self.stay("desk", 120)
        self.assertEqual(self.screen(), [])
        self.stay("desk", 3500)                         # the hour's over
        self.assertEqual(self.screen(), [])
        self.activity.opened.append((self.t, "KiCad"))  # opened again: still fresh today
        self.stay("desk", 60)
        self.assertEqual(len(self.screen()), 1)

    def test_a_broken_activity_says_nothing(self):
        self.activity.show("the terminal", "appy")
        self.activity.broken = True
        self.stay("desk", 2 * 3600)
        self.assertEqual(self.screen(), [])
        self.assertEqual(len([l for l in self.logged if "screen" in l]), 1)  # logged once

    def test_without_a_screen_watch_nothing(self):
        self.r.screen = None
        self.activity.show("KiCad", opened=True)
        self.stay("desk", 120)
        self.assertEqual(self.screen(), [])
