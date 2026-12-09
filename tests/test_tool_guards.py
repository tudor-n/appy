"""Guards in tools.py against what the model gets wrong in a measurable, fixed way
(QA 9 Dec 2026): an invented reminder time, a made-up music note slug, missing weather codes."""
import json
import unittest

import tools


class StubMemory:
    def __init__(self):
        self.calls = []

    def remember(self, text, slug=None):
        self.calls.append((text, slug))
        return json.dumps({"slug": slug or "core", "line": f"- {text}", "commit": "abc"})


class MusicSlugTests(unittest.TestCase):
    """The DJ reads only the note `music`; the model filed music likes under music-preferences,
    music-dislikes, music-likes... (0/40 in `music`)."""

    def setUp(self):
        self.memory = StubMemory()
        tools.set_memory(self.memory)

    def tearDown(self):
        tools.set_memory(None)

    def test_music_slugs_go_to_the_music_note(self):
        for slug in ("music-preferences", "music-dislikes", "music-likes", "music_tastes",
                     "Music-Dislike", " music-likes ", "music"):
            with self.subTest(slug):
                out = tools.run_tool("memory_remember",
                                     json.dumps({"text": "Tudor hates country music.",
                                                 "slug": slug}))
                self.assertEqual(json.loads(out)["slug"], "music")
                self.assertEqual(self.memory.calls[-1], ("Tudor hates country music.", "music"))

    def test_other_slugs_are_left_alone(self):
        for slug in ("lab", "musician-friends", "musicals", "core", None):
            with self.subTest(slug):
                tools.memory_remember("x", slug)
                self.assertEqual(self.memory.calls[-1], ("x", slug))

    def test_the_schema_points_music_at_the_music_note(self):
        remember = next(t["function"] for t in tools.MEMORY_TOOL_SCHEMAS
                        if t["function"]["name"] == "memory_remember")
        slug = remember["parameters"]["properties"]["slug"]["description"]
        self.assertIn("music for songs, artists or genres he likes or dislikes", slug)
        self.assertIn("the DJ reads only that note", slug)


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
