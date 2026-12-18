"""Copy Diagnostics… (lobster_roll/diagnostics.py): the zip's contents (logs, versions, firmware, camera,
the last .roll.json, never an image), the button in Settings › About and on the Capture page, and the
Robolobster traffic switch beside it."""

import json
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import support
from PySide6.QtWidgets import QApplication, QLabel, QMainWindow, QMessageBox, QPushButton

import lobster_roll
from dumbconvert import app as dc
from lobster_roll import diagnostics, logging_setup, prefs
from lobster_roll.capture import roll_job
from lr_tests.test_manual_mode import Harness, wait_until

IMAGES = (".jpg", ".jpeg", ".tif", ".tiff", ".nef", ".arw", ".cr3", ".dng", ".png")


def hello(fw="0.3.1"):
    return SimpleNamespace(fw=fw, proto="1.0", hw="rl-a", serial="RL0007", caps=("calib",), calibrated=True)


class ZipTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="lr-diag-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.data = self.tmp / "data"
        self.data.mkdir()
        patcher = mock.patch.object(logging_setup, "log_dir", lambda: self.data)
        patcher.start()
        self.addCleanup(patcher.stop)
        store = prefs.settings()
        for key in (roll_job.ROLL_DIR_KEY, roll_job.ROLL_ACTIVE_KEY, logging_setup.TRAFFIC_KEY):
            store.remove(key)
            self.addCleanup(prefs.settings().remove, key)
        self.rolls = self.tmp / "Rolls"
        roll_job.set_roll_dir(self.rolls)

    def roll(self, name: str, frames: int = 2) -> Path:
        folder = self.rolls / name
        folder.mkdir(parents=True)
        (folder / roll_job.STATE_FILE).write_text(json.dumps({"name": name, "frames_done": frames}))
        for i in range(frames):
            (folder / f"{name}_{i + 1:02d}.NEF").write_bytes(b"raw")
        (folder / "preview.jpg").write_bytes(b"jpg")
        return folder

    def window(self, fw: str | None = "0.3.1", model: str | None = "Nikon D810"):
        camera = SimpleNamespace(model=model, driver="Nikon DSC D810", backend="gphoto") if model else None
        return SimpleNamespace(capture_manual=SimpleNamespace(hello=hello(fw) if fw else None, camera_info=camera))

    def unzip(self, path: Path) -> dict[str, bytes]:
        with zipfile.ZipFile(path) as z:
            return {n: z.read(n) for n in z.namelist()}

    def test_zip_holds_logs_versions_and_the_last_roll_but_no_images(self):
        (self.data / "lobster-roll.log").write_text("now\n")
        (self.data / "lobster-roll.log.1").write_text("before\n")
        (self.data / "dumbconvert.log").write_text("windowed\n")
        (self.data / "recovery.json").write_text("{}")         # DumbConvert's work, not ours to send
        (self.data / "snapshot.png").write_bytes(b"png")
        older = self.roll("Roll_001")
        newer = self.roll("Roll_002")
        import os
        os.utime(older / roll_job.STATE_FILE, (1, 1))
        files = self.unzip(diagnostics.write_zip(self.tmp / "d.zip", self.window()))
        self.assertEqual(sorted(files), ["about.txt", "logs/dumbconvert.log", "logs/lobster-roll.log",
                                         "logs/lobster-roll.log.1", f"roll/{newer.name}/.roll.json"])
        self.assertFalse([n for n in files if n.lower().endswith(IMAGES)])
        about = files["about.txt"].decode()
        self.assertIn(f"Lobster Roll {lobster_roll.__version__}", about)
        self.assertIn("DumbConvert ", about)
        self.assertIn("NegPy ", about)
        self.assertIn("negpy_capture ", about)
        self.assertIn("Robolobster: firmware 0.3.1, protocol 1.0", about)
        self.assertIn("Camera: Nikon D810", about)
        self.assertIn("Robolobster traffic logging: off", about)

    def test_unfinished_roll_comes_before_a_newer_finished_one(self):
        active = self.roll("Roll_001")
        self.roll("Roll_002")
        roll_job._set_active_roll(active)
        self.assertEqual(diagnostics.last_roll_state(), active / roll_job.STATE_FILE)

    def test_nothing_connected_and_no_rolls(self):
        files = self.unzip(diagnostics.write_zip(self.tmp / "d.zip", self.window(fw=None, model=None)))
        self.assertEqual(sorted(files), ["about.txt"])
        about = files["about.txt"].decode()
        self.assertIn("Robolobster: not connected since the app started", about)
        self.assertIn("Camera: none opened", about)
        self.assertIsNone(diagnostics.last_roll_state())

    def test_copy_saves_and_puts_the_file_on_the_clipboard(self):
        host = QMainWindow()
        self.addCleanup(host.close)
        # The offscreen platform crashes at exit while its clipboard still holds the zip's QMimeData.
        self.addCleanup(QApplication.clipboard().clear)
        target = self.tmp / "out.zip"
        asked = []
        path = diagnostics.copy_diagnostics(host, ask=lambda _p, suggested: asked.append(suggested) or target)
        self.assertEqual(path, target)
        self.assertTrue(zipfile.is_zipfile(target))
        self.assertEqual(asked[0].name, diagnostics.default_name())
        self.assertTrue(asked[0].name.startswith("Lobster Roll Diagnostics "))
        urls = QApplication.clipboard().mimeData().urls()
        self.assertEqual([u.toLocalFile() for u in urls], [str(target)])
        self.assertIn("Paste the file into an email", host.statusBar().currentMessage())

    def test_cancel_writes_nothing(self):
        self.assertIsNone(diagnostics.copy_diagnostics(None, ask=lambda *_: None))

    def test_unwritable_folder_says_what_to_do(self):
        with mock.patch.object(QMessageBox, "warning") as warning:
            path = diagnostics.copy_diagnostics(None, ask=lambda *_: self.tmp / "missing" / "d.zip")
        self.assertIsNone(path)
        self.assertIn("Choose another folder and try again.", warning.call_args.args[2])


