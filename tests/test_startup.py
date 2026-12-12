import tempfile
import unittest
from pathlib import Path

import startup


class VersionTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def test_parse_version(self):
        self.assertEqual(startup.parse_version("jv4.4.0"), (4, 4, 0))
        self.assertEqual(startup.parse_version("jv4.10"), (4, 10))
        for bad in (None, "", "4.4.0", "jv", "jv4.x"):
            self.assertIsNone(startup.parse_version(bad))

    def test_is_newer(self):
        self.assertTrue(startup.is_newer("jv4.4.0", "jv4.3.4"))
        self.assertTrue(startup.is_newer("jv4.10.0", "jv4.9.9"))  # numeric, not text order
        self.assertTrue(startup.is_newer("jv4.4.0", None))
        self.assertFalse(startup.is_newer("jv4.4.0", "jv4.4.0"))
        self.assertFalse(startup.is_newer("jv4.3.4", "jv4.4.0"))
        self.assertFalse(startup.is_newer(None, "jv4.4.0"))
        self.assertFalse(startup.is_newer("garbage", "jv4.4.0"))

    def test_read_version(self):
        (self.tmp / "VERSION").write_text("jv4.4.0\n", encoding="utf-8")
        self.assertEqual(startup.read_version(self.tmp), "jv4.4.0")
        (self.tmp / "VERSION").write_text("nonsense\n", encoding="utf-8")
        self.assertIsNone(startup.read_version(self.tmp))
        (self.tmp / "VERSION").unlink()
        self.assertIsNone(startup.read_version(self.tmp))

    def test_whats_new_sections(self):
        (self.tmp / "WHATS_NEW.md").write_text(
            "# What's new\n\nintro\n\n## jv4.4.1\n- b\n\n## jv4.4.0\n- a\n- a2\n", encoding="utf-8")
        self.assertEqual(startup.whats_new(self.tmp), {"jv4.4.1": "- b", "jv4.4.0": "- a\n- a2"})
        (self.tmp / "WHATS_NEW.md").unlink()
        self.assertEqual(startup.whats_new(self.tmp), {})

    def test_news_since(self):
        s = {"jv4.4.2": "- c", "jv4.4.1": "- b", "jv4.4.0": "- a"}
        self.assertEqual(startup.news_since("jv4.4.0", "jv4.4.2", s),
                         "jv4.4.1:\n- b\n\njv4.4.2:\n- c")
        self.assertEqual(startup.news_since(None, "jv4.4.2", s), "jv4.4.2:\n- c")  # first ever
        self.assertIsNone(startup.news_since("jv4.4.2", "jv4.4.2", s))
        self.assertIsNone(startup.news_since("jv4.4.2", "jv4.4.1", s))  # an older checkout
        self.assertEqual(startup.news_since("jv4.3.4", "jv4.4.1", {"jv4.4.1": "- b"}),
                         "jv4.4.1:\n- b")  # a version without a section
        self.assertIsNone(startup.news_since("jv4.3.4", "jv4.4.0", {}))
        self.assertIsNone(startup.news_since("jv4.3.4", None, s))

    def test_repo_whats_new_covers_current_version(self):
        """Every release bumps VERSION and adds its WHATS_NEW.md section."""
        version = startup.read_version()
        self.assertIsNotNone(version)
        self.assertIn(version, startup.whats_new())


if __name__ == "__main__":
    unittest.main()
