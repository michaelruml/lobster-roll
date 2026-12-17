"""lobster_roll/sim/robolobster.py: SimRobolobster's motion and its hidden film truth.

The hand-over of a cut strip between the two transport sections, the forward finish of reverse
moves, raw moves and backlash, coils, leaders and short strips, driven directly with a VirtualClock;
then the same simulator behind RobolobsterClient on a LoopbackTransport.
"""

import math
import unittest

from lobster_roll.calibration.calib_block import CalibBlock
from lobster_roll.device import protocol as p
from lobster_roll.device.client import DeviceCommandError, RobolobsterClient
from lobster_roll.device.clock import VirtualClock
from lobster_roll.sim.robolobster import SECTION_X, STEPS_PER_MM, FilmTruth, SimRobolobster

NIPS_APART = SECTION_X[1] - SECTION_X[0]  # 203.0


def steps(mm: float) -> float:
    """`mm` rounded to whole drive steps at the built-in calibration, as the device reports it."""
    return round(round(mm * STEPS_PER_MM) / STEPS_PER_MM, 3)


def trapezoid_s(mm: float, speed: float = 6.0, accel: float = 20.0) -> float:
    if mm <= speed * speed / accel:
        return 2 * math.sqrt(mm / accel)
    return 2 * speed / accel + (mm - speed * speed / accel) / speed


class SimTestCase(unittest.TestCase):
    def make(self, film: FilmTruth | None = None, **kwargs) -> SimRobolobster:
        self.clock = VirtualClock()
        self.sim = SimRobolobster(self.clock, film, **kwargs)
        self._id = 0
        return self.sim

    def req(self, cls: type, **fields) -> p.Reply:
        self._id += 1
        return self.sim.request(cls(id=self._id, **fields))

    def move(self, mm: float, **fields) -> p.DoneEvent | p.StoppedEvent:
        """Run one move to its end (with keep-alive traffic) and return its end event."""
        reply = self.req(p.Move, mm=mm, **fields)
        self.assertIsInstance(reply, p.MotionReply, reply)
        self.sim.run()
        ends = [e for e in self.sim.drain_events() if isinstance(e, p.DoneEvent | p.StoppedEvent)]
        self.assertEqual(len(ends), 1, ends)
        return ends[0]


class HandOverTest(SimTestCase):
    def test_228_mm_strip_goes_first_section_both_then_second(self):
        for follows in ("upstream", "downstream"):
            with self.subTest(follows=follows):
                film = FilmTruth(follows=follows)
                self.make(film)
                start = film.leading_edge_mm
                self.assertEqual(film.holders(), "first")
                for _ in range(3):
                    done = self.move(100.0)
                    self.assertIsInstance(done, p.DoneEvent)
                    self.assertEqual(done.moved_mm, 100.0)

                labels = [s.holders for s in film.segments]
                self.assertEqual(labels, ["first", "both", "second"])
                first, both, second = film.segments
                # Positions, not commands, bound the stretches: the lead reaches the second section
                # after 203 - 5 mm, and the tail leaves the first 228 - 203 = 25 mm later.
                self.assertAlmostEqual(first.film_mm, NIPS_APART - 5.0, delta=0.1)
                self.assertAlmostEqual(both.film_mm, 228.0 - NIPS_APART, delta=0.1)
                self.assertGreater(second.film_mm, 0)
                # While both hold it, the film follows the chosen section and the other one slips.
                follow = 0 if follows == "upstream" else 1  # forward: the first section is upstream
                self.assertAlmostEqual(both.film_mm, both.roller_mm[follow], places=6)
                self.assertGreater(abs(both.film_mm - both.roller_mm[1 - follow]), 0.5)
                self.assertEqual(film.holders(), "second")
                self.assertAlmostEqual(
                    film.leading_edge_mm - start, sum(s.film_mm for s in film.segments), places=6
                )

    def test_strip_with_a_leader_crosses_to_the_second_section(self):
        # 2 frames of 6x7 (est. 77 mm pitch), 154 mm, plus the kit's 70 mm leader: 224 mm in all.
        film = FilmTruth(strip_mm=154.0, pitch_mm=77.0, leader_mm=70.0)
        self.make(film)
        self.assertEqual(film.frame_centre_mm(1), 70.0 + 38.5)
        for mm in (100.0, 100.0, 60.0):
            self.assertIsInstance(self.move(mm), p.DoneEvent)
        self.assertEqual([s.holders for s in film.segments], ["first", "both", "second"])
        self.assertAlmostEqual(film.segments[1].film_mm, 224.0 - NIPS_APART, delta=0.1)

    def test_strip_shorter_than_the_gap_stalls_but_done_is_still_reported(self):
        film = FilmTruth(strip_mm=190.0, pitch_mm=38.0)
        self.make(film)
        done = self.move(250.0)
        self.assertIsInstance(done, p.DoneEvent)  # no sensors: the device made its steps
        self.assertEqual(done.moved_mm, 250.0)
        self.assertEqual([s.holders for s in film.segments], ["first", "none"])
        # The tail left the first section after 190 - 5 mm; the lead is still short of the second.
        self.assertAlmostEqual(film.segments[0].film_mm, 185.0, delta=0.1)
        self.assertEqual(film.segments[1].film_mm, 0.0)
        self.assertLess(film.leading_edge_mm, SECTION_X[1])
        stalled_at = self.sim.film_offset_mm()
        self.assertIsInstance(self.move(50.0), p.DoneEvent)
        self.assertEqual(self.sim.film_offset_mm(), stalled_at)
        status = self.req(p.Status)
        assert isinstance(status, p.StatusReply)
        self.assertEqual(status.pos_mm, 300.0)  # the commanded position knows nothing of it


