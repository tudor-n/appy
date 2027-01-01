import json
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from presence.places import Places

DOOR = (0.80, 0.00, 1.00, 1.00)
DESK = (0.30, 0.20, 0.60, 1.00)
IN_DOOR = (0.82, 0.10, 0.98, 1.00)   # 90% of the doorway's height: standing in it
THROUGH = (0.85, 0.20, 0.95, 0.95)   # 75%: past it, a step into the hallway
BENCH = (0.40, 0.30, 0.70, 1.00)


class World:
    def __init__(self):
        self.t = 1000.0
        self.day = date(2026, 12, 4)
        self.start = datetime(2026, 12, 4, 10, 0)

    def clock(self):
        return self.t

    def today(self):
        return self.day

    def wall(self):
        return self.start + timedelta(seconds=self.t - 1000.0)


class PlacesBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.state = Path(self._tmp.name) / "presence_state.json"
        self.w = World()
        self.events = []
        self.logged = []
        self.p = self.make()

    def tearDown(self):
        self._tmp.cleanup()

    def make(self):
        return Places(DOOR, on_arrive=lambda away, first, place: self.events.append(
                          ("arrive", None if away is None else round(away), first, place)),
                      on_leave=lambda: self.events.append("leave"), state_file=self.state,
                      clock=self.w.clock, today=self.w.today, wall=self.w.wall,
                      log=self.logged.append)

    def run_for(self, seconds, camera=None, box=None, step=0.5):
        end = self.w.t + seconds
        while self.w.t < end - 1e-9:
            self.w.t += step
            if camera:
                self.p.observe(camera, box)
            self.p.tick()

    def walk_out(self):
        self.p.observe("laptop", DESK)
        self.run_for(1, "laptop", IN_DOOR)
        self.run_for(16)


