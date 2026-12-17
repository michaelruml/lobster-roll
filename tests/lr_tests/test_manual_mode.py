"""Manual mode (lobster_roll/capture/manual.py): the Capture page's buttons on SimRobolobster and the
simulated camera, with the client and the simulator on one VirtualClock.

Each test drives the real threads (the command thread, the client's reader and keep-alive, the camera
worker's QThread) and waits for the page to show the result by spinning the GUI thread's event loop.
The buttons are clicked as a person would; nothing calls the device behind the page's back.
"""

import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path

from PySide6.QtWidgets import QMainWindow, QPushButton

import support
from lobster_roll import prefs
from lobster_roll.advance.strategy import set_selected_preset
from lobster_roll.camera.simulated import SimulatedCamera
from lobster_roll.capture import manual
from lobster_roll.capture.manual import (
    DISCONNECTED_STATUS,
    DISCONNECTED_TOAST,
    MANUAL_DIR_KEY,
    ManualMode,
    next_stem,
)
from lobster_roll.capture.page import CapturePage
from lobster_roll.device import protocol as p
from lobster_roll.device.client import RobolobsterClient
from lobster_roll.device.clock import VirtualClock
from lobster_roll.sim.robolobster import SimRobolobster
from lobster_roll.sim.transport import SimTransport

WAIT_S = 20.0
STEP_MM = 0.02          # pos_mm is rounded to whole drive steps (about 0.01 mm)
MOVES = ("jogBack10", "jogBack1", "jogForward1", "jogForward10", "advanceFrame")


def wait_until(cond, timeout: float = WAIT_S, what: str = "condition") -> None:
    end = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > end:
            raise AssertionError(f"timed out waiting for {what}")
        support.qapp.processEvents()
        time.sleep(0.002)


class Host(QMainWindow):
    """The window around the page: a status bar, and what Open in Convert calls."""

    def __init__(self):
        super().__init__()
        self.added: list[list[Path]] = []
        self.tabs: list[int] = []

    def add_frames(self, paths):
        self.added.append(list(paths))

    def set_tab(self, index):
        self.tabs.append(index)


class Harness(unittest.TestCase):
    """A page in a window, Manual mode behind it, SimRobolobster and the simulated camera behind that."""

    pinmap_verified = True

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="lr-manual-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        store = prefs.settings()
        store.setValue(MANUAL_DIR_KEY, str(self.tmp / "Manual"))
        for key in ("advance/preset", "advance/presets/35/pitch_mm", "advance/presets/120-66/pitch_mm"):
            store.remove(key)
        self.addCleanup(prefs.settings().remove, MANUAL_DIR_KEY)

        self.clock = VirtualClock(autojump=0.05)
        self.sim = SimRobolobster(self.clock, pinmap_verified=self.pinmap_verified)
        self.addCleanup(self.sim.close)
        self.clients: list[RobolobsterClient] = []

        self.host = Host()
        self.page = CapturePage(self.host)
        self.host.setCentralWidget(self.page)
        self.host.resize(1200, 800)
        self.host.show()
        self.addCleanup(self.host.close)
        self.manual = ManualMode(self.page, self.host, device_factory=self.factory, camera_opener=self.open_camera)
        self.addCleanup(self.manual.shutdown)
        support.pump(0.05)

    def factory(self, **kwargs) -> RobolobsterClient:
        client = RobolobsterClient(SimTransport(self.sim), self.clock, **kwargs)
        self.clients.append(client)
        return client

    def open_camera(self, _info):
        return SimulatedCamera(self.sim.film_offset_mm, live_view=False)   # stills only: no frames to render

    # --- helpers --------------------------------------------------------------------------------

    def btn(self, name) -> QPushButton:
        b = self.page.findChild(QPushButton, name)
        assert b is not None, name
        return b

    def status_text(self) -> str:
        return self.host.statusBar().currentMessage()

    def connect(self):
        self.btn("captureConnect").click()
        wait_until(lambda: self.page.connected, what="the Robolobster to connect")
        wait_until(lambda: self.manual.camera_open, what="the camera to open")

    def idle_after(self, click):
        """Click, then wait until the move has ended and the page is ready for the next one."""
        click()
        self.assertTrue(self.page.moving, "the page waits for the move")
        wait_until(lambda: not self.page.moving, what="the move to end")

    def pos(self) -> float:
        return self.manual.client.status().pos_mm  # type: ignore[union-attr]


