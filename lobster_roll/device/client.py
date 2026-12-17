"""`RobolobsterClient`: the host side of the Robolobster protocol (protocol/SPEC.md), over any `Transport`.

It is the only code in the app that knows the protocol. Callers see film-level methods (`move_mm`,
`advance`, `stop`, `status`, ...), `Motion` handles and events; the same client works over the
in-process simulator, the simulator server (`socket://`) and a real serial port.

Threads:

- **Reader.** Reads lines, decodes them and routes each reply to its request by `id`; `done` and
  `stopped` go to the `Motion` they end (by `ref`). Every event (except one of a kind this version
  does not know) is then passed to `on_event`. Malformed lines are logged and skipped (SPEC §1, §2.4).
- **Keep-alive.** While a motion is running it sends `ping` whenever 300 ms have passed since the
  last line written, so one late ping still lands inside the spec's 500 ms (SPEC §9). It also
  watches the deadlines: a reply within 2 s of its request, and `done` or `stopped` within the
  motion reply's `eta_ms` + 2 s. On a timeout it sends `stop`, then `status`, then marks the
  device disconnected (the host-side rule of SPEC §9): the request that timed out may still be
  answered late, so the link is closed and the app reconnects with a fresh `hello`.

`on_event` and `on_disconnect` run on those threads. They must return quickly and must not call the
client's blocking methods (that would wait for a reply only the reader thread can deliver); doing
so raises `RuntimeError`.

All waiting goes through the injected `Clock` (`RealClock` by default), so tests drive time with a
`VirtualClock`. Logging goes to `logging.getLogger("lobster_roll.device")`.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from typing import TypeVar

from lobster_roll import APP_NAME, DEVICE_NAME, __version__
from lobster_roll.device import protocol as p
from lobster_roll.device.clock import Clock, RealClock, VirtualClock
from lobster_roll.device.transport import Transport, TransportError

__all__ = [
    "Clock",
    "DeviceCommandError",
    "DeviceDisconnectedError",
    "DeviceError",
    "DeviceNotReadyError",
    "DeviceProtocolError",
    "DeviceRebootedError",
    "DeviceTimeoutError",
    "DeviceVersionError",
    "Motion",
    "RealClock",
    "RobolobsterClient",
    "VirtualClock",
]

log = logging.getLogger("lobster_roll.device")

CLIENT_NAME = f"{APP_NAME} {__version__}"
REQUEST_TIMEOUT_S = 2.0  # a reply within 2 s of its request (SPEC §9, host side)
DONE_MARGIN_S = 2.0  # done or stopped within eta_ms + 2 s
KEEPALIVE_S = 0.3  # ping this long after the last line written while a motion runs (spec: 500 ms)
READ_POLL_S = 0.1  # real seconds one read waits, so the reader notices close()
JOIN_S = 1.0  # real seconds close() waits for each thread

_EVENTS = (p.BootEvent, p.DoneEvent, p.StoppedEvent, p.EstopEvent, p.FaultEvent, p.LogEvent, p.UnknownEvent)
_LOG_LEVELS = {"debug": logging.DEBUG, "info": logging.INFO, "warn": logging.WARNING, "error": logging.ERROR}
# The state a stopped event leaves the device in, by reason (SPEC §10.1); a fault event follows the timeouts.
_STOPPED_STATE = {"estop": p.State.ESTOP, "host_timeout": p.State.FAULT, "timeout": p.State.FAULT}

R = TypeVar("R")


# --- Errors ---------------------------------------------------------------------------------------


class DeviceError(Exception):
    """Anything that went wrong talking to the Robolobster."""


class DeviceVersionError(DeviceError):
    """The device speaks a different major protocol version (SPEC §4). The message says what to update."""

    def __init__(self, device_proto: str):
        self.device_proto = device_proto
        super().__init__(_version_message(device_proto))


class DeviceCommandError(DeviceError):
    """The device refused a request: `code` is the error code (SPEC §7), e.g. `BUSY` or `LIMIT`."""

    def __init__(self, cmd: str, reply: p.ErrorReply):
        self.cmd = cmd
        self.code = reply.err
        self.reply = reply
        super().__init__(f"{cmd}: {reply.err} ({reply.msg})")


class DeviceTimeoutError(DeviceError):
    """A reply, or the end of a motion, did not come in time. The client has disconnected."""


class DeviceDisconnectedError(DeviceError):
    """The link is closed or broke; whatever was waiting on it is void."""


class DeviceRebootedError(DeviceError):
    """The device restarted (a `boot` event): every pending request and running motion is void."""


class DeviceNotReadyError(DeviceError):
    """No `hello` since the link opened or the device restarted: call `connect()` first."""


class DeviceProtocolError(DeviceError):
    """The device answered a request with a line that is not a valid reply."""


def _version_message(device_proto: str) -> str:
    ours = p.PROTOCOL
    try:
        major = p.parse_proto(device_proto)[0]
    except p.ProtocolError:
        return f"The {DEVICE_NAME} sent protocol version {device_proto!r}, which {APP_NAME} {ours} cannot read."
    side = f"{APP_NAME}" if major > p.PROTOCOL_VERSION[0] else f"the {DEVICE_NAME} firmware"
    return (
        f"The {DEVICE_NAME} speaks protocol {device_proto} and {APP_NAME} speaks {ours}; "
        f"the major versions differ. Update {side}."
    )


# --- Requests in flight and motions ---------------------------------------------------------------


class _Pending:
    """One request waiting for its reply. `deadline` is None when the keep-alive thread does not watch it."""

    def __init__(self, req_id: int, cmd: str, deadline: float | None):
        self.id = req_id
        self.cmd = cmd
        self.deadline = deadline
        self.done = threading.Event()
        self.reply: p.Reply | None = None
        self.error: DeviceError | None = None

    def finish(self, reply: p.Reply | None = None, error: DeviceError | None = None) -> None:
        if self.done.is_set():
            return
        self.reply, self.error = reply, error
        self.done.set()


class Motion:
    """A `move`, `advance` or `tension` the device accepted. It ends with one `done` or `stopped` event.

    `done` means the device made the steps, not that the film moved: there are no sensors (SPEC §8).
    """

    def __init__(self, clock: Clock, ref: int, cmd: str):
        self.ref = ref
        self.cmd = cmd
        self.reply: p.MotionReply | None = None
        self.end: p.DoneEvent | p.StoppedEvent | None = None
        self.error: DeviceError | None = None
        self.deadline: float | None = None  # when done or stopped is overdue; set by the reply
        self._clock = clock
        self._finished = threading.Event()

    def __repr__(self) -> str:
        return f"Motion({self.cmd} ref={self.ref}, end={self.end!r}, error={self.error!r})"

    @property
    def eta_ms(self) -> int | None:
        return None if self.reply is None else self.reply.eta_ms

    @property
    def moved_mm(self) -> float | None:
        """The net film move: the end event's once the motion is over, until then the reply's."""
        if self.end is not None:
            return self.end.moved_mm
        return None if self.reply is None else self.reply.moved_mm

    @property
    def finished(self) -> bool:
        return self._finished.is_set()

    @property
    def completed(self) -> bool:
        """True when the motion ran to the end (`done`), not stopped early or lost."""
        return isinstance(self.end, p.DoneEvent)

    def wait(self, timeout: float | None = None) -> p.DoneEvent | p.StoppedEvent:
        """The `done` or `stopped` event, waiting up to `timeout` clock seconds (None: until it ends).

        Raises TimeoutError when `timeout` passes first, or the DeviceError that ended the motion
        (DeviceTimeoutError, DeviceDisconnectedError, DeviceRebootedError).
        """
        if not self._clock.wait(self._finished, timeout):
            raise TimeoutError(f"{self.cmd} {self.ref} still running after {timeout} s")
        if self.error is not None:
            raise self.error
        assert self.end is not None
        return self.end

    def _finish(self, end: p.DoneEvent | p.StoppedEvent | None = None, error: DeviceError | None = None) -> None:
        if self._finished.is_set():
            return
        self.end, self.error = end, error
        self._finished.set()


# --- The client -----------------------------------------------------------------------------------


class RobolobsterClient:
    """The host side of the protocol over one transport. See the module doc for threads and timeouts."""

    def __init__(
        self,
        transport: Transport,
        clock: Clock | None = None,
        *,
        client_name: str = CLIENT_NAME,
        on_event: Callable[[p.Event], None] | None = None,
        on_disconnect: Callable[[str], None] | None = None,
        request_timeout_s: float = REQUEST_TIMEOUT_S,
        done_margin_s: float = DONE_MARGIN_S,
        keepalive_s: float = KEEPALIVE_S,
    ):
        self.transport = transport
        self.clock: Clock = clock if clock is not None else RealClock()
        self.client_name = client_name
        self.on_event = on_event
        self.on_disconnect = on_disconnect
        self.request_timeout_s = request_timeout_s
        self.done_margin_s = done_margin_s
        self.keepalive_s = keepalive_s

        self.info: p.HelloReply | None = None  # the last successful hello reply
        self.state: p.State | None = None  # the last state the device reported
        self.pos_mm: float | None = None  # the last commanded position it reported (SPEC §8)
        self.last_status: p.StatusReply | None = None
        self.disconnect_reason: str | None = None
        self._calibrated = False

        self._lock = threading.RLock()  # guards the fields below and the ones above
        self._send_lock = threading.Lock()  # ids go on the wire in the order they are taken
        self._pending: dict[int, _Pending] = {}
        self._motions: dict[int, Motion] = {}
        self._next_id = 1
        self._last_write = 0.0
        self._connected = False
        self._ready = False  # hello answered since the link opened or the device restarted
        self._recovering = False
        self._closing = threading.Event()  # replaced for every connection; set when it ends
        self._wake = threading.Event()  # wakes the keep-alive thread: new deadlines, or closing
        self._threads: tuple[threading.Thread, ...] = ()

    def __repr__(self) -> str:
        return f"RobolobsterClient({self.transport!r}, connected={self.connected}, state={self.state})"

    # --- Status ---------------------------------------------------------------------------------

    @property
    def connected(self) -> bool:
        """The link is open (it may still need `connect()` after a restart: see `ready`)."""
        return self._connected

    @property
    def ready(self) -> bool:
        """Connected and handshaken: commands can be sent."""
        return self._connected and self._ready

    @property
    def calibrated(self) -> bool:
        """False while the device runs on its built-in calibration estimate (SPEC §3)."""
        return self._calibrated

    @property
    def unverified(self) -> bool:
        """True when the device reports `"unverified"`: it refuses every motion (SPEC §3.1)."""
        return self.has_cap("unverified")

    @property
    def simulated(self) -> bool:
        """True when the last `hello` came from a simulator: its `hw` contains `sim` (the simulator sends `SIM`).

        The protocol has no field for it; real hardware revisions (`AIO-A`, ...) and the firmware in
        QEMU never contain `sim`. False before the first `hello`.
        """
        info = self.info
        return info is not None and "sim" in info.hw.lower()

    @property
    def caps(self) -> tuple[str, ...]:
        return () if self.info is None else self.info.caps

    @property
    def limits(self) -> p.Limits | None:
        return None if self.info is None else self.info.limits

    def has_cap(self, cap: str) -> bool:
        return cap in self.caps

    @property
    def motion(self) -> Motion | None:
        """The motion still running, if any."""
        with self._lock:
            return next(iter(self._motions.values()), None)

    # --- Connecting -----------------------------------------------------------------------------

    def connect(self) -> p.HelloReply:
        """Open the link if needed and run `hello` (SPEC §3). Run it again after a `boot` event.

        Raises DeviceVersionError on a major version mismatch, DeviceCommandError or
        DeviceProtocolError when the device refuses or answers nonsense, DeviceTimeoutError, or
        DeviceDisconnectedError when the link cannot be opened. Any failure closes the link.
        """
        self._check_thread()
        if not self._connected:
            self._open()
        with self._lock:
            self._ready = False
        try:
            reply = self._call(lambda i: p.Hello(id=i, client=self.client_name), p.HelloReply, handshake=True)
        except DeviceCommandError as e:
            self.close()
            if e.code == p.ErrorCode.PROTO_VERSION:
                raise DeviceVersionError(e.reply.proto or "?") from e
            raise
        except DeviceError:
            self.close()
            raise
        if not p.is_compatible(reply.proto):
            self.close()
            raise DeviceVersionError(reply.proto)
        with self._lock:
            self.info = reply
            self._calibrated = reply.calibrated
            self._ready = True
        log.info(
            "connected to %s %s (fw %s, protocol %s, %s%s)",
            reply.device,
            reply.serial,
            reply.fw,
            reply.proto,
            "calibrated" if reply.calibrated else "not calibrated",
            ", unverified" if "unverified" in reply.caps else "",
        )
        return reply

    def close(self) -> None:
        """Close the link. Pending requests and motions fail with DeviceDisconnectedError."""
        self._shutdown(DeviceDisconnectedError("the client closed the link"), "closed")
        current = threading.current_thread()
        for t in self._threads:
            if t is not current:
                t.join(JOIN_S)

    def __enter__(self) -> RobolobsterClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _open(self) -> None:
        try:
            self.transport.open()
        except TransportError as e:
            raise DeviceDisconnectedError(str(e)) from e
        closing, wake = threading.Event(), threading.Event()
        with self._lock:
            self._closing, self._wake = closing, wake
            self._connected = True
            self._recovering = False
            self.disconnect_reason = None
            self._last_write = self.clock.now()
        self._threads = (
            threading.Thread(target=self._read_loop, args=(closing,), name="robolobster-reader", daemon=True),
            threading.Thread(
                target=self._keepalive_loop, args=(closing, wake), name="robolobster-keepalive", daemon=True
            ),
        )
        for t in self._threads:
            t.start()

    # --- Film-level commands --------------------------------------------------------------------

    def move_mm(self, mm: float, speed_mm_s: float | None = None, raw: bool = False) -> Motion:
        """Move the film by `mm` (negative: reverse). Returns once the device accepted the move.

        `raw=True` is for measuring the backlash only (SPEC §5.3): no overshoot, at most 10 mm.
        """
        return self._start_motion(
            lambda i: p.Move(id=i, mm=float(mm), speed_mm_s=speed_mm_s, raw=True if raw else None)
        )

    def advance(self, frames: int = 1) -> Motion:
        """Move the film forward by `frames` x the device's `pitch_mm`."""
        return self._start_motion(lambda i: p.Advance(id=i, frames=frames))

    def tension(self, mm: float | None = None) -> Motion:
        """Take up slack in the film without moving it (SPEC §5.8). Calibration and bench tools only:
        no UI control calls this."""
        return self._start_motion(lambda i: p.Tension(id=i, mm=mm))

    def stop(self) -> p.State:
        """Ramped stop. The running motion then ends with `stopped` (reason `stop`)."""
        return self._call(lambda i: p.Stop(id=i), p.StateReply).state

    def estop(self) -> p.State:
        """Immediate, latched stop; only `reset` clears it. Allowed even before `hello`."""
        return self._call(lambda i: p.Estop(id=i), p.StateReply, handshake=True).state

    def reset(self) -> p.ResetReply:
        """Clear an e-stop or a fault. The position becomes 0 and unzeroed."""
        return self._call(lambda i: p.Reset(id=i), p.ResetReply)

    def zero(self) -> float:
        """Make the current film position 0 (a frame has just been centred). Returns the new pos_mm."""
        return self._call(lambda i: p.Zero(id=i), p.ZeroReply).pos_mm

    def status(self) -> p.StatusReply:
        return self._call(lambda i: p.Status(id=i), p.StatusReply)

    def get_config(self, key: str) -> p.ConfigValue:
        return self._call(lambda i: p.ConfigGet(id=i, key=key), p.ConfigReply).value

    def set_config(self, key: str, value: p.ConfigValue) -> p.ConfigValue:
        """Store a setting on the device; returns the value as stored."""
        return self._call(lambda i: p.ConfigSet(id=i, key=key, value=value), p.ConfigReply).value

    def ping(self) -> None:
        self._call(lambda i: p.Ping(id=i), p.PingReply)

    # --- Sending --------------------------------------------------------------------------------

    def _check_thread(self) -> None:
        if threading.current_thread() in self._threads:
            raise RuntimeError("a client callback cannot make a blocking call; hand it to another thread")

    def _take_id(self) -> int:
        req_id = self._next_id
        self._next_id = 1 if req_id >= p.MAX_ID else req_id + 1
        return req_id

    def _send(
        self,
        make: Callable[[int], p.Request],
        *,
        handshake: bool = False,
        recovery: bool = False,
        watched: bool = True,
        motion: bool = False,
    ) -> tuple[_Pending, Motion | None]:
        """Write one request and register it before the reply can arrive.

        `handshake`: allowed before hello. `recovery`: allowed while recovering from a timeout.
        `watched`: the keep-alive thread fails it after the request timeout.
        """
        with self._send_lock:
            with self._lock:
                if not self._connected:
                    raise DeviceDisconnectedError(self.disconnect_reason or "not connected")
                if self._recovering and not recovery:
                    raise DeviceTimeoutError("recovering from a timeout; the link is about to close")
                if not (self._ready or handshake or recovery):
                    raise DeviceNotReadyError("send hello first: call connect()")
                req_id = self._take_id()
                req = make(req_id)
                line = p.encode(req)
                now = self.clock.now()
                pending = _Pending(req_id, req.CMD, now + self.request_timeout_s if watched else None)
                self._pending[req_id] = pending
                handle = Motion(self.clock, req_id, req.CMD) if motion else None
                if handle is not None:
                    self._motions[req_id] = handle
            try:
                self.transport.write_line(line)
            except TransportError as e:
                error: TransportError | None = e
            else:
                error = None
                with self._lock:
                    self._last_write = self.clock.now()
        if error is not None:
            self._lost(f"writing to the device failed: {error}")
            raise DeviceDisconnectedError(str(error)) from error
        log.debug("-> %s", line.rstrip(b"\n").decode("utf-8", "replace"))
        self._wake.set()
        return pending, handle

    def _result(self, pending: _Pending) -> p.Reply:
        pending.done.wait()
        if pending.error is not None:
            raise pending.error
        reply = pending.reply
        if isinstance(reply, p.ErrorReply):
            raise DeviceCommandError(pending.cmd, reply)
        assert reply is not None
        return reply

    def _call(self, make: Callable[[int], p.Request], kind: type[R], *, handshake: bool = False) -> R:
        self._check_thread()
        pending, _ = self._send(make, handshake=handshake)
        reply = self._result(pending)
        if not isinstance(reply, kind):  # decode picks the class from the command, so this is a bug
            raise DeviceProtocolError(f"{pending.cmd}: unexpected reply {reply!r}")
        return reply

    def _start_motion(self, make: Callable[[int], p.Request]) -> Motion:
        self._check_thread()
        pending, motion = self._send(make, motion=True)
        assert motion is not None
        self._result(pending)  # an error reply has already removed the motion
        return motion

    # --- Reading --------------------------------------------------------------------------------

    def _read_loop(self, closing: threading.Event) -> None:
        while not closing.is_set():
            try:
                line = self.transport.read_line(READ_POLL_S)
            except TransportError as e:
                if not closing.is_set():
                    self._lost(f"the link broke: {e}")
                return
            if not line:  # a timeout, or an empty line (keep-alive traffic from a terminal)
                continue
            try:
                self._handle_line(line)
            except Exception:
                log.exception("handling a line from the device failed: %r", line[:120])

    def _reply_id(self, line: bytes) -> tuple[int | None, str | None]:
        """The id of a reply line and the command it answers, when a request with that id is waiting."""
        try:
            obj = json.loads(line)
        except ValueError:
            return None, None
        if not isinstance(obj, dict) or "ev" in obj:
            return None, None
        req_id = obj.get("id")
        if not isinstance(req_id, int) or isinstance(req_id, bool):
            return None, None
        with self._lock:
            pending = self._pending.get(req_id)
        return req_id, None if pending is None else pending.cmd

    def _handle_line(self, line: bytes) -> None:
        log.debug("<- %s", line.decode("utf-8", "replace"))
        req_id, cmd = self._reply_id(line)
        try:
            msg = p.decode(line, expect=cmd)
        except p.ProtocolError as e:
            log.warning("skipped a malformed line from the device (%s): %r", e.msg, line[:120])
            if cmd is not None and req_id is not None:
                with self._lock:
                    pending = self._pending.pop(req_id, None)
                    motion = self._motions.pop(req_id, None)
                error = DeviceProtocolError(f"{cmd}: the device's reply is not valid: {e.msg}")
                if pending is not None:
                    pending.finish(error=error)
                if motion is not None:
                    motion._finish(error=error)
            return
        if isinstance(msg, _EVENTS):
            self._handle_event(msg)
        else:
            self._handle_reply(msg)

    def _handle_reply(self, reply: p.Reply) -> None:
        if reply.id is None:  # LINE_TOO_LONG, or a line of ours it could not read: nothing to route
            if isinstance(reply, p.ErrorReply):
                log.warning("the device could not read a line: %s (%s)", reply.err, reply.msg)
            return
        with self._lock:
            pending = self._pending.pop(reply.id, None)
            if pending is None:
                log.debug("dropped a reply no request is waiting for: %r", reply)
                return
            self._note(reply)
            motion = self._motions.get(reply.id)
            if motion is not None:
                if isinstance(reply, p.MotionReply):
                    motion.reply = reply
                    motion.deadline = self.clock.now() + reply.eta_ms / 1000 + self.done_margin_s
                else:  # refused: no motion started
                    del self._motions[reply.id]
        pending.finish(reply=reply)
        self._wake.set()

    def _note(self, reply: p.Reply) -> None:
        """Keep the last state, position and calibration flag the device reported. Holds _lock."""
        if isinstance(reply, p.StatusReply):
            self.last_status = reply
            self._calibrated = reply.calibrated
        if isinstance(reply, p.StatusReply | p.MotionReply | p.StateReply | p.ResetReply):
            self.state = reply.state
        if isinstance(reply, p.StatusReply | p.ResetReply | p.ZeroReply):
            self.pos_mm = reply.pos_mm

    def _handle_event(self, ev: p.Event) -> None:
        if isinstance(ev, p.UnknownEvent):
            log.debug("ignored an unknown event %r", ev.ev)
            return
        if isinstance(ev, p.LogEvent):
            log.log(_LOG_LEVELS.get(ev.level, logging.INFO), "%s: %s", DEVICE_NAME, ev.msg)
        elif isinstance(ev, p.DoneEvent | p.StoppedEvent):
            with self._lock:
                motion = self._motions.pop(ev.ref, None)
                self.pos_mm = ev.pos_mm
                if isinstance(ev, p.DoneEvent):
                    self.state = p.State.IDLE
                else:
                    self.state = _STOPPED_STATE.get(ev.reason, p.State.IDLE)
            if motion is None:
                log.debug("%s for no running motion (ref %d)", ev.EV, ev.ref)
            else:
                motion._finish(end=ev)
            if isinstance(ev, p.StoppedEvent):
                log.info("motion %d stopped (%s) at %.3f mm", ev.ref, ev.reason, ev.pos_mm)
        elif isinstance(ev, p.EstopEvent):
            with self._lock:
                self.state = p.State.ESTOP
                self.pos_mm = ev.pos_mm
            log.warning("%s e-stop latched", DEVICE_NAME)
        elif isinstance(ev, p.FaultEvent):
            with self._lock:
                self.state = p.State.FAULT
            log.warning("%s fault %s%s", DEVICE_NAME, ev.code, f": {ev.msg}" if ev.msg else "")
        elif isinstance(ev, p.BootEvent):
            self._rebooted(ev)
        self._wake.set()
        callback = self.on_event
        if callback is not None:
            try:
                callback(ev)
            except Exception:
                log.exception("on_event callback failed for %r", ev)

    def _rebooted(self, ev: p.BootEvent) -> None:
        """SPEC §4: after boot every position, cache and pending request is void; hello is required."""
        log.warning("%s restarted (%s); it needs hello again", DEVICE_NAME, ev.reason)
        with self._lock:
            self._ready = False
            self.state = p.State.IDLE
            self.pos_mm = None
            # A hello sent as the device came up is still answered after the boot event.
            voided = [q for q in self._pending.values() if q.cmd != p.Hello.CMD]
            for q in voided:
                del self._pending[q.id]
            motions = list(self._motions.values())
            self._motions.clear()
        error = DeviceRebootedError(f"the {DEVICE_NAME} restarted ({ev.reason})")
        for q in voided:
            q.finish(error=error)
        for m in motions:
            m._finish(error=error)

    # --- Keep-alive and timeouts ----------------------------------------------------------------

    def _keepalive_loop(self, closing: threading.Event, wake: threading.Event) -> None:
        while not closing.is_set():
            wake.clear()
            try:
                wait_s = self._keepalive_step()
            except Exception:
                log.exception("keep-alive step failed")
                wait_s = self.keepalive_s
            if wait_s is None or wait_s > 0:
                self.clock.wait(wake, wait_s)

    def _keepalive_step(self) -> float | None:
        """Handle what is due now; return the clock seconds until the next deadline (None: none)."""
        now = self.clock.now()
        expired = self._take_expired(now)
        if expired is not None:
            self._recover(expired)
            return 0
        with self._lock:
            deadlines = [q.deadline for q in self._pending.values() if q.deadline is not None]
            deadlines += [m.deadline for m in self._motions.values() if m.deadline is not None]
            moving = bool(self._motions) and self._ready and not self._recovering
            ping_at = self._last_write + self.keepalive_s
        if moving:
            if now >= ping_at:
                try:
                    self._send(lambda i: p.Ping(id=i))  # the reply is routed and dropped
                except DeviceError as e:
                    log.debug("keep-alive ping not sent: %s", e)
                return 0
            deadlines.append(ping_at)
        return None if not deadlines else max(0.0, min(deadlines) - now)

    def _take_expired(self, now: float) -> str | None:
        """Fail the first request or motion past its deadline; describe it. None when nothing is late."""
        with self._lock:
            late = next((q for q in self._pending.values() if q.deadline is not None and now >= q.deadline), None)
            if late is not None:
                del self._pending[late.id]
                motion = self._motions.pop(late.id, None)
                what = f"the reply to {late.cmd} {late.id}"
            else:
                motion = next(
                    (m for m in self._motions.values() if m.deadline is not None and now >= m.deadline), None
                )
                if motion is None:
                    return None
                del self._motions[motion.ref]
                what = f"the end of {motion.cmd} {motion.ref}"
            self._recovering = True
        error = DeviceTimeoutError(f"{what} did not come in time")
        if late is not None:
            late.finish(error=error)
        if motion is not None:
            motion._finish(error=error)
        return what

    def _recover(self, what: str) -> None:
        """SPEC §9, host side: after a timeout send stop, then status, then drop the link."""
        log.warning("%s did not come in time; sending stop, then status", what)
        for make in (lambda i: p.Stop(id=i), lambda i: p.Status(id=i)):
            try:
                pending, _ = self._send(make, recovery=True, watched=False)
            except DeviceError:
                break
            if not self.clock.wait(pending.done, self.request_timeout_s):
                log.warning("no answer to %s either", pending.cmd)
            elif pending.reply is not None:
                log.info("answer to %s after the timeout: %r", pending.cmd, pending.reply)
        self._lost(f"{what} did not come in time")

    # --- Disconnecting --------------------------------------------------------------------------

    def _shutdown(self, error: DeviceError, reason: str) -> bool:
        """End the connection: close the link and fail everything waiting. False if already down."""
        with self._lock:
            if not self._connected:
                return False
            self._connected = False
            self._ready = False
            self._recovering = False
            self.disconnect_reason = reason
            self._closing.set()
            self._wake.set()
            pending = list(self._pending.values())
            motions = list(self._motions.values())
            self._pending.clear()
            self._motions.clear()
        try:
            self.transport.close()  # on a real port this drops DTR: the device stops (SPEC §9)
        except Exception as e:
            log.debug("closing the transport: %s", e)
        for q in pending:
            q.finish(error=error)
        for m in motions:
            m._finish(error=error)
        return True

    def _lost(self, reason: str) -> None:
        """The connection ended without close(): tell on_disconnect."""
        if not self._shutdown(DeviceDisconnectedError(reason), reason):
            return
        log.warning("disconnected from the %s: %s", DEVICE_NAME, reason)
        callback = self.on_disconnect
        if callback is not None:
            try:
                callback(reason)
            except Exception:
                log.exception("on_disconnect callback failed")
