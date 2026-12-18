"""Lobster Roll runs under its own name: its data, session, recovery file, log and settings never
share DumbConvert's."""

import os
import sys
import unittest
from unittest import mock

import support
from PySide6.QtCore import QStandardPaths
from PySide6.QtWidgets import QLabel

import dumbconvert
import lobster_roll
import lobster_roll.__main__ as launcher
import lobster_roll.prefs
from dumbconvert import app as dc


class IdentityTest(unittest.TestCase):
    def setUp(self):
        name = support.qapp.applicationName()
        self.addCleanup(support.qapp.setApplicationName, name)
        self.addCleanup(setattr, dc, "APP_NAME", dc.APP_NAME)

    def test_window_and_data_folder(self):
        launcher.install()
        support.qapp.setApplicationName(dc.APP_NAME)        # as dc.main() does
        win = dc.MainWindow()
        self.addCleanup(win.close)
        self.addCleanup(win._recovery_timer.stop)
        data = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
        self.assertTrue(data.rstrip("/").endswith("Lobster Roll"), data)
        self.assertEqual(win.windowTitle(), "Lobster Roll")
        about = [w.text() for w in win.findChildren(QLabel) if "NegPy engine" in w.text()]
        self.assertEqual(len(about), 1)
        self.assertTrue(about[0].startswith(f"Lobster Roll {lobster_roll.__version__}, built on DumbConvert "), about[0])

    def test_dumbconvert_about_unchanged(self):
        win = dc.MainWindow()
        self.addCleanup(win.close)
        self.addCleanup(win._recovery_timer.stop)
        about = [w.text() for w in win.findChildren(QLabel) if "NegPy engine" in w.text()]
        self.assertTrue(about[0].startswith(f"DumbConvert {dumbconvert.__version__} converts"), about[0])


class LauncherTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, dc, "APP_NAME", dc.APP_NAME)

    def test_starts_dumbconvert_under_its_own_name(self):
        with mock.patch.object(dc, "main") as main, mock.patch.dict(os.environ, {"MallocSpaceEfficient": "1"}), \
                mock.patch.object(launcher, "start_logging") as logging_started:
            launcher.main()
        main.assert_called_once()
        logging_started.assert_called_once()                 # the log and the error hooks, before the window
        self.assertEqual(dc.APP_NAME, "Lobster Roll")

    def test_restarts_as_lobster_roll_not_dumbconvert(self):
        # Without MallocSpaceEfficient, dc.main() would restart as `python -m dumbconvert` and lose the name
        env = {k: v for k, v in os.environ.items() if k != "MallocSpaceEfficient"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(sys, "platform", "darwin"), \
                mock.patch.object(sys, "argv", ["lobster_roll", "roll"]), \
                mock.patch.object(os, "execv", side_effect=OSError) as execv, mock.patch.object(dc, "main") as main, \
                mock.patch.object(launcher, "start_logging"):
            launcher.main()
            self.assertEqual(os.environ.get("MallocSpaceEfficient"), "1")
        self.assertEqual(execv.call_args.args[1][1:], ["-m", "lobster_roll", "roll"])
        main.assert_called_once()                            # the restart failed: carries on


class SettingsTest(unittest.TestCase):
    def test_own_settings_without_legacy_copy(self):
        self.assertEqual(dumbconvert.IDENTITY, ("Lobster Roll", "Lobster Roll"))
        with mock.patch.object(dumbconvert, "move_legacy") as move:
            store = dumbconvert.settings()                   # only opened, nothing written
        move.assert_not_called()
        self.assertEqual((store.organizationName(), store.applicationName()), ("Lobster Roll", "Lobster Roll"))

    def test_lobster_roll_tests_use_an_isolated_store(self):
        self.assertTrue(lobster_roll.prefs.settings().fileName().startswith(str(support.TMP)))


if __name__ == "__main__":
    unittest.main()
