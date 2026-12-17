"""A picture of the Capture tab for the docs (docs/img/capture-tab.png), and a check of its widget tree.

The page is rendered offscreen with Manual mode behind it, connected to SimRobolobster and a simulated
camera with live view and a strip loaded, so the picture shows the connected state with a frame in the
gate. The test does not judge looks: it checks that every expected button and setting box is in the
tree by object name, and that the picture was written. The file is rewritten only when the picture
changed, so running the suite does not leave the repository dirty.
"""

import unittest
from pathlib import Path

from PySide6.QtGui import QImage
from PySide6.QtWidgets import QComboBox, QPushButton, QWidget

import support
from lobster_roll.camera.base import APERTURE, ISO, SHUTTER, WHITE_BALANCE
from lobster_roll.camera.simulated import SimulatedCamera
from lobster_roll.capture.roll_job import RollSpec
from lobster_roll.capture.roll_scan import advance_summary
from lr_tests.test_manual_mode import Harness, wait_until

SHOT = support.ROOT / "docs" / "img" / "capture-tab.png"

BUTTONS = ("captureConnect", "captureReconnect", "captureReset", "copyDiagnostics",
           "jogBack10", "jogBack1", "jogForward1", "jogForward10",
           "advanceFrame", "captureFrame", "openInConvert", "stopFilm", "emergencyStop",
           "startRollScan", "pauseRollScan", "stopRollScan", "retakeFrame", "rollContinue", "rollCancel",
           "convertScanned", "resumeRoll")
CONTROLS = (SHUTTER, APERTURE, ISO, WHITE_BALANCE)


def save_if_changed(image: QImage, path: Path) -> None:
    """Write `image` to `path` unless the file there already holds the same pixels."""
    old = QImage(str(path))
    if not old.isNull() and old.convertToFormat(image.format()) == image:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    assert image.save(str(path)), f"could not write {path}"


class CapturePageRenderTest(Harness):

    def open_camera(self, _info):
        return SimulatedCamera(self.sim.film_offset_mm)       # with live view: the picture shows a frame

    def test_renders_the_capture_tab_with_every_button(self):
        film = self.sim.film
        film.leading_edge_mm = film.frame_centre_mm(2)          # a strip loaded with its second frame in the gate
        self.connect()
        wait_until(lambda: self.page.viewer.image is not None, what="a live-view frame")
        self.manual.camera.stop_live_view()                      # type: ignore[union-attr]
        support.pump(0.1)                                        # the last frame in flight lands
        self.page.say("Robolobster connected: firmware 0.1.0.", 0)   # the same line on every run
        self.page.show_roll_fields("Roll_012", 36, 6, advance_summary(RollSpec("Roll_012")))   # as RollScan fills it

        names = {w.objectName() for w in self.page.findChildren(QPushButton)}
        self.assertEqual(set(BUTTONS) - names, set(), "missing buttons")
        boxes = {w.objectName() for w in self.page.findChildren(QComboBox)}
        self.assertEqual({f"control_{n}" for n in CONTROLS} - boxes, set(), "missing camera settings")
        self.assertIsNotNone(self.page.findChild(QWidget, "liveView"))

        support.pump(0.2)                                        # the column's layout settles (the badge)
        image = self.host.grab().toImage()
        self.assertEqual((image.width(), image.height()), (1200, 800))
        save_if_changed(image, SHOT)
        self.assertTrue(SHOT.is_file())
        self.assertFalse(QImage(str(SHOT)).isNull())


if __name__ == "__main__":
    unittest.main()
