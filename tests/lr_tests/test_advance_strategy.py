"""Frame-advance strategies (lobster_roll/advance/strategy.py): the fixed increment, the frame-detection
stub, and the per-format presets saved through lobster_roll.prefs.settings()."""

import unittest

from lobster_roll import prefs
from lobster_roll.advance import strategy
from lobster_roll.advance.strategy import (
    DEFAULT_PRESET,
    PRESETS,
    AdvanceContext,
    AdvanceStrategy,
    Correction,
    FixedIncrement,
    FrameDetection,
    Verdict,
    is_120,
    preset_frames_per_strip,
    preset_pitch_mm,
    reset_preset,
    set_preset_frames_per_strip,
    set_preset_pitch_mm,
)
from lobster_roll.advance.strip import leader_needed_mm


class PresetDefaultsTest(unittest.TestCase):
    def test_formats_in_order(self):
        self.assertEqual(list(PRESETS), ["35 mm", "120 6×4.5", "120 6×6", "120 6×7", "120 6×9"])
        self.assertEqual(DEFAULT_PRESET, "35 mm")

    def test_pitches(self):
        self.assertEqual({n: p.pitch_mm for n, p in PRESETS.items()},
                         {"35 mm": 38.0, "120 6×4.5": 47.0, "120 6×6": 63.0, "120 6×7": 77.0, "120 6×9": 92.0})

    def test_labels(self):
        self.assertEqual(PRESETS["35 mm"].label, "standard")
        for name in list(PRESETS)[1:]:
            self.assertEqual(PRESETS[name].label, "typical; check your camera")

    def test_frames_per_strip_d11(self):
        self.assertEqual({n: p.frames_per_strip for n, p in PRESETS.items()},
                         {"35 mm": 6, "120 6×4.5": 4, "120 6×6": 3, "120 6×7": 2, "120 6×9": 2})
        self.assertEqual({n: p.strip_mm for n, p in PRESETS.items()},
                         {"35 mm": 228.0, "120 6×4.5": 188.0, "120 6×6": 189.0, "120 6×7": 154.0, "120 6×9": 184.0})

    def test_every_120_default_needs_a_leader(self):
        self.assertEqual(leader_needed_mm(PRESETS["35 mm"].strip_mm), 0.0)
        for name in list(PRESETS)[1:]:
            with self.subTest(name):
                self.assertGreater(leader_needed_mm(PRESETS[name].strip_mm), 0.0)

    def test_film(self):
        self.assertFalse(is_120("35 mm"))
        self.assertTrue(all(is_120(n) for n in list(PRESETS)[1:]))
        with self.assertRaises(KeyError):
            is_120("110")

    def test_store_keys_are_plain(self):
        for p in PRESETS.values():
            self.assertRegex(p.key, r"^[0-9a-z-]+$")


class SavedPresetsTest(unittest.TestCase):
    def setUp(self):
        for name in PRESETS:
            reset_preset(name)
            self.addCleanup(reset_preset, name)

    def test_defaults_when_nothing_is_saved(self):
        for name, p in PRESETS.items():
            self.assertEqual(preset_pitch_mm(name), p.pitch_mm)
            self.assertEqual(preset_frames_per_strip(name), p.frames_per_strip)

    def test_user_values_are_saved_per_format(self):
        set_preset_pitch_mm("120 6×7", 76.5)
        set_preset_frames_per_strip("120 6×7", 3)
        self.assertEqual(preset_pitch_mm("120 6×7"), 76.5)
        self.assertEqual(preset_frames_per_strip("120 6×7"), 3)
        self.assertEqual(preset_pitch_mm("120 6×6"), 63.0)          # the others keep theirs
        self.assertEqual(preset_frames_per_strip("35 mm"), 6)
        keys = prefs.settings().allKeys()
        self.assertIn("advance/presets/120-67/pitch_mm", keys)
        self.assertIn("advance/presets/120-67/frames_per_strip", keys)

    def test_reset_brings_the_default_back(self):
        set_preset_pitch_mm("35 mm", 37.5)
        reset_preset("35 mm")
        self.assertEqual(preset_pitch_mm("35 mm"), 38.0)

    def test_out_of_range_is_refused(self):
        for bad in (9.9, 120.1, 0.0):
            with self.assertRaises(ValueError):
                set_preset_pitch_mm("35 mm", bad)
        for bad in (0, 100, 2.5):
            with self.assertRaises(ValueError):
                set_preset_frames_per_strip("35 mm", bad)  # pyright: ignore[reportArgumentType]
        with self.assertRaises(KeyError):
            set_preset_pitch_mm("110", 30.0)

    def test_a_broken_saved_value_falls_back(self):
        store = prefs.settings()
        store.setValue("advance/presets/35/pitch_mm", "a lot")
        store.setValue("advance/presets/35/frames_per_strip", 500)
        self.assertEqual(preset_pitch_mm("35 mm"), 38.0)
        self.assertEqual(preset_frames_per_strip("35 mm"), 6)


