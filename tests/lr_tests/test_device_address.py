"""Reaching the Robolobster by address: `open_device(device=)`, `LOBSTER_ROLL_DEVICE` and `--device`.

The order is: the `device=` argument, then `LOBSTER_ROLL_DEVICE`, then `LOBSTER_ROLL_SIMULATE=1`, then
discovery. An address opens `SerialTransport`, so the simulator over TCP (`SimServer`) and the
firmware in QEMU are reached as `socket://host:port`.
"""

import contextlib
import io
import os
import unittest
from unittest import mock

import lobster_roll.__main__ as launcher
import lobster_roll.device as device
from dumbconvert import app as dc
from lobster_roll import DEVICE_ENV, SIMULATE_ENV
from lobster_roll.device import DeviceAddressError, DeviceError, check_address, open_device
from lobster_roll.device import protocol as p
from lobster_roll.device.client import DeviceDisconnectedError, RobolobsterClient
from lobster_roll.device.clock import VirtualClock
from lobster_roll.device.transport import DiscoveredDevice, SerialTransport
from lobster_roll.sim import SimRobolobster, SimServer, SimTransport

SHORT_MM = 0.5  # about 0.3 s at the simulator's acceleration
WAIT_S = 5.0
NO_DISCOVERY = AssertionError("no discovery")


class EnvTestCase(unittest.TestCase):
    """Starts each test with neither variable set; `env()` sets them for one test."""

    def setUp(self):
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop(DEVICE_ENV, None)
        os.environ.pop(SIMULATE_ENV, None)

    def env(self, **values: str) -> None:
        os.environ.update(values)

    def open(self, **kwargs) -> RobolobsterClient:
        with mock.patch.object(device, "discover_devices", side_effect=NO_DISCOVERY):
            client = open_device(**kwargs)
        self.addCleanup(client.close)
        sim = getattr(client.transport, "sim", None)
        if sim is not None:
            self.addCleanup(sim.close)
        return client

    def url(self, client: RobolobsterClient) -> str:
        self.assertIsInstance(client.transport, SerialTransport)
        assert isinstance(client.transport, SerialTransport)
        return client.transport.url


class PrecedenceTest(EnvTestCase):
    def test_the_argument_wins_over_both_variables(self):
        self.env(**{DEVICE_ENV: "socket://localhost:5000", SIMULATE_ENV: "1"})
        self.assertEqual(self.url(self.open(device="socket://localhost:6000")), "socket://localhost:6000")

    def test_the_variable_wins_over_simulate(self):
        self.env(**{DEVICE_ENV: " socket://localhost:5000 ", SIMULATE_ENV: "1"})
        self.assertEqual(self.url(self.open()), "socket://localhost:5000")

    def test_simulate_without_an_address_is_unchanged(self):
        self.env(**{SIMULATE_ENV: "1"})
        self.assertIsInstance(self.open(clock=VirtualClock()).transport, SimTransport)

    def test_a_blank_variable_is_unset(self):
        self.env(**{DEVICE_ENV: "  ", SIMULATE_ENV: "1"})
        self.assertIsInstance(self.open(clock=VirtualClock()).transport, SimTransport)

    def test_discovery_last(self):
        found = [DiscoveredDevice(url="/dev/cu.usbmodemA", serial_number=None, description="", vid=None, pid=None)]
        with mock.patch.object(device, "discover_devices", return_value=found):
            client = open_device()
        self.addCleanup(client.close)
        self.assertEqual(self.url(client), "/dev/cu.usbmodemA")

    def test_no_device_names_both_variables(self):
        with mock.patch.object(device, "discover_devices", return_value=[]):
            with self.assertRaises(device.DeviceNotFoundError) as caught:
                open_device()
        self.assertIn(DEVICE_ENV, str(caught.exception))
        self.assertIn(SIMULATE_ENV, str(caught.exception))


class BadAddressTest(EnvTestCase):
    def test_bad_addresses_are_refused_before_connecting(self):
        for url in ["nonsense://x", "socket://localhost", "socket://localhost:abc", "socket://localhost:99999",
                    "socket://:5555", "rfc2217://host"]:
            with self.subTest(url=url), mock.patch.object(device, "discover_devices", side_effect=NO_DISCOVERY):
                with self.assertRaises(DeviceAddressError) as caught:
                    open_device(device=url)
                self.assertIsInstance(caught.exception, DeviceError)
                self.assertIn(repr(url), str(caught.exception))
                self.assertIn("host:port", str(caught.exception))

    def test_a_bad_variable_is_refused_too(self):
        self.env(**{DEVICE_ENV: "nonsense://x", SIMULATE_ENV: "1"})
        with self.assertRaises(DeviceAddressError):
            open_device()

    def test_an_empty_argument(self):
        with self.assertRaises(DeviceAddressError):
            check_address("   ")

    def test_good_addresses(self):
        for url in ["socket://localhost:5555", "socket://127.0.0.1:1", "rfc2217://host:2217", "/dev/cu.usbmodemA"]:
            with self.subTest(url=url):
                self.assertEqual(check_address(f" {url}\n"), url)

    def test_nothing_listening_is_a_disconnected_error_naming_the_address(self):
        with SimServer(port=0) as server:
            url = server.url  # a port that was free a moment ago and is closed now
        client = self.open(device=url)
        with self.assertRaises(DeviceDisconnectedError) as caught:
            client.connect()
        self.assertIn(url, str(caught.exception))


