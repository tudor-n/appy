import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "dev"))

from migrate_specs import spec_line, split_note  # noqa: E402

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
                         "Dummy uses: MG996R servos at 6 V")


if __name__ == "__main__":
    unittest.main()
