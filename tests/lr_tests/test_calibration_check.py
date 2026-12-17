"""Check Calibration…: the check's logic (lobster_roll/calibration/check.py) and its dialog (check_page.py).

The drift is measured from the simulated camera's live view and compared with the simulator's hidden
film truth: the frame in the gate is off its place by (leading edge now − where that frame's centre is),
so the true drift after five advances is the film's travel less five pitches. `Bench` runs the check
on SimRobolobster without Qt (VirtualClock, no threads); the dialog tests click through it on the Manual
mode harness with live view on.
"""

import io
import re
import unittest

import numpy as np
from PIL import Image
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QPushButton

from lobster_roll.calibration.calib_block import CalibBlock
from lobster_roll.calibration.check import (
    ADVANCES,
    JUMP_MM,
    NOT_FOUND_AT_START,
    CalibrationCheck,
    CheckError,
    CheckResult,
    Handover,
    frame_offset_mm,
    handover_advances,
)
from lobster_roll.calibration.check_page import CHECK_TITLE, CheckCalibrationDialog
from lobster_roll.camera.simulated import FORMAT_35, FORMATS, FilmStrip, SimulatedCamera
from lobster_roll.device import protocol as p
from lobster_roll.device.clock import VirtualClock
from lobster_roll.sim.robolobster import DEFAULT_MM_PER_STEP, FilmTruth, SimRobolobster
from lr_tests.test_manual_mode import Harness, wait_until

FORBIDDEN = re.compile(r"\b(motor|nip)s?\b", re.IGNORECASE)
TOL_MM = 0.1            # the live-view reading against the film truth: under a pixel at each frame edge
PITCH = FORMAT_35.pitch_mm
FRAME = FORMAT_35.frame_mm[0]


def live(camera: SimulatedCamera) -> np.ndarray:
    """One live-view frame as the camera worker decodes it (from the JPEG the camera sends)."""
    return np.asarray(Image.open(io.BytesIO(camera.live_view_frame())))


# --- Where the frame is -----------------------------------------------------------------------------


class FrameOffsetTest(unittest.TestCase):

    def test_every_format_and_frame_is_found_where_it_sits(self):
        for fmt in FORMATS:
            strip = FilmStrip(fmt, 6 * fmt.pitch_mm)
            for frame in (1, 3, 6):
                for off in (-3.0, -0.45, 0.0, 0.8, 3.0):
                    with self.subTest(fmt=fmt.name, frame=frame, off=off):
                        centre = (frame - 0.5) * fmt.pitch_mm
                        cam = SimulatedCamera(lambda c=centre + off: c, film=strip)
                        got = frame_offset_mm(live(cam), fmt.frame_mm[0])
                        assert got is not None
                        self.assertAlmostEqual(got, off, delta=TOL_MM)

    def test_the_frame_nearest_the_last_reading_is_taken(self):
        # Frame 2 a third of the way right: frame 3's edge shows on the left, frame 1's not at all
        cam = SimulatedCamera(lambda: 1.5 * PITCH - 4.0, film=FilmStrip())
        self.assertAlmostEqual(frame_offset_mm(live(cam), FRAME, near_mm=-3.0) or 99, -4.0, delta=TOL_MM)

    def test_no_whole_frame_is_none(self):
        empty = SimulatedCamera(lambda: None, film=FilmStrip())
        leader = SimulatedCamera(lambda: 30.0, film=FilmStrip(leader_mm=70.0))
        half = SimulatedCamera(lambda: 0.5 * PITCH + 20.0, film=FilmStrip())     # frame 1 cut off at the edge
        for name, cam in (("empty gate", empty), ("leader", leader), ("cut off", half)):
            with self.subTest(name):
                self.assertIsNone(frame_offset_mm(live(cam), FRAME))
        self.assertIsNone(frame_offset_mm(None, FRAME))


# --- The hand-over ----------------------------------------------------------------------------------


