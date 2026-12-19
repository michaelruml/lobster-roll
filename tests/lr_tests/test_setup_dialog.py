"""Set Up Robolobster (`SetUpDialog` in lobster_roll/calibration/page.py), opened with Set Up Robolobster…
on the Capture page, and the measuring wizard behind its Advanced… link.

Driven on SimRobolobster and the simulated camera's live view behind Manual mode (the harness of
test_manual_mode.py: real threads, the camera worker's QThread, a VirtualClock), clicked as a person
would. Nobody measures anything: the person only puts a strip in with frame 1 in the gate. The set-up's
own cases (120, crops, slip, noise and latency...) are in test_auto_setup.py; here the dialog: its
steps, what it writes, its refusals, Cancel, and that the old wizard is reachable only through Advanced….
"""

import re

from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from lobster_roll.calibration.auto import NO_LIVE_VIEW, NO_TEXTURE, Phase
from lobster_roll.calibration.calib_block import CalibBlock
from lobster_roll.calibration.page import (
    ADVANCED_NOTE,
    ADVANCED_TEXT,
    SAVE_TEXT,
    SETUP_INTRO,
    SETUP_RUNNING,
    SETUP_TITLE,
    CalibrationDialog,
    SetUpDialog,
)
from lobster_roll.camera.simulated import BLUR_PX, LiveViewEffects, SimulatedCamera
from lobster_roll.capture.page import UNCALIBRATED_NOTE
from lobster_roll.capture.roll_job import State
from lobster_roll.sim.robolobster import DEFAULT_MM_PER_STEP, FilmTruth
from lr_tests.test_manual_mode import Harness, wait_until

FORBIDDEN = re.compile(r"\b(motor|nip|step)s?\b", re.IGNORECASE)
SETUP_S = 120.0                    # the longest a whole set-up may take here
BACKLASH_MM = 0.1                  # est.: the dialog's set-up against the hidden truth (test_auto_setup: 0.05)
AGREE = 0.005                      # est.: the two rollers' travel for the same move, with the new block
LENS = LiveViewEffects(blur_px=BLUR_PX)   # as test_auto_setup: a lens blurs before the sensor samples


def strip(frames: int = 6) -> FilmTruth:
    """A cut 35 mm strip, frame 1 centred in the gate (as the dialog's step 1 asks), on rollers off by +2 %
    and -2 % with backlash 0.3 and 0.7 mm."""
    film = FilmTruth(pitch_mm=38.0, strip_mm=frames * 38.0, format="35 mm",
                     mm_per_step=(DEFAULT_MM_PER_STEP * 1.02, DEFAULT_MM_PER_STEP * 0.98), backlash_mm=(0.3, 0.7))
    film.leading_edge_mm = film.frame_centre_mm(1)
    return film


def agreement(film: FilmTruth, block: CalibBlock) -> float:
    """With `block` on the device, the second roller's film travel over the first's for the same move."""
    first = film.mm_per_step[0] / block.mm_per_step[0]
    second = block.trim * film.mm_per_step[1] / block.mm_per_step[1]
    return second / first


class DialogHarness(Harness):
    """Manual mode with live view on (the simulated camera, a lens's blur) and a never-calibrated
    Robolobster with a cut 35 mm strip in the gate."""

    live_view = True

    def open_camera(self, _info):
        return SimulatedCamera(self.sim.film_offset_mm, fps=60.0, live_view=self.live_view, effects=LENS)

    def setUp(self):
        super().setUp()
        self.sim.calibrated = False
        self.sim.load_film(strip())
        self.start_mm = self.sim.film.leading_edge_mm

    def open_dialog(self) -> SetUpDialog:
        if not self.page.connected:
            self.connect()
        if self.live_view:
            wait_until(lambda: self.manual.camera is not None and self.manual.camera.live_view_running,
                       what="live view")
        self.assertTrue(self.btn("setUp").isEnabled())
        self.btn("setUp").click()
        dlg = self.manual.calibration
        assert isinstance(dlg, SetUpDialog)
        self.assertTrue(dlg.isVisible())
        wait_until(lambda: dlg.setup is not None and not dlg.busy, what="the device's settings")
        return dlg

    @staticmethod
    def run_to_end(dlg: SetUpDialog) -> None:
        """Continue (or Try Again), then wait until the set-up has a result or refused."""
        dlg.next_btn.click()
        wait_until(lambda: dlg.setup is not None and not dlg.running and not dlg.busy, timeout=SETUP_S,
                   what="the set-up to end")

    @staticmethod
    def visible_texts(dlg: SetUpDialog) -> list[str]:
        texts = [dlg.windowTitle()]
        texts += [w.text() for w in dlg.findChildren(QLabel) if w.isVisible()]
        texts += [w.text() for w in dlg.findChildren(QPushButton) if w.isVisible()]
        return texts


