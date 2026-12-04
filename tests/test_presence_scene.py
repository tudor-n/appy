import unittest

from presence.scene import FURNITURE_MAX, FURNITURE_S, Furniture, furniture_from, past_the_door

DOOR = (0.2844, 0.4208, 0.4328, 0.7854)   # Tudor's doorway box (setup, 2026-12-04)
CHAIR = (0.41, 0.49, 0.70, 0.99)          # what the detector saw of the empty chair


class PastTheDoorTests(unittest.TestCase):
    # live, 2026-12-04: him in the doorway, 3-4 steps into the hallway, someone further off
    def test_him_in_the_doorway_counts(self):
        self.assertFalse(past_the_door((0.33, 0.43, 0.42, 0.77), DOOR))   # 93% of its height

    def test_the_hallway_does_not(self):
        self.assertTrue(past_the_door((0.34, 0.48, 0.40, 0.73), DOOR))    # 70%
        self.assertTrue(past_the_door((0.34, 0.50, 0.39, 0.71), DOOR))    # 58%

    def test_walking_in_past_the_door_box_counts(self):
        self.assertFalse(past_the_door((0.27, 0.38, 0.42, 0.90), DOOR))
        self.assertFalse(past_the_door((0.14, 0.23, 0.39, 0.99), DOOR))

    def test_small_things_elsewhere_and_no_door(self):
        self.assertFalse(past_the_door((0.80, 0.50, 0.85, 0.60), DOOR))
        self.assertFalse(past_the_door((0.34, 0.48, 0.40, 0.73), None))


class Clock:
    def __init__(self):
        self.t = 0.0


class FurnitureTests(unittest.TestCase):
    def setUp(self):
        self.saved = []
        self.f = Furniture([], save=self.saved.append)

    def feed(self, boxes, start, end, step=1.0):
        t = start
        while t <= end:
            self.f.learn(boxes, t)
            t += step

    def test_a_thing_that_stays_put_while_he_is_away_becomes_furniture(self):
        self.feed([CHAIR], 0.0, FURNITURE_S - 1)
        self.assertFalse(self.f.matches(CHAIR))
        self.feed([CHAIR], FURNITURE_S, FURNITURE_S)
        self.assertTrue(self.f.matches(CHAIR))
        self.assertTrue(self.f.matches((0.41, 0.50, 0.70, 0.99)))   # the detector's jitter
        self.assertEqual(self.saved[-1], [CHAIR])

    def test_the_chair_flickers_in_and_out(self):
        # empty desk, live: the chair cleared 0.45 only now and then
        for t in (0.0, 3.0, 4.0, 8.0, 11.0):
            self.f.learn([CHAIR], t)
            self.f.learn([], t + 0.5)
        self.assertTrue(self.f.matches(CHAIR))

    def test_gone_for_a_while_starts_over(self):
        self.f.learn([CHAIR], 0.0)
        self.f.learn([CHAIR], 9.0)   # a gap longer than a flicker
        self.assertFalse(self.f.matches(CHAIR))
        self.f.learn([CHAIR], 10.0)
        self.assertFalse(self.f.matches(CHAIR))

    def test_stop_learning_drops_what_was_half_learned(self):
        self.feed([CHAIR], 0.0, 8.0)
        self.f.stop_learning()
        self.feed([CHAIR], 9.0, 12.0)
        self.assertFalse(self.f.matches(CHAIR))

    def test_him_sitting_in_the_chair_is_not_the_chair(self):
        f = Furniture([CHAIR])
        self.assertFalse(f.matches((0.24, 0.40, 0.74, 0.99)))   # him at the desk, live

    def test_it_keeps_the_newest_few(self):
        f = Furniture([(i / 20, 0.0, i / 20 + 0.04, 0.1) for i in range(FURNITURE_MAX)])
        for t in range(int(FURNITURE_S) + 1):
            f.learn([CHAIR], float(t))
        self.assertEqual(len(f.boxes()), FURNITURE_MAX)
        self.assertTrue(f.matches(CHAIR))
        self.assertFalse(f.matches((0.0, 0.0, 0.04, 0.1)))


class SetupFurnitureTests(unittest.TestCase):
    def test_what_keeps_showing_up_in_an_empty_room(self):
        frames = [[CHAIR], [], [CHAIR], [(0.41, 0.50, 0.70, 0.99)], [], [], [], [], [],
                  [(0.9, 0.1, 0.95, 0.2)]]
        self.assertEqual(furniture_from(frames), [CHAIR])

    def test_nothing_in_view(self):
        self.assertEqual(furniture_from([[], []]), [])
        self.assertEqual(furniture_from([]), [])
