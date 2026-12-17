"""The film numbers LH-AIO reviewed on 2026-12-17 against the v16 model, the v16 PDF and the hardware
fact sheet: the one correction (120 film is 61.5 mm wide, v16 `filmHeight120`), the uncut-roll
placeholders (lobster_roll/advance/strip.py), and every reviewed value kept as it was."""

import unittest

from lobster_roll.advance import strategy, strip
from lobster_roll.advance.strip import (
    SIM_MAX_STRIP_MM,
    UNCUT_FRAMES,
    UNCUT_LEADER_MM,
    check_strip,
    uncut_length_mm,
)
from lobster_roll.camera.simulated import FORMAT_35, FORMATS
from lobster_roll.sim import robolobster


class FilmWidthTest(unittest.TestCase):
    def test_every_120_format_is_61_5_mm_wide(self):
        formats_120 = [f for f in FORMATS if f.name.startswith("120")]
        self.assertEqual([f.name for f in formats_120], ["120 6×4.5", "120 6×6", "120 6×7", "120 6×9"])
        for f in formats_120:
            with self.subTest(f.name):
                self.assertEqual(f.width_mm, 61.5)

    def test_35_mm_is_unchanged(self):
        self.assertEqual(FORMAT_35.width_mm, 35.0)
        self.assertEqual(FORMAT_35.frame_mm, (36.0, 24.0))


class UncutRollTest(unittest.TestCase):
    def test_a_frame_count_for_every_format(self):
        self.assertEqual(set(UNCUT_FRAMES), set(strategy.PRESETS))
        self.assertEqual(UNCUT_FRAMES["35 mm"], (36, 24))  # 36 is the default
        self.assertEqual(UNCUT_FRAMES["120 6×4.5"], (16,))
        self.assertEqual(UNCUT_FRAMES["120 6×6"], (12,))
        self.assertEqual(UNCUT_FRAMES["120 6×7"], (10,))
        self.assertEqual(UNCUT_FRAMES["120 6×9"], (8,))

    def test_35_mm_lengths(self):
        self.assertEqual(uncut_length_mm(36, 38.0), 1368.0)
        self.assertEqual(uncut_length_mm(24, 38.0), 912.0)

    def test_120_lengths_at_the_reviewed_pitches(self):
        expected = {"120 6×4.5": 752.0, "120 6×6": 756.0, "120 6×7": 770.0, "120 6×9": 736.0}
        for name, length in expected.items():
            with self.subTest(name):
                frames = UNCUT_FRAMES[name][0]
                self.assertEqual(uncut_length_mm(frames, strategy.PRESETS[name].pitch_mm), length)

    def test_uncut_rolls_default_to_no_leader(self):
        self.assertEqual(UNCUT_LEADER_MM, 0.0)
        for name, frames in UNCUT_FRAMES.items():
            with self.subTest(name):
                length = uncut_length_mm(frames[0], strategy.PRESETS[name].pitch_mm)
                self.assertEqual(check_strip(length, UNCUT_LEADER_MM), strip.StripCheck.OK)

    def test_negative_input_is_refused(self):
        with self.assertRaises(ValueError):
            uncut_length_mm(-1, 38.0)

    def test_simulator_strip_cap(self):
        self.assertEqual(SIM_MAX_STRIP_MM, 2000.0)
        self.assertGreater(SIM_MAX_STRIP_MM, uncut_length_mm(36, 38.0))


class ReviewedValuesTest(unittest.TestCase):
    """Reviewed by LH-AIO, 2026-12-17: unchanged."""

    def test_sections(self):
        self.assertEqual(robolobster.SECTION_X, (-101.5, 101.5))
        self.assertEqual(strip.NIP_SPACING_MM, 203.0)

    def test_steps_per_mm(self):
        self.assertEqual(robolobster.STEPS_PER_MM, 102.2)

    def test_pitches_and_frames_per_strip(self):
        got = {name: (p.pitch_mm, p.frames_per_strip) for name, p in strategy.PRESETS.items()}
        self.assertEqual(got, {
            "35 mm": (38.0, 6),
            "120 6×4.5": (47.0, 4),
            "120 6×6": (63.0, 3),
            "120 6×7": (77.0, 2),
            "120 6×9": (92.0, 2),
        })

    def test_camera_pitches_match(self):
        self.assertEqual([f.pitch_mm for f in FORMATS], [38.0, 47.0, 63.0, 77.0, 92.0])

    def test_leader_and_strip_limits(self):
        self.assertEqual(strategy.DEFAULT_LEADER_MM, 70.0)
        self.assertEqual(strip.MIN_STRIP_MM, 215.0)
        self.assertEqual(strip.RECOMMENDED_STRIP_MM, 228.0)


if __name__ == "__main__":
    unittest.main()
