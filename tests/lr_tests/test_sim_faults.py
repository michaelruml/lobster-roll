"""lobster_roll/sim/robolobster.py: the faults `SimRobolobster.inject` scripts (Autolobster §2.3).

Each test serves the simulator on a LoopbackTransport, drives it with RobolobsterClient on a
VirtualClock and asserts what the client sees. The film truth shows what the device cannot: with no
sensors, a jam, slip, stall or the end of the film still ends in `done`.
"""

import threading
import time
import unittest
from collections.abc import Callable

from lobster_roll.device import protocol as p
from lobster_roll.device.client import (
    DeviceCommandError,
    DeviceDisconnectedError,
    DeviceNotReadyError,
    DeviceRebootedError,
    DeviceTimeoutError,
    RobolobsterClient,
)
from lobster_roll.device.clock import VirtualClock
from lobster_roll.device.transport import LoopbackTransport
from lobster_roll.sim.robolobster import FAULTS, STEPS_PER_MM, FilmTruth, SimRobolobster

TRUE_MM_PER_MM = 1.02  # the first section's true film mm per commanded mm (FilmTruth's default +2 %)


def steps(mm: float) -> float:
    """`mm` rounded to whole drive steps at the built-in calibration, as the device reports it."""
    return round(round(mm * STEPS_PER_MM) / STEPS_PER_MM, 3)


