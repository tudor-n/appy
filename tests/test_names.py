import unittest

from names import addressed, as_meant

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
    # live, 23 Dec: "Appy, go into banter mode" heard as "Happy going to banter mode."
    ("Happy going to banter mode.", ("appy", "going to banter mode.", False)),
    ("Happy go into banter mode", ("appy", "go into banter mode", False)),
    ("Hey Abby, go to focus mode", ("appy", "go to focus mode", False)),
    ("Happy, going back to banter", ("appy", "going back to banter", False)),
    # live, 23 Dec: "Dummy, move up" heard as "Do me move up."
    ("Do me move up.", ("dummy", "Dummy, move up.", False)),
    ("do me, wave", ("dummy", "Dummy, wave", False)),
    ("Do me. Move home", ("dummy", "Dummy, Move home", False)),
    ("Hey do me turn left", ("dummy", "Dummy, turn left", False)),
    ("Do me stop", ("dummy", "Dummy, stop", False)),
    ("Do me pick up the pliers", ("dummy", "Dummy, pick up the pliers", False)),
]
NOBODY = ["what's the weather", "I told you that Dummy broke it again", "I'm so happy today",
          "a dummy variable", "dummy-proof it", "yesterday I asked Appy about it", "", "stop",
          "Happy go lucky", "happy going out", "so happy going to the show",
          # "do me" is only Dummy first, right before a command word of his
          "Do me a favour", "do me a solid", "do me right", "Do me", "do me good",
          "can you do me a solid", "do me a favor and turn the lights off",
          "you do me wrong, stop", "I said do me move up",
          "Do me open the window", "Do me find out what time it is", "Do me go on", "Do me, come on"]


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


class AsMeantTests(unittest.TestCase):
    def test_happy_place_is_appy_play(self):
        for heard, meant in (
                ("Happy place, something from the 80s.", "Appy, play something from the 80s."),
                ("happy place, some Plini", "Appy, play some Plini"),
                ("Hey, happy place, Kiss.", "Hey, Appy, play Kiss.")):
            with self.subTest(heard=heard):
                self.assertEqual(as_meant(heard), meant)
                self.assertEqual(addressed(as_meant(heard)).who, "appy")

    def test_what_he_may_really_say_stays(self):
        for text in ("Happy place.", "Happy place to be", "Happy place is the workshop", "Happy places, all of them",
                     "This is my happy place, really", "Unhappy place, that", "Happy, play something",
                     "I meant the disc.", ""):
            with self.subTest(text=text):
                self.assertEqual(as_meant(text), text)


if __name__ == "__main__":
    unittest.main()
