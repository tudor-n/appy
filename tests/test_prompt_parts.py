"""prompt_parts.py: what changes between launches stays out of the fixed part."""
import unittest

from memory_client import MEMORY_RULES
from prompt_parts import build, facts_last, tool_order

A = dict(context={"core": "Likes tea.", "index": "x | X"}, version_line="You're v1.", projects="Projects: a")
B = dict(context={"core": "Likes coffee.", "index": ""}, version_line="You're v2.", projects="Projects: a, b")


def made(**kw):
    return build("BASE", memory_on=kw.pop("memory_on", True), self_block="SELF", extra="EXTRA", **kw)


class PartsTests(unittest.TestCase):
    def test_the_fixed_part_ignores_memory_version_and_projects(self):
        a, b = made(**A), made(**B)
        self.assertEqual(a.fixed, b.fixed)
        self.assertNotEqual(a.facts, b.facts)
        self.assertEqual(a.fingerprint()[0], b.fingerprint()[0])
        self.assertNotEqual(a.fingerprint()[1], b.fingerprint()[1])

    def test_the_fixed_part_is_the_same_with_the_mac_away(self):
        away = made(context=None, version_line="You're v1.")
        self.assertEqual(away.fixed, made(**A).fixed)
        self.assertEqual(away.facts, "You're v1.\n\nSELF")
        self.assertIn(MEMORY_RULES, away.fixed)
        self.assertNotIn(MEMORY_RULES, made(context=None, memory_on=False).fixed)

    def test_nothing_is_lost(self):
        p = made(**A, changing="WHY")
        self.assertLess(p.facts.index("x | X"), p.facts.index("SELF"))  # over what an old note says
        for text in ("Likes tea.", "x | X", "You're v1.", "SELF", "Projects: a", "WHY"):
            self.assertIn(text, p.facts)
            self.assertNotIn(text, p.fixed)
        for text in ("BASE", "EXTRA", MEMORY_RULES):
            self.assertIn(text, p.fixed)

    def test_the_off_switch_is_the_prompt_from_before(self):
        p = made(**A, changing="WHY", last=False)
        self.assertEqual(p.fixed, "BASE\n\n[Long-term memory]\nLikes tea.\n\n[Notes you can read]\nx | X\n\n"
                         f"{MEMORY_RULES}\n\nYou're v1.\n\nSELF\n\nEXTRA\n\nProjects: a\n\nWHY")
        self.assertEqual(p.facts, "")
        self.assertEqual((facts_last({}), facts_last({"APPY_FACTS_LAST": "0"})), (True, False))

    def test_varying_tools_come_last(self):
        self.assertEqual(tool_order([1, 2], [3]), [1, 2, 3])