class SimServerTest(EnvTestCase):
    """`--device socket://…` reaches a `SimServer` and drives it."""

    def server(self) -> SimServer:
        server = SimServer(port=0).start()
        self.addCleanup(server.close)
        return server

    def test_device_flag_runs_hello_and_a_move(self):
        server = self.server()
        args, rest = launcher.parse_args(["--device", server.url, "roll.tif"])
        self.assertEqual((args.device, rest), (server.url, ["roll.tif"]))
        self.env(**{DEVICE_ENV: args.device, SIMULATE_ENV: "1"})  # as launcher.main() passes it on

        client = self.open()
        self.assertEqual(self.url(client), server.url)
        start = server.sim.film_offset_mm()
        hello = client.connect()
        self.assertEqual(hello.device, "Robolobster")
        self.assertTrue(client.simulated)
        end = client.move_mm(SHORT_MM).wait(WAIT_S)
        self.assertIsInstance(end, p.DoneEvent)
        self.assertAlmostEqual(end.moved_mm, SHORT_MM, delta=0.02)
        self.assertAlmostEqual(server.sim.film_offset_mm() - start, SHORT_MM, delta=0.05)

    def test_check_connection_prints_the_device_line(self):
        server = self.server()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = launcher.check_connection(server.url)
        self.assertEqual(code, 0, err.getvalue())
        line = out.getvalue().strip()
        self.assertTrue(line.startswith("Robolobster 0.1.0 (hw SIM, serial "), line)
        self.assertTrue(line.endswith(f"at {server.url}, simulated"), line)

    def test_check_connection_fails_with_nothing_listening(self):
        with SimServer(port=0) as server:
            url = server.url
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = launcher.check_connection(url)
        self.assertEqual(code, 1)
        self.assertIn("Could not connect to the Robolobster", err.getvalue())


class SimulatedFlagTest(unittest.TestCase):
    """`client.simulated` comes from `hello`'s `hw`, without a protocol change."""

    def connect(self, **sim_kwargs) -> RobolobsterClient:
        sim = SimRobolobster(VirtualClock(autojump=0.03), **sim_kwargs)
        self.addCleanup(sim.close)
        client = RobolobsterClient(SimTransport(sim), sim.clock)
        self.addCleanup(client.close)
        self.assertFalse(client.simulated, "not before hello")
        client.connect()
        return client

    def test_the_simulator_says_sim(self):
        self.assertTrue(self.connect().simulated)

    def test_hardware_and_qemu_revisions_do_not(self):
        for hw in ["AIO-A", "V2", ""]:
            with self.subTest(hw=hw):
                self.assertFalse(self.connect(hw=hw).simulated)


class LauncherTest(EnvTestCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(setattr, dc, "APP_NAME", dc.APP_NAME)
        self.env(MallocSpaceEfficient="1")  # no restart

    def test_device_goes_to_the_environment_and_the_rest_to_dumbconvert(self):
        argv = ["lobster_roll", "a.tif", "--device=socket://localhost:5555", "folder"]
        with mock.patch.object(launcher.sys, "argv", argv), mock.patch.object(dc, "main") as main:
            launcher.main()
            self.assertEqual(launcher.sys.argv, ["lobster_roll", "a.tif", "folder"])
        main.assert_called_once()
        self.assertEqual(os.environ[DEVICE_ENV], "socket://localhost:5555")

    def test_without_device_the_environment_is_left_alone(self):
        with mock.patch.object(launcher.sys, "argv", ["lobster_roll"]), mock.patch.object(dc, "main"):
            launcher.main()
        self.assertNotIn(DEVICE_ENV, os.environ)

    def test_a_bad_device_exits_before_qt(self):
        err = io.StringIO()
        with mock.patch.object(launcher.sys, "argv", ["lobster_roll", "--device", "nonsense://x"]), \
                mock.patch.object(dc, "main") as main, contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as caught:
                launcher.main()
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("nonsense://x", err.getvalue())
        main.assert_not_called()

    def test_check_connection_exits_before_qt(self):
        server = SimServer(port=0).start()
        self.addCleanup(server.close)
        argv = ["lobster_roll", "--device", server.url, "--check-connection"]
        with mock.patch.object(launcher.sys, "argv", argv), mock.patch.object(dc, "main") as main, \
                contextlib.redirect_stdout(io.StringIO()) as out:
            with self.assertRaises(SystemExit) as caught:
                launcher.main()
        self.assertEqual(caught.exception.code, 0)
        self.assertIn("simulated", out.getvalue())
        main.assert_not_called()

    def test_check_connection_on_the_in_process_simulator(self):
        self.env(**{SIMULATE_ENV: "1"})
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(launcher.check_connection(), 0)
        self.assertIn("at the in-process simulator, simulated", out.getvalue())


if __name__ == "__main__":
    unittest.main()
