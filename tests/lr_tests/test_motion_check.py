"""The "image did not move" check (lobster_roll/advance/motion_check.py) on its own. The check on a
scanning roll, with the simulators' live view, is in test_roll_scan.py."""

import unittest

import numpy as np
from PySide6.QtGui import QImage

from lobster_roll.advance import motion_check
from lobster_roll.advance.strategy import Verdict


def picture(seed: int, shape=(240, 360)) -> np.ndarray:
    return np.random.default_rng(seed).integers(0, 256, (*shape, 3), dtype=np.uint8)


def qimage(a: np.ndarray) -> QImage:
    h, w, _ = a.shape
    return QImage(np.ascontiguousarray(a).data, w, h, 3 * w, QImage.Format.Format_RGB888).copy()


class MotionCheckTest(unittest.TestCase):

    def test_the_same_picture_is_a_jam(self):
        a = picture(1)
        c = motion_check.check(a, a.copy())
        assert c is not None
        self.assertEqual(c.verdict, Verdict.JAM)
        self.assertIsNone(c.offset_mm)
        self.assertEqual(c.reason, motion_check.JAM_TEXT)
        self.assertEqual(motion_check.difference(a, a), 0.0)

    def test_live_view_noise_alone_is_still_a_jam(self):
        a = picture(1).astype(np.int16)
        noisy = np.clip(a + np.random.default_rng(2).normal(0, 6, a.shape), 0, 255).astype(np.uint8)
        d = motion_check.difference(a.astype(np.uint8), noisy)
        assert d is not None
        self.assertLess(d, motion_check.THRESHOLD)
        self.assertIsNotNone(motion_check.check(a.astype(np.uint8), noisy))

    def test_another_picture_moved(self):
        self.assertIsNone(motion_check.check(picture(1), picture(2)))

    def test_a_qimage_is_compared_like_an_array(self):
        a, b = picture(1), picture(2)
        d_image, d_array = motion_check.difference(qimage(a), qimage(b)), motion_check.difference(a, b)
        assert d_image is not None and d_array is not None
        self.assertAlmostEqual(d_image, d_array, places=2)
        c = motion_check.check(qimage(a), qimage(a))
        assert c is not None
        self.assertEqual(c.verdict, Verdict.JAM)

    def test_nothing_to_compare_is_no_verdict(self):
        a = picture(1)
        for before, after in ((None, a), (a, None), (None, None), (QImage(), a), (a, picture(1, (120, 180)))):
            with self.subTest(before=type(before).__name__, after=type(after).__name__):
                self.assertIsNone(motion_check.check(before, after))

    def test_float_images_count_from_0_to_1(self):
        a = picture(1)
        d_int, d_float = motion_check.difference(a, picture(2)), motion_check.difference(a / 255.0, picture(2) / 255.0)
        assert d_int is not None and d_float is not None
        self.assertAlmostEqual(d_int, d_float, places=5)


if __name__ == "__main__":
    unittest.main()
