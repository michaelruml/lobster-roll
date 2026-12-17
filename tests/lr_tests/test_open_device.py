"""lobster_roll.device.open_device and the LOBSTER_ROLL_SIMULATE switch, and SimTransport behind it.

The simulated device runs on `RealClock`, as in the app, so these tests use short moves (well under a
second each).
"""

import os
import threading
import unittest
from unittest import mock

import lobster_roll.device as device
from lobster_roll import SIMULATE_ENV, simulating
from lobster_roll.device import DeviceNotFoundError, open_device
from lobster_roll.device import protocol as p
from lobster_roll.device.client import DeviceDisconnectedError, RobolobsterClient
from lobster_roll.device.clock import RealClock, VirtualClock
from lobster_roll.device.transport import DiscoveredDevice, LoopbackTransport, SerialTransport, TransportError
from lobster_roll.sim import SimRobolobster, SimTransport

SHORT_MM = 0.5  # about 0.3 s at the simulator's acceleration
WAIT_S = 5.0


def wait_for(predicate, timeout: float = WAIT_S) -> bool:
    end = RealClock().now() + timeout
    while RealClock().now() < end:
        if predicate():
            return True
        threading.Event().wait(0.01)
    return predicate()


def found(*urls: str) -> list[DiscoveredDevice]:
    return [DiscoveredDevice(url=u, serial_number=None, description="Robolobster", vid=None, pid=None) for u in urls]


class SimulatingTest(unittest.TestCase):
    def test_only_1_switches_it_on(self):
        for value, expected in [("1", True), ("0", False), ("", False), ("true", False), ("yes", False)]:
            with self.subTest(value=value), mock.patch.dict(os.environ, {SIMULATE_ENV: value}):
                self.assertIs(simulating(), expected)
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(simulating())


