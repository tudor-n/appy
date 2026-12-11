import unittest

from desk_tidy import entries, spec_problem, tidy_spec_line, tidy_task, tidy_text


class DeskTidyTests(unittest.TestCase):
    def test_two_labelled_ideas_are_two_entries(self):
        # live 11 Dec: one Appy note held "Feature idea: ... Feature idea: ..."
        self.assertEqual(entries("Feature idea: Desktop visibility and image processing. "
                                 "Feature idea: Increased proactivity."),
                         ["Feature idea: Desktop visibility and image processing.",
                          "Feature idea: Increased proactivity."])
        self.assertEqual(entries("V1 hardware: simple dock, no lift. V2 hardware: self-charging dock."),
                         ["V1 hardware: simple dock, no lift.", "V2 hardware: self-charging dock."])

    def test_lines_are_entries(self):
        self.assertEqual(entries("first idea\nsecond idea"), ["First idea", "Second idea"])
        self.assertEqual(entries("first idea\\nsecond idea"), ["First idea", "Second idea"])
        self.assertEqual(entries("- one\n\n- two"), ["One", "Two"])

    def test_one_entry_stays_one(self):
        for text in ("The MG996R stalls at about 2.5 A. Order spare horns.",
                     "Note: the servo jitters. It needs a cap.",  # a label, then plain sentences
                     "Phase 1: chassis only. No control interface yet.",
                     "Ratio 3:1 works best. Try 4:1 next.", "Look at http://x.y: later"):
            with self.subTest(text):
                self.assertEqual(len(entries(text)), 1)

    def test_sentences_start_with_a_capital(self):
        self.assertEqual(tidy_text("compact, wheeled robot made for desk use. she is engineered "
                                   "to hold bottles. what a rover! yes"),
                         "Compact, wheeled robot made for desk use. She is engineered to hold "
                         "bottles. What a rover! Yes")
        for text in ("iPhone dock for the desk", "eBay order. pH sensor next", "5 DOF arm",
                     "jv4.3.4 is out. e.g. the overlay"):
            with self.subTest(text):  # words with their own capitals, or none to give
                self.assertEqual(tidy_text(text).split()[0], text.split()[0])
        self.assertEqual(tidy_text("eBay order. pH sensor next"), "eBay order. pH sensor next")

    def test_a_task_has_no_full_stop(self):
        self.assertEqual(tidy_task("fix repeated desk remarks."), "Fix repeated desk remarks")
        self.assertEqual(tidy_task("Order 2 servos"), "Order 2 servos")
        self.assertEqual(tidy_task("Charge it. Then test."), "Charge it. Then test.")
        self.assertEqual(tidy_task("Wait..."), "Wait...")

    def test_spec_lines(self):
        # a fact: no full stop; a description: sentences, capitals, a full stop kept
        self.assertEqual(tidy_spec_line("3D Printer: Bambu Lab A1 on a stand with storage."),
                         "3D Printer: Bambu Lab A1 on a stand with storage")
        self.assertEqual(tidy_spec_line("Frame: aluminium"), "Frame: aluminium")
        self.assertEqual(tidy_spec_line("Description: compact rover. she delivers snacks."),
                         "Description: Compact rover. She delivers snacks.")
        self.assertEqual(tidy_spec_line("about: a third hand for the workbench"),
                         "about: A third hand for the workbench")
        self.assertEqual(tidy_spec_line("- Power: 6 V. "), "Power: 6 V")

    def test_spec_problem(self):
        self.assertIsNone(spec_problem("Wrist servo: MG996R\nFrame: aluminium"))
        self.assertIn("Key: value", spec_problem("Custom 3D-printed PETG holder for the clamp."))
        self.assertIn("Key: value", spec_problem("Frame: aluminium\nprinted in PETG"))


if __name__ == "__main__":
    unittest.main()
