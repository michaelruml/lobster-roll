"""The byte link to the Robolobster: one line in, one line out (protocol/SPEC.md §1).

`SerialTransport` wraps pyserial's `serial_for_url`, so one class reaches the real device
(`/dev/cu.usbmodem…`), the simulator server and QEMU (`socket://`) and Wokwi (`rfc2217://`).
`LoopbackTransport.pair()` gives two connected in-memory ends for an in-process device: the client
holds one, the simulator the other.

Both split the incoming bytes into lines the same way (`LineSplitter`): the `\\n` and a `\\r` just
before it are removed, an empty line comes back as `b""` (it still counts as traffic for the
keep-alive, SPEC §9), and a line over `MAX_LINE` bytes is discarded up to the next `\\n` and comes
back cut to `MAX_LINE` bytes, so `protocol.decode` and `decode_request` answer it with
`LINE_TOO_LONG`.

`discover_devices()` lists the USB serial ports whose product string is `Robolobster` (SPEC §11).
The host must still confirm each one with `hello` before trusting it.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from lobster_roll import DEVICE_NAME
from lobster_roll.device.protocol import MAX_LINE

log = logging.getLogger("lobster_roll.device")

BAUDRATE = 115200  # ignored by USB CDC-ACM and by socket://, but pyserial needs one
POLL_S = 0.05  # how long one read of the serial port waits; read_line loops until its timeout

# The USB VID/PID are not decided yet (SPEC §11); until then only the product string is matched.
ROBOLOBSTER_VID: int | None = None
ROBOLOBSTER_PID: int | None = None


class TransportError(OSError):
    """The link is closed, or broke: the port went away, the peer hung up."""


@runtime_checkable
class Transport(Protocol):
    """One line-oriented link to a device. `write_line` and `read_line` may run on different threads."""

    @property
    def is_open(self) -> bool: ...

    def open(self) -> None: ...

    def close(self) -> None: ...

    def write_line(self, line: bytes) -> None:
        """Send one line; a missing `\\n` is added. Raises TransportError when the link is down."""
        ...

    def read_line(self, timeout: float | None) -> bytes | None:
        """The next line without its `\\n`, or None when `timeout` seconds pass first (None waits).

        Raises TransportError when the link is closed or broke and no complete line is left.
        """
        ...


class LineSplitter:
    """Splits a byte stream into lines (SPEC §1). Not thread-safe: one reader feeds and takes."""

    def __init__(self, max_line: int = MAX_LINE):
        self.max_line = max_line
        self._buf = bytearray()
        self._overlong = False  # discarding a line that went over max_line, up to its "\n"
        self._lines: list[bytes] = []

    def feed(self, data: bytes) -> None:
        *lines, tail = data.split(b"\n")
        for chunk in lines:
            self._take(chunk, complete=True)
        self._take(tail, complete=False)

    def _take(self, chunk: bytes, complete: bool) -> None:
        if not self._overlong:
            self._buf += chunk
            # max_line counts the "\n": a line is too long once it holds max_line bytes without one
            if len(self._buf) >= self.max_line:
                self._overlong = True
                del self._buf[self.max_line :]
        if complete:
            line = bytes(self._buf)
            self._buf.clear()
            if self._overlong:
                self._overlong = False
                log.debug("line over %d bytes discarded", self.max_line)
            elif line.endswith(b"\r"):
                line = line[:-1]
            self._lines.append(line)

    def next_line(self) -> bytes | None:
        return self._lines.pop(0) if self._lines else None

    def reset(self) -> None:
        self._buf.clear()
        self._overlong = False
        self._lines.clear()


def _terminated(line: bytes) -> bytes:
    return line if line.endswith(b"\n") else line + b"\n"


def _deadline(timeout: float | None) -> float | None:
    return None if timeout is None else time.monotonic() + max(0.0, timeout)


def _remaining(deadline: float | None) -> float | None:
    return None if deadline is None else deadline - time.monotonic()


class SerialTransport:
    """A pyserial port opened with `serial_for_url`: a device path, `socket://` or `rfc2217://`.

    `serial_for_url` is replaceable for tests (`factory`); it is called with `do_not_open=True`.
    `max_line` is the longest line read (SPEC §1's 512 bytes; the simulator's control port has longer).
    """

    def __init__(
        self, url: str, baudrate: int = BAUDRATE, factory: Callable[..., Any] | None = None, max_line: int = MAX_LINE
    ):
        self.url = url
        self.baudrate = baudrate
        self._factory = factory
        self._port: Any = None
        self._splitter = LineSplitter(max_line)
        self._write_lock = threading.Lock()

    def __repr__(self) -> str:
        return f"SerialTransport({self.url!r})"

    @property
    def is_open(self) -> bool:
        return self._port is not None and bool(self._port.is_open)

    def open(self) -> None:
        if self.is_open:
            return
        factory = self._factory
        if factory is None:
            import serial

            factory = serial.serial_for_url
        try:
            port = factory(self.url, baudrate=self.baudrate, timeout=POLL_S, write_timeout=2.0, do_not_open=True)
            port.open()
        except Exception as e:  # serial.SerialException, OSError, ValueError for a bad URL
            raise TransportError(f"cannot open {self.url}: {e}") from e
        # A partial line left in the port from before is dropped at the first "\n" (SPEC §1).
        self._splitter.reset()
        self._port = port
        log.info("opened %s", self.url)

    def close(self) -> None:
        port, self._port = self._port, None
        if port is not None:
            # pyserial 3.5's socket:// close() skips socket.close() when shutdown() fails because
            # the peer has gone already, and leaks the socket: close it here as well.
            sock = getattr(port, "_socket", None)
            try:
                port.close()  # drops DTR on a real port: the device stops (SPEC §9)
            except Exception as e:
                log.debug("closing %s: %s", self.url, e)
            if sock is not None:
                sock.close()
            log.info("closed %s", self.url)

    def write_line(self, line: bytes) -> None:
        port = self._port
        if port is None or not port.is_open:
            raise TransportError(f"{self.url} is not open")
        try:
            with self._write_lock:
                port.write(_terminated(line))
                port.flush()
        except Exception as e:
            raise TransportError(f"writing to {self.url}: {e}") from e

    def read_line(self, timeout: float | None) -> bytes | None:
        deadline = _deadline(timeout)
        while True:
            line = self._splitter.next_line()
            if line is not None:
                return line
            port = self._port
            if port is None or not port.is_open:
                raise TransportError(f"{self.url} is not open")
            remaining = _remaining(deadline)
            if remaining is not None and remaining <= 0:
                return None
            try:
                data = port.read(max(1, port.in_waiting))  # waits up to POLL_S for the first byte
            except Exception as e:
                raise TransportError(f"reading from {self.url}: {e}") from e
            if data:
                self._splitter.feed(bytes(data))


class LoopbackTransport:
    """One end of an in-memory link; `pair()` makes two connected ends.

    Bytes written on one end arrive on the other in order. Closing one end hangs up: the peer reads
    what was already sent, then gets TransportError, as when a serial port goes away.
    """

    def __init__(self, name: str = "loop"):
        self.name = name
        self._inbox: queue.Queue[bytes | None] = queue.Queue()
        self._peer: LoopbackTransport | None = None
        self._open = False
        self._hung_up = False
        self._splitter = LineSplitter()

    @classmethod
    def pair(cls, a: str = "host", b: str = "device") -> tuple[LoopbackTransport, LoopbackTransport]:
        """Two connected ends, both open: typically the client's and the device's."""
        first, second = cls(a), cls(b)
        first._peer, second._peer = second, first
        first._open = second._open = True
        return first, second

    def __repr__(self) -> str:
        return f"LoopbackTransport({self.name!r})"

    @property
    def is_open(self) -> bool:
        return self._open and not self._hung_up

    def open(self) -> None:
        if self._peer is None:
            raise TransportError(f"{self.name}: not paired")
        if self._hung_up:
            raise TransportError(f"{self.name}: the other end has closed")
        self._open = True

    def close(self) -> None:
        if not self._open:
            return
        self._open = False
        if self._peer is not None:
            self._peer._inbox.put(None)  # the hang-up

    def write_line(self, line: bytes) -> None:
        self.write_raw(_terminated(line))

    def write_raw(self, data: bytes) -> None:
        """Send bytes as they are, without framing: for garbage and overlong lines in tests."""
        if not self.is_open or self._peer is None:
            raise TransportError(f"{self.name} is not open")
        self._peer._inbox.put(bytes(data))

    def pending(self) -> bool:
        """Whether bytes sent to this end wait unread (a `VirtualClock` busy check)."""
        return not self._inbox.empty()

    def link_pending(self) -> bool:
        """Whether bytes wait unread at either end of the link."""
        return self.pending() or (self._peer is not None and self._peer.pending())

    def read_line(self, timeout: float | None) -> bytes | None:
        deadline = _deadline(timeout)
        while True:
            line = self._splitter.next_line()
            if line is not None:
                return line
            if not self._open:
                raise TransportError(f"{self.name} is not open")
            if self._hung_up:
                raise TransportError(f"{self.name}: the other end has closed")
            remaining = _remaining(deadline)
            if remaining is not None and remaining <= 0:
                return None
            try:
                data = self._inbox.get(timeout=remaining)
            except queue.Empty:
                return None
            if data is None:
                self._hung_up = True
            else:
                self._splitter.feed(data)


@dataclass(frozen=True)
class DiscoveredDevice:
    """A port that says it is a Robolobster. Not trusted until `hello` confirms it (SPEC §11)."""

    url: str  # the device path, e.g. /dev/cu.usbmodemF412FA6B1C301
    serial_number: str | None
    description: str
    vid: int | None
    pid: int | None


def discover_devices(
    vid: int | None = ROBOLOBSTER_VID,
    pid: int | None = ROBOLOBSTER_PID,
    ports: Callable[[], Any] | None = None,
) -> list[DiscoveredDevice]:
    """Every serial port whose USB product string is `Robolobster`, sorted by path.

    `vid` and `pid` narrow the match when set. `ports` replaces `serial.tools.list_ports.comports`
    for tests.
    """
    if ports is None:
        from serial.tools import list_ports

        ports = list_ports.comports
    found = []
    for info in ports():
        if getattr(info, "product", None) != DEVICE_NAME:
            continue
        if vid is not None and info.vid != vid:
            continue
        if pid is not None and info.pid != pid:
            continue
        found.append(
            DiscoveredDevice(
                url=info.device,
                serial_number=info.serial_number,
                description=info.description,
                vid=info.vid,
                pid=info.pid,
            )
        )
    found.sort(key=lambda d: d.url)
    log.debug("discovered %d %s port(s)", len(found), DEVICE_NAME)
    return found
