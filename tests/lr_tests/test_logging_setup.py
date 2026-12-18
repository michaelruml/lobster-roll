"""Lobster Roll's log (lobster_roll/logging_setup.py): where it is, rotation, the Robolobster traffic switch
and the hook that logs an error nobody caught and says so on the window."""

import logging
import logging.handlers
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import TracebackType
from unittest import mock

import support
from PySide6.QtCore import QStandardPaths

import lobster_roll.__main__ as launcher
from dumbconvert import app as dc
from lobster_roll import logging_setup as ls
from lobster_roll import prefs


def text(path: Path) -> str:
    for h in logging.getLogger().handlers:
        h.flush()
    return path.read_text(encoding="utf-8") if path.exists() else ""


class LogTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="lr-log-"))
        self.addCleanup(shutil.rmtree, self.folder, True)
        prefs.settings().remove(ls.TRAFFIC_KEY)
        self.addCleanup(prefs.settings().remove, ls.TRAFFIC_KEY)
        ls.uninstall()                                   # in case the launcher installed it in another test
        self.addCleanup(ls.uninstall)
        self.previous = mock.Mock()                      # the hook before ours: no traceback on the test's stderr
        patcher = mock.patch.object(sys, "excepthook", self.previous)
        patcher.start()
        self.addCleanup(patcher.stop)
        path = ls.install(self.folder)
        assert path is not None
        self.path: Path = path

    # --- Where ----------------------------------------------------------------------------------

    def test_log_sits_beside_the_recovery_file(self):
        self.assertEqual(ls.log_dir(), dc.MainWindow._recovery_path().parent)
        self.assertEqual(ls.log_path(), ls.log_dir() / "lobster-roll.log")
        self.assertEqual(ls.log_path().parent, dc.MainWindow._recovery_path().with_name("dumbconvert.log").parent)

    def test_the_launcher_uses_lobster_rolls_data_folder(self):
        ls.uninstall()
        name = support.qapp.applicationName()
        self.addCleanup(support.qapp.setApplicationName, name)
        with mock.patch.object(ls, "install") as install:
            launcher.start_logging()
        install.assert_called_once_with()
        data = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
        self.assertTrue(data.rstrip("/").endswith("Lobster Roll"), data)

    def test_writes_lobster_roll_messages_and_others_warnings(self):
        self.assertEqual(self.path, self.folder / "lobster-roll.log")
        logging.getLogger("lobster_roll.capture.manual").info("connected to the sim")
        logging.getLogger("dumbconvert.something").info("not written: below WARNING")
        logging.getLogger("dumbconvert.something").warning("disk nearly full")
        log = text(self.path)
        self.assertIn("lobster_roll.capture.manual: connected to the sim", log)
        self.assertIn("disk nearly full", log)
        self.assertNotIn("not written", log)
        self.assertIn("Lobster Roll ", log)               # the first line names the version

    def test_install_twice_adds_one_handler(self):
        before = len(logging.getLogger().handlers)
        self.assertEqual(ls.install(self.folder), self.path)
        self.assertEqual(len(logging.getLogger().handlers), before)

    def test_unwritable_folder_runs_without_a_log(self):
        ls.uninstall()
        blocker = self.folder / "file"
        blocker.write_text("x")
        with mock.patch("sys.stderr"):
            self.assertIsNone(ls.install(blocker / "sub"))
        logging.getLogger("lobster_roll").info("goes nowhere, raises nothing")

    # --- Rotation -------------------------------------------------------------------------------

    def test_rotates_at_5_mb_keeping_5(self):
        handler = ls._handler
        assert isinstance(handler, logging.handlers.RotatingFileHandler)
        self.assertEqual((handler.maxBytes, handler.backupCount), (5 * 1024 * 1024, 5))
        handler.maxBytes = 2000                          # the same rotation, small enough to watch
        for i in range(400):
            logging.getLogger("lobster_roll").info("line %03d %s", i, "x" * 40)
        names = sorted(p.name for p in self.folder.iterdir())
        self.assertEqual(names, ["lobster-roll.log", *(f"lobster-roll.log.{i}" for i in range(1, 6))])

    # --- Robolobster traffic --------------------------------------------------------------------

    def test_traffic_is_off_by_default(self):
        self.assertFalse(ls.traffic_on())
        logging.getLogger("lobster_roll.device").debug("-> {\"cmd\":\"hello\"}")
        logging.getLogger("lobster_roll.camera.calls").debug("_capture()")
        log = text(self.path)
        self.assertNotIn("hello", log)
        self.assertNotIn("_capture", log)

    def test_traffic_switch_logs_device_and_camera_at_debug(self):
        ls.set_traffic(True)
        self.assertTrue(prefs.settings().value(ls.TRAFFIC_KEY, False, type=bool), "saved through prefs.settings()")
        self.assertTrue(ls.traffic_on())
        logging.getLogger("lobster_roll.device").debug("-> {\"cmd\":\"hello\"}")
        logging.getLogger("lobster_roll.camera.calls").debug("_capture()")
        logging.getLogger("lobster_roll.capture.roll_job").debug("not traffic")
        log = text(self.path)
        self.assertIn('lobster_roll.device: -> {"cmd":"hello"}', log)
        self.assertIn("lobster_roll.camera.calls: _capture()", log)
        self.assertNotIn("not traffic", log)
        ls.set_traffic(False)
        logging.getLogger("lobster_roll.device").debug("after off")
        self.assertNotIn("after off", text(self.path))

    def test_saved_switch_applies_at_install(self):
        ls.uninstall()
        prefs.settings().setValue(ls.TRAFFIC_KEY, True)
        ls.install(self.folder)
        self.assertEqual(logging.getLogger("lobster_roll.device").getEffectiveLevel(), logging.DEBUG)

    def test_camera_worker_logs_each_call(self):
        from functools import partial

        from lobster_roll.capture.camera_worker import _call_name

        self.assertEqual(_call_name(partial(lambda *a: None, "iso", "200")), "<lambda>('iso', '200')")

        def _close():
            pass
        self.assertEqual(_call_name(_close), "_close()")

    # --- Errors nobody caught -------------------------------------------------------------------

    def boom(self) -> tuple[type[BaseException], BaseException, TracebackType | None]:
        try:
            raise ValueError("bad frame")
        except ValueError as e:
            return type(e), e, e.__traceback__

    def test_uncaught_error_is_logged_and_shown(self):
        win = support.window()
        self.addCleanup(support.close, win)
        win.add_rolls([support.test_file("crash")])     # a photo shows, so the toast over it can too
        support.idle(win)
        win.set_tab(0)
        support.pump(0.05)
        sys.excepthook(*self.boom())
        support.pump(0.05)
        log = text(self.path)
        self.assertIn("CRITICAL", log)
        self.assertIn("ValueError: bad frame", log)
        self.assertIn("Traceback", log)
        self.assertTrue(win.toast.isVisible())
        self.assertEqual(win.toast.text(), ls.CRASH_TOAST)
        self.assertEqual(win.statusBar().currentMessage(), ls.CRASH_TOAST)
        self.previous.assert_called_once()               # the traceback still reaches stderr

    def test_without_a_photo_the_status_bar_says_it(self):
        win = support.window()
        self.addCleanup(support.close, win)
        win.set_tab(3)                                   # Settings: no photo to show a toast over
        support.pump(0.05)
        sys.excepthook(*self.boom())
        support.pump(0.05)
        self.assertEqual(win.statusBar().currentMessage(), ls.CRASH_TOAST)

    def test_toast_on_the_capture_page_while_it_shows(self):
        win = support.window()
        self.addCleanup(support.close, win)
        win.set_tab(4)
        support.pump(0.05)
        sys.excepthook(*self.boom())
        support.pump(0.05)
        self.assertTrue(win.capture_page.toast.isVisible())
        self.assertEqual(win.capture_page.toast.text(), ls.CRASH_TOAST)

    def test_error_on_another_thread_is_logged_and_shown(self):
        win = support.window()
        self.addCleanup(support.close, win)
        win.set_tab(0)

        def worker():
            raise RuntimeError("serial port vanished")
        t = threading.Thread(target=worker, name="robolobster-test")
        t.start()
        t.join()
        support.pump(0.05)                               # the notice crosses to the GUI thread
        log = text(self.path)
        self.assertIn("on thread robolobster-test", log)
        self.assertIn("RuntimeError: serial port vanished", log)
        self.assertEqual(win.statusBar().currentMessage(), ls.CRASH_TOAST)

    def test_keyboard_interrupt_is_not_reported(self):
        with mock.patch.object(sys, "__excepthook__") as default:
            sys.excepthook(KeyboardInterrupt, KeyboardInterrupt(), None)
        default.assert_called_once()
        self.assertNotIn("CRITICAL", text(self.path))

    def test_uninstall_puts_the_hooks_back(self):
        ls.uninstall()
        self.assertIs(sys.excepthook, self.previous)
        self.assertIsNot(threading.excepthook, ls._thread_excepthook)


if __name__ == "__main__":
    unittest.main()
