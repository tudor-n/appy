import json
import unittest

import tools
from agent import Agent
from memory_client import system_prompt
from tests.fakes import FakeClient, FakeSpeaker, FakeUi, completion


class StubMemory:
    def __init__(self):
        self.calls = []

    def read(self, slug):
        self.calls.append(("read", slug))
        return json.dumps({"slug": slug, "text": "- a"})

    def remember(self, text, slug=None):
        self.calls.append(("remember", text, slug))
        return json.dumps({"slug": slug or "core", "line": f"- {text}", "commit": "abc"})

    def forget(self, slug, text):
        self.calls.append(("forget", slug, text))
        return json.dumps({"slug": slug, "line": f"- {text}", "commit": "def"})


class MemoryToolTests(unittest.TestCase):
    def tearDown(self):
        tools.set_memory(None)

    def test_tool_names_with_memory(self):
        names = [t["function"]["name"] for t in tools.TOOL_SCHEMAS + tools.MEMORY_TOOL_SCHEMAS]
        self.assertEqual(names, ["get_weather", "set_mode", "play_music", "music_control",
                                 "music_dislike", "music_playlist", "memory_read", "memory_remember", "memory_forget"])
        required = {t["function"]["name"]: t["function"]["parameters"]["required"]
                    for t in tools.MEMORY_TOOL_SCHEMAS}
        self.assertEqual(required, {"memory_read": ["slug"], "memory_remember": ["text"],
                                    "memory_forget": ["slug", "text"]})

    def test_run_tool_routes_to_memory(self):
        stub = StubMemory()
        tools.set_memory(stub)
        tools.run_tool("memory_remember", '{"text":"x"}')
        tools.run_tool("memory_remember", '{"text":"y","slug":"lab"}')
        tools.run_tool("memory_read", '{"slug":"lab"}')
        tools.run_tool("memory_forget", '{"slug":"core","text":"x"}')
        self.assertEqual(stub.calls, [("remember", "x", None), ("remember", "y", "lab"),
                                      ("read", "lab"), ("forget", "core", "x")])

    def test_memory_tools_without_client(self):
        tools.set_memory(None)
        for name, args in (("memory_read", '{"slug":"a"}'), ("memory_remember", '{"text":"a"}'),
                           ("memory_forget", '{"slug":"a","text":"b"}')):
            self.assertEqual(json.loads(tools.run_tool(name, args)),
                             {"error": "long-term memory isn't set up"})

    def test_memory_tools_are_not_stale(self):
        self.assertFalse(tools.STALE_TOOLS & {"memory_read", "memory_remember", "memory_forget"})

    def test_preheat_uses_final_prompt(self):
        prompt = system_prompt("BASE", {"core": "- a", "index": "x | X | g | 2026-11-26"})
        client = FakeClient([completion("")])
        agent = Agent(client, model="m", temperature=0.4, system_prompt=prompt,
                      speaker=FakeSpeaker(), ui=FakeUi(), status=None,
                      tools=tools.TOOL_SCHEMAS + tools.MEMORY_TOOL_SCHEMAS)
        agent.preheat()
        self.assertEqual(client.calls[0]["messages"][0]["content"], prompt)
        self.assertIn("[Long-term memory]\n- a", prompt)
        self.assertEqual(len(client.calls[0]["tools"]), 9)


class ForcedForgetTests(unittest.TestCase):
    """Gemma says "I've wiped that" without calling memory_forget (live check: 0/9 runs;
    forced 9/9), so a clear request to forget forces the call, like weather does."""

    def setUp(self):
        tools.set_memory(StubMemory())

    def tearDown(self):
        tools.set_memory(None)

    def test_forget_requests_force_memory_forget(self):
        cases = {
            "forget that I live in Sibiu": "I live in Sibiu",
            "Please forget my PSU is a Riden.": "my PSU is a Riden",
            "stop remembering my address": "my address",
            "Appy, forget that I live in Sibiu": "I live in Sibiu",
            "okay, can you forget my old address please": "my old address",
            "I want you to forget my phone number": "my phone number",
            "forget about my old printer": "my old printer",
            "forget that I hate rain": "I hate rain",  # beats the weather word
        }
        for text, what in cases.items():
            with self.subTest(text=text):
                self.assertEqual(tools.forced_call(text, frozenset()),
                                 tools.ForcedCall("memory_forget", {"slug": "core", "text": what}))

    def test_other_uses_of_forget_are_left_alone(self):
        for text in ("don't forget to buy milk", "Don't forget that I'm out tomorrow",
                     "forget it", "never mind, forget about it", "forget that, tell me a joke",
                     "forget that", "I forgot my keys", "I keep forgetting things",
                     # review: everyday sentences that only mention forgetting
                     "I don't remember the name of that film", "I always forget my keys",
                     "I tend to forget names", "Did I forget anything?",
                     "never forget the dentist on friday", "Let's not forget the meeting",
                     "you can't forget the milk", "I'll never forget that trip to Rome",
                     "I no longer remember my wifi password", "Don’t forget to buy milk",
                     "don't  forget the milk", "I do not remember that at all"):
            with self.subTest(text=text):
                self.assertIsNone(tools.forced_call(text, frozenset()))

    def test_no_forced_forget_without_memory(self):
        tools.set_memory(None)  # memory_forget isn't offered then: forcing would pick weather
        self.assertIsNone(tools.forced_call("forget that I live in Sibiu", frozenset()))

    def test_weather_is_still_forced(self):
        self.assertEqual(tools.forced_call("what's the weather?", frozenset()).name, "get_weather")


if __name__ == "__main__":
    unittest.main()