class HandoverTest(unittest.TestCase):

    def test_a_six_frame_strip_passes_between_the_rollers_on_the_third_advance(self):
        self.assertEqual(handover_advances(38.0, 228.0), (Handover(3, takes=True, lets_go=True),))

    def test_a_longer_strip_is_taken_and_let_go_on_different_advances(self):
        self.assertEqual(handover_advances(38.0, 300.0),
                         (Handover(3, takes=True, lets_go=False), Handover(5, takes=False, lets_go=True)))
        self.assertEqual(handover_advances(38.0, 1370.0), (Handover(3, takes=True, lets_go=False),))

    def test_120_six_by_six(self):
        self.assertEqual(handover_advances(63.0, 378.0),
                         (Handover(2, takes=True, lets_go=False), Handover(4, takes=False, lets_go=True)))


# --- The check, step by step ------------------------------------------------------------------------


def run_positions(positions: list[float], strip_mm: float = 228.0) -> CheckResult:
    check = CalibrationCheck(PITCH, strip_mm, FRAME)
    check.start(positions[0])
    for pos in positions[1:]:
        check.moved(PITCH)
        check.measured(pos)
    result = check.result
    assert result is not None
    return result


class CalibrationCheckTest(unittest.TestCase):

    def test_the_drift_is_reported_in_mm(self):
        r = run_positions([0.2, 0.26, 0.32, 0.38, 0.44, 0.5])
        self.assertAlmostEqual(r.drift_mm, 0.3)
        self.assertEqual(r.summary, "Drift after 5 frames: 0.3 mm. The film moved further than asked.")
        self.assertEqual(r.details, "Drift after each frame: +0.1, +0.1, +0.2, +0.2, +0.3 mm.")
        self.assertIsNone(r.handover, "a steady drift did not jump at the hand-over")
        short = run_positions([0.0, -0.1, -0.2, -0.3, -0.4, -0.5])
        self.assertEqual(short.summary, "Drift after 5 frames: 0.5 mm. The film moved less than asked.")
        none = run_positions([0.0, 0.01, 0.0, -0.02, 0.01, 0.02])
        self.assertEqual(none.summary, "Drift after 5 frames: 0.0 mm.")

    def test_a_jump_at_the_hand_over_is_named(self):
        r = run_positions([0.0, 0.0, 0.01, 0.45, 0.46, 0.46])
        self.assertEqual(r.handover, Handover(3, True, True))
        assert r.jump_mm is not None
        self.assertAlmostEqual(r.jump_mm, 0.435, places=3)
        self.assertEqual(r.summary, "Drift after 5 frames: 0.5 mm. The film moved further than asked. The drift "
                                    "jumped by 0.4 mm on advance 3, where the strip passes from the first roller "
                                    "to the second.")

    def test_a_jump_elsewhere_or_under_the_threshold_is_not_the_hand_over(self):
        self.assertIsNone(run_positions([0.0, 0.0, 0.0, 0.0, 0.5, 0.5]).handover)
        self.assertIsNone(run_positions([0.0, 0.0, 0.0, JUMP_MM * 0.9, JUMP_MM * 0.9, JUMP_MM * 0.9]).handover)

    def test_a_strip_shorter_than_six_frames_is_refused(self):
        with self.assertRaises(CheckError) as cm:
            CalibrationCheck(PITCH, 227.0, FRAME)
        self.assertEqual(str(cm.exception), "The check advances 5 frames, so it needs a strip of at least 6 frames: "
                                            "228 mm or longer.")
        CalibrationCheck(PITCH, 228.0, FRAME)

    def test_no_frame_at_the_start_or_after_an_advance_is_an_error(self):
        check = CalibrationCheck(PITCH, 228.0, FRAME)
        with self.assertRaises(CheckError) as cm:
            check.start(None)
        self.assertEqual(str(cm.exception), NOT_FOUND_AT_START)
        check.start(0.0)
        check.moved(PITCH)
        with self.assertRaises(CheckError) as cm:
            check.measured(None)
        self.assertIn("Frame 2 was not found", str(cm.exception))

    def test_each_advance_makes_up_the_step_rounding_of_the_ones_before(self):
        check = CalibrationCheck(PITCH, 228.0, FRAME)
        check.start(0.0)
        self.assertEqual(check.next_move_mm, PITCH)
        check.moved(38.004)                         # rounded to whole steps
        check.measured(0.0)
        self.assertAlmostEqual(check.next_move_mm, 37.996)
        with self.assertRaises(RuntimeError):
            check.measured(0.0)                     # nothing moved since


