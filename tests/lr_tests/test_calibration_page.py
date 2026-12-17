"""The Calibration dialog (lobster_roll/calibration/page.py), opened with Calibrate… on the Capture page.

Driven end to end on SimRobolobster and the simulated camera behind Manual mode (the harness of
test_manual_mode.py, real threads on a VirtualClock): the buttons are clicked and the fields typed in as
a person would, and the person reads the simulator's hidden film truth (where the leading edge is) for
every mark, distance and position. The wizard's own cases (slip, backlash per section, long strips...)
are in test_calibration_wizard.py.
"""

import re
import unittest

from PySide6.QtWidgets import QApplication, QCheckBox, QLabel, QLineEdit, QPushButton

from lobster_roll.calibration.calib_block import CalibBlock
from lobster_roll.calibration.page import SAVE_TEXT, CalibrationDialog, parse_mm
from lobster_roll.calibration.wizard import StepKey
from lobster_roll.capture.page import UNCALIBRATED_NOTE
from lobster_roll.capture.roll_job import State
from lr_tests.test_manual_mode import Harness, wait_until

FORBIDDEN = re.compile(r"\b(motor|nip)s?\b", re.IGNORECASE)
ALL_STEPS = {k for k in StepKey if k is not StepKey.CANCELLED}


class DialogHarness(Harness):

    def setUp(self):
        super().setUp()
        self.sim.calibrated = False              # a Robolobster that has never been calibrated

    def open_dialog(self) -> CalibrationDialog:
        if not self.page.connected:
            self.connect()
        self.assertTrue(self.btn("calibrate").isEnabled())
        self.btn("calibrate").click()
        dlg = self.manual.calibration
        assert isinstance(dlg, CalibrationDialog)
        self.assertTrue(dlg.isVisible())
        self.wait_ready(dlg)
        return dlg

    @staticmethod
    def wait_ready(dlg: CalibrationDialog) -> None:
        """Until the device thread is idle and the step's moves are made."""
        wait_until(lambda: not dlg.busy and dlg.wizard is not None and not dlg.wizard.pending_moves,
                   what="the dialog to be ready")

    @staticmethod
    def edit(dlg: CalibrationDialog, key: str) -> QLineEdit:
        e = dlg.findChild(QLineEdit, f"calib_{key}")
        assert e is not None, key
        return e

    def next(self, dlg: CalibrationDialog) -> None:
        self.assertTrue(dlg.next_btn.isEnabled(), dlg.wizard.step.key if dlg.wizard else None)
        dlg.next_btn.click()
        self.wait_ready(dlg)

    def visible_texts(self, dlg: CalibrationDialog) -> list[str]:
        """Every string the dialog shows now: labels, buttons, check boxes, field tooltips, its title."""
        texts = [dlg.windowTitle()]
        texts += [w.text() for w in dlg.findChildren(QLabel) if w.isVisible()]
        texts += [w.text() for w in dlg.findChildren(QPushButton) if w.isVisible()]
        texts += [w.text() for w in dlg.findChildren(QCheckBox)]
        texts += [w.toolTip() for w in dlg.findChildren(QLineEdit)]
        return texts

    def walk(self, dlg: CalibrationDialog, strip_mm: float, check: bool = False) -> tuple[list[StepKey], list[str]]:
        """Answer every step as a person reading the film truth exactly, through Save to Robolobster and
        Done. Returns the steps seen and every string shown."""
        film = self.sim.film
        wiz = dlg.wizard
        assert wiz is not None
        seen: list[StepKey] = []
        texts: list[str] = []
        mark = 0.0
        while True:
            key = wiz.step.key
            seen.append(key)
            texts += self.visible_texts(dlg)
            self.assertEqual(dlg.title.text(), wiz.step.title)
            if key is StepKey.STRIP:
                self.edit(dlg, "strip_mm").setText(f"{strip_mm:g}")
            elif key is StepKey.CHECK_OFFER:
                box = dlg.findChild(QCheckBox, "calib_check")
                assert box is not None
                box.setChecked(check)
            elif key is StepKey.FEED:
                film.leading_edge_mm = 0.0           # fed in by hand to the crosshair
            elif key in (StepKey.FIRST_MARK, StepKey.SECOND_MARK, StepKey.BOTH_MARK):
                mark = self.sim.film_offset_mm()
            elif key in (StepKey.FIRST_DISTANCE, StepKey.SECOND_DISTANCE, StepKey.BOTH_DISTANCE):
                self.edit(dlg, "measured_mm").setText(f"{self.sim.film_offset_mm() - mark:.4f}")
            elif key is StepKey.RESULT:
                self.assertEqual(dlg.next_btn.text(), SAVE_TEXT)
            elif key is StepKey.DONE:
                self.assertEqual(dlg.next_btn.text(), "Done")
                self.assertTrue(dlg.cancel_btn.isHidden() and dlg.back_btn.isHidden())
                dlg.next_btn.click()
                break
            else:                                    # the backlash steps: the mark's position
                self.edit(dlg, "position_mm").setText(f"{self.sim.film_offset_mm():.4f}")
            self.next(dlg)
            self.assertTrue(dlg.error.isHidden(), dlg.error.text())
        return seen, texts


