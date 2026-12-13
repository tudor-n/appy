import unittest

from robots.banter import (NO_TEASE_AFTER_REPORT_S, OWN_GAP_S, PRAISE_GAP_S, TEASE_GAP_S, Banter,
                           gesture_order)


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
        self.assertNotEqual(self.b.tag(line, tudor_asked=True)[0], "appy_own")  # it's a tease then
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

    def test_a_robot_turn_sends_digs_and_praise_but_not_plain_talk(self):
        # "[robot] Dummy finished ..." gets "Dummy put it down, sir.": not worth a head tilt every job
        self.assertIsNone(self.b.tag("Dummy put it down, sir.", robot_turn=True))
        self.assertEqual(self.b.tag("Dummy put it down, the overeager puppy.", robot_turn=True)[0], "appy_tease")
        self.assertEqual(self.b.tag("Not bad, Dummy.", robot_turn=True)[0], "appy_praise")


if __name__ == "__main__":
    unittest.main()
