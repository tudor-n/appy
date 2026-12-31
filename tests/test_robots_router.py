import unittest

from robots.router import (ECHO_S, Router, names_appy, names_robot, stop_named,
                           stop_target)


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class StopWordTests(unittest.TestCase):
    def test_stops(self):
        for text, who in [("stop", "all"), ("Stop!", "all"), ("Dummy, stop!", "dummy"),
                          ("stop dummy", "dummy"), ("Dummy stop stop", "dummy"),
                          ("everyone stop", "all"), ("freeze", "all"), ("hey Dummy, freeze.", "dummy"),
                          ("fifi stop", "fifi"), ("ok stop it now", "all"), ("Dumby, halt", "dummy"),
                          ("stop moving", "all"), ("Appy, stop", "all"),
                          # the review's misses: a "no", a name between stops, a stop told
                          ("Dummy, no, stop!", "dummy"), ("Stop, Dummy, stop!", "dummy"),
                          ("stop please dummy", "dummy"), ("no no stop", "all"), ("whoa stop", "all"),
                          ("wait stop", "all"), ("tell Dummy to stop", "dummy"),
                          ("make dummy stop", "dummy"), ("hold it", "all"), ("stop all of you", "all"),
                          # QA 13 Dec (e2e): a cheer or a scold with the stop kept it from being one,
                          # and the arm danced on
                          ("dummy stop, bad boy", "dummy"), ("stop dummy, good boy", "dummy"),
                          ("no dummy stop bad boy", "dummy"), ("dummy stop thanks", "dummy"),
                          ("Dummy, stop! Thank you.", "dummy"), ("naughty dummy, stop", "dummy"),
                          ("shame on you dummy, stop", "dummy"),
                          # verify 13 Dec: #75's other cheers and its insults too ("dummy stop, you
                          # idiot" waited 5.2 s for his dance to end)
                          ("dummy stop, good job", "dummy"), ("dummy stop, well done", "dummy"),
                          ("dummy stop, you idiot", "dummy"), ("dummy stop you stupid robot", "dummy"),
                          ("stop dummy, nice work", "dummy"), ("dummy stop, you're useless", "dummy"),
                          ("stop, great job dummy", "dummy")]:
            self.assertEqual(stop_target(text), who, text)

    def test_dummy_misheard_as_do_me(self):
        # live, 23 Dec: "Dummy, move up" heard as "Do me move up."
        for text in ("Do me stop", "do me, stop!", "Do me. Freeze.", "hey do me halt", "do me stop, bad boy"):
            self.assertEqual(stop_target(text), "dummy", text)
            self.assertTrue(stop_named(text), text)
        for text in ("Do me stop! Do me stop!", "Do me stop, do me stop", "Hey do me stop, do me stop",
                     "Do me, no, stop", "Do me please stop"):
            self.assertEqual(stop_target(text), "dummy", text)
            self.assertTrue(stop_named(text), text)
        self.assertEqual(stop_target("do me stop, fifi stop"), "all")
        self.assertEqual(stop_target("everyone, do me stop"), None)
        for text in ("do me a favour and stop", "can you do me a stop", "do me right, stop",
                     "do me stop, do me a favour", "stop, do me a favour"):
            self.assertIsNone(stop_target(text), text)

    def test_a_stop_naming_two_robots_is_for_all(self):
        for text, who in [("tell Dummy to stop? Fifi, stop!", "all"), ("Dummy and fifi, stop", "all"),
                          ("Dummy, stop! Dummy, stop!", "dummy"), ("fifi stop, stop fifi", "fifi")]:
            self.assertEqual(stop_target(text), who, text)

    def test_everyone_wins_over_a_name(self):
        for text in ("Dummy, stop everyone!", "everybody stop, Dummy", "fifi, all of you, freeze"):
            self.assertEqual(stop_target(text), "all", text)

    def test_not_stops(self):
        for text in ["stop the music", "don't stop", "Dummy, pick up the pliers", "bus stop",
                     "can you stop playing this song", "stop reminding me", "unstoppable",
                     "no no no", "wait", "hold on", "I'll stay here", "that's all, stop the timer",
                     "Dummy, stop the music for me", "stop stop stop stop stop stop stop stop stop stop stop",
                     "good boy", "thanks dummy", "stop being a bad boy, dummy", "did dummy stop?",
                     "are you stopping"]:
            self.assertIsNone(stop_target(text), text)

    def test_named(self):
        self.assertTrue(stop_named("Dummy, stop"))
        self.assertTrue(stop_named("everyone stop"))
        self.assertFalse(stop_named("stop"))

    def test_names(self):
        self.assertTrue(names_appy("Appy, what's the time?"))
        self.assertTrue(names_appy("hey happy, what's the weather"))
        self.assertFalse(names_appy("I'm so happy today"))
        self.assertEqual(names_robot("Dummy, up a bit"), "dummy")
        self.assertEqual(names_robot("tell fifi to come here"), "fifi")
        self.assertEqual(names_robot("Dumby left"), "dummy")
        self.assertIsNone(names_robot("what a dumb idea"))
        # QA 13 Dec: "dummy" the common word isn't him (no hint, no turn about him)
        for text in ["my regression needs a dummy variable", "I need some dummy data", "it's a crash test dummy",
                     "use a dummy object here", "a dummy run first", "the ventriloquist's dummy"]:
            self.assertIsNone(names_robot(text), text)
        self.assertEqual(names_robot("is dummy a dummy?"), "dummy")
        self.assertEqual(names_robot("can you test dummy's gripper"), "dummy")
        self.assertEqual(names_robot("Dummy, put the dummy data card down"), "dummy")


