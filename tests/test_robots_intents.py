import unittest

from robots.intents import robot_request

ON = ("dummy_power", {"on": True})
OFF = ("dummy_power", {"on": False})


class RobotRequestTests(unittest.TestCase):
    def test_forced_wake_phrases(self):
        for text in ["wake up dummy", "Wake up Dummy!", "turn on dummy", "turn dummy on", "Dummy, wake up",
                     "dummy wake up", "get dummy up", "start dummy", "power up dummy", "okay appy, wake dummy up",
                     "can you turn on dummy please", "let's get dummy going", "Hey, wake up Dummy, sir."]:
            self.assertEqual(robot_request(text), ON, text)

    def test_forced_sleep_phrases(self):
        for text in ["turn off dummy", "turn dummy off", "shut down dummy", "put dummy to sleep",
                     "Dummy, go to sleep", "dummy goodnight", "switch dummy off please", "put Dummy to bed"]:
            self.assertEqual(robot_request(text), OFF, text)

    def test_forced_tell_dummy(self):
        cases = {
            "tell dummy to pick up the pliers": "pick up the pliers",
            "Appy, tell Dummy to pick up the pliers.": "pick up the pliers",
            "ask dummy to bring me the screwdriver": "bring me the screwdriver",
            "have dummy wave": "wave",
            "Dummy, up a bit": "up a bit",
            "dummy left 3 cm": "left 3 cm",
            "Dummy, you're a good boy": "you're a good boy",
            "dummy put it down": "put it down",
            "Dummy, relax": "relax",
        }
        for text, what in cases.items():
            self.assertEqual(robot_request(text), ("dummy", {"say": what}), text)

    def test_not_forced_talk_about_dummy(self):
        for text in ["dummy is cool", "how's dummy doing", "I fixed dummy's gripper today", "what's the weather",
                     "the dummy variable is wrong", "turn on the lamp", "is dummy awake?",
                     "what can dummy do", "dummy needs a new servo"]:
            self.assertIsNone(robot_request(text), text)


if __name__ == "__main__":
    unittest.main()
