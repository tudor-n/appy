import json
import subprocess
import unittest

import tools
from led_strip import LedStrip
from tests.fakes import capture_stdout, text_chunk
from tests.test_agent import make_agent, run_quietly

INFO = {"name": "led", "location": "lab", "default_white": "pure",
        "whites": ["warm", "soft", "neutral", "cool", "pure"],
        "colors": ["red", "green", "blue"], "kelvin_range": [2700, 6500]}
STATE = {"on": True, "mode": "white", "brightness": 100, "white": "pure", "kelvin": 6500}


class FakeCLI:
    """Stands in for `strip --json light ...`: records each call, answers from a script."""

    def __init__(self, answers=None):
        self.calls = []
        self.answers = {"info": (0, json.dumps(INFO), ""), **(answers or {})}

    def __call__(self, argv, **kwargs):
        self.calls.append(argv)
        sub = argv[3]  # [command, "--json", "light", sub, ...]
        code, out, err = self.answers.get(sub, (0, json.dumps(STATE), ""))
        if isinstance(code, Exception):
            raise code
        return subprocess.CompletedProcess(argv, code, out, err)


def make(cli=None, env="/opt/strip"):
    cli = cli or FakeCLI()
    return LedStrip.from_env({"POWER_STRIP_CMD": env}, run=cli), cli