class PlacesTests(PlacesBase):
    def test_from_the_corner_out_through_the_door(self):
        # walk test 4, 2026-12-04: lost for a few seconds between the desk and the door, so he
        # was already "corner" when the doorway saw him, and the bye never came
        self.p.observe("laptop", DESK)
        self.run_for(6)
        self.assertEqual(self.p.place(), "corner")
        self.run_for(1, "laptop", IN_DOOR)
        self.assertEqual(self.p.place(), "corner")
        self.run_for(16)
        self.assertEqual(self.p.place(), "out")
        self.assertIn("leave", self.events)

    def test_a_corner_without_the_door_stays_the_corner(self):
        self.p.observe("laptop", DESK)
        self.run_for(60)
        self.assertEqual(self.p.place(), "corner")
        self.assertNotIn("leave", self.events)

    def test_every_move_is_logged(self):
        # live retest 2026-12-04: the stamp isn't logged, so a wrong "at your desk" couldn't
        # be traced; each move now prints a line in Appy's terminal
        self.p.observe("laptop", DESK)
        self.run_for(6)
        self.assertEqual(self.logged, ["[presence] unknown -> desk", "[presence] desk -> corner"])

    def test_the_bye_comes_as_he_steps_through_the_door(self):
        # debug run 2026-12-04: he stayed in view "in the doorway" a few steps into the hallway
        # (80-85% of its height), so the bye came 6-7 s after he left, out of earshot
        self.p.observe("laptop", DESK)
        self.p.observe("laptop", IN_DOOR)                     # 90%: in the doorway
        self.assertNotIn("leave", self.events)
        for _ in range(2):                                    # 75%: past it, walking away
            self.w.t += 0.2
            self.p.observe("laptop", THROUGH)
        self.assertEqual(self.p.place(), "out")
        self.assertEqual(self.events.count("leave"), 1)

    def test_seen_down_the_hallway_after_the_bye_is_not_coming_back(self):
        self.p.observe("laptop", DESK)
        self.p.observe("laptop", THROUGH)
        for _ in range(10):
            self.w.t += 0.2
            self.p.observe("laptop", THROUGH)
            self.p.tick()
        self.assertEqual(self.p.place(), "out")
        self.assertEqual(self.events.count("leave"), 1)
        self.assertFalse([e for e in self.events if e[0] == "arrive" and e[1] is not None])
        self.w.t += 30
        self.p.observe("laptop", IN_DOOR)                     # back in the doorway: back
        self.assertEqual(self.p.place(), "doorway")

    def test_first_sighting_is_an_arrival_and_first_of_the_day(self):
        self.p.observe("laptop", DESK)
        self.assertEqual(self.events, [("arrive", None, True, "desk")])
        self.assertEqual(json.loads(self.state.read_text())["last_hello"], "2026-12-04")
        self.assertEqual(self.p.place(), "desk")

    def test_a_restart_the_same_day_is_not_first_of_the_day(self):
        self.p.observe("laptop", DESK)
        again = self.make()
        again.observe("laptop", DESK)
        self.assertEqual(self.events[-1], ("arrive", None, False, "desk"))

    def test_a_corrupt_state_file_is_not_today_and_is_rewritten(self):
        self.state.write_text("{nope")
        self.p.observe("laptop", DESK)
        self.assertTrue(self.events[0][2])
        self.assertEqual(json.loads(self.state.read_text())["last_hello"], "2026-12-04")

    def test_walking_out_the_door_is_leaving_after_2_s(self):
        # the bye comes as he leaves, while he can still hear it (Tudor, live test 2026-12-04)
        self.p.observe("laptop", DESK)
        self.run_for(1, "laptop", IN_DOOR)
        self.run_for(1.5)
        self.assertNotEqual(self.p.place(), "out")
        self.run_for(1)
        self.assertEqual(self.p.place(), "out")
        self.assertFalse(self.p.is_present())
        self.assertEqual(self.events.count("leave"), 1)

    def test_vanishing_away_from_the_door_is_the_corner_never_out(self):
        self.p.observe("laptop", DESK)
        self.run_for(3600, step=5)
        self.assertEqual(self.p.place(), "corner")
        self.assertTrue(self.p.is_present())
        self.assertNotIn("leave", self.events)

    def test_a_moment_unseen_is_not_the_corner(self):
        self.p.observe("laptop", DESK)
        self.run_for(4)
        self.assertEqual(self.p.place(), "desk")
        self.run_for(1.5)
        self.assertEqual(self.p.place(), "corner")

    def test_back_after_leaving_reports_the_time_away(self):
        self.walk_out()
        self.run_for(12 * 60, step=5)
        self.p.observe("laptop", DESK)
        self.assertEqual(self.events[-1][0], "arrive")
        self.assertAlmostEqual(self.events[-1][1], 12 * 60 + 15, delta=3)
        self.assertEqual(self.events[-1][2:], (False, "desk"))
        self.assertTrue(self.p.is_present())

    def test_back_on_a_new_day_is_first_of_the_day(self):
        self.walk_out()
        self.w.day = date(2026, 12, 5)
        self.run_for(60, step=5)
        self.p.observe("laptop", IN_DOOR)
        self.assertEqual(self.events[-1][2:], (True, "doorway"))

    def test_working_past_midnight_is_no_new_hello(self):
        self.p.observe("laptop", DESK)
        self.w.day = date(2026, 12, 5)
        self.run_for(60, "laptop", DESK)
        self.run_for(60)  # to the corner
        self.run_for(60, "bench", BENCH)
        self.run_for(60, "laptop", DESK)
        self.assertEqual(len([e for e in self.events if e[0] == "arrive"]), 1)

    def test_a_friend_alone_changes_nothing(self):
        self.walk_out()
        before = list(self.events)
        self.run_for(600, "laptop", None, step=1)  # only a friend in view: no Tudor box
        self.assertEqual(self.p.place(), "out")
        self.assertEqual(self.events, before)

    def test_starting_unseen_says_nothing(self):
        self.run_for(3600, step=5)
        self.assertEqual(self.events, [])
        self.assertEqual(self.p.place(), "unknown")
        self.assertTrue(self.p.is_present())
        self.assertIsNone(self.p.place_line())

    def test_his_voice_brings_him_back_without_a_hello(self):
        self.walk_out()
        before = list(self.events)
        self.p.heard()
        self.assertEqual(self.p.place(), "corner")
        self.assertEqual(self.events, before)
        self.p.observe("laptop", DESK)
        self.assertEqual(self.events, before)  # no hello after it either: he's been here

    def test_his_voice_before_any_sighting_counts_as_todays_hello(self):
        self.p.heard()
        self.assertEqual(json.loads(self.state.read_text())["last_hello"], "2026-12-04")
        self.p.observe("laptop", DESK)
        self.assertEqual(self.events, [])

    def test_every_change_of_place_and_every_arrival_is_announced(self):
        # for Dummy (robots/): every move, and an arrival once, with its first_today/away_s
        moves = []
        self.p.on_place = lambda place, first, away: moves.append(
            (place, first, None if away is None else round(away)))
        self.p.observe("laptop", DESK)
        self.assertEqual(moves, [("desk", True, None)])  # the arrival, said once
        self.run_for(6)
        self.assertEqual(moves[-1], ("corner", False, None))
        self.run_for(1, "laptop", IN_DOOR)
        self.run_for(16)
        self.assertEqual(moves[-1], ("out", False, None))
        self.w.t += 600
        self.p.observe("laptop", DESK)
        self.assertEqual(moves[-1][:2], ("desk", False))
        self.assertGreaterEqual(moves[-1][2], 600)
        self.assertEqual(len([m for m in moves if m[0] == "desk"]), 2)

    def test_the_workbench_camera_puts_him_at_the_workbench(self):
        self.p.observe("laptop", DESK)
        self.run_for(2, "bench", BENCH)
        self.assertEqual(self.p.place(), "workbench")

    def test_a_body_at_the_bench_is_no_arrival(self):
        # the bench camera sees no face: a body there is him only while he's in the room
        self.walk_out()
        before = list(self.events)
        self.run_for(120, "bench", BENCH, step=1)   # a friend at the bench while he's out
        self.assertEqual(self.p.place(), "out")
        self.assertEqual(self.events, before)
        fresh = self.make()
        fresh.observe("bench", BENCH)               # not seen yet since the start
        self.assertEqual(fresh.place(), "unknown")

    def test_his_voice_then_the_bench(self):
        self.p.heard()
        self.p.observe("bench", BENCH)
        self.assertEqual(self.p.place(), "workbench")

    def test_the_laptop_wins_when_both_see_him(self):
        self.p.observe("bench", BENCH)
        self.p.observe("laptop", DESK)
        self.p.observe("bench", BENCH)
        self.assertEqual(self.p.place(), "desk")

    def test_place_line_and_since(self):
        self.p.observe("laptop", DESK)
        self.w.t += 20 * 60
        self.p.observe("bench", BENCH)
        self.assertEqual(self.p.place_line(), "Tudor is at the workbench (since 10:20).")
        self.assertEqual(self.p.since(), datetime(2026, 12, 4, 10, 20))

    def test_here_for_counts_from_his_return(self):
        self.walk_out()
        self.run_for(60, step=5)
        self.p.observe("laptop", DESK)
        self.run_for(30, "laptop", DESK)
        self.assertAlmostEqual(self.p.here_for(), 30, delta=1)

    def test_walking_in_the_door_is_the_arrival(self):
        self.walk_out()
        self.run_for(11 * 60, step=5)
        self.p.observe("laptop", IN_DOOR)
        self.assertEqual(self.events[-1][0], "arrive")
        self.assertEqual(self.events[-1][3], "doorway")
        self.assertEqual(self.p.place_line(), "Tudor is coming in the door.")
        self.run_for(2, "laptop", DESK)
        self.assertEqual(self.p.place(), "desk")
        self.assertEqual(len([e for e in self.events if e[0] == "arrive"]), 2)

    def test_passing_the_doorway_inside_the_room_is_not_leaving_if_he_is_seen_again(self):
        self.p.observe("laptop", DESK)
        self.run_for(1, "laptop", IN_DOOR)
        self.run_for(1.5)   # under LEAVE_AFTER_S: a longer gap counts as leaving (the quick bye)
        self.run_for(1, "bench", BENCH)  # went to the bench instead
        self.run_for(30, step=1)
        self.assertNotEqual(self.p.place(), "out")
        self.assertNotIn("leave", self.events)

    def test_resume_in_the_room_is_the_corner_and_silent(self):
        self.p.observe("laptop", DESK)
        self.events.clear()
        self.p.pause()
        self.w.t += 600
        self.p.resume()
        self.assertEqual(self.p.place(), "corner")
        self.assertEqual(self.events, [])
        self.p.observe("laptop", DESK)  # seen again in the room: a move, not an arrival
        self.assertEqual(self.p.place(), "desk")
        self.assertEqual(self.events, [])

    def test_out_when_it_went_blind_is_still_out_when_it_sees_again(self):
        # live 13 Dec: he left at 16:03 (the bye), the room went dark, at ~17:30 he came back
        # and the light came on: resume put him in the corner, so no hello, and an opener 26 s
        # after he walked in. Out when it went blind: out until he's seen coming back
        moves = []
        self.p.on_place = lambda place, first, away: moves.append(
            (place, first, None if away is None else round(away)))
        self.p.observe("laptop", DESK)
        self.walk_out()
        self.assertEqual(self.p.place(), "out")
        left = self.events.index("leave")
        self.p.pause()                     # the room goes dark
        self.w.t += 87 * 60
        self.p.resume()                    # the light comes on
        self.assertEqual(self.p.place(), "out")
        self.assertFalse(self.p.is_present())
        self.assertEqual(self.events[left + 1:], [])
        self.p.observe("laptop", DESK)     # then he's seen: the arrival, with the real time away
        arrive = self.events[-1]
        self.assertEqual(arrive[0], "arrive")
        self.assertEqual(arrive[3], "desk")
        self.assertAlmostEqual(arrive[1], 87 * 60 + 15, delta=2)
        self.assertEqual(moves[-1][0], "desk")
        self.assertAlmostEqual(moves[-1][2], 87 * 60 + 15, delta=2)

    def test_not_seen_yet_when_it_went_blind_is_not_seen_yet_after(self):
        # Appy started in a dark room: the first sighting is still the first arrival (no hello:
        # the start greeted him), not a silent corner
        moves = []
        self.p.on_place = lambda place, first, away: moves.append((place, first, away))
        self.p.pause()
        self.w.t += 600
        self.p.resume()
        self.assertEqual(self.p.place(), "unknown")
        self.assertEqual(self.events, [])
        self.p.observe("laptop", DESK)
        self.assertEqual(self.events, [("arrive", None, True, "desk")])
        self.assertEqual(moves, [("desk", True, None)])

    def test_without_a_door_he_can_never_leave(self):
        p = Places(None, on_arrive=lambda *a: None, on_leave=lambda: self.events.append("leave"),
                   state_file=self.state, clock=self.w.clock, today=self.w.today, wall=self.w.wall)
        p.observe("laptop", IN_DOOR)
        self.w.t += 60
        p.tick()
        self.assertEqual(p.place(), "corner")


