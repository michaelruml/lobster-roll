"""`SimTransport`: a `Transport` to an in-process `SimRobolobster` that can be closed and opened again.

`SimRobolobster.loopback()` gives one loopback pair, good for one connection. The app needs what a
USB cable gives: `RobolobsterClient` closes the link after a timeout or a lost link and `connect()`
opens it again, and the device must still be the same one, with its position, settings and film. So
every `open()` makes a new loopback pair and serves the device's end on the same simulator; `close()`
hangs up, which the simulator takes as a DTR drop (a running motion stops at once with `stopped
"disconnect"`, SPEC §9). Only the first connection gets `boot "por"`.

The simulator outlives its connections; `sim.close()` stops its threads.
"""

from __future__ import annotations

from lobster_roll.device.clock import Clock
from lobster_roll.device.transport import LoopbackTransport, TransportError
from lobster_roll.sim.robolobster import SimRobolobster

__all__ = ["SimTransport"]


class SimTransport:
    """The host's end of a link to `sim` (a new `SimRobolobster` on `clock` when None).

    `dtr` False serves each connection like the TCP server does: a hang-up leaves a running motion to
    the keep-alive watchdog.
    """

    def __init__(self, sim: SimRobolobster | None = None, *, clock: Clock | None = None, dtr: bool = True):
        if sim is not None and clock is not None:
            raise ValueError("give the simulator or a clock for a new one, not both")
        self.sim = sim if sim is not None else SimRobolobster(clock)
        self.dtr = dtr
        self._host: LoopbackTransport | None = None

    def __repr__(self) -> str:
        return f"SimTransport(open={self.is_open})"

    @property
    def is_open(self) -> bool:
        return self._host is not None and self._host.is_open

    def open(self) -> None:
        if self.is_open:
            return
        self.close()  # a link the simulator hung up (the `disconnect` fault) is replaced, not reused
        host, dev = LoopbackTransport.pair("host", "sim")
        self.sim.serve(dev, dtr=self.dtr)
        self._host = host

    def close(self) -> None:
        host, self._host = self._host, None
        if host is not None:
            host.close()

    def _link(self) -> LoopbackTransport:
        host = self._host
        if host is None:
            raise TransportError("the simulator link is not open")
        return host

    def write_line(self, line: bytes) -> None:
        self._link().write_line(line)

    def write_raw(self, data: bytes) -> None:
        """Send bytes as they are, without framing: for garbage and overlong lines in tests."""
        self._link().write_raw(data)

    def read_line(self, timeout: float | None) -> bytes | None:
        return self._link().read_line(timeout)