class LedStripTest(unittest.TestCase):
    def setUp(self):
        self.out = capture_stdout(self)

    def test_off_without_command(self):
        self.assertIsNone(LedStrip.from_env({}, run=FakeCLI()))
        self.assertIn("POWER_STRIP_CMD not set", self.out.getvalue())

    def test_off_when_cli_has_no_light(self):
        cli = FakeCLI({"info": (1, "", "error: No [light] section in config.toml")})
        self.assertIsNone(LedStrip.from_env({"POWER_STRIP_CMD": "/opt/strip"}, run=cli))
        self.assertIn("No [light] section", self.out.getvalue())

    def test_startup_reads_choices_without_network_commands(self):
        led, cli = make()
        self.assertEqual(cli.calls, [["/opt/strip", "--json", "light", "info"]])
        self.assertEqual(led.whites, INFO["whites"])

    def test_plain_on_sends_bare_on(self):
        led, cli = make()
        self.assertEqual(json.loads(led.set(on=True)), STATE)
        self.assertEqual(cli.calls[-1], ["/opt/strip", "--json", "light", "on"])

    def test_off(self):
        led, cli = make()
        led.set(on=False, color="red")
        self.assertEqual(cli.calls[-1][2:], ["light", "off"])

    def test_colour_and_brightness(self):
        led, cli = make()
        led.set(color="#40e0d0", brightness=30)
        self.assertEqual(cli.calls[-1][2:], ["light", "on", "--color", "#40e0d0", "--brightness", "30"])

    def test_white_alone_and_string_booleans(self):
        led, cli = make()
        led.set(on="true", white="warm")
        self.assertEqual(cli.calls[-1][2:], ["light", "on", "--white", "warm"])
        led.set(on="off")
        self.assertEqual(cli.calls[-1][2:], ["light", "off"])

    def test_brightness_alone(self):
        led, cli = make()
        led.set(brightness=20)
        self.assertEqual(cli.calls[-1][2:], ["light", "on", "--brightness", "20"])

    def test_nothing_to_change(self):
        led, cli = make()
        self.assertIn("Nothing to change", json.loads(led.set())["error"])
        self.assertEqual(len(cli.calls), 1)  # just the startup info

    def test_white_and_colour_together(self):
        led, cli = make()
        self.assertIn("not both", json.loads(led.set(white="warm", color="red"))["error"])
        self.assertEqual(len(cli.calls), 1)

    def test_cli_error_reaches_the_model(self):
        led, _ = make(FakeCLI({"status": (1, "", "error: Can't reach the LED strip at 10.0.0.8")}))
        self.assertEqual(json.loads(led.status()), {"error": "Can't reach the LED strip at 10.0.0.8"})

    def test_timeout_reaches_the_model(self):
        led, _ = make(FakeCLI({"status": (subprocess.TimeoutExpired("strip", 75), "", "")}))
        self.assertIn("didn't answer", json.loads(led.status())["error"])

    def test_schemas(self):
        led, _ = make()
        names = [s["function"]["name"] for s in led.schemas()]
        self.assertEqual(names, ["led_strip_status", "led_strip_set"])
        params = led.schemas()[1]["function"]["parameters"]["properties"]
        self.assertEqual(params["white"]["enum"], INFO["whites"])
        self.assertIn("default look", led.schemas()[1]["function"]["description"])

    def test_the_leds_are_not_the_lamp(self):
        # live test 2026-12-04: "turn on the lamp" went to the LED strip
        desc = make()[0].schemas()[1]["function"]["description"]
        self.assertIn("not the lamp", desc)
        self.assertIn("power_strip_switch", desc)

    # One step from where the strip is, not a jump to the end of the scale

    def step(self, change, **state):
        cli = FakeCLI({"status": (0, json.dumps({**STATE, **state}), "")})
        led, _ = make(cli)
        return json.loads(led.set(change=change)), [c[3:] for c in cli.calls[1:]]

    def test_warmer_and_cooler_move_one_tint(self):
        for change, white, to in (("warmer", "pure", "cool"), ("warmer", "soft", "warm"),
                                  ("cooler", "warm", "soft"), ("cooler", "neutral", "cool")):
            result, calls = self.step(change, white=white)
            self.assertEqual(calls, [["status"], ["on", "--white", to]], (change, white))
            self.assertNotIn("error", result)

    def test_dimmer_and_brighter_move_a_small_step(self):
        for change, now, to in (("dimmer", 100, "90"), ("brighter", 60, "70"), ("brighter", 95, "100"),
                                ("dimmer", 5, "1")):
            self.assertEqual(self.step(change, brightness=now)[1],
                             [["status"], ["on", "--brightness", to]], (change, now))

    def test_the_end_of_the_scale_is_said(self):
        for change, state in (("warmer", {"white": "warm"}), ("cooler", {"white": "pure"}),
                              ("dimmer", {"brightness": 1}), ("brighter", {"brightness": 100})):
            result, calls = self.step(change, **state)
            self.assertIn("nothing changed", result["error"], change)
            self.assertEqual(calls, [["status"]], change)

    def test_no_step_without_a_place_to_start(self):
        for change, state in (("warmer", {"mode": "color", "white": None}), ("dimmer", {"on": False}),
                              ("brighter", {"brightness": None})):
            result, calls = self.step(change, **state)
            self.assertIn("nothing changed", result["error"], change)
            self.assertEqual(calls, [["status"]], change)
        self.assertIn("error", self.step("sideways")[0])

    def test_no_step_when_the_strip_doesnt_answer(self):
        cli = FakeCLI({"status": (1, "", "error: Can't reach the LED strip")})
        led, _ = make(cli)
        self.assertEqual(json.loads(led.set(change="warmer")), {"error": "Can't reach the LED strip"})
        self.assertEqual(len(cli.calls), 2)

    def test_the_step_wins_over_the_models_own_jump(self):
        led, cli = make()
        led.set(change="warmer", white="warm", brightness=40)
        self.assertEqual(cli.calls[-1][3:], ["on", "--white", "cool", "--brightness", "40"])
        led.set(change="dimmer", brightness=10)
        self.assertEqual(cli.calls[-1][3:], ["on", "--brightness", "90"])

    def test_warmth_in_percent_is_a_tint(self):
        led, _ = make()
        self.assertEqual([led.tint(p) for p in (0, 20, 50, 70, 100)], ["pure", "cool", "neutral", "soft", "warm"])


