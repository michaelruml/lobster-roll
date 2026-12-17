"""Cut strips and leaders (lobster_roll/advance/strip.py): which strips cross from the first transport
section to the second, how much leader a short one needs, and where its first frame sits."""

import unittest

from lobster_roll.advance import strip
from lobster_roll.advance.strip import (
    StripCheck,
    check_strip,
    first_frame_offset_mm,
    leader_needed_mm,
    strip_length_mm,
)


class ConstantsTest(unittest.TestCase):
    def test_lengths(self):
        self.assertEqual(strip.NIP_SPACING_MM, 203.0)
        self.assertEqual(strip.GRIP_MARGIN_MM, 6.0)
        self.assertEqual(strip.MIN_STRIP_MM, 215.0)          # 203 + 2 × 6
        self.assertEqual(strip.RECOMMENDED_STRIP_MM, 228.0)  # 6 × 38


class StripLengthTest(unittest.TestCase):
    def test_frames_times_pitch(self):
        self.assertEqual(strip_length_mm(6, 38.0), 228.0)
        self.assertEqual(strip_length_mm(2, 77.0), 154.0)
        self.assertEqual(strip_length_mm(0, 38.0), 0.0)

    def test_negative_is_refused(self):
        with self.assertRaises(ValueError):
            strip_length_mm(-1, 38.0)
        with self.assertRaises(ValueError):
            strip_length_mm(6, -38.0)


class LeaderNeededTest(unittest.TestCase):
    def test_none_from_228_mm(self):
        self.assertEqual(leader_needed_mm(228.0), 0.0)
        self.assertEqual(leader_needed_mm(6 * 38.0), 0.0)
        self.assertEqual(leader_needed_mm(300.0), 0.0)

    def test_215_minus_strip_rounded_up_to_10_mm(self):
        self.assertEqual(leader_needed_mm(154.0), 70.0)      # 6×7, 2 frames: 61 → 70 (the kit's leader)
        self.assertEqual(leader_needed_mm(188.0), 30.0)      # 6×4.5, 4 frames: 27 → 30
        self.assertEqual(leader_needed_mm(189.0), 30.0)      # 6×6, 3 frames: 26 → 30
        self.assertEqual(leader_needed_mm(184.0), 40.0)      # 6×9, 2 frames: 31 → 40
        self.assertEqual(leader_needed_mm(195.0), 20.0)      # exactly 20 stays 20
        self.assertEqual(leader_needed_mm(0.0), 220.0)

    def test_at_least_10_mm_below_228(self):
        self.assertEqual(leader_needed_mm(215.0), 10.0)
        self.assertEqual(leader_needed_mm(227.9), 10.0)

    def test_negative_is_refused(self):
        with self.assertRaises(ValueError):
            leader_needed_mm(-1.0)


class CheckStripTest(unittest.TestCase):
    def test_ok_from_228_mm_in_total(self):
        self.assertIs(check_strip(228.0), StripCheck.OK)
        self.assertIs(check_strip(6 * 38.0, 0.0), StripCheck.OK)
        self.assertIs(check_strip(154.0, 80.0), StripCheck.OK)
        self.assertIs(check_strip(400.0), StripCheck.OK)

    def test_short_between_215_and_228_mm(self):
        self.assertIs(check_strip(215.0), StripCheck.SHORT)
        self.assertIs(check_strip(154.0, 70.0), StripCheck.SHORT)     # 224 mm
        self.assertIs(check_strip(227.9), StripCheck.SHORT)

    def test_refused_under_215_mm(self):
        self.assertIs(check_strip(214.9), StripCheck.REFUSED)
        self.assertIs(check_strip(154.0), StripCheck.REFUSED)
        self.assertIs(check_strip(154.0, 60.0), StripCheck.REFUSED)   # 214 mm

    def test_the_needed_leader_always_crosses(self):
        for tenths in range(0, 2400, 7):
            length = tenths / 10
            with self.subTest(strip=length):
                self.assertIsNot(check_strip(length, leader_needed_mm(length)), StripCheck.REFUSED)

    def test_values_are_the_spec_words(self):
        self.assertEqual([c.value for c in StripCheck], ["ok", "short", "refused"])

    def test_negative_is_refused(self):
        with self.assertRaises(ValueError):
            check_strip(228.0, -1.0)


class FirstFrameOffsetTest(unittest.TestCase):
    def test_leader_plus_half_a_frame(self):
        self.assertEqual(first_frame_offset_mm(0.0, 38.0), 19.0)
        self.assertEqual(first_frame_offset_mm(70.0, 77.0), 108.5)

    def test_bad_values_are_refused(self):
        with self.assertRaises(ValueError):
            first_frame_offset_mm(-1.0, 38.0)
        with self.assertRaises(ValueError):
            first_frame_offset_mm(0.0, 0.0)


if __name__ == "__main__":
    unittest.main()