class SetUpDialogTest(DialogHarness):

    def test_continue_sets_up_from_live_view_and_save_writes_the_block(self):
        calib_before = self.sim.config["calib"]
        dlg = self.open_dialog()
        self.assertEqual(dlg.windowTitle(), SETUP_TITLE)
        self.assertEqual(dlg.title.text(), SETUP_TITLE)
        self.assertEqual(dlg.text.text(), SETUP_INTRO)
        self.assertEqual(dlg.next_btn.text(), "Continue")
        self.assertTrue(dlg.next_btn.isEnabled())
        self.assertFalse(dlg.advanced_link.isHidden(), "Advanced… is offered before the film moves")
        self.assertEqual(self.page.note_label.text(), UNCALIBRATED_NOTE)

        dlg.next_btn.click()
        self.assertTrue(dlg.running)
        self.assertEqual(dlg.text.text(), SETUP_RUNNING)
        self.assertFalse(dlg.next_btn.isEnabled(), "nothing to click while it runs")
        self.assertTrue(dlg.advanced_link.isHidden(), "no Advanced… while the film moves")
        progress: list[float] = []

        def ended() -> bool:
            if not dlg.progress.isHidden():
                progress.append(dlg.progress.value())
            return not dlg.running and not dlg.busy
        wait_until(ended, timeout=SETUP_S, what="the set-up to end")

        setup = dlg.setup
        assert setup is not None
        self.assertEqual(setup.phase, Phase.RESULT, setup.refusal)
        self.assertTrue(progress, "the progress line shows while it runs")
        self.assertTrue(dlg.progress.isHidden())
        result = setup.result
        assert result is not None
        self.assertEqual(dlg.title.text(), "Result")
        self.assertEqual(dlg.text.text(), result.summary)
        self.assertTrue(result.summary.startswith("Robolobster is set up: gear play 0.7 mm"), result.summary)
        self.assertEqual(dlg.next_btn.text(), SAVE_TEXT)
        self.assertEqual(self.sim.config["calib"], calib_before, "nothing is written before Save")
        film = self.sim.film
        self.assertAlmostEqual(film.leading_edge_mm, self.start_mm, delta=1.0, msg="frame 1 is back in the gate")
        self.assertAlmostEqual(result.backlash_mm[0], film.backlash_mm[0], delta=BACKLASH_MM)
        self.assertAlmostEqual(result.block.backlash_mm, max(film.backlash_mm), delta=BACKLASH_MM)
        self.assertAlmostEqual(agreement(film, result.block), 1.0, delta=AGREE)

        dlg.next_btn.click()                                   # Save to Robolobster
        wait_until(lambda: setup.phase is Phase.DONE, what="the block to be written")
        stored = CalibBlock.decode(str(self.manual.client.get_config("calib")))   # type: ignore[union-attr]
        self.assertEqual(stored.encode(), result.encoded)
        self.assertTrue(self.sim.calibrated)
        self.assertTrue(self.page.calibrated)
        self.assertTrue(self.page.note_label.isHidden(), "the Not calibrated note goes")
        self.assertIn("Calibration saved", self.status_text())
        self.assertEqual(dlg.next_btn.text(), "Done")
        self.assertTrue(dlg.cancel_btn.isHidden())
        self.assertTrue(dlg.advanced_link.isHidden())
        self.assertIn("Saved to the Robolobster.", dlg.status.text())
        dlg.next_btn.click()                                   # Done
        self.assertFalse(dlg.isVisible())
        wait_until(lambda: self.manual.calibration is None, what="the dialog to close")

        texts = dlg.texts + [self.btn("setUp").text(), self.btn("setUp").toolTip(), UNCALIBRATED_NOTE]
        self.assertEqual([t for t in texts if FORBIDDEN.search(t)], [], "no motor, nip or step")
        self.assertFalse([t for t in texts if "measure how far" in t.lower()], "nothing for the user to measure")

    def test_cancel_while_it_runs_stops_the_film_and_writes_nothing(self):
        calib_before = self.sim.config["calib"]
        dlg = self.open_dialog()
        client = self.manual.client
        assert client is not None
        stops = []
        real_stop = client.stop

        def stop():
            stops.append(True)
            return real_stop()
        client.stop = stop                                     # type: ignore[method-assign]
        dlg.next_btn.click()
        wait_until(lambda: dlg.busy == "move", what="the first move")
        dlg.cancel_btn.click()
        self.assertFalse(dlg.isVisible())
        wait_until(lambda: stops == [True], what="Stop to be sent")
        wait_until(lambda: self.sim.motion_direction is None, what="the film to stop")
        wait_until(lambda: self.manual.calibration is None, what="the dialog to close")
        assert dlg.setup is not None
        self.assertEqual(dlg.setup.phase, Phase.CANCELLED)
        self.assertEqual(self.sim.config["calib"], calib_before)
        self.assertFalse(self.sim.calibrated)
        self.assertFalse(self.page.calibrated)
        self.assertTrue(self.btn("setUp").isEnabled(), "Set Up can be opened again")

    def test_cancel_on_the_result_writes_nothing(self):
        calib_before = self.sim.config["calib"]
        dlg = self.open_dialog()
        self.run_to_end(dlg)
        self.assertEqual(dlg.next_btn.text(), SAVE_TEXT)
        dlg.cancel_btn.click()
        wait_until(lambda: self.manual.calibration is None, what="the dialog to close")
        self.assertEqual(self.sim.config["calib"], calib_before)
        self.assertFalse(self.sim.calibrated)

    def test_a_blank_gate_is_refused_and_try_again_sets_up(self):
        self.sim.film.leading_edge_mm = -60.0                  # the film stops short of the gate
        dlg = self.open_dialog()
        before = self.sim.film.leading_edge_mm
        self.run_to_end(dlg)
        assert dlg.setup is not None
        self.assertEqual(dlg.setup.phase, Phase.REFUSED)
        self.assertEqual(dlg.error.text(), NO_TEXTURE)
        self.assertFalse(dlg.error.isHidden())
        self.assertEqual(dlg.text.text(), SETUP_INTRO, "step 1 again, with the reason")
        self.assertEqual(dlg.next_btn.text(), "Try Again")
        self.assertTrue(dlg.next_btn.isEnabled())
        self.assertFalse(dlg.advanced_link.isHidden())
        self.assertEqual(self.sim.film.leading_edge_mm, before, "nothing moved")

        self.sim.film.leading_edge_mm = self.start_mm          # frame 1 put in
        self.run_to_end(dlg)
        self.assertEqual(dlg.setup.phase, Phase.RESULT, dlg.setup.refusal)
        self.assertTrue(dlg.error.isHidden())
        self.assertEqual(dlg.next_btn.text(), SAVE_TEXT)
        dlg.cancel_btn.click()

    def test_closing_the_app_closes_an_open_dialog(self):
        dlg = self.open_dialog()
        dlg.next_btn.click()
        self.manual.shutdown()
        self.assertFalse(dlg.isVisible())
        self.assertIsNone(QApplication.activeModalWidget(), "nothing waits behind a dialog left open")