# --- Against the simulator's film truth -------------------------------------------------------------


class Bench:
    """SimRobolobster and the simulated camera on one film truth; the check run on them without Qt."""

    def __init__(self, film: FilmTruth, calib: CalibBlock | None = None, lead_pct: float | None = None,
                 pretension_mm: float | None = None):
        self.film = film
        self.sim = SimRobolobster(VirtualClock(), film)
        self.camera = SimulatedCamera(self.sim.film_offset_mm)
        self._id = 0
        for key, value in (("calib", calib.encode() if calib else None), ("lead_pct", lead_pct),
                           ("pretension_mm", pretension_mm)):
            if value is not None:
                reply = self.sim.request(p.ConfigSet(id=self.take_id(), key=key, value=value))
                assert isinstance(reply, p.ConfigReply), reply

    def take_id(self) -> int:
        self._id += 1
        return self._id

    def move(self, mm: float) -> float:
        reply = self.sim.request(p.Move(id=self.take_id(), mm=mm))
        assert isinstance(reply, p.MotionReply), reply
        self.sim.run()
        ends = [e for e in self.sim.drain_events() if isinstance(e, p.DoneEvent | p.StoppedEvent)]
        assert len(ends) == 1 and isinstance(ends[0], p.DoneEvent), ends
        return ends[0].moved_mm

    def run(self, start_off_mm: float = 0.4) -> tuple[CheckResult, float, list[str]]:
        """Frame 1 fed to `start_off_mm` past the crosshair, then the check. Returns the result, the true
        drift and which rollers held the strip after each advance."""
        self.film.leading_edge_mm = self.film.frame_centre_mm(1) + start_off_mm
        start = self.film.leading_edge_mm
        check = CalibrationCheck(self.film.pitch_mm, self.film.strip_mm, FRAME)
        check.start(frame_offset_mm(live(self.camera), FRAME))
        holders = []
        while not check.finished:
            check.moved(self.move(check.next_move_mm))
            holders.append(self.film.holders())
            check.measured(frame_offset_mm(live(self.camera), FRAME, near_mm=check.last_mm))
        result = check.result
        assert result is not None
        return result, self.film.leading_edge_mm - start - ADVANCES * self.film.pitch_mm, holders


def truth_block(film: FilmTruth) -> CalibBlock:
    """The calibration a perfect wizard run would write for this film truth."""
    return CalibBlock(film.mm_per_step, 1.0, max(film.backlash_mm))


class CheckOnTheSimulatorTest(unittest.TestCase):

    def test_the_drift_read_in_live_view_matches_the_film_truth(self):
        errors = ((1.02, 0.98), (0.98, 1.02), (1.0, 1.0), (1.01, 1.01))
        for follows in ("upstream", "downstream"):
            for e in errors:
                with self.subTest(follows=follows, errors=e):
                    film = FilmTruth(mm_per_step=(DEFAULT_MM_PER_STEP * e[0], DEFAULT_MM_PER_STEP * e[1]),
                                     follows=follows)                       # type: ignore[arg-type]
                    result, truth, holders = Bench(film).run()
                    self.assertAlmostEqual(result.drift_mm, truth, delta=TOL_MM)
                    self.assertEqual(holders, ["first", "first", "second", "second", "second"],
                                     "the five advances include the hand-over, on the third")

    def test_an_uncalibrated_robolobster_drifts_and_a_calibrated_one_does_not(self):
        film = FilmTruth(mm_per_step=(DEFAULT_MM_PER_STEP * 1.02, DEFAULT_MM_PER_STEP * 1.02))
        before, truth, _ = Bench(film).run()
        self.assertGreater(before.drift_mm, 3.0, "2 % of 190 mm")
        self.assertAlmostEqual(before.drift_mm, truth, delta=TOL_MM)

        film = FilmTruth(mm_per_step=(DEFAULT_MM_PER_STEP * 1.02, DEFAULT_MM_PER_STEP * 0.98))
        after, truth, _ = Bench(film, truth_block(film), lead_pct=0.0, pretension_mm=0.0).run()
        self.assertLess(abs(after.drift_mm), TOL_MM)
        self.assertEqual(after.summary, "Drift after 5 frames: 0.0 mm.")

    def test_a_jump_at_the_hand_over_is_said_in_the_result(self):
        # The first roller calibrated exactly, the second 2 % off: the frames hold still until the
        # second roller takes the strip, then drift
        film = FilmTruth(mm_per_step=(DEFAULT_MM_PER_STEP, DEFAULT_MM_PER_STEP * 0.98), follows="downstream")
        block = CalibBlock((DEFAULT_MM_PER_STEP, DEFAULT_MM_PER_STEP), 1.0, 0.6)
        result, truth, _ = Bench(film, block, lead_pct=0.0, pretension_mm=0.0).run()
        self.assertAlmostEqual(result.drift_mm, truth, delta=TOL_MM)
        self.assertEqual(result.handover, Handover(3, True, True))
        self.assertIn("on advance 3, where the strip passes from the first roller to the second.", result.summary)
        self.assertRegex(result.summary, r"^Drift after 5 frames: \d\.\d mm\. ")

    def test_no_jump_is_said_when_both_rollers_are_calibrated(self):
        for follows in ("upstream", "downstream"):
            with self.subTest(follows=follows):
                film = FilmTruth(follows=follows)                          # type: ignore[arg-type]
                result, _, _ = Bench(film, truth_block(film), lead_pct=0.0, pretension_mm=0.0).run()
                self.assertIsNone(result.handover)
                self.assertNotIn("jumped", result.summary)