def child(win, name: str) -> QPushButton:
    b = win.findChild(QPushButton, name)
    assert b is not None, name
    return b


class SettingsAboutTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, dc, "APP_NAME", dc.APP_NAME)
        prefs.settings().remove(logging_setup.TRAFFIC_KEY)
        self.addCleanup(prefs.settings().remove, logging_setup.TRAFFIC_KEY)
        self.addCleanup(logging_setup._apply_traffic, False)

    def open(self):
        win = support.window()
        self.addCleanup(support.close, win)
        return win

    def test_rows_under_lobster_rolls_name(self):
        dc.APP_NAME = lobster_roll.APP_NAME
        win = self.open()
        names = [w.text() for w in win.settings_page.findChildren(QLabel)]
        about = next(i for i, t in enumerate(names) if "NegPy engine" in t)
        self.assertLess(about, names.index("Robolobster traffic"))      # the About text first, then the rows
        self.assertIn("Diagnostics", names)
        switch = child(win, "robolobsterTraffic")
        self.assertFalse(switch.isChecked())
        switch.click()
        self.assertTrue(prefs.settings().value(logging_setup.TRAFFIC_KEY, False, type=bool))
        button = child(win, "copyDiagnosticsSettings")
        self.assertEqual(button.text(), "Copy Diagnostics…")
        with mock.patch.object(diagnostics, "copy_diagnostics") as copy:
            button.click()
        copy.assert_called_once_with(win)

    def test_switch_shows_the_saved_setting(self):
        dc.APP_NAME = lobster_roll.APP_NAME
        prefs.settings().setValue(logging_setup.TRAFFIC_KEY, True)
        self.assertTrue(child(self.open(), "robolobsterTraffic").isChecked())

    def test_dumbconvert_alone_has_no_rows(self):
        win = self.open()
        self.assertIsNone(win.findChild(QPushButton, "copyDiagnosticsSettings"))
        self.assertIsNone(win.findChild(QPushButton, "robolobsterTraffic"))


class CapturePanelTest(Harness):
    def test_button_on_the_robolobster_panel(self):
        b = self.btn("copyDiagnostics")
        self.assertTrue(b.isEnabled(), "works before Connect: the logs are worth sending then too")
        self.connect()
        info, camera = self.manual.hello, self.manual.camera_info
        assert info is not None and camera is not None
        self.assertEqual(info.fw, "0.1.0")
        about = diagnostics.about_text(SimpleNamespace(capture_manual=self.manual))
        self.assertIn("Robolobster: firmware 0.1.0", about)
        self.assertIn(f"Camera: {camera.model}", about)
        with mock.patch.object(diagnostics, "copy_diagnostics") as copy:
            b.click()
            wait_until(lambda: copy.called, what="Copy Diagnostics")
        copy.assert_called_once_with(self.host)


if __name__ == "__main__":
    unittest.main()
