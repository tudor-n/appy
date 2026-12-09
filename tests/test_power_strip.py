import json
import subprocess
import unittest

import tools
from power_strip import PowerStrip
from tests.fakes import capture_stdout

OUTLETS = [
    {"name": "monitor", "dps": 4, "location": "outlet 1 (closest to the USB ports)"},
    {"name": "lamp", "dps": 3, "location": "outlet 2"},
    {"name": "usb", "dps": 5, "location": "all USB-A + USB-C ports (one switch)"},
]


class FakeCLI:
    """Stands in for `strip --json ...`: records each call, answers from a script."""

    def __init__(self, answers=None):
        self.calls = []
        self.answers = {"outlets": (0, json.dumps(OUTLETS), ""), **(answers or {})}

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        sub = argv[2]  # [command, "--json", sub, ...]
        code, out, err = self.answers.get(sub, (0, "{}", ""))
        if isinstance(code, Exception):
            raise code
        return subprocess.CompletedProcess(argv, code, out, err)


def make(cli=None, env="/opt/strip"):
    cli = cli or FakeCLI()
    strip = PowerStrip.from_env({"POWER_STRIP_CMD": env}, run=cli)
    return strip, cli


class QuietTest(unittest.TestCase):
    def setUp(self):
        self.out = capture_stdout(self)  # [power strip] startup lines


class FromEnvTests(QuietTest):
    def test_off_when_not_configured(self):
        self.assertIsNone(PowerStrip.from_env({}, run=FakeCLI()))
        self.assertIsNone(PowerStrip.from_env({"POWER_STRIP_CMD": "  "}, run=FakeCLI()))

    def test_reads_outlet_names_at_startup(self):
        strip, cli = make()
        self.assertEqual(strip.names, ["monitor", "lamp", "usb"])
        self.assertEqual(cli.calls[0][0], ["/opt/strip", "--json", "outlets"])

    def test_expands_home_in_command(self):
        strip, cli = make(env="~/nedis-strip/.venv/bin/strip")
        self.assertNotIn("~", cli.calls[0][0][0])

    def test_off_with_a_message_when_the_cli_is_missing(self):
        cli = FakeCLI({"outlets": (FileNotFoundError("no such file"), "", "")})
        self.assertIsNone(PowerStrip.from_env({"POWER_STRIP_CMD": "/nope"}, run=cli))
        self.assertIn("[power strip] off", self.out.getvalue())

    def test_off_with_a_message_when_config_is_broken(self):
        cli = FakeCLI({"outlets": (1, "", "error: Config file not found: x\n")})
        self.assertIsNone(PowerStrip.from_env({"POWER_STRIP_CMD": "/opt/strip"}, run=cli))
        self.assertIn("Config file not found", self.out.getvalue())


class SchemaTests(QuietTest):
    def test_outlet_names_are_an_enum_with_all(self):
        strip, _ = make()
        switch = next(s for s in strip.schemas() if s["function"]["name"] == "power_strip_switch")
        outlet = switch["function"]["parameters"]["properties"]["outlet"]
        self.assertEqual(outlet["enum"], ["monitor", "lamp", "usb", "all"])
        self.assertIn("lamp = outlet 2", outlet["description"])
        self.assertEqual(sorted(switch["function"]["parameters"]["required"]), ["on", "outlet"])

    def test_the_switch_names_its_outlets(self):
        # live test 2026-12-04: the lamp was only an enum value, and "the lamp" went to the LEDs
        desc = make()[0].schemas()[1]["function"]["description"]
        self.assertIn("monitor, lamp, usb", desc)

    def test_every_schema_has_a_matching_tool(self):
        strip, _ = make()
        for s in strip.schemas():
            self.assertIn(s["function"]["name"], tools.TOOL_MAP)