# --- The dialog -------------------------------------------------------------------------------------


class DialogHarness(Harness):
    """The Manual mode harness with live view on, and a calibrated Robolobster with no lead (exact frames)."""

    def open_camera(self, _info):
        return SimulatedCamera(self.sim.film_offset_mm, fps=60.0)

    def setUp(self):
        super().setUp()
        film = self.sim.film
        self.sim.config["lead_pct"] = 0.0
        self.sim.config["pretension_mm"] = 0.0
        self.sim.request(p.ConfigSet(id=900, key="calib", value=truth_block(film).encode()))
        film.leading_edge_mm = film.frame_centre_mm(1) + 0.4      # frame 1 fed in to the crosshair

    def open_dialog(self) -> CheckCalibrationDialog:
        if not self.page.connected:
            self.connect()
        wait_until(lambda: self.manual.camera is not None and self.manual.camera.live_view_running,
                   what="live view")
        btn = self.btn("checkCalibration")
        self.assertTrue(btn.isEnabled())
        btn.click()
        dlg = self.manual.calibration
        assert isinstance(dlg, CheckCalibrationDialog)
        self.assertTrue(dlg.isVisible())
        return dlg

    @staticmethod
    def strip_edit(dlg: CheckCalibrationDialog) -> QLineEdit:
        e = dlg.findChild(QLineEdit, "calib_strip_mm")
        assert e is not None
        return e

    @staticmethod
    def visible_texts(dlg: CheckCalibrationDialog) -> list[str]:
        texts = [dlg.windowTitle()]
        texts += [w.text() for w in dlg.findChildren(QLabel) if w.isVisible()]
        texts += [w.text() for w in dlg.findChildren(QPushButton) if w.isVisible()]
        texts += [w.toolTip() for w in dlg.findChildren(QLineEdit)]
        return texts