class ReverseAndRawTest(SimTestCase):
    def test_reverse_move_overshoots_then_finishes_forward(self):
        self.make()
        self.req(p.Zero)
        reply = self.req(p.Move, mm=-38.0)
        assert isinstance(reply, p.MotionReply)
        net = steps(-38.0)
        self.assertEqual(reply.moved_mm, net)
        # 38 mm plus a 1 mm overshoot in reverse, then 1 mm forward (SPEC §5.2).
        self.assertEqual(reply.eta_ms, round((trapezoid_s(-net + 1.0) + trapezoid_s(1.0)) * 1000))
        self.sim.advance(1.0)
        self.assertEqual(self.sim.motion_direction, -1)
        self.sim.advance(reply.eta_ms / 1000 - 1.0 - 0.1)
        self.assertEqual(self.sim.motion_direction, +1)  # the forward finish
        self.sim.run()
        (done,) = self.sim.drain_events()
        self.assertEqual(done, p.DoneEvent(ref=reply.id, moved_mm=net, pos_mm=net))
        self.assertEqual(self.sim.loaded, (1, 1))
        self.assertEqual(self.sim.film.loaded(), (1, 1))
        status = self.req(p.Status)
        assert isinstance(status, p.StatusReply)
        self.assertEqual(status.pos_mm, net)

    def test_raw_move_over_10_mm_is_refused(self):
        self.make()
        for mm in (10.5, -10.5, 12.0):
            reply = self.req(p.Move, mm=mm, raw=True)
            assert isinstance(reply, p.ErrorReply)
            self.assertEqual(reply.err, p.ErrorCode.LIMIT)
        self.assertIsInstance(self.move(10.0, raw=True), p.DoneEvent)
        self.assertIsInstance(self.move(10.5), p.DoneEvent)  # the 10 mm cap is for raw moves only

    def test_raw_reverse_shows_the_backlash_and_the_next_reverse_still_finishes_forward(self):
        film = FilmTruth(mm_per_step=(1 / STEPS_PER_MM, 1 / STEPS_PER_MM), backlash_mm=(0.5, 0.8))
        self.make(film)
        self.move(20.0)  # well inside the first section, which alone holds the film
        self.assertEqual(film.holders(), "first")

        before = film.leading_edge_mm
        reply = self.req(p.Move, mm=-5.0, raw=True)
        assert isinstance(reply, p.MotionReply)
        self.assertEqual(reply.eta_ms, round(trapezoid_s(-steps(-5.0)) * 1000))  # no overshoot, no finish
        self.sim.run()
        (done,) = self.sim.drain_events()
        assert isinstance(done, p.DoneEvent)
        self.assertEqual(done.moved_mm, steps(-5.0))
        lost = film.leading_edge_mm - before - done.moved_mm
        self.assertAlmostEqual(lost, 0.5, places=6)  # the first section's whole hidden backlash
        self.assertEqual(self.sim.loaded, (-1, -1))  # left loaded in reverse
        config = self.req(p.ConfigGet, key="backlash_mm")
        assert isinstance(config, p.ConfigReply)
        self.assertEqual(config.value, 0.5)  # a raw move stores nothing

        reply = self.req(p.Move, mm=-5.0)
        assert isinstance(reply, p.MotionReply)
        self.assertEqual(reply.eta_ms, round((trapezoid_s(-steps(-5.0) + 1.0) + trapezoid_s(1.0)) * 1000))
        self.sim.advance(reply.eta_ms / 1000 - 0.1)
        self.assertEqual(self.sim.motion_direction, +1)
        self.sim.run()
        (done,) = self.sim.drain_events()
        assert isinstance(done, p.DoneEvent)
        self.assertEqual(done.moved_mm, steps(-5.0))
        self.assertEqual(self.sim.loaded, (1, 1))
        self.assertEqual(film.loaded()[0], 1)

        # Loaded forward, so a forward move loses nothing: the upstream section moves the film exactly.
        before = film.leading_edge_mm
        self.move(5.0)
        self.assertAlmostEqual(film.leading_edge_mm - before, steps(5.0), places=6)


