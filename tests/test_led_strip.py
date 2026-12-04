import json
import subprocess
import unittest

import tools
from led_strip import LedStrip
from tests.fakes import capture_stdout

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
