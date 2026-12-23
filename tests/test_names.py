import unittest

from names import addressed

CASES = [
    ("Dummy, wave", ("dummy", "Dummy, wave", False)),
    ("Hey Dumby, go up", ("dummy", "Dummy, go up", False)),
    ("wave, Dummy.", ("dummy", "Dummy, wave", False)),
    ("fi fi, come here", ("fifi", "fifi, come here", False)),
    ("Appy, tell Dummy to wave", ("appy", "tell Dummy to wave", False)),
    ("Dummy, tell Appy he's slow", ("dummy", "Dummy, tell Appy he's slow", False)),
    ("skip it, Appy", ("appy", "skip it", False)),
    ("Happy, what's the weather", ("appy", "what's the weather", False)),
    ("Appy.", ("appy", "", True)), ("Hey Happy!", ("appy", "", True)),
    ("Dummy?", ("dummy", "Dummy", True)),
    ("Appy, quit", ("appy", "quit", False)),
    # words before a robot's name: greetings and "tell", "can you"... go, the rest follow it
    ("tell Dummy to wave", ("dummy", "Dummy, to wave", False)),
    ("wave Dummy now", ("dummy", "Dummy, wave now", False)),
    ("please Dummy, go up", ("dummy", "Dummy, go up", False)),
    ("go up Dummy a bit", ("dummy", "Dummy, go up a bit", False)),
    # a greeting before Appy's name goes with it
    ("Hey Appy, play jazz", ("appy", "play jazz", False)),
    ("Hey Appy, quit", ("appy", "quit", False)),
    ("Dummy's not moving", ("dummy", "Dummy's not moving", False)),
    ("why is Dummy's arm stuck", ("dummy", "Dummy, why is Dummy's arm stuck", False)),
    ("don't move Dummy", ("dummy", "Dummy, don't move", False)),
    # a number keeps its sign and its point
    ("Dummy, -30 degrees", ("dummy", "Dummy, -30 degrees", False)),
    ("Dummy, - 30 degrees", ("dummy", "Dummy, - 30 degrees", False)),
    ("Appy, - .5 more", ("appy", "- .5 more", False)),
    ("Dummy. 30 degrees", ("dummy", "Dummy, 30 degrees", False)),
    ("Dummy -10", ("dummy", "Dummy, -10", False)),
    ("Dummy, .5 more", ("dummy", "Dummy, .5 more", False)),
    ("Dummy, -.5 more", ("dummy", "Dummy, -.5 more", False)),
    ("Dummy, \u221230 degrees", ("dummy", "Dummy, \u221230 degrees", False)),
    ("Appy, -30 degrees", ("appy", "-30 degrees", False)),
    ("Appy, .5 more", ("appy", ".5 more", False)),
    ("Appy, \u22125", ("appy", "\u22125", False)),
    ("Dummy - wave", ("dummy", "Dummy, wave", False)),
    ("Dummy... wave", ("dummy", "Dummy, wave", False)),
]
NOBODY = ["what's the weather", "I told you that Dummy broke it again", "I'm so happy today",
          "a dummy variable", "dummy-proof it", "yesterday I asked Appy about it", "", "stop"]


class AddressedTests(unittest.TestCase):
    def test_a_line_for_someone(self):
        for text, expected in CASES:
            with self.subTest(text=text):
                got = addressed(text)
                self.assertEqual(got and tuple(got), expected)

    def test_a_line_for_nobody(self):
        for text in NOBODY:
            with self.subTest(text=text):
                self.assertIsNone(addressed(text))


if __name__ == "__main__":
    unittest.main()
