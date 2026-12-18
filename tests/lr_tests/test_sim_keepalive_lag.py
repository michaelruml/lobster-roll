"""The simulator's keep-alive check against its own scheduling lag (the phase 12 E2E flake).

In-process, the simulator shares the host's process: a stall of the whole process (swap, a call that
holds the GIL) delays its keep-alive check and the host's pings alike. A stall must not read as host
silence; a host that really goes silent must still stop the motion after 1.5 s (SPEC §9).
"""

import unittest

from lobster_roll.device import protocol as p
from lobster_roll.device.clock import VirtualClock
from lobster_roll.sim.robolobster import KEEPALIVE_LAPSE_S, LATE_TOLERANCE_S, READ_GRACE_S, SimRobolobster


def host_timeouts(sim: SimRobolobster) -> list[p.FaultEvent]:
    return [e for e in sim.drain_events() if isinstance(e, p.FaultEvent) and e.code is p.ErrorCode.HOST_TIMEOUT]


class KeepaliveLagTest(unittest.TestCase):
    def setUp(self):
        self.clock = VirtualClock()
        self.sim = SimRobolobster(self.clock)
        self.sim.late_tolerance_s = LATE_TOLERANCE_S  # as on a real clock: the stall below is the process's own
        reply = self.sim.request(p.Move(id=1, mm=40.0))  # about 7 s of motion
        self.assertIsInstance(reply, p.MotionReply)
        self.sim.advance(0.5)  # the host pings while the motion starts
        self.sim.drain_events()

    def test_a_stalled_process_with_a_ping_queued_is_not_host_silence(self):
        self.clock.advance(2.0)  # the whole process stalls; the host's ping sits unread on the link
        self.sim._tick()  # the motion thread wakes first, late
        self.assertEqual(host_timeouts(self.sim), [])
        self.sim.handle_line(p.encode(p.Ping(id=2)))  # then the reader drains the queued ping
        self.sim.advance(1.0)  # and the host keeps pinging
        self.assertEqual(host_timeouts(self.sim), [])
        self.assertIsNotNone(self.sim._motion)

    def test_a_silent_host_still_times_out_after_the_lapse(self):
        start = self.clock.now()
        self.sim.advance(2.0, keepalive=False)  # no stall: the check runs on time, the host says nothing
        self.assertEqual(len(host_timeouts(self.sim)), 1)
        self.assertLessEqual(self.clock.now() - start, KEEPALIVE_LAPSE_S + 0.5)

    def test_a_stall_then_real_silence_times_out_after_the_read_grace(self):
        self.clock.advance(2.0)
        self.sim._tick()
        self.assertEqual(host_timeouts(self.sim), [])
        self.clock.advance(READ_GRACE_S + 0.01)  # nothing was queued: the host really is silent
        self.sim._tick()  # the motion ramps down; the fault follows once it has stopped
        self.sim.advance(1.0, keepalive=False)
        self.assertEqual(len(host_timeouts(self.sim)), 1)


if __name__ == "__main__":
    unittest.main()
