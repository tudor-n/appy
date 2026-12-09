"""Guards in tools.py against what the model gets wrong in a measurable, fixed way
(QA 9 Dec 2026): an invented reminder time, a made-up music note slug, missing weather codes."""
import unittest

import tools


class WeatherCodeTests(unittest.TestCase):
    # every code in Open-Meteo's WMO table (https://open-meteo.com/en/docs)
    OPEN_METEO = (0, 1, 2, 3, 45, 48, 51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 71, 73, 75, 77,
                  80, 81, 82, 85, 86, 95, 96, 99)

    def test_every_code_has_words_and_an_icon(self):
        for code in self.OPEN_METEO:
            with self.subTest(code):
                self.assertNotIn("code", tools._condition(code))
                self.assertIn(code, tools.WMO_ICON)

    def test_new_codes(self):
        self.assertEqual(tools._condition(85), "snow showers")
        self.assertEqual(tools._condition(99), "thunderstorm with heavy hail")
        self.assertEqual(tools.WMO_ICON[85], ("snow", "snow"))
        self.assertEqual(tools.WMO_ICON[57], ("drizzle", "drizzle"))
        self.assertEqual(tools.WMO_ICON[96], ("thunder", "thunder"))


if __name__ == "__main__":
    unittest.main()
