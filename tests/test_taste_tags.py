"""Vibe tags: the model labels each artist once, in batches, and the answers are cached."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from taste.llm import JsonLLM, LLMError
from taste.tags import VIBES, ArtistTags


class FakeLLM:
    """Answers each batch from `answers` (name -> (vibes, genres)); records prompts."""

    def __init__(self, answers=None, fail_calls=()):
        self.answers = answers or {}
        self.fail_calls = set(fail_calls)
        self.prompts = []
        self.schemas = []
        self.echo = {}  # asked name -> the spelling the model hands back

    def complete_json(self, prompt, schema):
        self.prompts.append(prompt)
        self.schemas.append(schema)
        if len(self.prompts) in self.fail_calls:
            raise LLMError("boom")
        asked = [n for n in self.answers if f"- {n}\n" in prompt + "\n"]
        echo = self.echo
        return {"artists": [{"name": echo.get(n, n), "vibes": self.answers[n][0],
                             "genres": self.answers[n][1]} for n in asked]}


class FakeLibrary:
    def __init__(self, names):
        self.names = names

    def artists(self):
        return list(self.names)


class TagTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "tags.json"

    def tags(self, llm, library=None):
        return ArtistTags(self.path, llm=llm, library=library)

    def test_tags_in_batches_and_caches(self):
        names = [f"Band {i}" for i in range(5)]
        llm = FakeLLM({n: (["heavy", "dark"], ["metal"]) for n in names})
        t = self.tags(llm)
        self.assertEqual(t.tag_missing(names, batch=2), 5)
        self.assertEqual(len(llm.prompts), 3)  # 2 + 2 + 1
        self.assertEqual(t.vibes("band 3"), {"heavy", "dark"})  # case-insensitive
        self.assertEqual(t.genres("Band 3"), {"metal"})
        again = self.tags(FakeLLM())  # a fresh process reads the cache
        self.assertEqual(again.vibes("Band 0"), {"heavy", "dark"})
        self.assertEqual(json.loads(self.path.read_text()).keys(), {"band 0", "band 1", "band 2", "band 3", "band 4"})

    def test_only_new_artists_are_tagged(self):
        llm = FakeLLM({"Sade": (["smooth"], ["soul"]), "Plini": (["focus"], ["prog"])})
        t = self.tags(llm)
        t.tag_missing(["Sade"])
        t.tag_missing(["Sade", "Plini"])
        self.assertEqual(len(llm.prompts), 2)
        self.assertNotIn("Sade", llm.prompts[1])
        self.assertIn("Plini", llm.prompts[1])
        t.tag_missing(["Sade", "Plini"])
        self.assertEqual(len(llm.prompts), 2)

    def test_unknown_vibes_dropped(self):
        llm = FakeLLM({"Anri": ([" Chill ", "winter", "NOSTALGIC"], [" City Pop ", "j-pop", "extra"])})
        t = self.tags(llm)
        t.tag_missing(["Anri"])
        self.assertEqual(t.vibes("Anri"), {"chill", "nostalgic"})
        self.assertEqual(t.genres("Anri"), {"city pop", "j-pop"})  # at most 2, lowercased

    def test_bad_batch_retried_then_skipped(self):
        llm = FakeLLM({"A": (["chill"], []), "B": (["sad"], [])}, fail_calls={1})
        t = self.tags(llm)
        self.assertEqual(t.tag_missing(["A", "B"]), 2)  # retry worked
        self.assertEqual(len(llm.prompts), 2)

        llm = FakeLLM({"C": (["chill"], []), "D": (["sad"], [])}, fail_calls={1, 2})
        t = self.tags(llm)
        self.assertEqual(t.tag_missing(["C", "D"], batch=1), 1)  # C skipped, D tagged
        self.assertEqual(t.vibes("C"), set())
        self.assertEqual(t.vibes("D"), {"sad"})
        self.assertEqual(t.tag_missing(["C", "D"], batch=1), 1)  # C is tried again next time

    def test_ready_threshold(self):
        names = [f"A{i}" for i in range(10)]
        t = self.tags(FakeLLM({n: (["chill"], []) for n in names}), FakeLibrary(names))
        self.assertFalse(t.ready)
        t.tag_missing(names[:7])
        self.assertFalse(t.ready)
        t.tag_missing(names[7:8])
        self.assertTrue(t.ready)  # 8 of 10

    def test_schema_limits_vibes_to_the_fixed_list(self):
        llm = FakeLLM({"Sade": (["smooth"], [])})
        self.tags(llm).tag_missing(["Sade"])
        item = llm.schemas[0]["properties"]["artists"]["items"]
        self.assertEqual(item["properties"]["vibes"]["items"]["enum"], list(VIBES))
        for v in VIBES:
            self.assertIn(v, llm.prompts[0])

    def test_schema_forces_one_entry_per_asked_artist(self):
        llm = FakeLLM({"Sade": (["smooth"], []), "Plini": (["focus"], [])})
        self.tags(llm).tag_missing(["Sade", "Plini"])
        artists = llm.schemas[0]["properties"]["artists"]
        self.assertEqual((artists["minItems"], artists["maxItems"]), (2, 2))
        self.assertEqual(artists["items"]["properties"]["name"]["enum"], ["Sade", "Plini"])

    def test_echoed_name_without_accents_still_matches(self):
        llm = FakeLLM({"Beyoncé": (["party"], []), "Motörhead": (["heavy"], [])})
        llm.echo = {"Beyoncé": "Beyonce", "Motörhead": "  MOTORHEAD "}
        t = self.tags(llm)
        self.assertEqual(t.tag_missing(["Beyoncé", "Motörhead"]), 2)
        self.assertEqual(t.vibes("Beyoncé"), {"party"})
        self.assertEqual(t.missing(["Beyoncé", "Motörhead"]), [])

    def test_empty_vibes_are_not_cached(self):
        llm = FakeLLM({"Anri": (["winter"], ["pop"]), "Sade": (["smooth"], [])})
        t = self.tags(llm)
        self.assertEqual(t.tag_missing(["Anri", "Sade"]), 1)
        self.assertEqual(t.missing(["Anri", "Sade"]), ["Anri"])

    def test_stops_after_two_failed_batches_in_a_row(self):
        llm = FakeLLM({}, fail_calls=set(range(1, 100)))
        t = self.tags(llm)
        self.assertEqual(t.tag_missing([f"B{i}" for i in range(10)], batch=1), 0)
        self.assertEqual(len(llm.prompts), 4)  # two batches, each tried twice

    def test_a_good_batch_resets_the_failure_count(self):
        llm = FakeLLM({"B": (["sad"], []), "D": (["chill"], [])})  # A, C, E get no answer
        t = self.tags(llm)
        self.assertEqual(t.tag_missing(["A", "B", "C", "D", "E"], batch=1), 2)
        self.assertEqual(len(llm.prompts), 8)  # never two failures in a row: no early stop

    def test_corrupt_cache_is_ignored(self):
        self.path.write_text("{nope")
        self.assertEqual(self.tags(FakeLLM()).vibes("Sade"), set())


class JsonLLMTests(unittest.TestCase):
    def client(self, content=None, error=None):
        calls = []

        def create(**kw):
            calls.append(kw)
            if error:
                raise error
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])

        c = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        return c, calls

    def test_sends_schema_and_parses(self):
        c, calls = self.client('{"a": 1}')
        self.assertEqual(JsonLLM(c, "m").complete_json("hi", {"type": "object"}), {"a": 1})
        kw = calls[0]
        self.assertEqual(kw["temperature"], 0.1)
        self.assertEqual(kw["reasoning_effort"], "none")
        self.assertEqual(kw["response_format"]["json_schema"]["strict"], True)
        self.assertEqual(kw["messages"], [{"role": "user", "content": "hi"}])

    def test_an_image_goes_with_the_prompt(self):
        c, calls = self.client('{"a": 1}')
        JsonLLM(c, "m").complete_json("read it", {"type": "object"}, timeout=60, images=[b"x"])
        content = calls[0]["messages"][0]["content"]
        self.assertEqual(content[0], {"type": "text", "text": "read it"})
        self.assertEqual(content[1], {"type": "image_url",
                                      "image_url": {"url": "data:image/jpeg;base64,eA=="}})
        self.assertEqual(calls[0]["timeout"], 60)

    def test_truncated_reply_is_an_error(self):
        c, _ = self.client('{"artists": [')
        c.chat.completions.create = lambda **kw: SimpleNamespace(choices=[SimpleNamespace(
            finish_reason="length", message=SimpleNamespace(content='{"a": 1}'))])
        with self.assertRaises(LLMError):
            JsonLLM(c, "m").complete_json("hi", {})
        from taste.llm import LLMCutOff
        with self.assertRaises(LLMCutOff) as caught:
            JsonLLM(c, "m").complete_json("hi", {})
        self.assertIn("cut off at max_tokens", str(caught.exception))

    def test_failures_become_llm_error(self):
        for kw in ({"content": "not json"}, {"content": "[1]"}, {"content": None},
                   {"error": OSError("down")}):
            c, _ = self.client(**kw)
            with self.assertRaises(LLMError):
                JsonLLM(c, "m").complete_json("hi", {})


if __name__ == "__main__":
    unittest.main()