class ManualModeTest(Harness):

    def test_connect_shows_the_robolobster_and_the_camera(self):
        self.connect()
        self.assertEqual(self.page.link_label.text(), "Connected")
        self.assertIn("Firmware 0.1.0", self.page.version_label.text())
        self.assertNotEqual(self.page.camera_label.text(), "No camera")
        self.assertTrue(all(self.btn(n).isEnabled() for n in MOVES))
        self.assertTrue(self.btn("captureFrame").isEnabled())
        self.assertFalse(self.btn("openInConvert").isEnabled(), "nothing captured yet")

    def test_each_jog_moves_the_film_by_its_distance(self):
        self.connect()
        for name, mm in (("jogForward10", 10.0), ("jogForward1", 1.0), ("jogBack1", -1.0), ("jogBack10", -10.0)):
            with self.subTest(name):
                before = self.pos()
                self.idle_after(self.btn(name).click)
                self.assertAlmostEqual(self.pos() - before, mm, delta=STEP_MM)
                self.assertEqual(self.status_text(), f"Moved the film {abs(mm):g} mm {'forward' if mm > 0 else 'back'}.")

    def test_a_jog_back_finishes_forward(self):
        self.connect()
        directions: list[int] = []
        stop = threading.Event()

        def watch():
            while not stop.is_set():
                d = self.sim.motion_direction
                if d is not None and (not directions or directions[-1] != d):
                    directions.append(d)
                time.sleep(0.001)
        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        self.addCleanup(stop.set)
        before = self.pos()
        self.idle_after(self.btn("jogBack10").click)
        stop.set()
        watcher.join(1)
        self.assertAlmostEqual(self.pos() - before, -10.0, delta=STEP_MM)
        self.assertEqual(directions, [-1, 1], "back past the spot, then the last stretch forward")
        self.assertEqual(self.sim.loaded, (1, 1), "the drive is left loaded forward")

    def test_advance_moves_one_pitch(self):
        self.connect()
        before = self.pos()
        self.idle_after(self.btn("advanceFrame").click)
        self.assertAlmostEqual(self.pos() - before, manual.DEFAULT_PITCH_MM, delta=STEP_MM)
        self.assertEqual(self.sim.config["pitch_mm"], 38.0)
        self.assertEqual(self.status_text(), "Advanced the film one frame (38 mm).")

        set_selected_preset("120 6×6")                             # 6x6 chosen in Settings › Frame advance
        self.addCleanup(prefs.settings().remove, "advance/preset")
        before = self.pos()
        self.idle_after(self.btn("advanceFrame").click)
        self.assertAlmostEqual(self.pos() - before, 63.0, delta=STEP_MM)

    def test_capture_writes_a_file_and_offers_open_in_convert(self):
        self.connect()
        folder = self.tmp / "Manual"
        self.btn("captureFrame").click()
        self.assertTrue(self.page.capturing)
        wait_until(lambda: self.manual.last_capture is not None, what="the capture")
        first = self.manual.last_capture
        assert first is not None
        self.assertTrue(first.is_file())
        self.assertEqual(first.parent, folder)
        self.assertEqual(first.stem, "frame-0001")
        self.assertFalse(self.page.capturing)
        self.assertTrue(self.btn("openInConvert").isEnabled())
        self.assertIn(first.name, self.status_text())

        self.btn("captureFrame").click()
        wait_until(lambda: self.manual.last_capture != first, what="the second capture")
        second = self.manual.last_capture
        assert second is not None
        self.assertEqual(second.stem, "frame-0002")

        self.btn("openInConvert").click()
        self.assertEqual(self.host.added, [[second]])
        self.assertEqual(self.host.tabs, [0])

    def test_emergency_stop_latches_and_reset_clears_it(self):
        self.connect()
        self.manual.jog(100.0)                                     # a long move, about 17 s on the clock
        wait_until(lambda: self.sim.state == p.State.MOVING, what="the move to start")
        self.assertTrue(self.btn("emergencyStop").isEnabled())
        self.btn("emergencyStop").click()
        wait_until(lambda: self.page.estopped and not self.page.moving, what="the emergency stop")
        self.assertEqual(self.sim.state, p.State.ESTOP)
        self.assertFalse(any(self.btn(n).isEnabled() for n in MOVES))
        self.assertTrue(self.btn("captureReset").isEnabled())
        self.assertTrue(self.page.estop_label.isVisibleTo(self.page))

        self.manual.jog(1.0)                                       # refused by the page, not sent
        self.assertFalse(self.page.moving)

        self.btn("captureReset").click()
        wait_until(lambda: not self.page.estopped, what="the reset")
        self.assertEqual(self.sim.state, p.State.IDLE)
        self.assertTrue(all(self.btn(n).isEnabled() for n in MOVES))
        before = self.pos()
        self.idle_after(self.btn("jogForward1").click)
        self.assertAlmostEqual(self.pos() - before, 1.0, delta=STEP_MM)

    def test_stop_ends_a_move_early(self):
        self.connect()
        self.manual.jog(100.0)
        wait_until(lambda: self.sim.state == p.State.MOVING, what="the move to start")
        self.btn("stopFilm").click()
        wait_until(lambda: not self.page.moving, what="the stop")
        self.assertEqual(self.status_text(), "Stopped the film.")
        self.assertLess(self.pos(), 100.0)
        self.assertFalse(self.page.estopped)

    def test_a_disconnect_shows_the_toast_the_message_and_reconnect(self):
        self.connect()
        self.assertFalse(self.btn("captureReconnect").isEnabled())
        self.sim.inject("disconnect")
        wait_until(lambda: not self.page.connected, what="the lost link")
        self.assertTrue(self.page.toast.isVisible())
        self.assertEqual(self.page.toast.text(), DISCONNECTED_TOAST)
        self.assertEqual(self.status_text(), DISCONNECTED_STATUS)
        self.assertEqual(DISCONNECTED_STATUS, "Robolobster disconnected. Click Reconnect when it is plugged in again.")
        self.assertTrue(self.btn("captureReconnect").isEnabled())
        self.assertFalse(any(self.btn(n).isEnabled() for n in MOVES))

        self.btn("captureReconnect").click()
        wait_until(lambda: self.page.connected, what="the reconnect")
        self.assertFalse(self.btn("captureReconnect").isEnabled())
        before = self.pos()
        self.idle_after(self.btn("jogForward1").click)
        self.assertAlmostEqual(self.pos() - before, 1.0, delta=STEP_MM)

    def test_nothing_runs_before_connect(self):
        self.assertIsNone(self.manual.client)
        self.assertIsNone(self.manual.camera)
        self.manual.jog(10.0)
        self.manual.capture()
        self.assertFalse(self.page.moving or self.page.capturing)
        self.assertEqual(self.clients, [])


