"""`SimServer`: `SimRobolobster` served over TCP, so a client reaches it as `socket://host:port`.

It behaves like the firmware in QEMU behind `-serial tcp::5555,server,nowait` (Autolobster §2.2): one
simulated device for the life of the server, one connection at a time (the next one waits in the
listen queue until the current one closes), and no reboot when a client connects or leaves. A TCP
link has no DTR, so a client that goes away mid-motion only drops the link: the keep-alive watchdog
stops the motion (SPEC §9). The first connection gets `boot "por"`.

Faults given to the server (`faults`, or `--fault` on the command line) are injected once the first
client is connected, right after `boot`, so the ones that need a link (`garbage`, `long_line`) reach
it. A `disconnect` fault closes the current connection; the server then accepts the next one, as a
cable plugged in again.

With `control=True` it also serves the simulator's control port (`lobster_roll/sim/control.py`) on
`control_port`, by default the protocol port + 1: JSON lines that read the hidden film truth, load
film, inject faults and restart the device, for any number of connections at once.
"""

from __future__ import annotations

import codecs
import logging
import select
import socket
import threading
import time
from collections.abc import Iterable

from lobster_roll.device.clock import VirtualClock
from lobster_roll.device.protocol import MAX_LINE
from lobster_roll.device.transport import LineSplitter, TransportError
from lobster_roll.sim.robolobster import FAULTS, SimRobolobster

__all__ = ["SimServer", "SocketTransport", "parse_fault"]

log = logging.getLogger("lobster_roll.sim")

ACCEPT_POLL_S = 0.2  # how often the accept loop looks whether the server is closing
POLL_S = 0.1  # the longest one select() in read_line waits
WRITE_TIMEOUT_S = 2.0  # a client that stops reading cannot hold up the simulator for longer
PAIR_TRIES = 20  # port=0 with a control port: free ports tried for a pair port, port + 1


class SocketTransport:
    """The device's end of one accepted TCP connection, as a `Transport`. `max_line` as `LineSplitter`'s."""

    def __init__(self, sock: socket.socket, name: str = "tcp", max_line: int = MAX_LINE):
        self.name = name
        self._sock: socket.socket | None = sock
        sock.settimeout(WRITE_TIMEOUT_S)  # reads wait in select(), so this bounds only sendall()
        self._splitter = LineSplitter(max_line)
        self._write_lock = threading.Lock()
        self.ended = threading.Event()  # set once the connection is closed or the peer has gone

    def __repr__(self) -> str:
        return f"SocketTransport({self.name!r})"

    @property
    def is_open(self) -> bool:
        return self._sock is not None and not self.ended.is_set()

    def open(self) -> None:
        if not self.is_open:
            raise TransportError(f"{self.name}: an accepted connection cannot be opened again")

    def close(self) -> None:
        sock, self._sock = self._sock, None
        self.ended.set()
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass  # the peer has gone already
            sock.close()

    def write_line(self, line: bytes) -> None:
        self.write_raw(line if line.endswith(b"\n") else line + b"\n")

    def write_raw(self, data: bytes) -> None:
        """Send bytes as they are, without framing (the `garbage` and `long_line` faults)."""
        sock = self._sock
        if sock is None or self.ended.is_set():
            raise TransportError(f"{self.name} is not open")
        try:
            with self._write_lock:
                sock.sendall(data)
        except OSError as e:
            self.ended.set()
            raise TransportError(f"writing to {self.name}: {e}") from e

    def read_line(self, timeout: float | None) -> bytes | None:
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
        while True:
            line = self._splitter.next_line()
            if line is not None:
                return line
            sock = self._sock
            if sock is None or self.ended.is_set():
                raise TransportError(f"{self.name} is not open")
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                return None
            try:
                # A close() from another thread does not wake select(): look again every POLL_S.
                wait = POLL_S if remaining is None else min(POLL_S, remaining)
                readable, _, _ = select.select([sock], [], [], wait)
                if not readable:
                    continue
                data = sock.recv(4096)
            except (OSError, ValueError) as e:  # ValueError: closed by another thread meanwhile
                self.ended.set()
                raise TransportError(f"reading from {self.name}: {e}") from e
            if not data:
                self.ended.set()
                raise TransportError(f"{self.name}: the client has closed")
            self._splitter.feed(data)