class OpenSimulatedTest(unittest.TestCase):
    """`LOBSTER_ROLL_SIMULATE=1`: a client on an in-process simulator."""

    def setUp(self):
        patcher = mock.patch.dict(os.environ, {SIMULATE_ENV: "1"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.events: list[p.Event] = []
        self.lost: list[str] = []
        self.lost_event = threading.Event()

    def open(self, **kwargs) -> RobolobsterClient:
        def on_disconnect(reason: str) -> None:
            self.lost.append(reason)
            self.lost_event.set()

        with mock.patch.object(device, "discover_devices", side_effect=AssertionError("no discovery")):
            client = open_device(on_event=self.events.append, on_disconnect=on_disconnect, **kwargs)
        self.addCleanup(self.sim(client).close)
        self.addCleanup(client.close)
        return client

    @staticmethod
    def sim(client: RobolobsterClient) -> SimRobolobster:
        assert isinstance(client.transport, SimTransport)
        return client.transport.sim

    def test_a_simulator_in_real_time(self):
        client = self.open()
        self.assertIsInstance(client.transport, SimTransport)
        self.assertIsInstance(client.clock, RealClock)
        self.assertIs(self.sim(client).clock, client.clock)
        self.assertFalse(client.connected)  # open_device does not connect

        hello = client.connect()
        start = self.sim(client).film_offset_mm()
        self.assertEqual(hello.hw, "SIM")
        self.assertNotIn("unverified", hello.caps)
        end = client.move_mm(SHORT_MM).wait(WAIT_S)
        self.assertIsInstance(end, p.DoneEvent)
        self.assertAlmostEqual(end.moved_mm, SHORT_MM, delta=0.02)
        film_mm = self.sim(client).film_offset_mm() - start  # the camera hook
        self.assertAlmostEqual(film_mm, SHORT_MM, delta=0.05)
        self.assertEqual([type(e) for e in self.events if isinstance(e, p.BootEvent)], [p.BootEvent])

    def test_a_given_clock_drives_client_and_simulator(self):
        clock = VirtualClock(autojump=0.03)
        client = self.open(clock=clock)
        self.assertIs(client.clock, clock)
        self.assertIs(self.sim(client).clock, clock)
        client.connect()
        end = client.move_mm(38.0).wait(60.0)  # about 6.6 s of virtual time; the timeout is on the clock
        self.assertIsInstance(end, p.DoneEvent)
        self.assertGreater(clock.now(), 6.0)

    def test_reconnect_reaches_the_same_device(self):
        client = self.open()
        client.connect()
        client.move_mm(SHORT_MM).wait(WAIT_S)
        client.close()
        self.assertFalse(client.transport.is_open)

        client.connect()
        self.assertAlmostEqual(client.status().pos_mm, SHORT_MM, delta=0.02)
        boots = [e for e in self.events if isinstance(e, p.BootEvent)]
        self.assertEqual(len(boots), 1, "only the first connection gets boot")

    def test_closing_mid_motion_stops_the_device_as_a_dtr_drop(self):
        client = self.open()
        client.connect()
        client.move_mm(20.0)
        sim = self.sim(client)
        self.assertTrue(sim.coils_energised)
        client.close()
        self.assertTrue(wait_for(lambda: sim.state == p.State.IDLE))
        self.assertFalse(sim.coils_energised)

    def test_the_disconnect_fault_and_connecting_again(self):
        client = self.open()
        client.connect()
        self.sim(client).inject("disconnect")
        self.assertTrue(self.lost_event.wait(WAIT_S))
        self.assertFalse(client.connected)
        with self.assertRaises(DeviceDisconnectedError):
            client.status()

        client.connect()
        self.assertEqual(client.status().state, p.State.IDLE)


class OpenHardwareTest(unittest.TestCase):
    """The switch is off: the first discovered Robolobster."""

    def setUp(self):
        patcher = mock.patch.dict(os.environ, {}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop(SIMULATE_ENV, None)

    def test_no_device_says_how_to_simulate(self):
        with mock.patch.object(device, "discover_devices", return_value=[]):
            with self.assertRaises(DeviceNotFoundError) as caught:
                open_device()
        self.assertIn(SIMULATE_ENV, str(caught.exception))

    def test_the_first_discovered_port(self):
        with mock.patch.object(device, "discover_devices", return_value=found("/dev/cu.usbmodemA", "/dev/cu.usbmodemB")):
            with self.assertLogs("lobster_roll.device", "WARNING"):
                client = open_device()
        self.addCleanup(client.close)
        self.assertIsInstance(client.transport, SerialTransport)
        assert isinstance(client.transport, SerialTransport)
        self.assertEqual(client.transport.url, "/dev/cu.usbmodemA")
        self.assertIsInstance(client.clock, RealClock)
        self.assertFalse(client.connected)

    def test_client_kwargs_pass_through(self):
        def on_disconnect(reason: str) -> None:
            pass

        with mock.patch.object(device, "discover_devices", return_value=found("/dev/cu.usbmodemA")):
            client = open_device(on_disconnect=on_disconnect, request_timeout_s=0.5)
        self.assertIs(client.on_disconnect, on_disconnect)
        self.assertEqual(client.request_timeout_s, 0.5)


class SimTransportTest(unittest.TestCase):
    def test_closed_link_refuses_io(self):
        transport = SimTransport(clock=VirtualClock())
        self.addCleanup(transport.sim.close)
        self.assertFalse(transport.is_open)
        with self.assertRaises(TransportError):
            transport.write_line(b"{}")
        with self.assertRaises(TransportError):
            transport.read_line(0)

    def test_open_twice_keeps_one_link(self):
        transport = SimTransport(clock=VirtualClock())
        self.addCleanup(transport.sim.close)
        transport.open()
        self.addCleanup(transport.close)
        transport.open()
        line = transport.read_line(1.0)
        assert line is not None
        self.assertIsInstance(p.decode(line), p.BootEvent)
        self.assertIsNone(transport.read_line(0.05), "one boot, one link")

    def test_an_old_link_hanging_up_late_does_not_stop_the_new_ones_motion(self):
        # A reconnect can beat the old link's hang-up to the simulator; that hang-up is not a DTR drop.
        sim = SimRobolobster(VirtualClock())
        self.addCleanup(sim.close)
        old_host, old_dev = LoopbackTransport.pair("old-host", "old-sim")
        sim.serve(old_dev)
        new_host, new_dev = LoopbackTransport.pair("new-host", "new-sim")
        sim.serve(new_dev)
        self.addCleanup(new_host.close)
        new_host.write_line(p.encode(p.Move(id=1, mm=20.0)))
        self.assertTrue(wait_for(lambda: sim.state == p.State.MOVING))

        old_host.close()
        old_reader = sim._threads[0]
        old_reader.join(WAIT_S)
        self.assertFalse(old_reader.is_alive())
        self.assertEqual(sim.state, p.State.MOVING)
        self.assertTrue(sim.coils_energised)

        new_host.close()  # the current link's hang-up still stops it
        self.assertTrue(wait_for(lambda: sim.state == p.State.IDLE))

    def test_sim_or_clock_not_both(self):
        with self.assertRaises(ValueError):
            SimTransport(SimRobolobster(VirtualClock()), clock=VirtualClock())


if __name__ == "__main__":
    unittest.main()
