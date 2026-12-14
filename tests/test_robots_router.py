import unittest

from robots.router import (ECHO_S, FOLLOW_UP_S, Router, names_appy, names_robot, stop_named,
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

    def test_bare_stop_stops_and_still_goes_on(self):
        route = self.r.route("stop", "voice")
        self.assertEqual((route.action, route.stop), ("turn", ["all"]))
        self.mode = "focus"
        self.clock.t += 10
        route = self.r.route("stop", "voice")
        self.assertEqual((route.action, route.stop), ("turn", ["all"]))  # focus too: may be the music

    def test_banter_everything_is_a_turn(self):
        for text in ["Dummy, up a bit", "what's the weather", "fifi come here", "hmm"]:
            self.assertEqual(self.r.route(text, "voice").action, "turn", text)
            self.clock.t += 10

    def test_focus_a_line_naming_nobody_is_appys(self):
        # QA 12 Dec (mock main): in focus "copy that", "put it away", "show my usage", "pair the
        # tablet", "what did I just write?" were all dropped; without the robots they're Appy's
        self.mode = "focus"
        for text in ["what's the weather", "copy that", "put it away", "show my usage",
                     "pair the tablet", "what did I just write?", "pause the music"]:
            self.assertEqual(self.r.route(text, "voice").action, "turn", text)
            self.clock.t += 10
        self.assertEqual(self.r.route("Appy, what's the weather", "voice").action, "turn")

    def test_focus_a_follow_up_to_a_robot_stays_his(self):
        self.mode = "focus"
        self.assertEqual(self.r.route("Dummy, up a bit", "voice").action, "robot")
        self.clock.t += FOLLOW_UP_S - 1
        self.assertEqual(self.r.route("a bit more", "voice").action, "drop")
        self.clock.t += 2
        self.assertEqual(self.r.route("a bit more", "voice").action, "turn")  # a while later: Appy's
        # Appy answered since: the next line naming nobody is his
        self.r.route("fifi, come here", "voice")
        self.clock.t += 1
        self.r.turn_started()
        self.r.turn_done()
        self.clock.t += 1
        self.assertEqual(self.r.route("thanks", "voice").action, "turn")

    def test_focus_typed_always_appy(self):
        self.mode = "focus"
        self.assertEqual(self.r.route("what's the weather", "text").action, "turn")
        self.assertEqual(self.r.route("Dummy, up", "text").action, "turn")

    def test_focus_follow_up_window(self):
        self.mode = "focus"
        self.r.turn_started()
        self.r.turn_done()
        self.clock.t += FOLLOW_UP_S - 1
        self.assertEqual(self.r.route("yes please", "voice").action, "turn")
        self.clock.t += 2
        self.assertEqual(self.r.route("and the other one", "voice").action, "turn")  # still his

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