class NoLiveViewTest(DialogHarness):
    live_view = False

    def test_no_live_view_is_refused_before_the_film_moves(self):
        calib_before = self.sim.config["calib"]
        dlg = self.open_dialog()
        self.run_to_end(dlg)
        assert dlg.setup is not None
        self.assertEqual(dlg.setup.phase, Phase.REFUSED)
        self.assertEqual(dlg.error.text(), NO_LIVE_VIEW)
        self.assertEqual(dlg.next_btn.text(), "Try Again")
        self.assertEqual(self.sim.film.leading_edge_mm, self.start_mm, "nothing moved")
        self.assertEqual(self.sim.config["calib"], calib_before)
        self.assertEqual([t for t in self.visible_texts(dlg) if FORBIDDEN.search(t)], [])
        dlg.cancel_btn.click()


class AdvancedTest(DialogHarness):

    def test_advanced_closes_the_set_up_and_opens_the_measuring_wizard(self):
        dlg = self.open_dialog()
        texts = self.visible_texts(dlg)
        self.assertIn(ADVANCED_NOTE, texts)
        self.assertIn(ADVANCED_TEXT, dlg.advanced_link.text())
        dlg.advanced_link.linkActivated.emit("advanced")
        self.assertFalse(dlg.isVisible())
        wait_until(lambda: isinstance(self.manual.calibration, CalibrationDialog), what="the measuring wizard")
        wizard = self.manual.calibration
        assert isinstance(wizard, CalibrationDialog)
        self.assertTrue(wizard.isVisible())
        self.assertFalse(self.sim.calibrated, "Advanced… writes nothing")
        wizard.cancel_btn.click()
        wait_until(lambda: self.manual.calibration is None, what="the wizard to close")

    def test_the_measuring_wizard_has_no_button_of_its_own(self):
        self.connect()
        labels = [b.text() for b in self.page.findChildren(QPushButton)]
        self.assertIn("Set Up Robolobster…", labels)
        self.assertNotIn("Calibrate…", labels)
        self.assertIsNone(self.page.findChild(QPushButton, "calibrate"))

    def test_advanced_is_not_offered_while_the_film_moves(self):
        dlg = self.open_dialog()
        dlg.next_btn.click()
        self.assertTrue(dlg.advanced_link.isHidden())
        dlg.advanced_link.linkActivated.emit("advanced")       # a click that slipped through does nothing
        self.assertTrue(dlg.isVisible())
        dlg.cancel_btn.click()


class SetUpButtonTest(DialogHarness):

    def test_set_up_needs_a_connected_idle_robolobster(self):
        self.assertFalse(self.btn("setUp").isEnabled(), "not connected")
        self.connect()
        self.assertTrue(self.btn("setUp").isEnabled())
        self.page.show_roll(State.SETTLE)
        self.assertFalse(self.btn("setUp").isEnabled(), "not while a roll is scanned")
        self.page.show_roll(State.PAUSE)
        self.assertFalse(self.btn("setUp").isEnabled(), "not while a roll waits to resume")
        self.page.show_roll(State.IDLE)
        self.page.show_estop(True)
        self.assertFalse(self.btn("setUp").isEnabled(), "not while the emergency stop is on")