class CallTests(QuietTest):
    def test_switch_passes_on_off_and_name(self):
        state = {"monitor": True, "lamp": False, "usb": False}
        strip, cli = make(FakeCLI({"on": (0, json.dumps(state), "")}))
        result = json.loads(strip.switch("Monitor", True))
        self.assertEqual(cli.calls[-1][0], ["/opt/strip", "--json", "on", "monitor"])
        self.assertEqual(result, {"outlets": state})
        self.assertIn("timeout", cli.calls[-1][1])

    def test_switch_accepts_string_booleans_from_the_model(self):
        strip, cli = make()
        strip.switch("lamp", "false")
        self.assertEqual(cli.calls[-1][0][2], "off")
        strip.switch("lamp", "on")
        self.assertEqual(cli.calls[-1][0][2], "on")

    def test_switch_rejects_unknown_outlet_without_running_the_cli(self):
        strip, cli = make()
        before = len(cli.calls)
        result = json.loads(strip.switch("heater", True))
        self.assertIn("monitor, lamp, usb, all", result["error"])
        self.assertEqual(len(cli.calls), before)

    def test_status_returns_outlets_and_meter(self):
        snap = {"outlets": {"monitor": True}, "meter": {"power_w": 31.5}}
        strip, cli = make(FakeCLI({"status": (0, json.dumps(snap), "")}))
        self.assertEqual(json.loads(strip.status()), snap)
        self.assertEqual(cli.calls[-1][0], ["/opt/strip", "--json", "status"])

    def test_cli_error_reaches_the_model_without_the_prefix(self):
        err = "error: Can't reach the power strip at 192.168.0.215 after 3 tries: busy.\nLikely causes: ...\n"
        strip, _ = make(FakeCLI({"status": (1, "", err)}))
        msg = json.loads(strip.status())["error"]
        self.assertTrue(msg.startswith("Can't reach the power strip"))
        self.assertIn("Likely causes", msg)

    def test_timeout_is_an_error_not_an_exception(self):
        cli = FakeCLI({"status": (subprocess.TimeoutExpired("strip", 45), "", "")})
        strip, _ = make(cli)
        self.assertIn("didn't answer", json.loads(strip.status())["error"])


    def test_every_failed_switch_is_an_error_with_no_outlet_states(self):
        # an outlet state beside a failure reads as a switch that worked (QA report 2 §7)
        unreachable = ("error: Can't reach the power strip at 192.168.0.215 after 6 tries over 42 s: "
                       "Network Error: Device Unreachable (error 905).\n")
        unchanged = "error: Strip accepted the command but lamp did not change. Current state: {}\n"
        for name, answer in (("unreachable", (1, "", unreachable)), ("unchanged", (1, "", unchanged)),
                             ("timeout", (subprocess.TimeoutExpired("strip", 75), "", "")),
                             ("missing CLI", (FileNotFoundError("strip"), "", "")),
                             ("garbled", (0, "not json", ""))):
            with self.subTest(name):
                strip, _ = make(FakeCLI({"on": answer}))
                result = json.loads(strip.switch("lamp", True))
                self.assertIn("error", result)
                self.assertNotIn("outlets", result)


class ToolWiringTests(QuietTest):
    def tearDown(self):
        tools.set_power_strip(None)

    def test_tools_say_not_set_up_without_a_strip(self):
        tools.set_power_strip(None)
        self.assertIn("isn't set up", tools.run_tool("power_strip_status", ""))
        self.assertIn("isn't set up", tools.run_tool("power_strip_switch", '{"outlet": "lamp", "on": true}'))

    def test_run_tool_routes_to_the_strip(self):
        strip, cli = make()
        tools.set_power_strip(strip)
        tools.run_tool("power_strip_switch", '{"outlet": "lamp", "on": false}')
        self.assertEqual(cli.calls[-1][0], ["/opt/strip", "--json", "off", "lamp"])

    def test_status_is_stale_after_the_turn(self):
        self.assertIn("power_strip_status", tools.STALE_TOOLS)


if __name__ == "__main__":
    unittest.main()