def at_door(share, x=0.90, width=0.16):
    """A box in the doorway, this share of its height, centred on x."""
    return (x - width / 2, 0.98 - share, x + width / 2, 0.98)


class GoodbyeEvidenceTests(PlacesBase):
    """No goodbye while he's still in the room: the doorway has to show him going out."""

    def frames(self, *boxes, step=0.2):
        """The laptop's frames (None: nobody seen), 5 a second as on the GPU."""
        for box in boxes:
            self.w.t += step
            self.p.observe("laptop", box)
            self.p.tick()

    def assert_no_bye(self):
        self.assertNotIn("leave", self.events)
        self.assertTrue(self.p.is_present())

    def test_one_short_box_while_he_stands_in_the_doorway_is_no_bye(self):
        self.frames(DESK, IN_DOOR, IN_DOOR, THROUGH, IN_DOOR, IN_DOOR, DESK)
        self.assert_no_bye()

    def test_one_odd_box_in_the_doorway_then_unseen_is_no_bye(self):
        for odd in (THROUGH, IN_DOOR):
            with self.subTest(odd=odd):
                self.frames(DESK, DESK, odd)
                self.run_for(30)
                self.assert_no_bye()
                self.assertEqual(self.p.place(), "corner")

    def test_two_odd_boxes_far_apart_in_time_do_not_agree(self):
        self.frames(DESK, THROUGH, *[None] * 8, THROUGH)
        self.run_for(30)
        self.assert_no_bye()

    def test_passing_in_front_of_the_doorway_then_unseen_is_no_bye(self):
        # nearer the camera than the door, he's taller than it
        self.frames(DESK, *[(x, -0.05, x + 0.16, 1.05) for x in (0.78, 0.82, 0.83, 0.84)])
        self.run_for(30)
        self.assert_no_bye()
        self.assertEqual(self.p.place(), "corner")

    def test_passing_close_by_the_doorway_then_unseen_is_no_bye(self):
        # right by the door he's as tall as in it, but moving across it, not into it
        self.frames(DESK, *[at_door(0.92, x) for x in (0.76, 0.82, 0.88, 0.94)])
        self.run_for(30)
        self.assert_no_bye()

    def test_a_flicker_at_the_door_is_no_bye(self):
        self.frames(DESK, IN_DOOR, *[THROUGH, IN_DOOR, None, IN_DOOR] * 5, DESK)
        self.assert_no_bye()
        self.assertEqual(len(self.events), 1)   # the arrival at the start

    def test_a_real_exit_gives_the_bye_at_once(self):
        # walking off through the door each box is shorter; below 80% the watcher drops them
        self.frames(DESK, at_door(0.98), at_door(0.92))
        self.assert_no_bye()
        self.frames(at_door(0.86))
        self.assertEqual(self.events.count("leave"), 1)

    def test_a_real_exit_at_2_frames_a_second_gives_the_bye_in_about_2_s(self):
        # without CUDA only one box is as short as the door: he got shorter all the way to it
        self.frames(DESK, (0.82, -0.12, 0.98, 1.08), (0.82, -0.03, 0.98, 1.03), at_door(0.92),
                    step=0.5)
        self.run_for(2.5)
        self.assertEqual(self.events.count("leave"), 1)

    def test_back_and_forth_on_the_threshold_is_one_bye_and_no_hello(self):
        self.frames(DESK, IN_DOOR, THROUGH, THROUGH)
        self.assertEqual(self.p.place(), "out")
        self.frames(*[IN_DOOR, IN_DOOR, THROUGH, THROUGH] * 5)
        self.assertEqual([e for e in self.events if e == "leave"], ["leave"])
        self.assertEqual(len([e for e in self.events if e[0] == "arrive"]), 1)

    def test_in_the_room_seconds_after_the_bye_he_never_left(self):
        moves = []
        self.p.on_place = lambda place, first, away: moves.append((place, first, away))
        self.frames(DESK, IN_DOOR, THROUGH, THROUGH)
        before = list(self.events)
        self.w.t += 3
        self.p.observe("laptop", DESK)
        self.assertEqual(self.p.place(), "desk")
        self.assertEqual(self.events, before)            # no hello
        self.assertEqual(moves[-1], ("desk", False, None))
        self.assertAlmostEqual(self.p.here_for(), 3.6)   # since the start, not since now

    def test_his_voice_right_after_the_bye_is_no_welcome_back(self):
        self.frames(DESK, IN_DOOR, THROUGH, THROUGH)
        before = list(self.events)
        self.w.t += 1
        self.p.heard()
        self.frames(None, IN_DOOR, DESK)
        self.assertEqual(self.events, before)
        self.assertEqual(self.p.place(), "desk")

    def test_a_short_real_trip_still_gets_its_hello(self):
        self.frames(DESK, IN_DOOR, THROUGH, THROUGH)
        self.w.t += 20
        self.p.observe("laptop", DESK)
        self.assertEqual(self.events[-1][0], "arrive")


if __name__ == "__main__":
    unittest.main()
