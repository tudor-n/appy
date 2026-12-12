"""The look and apps tools in tools.py: schemas, setters, and the forced routes."""
import json
import unittest
from unittest import mock

import tools


class FakeLook:
    def __init__(self):
        self.calls, self.last_at = [], "screen"

    def look(self, at="screen"):
        self.calls.append(at)
        return json.dumps({"looked_at": at})


class FakeIndex:
    def confident(self, name):
        return name.lower().removeprefix("the ") in ("slicer", "firefox", "bambu studio", "terminal")


class FakeApps:
    watching = True

    def __init__(self, open_now=("bambu studio",)):
        self.index, self.open_now, self.calls = FakeIndex(), open_now, []

    def is_open(self, name, strong=False):
        self.strong = strong
        return name.lower().removeprefix("the ") in self.open_now

    def run(self, action="", name=""):
        self.calls.append((action, name))
        return json.dumps({"ok": True})


class DJ:
    def __init__(self, state="closed"):
        self.state = state

    def riff_state(self):
        return self.state


class ScreenToolTests(unittest.TestCase):
    def setUp(self):
        self.look, self.apps = FakeLook(), FakeApps()
        tools.set_look(self.look)
        tools.set_apps(self.apps)

    def tearDown(self):
        tools.new_turn("")
        tools.new_turn("")
        tools.set_look(None)
        tools.set_apps(None)
        tools.set_dj(None)

    def forced(self, text, recent=frozenset()):
        call = tools.forced_call(text, recent)
        return (call.name, call.fallback_args) if call else None

    def test_the_tools(self):
        self.assertEqual(json.loads(tools.run_tool("look", '{"at": "window"}')), {"looked_at": "window"})
        tools.run_tool("apps", '{"action": "open", "name": "firefox"}')
        self.assertEqual(self.apps.calls, [("open", "firefox")])
        tools.set_look(None)
        tools.set_apps(None)
        self.assertIn("error", json.loads(tools.look()))
        self.assertIn("error", json.loads(tools.apps("list")))

    def test_schemas_are_short(self):
        for schema in tools.LOOK_TOOL_SCHEMAS + tools.APPS_TOOL_SCHEMAS:
            self.assertLess(len(json.dumps(schema)), 400, schema["function"]["name"])
            self.assertIn(schema["function"]["name"], tools.TOOL_MAP)

    def test_look_phrasings(self):
        for said, at in (("look at this", "screen"), ("Look at this!", "screen"),
                         ("Appy, take a look", "screen"), ("hey, have a look at this", "screen"),
                         ("check this out", "screen"), ("check out my screen", "screen"),
                         ("what do you think of this?", "screen"), ("what's on my screen?", "screen"),
                         ("can you see my screen", "screen"), ("what am I looking at", "screen"),
                         ("look at this, the build failed again", "screen"),
                         ("could you look at my screen please", "screen"),
                         ("look at this window", "window"), ("take a look at this window", "window"),
                         ("look at both screens", "screens"), ("look at my screens", "screens"),
                         ("can you see this?", "screen"), ("look at this, what's wrong?", "screen"),
                         ("take a look at my screen please", "screen"), ("look at this error", "screen"),
                         ("check out this design!", "screen")):
            self.assertEqual(self.forced(said), ("look", {"at": at}), said)

    def test_not_a_look(self):
        for said in ("I'm looking at this bug", "don't look", "no need to look at it",
                     "check this song out", "what do you think of this song",
                     "look at this song", "I'll look at it later", "what's the weather looking like",
                     "what do you think of this idea for the arm",
                     # review finding 3: later, or not the screen
                     "look at it later", "okay look at it tomorrow", "take a look at it tomorrow",
                     "check this out later", "look at that, it's snowing", "look at this tonight",
                     "have a look at it in a bit", "check it out, maybe tomorrow",
                     "look at that, it's raining outside", "look at this error later"):
            call = self.forced(said)
            self.assertNotEqual(call and call[0], "look", said)

    def test_what_do_you_think_while_music_plays_is_left_to_the_model(self):
        tools.set_dj(DJ("playing"))
        self.assertIsNone(self.forced("what do you think of this?"))
        self.assertEqual(self.forced("look at this"), ("look", {"at": "screen"}))

    def turn(self, said, *called):
        """A turn: Tudor says `said`, then the tools `called` run."""
        tools.new_turn(said)
        fakes = {name: (lambda **args: "{}") for name in called if name != "look"}
        with mock.patch.dict(tools.TOOL_MAP, fakes):
            for name in called:
                tools.run_tool(name, "{}")

    def again(self, said):
        tools.new_turn(said)
        return self.forced(said, frozenset({"look"}))

    def test_look_again(self):
        self.look.last_at = "window"
        self.turn("look at this window", "look")
        self.assertEqual(self.again("look again"), ("look", {"at": "window"}))
        self.turn("look at this window", "look")
        self.assertEqual(self.again("and now?"), ("look", {"at": "window"}))
        self.turn("look at this window", "look")
        self.assertIsNone(self.again("what was the error again?"))
        self.turn("hi")
        self.assertIsNone(self.forced("and now?"))

    # Review finding 4: "look" anywhere in the last 3 turns made any "again"/"now" a look
    def test_again_only_right_after_a_look(self):
        self.turn("look at this", "look")
        self.turn("and the weather?", "get_weather")
        for said in ("try again", "again", "now", "and now?", "look again", "what about this one"):
            self.turn("look at this", "look")
            self.turn("and the weather?", "get_weather")
            self.assertIsNone(self.again(said), said)
        self.turn("look at this", "look")
        self.turn("thanks")  # a turn without the look in between
        self.assertIsNone(self.again("now"))

    def test_bare_again_only_after_just_a_look(self):
        for said in ("try again", "again", "now", "and now?"):
            self.turn("weather and then look at this", "get_weather", "look")
            self.assertIsNone(self.again(said), said)
        # the look last, after something else: "look again" and "what about this one" still count
        for said in ("look again", "what about this one"):
            self.turn("weather and then look at this", "get_weather", "look")
            self.assertEqual(self.again(said), ("look", {"at": "screen"}), said)
        for said in ("try again", "again", "now", "and now?", "what about now"):
            self.turn("look at this", "look")
            self.assertEqual(self.again(said), ("look", {"at": "screen"}), said)

    def test_off_means_no_route(self):
        tools.set_look(None)
        tools.set_apps(None)
        self.assertIsNone(self.forced("look at this"))
        self.assertIsNone(self.forced("open the slicer"))

    def test_apps_phrasings(self):
        self.assertEqual(self.forced("open the slicer"), ("apps", {"action": "open", "name": "the slicer"}))
        self.assertEqual(self.forced("can you launch firefox please"), ("apps", {"action": "open", "name": "firefox"}))
        self.assertEqual(self.forced("fire up bambu studio"), ("apps", {"action": "open", "name": "bambu studio"}))
        self.assertEqual(self.forced("close bambu studio"), ("apps", {"action": "close", "name": "bambu studio"}))
        self.assertTrue(self.apps.strong)  # only a sure name is closed by the route
        self.assertEqual(self.forced("quit the slicer"), None)  # not open
        self.assertEqual(self.forced("what apps are open?"), ("apps", {"action": "list"}))
        self.assertEqual(self.forced("what's open"), ("apps", {"action": "list"}))

    def test_more_list_phrasings(self):
        # live, 12 Dec (mock main): "what apps have I got open?" wasn't routed; Gemma wrote
        # "apps list" as text and the turn ended in "lost my train of thought"
        for said in ("what apps have I got open?", "what apps have i got running",
                     "which apps are open?", "what windows have I got open", "what've I got open?",
                     "what have I got open on the laptop?", "what programs are running right now"):
            self.assertEqual(self.forced(said), ("apps", {"action": "list"}), said)
        for said in ("what have I got on today?", "what apps should I get for the arm?",
                     "which apps do you like?"):
            call = self.forced(said)
            self.assertNotEqual(call and call[0], "apps", said)

    def test_no_look_when_he_talks_about_the_music(self):
        # live, 12 Dec (mock main): "check out this song, it's sick" -> Gemma called look, 2 of 2
        for said in ("check out this song, it's sick", "listen to this track", "this tune slaps",
                     "what do you think of this album?"):
            tools.new_turn(said)
            self.assertIn("error", json.loads(tools.run_tool("look", "{}")), said)
        self.assertEqual(self.look.calls, [])
        for said in ("what's this song on my screen?", "look at this playlist I made",
                     "what do you make of what's on my screen?", "check this out"):
            tools.new_turn(said)
            self.assertNotIn("error", json.loads(tools.run_tool("look", "{}")), said)
        self.assertEqual(len(self.look.calls), 4)

    def test_no_look_when_he_means_the_robot(self):
        # QA 12 Dec (mock main, real Gemma): "look at Dummy" and "take a look at the arm" took a
        # screenshot 6 of 6, and the reply described Dummy from it
        for said in ("look at Dummy", "take a look at the arm, does it look straight to you?",
                     "look at the robot arm", "can you look at fifi"):
            tools.new_turn(said)
            self.assertIn("error", json.loads(tools.run_tool("look", "{}")), said)
            call = self.forced(said)
            self.assertNotEqual(call and call[0], "look", said)
        self.assertEqual(self.look.calls, [])
        for said in ("look at Dummy's app on my screen", "look at this window, Dummy's page is weird",
                     "look at this"):
            tools.new_turn(said)
            self.assertNotIn("error", json.loads(tools.run_tool("look", "{}")), said)
        self.assertEqual(len(self.look.calls), 3)

    def test_not_apps(self):
        for said in ("start a timer", "open a can of worms", "close it", "close the card",
                     "open the window", "run the tests"):
            call = self.forced(said)
            self.assertNotEqual(call and call[0], "apps", said)


if __name__ == "__main__":
    unittest.main()