class FollowUpTest(unittest.TestCase):
    """Whole turns, with a model that only ever says it's done (the fault): the call is made anyway."""

    def setUp(self):
        self.out = capture_stdout(self)
        self.addCleanup(tools.set_led_strip, None)
        self.addCleanup(tools.set_dj, None)
        self.addCleanup(tools._turn.update, {k: v for k, v in tools._turn.items()})
        self.addCleanup(tools.TOOL_MAP.update, {"music_control": tools.TOOL_MAP["music_control"]})
        tools.TOOL_MAP["music_control"] = lambda **args: '{"ok":true}'
        self.led, self.cli = make(FakeCLI({"status": (0, json.dumps({**STATE, "white": "neutral", "brightness": 50}), "")}))
        tools.set_led_strip(self.led)
        self.agent = make_agent([[text_chunk("Done, sir.")] for _ in range(20)], run_tool=tools.run_tool)[0]

    def say(self, text, force=None):
        """What reached the strip in this turn (a status read left out)."""
        before = len(self.cli.calls)
        tools.new_turn(text)
        run_quietly(self.agent, text, force=force or tools.forced_call(text, self.agent.recent_tools))
        return [c[3:] for c in self.cli.calls[before:] if c[3] != "status"]

    def test_follow_ups_after_a_light_change(self):
        for text, args in (("60%", ["--brightness", "60"]), ("make it 60 percent", ["--brightness", "60"]),
                           ("50% warm", ["--white", "neutral"]), ("70% warmth", ["--white", "soft"]),
                           ("make the temperature 20%", ["--white", "cool"]),
                           ("a bit cooler", ["--white", "cool"]), ("a bit warmer please", ["--white", "soft"]),
                           ("a tiny bit cooler", ["--white", "cool"]), ("can you make it a bit dimmer?", ["--brightness", "40"]),
                           ("slightly brighter", ["--brightness", "60"]), ("make it red", ["--color", "red"])):
            with self.subTest(text):
                self.assertEqual(self.say("leds on"), [["on"]])
                self.assertEqual(self.say(text), [["on", *args]])
                self.agent = make_agent([[text_chunk("Done, sir.")] for _ in range(20)], run_tool=tools.run_tool)[0]

    def test_a_bare_percentage_after_the_music_isnt_the_leds(self):
        self.say("leds on")
        self.say("volume up", tools.ForcedCall("music_control", {"action": "volume_up"}))
        for text in ("60%", "make it 60%", "a bit cooler", "50% warm"):
            self.assertEqual(self.say(text), [], text)

    def test_a_bare_percentage_only_right_after_the_light_change(self):
        self.say("leds on")
        self.assertEqual(self.say("thanks"), [])
        self.assertEqual(self.say("60%"), [])  # may answer what was said since
        self.assertEqual(self.say("a bit cooler"), [["on", "--white", "cool"]])

    def test_nothing_without_a_light_change_before(self):
        tools._turn.update(tools=[], tools_before=(), last_tools=())
        for text in ("60%", "50% warm", "a bit cooler", "make the temperature 20%", "make it red"):
            self.assertEqual(self.say(text), [], text)

    def test_a_question_or_talk_after_a_light_change_isnt_forced(self):
        self.say("leds on")
        tools.new_turn("the next one")
        self.assertIsNotNone(tools.forced_call("60%", self.agent.recent_tools))
        for text in ("60%?", "is it 60%?", "20% brighter", "a lot dimmer", "cool", "150%", "60", "the battery is at 60%",
                     "a bit cooler outside today", "60% of the leds are broken", "a bit cooler in 10 minutes",
                     "60% and play some music", "it's a bit warmer"):
            self.assertIsNone(tools.forced_call(text, self.agent.recent_tools), text)

    def test_commands_that_name_the_leds(self):
        for text, args in (("set the leds to 60%", {"brightness": 60}), ("lights at 30 percent", {"brightness": 30}),
                           ("dim the led strip to 20%", {"brightness": 20}), ("leds 70% warmth", {"white": "soft"}),
                           ("can you make the lights a bit warmer?", {"change": "warmer"}),
                           ("dim the leds a bit", {"change": "dimmer"}), ("leds warm white", {"white": "warm"}),
                           ("turn the leds red", {"color": "red"})):
            self.assertEqual(tools.forced_call(text, frozenset()),
                             tools.ForcedCall("led_strip_set", args, pinned=tuple(args)), text)
        for text in ("leds 60%?", "are the leds red", "the leds are at 60%", "make the leds a snow white",
                     "set the leds to 60% and turn off the lamp", "leds red in 5 minutes", "dim the leds",
                     "don't make the leds red"):
            self.assertIsNone(tools.forced_call(text, frozenset()), text)

    def test_a_bare_percentage_leaves_the_arguments_to_the_model(self):
        self.say("leds 50% warm")
        tools.new_turn("60%")
        self.assertEqual(tools.forced_call("60%", self.agent.recent_tools).pinned, ())


class ToolsWiringTest(unittest.TestCase):
    def setUp(self):
        self.out = capture_stdout(self)
        self.addCleanup(tools.set_led_strip, None)

    def test_tools_without_led_strip(self):
        tools.set_led_strip(None)
        self.assertIn("isn't set up", tools.led_strip_status())
        self.assertIn("isn't set up", tools.TOOL_MAP["led_strip_set"](on=True))

    def test_tools_call_through(self):
        led, cli = make()
        tools.set_led_strip(led)
        tools.TOOL_MAP["led_strip_set"](color="blue")
        self.assertEqual(cli.calls[-1][2:], ["light", "on", "--color", "blue"])
        self.assertIn("led_strip_status", tools.STALE_TOOLS)


if __name__ == "__main__":
    unittest.main()
