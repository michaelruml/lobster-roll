"""The launcher's options for the packaged app: `--simulate`, `--robolobster-sim [--tcp PORT]`, and the
two checks packaging/check_bundle.py and packaging/check_simulator.py run (`LOBSTER_ROLL_CHECK_BUNDLE=1`,
`LOBSTER_ROLL_CHECK_SIMULATOR=1`). See the module doc of `lobster_roll.__main__`.
"""

import contextlib
import io
import os
import unittest
from typing import Any
from unittest import mock

import support  # noqa: F401  (the QApplication and isolated settings, before any window)

import lobster_roll.__main__ as launcher
from dumbconvert import app as dc
from lobster_roll import DEVICE_ENV, SIMULATE_ENV
from lobster_roll.camera import gphoto_backend
from lobster_roll.camera.gphoto_backend import DriverReport


class LaunchTestCase(unittest.TestCase):
    """Each test starts with neither device variable nor a check variable set, and no restart."""

    def setUp(self):
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in (DEVICE_ENV, SIMULATE_ENV, launcher.CHECK_BUNDLE_ENV, launcher.CHECK_SIMULATOR_ENV):
            os.environ.pop(name, None)
        os.environ["MallocSpaceEfficient"] = "1"
        self.addCleanup(setattr, dc, "APP_NAME", dc.APP_NAME)
        self.addCleanup(setattr, dc, "MainWindow", dc.MainWindow)   # install() adds the Simulator menu

    def run_main(self, *argv: str) -> tuple[Any, Any]:
        """main() with `argv`; returns its exit code (None when it went on to DumbConvert) and dc.main.
        `self.left` is what main() left in sys.argv for DumbConvert."""
        code = None
        with mock.patch.object(launcher.sys, "argv", ["Lobster Roll", *argv]), \
                mock.patch.object(dc, "main") as dc_main:
            try:
                launcher.main()
            except SystemExit as e:
                code = e.code
            self.left = launcher.sys.argv[1:]
        return code, dc_main


class SimulateTest(LaunchTestCase):
    def test_simulate_sets_the_variable_and_is_not_a_file_to_open(self):
        code, dc_main = self.run_main("--simulate", "scan.tif")
        self.assertIsNone(code)
        dc_main.assert_called_once()
        self.assertEqual(os.environ[SIMULATE_ENV], "1")
        self.assertEqual(self.left, ["scan.tif"])

    def test_without_simulate_the_variable_is_left_alone(self):
        self.run_main()
        self.assertNotIn(SIMULATE_ENV, os.environ)

    def test_simulate_with_device_keeps_both(self):
        args, rest = launcher.prepare(["--simulate", "--device", "socket://localhost:5555"])
        self.assertTrue(args.simulate)
        self.assertEqual(rest, [])
        self.assertEqual(os.environ[SIMULATE_ENV], "1")
        self.assertEqual(os.environ[DEVICE_ENV], "socket://localhost:5555")


