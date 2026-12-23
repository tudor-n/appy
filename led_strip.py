"""The lab LED strip (a Calex Tuya RGB + white strip), through the same `strip` CLI as the power strip.

Like power_strip.py, Appy runs the CLI (`strip --json light ...`) instead of importing it, and
everything stays on the local network. The tools are on when POWER_STRIP_CMD is set and the
strip's config.toml has a [light] section (checked once at startup with `strip light info`,
which doesn't touch the network).
"""

import json
import os
import subprocess

from power_strip import TIMEOUT, _cli

_TRUE = {"true", "on", "1", "yes"}
_FALSE = {"false", "off", "0", "no"}
# A relative change is one step from the state the strip reports: a tint along `whites` (warm to
# cold), or this much brightness. Left to the model, "a bit warmer" from pure went straight to warm
_TINT_STEPS = {"warmer": -1, "cooler": 1}
_BRIGHTNESS_STEPS = {"dimmer": -10, "brighter": 10}
CHANGES = [*_TINT_STEPS, *_BRIGHTNESS_STEPS]


class LedStrip:
    def __init__(self, command: str, info: dict, run=subprocess.run):
        self.command = command
        self.whites = list(info.get("whites") or [])
        self.colors = list(info.get("colors") or [])
        self.default_white = info.get("default_white", "pure")
        self._run = run

    @classmethod
    def from_env(cls, env=os.environ, run=subprocess.run) -> "LedStrip | None":
        command = env.get("POWER_STRIP_CMD", "").strip()
        if not command:
            print("[led strip] off (POWER_STRIP_CMD not set)")
            return None
        command = os.path.expanduser(command)
        info = _cli(run, command, ["light", "info"], timeout=10)
        if not isinstance(info, dict) or "error" in info:
            reason = info.get("error") if isinstance(info, dict) else info
            print(f"[led strip] off: {reason}")
            return None
        print(f"[led strip] on (whites: {', '.join(info.get('whites') or [])})")
        return cls(command, info, run)

    def status(self) -> str:
        return json.dumps(_cli(self._run, self.command, ["light", "status"], timeout=TIMEOUT),
                          separators=(",", ":"))

    def tint(self, warmth: int) -> str | None:
        """The white tint for a warmth in %: 100 = the warmest, 0 = the coldest, evenly between."""
        if not self.whites:
            return None
        return self.whites[int((100 - warmth) / 100 * (len(self.whites) - 1) + 0.5)]

    def _step(self, change: str) -> dict:
        """The setting one step `change` from now, {"white": ...} or {"brightness": ...}, or
        {"error": ...} at the end of the scale or when there's no place to start from."""
        if change not in CHANGES:
            return {"error": f"No change called '{change}'. Changes: {', '.join(CHANGES)}"}
        state = _cli(self._run, self.command, ["light", "status"], timeout=TIMEOUT)
        if not isinstance(state, dict):
            return {"error": "The LED strip gave no readable state, nothing changed."}
        if "error" in state:
            return state
        if state.get("on") is False:
            return {"error": "The LEDs are off, nothing changed."}
        if change in _TINT_STEPS:
            white = state.get("white")
            if state.get("mode", "white") != "white" or white not in self.whites:
                return {"error": f"The LEDs aren't on one of the white tints, so there's no {change} "
                                 "step: nothing changed."}
            to = self.whites.index(white) + _TINT_STEPS[change]
            if not 0 <= to < len(self.whites):
                return {"error": f"The LEDs are already on {white}, they don't go any {change}: nothing changed."}
            return {"white": self.whites[to]}
        now = state.get("brightness")
        if isinstance(now, bool) or not isinstance(now, (int, float)):
            return {"error": "The LED strip didn't report its brightness, nothing changed."}
        to = min(100, max(1, round(now) + _BRIGHTNESS_STEPS[change]))
        if to == round(now):
            return {"error": f"The LEDs are already at {to}%, they don't go any {change}: nothing changed."}
        return {"brightness": to}

    def set(self, on=None, white=None, color=None, brightness=None, change=None) -> str:
        on = _boolish(on)
        white = _text(white)
        color = _text(color)
        brightness = _text(brightness)
        if (change := _text(change)) and on is not False:
            step = self._step(change.lower())
            if "error" in step:
                return json.dumps(step)
            # the step wins over a tint or brightness the model worked out itself for the same ask
            if "white" in step:
                white, color = step["white"], None
            else:
                brightness = str(step["brightness"])
        if on is False:
            args = ["light", "off"]
        elif on is None and not (white or color or brightness):
            return json.dumps({"error": "Nothing to change: give on, white, color, brightness or change."})
        elif white and color:
            return json.dumps({"error": "Pick a white tint or a color, not both."})
        else:
            args = ["light", "on"]
            if white:
                args += ["--white", white]
            if color:
                args += ["--color", color]
            if brightness:
                args += ["--brightness", brightness]
        result = _cli(self._run, self.command, args, timeout=TIMEOUT)
        return json.dumps(result, separators=(",", ":"))

    def schemas(self) -> list[dict]:
        whites = ", ".join(self.whites)
        colors = ", ".join(self.colors)
        return [
            {
                "type": "function",
                "function": {
                    "name": "led_strip_status",
                    "description": (
                        "Check the lab LED strip: on or off, white or colour, which white tint or "
                        "colour, and brightness in %. Call it every time you're asked, since "
                        "earlier readings are out of date."
                    ),
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "led_strip_set",
                    "description": (
                        "Change the lab LED strip (the LEDs / LED strip / lights in the lab), "
                        "not the lamp: the lamp is an outlet on the power strip "
                        "(power_strip_switch). "
                        "Call it whenever the user wants the LEDs on, off, a colour, a white tint, "
                        "dimmer or brighter, however they say it. Just 'turn the LEDs on' with no "
                        "colour, white or brightness = on:true and nothing else (the LEDs pick "
                        "their default look). Off = on:false. Pass every setting the user names. A colour, a white tint or a brightness on its "
                        "own also switches the LEDs on and keeps the rest. Nothing changes unless "
                        "you call this, so never say the LEDs changed without calling it. Returns "
                        "the new state."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "on": {"type": "boolean", "description": "true = on, false = off"},
                            "white": {
                                "type": "string",
                                "enum": self.whites,
                                "description": (
                                    f"White light, warm to cold: {whites}. warm = yellowish, "
                                    "pure = plain bright white."
                                ),
                            },
                            "color": {
                                "type": "string",
                                "description": (
                                    f"Coloured light: one of {colors}, or a hex code like "
                                    "#40e0d0 for any other colour."
                                ),
                            },
                            "brightness": {
                                "type": "integer",
                                "minimum": 1,
                                "maximum": 100,
                                "description": (
                                    "Brightness in %, 1-100. Give it whenever the user says how "
                                    "bright ('full', 'max' = 100; 'dim' = 20); leave it out to "
                                    "keep the current brightness."
                                ),
                            },
                            "change": {
                                "type": "string",
                                "enum": CHANGES,
                                "description": (
                                    "One small step from how the LEDs are now, for 'a bit "
                                    "warmer', 'cooler', 'a bit dimmer', 'brighter': give only "
                                    "this, never a white or brightness you worked out yourself. "
                                    "An error means nothing changed: say why."
                                ),
                            },
                        },
                    },
                },
            },
        ]


def _boolish(value):
    if value is None or isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    return None


def _text(value):
    if value is None:
        return None
    text = str(value).strip()
    return text or None