class CoilsTest(SimTestCase):
    def test_coils_only_while_moving(self):
        self.make()
        self.assertFalse(self.sim.coils_energised)
        self.req(p.Move, mm=20.0)
        self.assertTrue(self.sim.coils_energised)
        self.sim.run()
        self.assertFalse(self.sim.coils_energised)
        status = self.req(p.Status)
        assert isinstance(status, p.StatusReply)
        self.assertEqual((status.state, status.drive), (p.State.IDLE, "off"))

    def test_coils_off_in_estop(self):
        self.make()
        self.req(p.Move, mm=20.0)
        self.sim.advance(1.0)
        self.sim.drain_events()
        reply = self.req(p.Estop)
        self.assertEqual(reply, p.StateReply(id=self._id, state=p.State.ESTOP))
        estop, stopped = self.sim.drain_events()
        assert isinstance(estop, p.EstopEvent) and isinstance(stopped, p.StoppedEvent)
        self.assertEqual(stopped.reason, "estop")
        self.assertEqual(estop.pos_mm, stopped.pos_mm)
        self.assertFalse(self.sim.coils_energised)
        self.assertEqual(self.sim.state, p.State.ESTOP)

    def test_coils_off_in_fault_after_a_keepalive_lapse(self):
        self.make()
        self.req(p.Move, mm=50.0)
        self.sim.advance(1.4, keepalive=False)
        self.assertEqual(self.sim.state, p.State.MOVING)
        self.sim.advance(0.2, keepalive=False)  # 1.5 s without a line: a ramped stop
        self.assertEqual(self.sim.state, p.State.STOPPING)
        self.assertTrue(self.sim.coils_energised)
        self.sim.advance(1.0, keepalive=False)
        stopped, fault = self.sim.drain_events()
        assert isinstance(stopped, p.StoppedEvent) and isinstance(fault, p.FaultEvent)
        self.assertEqual(stopped.reason, "host_timeout")
        self.assertEqual(fault.code, p.ErrorCode.HOST_TIMEOUT)
        self.assertEqual(self.sim.state, p.State.FAULT)
        self.assertFalse(self.sim.coils_energised)
        reply = self.req(p.Move, mm=1.0)
        assert isinstance(reply, p.ErrorReply)
        self.assertEqual(reply.err, p.ErrorCode.FAULT)


