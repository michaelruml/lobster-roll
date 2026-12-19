"""Settings › Frame advance (hook frame-advance in dumbconvert/app.py, lobster_roll/advance/settings_panel.py):
the controls, that every change is saved through lobster_roll.prefs.settings() and shown again in a new
window, that frames per strip follow the film format, and that only a 35 mm ↔ 120 change asks for the
O-rings, Insert and adapters."""

import unittest
from unittest import mock

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QMessageBox

from lobster_roll import prefs
from lobster_roll.advance import settings_panel, strategy
from lobster_roll.advance.settings_panel import DETECT_NOTE, NumberField
from lobster_roll.advance.strategy import FILM_PARTS_CHECK, FixedIncrement, FrameDetection
from lobster_roll.capture import manual
from support import close, close_all, pump, window


def forget_advance_settings():
    prefs.settings().remove("advance")


class FrameAdvanceSettingsTest(unittest.TestCase):
    def setUp(self):
        forget_advance_settings()
        self.addCleanup(forget_advance_settings)
        self.addCleanup(close_all)
        self.prompts: list[tuple[str, list[str]]] = []

        def answer(box):
            self.prompts.append((box.text(), [b.text() for b in box.buttons()]))
            return 0
        patcher = mock.patch.object(QMessageBox, "exec", answer)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.win = self.open_window()

    def open_window(self):
        win = window()
        self.addCleanup(close, win)
        return win

    @property
    def panel(self) -> settings_panel.FrameAdvancePanel:
        return self.win.frame_advance

    def pick(self, name: str, panel=None):
        """Choose a film format the way a click in the list does."""
        panel = panel or self.panel
        panel.combo.activated.emit(panel.combo.findData(name))
        pump(0.01)

    # --- Layout ----------------------------------------------------------------------------------

    def test_section_comes_right_after_scanning_setup(self):
        headers = [w.text() for w in self.win.settings_page.findChildren(QLabel)
                   if w.objectName() == "header"]
        i = headers.index("SCANNING SETUP")
        self.assertEqual(headers[i + 1], "FRAME ADVANCE")

    def test_rows_and_defaults(self):
        page = self.win.settings_page
        names = {w.text() for w in page.findChildren(QLabel)}
        for name in ("Advance by", "Film format", "Distance", "Frames per strip", "Leader", "Frames to teach"):
            self.assertIn(name, names)
        abouts = {w.text() for w in page.findChildren(QLabel) if w.property("settingAbout")}
        self.assertIn("How far the film moves between frames.", abouts)
        self.assertIn("Typical for each format; check your camera.", abouts)
        self.assertIn("Clear leader for the front of short strips.", abouts)
        self.assertIn(settings_panel.TEACH_ABOUT, abouts)
        p = self.panel
        self.assertEqual(p.tabs.labels, ["Fixed", "Detect"])
        self.assertEqual(p.tabs.current, 0)
        self.assertEqual([p.combo.itemText(i) for i in range(p.combo.count())], list(strategy.PRESETS))
        self.assertEqual(p.combo.currentText(), "35 mm")
        self.assertEqual(p.distance.value(), 38.0)
        self.assertEqual(p.distance.text(), "38.0 mm")
        self.assertEqual((p.distance.lo, p.distance.hi, p.distance.decimals), (10.0, 120.0, 1))
        self.assertEqual(p.frames.value(), 6)
        self.assertEqual(p.leader.value(), 70.0)
        self.assertEqual(p.leader.text(), "70 mm")
        self.assertEqual((p.teach.value(), p.teach.lo, p.teach.hi), (3, 2, 5))
        self.assertIsInstance(strategy.current_strategy(), FixedIncrement)

    def test_detect_shows_the_note_and_falls_back_to_the_fixed_increment(self):
        self.win.set_tab(3)
        pump()
        p = self.panel
        self.assertFalse(p.detect_note.isVisible())
        p.tabs.select(1)
        self.assertEqual(p.detect_note.text(), "Frame detection is coming in a later version. "
                                               "Until then the film moves by the fixed increment.")
        self.assertEqual(p.detect_note.text(), DETECT_NOTE)
        self.assertTrue(p.detect_note.isVisible())
        self.assertEqual(strategy.selected_strategy(), strategy.DETECT)
        chosen = strategy.current_strategy()
        assert isinstance(chosen, FrameDetection)
        self.assertEqual(chosen.pitch_mm, 38.0)
        p.tabs.select(0)
        self.assertFalse(p.detect_note.isVisible())
        self.assertIsInstance(strategy.current_strategy(), FixedIncrement)

    # --- Persistence -----------------------------------------------------------------------------

    def test_every_setting_persists_into_a_new_window(self):
        p = self.panel
        p.tabs.select(1)
        self.pick("120 6×7")
        p.distance.set_value(78.5, emit=True)
        p.frames.set_value(3, emit=True)
        p.leader.set_value(80, emit=True)
        p.teach.set_value(5, emit=True)
        p.teach.set_value(9, emit=True)                  # kept within 2-5

        store = prefs.settings()
        self.assertEqual(store.value("advance/strategy"), "detect")
        self.assertEqual(store.value("advance/preset"), "120 6×7")
        self.assertEqual(float(store.value("advance/presets/120-67/pitch_mm")), 78.5)
        self.assertEqual(int(store.value("advance/presets/120-67/frames_per_strip")), 3)
        self.assertEqual(float(store.value("advance/leader_mm")), 80.0)
        self.assertEqual(int(store.value("advance/teach_frames")), 5)
        self.assertEqual(strategy.teach_frames(), 5)
        self.assertEqual(manual.advance_pitch_mm(), 78.5, "Advance One Frame follows the chosen format")

        close(self.win)
        again = self.open_window().frame_advance
        self.assertEqual(again.tabs.current, 1)
        self.assertEqual(again.combo.currentText(), "120 6×7")
        self.assertEqual(again.distance.value(), 78.5)
        self.assertEqual(again.frames.value(), 3)
        self.assertEqual(again.leader.value(), 80.0)
        self.assertEqual(again.teach.value(), 5)

    def test_typing_a_distance_in_the_number_edit(self):
        p = self.panel
        self.win.set_tab(3)
        pump()
        p.distance.edit()
        from dumbconvert.app import NumberEdit
        edit = p.distance.findChild(NumberEdit)
        assert edit is not None
        edit.setText("40,04")
        QTest.keyClick(edit, Qt.Key.Key_Return)
        pump(0.01)
        self.assertEqual(p.distance.value(), 40.0, "0.1 mm steps")
        self.assertEqual(strategy.preset_pitch_mm("35 mm"), 40.0)

    def test_numbers_are_kept_in_range(self):
        p = self.panel
        p.distance.set_value(500, emit=True)
        self.assertEqual(strategy.preset_pitch_mm("35 mm"), 120.0)
        p.distance.set_value(2, emit=True)
        self.assertEqual(strategy.preset_pitch_mm("35 mm"), 10.0)
        p.frames.set_value(0, emit=True)
        self.assertEqual(strategy.preset_frames_per_strip("35 mm"), 1)
        p.frames.set_value(4.6, emit=True)
        self.assertEqual(strategy.preset_frames_per_strip("35 mm"), 5)

    # --- Film format -----------------------------------------------------------------------------

    def test_frames_per_strip_follow_the_format(self):
        p = self.panel
        expected = {"35 mm": (38.0, 6), "120 6×4.5": (47.0, 4), "120 6×6": (63.0, 3),
                    "120 6×7": (77.0, 2), "120 6×9": (92.0, 2)}
        for name, (pitch, frames) in expected.items():
            with self.subTest(format=name):
                self.pick(name)
                self.assertEqual(p.distance.value(), pitch)
                self.assertEqual(p.frames.value(), frames)
        self.pick("120 6×6")
        p.frames.set_value(4, emit=True)            # the user's own for 6×6 only
        self.pick("35 mm")
        self.assertEqual(p.frames.value(), 6)
        self.pick("120 6×6")
        self.assertEqual(p.frames.value(), 4)

    def test_frames_about_says_when_a_leader_is_needed(self):
        p = self.panel
        self.assertEqual(p.frames_about.text(), "228 mm strip, no leader needed.")
        self.pick("120 6×7")
        self.assertEqual(p.frames_about.text(), "154 mm strip (est.): needs a 70 mm leader.")
        self.assertEqual(p.distance_about.text(), "One frame (typical; check your camera).")

    def test_every_line_stays_short_for_every_format(self):
        """DumbConvert's rule (test_app.SwitchTest): a setting's line is under 45 characters."""
        p = self.panel
        for name in strategy.PRESETS:
            for frames in (1, 6, 99):
                with self.subTest(format=name, frames=frames):
                    self.pick(name)
                    p.frames.set_value(frames, emit=True)
                    for about in (p.distance_about, p.frames_about):
                        self.assertLess(len(about.text()), 45, about.text())

    def test_prompt_only_on_a_change_between_35_mm_and_120(self):
        steps = [("120 6×6", True), ("120 6×7", False), ("120 6×9", False), ("35 mm", True),
                 ("35 mm", False), ("120 6×4.5", True)]
        for name, asks in steps:
            with self.subTest(to=name):
                before = len(self.prompts)
                self.pick(name)
                self.assertEqual(len(self.prompts) - before, int(asks))
        self.assertEqual(self.prompts[0], (FILM_PARTS_CHECK, ["Continue"]))
        self.assertEqual(FILM_PARTS_CHECK,
                         "Check the O-rings, the film Insert and the 35 mm adapters match the film.")

    def test_no_prompt_when_a_window_opens_on_a_120_format(self):
        strategy.set_selected_preset("120 6×6")
        panel = self.open_window().frame_advance
        self.assertEqual(panel.combo.currentText(), "120 6×6")
        self.assertEqual(self.prompts, [])


class NumberFieldTest(unittest.TestCase):
    def test_rounds_clamps_and_signals_only_a_change(self):
        field = NumberField(38.0, 10, 120, 1, "mm")
        got = []
        field.changed.connect(got.append)
        field.set_value(38.04, emit=True)
        self.assertEqual(got, [], "38.04 rounds to the 38.0 already shown")
        field.set_value(47.06, emit=True)
        self.assertEqual(got, [47.1])
        self.assertEqual(field.button.text(), "47.1 mm")
        field.set_value(5)
        self.assertEqual(field.value(), 10.0)
        self.assertEqual(got, [47.1], "set_value without emit is silent")


if __name__ == "__main__":
    unittest.main()
