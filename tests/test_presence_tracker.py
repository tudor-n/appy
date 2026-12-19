import unittest

from presence.tracker import Person, Tracker, inside, iou, merge_nested

DESK = (0.30, 0.20, 0.60, 1.00)
LEFT = (0.05, 0.20, 0.30, 1.00)
AT_DESK = (0.00, 0.41, 0.80, 0.99)       # sitting at the desk, right in front of the laptop
DOORWAY = (0.29, 0.54, 0.36, 0.84)       # Gabi in the doorway, 18 Dec 2026
CORNER_EDGE = (0.80, 0.44, 1.00, 0.99)   # him at the right edge, on his way into the corner
CORNER_EXIT = (0.93, 0.40, 1.00, 0.95)   # someone stepping out of the corner


def walk(a, b, n):
    """n steps from box a to box b."""
    return [tuple(a[i] + (b[i] - a[i]) * k / n for i in range(4)) for k in range(n + 1)]


def moved(box, dx):
    return (box[0] + dx, box[1], box[2] + dx, box[3])


class TrackerTests(unittest.TestCase):
    def setUp(self):
        self.tr = Tracker()

    def test_a_face_names_the_track_and_it_keeps_the_name_while_his_back_is_turned(self):
        tracks = self.tr.update([Person(DESK, True)], 0.0)
        self.assertEqual(tracks[0].identity, "tudor")
        first = self.tr.tudor().id
        for i in range(1, 5):
            tracks = self.tr.update([Person(moved(DESK, 0.02 * i), None)], 0.2 * i)
            self.assertEqual(tracks[0].identity, "tudor")
        self.assertEqual(self.tr.tudor().id, first)

    def test_a_track_unseen_for_2_s_is_gone(self):
        self.tr.update([Person(DESK, True)], 0.0)
        self.tr.update([], 1.9)
        self.assertIsNotNone(self.tr.tudor())  # a missed frame or two is no loss
        self.tr.update([], 2.1)
        self.assertIsNone(self.tr.tudor())
        self.assertEqual(self.tr.last_tudor_box(), DESK)

    def test_a_stranger_is_other_and_never_tudor(self):
        tracks = self.tr.update([Person(DESK, False)], 0.0)
        self.assertEqual(tracks[0].identity, "other")
        self.assertIsNone(self.tr.tudor())

    def test_two_overlapping_people_both_lose_their_names(self):
        self.tr.update([Person(DESK, True), Person(LEFT, False)], 0.0)
        near = (0.12, 0.20, 0.37, 1.00)  # the stranger walks into him
        tracks = self.tr.update([Person(DESK, None), Person(near, None)], 0.2)
        self.assertGreaterEqual(iou(DESK, near), 0.1)
        self.assertGreaterEqual(iou(LEFT, near), 0.3)   # the same stranger, a step closer
        self.assertEqual({t.identity for t in tracks}, {"unknown"})
        self.assertIsNone(self.tr.tudor())
        self.assertTrue(self.tr.needs_faces(0.2))

    def test_he_is_picked_up_again_where_the_tracker_lost_him(self):
        self.tr.update([Person(DESK, True)], 0.0)
        self.tr.update([], 2.1)  # lost: unseen for over 2 s (it counts as lost from 2.0)
        tracks = self.tr.update([Person(moved(DESK, 0.03), None)], 2.0 + 2.9)
        self.assertEqual(tracks[0].identity, "tudor")

    def test_too_late_to_pick_him_up_again(self):
        self.tr.update([Person(DESK, True)], 0.0)
        self.tr.update([], 2.1)  # lost
        tracks = self.tr.update([Person(moved(DESK, 0.03), None)], 2.0 + 6.1)
        self.assertEqual(tracks[0].identity, "unknown")

    def test_a_new_person_while_he_is_in_view_is_not_him(self):
        self.tr.update([Person(DESK, True)], 0.0)
        tracks = self.tr.update([Person(DESK, None), Person(LEFT, None)], 0.2)
        self.assertEqual([t.identity for t in tracks], ["tudor", "unknown"])

    def test_a_name_is_rechecked_every_10_s(self):
        self.tr.update([Person(DESK, True)], 0.0)
        self.tr.update([Person(DESK, None)], 5.0)
        self.assertFalse(self.tr.needs_faces(5.0))
        self.tr.update([Person(DESK, None)], 10.0)
        self.assertTrue(self.tr.needs_faces(10.1))
        tracks = self.tr.update([Person(DESK, False)], 10.1)
        self.assertEqual(tracks[0].identity, "tudor")       # one misread is only a doubt
        tracks = self.tr.update([Person(DESK, False)], 12.2)
        self.assertEqual(tracks[0].identity, "other")       # two in a row: someone else

    def test_one_misread_of_his_face_is_only_a_doubt(self):
        # live test 2026-12-04: turning to the door, one check read his face as someone else's,
        # the track walked out as "other" and there was no bye
        self.tr.update([Person(DESK, True)], 0.0)
        tracks = self.tr.update([Person(moved(DESK, 0.02), False)], 0.2)
        self.assertEqual(tracks[0].identity, "tudor")
        self.assertFalse(self.tr.needs_faces(1.0))
        for i in range(2, 12):                               # back turned, walking off
            tracks = self.tr.update([Person(moved(DESK, 0.02 * i), None)], 0.2 * i)
        self.assertEqual(tracks[0].identity, "tudor")
        self.assertTrue(self.tr.needs_faces(2.3))           # a second look soon

    def test_his_face_again_clears_the_doubt(self):
        self.tr.update([Person(DESK, True)], 0.0)
        self.tr.update([Person(DESK, False)], 0.2)
        self.tr.update([Person(DESK, True)], 2.4)
        tracks = self.tr.update([Person(DESK, False)], 12.6)
        self.assertEqual(tracks[0].identity, "tudor")       # a fresh doubt, not the second

    def test_walking_off_with_his_back_turned_alone_is_still_him(self):
        # walk test 2026-12-04: lost at the desk, then a lone back-turned person in the doorway
        self.tr.update([Person(DESK, True)], 0.0)
        self.tr.update([], 2.1)
        door = (0.82, 0.30, 0.95, 0.75)   # nowhere near where he was lost
        tracks = self.tr.update([Person(door, None)], 3.0)
        self.assertEqual(tracks[0].identity, "tudor")

    def test_lost_on_the_way_to_the_door_he_is_still_him_there(self):
        # walk test 4: last seen 14:07:48 by the desk, a lone person in the doorway 14:07:53
        self.tr.update([Person(DESK, True)], 0.0)
        self.tr.update([], 2.1)
        tracks = self.tr.update([Person((0.82, 0.30, 0.95, 0.75), None)], 5.5)
        self.assertEqual(tracks[0].identity, "tudor")

    def test_long_after_losing_him_a_lone_person_is_not_him(self):
        self.tr.update([Person(DESK, True)], 0.0)
        self.tr.update([], 2.1)
        tracks = self.tr.update([Person((0.82, 0.30, 0.95, 0.75), None)], 9.0)
        self.assertEqual(tracks[0].identity, "unknown")

    # The room, seen from the laptop at the desk, facing the door: the doorway in the middle,
    # the workbench at the left of the view, and the printer/whiteboard corner past its right
    # edge, the one place it can't see. Real boxes from the debug logs, 18 Dec 2026.

    def test_lost_at_the_desk_a_lone_person_in_the_doorway_is_him(self):
        # at the desk his box fills the frame and touches its left edge: that's no way out
        self.tr.update([Person(AT_DESK, True)], 0.0)
        self.tr.update([], 2.1)
        tracks = self.tr.update([Person(DOORWAY, None)], 4.0)
        self.assertEqual(tracks[0].identity, "tudor")

    def test_lost_leaning_to_the_right_is_not_the_corner(self):
        self.tr.update([Person((0.20, 0.30, 1.00, 0.99), True)], 0.0)
        self.tr.update([], 2.1)
        tracks = self.tr.update([Person(DOORWAY, None)], 4.0)
        self.assertEqual(tracks[0].identity, "tudor")

    def test_gone_into_the_corner_a_lone_newcomer_in_the_doorway_is_not_him(self):
        # live 18 Dec 2026: he was in the corner, slipping in and out of the right edge of the
        # view, when Gabi came in the door alone: Gabi got his name, and walking back out was
        # his bye
        self.into_the_corner()
        tracks = self.tr.update([Person(DOORWAY, None)], 3.0)
        self.assertEqual(tracks[0].identity, "unknown")
        self.assertIsNone(self.tr.tudor())

    def test_out_of_the_corner_is_him_however_long_he_was_in_it(self):
        self.into_the_corner()
        tracks = self.tr.update([Person(CORNER_EXIT, None)], 600.0)
        self.assertEqual(tracks[0].identity, "tudor")

    def test_out_of_the_corner_is_him_with_a_visitor_in_the_room(self):
        self.into_the_corner()
        t = 3.0
        while t < 30.0:                          # the visitor waits in the doorway, 5 fps
            self.tr.update([Person(DOORWAY, None)], t)
            t += 0.2
        tracks = self.tr.update([Person(DOORWAY, None), Person(CORNER_EXIT, None)], t)
        names = {t.box: t.identity for t in tracks}
        self.assertEqual(names, {DOORWAY: "unknown", CORNER_EXIT: "tudor"})

    def test_someone_else_into_the_corner_too_then_whoever_comes_out_is_not_named(self):
        self.into_the_corner()
        t, box = 3.0, DOORWAY
        while box[2] < 1.0:                      # the visitor walks over...
            self.assertEqual(self.tr.update([Person(box, None)], t)[0].identity, "unknown")
            t, box = t + 0.2, moved(box, min(0.02, 1.0 - box[2]))
        self.tr.update([Person(box, None)], t)
        self.tr.update([], t + 2.1)              # ...and into the corner
        tracks = self.tr.update([Person(CORNER_EXIT, None)], 30.0)
        self.assertEqual(tracks[0].identity, "unknown")

    def test_while_someone_is_missing_a_box_at_the_corner_is_not_named(self):
        # the visitor dropped by the detector on the way to the corner, picked up again there
        self.into_the_corner()
        self.tr.update([Person(DOORWAY, None)], 3.0)
        tracks = self.tr.update([Person(CORNER_EXIT, None)], 3.4)
        self.assertEqual(tracks[0].identity, "unknown")
        self.tr.update([], 5.5)
        tracks = self.tr.update([Person(CORNER_EXIT, None)], 7.0)   # ...or after losing them
        self.assertEqual(tracks[0].identity, "unknown")

    def test_someone_who_went_into_the_corner_before_him_is_not_him_coming_out(self):
        # showing someone the whiteboard: the visitor goes in first, he follows, and the visitor
        # steps out first (review, 19 Dec 2026: their walk to the door was his bye)
        visitor = walk((0.62, 0.45, 0.77, 0.95), (0.86, 0.45, 1.00, 0.95), 6)
        t = 0.0
        self.tr.update([Person(AT_DESK, True), Person(visitor[0], False)], t)
        for box in visitor[1:]:
            t += 0.2
            self.tr.update([Person(AT_DESK, None), Person(box, None)], t)
        for _ in range(15):                      # the visitor is lost in there
            t += 0.2
            self.tr.update([Person(AT_DESK, None)], t)
        for box in walk(AT_DESK, CORNER_EDGE, 12)[1:]:
            t += 0.2
            self.tr.update([Person(box, None)], t)
        self.tr.update([], t + 2.1)
        tracks = self.tr.update([Person(CORNER_EXIT, None)], 30.0)
        self.assertEqual(tracks[0].identity, "unknown")

    def test_out_of_the_corner_one_other_face_renames_at_once(self):
        self.into_the_corner()
        self.tr.update([Person(CORNER_EXIT, None)], 30.0)
        tracks = self.tr.update([Person(CORNER_EXIT, False)], 30.2)
        self.assertEqual(tracks[0].identity, "other")

    def test_at_the_whiteboard_half_in_view_he_keeps_his_name(self):
        # standing at the corner's edge writing, not moving: a chair doesn't stand there
        self.into_the_corner()
        t = 20.0
        while t < 40.0:
            self.assertEqual(self.tr.update([Person(CORNER_EXIT, None)], t)[0].identity, "tudor")
            t += 0.2
        for box in walk(CORNER_EXIT, DOORWAY, 20)[1:]:
            t += 0.2
            tracks = self.tr.update([Person(box, None)], t)
        self.assertEqual(tracks[0].identity, "tudor")

    def test_lost_just_short_of_the_edge_is_the_corner_too(self):
        self.tr.update([Person((0.78, 0.44, 0.96, 0.99), True)], 0.0)
        self.tr.update([], 2.1)
        tracks = self.tr.update([Person(DOORWAY, None)], 3.0)
        self.assertEqual(tracks[0].identity, "unknown")

    def test_his_name_lost_to_a_visitor_walking_into_him_ends_the_corner(self):
        self.into_the_corner()
        self.tr.update([Person(AT_DESK, True), Person((0.82, 0.40, 0.94, 0.99), None)], 30.0)
        self.tr.update([Person(AT_DESK, None), Person((0.76, 0.40, 0.90, 0.99), None)], 30.2)
        tracks = self.tr.update([Person(AT_DESK, None), Person((0.70, 0.40, 0.84, 0.99), None)],
                                30.4)
        self.assertEqual({t.identity for t in tracks}, {"unknown"})   # names dropped: overlap
        self.tr.update([], 32.5)
        tracks = self.tr.update([Person(CORNER_EXIT, None)], 300.0)
        self.assertEqual(tracks[0].identity, "unknown")

    def test_his_face_anywhere_ends_the_corner(self):
        self.into_the_corner()
        self.tr.update([Person(AT_DESK, True)], 30.0)   # he got past the camera unseen
        self.tr.update([], 32.1)
        self.tr.update([Person(CORNER_EXIT, None)], 300.0)
        self.assertIsNone(self.tr.tudor())

    def test_a_name_from_being_alone_is_not_passed_on(self):
        # 16:56 log, 18 Dec 2026: the visitor who got his name was lost and picked up again,
        # a second wrong bye
        self.lose_him()
        self.assertEqual(self.tr.update([Person(DOORWAY, None)], 3.0)[0].identity, "tudor")
        self.tr.update([], 5.1)
        tracks = self.tr.update([Person(DOORWAY, None)], 6.0)
        self.assertEqual(tracks[0].identity, "unknown")

    def test_a_name_followed_from_where_he_was_lost_is_passed_on(self):
        self.lose_him()
        self.tr.update([Person(DESK, None)], 3.0)      # back where he was lost
        self.tr.update([], 5.1)
        tracks = self.tr.update([Person(DOORWAY, None)], 6.0)
        self.assertEqual(tracks[0].identity, "tudor")

    def test_a_name_from_getting_up_is_passed_on(self):
        # walk test 4: the box that walks off from the desk takes his name, and is lost on the
        # way to the door
        self.test_getting_up_when_his_box_vanishes_the_walker_is_him()
        self.tr.update([], 4.1)
        tracks = self.tr.update([Person(DOORWAY, None)], 6.0)
        self.assertEqual(tracks[0].identity, "tudor")

    def test_a_name_from_being_alone_stays_a_guess_when_the_box_splits(self):
        # the alone-named box "gets up": the walker inherits a guess, not a name to pass on
        self.tr.update([Person(DOORWAY, True)], 0.0)
        self.tr.update([], 2.1)
        tracks = self.tr.update([Person((0.00, 0.41, 0.80, 0.99), None)], 3.0)
        self.assertEqual((tracks[0].identity, tracks[0].named_by), ("tudor", "alone"))
        chair = (0.30, 0.47, 0.74, 0.99)
        tracks, t = self.run_frames([
            [(0.03, 0.39, 0.80, 0.99)],
            [(0.14, 0.47, 0.89, 0.99), (0.46, 0.48, 0.72, 0.77)],
            [(0.14, 0.47, 0.89, 0.99), chair, (0.03, 0.11, 0.37, 0.99)],
            [chair, (0.06, 0.20, 0.33, 0.99)], [chair, (0.09, 0.28, 0.30, 0.99)],
            [(0.17, 0.33, 0.35, 0.96)], [(0.24, 0.38, 0.38, 0.94)],
            [(0.30, 0.43, 0.40, 0.84)], [(0.33, 0.45, 0.42, 0.77)]], start=3.2)
        self.assertEqual(tracks[0].identity, "tudor")
        self.tr.update([], t + 2.1)
        tracks = self.tr.update([Person(DOORWAY, None)], t + 3.0)
        self.assertEqual(tracks[0].identity, "unknown")

    def test_one_other_face_renames_a_name_from_being_alone(self):
        self.lose_him()
        self.tr.update([Person(DOORWAY, None)], 3.0)
        tracks = self.tr.update([Person(DOORWAY, False)], 3.2)
        self.assertEqual(tracks[0].identity, "other")

    def test_while_he_is_at_the_bench_a_lone_newcomer_is_not_him(self):
        # the bench camera only sees him sitting right at the bench
        self.lose_him()
        tracks = self.tr.update([Person(DOORWAY, None)], 3.0, elsewhere=True)
        self.assertEqual(tracks[0].identity, "unknown")

    def into_the_corner(self):
        self.tr.update([Person(CORNER_EDGE, True)], 0.0)
        self.tr.update([], 2.1)

    def lose_him(self):
        self.tr.update([Person(DESK, True)], 0.0)
        self.tr.update([], 2.1)

    def test_the_pushed_out_chair_never_keeps_his_name(self):
        # live test, 2026-12-04: he walked to the corner, the chair he'd pushed out turned up
        # alone, got his name, and with no face to correct it he was "at the desk" all along
        self.lose_him()
        chair = (0.34, 0.49, 0.64, 0.99)
        self.assertEqual(self.tr.update([Person(chair, None)], 3.0)[0].identity, "tudor")
        self.tr.update([Person(chair, None)], 5.0)
        self.assertEqual(self.tr.update([Person(chair, None)], 6.1)[0].identity, "unknown")
        self.assertIsNone(self.tr.tudor())

    def test_walking_off_with_no_face_keeps_the_name_for_10_s(self):
        self.lose_him()
        for i in range(21):   # walking, back turned
            t = 3.0 + i * 0.5
            tracks = self.tr.update([Person(moved(DESK, 0.02 * (i % 2)), None)], t)
            if t < 12.9:
                self.assertEqual(tracks[0].identity, "tudor", t)
        self.assertEqual(tracks[0].identity, "unknown")

    def test_his_face_makes_a_picked_up_name_stick(self):
        self.lose_him()
        self.tr.update([Person(DESK, None)], 3.0)
        self.tr.update([Person(DESK, True)], 4.0)
        for t in (8.0, 12.0, 16.0, 20.0):
            tracks = self.tr.update([Person(DESK, None)], t)
        self.assertEqual(tracks[0].identity, "tudor")

    def test_his_name_does_not_stay_on_the_chair_he_walked_away_from(self):
        # live retest 2026-12-04: named by his face at the desk, the track slid onto the chair
        # as he walked off, and a face-backed name never went stale: "at your desk" from the
        # whiteboard corner
        chair = (0.34, 0.49, 0.64, 0.99)
        self.tr.update([Person(DESK, True)], 0.0)
        t = 0.5
        while t < 19.9:
            tracks = self.tr.update([Person(chair, None)], t)
            self.assertEqual(tracks[0].identity, "tudor", t)
            t += 0.5
        self.assertEqual(self.tr.update([Person(chair, None)], 20.5)[0].identity, "unknown")

    def test_sitting_still_his_face_keeps_his_name(self):
        for i in range(13):
            t = i * 5.0
            tracks = self.tr.update([Person(DESK, True if i % 2 == 0 else None)], t)
        self.assertEqual(tracks[0].identity, "tudor")

    def test_moving_about_with_his_back_turned_keeps_his_name(self):
        self.tr.update([Person(DESK, True)], 0.0)
        for i in range(1, 61):
            tracks = self.tr.update([Person(moved(DESK, 0.03 * (i % 4)), None)], i * 0.5)
        self.assertEqual(tracks[0].identity, "tudor")

    def run_frames(self, frames, start=0.0, step=0.2):
        t, tracks = start, []
        for people in frames:
            tracks = self.tr.update([Person(b, None) for b in people], t)
            t += step
        return tracks, t

    def test_getting_up_the_box_that_walks_off_is_him_not_the_chair(self):
        # debug run, exit 2 (2026-12-04): his name stayed on the chair, he walked out "unknown"
        seated, chair = (0.01, 0.39, 0.77, 0.99), (0.46, 0.48, 0.73, 0.99)
        self.tr.update([Person(seated, True)], 0.0)
        tracks, t = self.run_frames([
            [(0.22, 0.42, 0.99, 0.99)], [(0.24, 0.43, 0.80, 0.99)],
            [(0.24, 0.43, 0.80, 0.99), (0.00, 0.09, 0.28, 1.00)],
            [chair, (0.10, 0.20, 0.32, 0.99)], [chair, (0.18, 0.29, 0.36, 0.99)],
            [chair, (0.22, 0.33, 0.40, 0.95)], [chair, (0.26, 0.35, 0.42, 0.93)],
            [chair, (0.29, 0.37, 0.43, 0.92)], [chair, (0.31, 0.42, 0.43, 0.84)],
            [chair, (0.33, 0.45, 0.41, 0.77)]], start=0.2)
        names = {tr.box: tr.identity for tr in tracks}
        self.assertEqual(names[(0.33, 0.45, 0.41, 0.77)], "tudor")
        self.assertEqual(names[chair], "unknown")

    def test_getting_up_when_his_box_vanishes_the_walker_is_him(self):
        # debug run, exit 3: his box went, the walking box was already "someone new"
        self.tr.update([Person((0.00, 0.41, 0.80, 0.99), True)], 0.0)
        chair = (0.30, 0.47, 0.74, 0.99)
        tracks, t = self.run_frames([
            [(0.03, 0.39, 0.80, 0.99)],
            [(0.14, 0.47, 0.89, 0.99), (0.46, 0.48, 0.72, 0.77)],
            [(0.14, 0.47, 0.89, 0.99), chair, (0.03, 0.11, 0.37, 0.99)],
            [chair, (0.06, 0.20, 0.33, 0.99)], [chair, (0.09, 0.28, 0.30, 0.99)],
            [(0.17, 0.33, 0.35, 0.96)], [(0.24, 0.38, 0.38, 0.94)],
            [(0.30, 0.43, 0.40, 0.84)], [(0.33, 0.45, 0.42, 0.77)]], start=0.2)
        self.assertEqual(tracks[0].identity, "tudor")

    def test_someone_walking_past_him_does_not_take_his_name_for_long(self):
        # a split that isn't him: his face settles it
        self.tr.update([Person(DESK, True)], 0.0)
        passer = [(0.55 + 0.04 * i, 0.15, 0.80 + 0.04 * i, 1.0) for i in range(6)]
        for i, b in enumerate(passer):
            self.tr.update([Person(DESK, None), Person(b, None)], 0.2 * (i + 1))
        tracks = self.tr.update([Person(DESK, True), Person((0.80, 0.15, 1.0, 1.0), None)], 1.4)
        names = {tr.box: tr.identity for tr in tracks}
        self.assertEqual(names[DESK], "tudor")
        self.assertEqual(names[(0.80, 0.15, 1.0, 1.0)], "unknown")

    def test_two_new_people_after_losing_him_are_not_named(self):
        self.tr.update([Person(DESK, True)], 0.0)
        self.tr.update([], 2.1)
        tracks = self.tr.update([Person((0.82, 0.3, 0.95, 0.75), None), Person(LEFT, None)], 3.0)
        self.assertEqual({t.identity for t in tracks}, {"unknown"})

    def test_someone_else_is_rechecked_after_2_s(self):
        # a far-away face misread as someone else must not stick for 10 s (walk test)
        self.tr.update([Person(DESK, False)], 0.0)
        self.tr.update([Person(DESK, None)], 1.5)
        self.assertFalse(self.tr.needs_faces(1.5))
        self.tr.update([Person(DESK, None)], 2.1)
        self.assertTrue(self.tr.needs_faces(2.1))

    def test_a_box_inside_another_is_the_same_person(self):
        # standing up gave 2-3 overlapping boxes for one person (walk test)
        body, torso = (0.3, 0.1, 0.6, 1.0), (0.32, 0.15, 0.58, 0.6)
        self.assertEqual(merge_nested([torso, body]), [body])
        self.assertEqual(merge_nested([DESK, LEFT]), [DESK, LEFT])

    def test_something_popping_up_beside_him_does_not_cost_him_his_name(self):
        # walk test 3, 2026-12-04: standing up gave a second box (the pushed-out chair) that
        # overlapped him, both names were dropped, and he walked out "unknown": no bye
        self.tr.update([Person(DESK, True)], 0.0)
        chair = (0.45, 0.55, 0.75, 0.99)
        for t in (0.5, 1.0):
            tracks = self.tr.update([Person(DESK, None), Person(chair, None)], t)
            self.assertEqual({tr.box: tr.identity for tr in tracks},
                             {DESK: "tudor", chair: "unknown"})

    def test_nobody_needs_no_faces(self):
        self.assertFalse(self.tr.needs_faces(0.0))

    def test_inside_and_iou(self):
        self.assertAlmostEqual(inside((0, 0, 1, 1), (0, 0, 0.5, 1)), 0.5)
        self.assertAlmostEqual(iou(DESK, DESK), 1.0)
        self.assertEqual(iou(DESK, (0.7, 0, 0.9, 1)), 0.0)
        self.assertEqual(inside((0, 0, 0, 0), DESK), 0.0)  # an empty box is nowhere


if __name__ == "__main__":
    unittest.main()
