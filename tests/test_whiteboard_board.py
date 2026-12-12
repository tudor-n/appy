import unittest

import cv2
import numpy as np

from whiteboard import board

W, H = 960, 540
CORNERS = np.float32([[180, 90], [800, 120], [780, 470], [200, 440]])


def flat_board(w=600, h=400) -> np.ndarray:
    """A white board with dark and coloured strokes."""
    img = np.full((h, w, 3), 245, np.uint8)
    cv2.putText(img, "Fifi plan", (40, 80), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (40, 40, 40), 4)
    cv2.putText(img, "- order PLA", (40, 160), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (200, 60, 30), 3)
    cv2.rectangle(img, (350, 220), (520, 330), (30, 30, 180), 4)
    return img


def scene(glare=True) -> np.ndarray:
    """The board in perspective on a darker, textured wall, with a glare gradient."""
    wall = np.full((H, W, 3), (70, 90, 110), np.uint8)
    rng = np.random.default_rng(1)
    wall = np.clip(wall.astype(int) + rng.integers(-15, 15, wall.shape), 0, 255).astype(np.uint8)
    src = np.float32([[0, 0], [600, 0], [600, 400], [0, 400]])
    m = cv2.getPerspectiveTransform(src, CORNERS)
    warped = cv2.warpPerspective(flat_board(), m, (W, H))
    mask = cv2.warpPerspective(np.full((400, 600), 255, np.uint8), m, (W, H))
    out = wall.copy()
    out[mask > 0] = warped[mask > 0]
    out = (out.astype(float) * 0.8).astype(np.uint8)  # a dim room: the board is greyish
    if glare:
        yy, xx = np.mgrid[0:H, 0:W]
        g = 60 * np.exp(-(((xx - 600) ** 2) + ((yy - 200) ** 2)) / (2 * 120 ** 2))
        out = np.clip(out.astype(float) + g[..., None], 0, 255).astype(np.uint8)
    return out


# T1, the real board (12 Dec): it hangs on a light grey wall as bright as itself, tilted ~20°,
# a third of the frame wide, with a blown-out window, a dark chair, a white sleeve and a poster
LIGHT_CORNERS = np.float32([[450, 80], [690, 165], [635, 318], [400, 232]])


def light_wall() -> np.ndarray:
    rng = np.random.default_rng(3)
    yy, xx = np.mgrid[0:H, 0:W]
    wall = (150 - 20 * xx / W - 10 * yy / H).astype(np.float32)  # light grey, a soft gradient
    img = np.repeat(wall[..., None], 3, axis=2)
    edge = (790 + 25 * np.sin(yy[:, :1] / 40.0)).astype(int)      # the curtain's folds
    img[xx >= edge] = 255                                         # the blown-out window
    img[(xx >= edge - 40) & (xx < edge)] = (70, 75, 80)           # the curtain
    img[:230, :180] = 225                                         # a white sleeve
    cv2.ellipse(img, (90, 420), (150, 190), 0, 0, 360, (30, 25, 25), -1)  # the chair
    poster = np.float32([[270, 30], [415, 75], [370, 195], [250, 160]])
    cv2.fillConvexPoly(img, poster.astype(np.int32), (150, 90, 30))  # blue, saturated
    # the board: as grey as the wall, small writing, an aluminium frame with a shadow under it
    face = np.full((400, 600, 3), 132, np.uint8)
    for i, y in enumerate((70, 130, 190, 250, 310)):
        cv2.putText(face, "some small words " * 2, (40, y), cv2.FONT_HERSHEY_SIMPLEX, 0.7,
                    (60, 60, 160) if i % 2 else (70, 70, 70), 2)
    cv2.rectangle(face, (0, 0), (599, 399), (100, 102, 104), 10)
    m = cv2.getPerspectiveTransform(np.float32([[0, 0], [600, 0], [600, 400], [0, 400]]),
                                    LIGHT_CORNERS)
    shadow = cv2.warpPerspective(np.full((400, 600), 255, np.uint8), m, (W, H),
                                 borderValue=0)
    shadow = np.roll(np.roll(shadow, 3, axis=0), 2, axis=1) > 0
    img[shadow] *= 0.7
    inside = cv2.warpPerspective(np.full((400, 600), 255, np.uint8), m, (W, H)) > 0
    img[inside] = cv2.warpPerspective(face, m, (W, H))[inside]
    img = np.clip(img + rng.normal(0, 3, img.shape), 0, 255).astype(np.uint8)
    return cv2.GaussianBlur(img, (3, 3), 0)