class RobolobsterSimTest(LaunchTestCase):
    def sim_argv(self, *argv: str) -> tuple[Any, list[str], Any]:
        with mock.patch.object(launcher, "run_robolobster_sim", return_value=0) as run:
            code, dc_main = self.run_main(*argv)
        run.assert_called_once()
        return code, run.call_args.args[0], dc_main

    def test_robolobster_sim_runs_the_simulator_window_not_the_app(self):
        code, sim_argv, dc_main = self.sim_argv("--robolobster-sim")
        self.assertEqual(code, 0)
        self.assertEqual(sim_argv, ["--gui"])
        dc_main.assert_not_called()

    def test_tcp_port_and_further_arguments_go_to_the_simulator(self):
        _, sim_argv, _ = self.sim_argv("--robolobster-sim", "--tcp", "6000", "--fault", "slip:rate=0.02")
        self.assertEqual(sim_argv, ["--gui", "--tcp", "6000", "--fault", "slip:rate=0.02"])

    def test_the_simulators_exit_code_is_the_apps(self):
        with mock.patch.object(launcher, "run_robolobster_sim", return_value=1):
            code, _ = self.run_main("--robolobster-sim")
        self.assertEqual(code, 1)

    def test_tcp_without_robolobster_sim_is_refused(self):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            code, dc_main = self.run_main("--tcp", "6000")
        self.assertEqual(code, 2)
        self.assertIn("--robolobster-sim", err.getvalue())
        dc_main.assert_not_called()

    def test_it_is_the_entry_point_of_python_m_lobster_roll_sim(self):
        with mock.patch("lobster_roll.sim.__main__.main", return_value=0) as sim_main:
            self.assertEqual(launcher.run_robolobster_sim(["--gui", "--tcp", "6000"]), 0)
        sim_main.assert_called_once_with(["--gui", "--tcp", "6000"])

    def test_a_bad_simulator_argument_is_the_simulators_usage_error(self):
        with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as caught:
            launcher.run_robolobster_sim(["--gui", "--fault", "nonsense"])
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("--fault", err.getvalue())


def report(camlibs: int) -> DriverReport:
    return DriverReport("/bundle/gphoto2/libgphoto2/camlibs", camlibs, 4, 2797 if camlibs else 0, 7,
                        "python-gphoto2 2.6.4, libgphoto2 2.5.34", "0.71.1")


class CheckBundleTest(LaunchTestCase):
    def check(self, result: DriverReport | Exception) -> tuple[Any, str, Any]:
        os.environ[launcher.CHECK_BUNDLE_ENV] = "1"
        with mock.patch.object(gphoto_backend, "driver_report") as driver_report, \
                contextlib.redirect_stdout(io.StringIO()) as out:
            if isinstance(result, Exception):
                driver_report.side_effect = result
            else:
                driver_report.return_value = result
            code, dc_main = self.run_main()
        return code, out.getvalue(), dc_main

    def test_drivers_found(self):
        code, out, dc_main = self.check(report(21))
        self.assertEqual(code, 0)
        self.assertIn("camlibs: 21 camera drivers", out)
        self.assertIn("negpy_capture: 0.71.1", out)
        dc_main.assert_not_called()

    def test_no_drivers_fails(self):
        code, out, _ = self.check(report(0))
        self.assertEqual(code, 1)
        self.assertIn("camlibs: 0", out)

    def test_no_gphoto2_fails(self):
        code, out, _ = self.check(ImportError("No module named 'gphoto2'"))
        self.assertEqual(code, 1)
        self.assertIn("camlibs: 0 (python-gphoto2 is missing", out)

    def test_this_install_has_drivers(self):
        try:
            import gphoto2  # noqa: F401
        except ImportError:
            self.skipTest("python-gphoto2 is not installed (vendor/negpy-capture[camera])")
        found = gphoto_backend.driver_report()
        self.assertGreater(found.camlibs, 0)
        self.assertGreater(found.iolibs, 0)
        self.assertGreater(found.models, 0)


class CheckSimulatorTest(LaunchTestCase):
    def test_the_variable_runs_the_check_instead_of_the_app(self):
        os.environ[launcher.CHECK_SIMULATOR_ENV] = "1"
        with mock.patch.object(launcher, "check_simulator", return_value=0) as check:
            code, dc_main = self.run_main("--simulate")
        self.assertEqual(code, 0)
        check.assert_called_once()
        dc_main.assert_not_called()
        self.assertEqual(os.environ[SIMULATE_ENV], "1")

    def test_the_window_on_the_simulator_shows_the_badge(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = launcher.check_simulator()
        lines = out.getvalue().splitlines()
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn("SIMULATED Robolobster badge: shown", lines)
        self.assertTrue(any("at the in-process simulator, simulated" in line for line in lines), lines)


if __name__ == "__main__":
    unittest.main()