class CheckDialogTest(DialogHarness):

    def test_start_advances_five_frames_and_reports_the_drift(self):
        start = self.sim.film.leading_edge_mm
        dlg = self.open_dialog()
        self.assertEqual(dlg.windowTitle(), CHECK_TITLE)
        self.assertEqual(self.strip_edit(dlg).text(), "228", "the strip of the format chosen in Settings")
        texts = self.visible_texts(dlg)
        dlg.next_btn.click()
        self.assertFalse(dlg.next_btn.isEnabled(), "Start waits for the check")
        wait_until(lambda: dlg.outcome is not None or dlg.failed, timeout=30, what="the check to end")
        self.assertFalse(dlg.failed, dlg.error.text())
        result = dlg.outcome
        assert result is not None
        truth = self.sim.film.leading_edge_mm - start - ADVANCES * PITCH
        self.assertAlmostEqual(result.drift_mm, truth, delta=TOL_MM)
        self.assertLess(abs(result.drift_mm), TOL_MM, "a calibrated Robolobster with no lead")
        self.assertEqual(dlg.text.text(), "Drift after 5 frames: 0.0 mm.")
        self.assertEqual(dlg.next_btn.text(), "Done")
        self.assertTrue(dlg.cancel_btn.isHidden())
        self.assertAlmostEqual(self.sim.film.frame_at_gate(), 6.0, delta=0.05, msg="frame 6 is in the gate")
        self.assertEqual(self.status_text(), "Drift after 5 frames: 0.0 mm.")
        texts += self.visible_texts(dlg) + dlg.texts + [self.btn("checkCalibration").text(),
                                                        self.btn("checkCalibration").toolTip()]
        self.assertEqual([t for t in texts if FORBIDDEN.search(t)], [])
        dlg.next_btn.click()
        self.assertFalse(dlg.isVisible())
        wait_until(lambda: self.manual.calibration is None, what="the dialog to close")

    def test_the_hand_over_jump_shows_in_the_dialog(self):
        film = self.sim.film
        film.mm_per_step = (DEFAULT_MM_PER_STEP, DEFAULT_MM_PER_STEP * 0.98)
        film.follows = "downstream"
        self.sim.request(p.ConfigSet(id=901, key="calib",
                                     value=CalibBlock((DEFAULT_MM_PER_STEP, DEFAULT_MM_PER_STEP), 1.0, 0.6).encode()))
        dlg = self.open_dialog()
        dlg.next_btn.click()
        wait_until(lambda: dlg.outcome is not None or dlg.failed, timeout=30, what="the check to end")
        self.assertIn("on advance 3, where the strip passes from the first roller to the second.", dlg.text.text())
        self.assertFalse(FORBIDDEN.search(dlg.text.text()))

    def test_a_short_strip_or_no_frame_at_the_crosshair_is_refused_and_start_stays(self):
        dlg = self.open_dialog()
        self.strip_edit(dlg).setText("200")
        dlg.next_btn.click()
        self.assertFalse(dlg.error.isHidden())
        self.assertIn("at least 6 frames: 228 mm", dlg.error.text())
        self.assertIsNone(dlg.check)
        self.strip_edit(dlg).setText("")
        dlg.next_btn.click()
        self.assertEqual(dlg.error.text(), "Enter the strip length.")

        self.sim.film.leading_edge_mm = -50.0                     # no film in the gate yet
        pos = self.pos()
        self.strip_edit(dlg).setText("228")
        dlg.next_btn.click()
        wait_until(lambda: not dlg.busy, what="live view to be read")
        self.assertEqual(dlg.error.text(), NOT_FOUND_AT_START)
        self.assertTrue(dlg.next_btn.isEnabled(), "Start again once frame 1 is centred")
        self.assertEqual(self.pos(), pos, "the film did not move")

    def test_cancel_during_an_advance_stops_the_film(self):
        dlg = self.open_dialog()
        client = self.manual.client
        assert client is not None
        stops = []
        real_stop = client.stop

        def stop():
            stops.append(True)
            return real_stop()
        client.stop = stop                                         # type: ignore[method-assign]
        dlg.next_btn.click()
        wait_until(lambda: dlg.busy == "move", what="the first advance")
        dlg.cancel_btn.click()
        self.assertFalse(dlg.isVisible())
        wait_until(lambda: stops == [True], what="Stop to be sent")
        wait_until(lambda: self.manual.calibration is None, what="the dialog to close")

    def test_the_button_needs_the_camera_and_an_idle_robolobster(self):
        self.assertFalse(self.btn("checkCalibration").isEnabled(), "not connected")
        self.connect()
        self.assertTrue(self.btn("checkCalibration").isEnabled())
        self.page.show_camera(None)
        self.assertFalse(self.btn("checkCalibration").isEnabled(), "no camera, no live view")
        self.page.show_camera("Simulated camera")
        self.page.set_moving(True)
        self.assertFalse(self.btn("checkCalibration").isEnabled())
        self.page.set_moving(False)
        self.assertTrue(self.btn("checkCalibration").isEnabled())

    def test_closing_the_app_closes_an_open_check(self):
        dlg = self.open_dialog()
        self.manual.shutdown()
        self.assertFalse(dlg.isVisible())
        self.assertIsNone(QApplication.activeModalWidget())


if __name__ == "__main__":
    unittest.main()
