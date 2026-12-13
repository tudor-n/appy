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

    def test_a_dig_is_a_tease_once_per_window(self):
        line = "Done, sir. The golden retriever got there eventually."
        self.assertIsNone(self.b.tag(line))  # no Dummy named: not about him
        line = "Done, sir. Dummy got there eventually, the golden retriever."
        self.assertEqual(self.b.tag(line), ("appy_tease", line))
        self.c.t += TEASE_GAP_S - 1
        self.assertIsNone(self.b.tag(line))
        self.c.t += 2
        self.assertEqual(self.b.tag(line)[0], "appy_tease")

    def test_no_tease_soon_after_a_report(self):
        self.b.report_came()
        self.c.t += NO_TEASE_AFTER_REPORT_S - 1
        self.assertIsNone(self.b.tag("Dummy, you overeager puppy."))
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

    def test_praise_is_rare(self):
        line = "Not bad, Dummy. I'll give him that."
        self.assertEqual(self.b.tag(line), ("appy_praise", line))
        self.c.t += PRAISE_GAP_S - 1
        self.assertIsNone(self.b.tag(line))
        self.c.t += 2
        self.assertEqual(self.b.tag(line)[0], "appy_praise")

    def test_plain_talk_about_him_is_nothing(self):
        for line in ["Dummy is at the start pose, sir.", "Dummy's app isn't running.", ""]:
            self.assertIsNone(self.b.tag(line), line)


if __name__ == "__main__":
    unittest.main()
