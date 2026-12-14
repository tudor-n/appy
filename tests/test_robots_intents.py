import unittest

from robots.intents import is_cheer, robot_request, said_to_dummy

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
            "Dummy, please wave": "wave",
            "get dummy to put it down": "put it down",
            "tell dummy he can relax": None,
            "dummy put it down": "put it down",
            "Dummy, relax": "relax",
        }
        for text, what in cases.items():
            self.assertEqual(robot_request(text), what and ("dummy", {"say": what}), text)

    def test_not_forced_talk_about_dummy(self):
        for text in ["dummy is cool", "how's dummy doing", "I fixed dummy's gripper today", "what's the weather",
                     "the dummy variable is wrong", "turn on the lamp", "is dummy awake?",
                     "what can dummy do", "dummy needs a new servo",
                     # the review: none of these wakes him, or takes over the turn
                     "fire dummy", "get dummy", "turn dummy", "so get dummy", "turn dummy around",
                     "have Dummy and fifi met?", "Dummy, I am going to lunch",
                     # talk about him (to Appy) stays talk: only words for him are passed on
                     "dummy's a good boy", "is dummy a good boy?", "I said thank you to dummy",
                     "tell dummy he's slow"]:
            self.assertIsNone(robot_request(text), text)

    def test_praise_thanks_and_scolding_go_to_him(self):
        # live 13 Dec: "tell dummy i said thank you", "Dummy, you're a good boy", "tell him 'dummy
        # who's a good boy'" got "I'll tell him" from the model and no call, so Dummy never heard it.
        # What goes out is the phrase as Dummy knows it (his hearing.py lists)
        cases = {
            "tell dummy i said thank you": "thank you",
            "tell dummy thank you": "thank you",
            "Tell Dummy thanks from me.": "thanks",
            "let dummy know he's a good boy": "good boy",
            "tell dummy that he's a good boy": "good boy",
            "tell dummy he did a good job": "good job",
            "tell dummy well done": "well done",
            "tell dummy he's a bad boy": "bad boy",
            "thank dummy for me": "thank you",
            "say thank you to dummy": "thank you",
            "Dummy, you're a good boy.": "good boy",
            "Dummy who's a good boy": "who's a good boy",
            "Dummy, who's a good boy?": "who's a good boy",
            "dummy you are such a good boy": "good boy",
            "Dummy, thank you.": "thank you",
            "dummy, bad robot": "bad robot",
            "thanks dummy": "thanks",
            "Thank you, Dummy!": "thank you",
            "good boy dummy": "good boy",
            "good job, Dummy": "good job",
            "well done dummy": "well done",
            "tell him 'dummy who's a good boy'": "who's a good boy",
            'tell him "Dummy, thank you"': "thank you",
        }
        for text, what in cases.items():
            self.assertEqual(robot_request(text), ("dummy", {"say": what}), text)
        # "tell him '...'" only when the quote names Dummy: "him" could be anyone
        self.assertIsNone(robot_request("tell him 'good boy'"))

    def test_an_order_with_a_cheer_goes_as_the_order_alone(self):
        # QA 13 Dec (e2e): "dummy wave, good boy" went out whole, and Dummy knew neither half; "dummy
        # pick up the pliers, thanks" became a pick of "pliers thanks"
        cases = {
            "dummy wave, good boy": "wave",
            "dummy put it down, good boy": "put it down",
            "dummy pick up the pliers, thanks": "pick up the pliers",
            "dummy pick up the pliers thanks": "pick up the pliers",
            "Dummy, bring it to me. Thank you!": "bring it to me",
            "tell dummy to wave, good boy": "wave",
            "dummy stop, bad boy": "stop",
            "dummy stop thanks": "stop",
            "thanks dummy, now pick up the pliers": "pick up the pliers",
            "good boy dummy, now wave": "wave",
            "dummy, thank you, put it down please": "put it down please",
            "dummy good boy pick up the pliers": "pick up the pliers",
            "dummy, bad boy, stop": "stop",
            # a cheer word that is part of the order stays in it
            "dummy, say thank you": "say thank you",
            "dummy, do a good job": "do a good job",
        }
        for text, what in cases.items():
            self.assertEqual(robot_request(text), ("dummy", {"say": what}), text)
        for text in ["thanks, dummy variable fixed it"]:
            self.assertIsNone(robot_request(text), text)

    def test_a_cheer_for_something_then_an_order_keeps_the_order(self):
        # verify 13 Dec (e2e): the "for ..." tail took the rest of the line, and the order with it
        # ("thank you dummy for the help, now wave" only bowed)
        cases = {
            "thank you dummy for the help, now wave": "wave",
            "thanks dummy for the pliers, now put them back": "put them back",
            "dummy thanks for that, now go home": "go home",
            "dummy, thank you for that. now put it down": "put it down",
            "tell dummy thank you for picking up the pliers, and put them back": "put them back",
            "tell dummy thanks for the pliers and to put them back": "put them back",
            "good boy dummy for bringing it, now wave": "wave",
        }
        for text, what in cases.items():
            self.assertEqual(robot_request(text), ("dummy", {"say": what}), text)
        # an order he may not know after a break: not a cheer either (the model's, with both)
        self.assertIsNone(robot_request("thank you dummy for the help, now fetch my mug"))

    def test_talk_after_a_thanks_is_never_an_order(self):
        # verify 13 Dec: "thanks dummy, no need" went as dummy("no need"), the thanks lost
        for text in ["thanks dummy, no need", "thanks dummy, let me think", "thank you dummy, let's see",
                     "thank you dummy, that's all", "thanks dummy, never mind"]:
            self.assertEqual(robot_request(text), ("dummy", {"say": "thanks" if text.startswith("thanks ")
                                                             else "thank you"}), text)
        self.assertEqual(robot_request("thanks dummy, let go"), ("dummy", {"say": "let go"}))

    def test_a_cheer_for_something_is_still_a_cheer(self):
        # QA 13 Dec: "tell dummy thank you for the pliers" went out whole: unknown to him, the thanks lost
        cases = {
            "tell dummy thank you for the pliers": "thank you",
            "dummy thanks for bringing it": "thanks",
            "thank dummy for the pliers": "thank you",
            "good job on the pliers, dummy": None,
            "well done dummy, for the pick": "well done",
        }
        for text, what in cases.items():
            self.assertEqual(robot_request(text), what and ("dummy", {"say": what}), text)

    def test_did_great_and_insults_in_his_own_words(self):
        # QA 13 Dec (live Gemma): "tell dummy he did great" got dummy("you did great"), unknown to him;
        # "dummy you're stupid" wasn't passed on, though his "no" reaction knows it (hearing.py)
        cases = {
            "tell dummy he did great": "good job",
            "tell dummy he did amazing": "good job",
            "tell dummy he was brilliant": "good job",
            "dummy, you did great": "good job",
            "you did really great, dummy": "good job",
            "dummy you're stupid": "you're stupid",
            "dummy, you are so dumb": "you're dumb",
            "dummy you're useless": "are you useless",
            "Dummy, you idiot!": "you idiot",
            "you're an idiot dummy": "you idiot",
            "tell dummy he's useless": "are you useless",
        }
        for text, what in cases.items():
            self.assertEqual(robot_request(text), ("dummy", {"say": what}), text)
        for text in ["dummy's stupid", "is dummy dumb?", "the dummy variable is useless", "great, dummy variable",
                     "you're great"]:
            self.assertIsNone(robot_request(text), text)

    def test_what_the_model_passes_is_read_the_same(self):
        # the model's own dummy(...) call: "you did great" / "pick up the pliers, thanks" as he knows them
        self.assertEqual(said_to_dummy("you did great"), "good job")
        self.assertEqual(said_to_dummy("pick up the pliers, thanks"), "pick up the pliers")
        self.assertEqual(said_to_dummy("thank you for the pliers"), "thank you")
        self.assertEqual(said_to_dummy("up 3 cm"), "up 3 cm")
        self.assertEqual(said_to_dummy("retrieve the pliers"), "retrieve the pliers")
        self.assertEqual(said_to_dummy("say thank you"), "say thank you")
        self.assertEqual(said_to_dummy("thank you for the pliers, now put them back"), "put them back")
        for say in ["good boy", "Thanks!", "thank you", "you're stupid", "are you useless", "shame on you"]:
            self.assertTrue(is_cheer(said_to_dummy(say)), say)
        for say in ["pick up the pliers", "wave", "say thank you", "stop", "bow"]:
            self.assertFalse(is_cheer(said_to_dummy(say)), say)

    def test_looking_at_him_is_his_status_not_a_screenshot(self):
        # QA 12 Dec (real Gemma): "look at Dummy" / "take a look at the arm" took a screenshot,
        # 6 of 6, and described the arm from it
        status = ("robot_status", {"robot": "dummy"})
        for text in ["look at Dummy", "Appy, take a look at the arm", "take a look at the arm, does it look straight?",
                     "have a look at the robot arm", "check on dummy", "can you look at dummy please"]:
            self.assertEqual(robot_request(text), status, text)
        for text in ["look at Dummy's app on my screen", "look at the arm in this video",
                     "look at the armchair", "look at this"]:
            self.assertNotEqual(robot_request(text), status, text)


if __name__ == "__main__":
    unittest.main()