def wait_until(predicate: Callable[[], bool], timeout: float = 5.0) -> bool:
    """Poll in real time, for what the client's threads do on their own."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.002)
    return predicate()


class FaultTestCase(unittest.TestCase):
    def connect(self, film: FilmTruth | None = None, **kwargs) -> RobolobsterClient:
        """A client connected to a fresh simulator on a loopback link; autojump runs the motions."""
        self.clock = VirtualClock(autojump=0.03)
        host, self.sim = SimRobolobster.loopback(self.clock, film=film, **kwargs)
        self.addCleanup(self.sim.close)
        self.client = self.new_client(host)
        return self.client

    def new_client(self, host: LoopbackTransport) -> RobolobsterClient:
        self.events: list[p.Event] = []
        self.lost: list[str] = []
        self.lost_event = threading.Event()

        def on_disconnect(reason: str) -> None:
            self.lost.append(reason)
            self.lost_event.set()

        client = RobolobsterClient(host, self.clock, on_event=self.events.append, on_disconnect=on_disconnect)
        self.addCleanup(client.close)
        client.connect()
        self.events.clear()  # the power-on boot
        return client

    def film_moved(self, start: float) -> float:
        return self.sim.film_offset_mm() - start


class FaultTest(FaultTestCase):
    def test_disconnect_mid_move_drops_the_link_and_stops_the_device(self):
        client = self.connect()
        self.sim.inject("disconnect", at_mm=10.0)
        motion = client.move_mm(30.0)
        with self.assertRaises(DeviceDisconnectedError):
            motion.wait()
        self.assertTrue(self.lost_event.wait(5.0))
        self.assertFalse(client.connected)
        with self.assertRaises(DeviceDisconnectedError):
            client.status()
        # The device stopped at once where the link broke, drive off.
        self.assertEqual(self.sim.state, p.State.IDLE)
        self.assertFalse(self.sim.coils_energised)
        self.assertAlmostEqual(self.sim.pos_mm, 10.0, delta=0.02)

        # Plugged in again: a new link to the same device finds it idle where it stopped.
        host, dev = LoopbackTransport.pair("host", "sim")
        self.sim.serve(dev)
        again = self.new_client(host)
        status = again.status()
        self.assertEqual((status.state, status.drive), (p.State.IDLE, "off"))
        self.assertAlmostEqual(status.pos_mm, 10.0, delta=0.02)

    def test_reset_sends_boot_and_loses_the_position_but_keeps_the_settings(self):
        client = self.connect()
        client.set_config("pitch_mm", 38.0)
        client.zero()
        client.move_mm(5.0).wait()
        self.sim.inject("reset", reason="brownout", at_mm=3.0)
        motion = client.move_mm(20.0)
        with self.assertRaises(DeviceRebootedError):
            motion.wait()
        self.assertIn(p.BootEvent(reason="brownout"), self.events)
        self.assertFalse(client.ready)
        with self.assertRaises(DeviceNotReadyError):
            client.status()

        client.connect()  # hello again (SPEC §4)
        status = client.status()
        self.assertEqual((status.state, status.pos_mm, status.zeroed), (p.State.IDLE, 0.0, False))
        self.assertEqual(status.drive, "off")
        self.assertLess(status.uptime_ms, 1000)  # it has just restarted
        self.assertEqual(client.get_config("pitch_mm"), 38.0)  # non-volatile (SPEC §5.10)
        self.assertEqual(client.advance(1).wait().moved_mm, steps(38.0))

    def test_jam_stops_the_film_but_the_device_reports_done(self):
        client = self.connect()
        start = self.sim.film_offset_mm()
        self.sim.inject("jam", at_mm=10.0)
        end = client.move_mm(30.0).wait()
        self.assertIsInstance(end, p.DoneEvent)
        self.assertEqual(end.moved_mm, steps(30.0))
        self.assertEqual(client.status().pos_mm, steps(30.0))
        self.assertAlmostEqual(self.film_moved(start), 10.0 * TRUE_MM_PER_MM, delta=0.05)

        # The jam stays until it is cleared (the user frees the film).
        jammed_at = self.sim.film_offset_mm()
        client.move_mm(5.0).wait()
        self.assertEqual(self.sim.film_offset_mm(), jammed_at)
        self.sim.clear("jam")
        client.move_mm(5.0).wait()
        self.assertAlmostEqual(self.film_moved(jammed_at), 5.0 * TRUE_MM_PER_MM, delta=0.05)

    def test_slip_moves_the_film_less_than_commanded(self):
        client = self.connect()
        start = self.sim.film_offset_mm()
        self.sim.inject("slip", rate=0.25)
        end = client.move_mm(20.0).wait()
        self.assertIsInstance(end, p.DoneEvent)
        self.assertEqual(end.moved_mm, steps(20.0))
        self.assertAlmostEqual(self.film_moved(start), 20.0 * TRUE_MM_PER_MM * 0.75, delta=0.05)

    def test_stall_loses_steps_without_the_device_noticing(self):
        client = self.connect()
        start = self.sim.film_offset_mm()
        self.sim.inject("stall", steps=204)  # both motors overrun by 204 half-steps, about 2 mm
        end = client.move_mm(20.0).wait()
        self.assertIsInstance(end, p.DoneEvent)
        self.assertEqual(end.moved_mm, steps(20.0))
        true_mm_per_step = TRUE_MM_PER_MM / STEPS_PER_MM
        expected = (round(20.0 * STEPS_PER_MM) - 204) * true_mm_per_step
        self.assertAlmostEqual(self.film_moved(start), expected, delta=0.05)

        # The lost steps are spent: the next move is whole again.
        start = self.sim.film_offset_mm()
        client.move_mm(10.0).wait()
        self.assertAlmostEqual(self.film_moved(start), 10.0 * TRUE_MM_PER_MM, delta=0.05)

    def test_timeout_fires_the_request_timeout_then_stop_status_and_disconnect(self):
        client = self.connect()
        self.sim.inject("timeout", cmd="status")
        before = self.clock.now()
        with self.assertRaises(DeviceTimeoutError):
            client.status()
        self.assertGreaterEqual(self.clock.now() - before, client.request_timeout_s)
        # SPEC §9, host side: stop (answered), status (not answered), then the link is dropped.
        self.assertTrue(self.lost_event.wait(5.0))
        self.assertIn("status", self.lost[0])
        self.assertFalse(client.connected)
        self.assertEqual(self.sim.state, p.State.IDLE)

    def test_slow_replies_inside_the_margin_give_no_false_timeout(self):
        client = self.connect()
        self.sim.inject("slow", ms=1500)  # under the 2 s request timeout
        before = self.clock.now()
        self.assertEqual(client.status().state, p.State.IDLE)
        self.assertGreaterEqual(self.clock.now() - before, 1.5)
        end = client.move_mm(10.0).wait()  # its pings are answered 1.5 s late too
        self.assertIsInstance(end, p.DoneEvent)
        self.assertEqual(end.moved_mm, steps(10.0))
        self.assertTrue(client.connected)
        self.assertEqual(self.lost, [])

        # Past the margin it is a timeout.
        self.sim.inject("slow", ms=2500)
        with self.assertRaises(DeviceTimeoutError):
            client.status()

    def test_garbage_is_logged_and_skipped(self):
        client = self.connect()
        with self.assertLogs("lobster_roll.device", "WARNING") as logs:
            self.sim.inject("garbage")
            self.assertEqual(client.status().state, p.State.IDLE)  # the next line is read again
        self.assertTrue(any("malformed" in line for line in logs.output), logs.output)
        self.assertTrue(client.connected)

    def test_long_line_is_logged_and_skipped(self):
        client = self.connect()
        with self.assertLogs("lobster_roll.device", "WARNING") as logs:
            self.sim.inject("long_line")
            self.assertEqual(client.status().state, p.State.IDLE)
        self.assertTrue(any("512" in line for line in logs.output), logs.output)
        self.assertTrue(client.connected)

    def test_busy_refuses_the_next_move(self):
        client = self.connect()
        self.sim.inject("busy")
        with self.assertRaises(DeviceCommandError) as cm:
            client.move_mm(5.0)
        self.assertEqual(cm.exception.code, p.ErrorCode.BUSY)
        self.assertEqual(client.status().state, p.State.IDLE)  # the device was not moving
        self.assertIsInstance(client.move_mm(5.0).wait(), p.DoneEvent)  # count=1: only one refusal

    def test_film_end_empties_the_gate_while_done_is_still_reported(self):
        film = FilmTruth(leading_edge_mm=150.0)  # in the gate, held by the second section
        client = self.connect(film)
        self.assertTrue(film.in_gate())
        self.sim.inject("film_end", at_mm=5.0)
        end = client.move_mm(20.0).wait()
        self.assertIsInstance(end, p.DoneEvent)
        self.assertEqual(end.moved_mm, steps(20.0))
        self.assertEqual(film.holders(), "none")
        self.assertFalse(film.in_gate())
        self.assertGreater(self.sim.film_offset_mm(), film.length_mm)  # the camera sees past the tail

        gone_at = self.sim.film_offset_mm()
        self.assertIsInstance(client.move_mm(10.0).wait(), p.DoneEvent)
        self.assertEqual(self.sim.film_offset_mm(), gone_at)


class InjectApiTest(unittest.TestCase):
    def test_unknown_faults_and_parameters_are_refused(self):
        sim = SimRobolobster(VirtualClock())
        self.assertNotIn("estop_button", FAULTS)  # e-stop is a host command only
        with self.assertRaises(ValueError):
            sim.inject("estop_button")
        with self.assertRaises(TypeError):
            sim.inject("slip", rate=0.1, at_mm=3)
        with self.assertRaises(ValueError):
            sim.inject("reset", reason="cosmic ray")
        with self.assertRaises(ValueError):
            sim.inject("timeout", cmd="home")
        with self.assertRaises(RuntimeError):
            sim.inject("garbage")  # nothing to send it on before serve()

    def test_an_armed_fault_that_the_move_does_not_reach_is_dropped(self):
        clock = VirtualClock()
        sim = SimRobolobster(clock)
        sim.inject("jam", at_mm=50.0)
        self.assertIsInstance(sim.request(p.Move(id=1, mm=10.0)), p.MotionReply)
        sim.run()
        self.assertFalse(sim.film.jammed)
        self.assertIsInstance(sim.request(p.Move(id=2, mm=60.0)), p.MotionReply)
        sim.run()
        self.assertFalse(sim.film.jammed)  # it belonged to the first move

    def test_clear_removes_every_fault(self):
        sim = SimRobolobster(VirtualClock())
        sim.inject("slip", rate=0.5)
        sim.inject("jam")
        sim.inject("stall", steps=10, section=1)
        sim.inject("busy", count=None)
        sim.inject("timeout", cmd="ping")
        sim.clear()
        self.assertEqual((sim.film.slip_rate, sim.film.jammed, sim.film.lost_steps), (0.0, False, [0.0, 0.0]))
        self.assertIsInstance(sim.request(p.Move(id=1, mm=1.0)), p.MotionReply)
        self.assertIsInstance(sim.request(p.Ping(id=2)), p.PingReply)


if __name__ == "__main__":
    unittest.main()
