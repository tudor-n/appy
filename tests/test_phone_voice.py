""""Pair the phone", said at the laptop (phone/voice.py): done in code, a ready-made line."""
import unittest

from phone.voice import route


class FakePhone:
    def __init__(self):
        self.codes = 0

    def new_pairing_code(self):
        self.codes += 1
        return "482913"


class RouteTests(unittest.TestCase):
    def test_pair_the_phone(self):
        line = ("The phone code is 4 8 2, 9 1 3. It works for five minutes.", "happy")
        for said in ("pair the phone", "Appy, pair my phone please", "give me a phone pairing code",
                     "Pair my new phone.", "hey appy, could you connect my phone",
                     "what's the pairing code for the phone?"):
            phone = FakePhone()
            self.assertEqual(route(said, phone), line, said)
            self.assertEqual(phone.codes, 1)

    def test_anything_else_is_not_the_phones(self):
        for said in ("pair the tablet", "give me a pairing code", "tablet pairing code",
                     "pair the phone with the speaker", "my phone is dead", ""):
            phone = FakePhone()
            self.assertIsNone(route(said, phone), said)  # "pair the tablet": the tablet's route
            self.assertEqual(phone.codes, 0)


if __name__ == "__main__":
    unittest.main()
