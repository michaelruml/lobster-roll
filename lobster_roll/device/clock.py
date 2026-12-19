"""Time for the Robolobster client and the simulator: `RealClock`, or `VirtualClock` for tests.

Everything that waits for the device (request and motion timeouts, the keep-alive, the simulator's
motion profile) reads the time and waits through one `Clock`, so a test can swap in a
`VirtualClock` and run a 40 s film move without waiting 40 s.

A `Clock` has three operations: `now()` (monotonic seconds), `wait(event, timeout)` (block until a
`threading.Event` is set or `timeout` clock seconds pass) and `sleep(seconds)`.

`VirtualClock` time moves only when something moves it:

- `advance(seconds)` and `advance_to(t)`, called by the test; or
- **autojump** (`VirtualClock(autojump=0.03)`): when a thread has been blocked in `wait` for that
  many real seconds and the virtual time has not changed, the clock jumps to the earliest deadline
  any thread is waiting for. It never jumps while the system is still reacting to the last jump: a
  thread whose deadline was reached and that has not come back to `wait` yet (for up to
  `RELEASE_GRACE_S` real seconds, or until it ends), or a check added with `add_busy_check` that
  says work is in flight (an unread line on an in-memory link, `LoopbackTransport.pending`). On a
  loaded machine a woken thread can take longer than `autojump` to run; jumping on would skip past
  what it was about to do (a keep-alive ping, then a 1.5 s host timeout that never really happened). A test can then simply wait for a timeout to fire. Jumps land exactly
  on a deadline and go to the earliest one first, so waiters wake in deadline order. The threshold
  is real time, so keep it well above how long the threads under test take to react (tens of ms).

The events passed to `wait` are ordinary `threading.Event`s, set by any thread; a virtual wait
notices one within `poll_s` real seconds.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Protocol, runtime_checkable


@runtime_checkable
class Clock(Protocol):
    def now(self) -> float:
        """Monotonic time in seconds."""
        ...

    def wait(self, event: threading.Event, timeout: float | None) -> bool:
        """Block until `event` is set (True) or `timeout` seconds pass first (False). None waits."""
        ...

    def sleep(self, seconds: float) -> None: ...


RELEASE_GRACE_S = 1.0  # real seconds a thread woken by a deadline may take to come back to wait


class RealClock:
    """The wall clock: `time.monotonic` and real waiting."""

    def now(self) -> float:
        return time.monotonic()

    def wait(self, event: threading.Event, timeout: float | None) -> bool:
        return event.wait(None if timeout is None else max(0.0, timeout))

    def sleep(self, seconds: float) -> None:
        time.sleep(max(0.0, seconds))


class VirtualClock:
    """A clock that moves only on `advance` (or by autojump, see the module doc). Thread-safe."""

    def __init__(self, start: float = 0.0, autojump: float | None = None, poll_s: float = 0.0005):
        self.autojump = autojump
        self.poll_s = poll_s
        self._now = float(start)
        self._lock = threading.Lock()
        self._deadlines: list[float] = []  # one entry per thread blocked in wait() with a timeout
        self._released: dict[int, tuple[threading.Thread, float]] = {}  # woken by a deadline, not back yet
        self._busy_checks: list[Callable[[], bool]] = []

    def __repr__(self) -> str:
        return f"VirtualClock(now={self.now():g})"

    def now(self) -> float:
        with self._lock:
            return self._now

    def advance(self, seconds: float) -> None:
        if seconds < 0:
            raise ValueError("a clock cannot go back")
        with self._lock:
            self._now += seconds

    def advance_to(self, t: float) -> None:
        with self._lock:
            if t < self._now:
                raise ValueError("a clock cannot go back")
            self._now = t

    def waiting(self) -> list[float]:
        """The deadlines threads are blocked on now, earliest first (for tests)."""
        with self._lock:
            return sorted(self._deadlines)

    def sleep(self, seconds: float) -> None:
        self.wait(threading.Event(), max(0.0, seconds))

    def add_busy_check(self, check: Callable[[], bool]) -> None:
        """Autojump waits while `check()` is true (work in flight that no `wait` shows)."""
        with self._lock:
            self._busy_checks.append(check)

    def wait(self, event: threading.Event, timeout: float | None) -> bool:
        with self._lock:
            self._released.pop(threading.get_ident(), None)  # back: it has reacted to its last wake-up
        if event.is_set():
            return True
        with self._lock:
            deadline = None if timeout is None else self._now + max(0.0, timeout)
            if deadline is not None and self._now >= deadline:
                return False
            if deadline is not None:
                self._deadlines.append(deadline)
            seen = self._now
        idle_since = time.monotonic()
        try:
            while True:
                if event.wait(self.poll_s):
                    return True
                with self._lock:
                    now = self._now
                if deadline is not None and now >= deadline:
                    if not event.is_set():
                        with self._lock:
                            self._released[threading.get_ident()] = (threading.current_thread(), time.monotonic())
                    return event.is_set()
                if now != seen:
                    seen, idle_since = now, time.monotonic()
                elif self.autojump is not None and time.monotonic() - idle_since >= self.autojump:
                    self._jump()
                    idle_since = time.monotonic()
        finally:
            if deadline is not None:
                with self._lock:
                    self._deadlines.remove(deadline)

    def _settling(self) -> bool:
        """Whether a woken thread has not reacted yet or a busy check says work is in flight (lock held)."""
        mono = time.monotonic()
        me = threading.get_ident()
        for ident, (thread, since) in list(self._released.items()):
            if ident == me or not thread.is_alive() or mono - since > RELEASE_GRACE_S:
                del self._released[ident]
        if self._released:
            return True
        return any(check() for check in self._busy_checks)

    def _jump(self) -> None:
        with self._lock:
            if self._settling():
                return
            ahead = [d for d in self._deadlines if d > self._now]
            if ahead:
                self._now = min(ahead)