class CalibrationDialogTest(DialogHarness):

    def test_every_step_on_the_simulators_corrects_each_half_and_saves(self):
        self.sim.film.strip_mm = 400.0              # an uncut length: the check with both rollers is offered
        dlg = self.open_dialog()
        self.assertEqual(dlg.wizard.step.key, StepKey.STRIP)   # type: ignore[union-attr]
        self.assertFalse(self.page.note_label.isHidden())
        self.assertEqual(self.page.note_label.text(), UNCALIBRATED_NOTE)

        seen, _texts = self.walk(dlg, 400.0, check=True)

        self.assertEqual(set(seen), ALL_STEPS, "every step of the wizard was shown")
        self.assertFalse(dlg.isVisible())
        wait_until(lambda: self.manual.calibration is None, what="the dialog to close")
        stored = CalibBlock.decode(str(self.manual.client.get_config("calib")))   # type: ignore[union-attr]
        for i in (0, 1):
            self.assertAlmostEqual(stored.mm_per_step[i] / self.sim.film.mm_per_step[i], 1.0, delta=0.002)
        self.assertEqual(stored.trim, 1.0)
        self.assertGreaterEqual(stored.backlash_mm, 0.1)
        self.assertTrue(self.sim.calibrated)
        self.assertTrue(self.page.calibrated)
        self.assertTrue(self.page.note_label.isHidden(), "the Not calibrated note goes")
        self.assertIn("Calibration saved", self.status_text())

    def test_the_result_is_reported_in_mm_before_saving(self):
        dlg = self.open_dialog()
        self.walk_to_result(dlg, 228.0)
        text = dlg.text.text()
        self.assertRegex(text, r"film moves \d\.\d{3} mm for every 1 mm asked")
        self.assertRegex(text, r"Backlash \d\.\d mm\.")
        self.assertNotEqual(self.sim.config["calib"], dlg.wizard.result.encoded,   # type: ignore[union-attr]
                            "nothing is written before Save")
        dlg.cancel_btn.click()
        self.assertFalse(self.sim.calibrated, "Cancel on the result writes nothing")

    def walk_to_result(self, dlg: CalibrationDialog, strip_mm: float) -> None:
        """walk(), stopping on the result step without saving."""
        wiz = dlg.wizard
        assert wiz is not None
        film, mark = self.sim.film, 0.0
        while wiz.step.key is not StepKey.RESULT:
            key = wiz.step.key
            if key is StepKey.STRIP:
                self.edit(dlg, "strip_mm").setText(f"{strip_mm:g}")
            elif key is StepKey.FEED:
                film.leading_edge_mm = 0.0
            elif key in (StepKey.FIRST_MARK, StepKey.SECOND_MARK, StepKey.BOTH_MARK):
                mark = self.sim.film_offset_mm()
            elif key in (StepKey.FIRST_DISTANCE, StepKey.SECOND_DISTANCE, StepKey.BOTH_DISTANCE):
                self.edit(dlg, "measured_mm").setText(f"{self.sim.film_offset_mm() - mark:.4f}")
            else:
                self.edit(dlg, "position_mm").setText(f"{self.sim.film_offset_mm():.4f}")
            self.next(dlg)

    def test_no_string_names_a_motor_or_a_nip(self):
        for follows in ("upstream", "downstream"):
            with self.subTest(follows=follows):
                self.sim.film.follows = follows      # type: ignore[assignment]
                self.sim.film.strip_mm = 400.0
                dlg = self.open_dialog()
                # A refused answer shows its reason too
                self.edit(dlg, "strip_mm").setText("200")
                dlg.next_btn.click()
                self.assertFalse(dlg.error.isHidden())
                texts = self.visible_texts(dlg)
                _seen, more = self.walk(dlg, 400.0, check=True)
                texts += more + dlg.texts
                texts += [self.btn("calibrate").text(), self.btn("calibrate").toolTip(), UNCALIBRATED_NOTE,
                          self.status_text()]
                bad = [t for t in texts if FORBIDDEN.search(t)]
                self.assertEqual(bad, [])
                wait_until(lambda: self.manual.calibration is None, what="the dialog to close")

    def test_a_short_strip_or_a_wrong_number_is_refused_and_the_step_stays(self):
        dlg = self.open_dialog()
        self.edit(dlg, "strip_mm").setText("200")
        dlg.next_btn.click()
        self.assertEqual(dlg.wizard.step.key, StepKey.STRIP)   # type: ignore[union-attr]
        self.assertFalse(dlg.error.isHidden())
        self.assertIn("at least 228 mm", dlg.error.text())
        self.edit(dlg, "strip_mm").setText("two hundred")
        dlg.next_btn.click()
        self.assertEqual(dlg.error.text(), "Enter a number in mm, such as 80.75.")
        self.edit(dlg, "strip_mm").setText("")
        dlg.next_btn.click()
        self.assertEqual(dlg.error.text(), "Enter strip length.")
        self.edit(dlg, "strip_mm").setText("228,5")              # a decimal comma works too
        self.next(dlg)
        self.assertEqual(dlg.wizard.step.key, StepKey.FEED)    # type: ignore[union-attr]
        self.assertTrue(dlg.error.isHidden())

    def test_closing_the_app_closes_an_open_dialog(self):
        dlg = self.open_dialog()
        self.manual.shutdown()
        self.assertFalse(dlg.isVisible())
        self.assertIsNone(QApplication.activeModalWidget(), "nothing waits behind a dialog left open")

    def test_the_distance_step_offers_the_perforation_count(self):
        dlg = self.open_dialog()
        self.edit(dlg, "strip_mm").setText("228")
        self.next(dlg)                                           # -> FEED
        self.sim.film.leading_edge_mm = 0.0
        self.next(dlg)                                           # -> FIRST_MARK (3 mm take-up)
        self.next(dlg)                                           # -> FIRST_DISTANCE (80 mm)
        self.assertEqual(dlg.wizard.step.key, StepKey.FIRST_DISTANCE)   # type: ignore[union-attr]
        self.assertIn("Measure how far the film moved", dlg.text.text())
        self.assertIn("17 perforations = 80.75 mm", self.visible_texts(dlg))
        units = [w.text() for w in dlg.form_box.findChildren(QLabel) if w.text() == "mm"]
        self.assertEqual(units, ["mm"], "the field carries its unit")

    def test_back_returns_before_the_film_moves_and_cancel_writes_nothing(self):
        calib_before = self.sim.config["calib"]
        dlg = self.open_dialog()
        self.assertFalse(dlg.back_btn.isEnabled(), "nothing to go back to")
        self.edit(dlg, "strip_mm").setText("400")
        self.next(dlg)
        self.assertEqual(dlg.wizard.step.key, StepKey.CHECK_OFFER)   # type: ignore[union-attr]
        dlg.back_btn.click()
        self.assertEqual(dlg.wizard.step.key, StepKey.STRIP)         # type: ignore[union-attr]
        self.edit(dlg, "strip_mm").setText("228")
        self.next(dlg)
        self.assertEqual(dlg.wizard.step.key, StepKey.FEED)          # type: ignore[union-attr]
        self.assertTrue(dlg.back_btn.isEnabled())
        self.sim.film.leading_edge_mm = 0.0
        self.next(dlg)
        self.assertFalse(dlg.back_btn.isEnabled(), "the film has moved: no going back")
        dlg.cancel_btn.click()
        self.assertFalse(dlg.isVisible())
        wait_until(lambda: self.manual.calibration is None, what="the dialog to close")
        self.assertEqual(self.sim.config["calib"], calib_before)
        self.assertFalse(self.sim.calibrated)
        self.assertTrue(self.btn("calibrate").isEnabled(), "Calibrate… can be opened again")

    def test_cancel_during_a_move_stops_the_film(self):
        dlg = self.open_dialog()
        client = self.manual.client
        assert client is not None
        stops = []
        real_stop = client.stop

        def stop():
            stops.append(True)
            return real_stop()
        client.stop = stop                                       # type: ignore[method-assign]
        self.edit(dlg, "strip_mm").setText("228")
        self.next(dlg)
        self.sim.film.leading_edge_mm = 0.0
        self.next(dlg)                                           # FIRST_MARK
        dlg.next_btn.click()                                     # FIRST_DISTANCE: an 80 mm move starts
        self.assertEqual(dlg.busy, "move")
        self.assertFalse(dlg.next_btn.isEnabled(), "Next waits for the move")
        self.assertEqual(dlg.status.text(), "Moving the film…")
        dlg.cancel_btn.click()
        self.assertFalse(dlg.isVisible())
        wait_until(lambda: stops == [True], what="Stop to be sent")
        wait_until(lambda: self.sim.motion_direction is None, what="the film to stop")
        self.assertFalse(self.sim.calibrated)

    def test_an_emergency_stop_during_a_move_ends_the_step(self):
        dlg = self.open_dialog()
        self.edit(dlg, "strip_mm").setText("228")
        self.next(dlg)
        self.sim.film.leading_edge_mm = 0.0
        self.next(dlg)
        dlg.next_btn.click()
        self.manual.client.estop()                               # type: ignore[union-attr]
        wait_until(lambda: dlg.failed, what="the dialog to show the failed move")
        self.assertEqual(dlg.error.text(), "Emergency stop is on. Reset to carry on. "
                                           "Cancel, then start the calibration again.")
        self.assertFalse(dlg.next_btn.isEnabled())
        self.assertTrue(dlg.cancel_btn.isEnabled())
        dlg.cancel_btn.click()
        self.assertFalse(self.sim.calibrated)


class CalibrateButtonTest(DialogHarness):

    def test_calibrate_needs_a_connected_idle_robolobster(self):
        self.assertFalse(self.btn("calibrate").isEnabled(), "not connected")
        self.connect()
        self.assertTrue(self.btn("calibrate").isEnabled())
        self.page.show_roll(State.SETTLE)
        self.assertFalse(self.btn("calibrate").isEnabled(), "not while a roll is scanned")
        self.page.show_roll(State.PAUSE)
        self.assertFalse(self.btn("calibrate").isEnabled(), "not while a roll waits to resume")
        self.page.show_roll(State.IDLE)
        self.page.show_estop(True)
        self.assertFalse(self.btn("calibrate").isEnabled(), "not while the emergency stop is on")


class ParseTest(unittest.TestCase):
    def test_parse_mm(self):
        self.assertEqual(parse_mm("80.75"), 80.75)
        self.assertEqual(parse_mm("80,75"), 80.75)
        self.assertEqual(parse_mm("80.75 mm"), 80.75)
        self.assertEqual(parse_mm("−0.4"), -0.4)
        self.assertIsNone(parse_mm(""))
        self.assertIsNone(parse_mm("abc"))

