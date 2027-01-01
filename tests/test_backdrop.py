"""backdrop.py: how light it is behind Appy, from a fake picture (never the real screen)."""
import json
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np

import backdrop
import quick_say
import tools
from backdrop import DARK, LIGHT, Backdrop, is_light, lightness
from ui_bridge import UiBridge

SCREENS = [{"name": "eDP-1", "x": 0, "y": 20, "w": 200, "h": 100, "scale": 1},
           {"name": "HDMI-A-3", "x": 200, "y": 0, "w": 300, "h": 200, "scale": 1}]
BODY = [100, 60, 50, 50]


class LightnessTests(unittest.TestCase):
    def test_he_and_his_cards_dont_count(self):
        img = np.zeros((200, 300, 3), np.uint8)
        img[60:110, 100:150] = 218  # himself
        img[20:150, 150:190] = 255  # his chat, beside him
        self.assertEqual(lightness(img, BODY, [[150, 20, 40, 130]]), 0)

    def test_the_median_not_a_stray_light_window_edge(self):
        img = np.full((200, 300, 3), 250, np.uint8)
        img[:, 60:75] = 0
        self.assertEqual(lightness(img, BODY), 250)

    def test_a_scaled_picture_and_the_screens_edge(self):
        img = np.zeros((400, 600, 3), np.uint8)
        img[:, 300:] = 255
        self.assertEqual(lightness(img, [250, 60, 50, 50], size=(300, 200)), 255)
        self.assertIsNone(lightness(img, [900, 900, 10, 10]))

    def test_in_between_he_stays_as_he_is(self):
        mid = (LIGHT + DARK) // 2 - 1
        self.assertEqual([is_light(mid, True), is_light(mid, False), is_light(mid, None)], [True, False, False])
        self.assertTrue(is_light(LIGHT, False))
        self.assertFalse(is_light(DARK, True))