class FixedIncrementTest(unittest.TestCase):
    def test_moves_the_pitch_every_frame(self):
        s = FixedIncrement(38.0)
        self.assertIsInstance(s, AdvanceStrategy)
        for frame in range(2, 37):
            self.assertEqual(s.next_move_mm(AdvanceContext(frame=frame)), 38.0)

    def test_nothing_to_correct(self):
        self.assertIsNone(FixedIncrement(63.0).after_move(None))
        self.assertIsNone(FixedIncrement(63.0).after_move(object()))

    def test_user_pitch(self):
        self.assertEqual(FixedIncrement(76.5).next_move_mm(AdvanceContext(frame=2, frame_in_strip=2)), 76.5)

    def test_range(self):
        for bad in (0.0, 9.9, 120.1):
            with self.assertRaises(ValueError):
                FixedIncrement(bad)


class FrameDetectionStubTest(unittest.TestCase):
    def test_falls_back_to_the_fixed_increment(self):
        s = FrameDetection(47.0)
        self.assertIsInstance(s, AdvanceStrategy)
        self.assertEqual(s.pitch_mm, 47.0)
        self.assertEqual(s.next_move_mm(AdvanceContext(frame=5)), 47.0)

    def test_says_so_after_every_move(self):
        c = FrameDetection(38.0).after_move(None)
        assert c is not None
        self.assertEqual(c, Correction(None, reason="Frame detection is coming in a later version."))
        self.assertIsNone(c.offset_mm)
        self.assertIsNone(c.verdict)
        self.assertEqual(c.reason, strategy.DETECTION_PENDING)

    def test_interface_carries_what_a_real_detector_returns(self):
        c = Correction(1.2, confidence=0.9, verdict=Verdict.FRAME)
        self.assertEqual((c.offset_mm, c.confidence, c.verdict), (1.2, 0.9, Verdict.FRAME))
        self.assertEqual({v.value for v in Verdict}, {"frame", "no film", "jam"})


if __name__ == "__main__":
    unittest.main()


class SelectionSettingsTest(unittest.TestCase):
    """What Settings › Frame advance chooses: the strategy, the format and the leader."""

    def setUp(self):
        prefs.settings().remove("advance")
        self.addCleanup(prefs.settings().remove, "advance")

    def test_defaults(self):
        self.assertEqual(strategy.selected_preset(), "35 mm")
        self.assertEqual(strategy.selected_strategy(), strategy.FIXED)
        self.assertEqual(strategy.leader_mm(), 70.0)
        chosen = strategy.current_strategy()
        self.assertIsInstance(chosen, FixedIncrement)
        self.assertEqual(chosen.next_move_mm(AdvanceContext(frame=2)), 38.0)

    def test_saved_choices(self):
        strategy.set_selected_preset("120 6×9")
        strategy.set_selected_strategy(strategy.DETECT)
        strategy.set_leader_mm(90)
        self.assertEqual(strategy.selected_preset(), "120 6×9")
        self.assertEqual(strategy.leader_mm(), 90.0)
        chosen = strategy.current_strategy()
        self.assertIsInstance(chosen, FrameDetection)
        self.assertEqual(chosen.next_move_mm(AdvanceContext(frame=2)), 92.0)

    def test_bad_values_are_refused_or_ignored(self):
        with self.assertRaises(KeyError):
            strategy.set_selected_preset("8 mm")
        with self.assertRaises(ValueError):
            strategy.set_selected_strategy("guess")
        with self.assertRaises(ValueError):
            strategy.set_leader_mm(-1)
        store = prefs.settings()
        store.setValue("advance/preset", "8 mm")
        store.setValue("advance/strategy", "guess")
        store.setValue("advance/leader_mm", "long")
        self.assertEqual(strategy.selected_preset(), "35 mm")
        self.assertEqual(strategy.selected_strategy(), strategy.FIXED)
        self.assertEqual(strategy.leader_mm(), 70.0)

    def test_film_changes(self):
        self.assertTrue(strategy.film_changes("35 mm", "120 6×6"))
        self.assertTrue(strategy.film_changes("120 6×9", "35 mm"))
        self.assertFalse(strategy.film_changes("120 6×6", "120 6×7"))
        self.assertFalse(strategy.film_changes("35 mm", "35 mm"))
