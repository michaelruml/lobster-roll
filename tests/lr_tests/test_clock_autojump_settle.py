"""VirtualClock autojump never skips past a reaction still in progress (phase 12 unit-gate flake).

On a loaded machine a thread woken at its deadline can take longer than `autojump` to run. Jumping on
meanwhile skipped the client's keep-alive ping straight to the simulator's 1.5 s host timeout, so a
roll job ended in FAULT instead of DONE (test_roll_job / test_roll_scan timeouts).
"""

import threading
import time
import unittest

from lobster_roll.device.clock import VirtualClock
from lobster_roll.device.transport import LoopbackTransport


class AutojumpSettleTest(unittest.TestCase):
    def test_a_slow_woken_thread_reacts_before_the_next_jump(self):
        clock = VirtualClock(autojump=0.02)
        seen: dict[str, float] = {}

        def pinger():  # wakes at 1.0, is slow to run (0.2 real s), then waits again
            clock.wait(threading.Event(), 1.0)
            time.sleep(0.2)
            seen["acted_at"] = clock.now()
            clock.wait(threading.Event(), 0.3)

        def watchdog():  # the deadline a jump must not reach before the pinger has acted
            clock.wait(threading.Event(), 1.5)
            seen["watchdog_at"] = clock.now()

        threads = [threading.Thread(target=f, daemon=True) for f in (pinger, watchdog)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        self.assertEqual(seen["acted_at"], 1.0)  # without the settle rule the clock had already jumped to 1.5
        self.assertEqual(seen["watchdog_at"], 1.5)

    def test_no_jump_past_an_unread_line(self):
        clock = VirtualClock(autojump=0.02)
        host, dev = LoopbackTransport.pair()
        clock.add_busy_check(dev.link_pending)
        host.write_line(b'{"id":1,"cmd":"ping"}')
        woke = threading.Event()

        def waiter():
            clock.wait(threading.Event(), 1.5)
            woke.set()

        t = threading.Thread(target=waiter, daemon=True)
        t.start()
        time.sleep(0.2)  # ten times autojump: the line is still unread, so no jump
        self.assertFalse(woke.is_set())
        self.assertEqual(clock.now(), 0.0)
        self.assertIsNotNone(dev.read_line(1.0))  # the reader takes it; now the clock may move on
        t.join(5)
        self.assertTrue(woke.is_set())

    def test_a_woken_thread_that_never_comes_back_holds_jumps_only_briefly(self):
        clock = VirtualClock(autojump=0.02)

        def one_shot():
            clock.wait(threading.Event(), 1.0)
            time.sleep(3)  # alive, busy elsewhere, never waits on the clock again

        threading.Thread(target=one_shot, daemon=True).start()
        start = time.monotonic()
        self.assertFalse(clock.wait(threading.Event(), 2.0))
        self.assertLess(time.monotonic() - start, 2.5)  # RELEASE_GRACE_S (1 s) plus slack


if __name__ == "__main__":
    unittest.main()
