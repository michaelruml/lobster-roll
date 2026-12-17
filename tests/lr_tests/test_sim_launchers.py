"""The simulator launchers (`run-lobster-roll-sim.command`, `run-robolobster-sim.command`) and the
Capture page's Simulated Robolobster badge: shown for the in-process simulator and for one over TCP,
"Robolobster firmware in QEMU" for a socket:// device that is not a simulator, nothing for a real device.
"""

import os
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtWidgets import QLabel

from lobster_roll import APP_NAME, DEVICE_ENV, SIMULATE_ENV
from lobster_roll.camera import simulated
from lobster_roll.capture.manual import link_kind
from lobster_roll.capture.page import LINK_BADGES
from lobster_roll.device.client import RobolobsterClient
from lobster_roll.device.clock import RealClock
from lobster_roll.device.transport import SerialTransport
from lobster_roll.sim import control
from lobster_roll.sim.robolobster import SimRobolobster
from lobster_roll.sim.server import SimServer
from lr_tests.test_manual_mode import Harness

REPO = Path(__file__).resolve().parents[2]
LAUNCHERS = ("run-lobster-roll-sim.command", "run-robolobster-sim.command")
SIM_TIP = "Lobster Roll is connected to a simulator, not to a real Robolobster."


class LaunchersTest(unittest.TestCase):
    def test_both_launchers_are_executable_in_git_and_on_disk(self):
        if shutil.which("git") is None or not (REPO / ".git").exists():
            self.skipTest("not a git checkout")
        out = subprocess.run(["git", "ls-files", "-s", *LAUNCHERS], cwd=REPO, capture_output=True, text=True,
                             check=True).stdout
        modes = {line.split("\t")[1]: line.split()[0] for line in out.splitlines()}
        for name in LAUNCHERS:
            with self.subTest(name):
                self.assertEqual(modes.get(name), "100755", f"{name} is committed executable")
                self.assertTrue(os.access(REPO / name, os.X_OK), f"{name} is executable on disk")

    def test_written_like_run_lobster_roll(self):
        plain = (REPO / "run-lobster-roll.command").read_text().splitlines()[0]
        for name in LAUNCHERS:
            with self.subTest(name):
                text = (REPO / name).read_text()
                self.assertEqual(text.splitlines()[0], plain, "the same shebang")
                self.assertIn('cd "$(dirname "$0")"', text)
                self.assertIn(".venv/bin/python -m lobster_roll", text)

    def test_the_app_launcher_starts_the_in_process_simulator(self):
        text = (REPO / "run-lobster-roll-sim.command").read_text()
        self.assertIn("LOBSTER_ROLL_SIMULATE=1", text)
        self.assertIn("unset LOBSTER_ROLL_DEVICE", text)
        self.assertIn("-m lobster_roll\n", text)

    def test_the_robolobster_launcher_serves_on_5555_and_says_how_to_connect(self):
        text = (REPO / "run-robolobster-sim.command").read_text()
        self.assertIn("-m lobster_roll.sim --gui --tcp 5555", text)
        self.assertIn("--device socket://localhost:5555", text)


class BadgeTestCase(Harness):
    """The Capture page in a window, Manual mode behind it; `hw` decides what answers hello."""

    hw = "SIM"

    def setUp(self):
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop(DEVICE_ENV, None)
        os.environ.pop(SIMULATE_ENV, None)
        self.addCleanup(simulated.BACKEND.attach, None)
        self.addCleanup(self.detach_control)
        super().setUp()
        self.sim.hw = self.hw
        self.host.setWindowTitle(APP_NAME)

    @staticmethod
    def detach_control():
        if control._attached is not None:
            control._attached.close()
            control._attached = None

    def badge(self) -> QLabel:
        label = self.page.findChild(QLabel, "simulatedBadge")
        assert label is not None
        return label

    def assert_badge(self, text: str | None, title: str):
        badge = self.badge()
        if text is None:
            self.assertFalse(badge.isVisibleTo(self.page), "no badge")
        else:
            self.assertTrue(badge.isVisibleTo(self.page), "the badge shows")
            self.assertEqual(badge.text(), text)
        self.assertEqual(self.host.windowTitle(), title)


