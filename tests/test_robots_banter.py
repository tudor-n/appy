import unittest

from robots.banter import (NO_TEASE_AFTER_REPORT_S, OWN_GAP_S, OWN_OFFER_CHANCE, PRAISE_GAP_S,
                           TEASE_GAP_S, Banter, gesture_order)


class Clock:
    def __init__(self):
        self.t = 10000.0

    def __call__(self):
        return self.t


class GestureOrderTests(unittest.TestCase):
    def test_orders_become_his_own_phrase(self):
        self.assertEqual(gesture_order("On it. Dummy, give us a wave, good boy."), "Dummy, wave")
        self.assertEqual(gesture_order("Dummy, take a bow."), "Dummy, take a bow")
        self.assertEqual(gesture_order("Dummy, do a little dance for the boss!"), "Dummy, dance")

    def test_never_a_pick_a_carry_or_a_move(self):
        for line in ["Dummy, fetch the pliers, good boy.", "Dummy, pick up the screwdriver.",
                     "Dummy, up 3 cm.", "Dummy, bring it here.", "Dummy, nod.", "Dummy, go left."]:
            self.assertIsNone(gesture_order(line), line)


class Rolls:
    """random() from a list (then 0.0); choice() the first allowed."""

    def __init__(self, rolls=()):
        self.rolls = list(rolls)

    def random(self):
        return self.rolls.pop(0) if self.rolls else 0.0

    def choice(self, seq):
        return seq[0]


TRICKS = ("Dummy, wave", "Dummy, take a bow", "Dummy, dance")


class OwnOrderHintTests(unittest.TestCase):
    """Appy's own orders only go when its reply holds one, and nothing asked for one, so it never
    bossed him (19 Dec: none in Dummy's whole log). The hint offers one when its gap is open: one
    trick at a time, never the last one offered, and only on some turns (live 19 Dec, offered all
    three on every turn: "Dummy, since you're such a good boy, take a bow!" on reply after reply)."""

    def setUp(self):
        self.c = Clock()
        self.b = Banter(self.c, rng=Rolls())

    def offered(self, h):
        return [t for t in TRICKS if t in h]

    def test_the_hint_offers_one_trick_when_the_gap_is_open(self):
        h = self.b.hint()
        self.assertEqual(len(self.offered(h)), 1, h)
        self.assertIn("not with the dummy tool", h)  # the tool goes as Tudor's request: never refused

    def test_never_the_same_trick_twice_running(self):
        first = self.offered(self.b.hint())
        second = self.offered(self.b.hint())
        self.assertNotEqual(first, second)

    def test_only_on_some_turns(self):
        self.assertGreater(OWN_OFFER_CHANCE, 0.0)
        self.assertLess(OWN_OFFER_CHANCE, 0.5)
        b = Banter(self.c, rng=Rolls([OWN_OFFER_CHANCE + 0.01]))  # the roll misses
        self.assertEqual(self.offered(b.hint()), [])

    def test_the_offered_phrases_are_orders_tag_finds(self):
        for line in ["Dummy, wave.", "Dummy, take a bow.", "Dummy, dance."]:
            self.assertEqual(Banter(self.c).tag(line)[0], "appy_own", line)

    def test_no_offer_inside_the_gap(self):
        self.assertEqual(self.b.tag("Dummy, give us a wave, good boy."), ("appy_own", "Dummy, wave"))
        self.assertEqual(self.offered(self.b.hint()), [])
        self.c.t += OWN_GAP_S + 1
        self.assertEqual(len(self.offered(self.b.hint())), 1)

    def test_the_offer_and_the_dig_are_separate(self):
        self.b.tag("Dummy, you overeager puppy.")  # a dig: the tease window shuts, the order's stays open
        h = self.b.hint()
        self.assertIn("Don't tease", h)
        self.assertEqual(len(self.offered(h)), 1)


