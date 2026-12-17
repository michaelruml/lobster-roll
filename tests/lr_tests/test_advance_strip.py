"""Cut strips and leaders (lobster_roll/advance/strip.py): which strips cross from the first transport
section to the second, how much leader a short one needs, and where its first frame sits."""

import unittest

from lobster_roll.advance import strip
from lobster_roll.advance.strip import (
    StripCheck,
    check_strip,
    eject_move_mm,
    first_frame_offset_mm,
    frame_position_mm,
    leader_needed_mm,
    load_move_mm,
    strip_length_mm,
)
from lobster_roll.sim.robolobster import SECTION_X, FilmTruth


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


class LoadingTest(unittest.TestCase):
    def test_the_way_to_the_gate(self):
        self.assertEqual(strip.LOAD_TO_GATE_MM, 96.5)                # 203 / 2 - 5 mm fed in
        self.assertEqual(load_move_mm(0.0, 38.0), 115.5)             # 96.5 + half a frame
        self.assertEqual(load_move_mm(70.0, 77.0), 205.0)            # 6×7 with the kit's leader

    def test_frame_positions_include_the_leader(self):
        self.assertEqual(frame_position_mm(1, 70.0, 77.0), load_move_mm(70.0, 77.0))
        self.assertEqual(frame_position_mm(2, 70.0, 77.0), 205.0 + 77.0)
        self.assertEqual(frame_position_mm(6, 0.0, 38.0), 115.5 + 5 * 38.0)
        with self.assertRaises(ValueError):
            frame_position_mm(0, 0.0, 38.0)

    def test_the_load_move_centres_frame_1_on_the_simulated_film(self):
        # The simulator's film starts fed 5 mm into the first section, as the user loads it.
        for leader, pitch in ((0.0, 38.0), (70.0, 77.0), (40.0, 92.0)):
            truth = FilmTruth(strip_mm=2 * pitch, pitch_mm=pitch, leader_mm=leader)
            with self.subTest(leader=leader, pitch=pitch):
                self.assertAlmostEqual(truth.leading_edge_mm + load_move_mm(leader, pitch), truth.frame_centre_mm(1))

    def test_eject_takes_the_tail_past_the_second_section(self):
        for frames, pitch, leader in ((6, 38.0, 0.0), (2, 77.0, 70.0), (36, 38.0, 0.0)):
            for frame in (1, frames):
                truth = FilmTruth(strip_mm=frames * pitch, pitch_mm=pitch, leader_mm=leader)
                truth.leading_edge_mm = truth.frame_centre_mm(frame)       # frame centred in the gate
                truth.leading_edge_mm += eject_move_mm(frame, frames, pitch)
                with self.subTest(frames=frames, frame=frame):
                    self.assertAlmostEqual(truth.trailing_edge_mm, SECTION_X[1] + strip.EJECT_MARGIN_MM)
        with self.assertRaises(ValueError):
            eject_move_mm(7, 6, 38.0)


if __name__ == "__main__":
    unittest.main()
