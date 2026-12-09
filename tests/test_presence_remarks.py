import random
import unittest

from presence.remarks import LIVELY, Offers, Remarks, Timings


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
                    log=lambda line: None, on_result=got.append)
        r.result(True)
        r.result(False)
        self.assertEqual(got, [True, False])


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
