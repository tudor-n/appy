import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "dev"))

from migrate_specs import check_specs, spec_line, split_note  # noqa: E402

NOTE = """# Dummy tech
> Dummy uses MG996R servos at 6 V
- Dummy uses MG996R servos at 6 V
- Tudor wants Dummy to feel alive
- Dummy currently runs off Tudor's main workstation laptop
- Firmware: v2 on the ESP32
- Dummy's brand name is DUMMY
"""


class SplitNoteTest(unittest.TestCase):
    def test_split(self):
        exact, loose = split_note(NOTE)
        self.assertEqual(exact, ["- Dummy uses MG996R servos at 6 V", "- Firmware: v2 on the ESP32"])
        self.assertEqual(loose, ["- Tudor wants Dummy to feel alive",
                                 "- Dummy currently runs off Tudor's main workstation laptop",
                                 "- Dummy's brand name is DUMMY"])

    def test_ignores_non_bullets(self):
        self.assertEqual(split_note("# T\n> gist 12\n"), ([], []))


class SpecLineTest(unittest.TestCase):
    def test_keeps_key_value(self):
        self.assertEqual(spec_line("- Firmware: v2 on the ESP32"), "Firmware: v2 on the ESP32")

    def test_reshapes_sentence(self):
        self.assertEqual(spec_line("- Dummy uses MG996R servos at 6 V"),
                         "Dummy: uses MG996R servos at 6 V")

    def test_subject_is_key(self):
        self.assertEqual(spec_line("- The firmware runs on v2 of the ESP32"),
                         "The firmware: runs on v2 of the ESP32")

    def test_no_verb_falls_back_to_first_word(self):
        self.assertEqual(spec_line("- Tudor is designing 3 parts"), "Tudor: is designing 3 parts")


class CheckSpecsTest(unittest.TestCase):
    def test_ok(self):
        self.assertEqual(check_specs(["Servos: MG996R", "Supply: 5 V"]), [])

    def test_repeated_key(self):
        self.assertEqual(len(check_specs(["Dummy: uses 5 V", "dummy: runs 6 V"])), 1)

    def test_no_key_value(self):
        self.assertEqual(len(check_specs(["no colon here", "key:"])), 2)


if __name__ == "__main__":
    unittest.main()