class SimServer:
    """Serves one `SimRobolobster` on a TCP port. `port=0` picks a free one (see `address`).

    `control` adds the control port at `control_port` (None: `port` + 1; with `port=0` a free pair of
    ports is picked, so the control port is still the next one up, as the app expects).
    """

    def __init__(
        self,
        sim: SimRobolobster | None = None,
        host: str = "127.0.0.1",
        port: int = 5555,
        faults: Iterable[tuple[str, dict[str, object]]] = (),
        *,
        control: bool = False,
        control_port: int | None = None,
    ):
        self.sim = sim if sim is not None else SimRobolobster()
        self.faults = list(faults)
        _check_faults(self.faults)
        self._listener, self._control = _listen(host, port, control, control_port)
        self._listener.settimeout(ACCEPT_POLL_S)
        self.address: tuple[str, int] = self._listener.getsockname()[:2]
        self.control_address: tuple[str, int] | None = None
        if self._control is not None:
            self._control.settimeout(ACCEPT_POLL_S)
            self.control_address = self._control.getsockname()[:2]
        self.connections = 0  # accepted so far
        self._current: SocketTransport | None = None
        self._closing = threading.Event()
        self._thread: threading.Thread | None = None
        self._control_thread: threading.Thread | None = None
        self._control_links: list[SocketTransport] = []

    def __repr__(self) -> str:
        return f"SimServer({self.url!r}, connections={self.connections})"

    @property
    def url(self) -> str:
        host, port = self.address
        return f"socket://{host}:{port}"

    @property
    def control_url(self) -> str | None:
        """Where the control port listens (`socket://host:port`), or None without one."""
        if self.control_address is None:
            return None
        host, port = self.control_address
        return f"socket://{host}:{port}"

    def start(self) -> SimServer:
        """Accept connections on a background thread."""
        self._thread = threading.Thread(target=self.serve_forever, name="sim-server", daemon=True)
        self._thread.start()
        return self

    def serve_forever(self) -> None:
        """Accept and serve one connection after another until `close()` (and the control port, if any,
        on a background thread)."""
        self._start_control()
        log.info("serving the simulator on %s", self.url)
        while not self._closing.is_set():
            try:
                conn, peer = self._listener.accept()
            except TimeoutError:
                continue
            except OSError:  # the listener was closed
                break
            transport = SocketTransport(conn, f"{peer[0]}:{peer[1]}")
            self._current = transport
            self.connections += 1
            log.info("client %s connected", transport.name)
            self.sim.serve(transport, dtr=False)
            if self.connections == 1:
                for kind, params in self.faults:
                    self.sim.inject(kind, **params)
            while not transport.ended.wait(ACCEPT_POLL_S) and not self._closing.is_set():
                pass
            transport.close()
            log.info("client %s gone", transport.name)

    def _start_control(self) -> None:
        if self._control is not None and self._control_thread is None:
            self._control_thread = threading.Thread(target=self._serve_control, name="sim-control", daemon=True)
            self._control_thread.start()

    def _serve_control(self) -> None:
        from lobster_roll.sim import control  # it imports parse_fault from here

        assert self._control is not None
        log.info("control port on %s", self.control_url)
        while not self._closing.is_set():
            try:
                conn, peer = self._control.accept()
            except TimeoutError:
                continue
            except OSError:  # the listener was closed
                break
            link = SocketTransport(conn, f"control {peer[0]}:{peer[1]}", max_line=control.CONTROL_MAX_LINE)
            self._control_links = [t for t in self._control_links if t.is_open] + [link]
            threading.Thread(
                target=control.serve_session, args=(self.sim, link, self._closing), name="sim-control-session",
                daemon=True,
            ).start()

    def close(self) -> None:
        """Stop accepting, drop the current connection and stop the simulator."""
        self._closing.set()
        self._listener.close()
        if self._control is not None:
            self._control.close()
        for link in self._control_links:
            link.close()
        if self._current is not None:
            self._current.close()
        for thread in (self._thread, self._control_thread):
            if thread is not None and thread is not threading.current_thread():
                thread.join(2.0)
        self.sim.close()

    def __enter__(self) -> SimServer:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def _listen(host: str, port: int, control: bool, control_port: int | None) -> tuple[socket.socket, socket.socket | None]:
    """The protocol listener and the control listener (None without `control`)."""
    if not control:
        return socket.create_server((host, port)), None
    if control_port is not None:
        listener = socket.create_server((host, port))
        try:
            return listener, socket.create_server((host, control_port))
        except OSError:
            listener.close()
            raise
    for _ in range(PAIR_TRIES):
        listener = socket.create_server((host, port))
        try:
            return listener, socket.create_server((host, listener.getsockname()[1] + 1))
        except OSError:
            listener.close()
            if port != 0:
                raise
    raise OSError(f"no free pair of ports on {host} after {PAIR_TRIES} tries")


def _check_faults(faults: list[tuple[str, dict[str, object]]]) -> None:
    """Raise ValueError or TypeError now for a fault the simulator would refuse at the first connection."""
    _, probe = SimRobolobster.loopback(VirtualClock())
    quiet = logging.Filter("nothing")  # the probe's own log lines would read as real faults
    log.addFilter(quiet)
    try:
        for kind, params in faults:
            if kind == "disconnect" and params.get("at_mm") is None:
                continue  # fine, and closing the probe's link proves nothing
            probe.inject(kind, **dict(params))
    finally:
        log.removeFilter(quiet)
        probe.close()


def parse_fault(spec: str) -> tuple[str, dict[str, object]]:
    """`--fault` syntax: `KIND` or `KIND:key=value,key=value`, e.g. `jam:at_mm=30`, `slip:rate=0.05`.

    Values are read as int, float, `none` (None) or text; `data=` (garbage) is bytes with Python
    escapes, e.g. `garbage:data=\\xff\\xfe\\n`.
    """
    kind, _, rest = spec.partition(":")
    kind = kind.strip()
    if kind not in FAULTS:
        raise ValueError(f"unknown fault {kind!r}; known: {', '.join(FAULTS)}")
    params: dict[str, object] = {}
    for item in filter(None, (s.strip() for s in rest.split(","))):
        key, eq, text = item.partition("=")
        if not eq or not key.strip():
            raise ValueError(f"fault parameter {item!r} is not key=value")
        params[key.strip()] = _value(key.strip(), text.strip())
    return kind, params


def _value(key: str, text: str) -> object:
    if key == "data":
        return codecs.escape_decode(text.encode())[0]
    if text.lower() == "none":
        return None
    for kind in (int, float):
        try:
            return kind(text)
        except ValueError:
            pass
    return text