def clutter() -> np.ndarray:
    rng = np.random.default_rng(2)
    img = rng.integers(0, 120, (H, W, 3)).astype(np.uint8)
    return cv2.GaussianBlur(img, (5, 5), 0)


class SharpnessTests(unittest.TestCase):
    def test_the_unblurred_frame_wins(self):
        sharp = scene()
        blurred = [cv2.GaussianBlur(sharp, (0, 0), s) for s in (3, 6)]
        best, scores = board.sharpest([blurred[0], sharp, blurred[1]])
        self.assertIs(best, sharp)
        self.assertEqual(len(scores), 3)
        self.assertGreater(scores[1], scores[0])


class BoardTests(unittest.TestCase):
    def test_the_board_is_found_with_its_corners(self):
        quad = board.board_region(scene())
        self.assertIsNotNone(quad)
        for want in CORNERS:
            d = np.min(np.linalg.norm(quad - want, axis=1))
            self.assertLess(d, 0.03 * W, f"corner {want} not found: {quad}")

    def test_looks_like_board(self):
        self.assertTrue(board.looks_like_board(scene()))
        self.assertFalse(board.looks_like_board(clutter()))
        colourful = np.zeros((H, W, 3), np.uint8)
        colourful[:] = (20, 180, 230)  # a bright orange wall isn't a board
        self.assertFalse(board.looks_like_board(colourful))

    def test_a_white_bench_with_a_dark_mat_is_not_a_board(self):
        """Dummy's bench is a white table with a black mat in the middle (live frame)."""
        bench = np.full((H, W, 3), 225, np.uint8)
        cv2.rectangle(bench, (250, 60), (760, 420), (25, 25, 25), -1)
        self.assertFalse(board.looks_like_board(bench))

    def test_a_board_on_a_light_wall_is_found_by_its_frame(self):
        """T1: the board is as grey as the wall; only its aluminium frame sets it apart."""
        img = light_wall()
        found = board.find_board(img)
        self.assertIsNotNone(found)
        self.assertEqual(found.how, "edges")
        for want in LIGHT_CORNERS:
            d = np.min(np.linalg.norm(found.quad - want, axis=1))
            self.assertLess(d, 0.02 * W, f"corner {want} not found: {found.quad}")
        width, height = found.size
        self.assertAlmostEqual(width, np.linalg.norm(LIGHT_CORNERS[1] - LIGHT_CORNERS[0]), delta=10)
        self.assertAlmostEqual(height, np.linalg.norm(LIGHT_CORNERS[3] - LIGHT_CORNERS[0]), delta=10)
        np.testing.assert_allclose(found.box, (400, 80, 690, 318), atol=10)

    def test_a_blown_out_window_is_not_a_board(self):
        """T1's window: a large, bright, colourless, solid region, all at full white."""
        img = light_wall()
        found = board.find_board(img, ways=("bright",))
        self.assertIsNone(found)
        window = np.full((H, W, 3), 120, np.uint8)
        window[:, 400:] = 255
        self.assertIsNone(board.find_board(window))

    def test_the_bright_way_names_itself(self):
        found = board.find_board(scene())
        self.assertEqual(found.how, "bright")
        self.assertIsNone(board.find_board(scene(), ways=()))

    def test_a_coloured_or_dark_framed_thing_is_not_a_board(self):
        img = light_wall()
        cv2.fillConvexPoly(img, LIGHT_CORNERS.astype(np.int32), (150, 90, 30))  # a poster
        self.assertIsNone(board.find_board(img))
        cv2.fillConvexPoly(img, LIGHT_CORNERS.astype(np.int32), (20, 20, 20))   # a screen
        self.assertIsNone(board.find_board(img))

    def test_in_the_models_box_the_frame_gives_the_corners(self):
        box = [400 / W * 100, 80 / H * 100, 690 / W * 100, 318 / H * 100]  # percent
        found = board.in_box(light_wall(), box)
        self.assertEqual(found.how, "model")
        for want in LIGHT_CORNERS:
            d = np.min(np.linalg.norm(found.quad - want, axis=1))
            self.assertLess(d, 0.02 * W, f"corner {want} not found: {found.quad}")

    def test_in_the_models_box_without_a_frame_the_padded_box(self):
        found = board.in_box(clutter(), [25, 20, 75, 80])
        self.assertIsNone(found.quad)
        self.assertEqual(found.how, "model")
        pad_x, pad_y = 0.5 * W * board.BOX_PAD, 0.6 * H * board.BOX_PAD
        np.testing.assert_allclose(found.box, (0.25 * W - pad_x, 0.2 * H - pad_y,
                                               0.75 * W + pad_x, 0.8 * H + pad_y), atol=1)
        self.assertEqual(found.size, (found.box[2] - found.box[0], found.box[3] - found.box[1]))
        # clipped to the frame
        self.assertEqual(board.in_box(clutter(), [0, 0, 100, 100]).box, (0, 0, W, H))

    def test_a_small_outline_in_the_box_isnt_the_board(self):
        img = clutter()
        cv2.rectangle(img, (420, 230), (540, 310), (200, 200, 200), -1)  # a sticker
        self.assertIsNone(board.in_box(img, [25, 20, 75, 80]).quad)

    def test_the_board_cut_out(self):
        img = light_wall()
        found = board.in_box(img, [25, 20, 75, 80])
        part = board.board_image(img, found)
        self.assertEqual(part.shape[:2], (found.box[3] - found.box[1], found.box[2] - found.box[0]))
        found = board.find_board(img)
        flat = board.board_image(img, found)
        self.assertEqual(flat.shape[1::-1], found.size)
        whole = board.Found(None, (0, 0, W, H), "whole frame")
        self.assertEqual(board.board_image(img, whole).shape, img.shape)

    def test_straighten_makes_an_upright_rectangle(self):
        img = scene()
        flat = board.straighten(img, board.board_region(img))
        h, w = flat.shape[:2]
        tl, tr, br, bl = CORNERS  # its sides' lengths, as the camera sees them
        want = max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl)) / max(
            np.linalg.norm(bl - tl), np.linalg.norm(br - tr))
        self.assertAlmostEqual(w / h, want, delta=0.1 * want)
        self.assertIs(board.straighten(img, None), img)

    def test_clean_whitens_glare_and_keeps_strokes(self):
        img = scene()
        flat = board.clean(board.straighten(img, board.board_region(img)))
        grey = cv2.cvtColor(flat, cv2.COLOR_BGR2GRAY)
        h, w = grey.shape
        # background samples away from the writing, one under the glare
        for y, x in ((int(h * 0.9), int(w * 0.1)), (int(h * 0.3), int(w * 0.75)),
                     (int(h * 0.9), int(w * 0.95))):
            self.assertGreaterEqual(grey[y, x], 235, (y, x))
        self.assertLess(grey.min(), 120)

    def test_crop_pads_and_refuses_nonsense(self):
        img = np.zeros((1000, 1000, 3), np.uint8)
        part = board.crop(img, [10, 10, 50, 50])
        self.assertEqual(part.shape[:2], (460, 460))
        self.assertIsNone(board.crop(img, [50, 50, 50, 50]))
        self.assertIsNone(board.crop(img, "nope"))
        self.assertIsNone(board.crop(img, [0, 0, 100]))

    def test_same_view(self):
        a = scene()
        self.assertGreater(board.same_view(a, a), 0.95)
        self.assertLess(board.same_view(a, clutter()), 0.5)

    def test_to_jpeg(self):
        data = board.to_jpeg(scene())
        self.assertEqual(data[:2], b"\xff\xd8")


if __name__ == "__main__":
    unittest.main()
