import unittest

from presence.turns import _duration, _part_of_day


class TurnTextTests(unittest.TestCase):
    def test_duration_words(self):
        self.assertEqual(_duration(25 * 60), "25 min")
        self.assertEqual(_duration(9 * 3600), "9 h")
        self.assertEqual(_duration(80 * 60), "1 h 20 min")

    def test_part_of_day(self):
        self.assertEqual([_part_of_day(h) for h in (8, 15, 21, 2)],
                         ["morning", "afternoon", "evening", "night"])


if __name__ == "__main__":
    unittest.main()
