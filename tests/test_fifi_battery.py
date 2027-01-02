"""Fifi's battery rules (robots/fifi_battery.py): what Appy says by himself, and when she's charging."""
import json
import tempfile
import unittest
from pathlib import Path

from robots.fifi_battery import Battery

T0 = 1_798_880_000.0


class BatteryCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "sub" / "fifi_battery.json"
        self.now = T0
        self.battery = self.make()

    def make(self) -> Battery:
        return Battery(self.path, wall=lambda: self.now)

    def on(self, pct, moving=False, after=15.0, **more):
        self.now += after
        self.battery.take({"battery_pct": pct, "busy": moving, "moving": moving, **more})

    def gone(self, after=15.0):
        self.now += after
        self.battery.take(None)

    def due(self, here=True, banter=True, desk_since=None):
        return self.battery.due(here, banter, desk_since)


class StepTests(BatteryCase):
    def test_steps_once_each(self):
        self.on(26)
        self.assertIsNone(self.due())
        self.on(25)
        self.assertEqual(self.due(), "low")
        self.battery.told("low")
        self.on(24)
        self.assertIsNone(self.due())
        self.on(10)
        self.assertEqual(self.due(), "very_low")
        self.battery.told("very_low")
        self.on(9)
        self.assertIsNone(self.due())

    def test_very_low_covers_low(self):
        self.on(9)
        self.assertEqual(self.due(), "very_low")
        self.battery.told("very_low")
        self.on(18)
        self.assertIsNone(self.due())

    def test_focus_and_away_use_nothing_up(self):
        self.on(20)
        self.assertIsNone(self.due(banter=False))
        self.assertIsNone(self.due(here=False))
        self.assertEqual(self.due(), "low")
        self.on(10)
        self.assertEqual(self.due(banter=False), "very_low")
        self.assertIsNone(self.due(here=False))

    def test_again_only_after_40(self):
        self.on(25)
        self.battery.told("low")
        self.on(40)
        self.on(25)
        self.assertIsNone(self.due())
        self.on(41)
        self.on(25)
        self.assertEqual(self.due(), "low")

    def test_never_while_driving(self):
        self.on(9, moving=True)
        self.assertIsNone(self.due())
        self.on(9)
        self.assertEqual(self.due(), "very_low")

    def test_restart_keeps_it(self):
        self.on(24)
        self.battery.told("low")
        self.battery = self.make()
        self.on(22)
        self.assertIsNone(self.due())
        self.assertEqual(self.battery.last["pct"], 22)

    def test_nothing_before_a_reading(self):
        self.assertIsNone(self.due(desk_since=T0))
        self.assertIsNone(self.battery.last)


class ChargingTests(BatteryCase):
    def settled(self, pct):
        """Standing at `pct` for longer than a drive's after-effects."""
        for _ in range(10):
            self.on(pct)

    def test_ten_points_up_is_charging(self):
        self.settled(50)
        self.on(59)
        self.assertFalse(self.battery.charging)
        self.on(60)
        self.assertTrue(self.battery.charging)

    def test_no_reminder_while_charging(self):
        self.settled(8)
        self.on(18)
        self.assertTrue(self.battery.charging)
        self.assertIsNone(self.due())

    def test_it_counts_from_the_lowest(self):
        self.settled(50)
        self.on(45)
        self.on(55)
        self.assertTrue(self.battery.charging)

    def test_it_ends_five_below_the_highest(self):
        self.settled(50)
        self.on(90)
        self.on(86)
        self.assertTrue(self.battery.charging)
        self.on(85)
        self.assertFalse(self.battery.charging)
        self.on(85)
        self.assertFalse(self.battery.charging)

    def test_a_drive_ends_it(self):
        self.settled(50)
        self.on(70)
        self.on(70, moving=True)
        self.assertFalse(self.battery.charging)

    def test_rest_after_a_drive_isnt_charging(self):
        self.settled(50)
        self.on(40, moving=True)
        self.on(40)
        self.on(51, after=90)
        self.assertFalse(self.battery.charging)
        self.settled(51)
        self.on(61)
        self.assertTrue(self.battery.charging)

    def test_plugged_in_right_after_a_drive(self):  # the usual order: she drives home, he plugs her in
        self.settled(50)
        self.on(30, moving=True)
        self.on(30)
        self.on(49)
        self.assertFalse(self.battery.charging)
        self.on(50)
        self.assertTrue(self.battery.charging)

    def test_plugged_in_after_a_drive_slowly(self):
        self.on(30, moving=True)
        for pct in (30, 33, 36, 39, 41, 43, 45, 47, 49):
            self.on(pct)
        self.assertFalse(self.battery.charging)
        self.on(50)
        self.assertTrue(self.battery.charging)

    def test_a_wiggle_on_the_cable_doesnt_end_it(self):  # she's tapped: an emote counts as moving
        self.settled(50)
        self.on(78)
        self.on(78, moving=True)
        self.on(77)
        self.assertTrue(self.battery.charging)

    def test_tapped_for_a_while_on_the_cable(self):  # live 2 Jan: 75, then 100 with "charging" gone
        self.settled(75)
        self.on(100)
        for _ in range(4):
            self.on(100, moving=True)
        self.assertFalse(self.battery.charging)  # she moves: nobody says she's charging meanwhile
        self.on(99)
        self.assertTrue(self.battery.charging)

    def test_driven_off_the_charger(self):  # her % falls back to the battery's own at once
        self.settled(75)
        self.on(100)
        self.on(79, moving=True)
        self.on(78, moving=True)
        self.on(80)
        self.assertFalse(self.battery.charging)
        self.on(82)
        self.assertFalse(self.battery.charging)

    def test_a_long_drive_ends_it(self):  # a full battery stays near the charger's voltage
        self.settled(75)
        self.on(100)
        for _ in range(10):
            self.on(98, moving=True)
        self.on(98)
        self.assertFalse(self.battery.charging)

    def test_unplugged_for_a_moment(self):  # a minute's average: it dips, and comes back to the top
        self.settled(75)
        self.on(100)
        self.on(94)
        self.assertFalse(self.battery.charging)
        self.on(97)
        self.assertFalse(self.battery.charging)
        self.on(100)
        self.assertTrue(self.battery.charging)

    def test_charged_while_off(self):
        self.settled(20)
        self.gone()
        self.on(85, after=7200)
        self.assertTrue(self.battery.charged)
        self.assertFalse(self.battery.charging)
        self.on(84, moving=True)
        self.assertFalse(self.battery.charged)

    def test_off_and_back_the_same_isnt_charged(self):
        self.settled(50)
        self.gone()
        self.on(54, after=7200)
        self.assertFalse(self.battery.charged)

    def test_a_restart_while_charging(self):  # of Appy's, or the board's other Appy taking over
        self.settled(50)
        self.on(80)
        self.battery = self.make()
        self.on(81)
        self.assertTrue(self.battery.charging)
        self.assertTrue(self.battery.last["charging"])

    def test_charging_hours_ago_isnt_now(self):
        self.settled(50)
        self.on(80)
        self.battery = self.make()
        self.on(81, after=7200)
        self.assertFalse(self.battery.charging)