class BackdropTests(unittest.TestCase):
    def setUp(self):
        self.now, self.told, self.shots = 100.0, [], []
        self.desktop = np.zeros((800, 2000, 3), np.uint8)
        self.desktop[:, 800:] = 255  # the monitor is white, the laptop dark

    def make(self, **kwargs):
        def capture(flag, path):
            self.shots.append(path)
            cv2.imwrite(str(path), self.desktop)
        return Backdrop(self.told.append, capture=capture, screens=lambda: SCREENS, clock=lambda: self.now, **kwargs)

    def test_told_when_it_turns_over_and_the_picture_is_deleted(self):
        b = self.make()
        for monitor in ("HDMI-A-3", "HDMI-A-3", "eDP-1"):
            b.placed({"monitor": monitor, "body": [60, 30, 50, 40], "avoid": []})
            b.look()
        self.assertEqual(self.told, [True, False])
        self.assertEqual(len(self.shots), 3)
        self.assertFalse(any(p.exists() or p.parent.exists() for p in self.shots))

    def test_a_window_change_waits_and_a_move_does_not(self):
        b = self.make()
        b.window_changed()
        self.assertIsNone(b._due)  # he isn't on screen yet
        b.placed({"monitor": "eDP-1", "body": BODY})
        self.assertEqual(b._due, 100.0)
        b.look()
        b.window_changed()
        self.assertEqual(b._due, 100.0 + backdrop.MIN_GAP_S)

    def test_a_window_on_the_other_monitor_is_not_looked_at(self):
        output = ["HDMI-A-3"]
        b = self.make(active_output=lambda: output[0])
        b.placed({"monitor": "eDP-1", "body": BODY})
        b.look()
        b.window_changed()
        self.assertIsNone(b._due)
        output[0] = "eDP-1"
        b.window_changed()
        self.assertIsNotNone(b._due)

    def test_nonsense_and_an_unknown_monitor_take_no_picture(self):
        b = self.make()
        for data in ({}, {"monitor": 3, "body": BODY}, {"monitor": "eDP-1", "body": [1, 2]},
                     {"monitor": "eDP-1", "body": ["a", 1, 2, 3]}, {"monitor": "DP-9", "body": BODY, "avoid": 7}):
            b.placed(data)
            b.look()
        self.assertEqual((self.shots, self.told), ([], []))

    def test_forced_takes_no_picture(self):
        b = self.make(forced=True)
        b.placed({"monitor": "eDP-1", "body": BODY})
        b.look()
        self.assertEqual((self.shots, self.told), ([], [True]))

    def build(self, setting=None):
        env = {} if setting is None else {"APPY_BACKDROP": setting}
        return backdrop.build(self.told.append, env=env, store=self.store)

    def keep_somewhere(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Path(folder.name) / "appy" / "colors.json"

    def test_build_reads_the_setting(self):
        self.keep_somewhere()
        self.assertIs(self.build("light").light, True)
        self.assertIsNone(self.build().light)
        off = self.build("0")
        off.placed({"monitor": "eDP-1", "body": BODY})
        off.look()
        self.assertEqual(self.told, [])

    def test_asked_for_he_changes_at_once_and_takes_no_picture(self):
        b = self.make()
        b.placed({"monitor": "HDMI-A-3", "body": [60, 30, 50, 40]})
        b.look()
        b.choose("light")
        b.window_changed()
        b.look()
        b.choose("dark")
        self.assertEqual(self.told, [True, False, False, True])
        self.assertEqual(len(self.shots), 1)

    def test_back_to_auto_looks_right_away(self):
        b = self.make()
        b.placed({"monitor": "eDP-1", "body": BODY})
        b.choose("dark")
        b.look()
        b.choose("auto")
        self.assertEqual(b._due, self.now)
        b.look()
        self.assertEqual(self.told[-1], False)
        self.assertEqual(len(self.shots), 1)

    def test_asked_during_a_picture_the_picture_doesnt_win(self):
        b = self.make()
        take = b._capture

        def asked_meanwhile(flag, path):
            b.choose("light")
            take(flag, path)
        b._capture = asked_meanwhile
        b.placed({"monitor": "HDMI-A-3", "body": [60, 30, 50, 40]})
        b.look()
        self.assertEqual(self.told, [False])

    def test_the_choice_is_kept_and_wins_over_the_setting(self):
        self.keep_somewhere()
        self.build("0").choose("dark")
        self.assertIs(self.build("dark").light, True)
        self.build().choose("auto")
        self.assertIsNone(self.build("light").light)
        for nonsense in ("", "[]", '{"colors": ["dark"]}', '{"colors": "pink"}'):
            self.store.write_text(nonsense)
            self.assertIsNone(self.build().light)


class AskedTests(unittest.TestCase):
    def setUp(self):
        self.chosen = []
        tools.set_backdrop(type("B", (), {"choose": lambda _, colors: self.chosen.append(colors)})())
        self.addCleanup(tools.set_backdrop, None)

    def test_clear_requests_are_made_at_once(self):
        for colors, texts in {
                "dark": ("dark mode", "Appy, dark mode please.", "switch to dark mode", "can you turn dark mode on?",
                         "turn on dark mode", "go dark", "make yourself black", "Happy, go into dark mode",
                         "turn your colors dark", "switch to dark", "I want you in dark mode from now on",
                         "be black"),
                "light": ("Light mode.", "go back to light mode", "make yourself light", "turn yourself white",
                          "put it on light mode", "switch to light", "stay light"),
                "auto": ("auto mode", "go back to auto", "back to automatic", "set your colours to auto",
                         "automatic colors", "pick your color by yourself again", "match whatever is behind you again",
                         "go by what's behind you")}.items():
            for text in texts:
                with self.subTest(text=text):
                    self.assertEqual(tools.forced_call(text, frozenset()), tools.ForcedCall("set_colors", {"colors": colors}))

    def test_lamps_apps_and_talk_are_not_his_colors(self):
        for text in ("turn on the light", "turn the light off", "lights on", "turn on the white light", "make it white",
                     "make it light", "dark mode in VS Code", "is there a dark mode?", "it's getting dark", "go to bed",
                     "I like dark mode", "put it on auto", "turn light", "play back in black", "back in black",
                     "play dark mode", "turn off dark mode", "I want you to be quiet", "what's behind you?",
                     "put VS Code in dark mode", "stay", "pick a color for the LEDs", "the LEDs are too dark", "go light on me"):
            with self.subTest(text=text):
                forced = tools.forced_call(text, frozenset())
                self.assertFalse(forced and forced.name == "set_colors", forced)

    def test_not_while_his_colors_cant_change(self):
        tools.set_backdrop(None)
        self.assertIsNone(tools.forced_call("dark mode", frozenset()))
        self.assertIn("error", json.loads(tools.run_tool("set_colors", '{"colors": "dark"}')))

    def test_the_tool_and_what_he_says(self):
        result = tools.run_tool("set_colors", '{"colors": "Dark"}')
        self.assertEqual((self.chosen, json.loads(result)), (["dark"], {"colors": "dark"}))
        self.assertIn(quick_say.line("set_colors", '{"colors": "dark"}', result, "dark mode", "focus"),
                      ("Dark it is.", "I'm dark now."))
        self.assertIn("error", json.loads(tools.run_tool("set_colors", '{"colors": "pink"}')))
        self.assertEqual(self.chosen, ["dark"])


class BridgeTests(unittest.TestCase):
    def test_the_overlay_is_asked_where_he_is_and_told_what_is_known(self):
        ui, placed = UiBridge(), []
        self.assertNotIn("backdrop", json.dumps(ui.replay()))  # off
        ui.on_placed = placed.append
        self.assertIn({"type": "backdrop", "light": None}, ui.replay())
        ui.backdrop(True)
        self.assertEqual([p["light"] for p in ui.replay() if p["type"] == "backdrop"], [True, None])
        ui.handle({"type": "placed", "monitor": "eDP-1", "body": BODY})
        self.assertEqual(placed[0]["monitor"], "eDP-1")
        ui.handle({"type": "placed", "monitor": "x"}, source="hub")
        self.assertEqual(len(placed), 1)
