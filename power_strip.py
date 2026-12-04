"""The lab power strip (a Nedis Tuya strip), through the `strip` CLI from ~/nedis-strip.

Appy runs that CLI (`strip --json ...`) instead of importing it, so the strip's
dependencies stay out of Appy's venv and a hung strip can't hang Appy past TIMEOUT.
Everything stays on the local network: neither Appy nor the CLI talks to the Tuya cloud.

POWER_STRIP_CMD in .env is the path to that CLI; empty turns the tools off.
Outlet names come from the strip's config.toml, read once at startup (renaming an
outlet there needs an Appy restart, since the tool schemas can't change mid-run).
"""

import json
import os
import subprocess

# The CLI keeps retrying the strip for up to 40 s (it drops off Wi-Fi for ~35 s now and then),
# and a switch is a set + a check, so leave room for both.
TIMEOUT = 75
ALL = "all"
_TRUE = {"true", "on", "1", "yes"}


class PowerStrip:
    def __init__(self, command: str, outlets: list[dict], run=subprocess.run):
        self.command = command
        self.outlets = outlets
        self.names = [o["name"] for o in outlets]
        self._run = run

    @classmethod
    def from_env(cls, env=os.environ, run=subprocess.run) -> "PowerStrip | None":
        command = env.get("POWER_STRIP_CMD", "").strip()
        if not command:
            print("[power strip] off (POWER_STRIP_CMD not set)")
            return None
        command = os.path.expanduser(command)
        outlets = _cli(run, command, ["outlets"], timeout=10)
        if isinstance(outlets, dict) and "error" in outlets:
            print(f"[power strip] off: {outlets['error']}")
            return None
        strip = cls(command, outlets, run)
        print(f"[power strip] outlets: {', '.join(strip.names)}")
        return strip

    def status(self) -> str:
        return json.dumps(_cli(self._run, self.command, ["status"]), separators=(",", ":"))

    def switch(self, outlet: str, on) -> str:
        name = str(outlet).strip().lower()
        if name not in self.names and name != ALL:
            valid = ", ".join([*self.names, ALL])
            return json.dumps({"error": f"No outlet called '{outlet}'. Outlets: {valid}"})
        if isinstance(on, str):
            on = on.strip().lower() in _TRUE
        result = _cli(self._run, self.command, ["on" if on else "off", name])
        if isinstance(result, dict) and "error" in result:
            return json.dumps(result)
        return json.dumps({"outlets": result}, separators=(",", ":"))

    def schemas(self) -> list[dict]:
        where = "; ".join(f"{o['name']} = {o['location']}" for o in self.outlets if o.get("location"))
        return [
            {
                "type": "function",
                "function": {
                    "name": "power_strip_status",
                    "description": (
                        "Check the lab power strip: which outlets are on or off, and the live "
                        "power draw of the whole strip (watts, milliamps, volts). Call it every "
                        "time you're asked, since earlier readings are out of date."
                    ),
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "power_strip_switch",
                    "description": (
                        f"Turn an outlet of the lab power strip on or off (outlets: "
                        f"{', '.join(self.names)}). Call it whenever the "
                        "user wants something on the strip powered on or off, however they say "
                        "it ('kill', 'cut', 'shut down', 'power up', 'start'), and match their "
                        "words to the closest outlet name. Nothing is switched unless you call "
                        "this, so never say something is on or off without calling it. Returns "
                        "the new on/off state of every outlet."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "outlet": {
                                "type": "string",
                                "enum": [*self.names, ALL],
                                "description": f"Which outlet ('{ALL}' = every outlet and USB). {where}",
                            },
                            "on": {"type": "boolean", "description": "true = on, false = off"},
                        },
                        "required": ["outlet", "on"],
                    },
                },
            },
        ]


def _cli(run, command: str, args: list[str], timeout: float = TIMEOUT):
    """Run `strip --json <args>`; the parsed JSON, or {"error": ...} for the model."""
    try:
        proc = run([command, "--json", *args], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"error": f"The power strip didn't answer within {timeout:.0f} seconds."}
    except OSError as e:
        return {"error": f"Couldn't run the power strip CLI ({command}): {e}"}
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout or "").strip().removeprefix("error: ")
        return {"error": msg or f"The power strip CLI failed (exit {proc.returncode})."}
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {"error": f"The power strip CLI gave unreadable output: {proc.stdout[:200]!r}"}
