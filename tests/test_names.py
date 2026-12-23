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
]
NOBODY = ["what's the weather", "I told you that Dummy broke it again", "I'm so happy today",
          "a dummy variable", "yesterday I asked Appy about it", "", "stop"]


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