class ForcedRememberTests(unittest.TestCase):
    """In focus mode Gemma answered "I've saved the UI bug to my memory." three times
    without calling memory_remember (seen live, 29 Nov), and each false claim in the
    history made the next one likelier. So a clear request to remember forces the call."""

    def setUp(self):
        tools.set_memory(StubMemory())

    def tearDown(self):
        tools.set_memory(None)

    def test_remember_with_the_fact_falls_back_to_it(self):
        cases = {
            "remember that my bench PSU is a Riden RD6024": "my bench PSU is a Riden RD6024",
            "Appy, remember my girlfriend's name is Alexandra.": "my girlfriend's name is Alexandra",
            "can you please remember that I use KiCad 9": "I use KiCad 9",
            "note that the printer nozzle is 0.4": "the printer nozzle is 0.4",
        }
        for text, what in cases.items():
            with self.subTest(text=text):
                self.assertEqual(tools.forced_call(text, frozenset()),
                                 tools.ForcedCall("memory_remember", {"text": what}))

    def test_remember_it_leaves_the_fact_to_the_model(self):
        # What to save is in the conversation, not the message: no fallback to make up
        for text in ("remember it", "note that please", "save that to memory", "write that down",
                     "add it to memory", "add that to your memory, i'll look into it",
                     "can you save that to your memory?", "make a note of that",
                     "i have to fix a bug on your input UI field, note that please.",
                     "BTW, the fume extractor is broken. Remember that!"):
            with self.subTest(text=text):
                self.assertEqual(tools.forced_call(text, frozenset()),
                                 tools.ForcedCall("memory_remember", None))

    def test_other_uses_of_remember_are_left_alone(self):
        for text in ("I don't remember the name of that film", "do you remember my PSU?",
                     "remember when Fifi drove off the desk?", "remember that time we fried the ESP32",
                     "I can't remember", "note to self: buy solder", "save the file first",
                     "I saved it on my desktop", "did you note down the UI bug?",
                     "what do you remember about Fifi?",
                     # review: questions and reminders aren't facts to save
                     "Remember what I told you about the PSU?", "Can you remember what my GPU is?",
                     "remember how we fixed the I2C bug?", "Remember the Kenny Loggins song?",
                     "Remember Footloose", "Remember me?", "remember remember",
                     "remember to buy milk", "remember the Kenny Loggins song",
                     # review: "save it" is about songs and files more often than memory
                     "this song is great, save it", "open the file and save it",
                     "should I commit this and save it?", "yeah, save it",
                     "Add that to the playlist, save it"):
            with self.subTest(text=text):
                forced = tools.forced_call(text, frozenset())
                self.assertFalse(forced and forced.name == "memory_remember", forced)

    def test_no_forced_remember_without_memory(self):
        tools.set_memory(None)
        self.assertIsNone(tools.forced_call("remember that I use KiCad 9", frozenset()))


class ForcedModeTests(unittest.TestCase):
    """In focus mode, "chillax" got "Mode switched to banter." and "relax bud, you're still
    hanging on focused" got "I'm back in banter mode now.", with no set_mode call (seen
    live, 29 Nov; the second one replayed against the model: 0/4 calls)."""

    def tearDown(self):
        tools.reset_mode()

    def forced(self, text):
        return tools.forced_call(text, frozenset())

    def test_switch_to_banter_from_focus(self):
        tools.set_mode("focus")
        for text in ("chillax", "relax.", "relax bud, you're still hanging on focused",
                     "nope. go to banter mode", "ok we're done", "chill out bud", "at ease",
                     "back to banter please", "switch to banter mode", "Appy, relax",
                     "loosen up"):
            with self.subTest(text=text):
                self.assertEqual(self.forced(text), tools.ForcedCall("set_mode", {"mode": "banter"}))

    def test_questions_asking_to_switch(self):
        # Whisper ends most "can you" requests with a question mark
        tools.set_mode("focus")
        self.assertEqual(self.forced("Can you go back to normal mode?"),
                         tools.ForcedCall("set_mode", {"mode": "banter"}))
        tools.set_mode("banter")
        self.assertEqual(self.forced("Could you switch to focus mode?"),
                         tools.ForcedCall("set_mode", {"mode": "focus"}))

    def test_a_clause_after_the_switch_that_needs_its_own_tool_wins(self):
        # Only one tool is offered in a forced round: the music must not be lost
        from tests.test_misc import StateDJ
        tools.set_dj(StateDJ("closed"))
        try:
            tools.set_mode("focus")
            forced = self.forced("chill, play some lofi")
            self.assertEqual(forced.name, "play_music")
        finally:
            tools.set_dj(None)

    def test_switch_to_focus_from_banter(self):
        for text in ("focus", "Focus.", "focus up", "lock in", "lock in bud", "focus mode",
                     "go to focus mode", "ok, focus mode please", "let's lock in"):
            with self.subTest(text=text):
                self.assertEqual(self.forced(text), tools.ForcedCall("set_mode", {"mode": "focus"}))

    def test_no_switch_to_the_current_mode_or_from_ordinary_talk(self):
        for text in ("relax", "chill out bud"):  # already in banter
            with self.subTest(text=text):
                self.assertIsNone(self.forced(text))
        tools.set_mode("focus")
        self.assertIsNone(self.forced("So we're done, right?"))  # review: a question, not a switch
        self.assertIsNone(self.forced("we're done with the wiring, what's next"))
        tools.set_mode("banter")
        for text in ("I need to focus on the battery test", "focus on Fifi's sensors first",
                     "the camera won't focus", "I can't relax with this deadline",
                     "how do I lock in the servo position?", "I'm done with the wiring"):
            with self.subTest(text=text):
                forced = self.forced(text)
                self.assertFalse(forced and forced.name == "set_mode", forced)
        tools.set_mode("focus")
        self.assertIsNone(self.forced("focus up"))  # already focused
