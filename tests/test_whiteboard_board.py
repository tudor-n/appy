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