class TagTests(unittest.TestCase):
    def setUp(self):
        self.c = Clock()
        self.b = Banter(self.c)

    def test_every_dig_goes_to_him_the_window_only_shapes_the_hint(self):
        # live 13 Dec (Tudor): Dummy should react to what Appy says about him, digs most of all. The
        # window used to drop every dig in it; now it only says whether Appy is invited to tease
        line = "Done, sir. The golden retriever got there eventually."
        self.assertIsNone(self.b.tag(line))  # no Dummy named, and not a turn about him
        self.assertEqual(self.b.tag(line, about_turn=True), ("appy_tease", line))  # "he", in a turn about him
        line = "Done, sir. Dummy got there eventually, the golden retriever."
        self.c.t += 1
        self.assertEqual(self.b.tag(line), ("appy_tease", line))
        self.assertIn("Don't tease", self.b.hint())
        self.c.t += TEASE_GAP_S + 1
        self.assertIn("A light dig", self.b.hint())

    def test_no_tease_soon_after_a_report(self):
        self.b.report_came()
        self.c.t += NO_TEASE_AFTER_REPORT_S - 1
        self.assertIsNone(self.b.tag("Dummy, you overeager puppy."))  # no bickering loop
        self.assertIn("Don't tease", self.b.hint())
        self.c.t += 2
        self.assertEqual(self.b.tag("Dummy, you overeager puppy.")[0], "appy_tease")
        self.assertIn("Don't tease", self.b.hint())  # just teased: the window is shut
        self.c.t += TEASE_GAP_S
        self.assertIn("A light dig", self.b.hint())

    def test_an_order_of_his_own_is_a_gesture_never_on_top_of_tudors(self):
        line = "Dummy, give us a wave, good boy."
        self.assertIsNone(self.b.tag(line, tudor_asked=True))  # Tudor's own request's turn: nothing of Appy's
        b = Banter(self.c)
        self.assertEqual(b.tag(line), ("appy_own", "Dummy, wave"))
        self.c.t += OWN_GAP_S - 1
        self.assertEqual(b.tag("Dummy, take a bow.", ), None)
        self.c.t += 2
        self.assertEqual(b.tag("Dummy, take a bow."), ("appy_own", "Dummy, take a bow"))

    def test_praise_always_goes(self):
        line = "Not bad, Dummy. I'll give him that."
        self.assertEqual(self.b.tag(line), ("appy_praise", line))
        self.c.t += 1
        self.assertEqual(self.b.tag(line), ("appy_praise", line))

    def test_plain_talk_about_him_is_appy_about(self):
        line = "Dummy is at the start pose, sir."
        self.assertEqual(self.b.tag(line), ("appy_about", line))
        self.assertEqual(self.b.tag("He's at the start pose, sir.", about_turn=True)[0], "appy_about")
        for line in ["It's sunny out, sir.", ""]:
            self.assertIsNone(self.b.tag(line), line)

    def test_an_order_is_never_plain_talk(self):
        self.assertEqual(self.b.tag("Dummy, take a bow.")[0], "appy_own")
        self.assertIsNone(self.b.tag("Dummy, take a bow."))  # too soon: not sent at all
        self.assertIsNone(self.b.tag("On it, sir. Dummy, wave.", tudor_asked=True))  # his own request said back

    def test_a_turn_about_him_needs_him_in_the_reply(self):
        # QA 13 Dec: on a turn naming Dummy every reply went as appy_about ("Sunny, 12 degrees, sir.",
        # "Yes.", which an older Dummy hears as "yes" to a pending pick)
        for line in ["Sunny, 12 degrees, sir.", "Yes.", "Yep.", "Done, sir.", "Done, sir: tomorrow at 9."]:
            self.assertIsNone(self.b.tag(line, about_turn=True), line)
        for line in ["Yes, he's been waiting a while.", "I haven't seen him move, sir.", "His gripper is shut."]:
            self.assertEqual(self.b.tag(line, about_turn=True), ("appy_about", line), line)
        # a dig on a turn about him is about him, "he" or not
        self.assertEqual(self.b.tag("An overeager puppy, sir.", about_turn=True)[0], "appy_tease")

    def test_dummy_the_common_word_isnt_him(self):
        # QA 13 Dec (e2e): "Add a dummy variable ..." went to Dummy, and his head tilt came back as a turn
        for line in ["Add a dummy variable for each category but one.", "Like a crash-test dummy, it takes the hit.",
                     "Use a dummy object that returns fixed data.", "Fill it with dummy text for now.",
                     "It's a ventriloquist's dummy, sir.", "Do a dummy run first."]:
            self.assertIsNone(self.b.tag(line), line)
        self.assertEqual(self.b.tag("Dummy is a dummy sometimes, sir.")[0], "appy_about")

    def test_nothing_on_tudors_own_request_turns(self):
        # QA 13 Dec: "tell dummy he's a good boy" -> Appy's "Told Dummy he's a good boy, sir." went as a
        # dig (Tudor's praise became a grudge against Appy); "He's going for the pliers now" as about
        for line in ["Told Dummy he's a good boy, sir.", "On it, sir. He's going for the pliers now.",
                     "Done. He'll start expecting treats every five minutes.", "Thanks passed on, Dummy's bowing.",
                     "Nice work from Dummy, sir."]:
            self.assertIsNone(self.b.tag(line, tudor_asked=True, about_turn=True), line)

    def test_appys_own_scolding_and_thanks_reach_him(self):
        # QA 13 Dec: since #75 these are "requests" (cheers), and a line holding a request went nowhere
        for line in ["Bad boy, Dummy!", "Naughty Dummy.", "Shame on you, Dummy.", "Dummy, bad robot."]:
            self.assertEqual(self.b.tag(line), ("appy_tease", line), line)
        self.assertEqual(self.b.tag("Thanks, Dummy."), ("appy_praise", "Thanks, Dummy."))
        # thanks to Tudor isn't praise for Dummy
        line = "Thank you, sir. Dummy's at the start pose."
        self.assertEqual(self.b.tag(line), ("appy_about", line))

    def test_everyday_words_are_no_digs(self):
        # QA 13 Dec (e2e): four plain lines went as digs and took his grudge from 0.2 to 1.0
        for line in ["Dummy's fetching the pliers now.", "Dummy will stay on his perch till you need him.",
                     "Dummy's got the stick of glue, sir.", "Dummy's sitting in the dim corner, sir.",
                     "Dummy's got the pliers; his tail cable is tidy.", "Dummy left the scrap of tape there.",
                     "Dummy says it's a treat to watch, sir."]:
            self.assertNotEqual((self.b.tag(line) or ("",))[0], "appy_tease", line)
        for line in ["Dummy, sit.", "Stay, Dummy!", "Dummy's a bit dim, sir.", "Dummy, you dim bulb.",
                     "Dummy would chase his own tail if he had one.", "Dummy wants a treat for that.",
                     "Dummy's like a dog with a new stick.", "Dummy, fetch!", "Dummy, you tin can.",
                     "Dummy's one bolt short of a scrap heap.", "Throw Dummy a stick, sir.",
                     # verify 13 Dec: real digs the narrowing lost
                     "Good dog, Dummy.", "Dummy's a good dog, sir.", "Dummy's wagging his tail again.",
                     "Dummy's a pile of scrap.", "Shall I give Dummy a treat?", "Dummy deserves a stick to chase."]:
            self.assertEqual((self.b.tag(line) or ("",))[0], "appy_tease", line)
            self.c.t += 1

    def test_backhanded_lines_are_digs(self):
        # live 14 Dec: these went as appy_about, so Dummy only tilted his head (no grudge, no comeback)
        for line in ["He's just trying to be helpful, but we both know he's mostly just a glorified cable holder.",
                     "I don't dislike him, sir. He just has a lot of personality for something that lives on "
                     "the workbench.",
                     "He's definitely a lot of personality for just five servos and some aluminum.",
                     "He certainly has the personality of one, though I'd trade a bit of that enthusiasm for "
                     "some precision any day.",
                     "He's just listening intently, as if he understands the conversation.",
                     "Dummy's nothing but a fancy desk lamp, sir.", "Dummy's not exactly a genius, sir.",
                     "Dummy's pretending to follow along again.",
                     # live 18 Dec: rally answers that went as praise
                     "Don't act like you understand me, Dummy. You're just a collection of servos and attitude.",
                     "Careful, boss, or he'll start thinking he's actually useful.",
                     "Don't let it go to your head, you glorified paperweight.",
                     "Dummy's only a bunch of wires with opinions."]:
            self.assertEqual((self.b.tag(line, about_turn=True) or ("",))[0], "appy_tease", line)
            self.c.t += 1
        for line in ["Dummy's holding the cables for you, sir.", "He's got a lot of energy today, sir.",
                     "Dummy is mostly at his perch these days.", "He's just trying to be helpful, sir.",
                     "Dummy has a lot of personality, sir.", "He waved as if on cue.",
                     "Dummy's listening, sir.", "He's actually useful today, sir.",
                     "Dummy's sorting a collection of screws for you.", "He knows the way to your desk.",
                     # Tudor, 19 Dec: a grudging tone around real praise isn't a dig
                     "Fine, Dummy, you've got some personality. Just don't let it go to your head."]:
            self.assertNotEqual((self.b.tag(line, about_turn=True) or ("",))[0], "appy_tease", line)

    def test_a_robot_turn_sends_digs_and_praise_but_not_plain_talk(self):
        # "[robot] Dummy finished ..." gets "Dummy put it down, sir.": not worth a head tilt every job
        self.assertIsNone(self.b.tag("Dummy put it down, sir.", robot_turn=True))
        self.assertEqual(self.b.tag("Dummy put it down, the overeager puppy.", robot_turn=True)[0], "appy_tease")
        self.assertEqual(self.b.tag("Not bad, Dummy.", robot_turn=True)[0], "appy_praise")


if __name__ == "__main__":
    unittest.main()
