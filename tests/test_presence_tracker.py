import unittest

from presence.tracker import Person, Tracker, inside, iou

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
        near = (0.22, 0.20, 0.47, 1.00)  # the stranger walks into him
        tracks = self.tr.update([Person(DESK, None), Person(near, None)], 0.2)
        self.assertGreaterEqual(iou(DESK, near), 0.1)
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
        tracks = self.tr.update([Person(moved(DESK, 0.03), None)], 2.0 + 3.1)
        self.assertEqual(tracks[0].identity, "unknown")

    def test_a_new_person_elsewhere_is_not_him(self):
        self.tr.update([Person(DESK, True)], 0.0)
        self.tr.update([], 2.1)
        tracks = self.tr.update([Person(LEFT, None)], 2.5)
        self.assertEqual(tracks[0].identity, "unknown")

    def test_a_name_is_rechecked_every_10_s(self):
        self.tr.update([Person(DESK, True)], 0.0)
        self.tr.update([Person(DESK, None)], 5.0)
        self.assertFalse(self.tr.needs_faces(5.0))
        self.tr.update([Person(DESK, None)], 10.0)
        self.assertTrue(self.tr.needs_faces(10.1))
        tracks = self.tr.update([Person(DESK, False)], 10.1)
        self.assertEqual(tracks[0].identity, "other")

    def test_nobody_needs_no_faces(self):
        self.assertFalse(self.tr.needs_faces(0.0))

    def test_inside_and_iou(self):
        self.assertAlmostEqual(inside((0, 0, 1, 1), (0, 0, 0.5, 1)), 0.5)
        self.assertAlmostEqual(iou(DESK, DESK), 1.0)
        self.assertEqual(iou(DESK, (0.7, 0, 0.9, 1)), 0.0)
        self.assertEqual(inside((0, 0, 0, 0), DESK), 0.0)  # an empty box is nowhere


if __name__ == "__main__":
    unittest.main()