class InProcessBadgeTest(BadgeTestCase):
    def test_the_in_process_simulator_shows_the_badge_until_it_disconnects(self):
        os.environ[SIMULATE_ENV] = "1"
        self.assert_badge(None, APP_NAME)
        self.connect()
        self.assertEqual(self.manual.client.info.hw, "SIM")  # type: ignore[union-attr]
        self.assert_badge("Simulated Robolobster", "Lobster Roll (simulated Robolobster)")
        self.assertEqual(self.badge().toolTip(), SIM_TIP)
        self.page.show_disconnected()
        self.assert_badge(None, APP_NAME)


class RealDeviceBadgeTest(BadgeTestCase):
    hw = "AIO-A"              # what the firmware reports: no simulator marker

    def test_no_badge_for_a_device_whose_hello_has_no_simulator_marker(self):
        self.connect()
        self.assertFalse(self.manual.client.simulated)  # type: ignore[union-attr]
        self.assert_badge(None, APP_NAME)


class TcpBadgeTestCase(BadgeTestCase):
    """The page reaches a `SimServer` at a socket:// address, as `--device socket://…` does."""

    control = True

    def setUp(self):
        self.server = SimServer(SimRobolobster(hw=self.hw), port=0, control=self.control).start()
        self.addCleanup(self.server.sim.close)
        self.addCleanup(self.server.close)     # after Manual mode has shut down (cleanups run last first)
        super().setUp()
        os.environ[DEVICE_ENV] = self.server.url

    def factory(self, **kwargs) -> RobolobsterClient:
        client = RobolobsterClient(SerialTransport(self.server.url), RealClock(), **kwargs)
        self.clients.append(client)
        return client


class SimServerBadgeTest(TcpBadgeTestCase):
    def test_the_simulator_over_tcp_shows_the_badge(self):
        self.connect()
        self.assert_badge("Simulated Robolobster", "Lobster Roll (simulated Robolobster)")
        self.assertEqual(self.badge().toolTip(), SIM_TIP)
        self.assertTrue(self.btn("showSimulator").isVisibleTo(self.page), "its control port answered")


class QemuBadgeTest(TcpBadgeTestCase):
    hw = "AIO-A"              # the firmware's hello, as the uart build in QEMU sends it
    control = False           # and no control port: QEMU has no film model

    def test_the_firmware_in_qemu_is_not_a_simulator(self):
        self.connect()
        self.assertFalse(self.manual.client.simulated)  # type: ignore[union-attr]
        self.assert_badge("Robolobster firmware in QEMU", "Lobster Roll (Robolobster firmware in QEMU)")
        self.assertNotIn("simulat", self.badge().text().lower())
        self.assertFalse(self.btn("showSimulator").isVisibleTo(self.page))


class LinkKindTest(unittest.TestCase):
    def client(self, hw: str | None, url: str | None) -> mock.Mock:
        c = mock.Mock(spec=RobolobsterClient)
        c.info = None if hw is None else mock.Mock(hw=hw)
        c.simulated = hw is not None and "sim" in hw.lower()
        c.transport = mock.Mock(url=url)
        return c

    def test_kinds(self):
        self.assertIsNone(link_kind(None))
        self.assertIsNone(link_kind(self.client(None, "socket://localhost:5555")), "no hello yet")
        self.assertEqual(link_kind(self.client("SIM", None)), "simulator")
        self.assertEqual(link_kind(self.client("SIM", "socket://localhost:5555")), "simulator")
        self.assertEqual(link_kind(self.client("AIO-A", "socket://localhost:5555")), "qemu")
        self.assertIsNone(link_kind(self.client("AIO-A", "/dev/cu.usbmodem1101")))
        self.assertIsNone(link_kind(self.client("AIO-A", None)))
        self.assertEqual(set(LINK_BADGES), {"simulator", "qemu"})


if __name__ == "__main__":
    unittest.main()