class RouterTests(unittest.TestCase):
    def setUp(self):
        self.mode = "banter"
        self.clock = Clock()
        self.r = Router(lambda: self.mode, self.clock)

    def test_stop_with_name_routes_to_stop(self):
        for mode in ("banter", "focus"):
            self.mode = mode
            route = self.r.route("Dummy, stop!", "voice")
            self.assertEqual((route.action, route.stop), ("drop", ["dummy"]), mode)
            self.clock.t += 10

    def test_do_me_reaches_dummy(self):
        for mode in ("banter", "focus"):
            self.mode = mode
            route = self.r.route("Do me stop.", "voice")
            self.assertEqual((route.action, route.stop), ("drop", ["dummy"]), mode)
            self.clock.t += 10
        route = self.r.route("Do me move up.", "voice")
        self.assertEqual((route.action, route.robot, route.line), ("robot", "dummy", "Dummy, move up."))
        self.clock.t += 10
        self.assertEqual(self.r.route("Happy going to banter mode.", "voice").action, "turn")
        self.clock.t += 10
        self.mode = "banter"
        self.assertEqual(self.r.route("Do me move up.", "voice").action, "turn")

    def test_bare_stop_stops_and_still_goes_on(self):
        route = self.r.route("stop", "voice")
        self.assertEqual((route.action, route.stop), ("turn", ["all"]))
        self.mode = "focus"
        self.clock.t += 10
        route = self.r.route("stop", "voice")
        self.assertEqual((route.action, route.stop), ("drop", ["all"]))  # focus: not a line for Appy
        self.r.turn_done()
        route = self.r.route("stop", "voice")  # right after his reply it may be (the music)
        self.assertEqual((route.action, route.stop), ("turn", ["all"]))

    def test_banter_everything_is_a_turn(self):
        for text in ["Dummy, up a bit", "what's the weather", "fifi come here", "hmm"]:
            self.assertEqual(self.r.route(text, "voice").action, "turn", text)
            self.clock.t += 10

    def test_focus_nobody_named_is_ignored(self):
        self.mode = "focus"
        for text in ["what's the weather", "copy that", "pause the music", "quit"]:
            for source in ("voice", "dummy_ear"):
                route = self.r.route(text, source)
                self.assertEqual((route.action, route.note), ("drop", "focus: nobody named"), text)
                self.clock.t += 10
        self.assertEqual(self.r.route("Appy, what's the weather", "voice").action, "turn")

    def test_focus_follow_up_goes_to_the_last_one(self):
        self.mode = "focus"
        self.r.turn_started()
        self.r.turn_done()  # Appy, at t=100
        self.assertEqual(self.r.route("yes please", "voice", began=107.9).action, "turn")
        self.assertEqual(self.r.route("yes please", "voice", began=108.1).action, "drop")
        self.clock.t = 110
        self.assertEqual(self.r.route("Dummy, up", "voice").line, "Dummy, up")
        r = self.r.route("a bit more", "voice", began=112)
        self.assertEqual((r.action, r.robot, r.follow_up, r.line), ("robot", "dummy", True, "a bit more"))
        # Appy answered since: the next one is his
        self.clock.t = 113
        self.r.turn_done()
        self.assertEqual(self.r.route("thanks", "voice", began=114).action, "turn")

    def test_focus_counts_from_when_he_began(self):
        # a long sentence, transcribed late
        self.mode = "focus"
        self.r.turn_done()
        self.clock.t += 15
        self.assertEqual(self.r.route("and what about tomorrow", "voice", began=105).action, "turn")

    def test_focus_an_exchange_after_he_began_doesnt_count(self):
        self.mode = "focus"
        self.r.route("Dummy, up", "voice", at=100)
        self.clock.t = 110
        self.r.turn_done()  # Appy, long after this line began: it followed Dummy's
        self.assertEqual(self.r.route("a bit more", "voice", at=111, began=103).robot, "dummy")
        self.assertEqual(self.r.route("yes", "voice", at=111, began=109.5).action, "turn")  # just as he ended

    def test_focus_talking_over_appy_is_for_appy(self):
        self.mode = "focus"
        self.r.turn_started()  # at 100
        self.clock.t = 120
        self.r.turn_done()
        self.assertEqual(self.r.route("what about tomorrow", "voice", at=117, began=115).action, "turn")
        self.assertEqual(self.r.route("and on friday", "dummy_ear", at=125, began=115).action, "drop")
        self.assertEqual(self.r.route("what is this", "voice", began=99.5).action, "drop")  # before it
        # a second line said over him is still his, after the turn the first one got
        self.clock.t = 125
        self.r.turn_started()
        self.clock.t = 140
        self.r.turn_done()
        self.assertEqual(self.r.route("and the day after", "voice", at=119, began=118).action, "turn")

    def test_focus_naming_dummy_over_appy_is_the_later_exchange(self):
        self.mode = "focus"
        self.r.turn_started()
        self.clock.t = 120
        self.r.turn_done()
        self.r.route("Dummy, up", "voice", at=110, began=109)
        self.assertEqual(self.r.route("a bit more", "voice", at=113, began=112).robot, "dummy")
        self.assertEqual(self.r.route("what else", "voice", at=123, began=119).action, "turn")

    def test_focus_a_line_counts_from_when_it_was_heard(self):
        self.mode = "focus"
        self.clock.t = 120  # it waited behind a turn
        self.r.route("Dummy, up", "voice", at=100, began=99)
        self.assertEqual(self.r.route("a bit more", "voice", at=113, began=112).action, "drop")

    def test_focus_just_a_name(self):
        self.mode = "focus"
        self.assertEqual(self.r.route("Appy.", "voice").action, "listen")
        self.assertEqual(self.r.route("what's the weather", "voice", began=103).action, "turn")
        self.r.route("Dummy?", "voice", at=110, began=110)
        r = self.r.route("wave", "voice", at=112, began=112)
        self.assertEqual((r.action, r.robot, r.line, r.follow_up), ("robot", "dummy", "Dummy, wave", False))
        # only the line right after gets his name: the next is a follow-up like any other
        r = self.r.route("a bit more", "voice", at=114, began=114)
        self.assertEqual((r.line, r.follow_up), ("a bit more", True))

    def test_focus_a_stop_uses_up_just_a_name(self):
        self.mode = "focus"
        self.r.route("Dummy?", "voice")
        r = self.r.route("stop", "voice")
        self.assertEqual((r.action, r.stop), ("drop", ["all"]))  # went out already: not sent on too
        self.assertTrue(self.r.route("wave", "voice").follow_up)

    def test_just_a_name_in_banter_is_a_turn(self):
        self.assertEqual(self.r.route("Appy.", "voice").action, "turn")
        self.assertEqual(self.r.route("Dummy?", "voice").action, "turn")

    def test_focus_a_refused_follow_up_doesnt_keep_the_window_open(self):
        self.mode = "focus"
        self.r.route("Dummy, up", "voice")
        self.clock.t = 105
        self.assertEqual(self.r.route("nice day", "voice").action, "robot")  # he refuses it
        self.clock.t = 109
        self.assertEqual(self.r.route("again", "voice").action, "drop")

    def test_focus_an_accepted_follow_up_keeps_it_open(self):
        self.mode = "focus"
        self.r.route("Dummy, up", "voice")
        self.clock.t = 105
        self.r.route("a bit more", "voice")
        self.r.exchanged("dummy")
        self.clock.t = 109
        self.assertEqual(self.r.route("again", "voice").robot, "dummy")

    def test_focus_follow_ups_from_dummys_ear(self):
        self.mode = "focus"
        self.r.route("Dummy, up", "dummy_ear")  # he acted on it; what follows is his too
        self.clock.t += 2
        r = self.r.route("a bit more", "dummy_ear")
        self.assertEqual((r.action, r.follow_up), ("robot", True))
        self.assertEqual(self.r.route("fifi, come here", "dummy_ear").line, "fifi, come here")
        self.clock.t += 10
        self.assertEqual(self.r.route("Appy?", "dummy_ear").action, "listen")

    def test_appy_focus_then_a_line_without_a_name(self):
        self.r.route("Appy, focus", "voice")
        self.mode = "focus"  # his turn switched it
        self.r.turn_done()
        self.clock.t += 3
        self.assertEqual(self.r.route("what's the weather", "voice").action, "turn")

    def test_focus_typed_always_appy(self):
        self.mode = "focus"
        self.assertEqual(self.r.route("what's the weather", "text").action, "turn")
        self.assertEqual(self.r.route("Dummy, up", "text").action, "turn")

    def test_focus_dummy_goes_to_dummy(self):
        self.mode = "focus"
        route = self.r.route("Dummy, up a bit", "voice")
        self.assertEqual((route.action, route.robot), ("robot", "dummy"))
        self.clock.t += 10
        route = self.r.route("fifi, come here", "voice")
        self.assertEqual((route.action, route.robot), ("robot", "fifi"))
        self.clock.t += 10
        self.assertEqual(self.r.route("Appy, tell Dummy to wave", "voice").action, "turn")
        self.clock.t += 10
        self.assertEqual(self.r.route("Dummy, tell Appy he's slow", "voice").robot, "dummy")

    def test_focus_a_name_beats_the_follow_up(self):
        self.mode = "focus"
        self.r.turn_done()
        self.assertEqual(self.r.route("Dummy, up", "voice").action, "robot")

    def test_focus_dummys_ear_never_bounces_back_to_him(self):
        self.mode = "focus"
        # Dummy's ear acts on his name itself and only forwards the rest
        self.assertEqual(self.r.route("Dummy, up", "dummy_ear").action, "drop")
        self.clock.t += 10
        self.assertEqual(self.r.route("Appy, what time is it", "dummy_ear").action, "turn")

    def test_dedupe_other_ear(self):
        self.assertEqual(self.r.route("Dummy, pick up the pliers.", "voice").action, "turn")
        self.clock.t += 1.5
        self.assertEqual(self.r.route("Dummy pick up the pliers", "dummy_ear").action, "drop")
        self.clock.t += 1
        # said again, by both ears again
        self.assertEqual(self.r.route("Dummy, pick up the pliers.", "dummy_ear").action, "turn")
        self.assertEqual(self.r.route("Dummy, pick up the pliers", "voice").action, "drop")
        self.clock.t += 10
        self.assertEqual(self.r.route("Dummy, pick up the pliers", "voice").action, "turn")

    def test_dedupe_by_when_heard_not_when_routed(self):
        # Dummy's ear first; Appy's transcript of the same words waited behind a 12 s turn
        heard = self.clock.t
        self.assertEqual(self.r.route("go up 3 cm", "dummy_ear", heard).action, "turn")
        self.clock.t += 12
        self.assertEqual(self.r.route("go up three cm", "voice", heard + 0.8).action, "drop")
        # a new saying of it, after that turn, is new
        self.assertEqual(self.r.route("go up 3 cm", "voice", self.clock.t).action, "turn")

    def test_same_ear_twice_is_said_twice(self):
        self.assertEqual(self.r.route("up", "voice").action, "turn")
        self.assertEqual(self.r.route("up", "voice").action, "turn")

    def test_a_look_ahead_changes_nothing(self):
        # a line said over Appy is judged at once, and routed for real once his turn is over
        self.r.mode = lambda: "focus"
        self.r.route("Dummy", "voice")  # just his name: the next line gets it
        for _ in range(3):
            peeked = self.r.peek("up a bit", "voice")
            self.assertEqual((peeked.action, peeked.line), ("robot", "Dummy, up a bit"))
        self.assertEqual(self.r.peek("Appy, what's the time?", "voice").action, "turn")
        self.clock.t += 1
        self.r.turn_started()
        self.assertEqual(self.r.peek("up a bit", "voice", began=self.clock.t).action, "turn")  # said over him
        self.assertEqual(self.r.route("up a bit", "voice", began=self.clock.t - 1).line, "Dummy, up a bit")
        self.assertEqual(self.r.route("up a bit", "dummy_ear", at=self.clock.t - 1).action, "drop")  # seen once

    def test_a_queued_line_from_before_appy_spoke_isnt_echo(self):
        heard_at = self.clock.t
        self.clock.t += 1
        self.r.turn_started()
        self.clock.t += 5
        self.r.turn_done()
        self.assertEqual(self.r.route("Dummy, wave", "dummy_ear", at=heard_at).action, "turn")
        self.assertEqual(self.r.route("get on it", "dummy_ear", at=heard_at + 2).action, "drop")

    def test_dummy_ear_echo_dropped(self):
        self.r.turn_started()
        self.assertEqual(self.r.route("On it sir. Dummy, boss wants the pliers", "dummy_ear").action, "drop")
        self.r.turn_done()
        self.clock.t += ECHO_S - 0.5
        self.assertEqual(self.r.route("get on it", "dummy_ear").action, "drop")
        self.clock.t += 1
        self.assertEqual(self.r.route("Dummy, wave", "dummy_ear").action, "turn")


if __name__ == "__main__":
    unittest.main()
