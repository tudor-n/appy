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


class YesNoteTests(unittest.TestCase):
    """A bare yes to a remark: the things its line offered, and the note that tells Appy to do them."""

    def test_what_the_line_offered(self):
        from presence.turns import offered_in
        keys = ["music", "power", "soldering_iron"]
        self.assertEqual(offered_in("Should I power up Dummy and the USB ports, or turn on the soldering "
                                    "iron?", keys), ["power", "soldering_iron"])
        self.assertEqual(offered_in("Want some tunes?", keys), ["music"])
        self.assertEqual(offered_in("Late one tonight.", keys), [])
        self.assertEqual(offered_in("Want the lights on, or should we go over today's tasks?",
                                    ["led", "music", "tasks"]), ["led", "tasks"])
        self.assertEqual(offered_in("Want the lamp, or the printer's light?",
                                    ["lamp", "printer_light"]), ["lamp", "printer_light"])

    def test_the_note_names_each_thing(self):
        from presence.turns import yes_note
        note = yes_note(["power", "soldering_iron"])
        self.assertTrue(note.startswith("[") and note.endswith("]"))
        self.assertIn("powering up Dummy and the USB ports", note)
        self.assertIn("turning on the soldering iron's power supply", note)
        self.assertIn("all", note)
        self.assertEqual(yes_note([]), "")

    def test_several_offers_are_one_question(self):
        from presence.turns import remark_turn
        text = remark_turn("workbench", 21, {"dummy": False, "usb": False, "soldering_iron": False})
        self.assertIn("one or more", text)
        self.assertIn("not a choice", text)
