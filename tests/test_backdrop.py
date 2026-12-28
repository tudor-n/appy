"""backdrop.py: how light it is behind Appy, from a fake picture (never the real screen)."""
import json
import unittest

import cv2
import numpy as np

import backdrop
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

    def test_build_reads_the_setting(self):
        self.assertIsNone(backdrop.build(self.told.append, env={"APPY_BACKDROP": "0"}))
        self.assertIs(backdrop.build(self.told.append, env={"APPY_BACKDROP": "light"}).light, True)
        self.assertIsNone(backdrop.build(self.told.append, env={}).light)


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