class DeviceRulesTest(SimTestCase):
    def test_eta_follows_the_trapezoidal_profile(self):
        self.make()
        for mm, speed in ((38.0, None), (100.0, 12.0), (0.5, None)):
            reply = self.req(p.Move, mm=mm, speed_mm_s=speed)
            assert isinstance(reply, p.MotionReply)
            self.assertEqual(reply.eta_ms, round(trapezoid_s(steps(mm), min(speed or 6.0, 9.0)) * 1000))
            self.sim.run()

    def test_ramped_stop_ends_short_with_stopped(self):
        self.make()
        reply = self.req(p.Move, mm=38.0)
        self.sim.advance(2.0)
        self.assertEqual(self.req(p.Stop), p.StateReply(id=self._id, state=p.State.STOPPING))
        self.sim.run()
        (stopped,) = self.sim.drain_events()
        assert isinstance(stopped, p.StoppedEvent)
        self.assertEqual((stopped.ref, stopped.reason), (reply.id, "stop"))
        # 0.3 s ramp up, 1.7 s at 6 mm/s, then 0.3 s ramp down: 0.9 + 10.2 + 0.9 mm.
        self.assertAlmostEqual(stopped.moved_mm, 12.0, delta=0.01)
        self.assertEqual(self.sim.state, p.State.IDLE)

    def test_time_limit_faults(self):
        self.make()
        self.sim.time_limit_factor, self.sim.time_limit_extra_s = 0.0, 1.0
        self.req(p.Move, mm=38.0)
        self.sim.advance(1.5)
        stopped, fault = self.sim.drain_events()
        assert isinstance(stopped, p.StoppedEvent) and isinstance(fault, p.FaultEvent)
        self.assertEqual((stopped.reason, fault.code), ("timeout", p.ErrorCode.TIMEOUT))
        self.assertEqual(self.sim.state, p.State.FAULT)

    def test_tension_moves_only_the_downstream_section(self):
        film = FilmTruth(strip_mm=300.0, leading_edge_mm=SECTION_X[1] + 10.0)  # held by both
        self.make(film)
        reply = self.req(p.Tension)
        assert isinstance(reply, p.MotionReply)
        self.assertEqual((reply.moved_mm, reply.eta_ms), (0.0, 141))  # the 0.1 mm pretension
        self.sim.run()
        (done,) = self.sim.drain_events()
        self.assertEqual(done, p.DoneEvent(ref=reply.id, moved_mm=0.0, pos_mm=0.0))
        (seg,) = film.segments
        self.assertEqual(seg.roller_mm[0], 0.0)
        self.assertGreater(seg.roller_mm[1], 0.0)
        self.assertEqual(seg.film_mm, 0.0)  # it follows the still upstream section

    def test_unverified_device_refuses_motion(self):
        self.make(pinmap_verified=False)
        hello = self.req(p.Hello, client="test")
        assert isinstance(hello, p.HelloReply)
        self.assertIn("unverified", hello.caps)
        self.req(p.ConfigSet, key="pitch_mm", value=38.0)
        for cls, fields in ((p.Move, {"mm": 1.0}), (p.Advance, {}), (p.Tension, {})):
            reply = self.req(cls, **fields)
            assert isinstance(reply, p.ErrorReply)
            self.assertEqual(reply.err, p.ErrorCode.NOT_CONFIGURED)
        self.assertIsInstance(self.req(p.Zero), p.ZeroReply)

    def test_calib_block_sets_calibrated_the_step_size_and_the_backlash(self):
        self.make()
        block = CalibBlock(mm_per_step=(0.01, 0.0098), trim=1.0, backlash_mm=0.7).encode()
        reply = self.req(p.ConfigSet, key="calib", value=block)
        self.assertEqual(reply, p.ConfigReply(id=self._id, key="calib", value=block))
        self.assertTrue(self.sim.calibrated)
        self.assertEqual(self.req(p.ConfigGet, key="backlash_mm"), p.ConfigReply(id=self._id, key="backlash_mm", value=0.7))
        reply = self.req(p.Move, mm=1.0049)
        assert isinstance(reply, p.MotionReply)
        self.assertEqual(reply.moved_mm, 1.0)  # whole 0.01 mm steps now
        for bad_block, why in (("not a block", "not base64"),
                               ('{"v":1,"mm_per_step":[0.01,0.01],"trim":1.0}', "not base64"),  # version 1
                               ("TFICAKBNlQCgTZUAAMqaOyChBwAAAAAA", "checksum does not match")):
            with self.subTest(bad_block):
                bad = self.req(p.ConfigSet, key="calib", value=bad_block)
                assert isinstance(bad, p.ErrorReply)
                self.assertEqual((bad.err, bad.msg), (p.ErrorCode.BAD_ARG, f"calib block not readable: {why}"))
        self.assertEqual(self.sim.config["calib"], block)

    def test_the_built_in_block_is_the_estimate_and_not_calibrated(self):
        self.make()
        reply = self.req(p.ConfigGet, key="calib")
        self.assertEqual(reply, p.ConfigReply(id=self._id, key="calib", value="TFICAKBNlQCgTZUAAMqaOyChBwC/T2St"))
        self.assertFalse(self.sim.calibrated)


class OverLoopbackTest(unittest.TestCase):
    def test_client_drives_the_simulator(self):
        clock = VirtualClock(autojump=0.03)
        host, sim = SimRobolobster.loopback(clock)
        self.addCleanup(sim.close)
        client = RobolobsterClient(host, clock)
        self.addCleanup(client.close)
        hello = client.connect()
        self.assertEqual((hello.device, hello.calibrated), ("Robolobster", False))
        client.set_config("pitch_mm", 38.0)
        client.zero()
        motion = client.advance(2)  # 15 s of motion: the client's pings keep it alive
        end = motion.wait()
        self.assertIsInstance(end, p.DoneEvent)
        self.assertEqual(end.moved_mm, steps(76.0))
        status = client.status()
        self.assertEqual((status.state, status.pos_mm, status.drive), (p.State.IDLE, steps(76.0), "off"))
        self.assertAlmostEqual(sim.film_offset_mm(), SECTION_X[0] + 5.0 + 76.0 * 1.02, delta=0.1)

    def test_unverified_device_over_the_client(self):
        clock = VirtualClock()
        host, sim = SimRobolobster.loopback(clock, pinmap_verified=False)
        self.addCleanup(sim.close)
        client = RobolobsterClient(host, clock)
        self.addCleanup(client.close)
        client.connect()
        self.assertTrue(client.unverified)
        with self.assertRaises(DeviceCommandError) as cm:
            client.move_mm(1.0)
        self.assertEqual(cm.exception.code, p.ErrorCode.NOT_CONFIGURED)


if __name__ == "__main__":
    unittest.main()
