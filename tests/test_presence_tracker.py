import unittest

from presence.tracker import Person, Tracker, inside, iou, merge_nested

DESK = (0.30, 0.20, 0.60, 1.00)
LEFT = (0.05, 0.20, 0.30, 1.00)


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
        self.assertEqual(tracks[0].identity, "other")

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