class UnverifiedTest(Harness):
    pinmap_verified = False

    def test_an_unverified_device_disables_the_moves(self):
        self.connect()
        self.assertTrue(self.manual.client.unverified)  # type: ignore[union-attr]
        self.assertFalse(any(self.btn(n).isEnabled() for n in MOVES))
        self.assertTrue(self.page.note_label.isVisibleTo(self.page))
        self.assertIn("Moves are disabled", self.page.note_label.text())
        before = self.pos()
        self.manual.jog(10.0)                                      # the keys and buttons are off; so is the call
        self.manual.advance()
        self.assertFalse(self.page.moving)
        support.pump(0.1)
        self.assertEqual(self.pos(), before)
        self.assertTrue(self.btn("captureFrame").isEnabled(), "the camera still captures")


class NamesTest(unittest.TestCase):
    def test_next_stem_counts_on_from_the_highest(self):
        tmp = Path(tempfile.mkdtemp(prefix="lr-stems-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        self.assertEqual(next_stem(tmp / "missing"), "frame-0001")
        self.assertEqual(next_stem(tmp), "frame-0001")
        for name in ("frame-0001.DNG", "frame-0007.NEF", "frame-0003.dng", "other.jpg", ".frame-0099.DNG"):
            (tmp / name).write_bytes(b"")
        self.assertEqual(next_stem(tmp), "frame-0008")

    def test_manual_dir_defaults_to_pictures(self):
        store = prefs.settings()
        store.remove(MANUAL_DIR_KEY)
        self.assertEqual(manual.manual_dir(), Path.home() / "Pictures" / "Lobster Roll" / "Manual")
        manual.set_manual_dir("~/Scans")
        self.assertEqual(manual.manual_dir(), Path.home() / "Scans")
        manual.set_manual_dir(None)
        self.assertEqual(manual.manual_dir(), manual.default_manual_dir())

    def test_short_path_fits_a_settings_line(self):
        home = Path.home()
        self.assertEqual(manual.short_path(home / "Pictures" / "Lobster Roll" / "Manual"),
                         "~/Pictures/Lobster Roll/Manual")
        self.assertEqual(manual.short_path(Path("/Volumes/Archive/Film/2026/Lobster Roll/Manual")),
                         "…/Archive/Film/2026/Lobster Roll/Manual")
        self.assertLessEqual(len(manual.short_path(Path("/x/" + "a" * 80))), 40)


class SettingsRowTest(unittest.TestCase):
    """Settings › Scanning setup has the Manual captures row (hook manual-folder)."""

    def test_the_row_shows_the_folder_and_choose_sets_it(self):
        from unittest import mock

        from PySide6.QtWidgets import QLabel

        tmp = Path(tempfile.mkdtemp(prefix="lr-manual-dir-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        self.addCleanup(prefs.settings().remove, MANUAL_DIR_KEY)
        prefs.settings().remove(MANUAL_DIR_KEY)
        win = support.window()
        self.addCleanup(support.close, win)
        choose = win.settings_page.findChild(QPushButton, "chooseManualDir")
        assert choose is not None
        about = [w for w in win.settings_page.findChildren(QLabel) if w.text() == "~/Pictures/Lobster Roll/Manual"]
        self.assertEqual(len(about), 1)
        with mock.patch.object(manual.QFileDialog, "getExistingDirectory", return_value=str(tmp)):
            choose.click()
        self.assertEqual(manual.manual_dir(), tmp)
        self.assertEqual(about[0].text(), manual.short_path(tmp))
        self.assertIn(str(tmp), about[0].toolTip())


if __name__ == "__main__":
    unittest.main()
