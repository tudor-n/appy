import json
import unittest

from desk_attach import SpecAttacher
from note_attach import combine

PROJECTS = [{"slug": "dummy", "title": "Dummy arm"}, {"slug": "lumen", "title": "Lumen"},
            {"slug": "empty", "title": "Empty one"}]
SPECS = {"dummy": "# Dummy arm\n- wrist is a 20kg servo\n", "lumen": "# Lumen\n",
         "empty": ""}


class FakeClient:
    def __init__(self):
        self.specs = dict(SPECS)

    def read(self, slug, part):
        assert part == "spec"
        return json.dumps({"text": self.specs[slug]})


class FakeView:
    def __init__(self):
        self.client = FakeClient()
        self.list = list(PROJECTS)

    def projects(self):
        return list(self.list)


class SpecAttacherTests(unittest.TestCase):
    def setUp(self):
        self.view = FakeView()
        self.att = SpecAttacher(self.view)

    def test_attaches_once(self):
        block, slugs = self.att.attach("how's dummy's wrist?")
        self.assertEqual(slugs, ["dummy"])
        self.assertTrue(block.startswith(
            "[From the project notes (already read for you): spec 'dummy':\n# Dummy arm"))
        self.assertTrue(block.endswith("]"))
        self.assertEqual(self.att.attach("and dummy again?"), ("", []))

    def test_changed_attaches_again(self):
        self.att.attach("dummy?")
        self.att.changed("dummy")
        self.assertEqual(self.att.attach("dummy?")[1], ["dummy"])

    def test_release_attaches_again(self):
        _, slugs = self.att.attach("dummy?")
        self.att.release(slugs)
        self.assertEqual(self.att.attach("dummy?")[1], ["dummy"])

    def test_title_only_or_empty_spec_attaches_nothing(self):
        self.assertEqual(self.att.attach("lumen and empty?"), ("", []))

    def test_unrelated_message(self):
        self.assertEqual(self.att.attach("what's the weather"), ("", []))

    def test_long_spec_is_cut_at_a_line(self):
        self.view.client.specs["dummy"] = "\n".join(f"- line {i} " + "x" * 40 for i in range(100))
        block, _ = self.att.attach("dummy")
        body = block.split("spec 'dummy':\n", 1)[1][:-1]
        self.assertLessEqual(len(body), 1920)
        self.assertTrue(body.endswith("\n(more: desk read)"))
        self.assertTrue(body.splitlines()[-2].endswith("x" * 40))

    def test_refresh_picks_up_new_projects(self):
        self.view.list.append({"slug": "newone", "title": "Newone"})
        self.view.client.specs["newone"] = "# Newone\n- a fact\n"
        self.assertEqual(self.att.attach("newone?"), ("", []))
        self.att.refresh()
        self.assertEqual(self.att.attach("newone?")[1], ["newone"])


class Fake:
    def __init__(self, word):
        self.word, self.released = word, []

    def attach(self, text):
        return (f"[{self.word}]", [self.word])

    def release(self, ids):
        self.released.append(ids)

    def refresh(self):
        pass


class CombineTests(unittest.TestCase):
    def test_joins_and_releases_both(self):
        a, b = Fake("a"), Fake("b")
        both = combine(a, None, b)
        block, ids = both.attach("x")
        self.assertEqual(block, "[a]\n\n[b]")
        both.release(ids)
        self.assertEqual((a.released, b.released), ([["a"]], [["b"]]))

    def test_none_handling(self):
        a = Fake("a")
        self.assertIsNone(combine(None, None))
        self.assertIs(combine(None, a), a)


if __name__ == "__main__":
    unittest.main()