class WasLowTests(BatteryCase):
    def test_once_at_the_next_desk(self):
        self.on(18)
        self.gone(after=70)
        self.assertEqual(self.due(desk_since=self.now), "was_low")
        self.battery.told("was_low")
        self.assertIsNone(self.due(desk_since=self.now))

    def test_low_already_told_is_still_said_once(self):
        self.on(18)
        self.battery.told("low")
        self.gone(after=70)
        self.assertEqual(self.due(desk_since=self.now), "was_low")

    def test_when_not(self):
        self.on(18)
        sat_down = self.now - 5
        self.gone(after=30)
        self.assertIsNone(self.due(desk_since=self.now))  # gone for only half a minute
        self.gone(after=60)
        self.assertIsNone(self.due(desk_since=sat_down))  # he's been at the desk since before
        self.assertIsNone(self.due(desk_since=None))
        self.assertIsNone(self.due(desk_since=self.now, banter=False))
        self.assertIsNone(self.due(desk_since=self.now, here=False))

    def test_not_low_or_charging(self):
        self.on(30)
        self.gone(after=70)
        self.assertIsNone(self.due(desk_since=self.now))
        for _ in range(10):
            self.on(8)
        self.on(20)
        self.assertTrue(self.battery.charging)
        self.gone(after=70)
        self.assertIsNone(self.due(desk_since=self.now))

    def test_after_a_restart_while_shes_off(self):
        self.on(18)
        self.battery = self.make()
        self.gone(after=3600)
        self.assertEqual(self.due(desk_since=self.now), "was_low")


class OddTests(BatteryCase):
    def test_odd_values_are_no_reading(self):
        self.on(50)
        for odd in (None, True, "80", -3, 140, float("nan")):
            self.on(odd)
            self.assertEqual(self.battery.last["pct"], 50, odd)
            self.assertIsNone(self.battery.pct)
        self.now += 15
        self.battery.take({})
        self.assertIsNone(self.battery.pct)

    def test_an_unreadable_file_is_an_empty_one(self):
        self.path.parent.mkdir(parents=True)
        for text in ("{", "[]", '{"last": 3, "told": 4}', '{"last": {"pct": "x"}, "told": ["low", 3]}'):
            self.path.write_text(text)
            self.assertIsNone(self.make().last, text)

    def test_no_file(self):
        battery = Battery(None, wall=lambda: self.now)
        battery.take({"battery_pct": 9})
        self.assertEqual(battery.due(True, True, None), "very_low")
        battery.told("very_low")

    def test_the_file_isnt_written_all_the_time(self):
        self.on(50)
        before = self.path.read_text()
        self.on(50)
        self.assertEqual(self.path.read_text(), before)
        self.on(50, after=61)
        self.assertEqual(json.loads(self.path.read_text())["last"]["at"], self.now)


if __name__ == "__main__":
    unittest.main()
