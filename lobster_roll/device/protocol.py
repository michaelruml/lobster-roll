"""The Robolobster protocol v1.0 (protocol/SPEC.md): typed messages and the NDJSON codec.

Every message is a frozen dataclass. `encode` turns one into a wire line; `decode` reads a line from
the device (a reply or an event) and `decode_request` reads a line from the host (a request), for
the simulator and the tests. Both raise `ProtocolError` on anything they cannot read, with the error
code and id the device answers with (SPEC 2.4), so `ProtocolError.reply()` is that answer.

Unknown fields are ignored in both directions (SPEC 4). A reply does not name its command, so
`decode` takes the command the reply answers (`expect`): the host knows it, because replies come in
the order of the requests (SPEC 2.1). Without it the reply class is guessed from the fields.

Ranges that depend on the device's `limits` (the move and tension caps, the pitch range) are not
checked here: the device answers them with `LIMIT` or `BAD_ARG` (SPEC 5, 7), as the schemas leave
them to it.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from enum import StrEnum
from typing import Any, ClassVar, NoReturn, TypeGuard, cast

from lobster_roll import DEVICE_NAME

PROTOCOL_VERSION = (1, 0)
PROTOCOL = f"{PROTOCOL_VERSION[0]}.{PROTOCOL_VERSION[1]}"
MAX_LINE = 512  # bytes, including the "\n" (SPEC 1)
MAX_ID = 2147483647  # request ids run 1 ... MAX_ID and wrap to 1 (SPEC 2.1)
MAX_CLIENT = 64  # characters in hello's client (SPEC 3)

_PROTO_RE = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")


class ErrorCode(StrEnum):
    """SPEC 7. A later minor version may add codes; a reply carrying one keeps it as a plain str."""

    BUSY = "BUSY"
    BAD_ARG = "BAD_ARG"
    LIMIT = "LIMIT"
    ESTOP = "ESTOP"
    FAULT = "FAULT"
    UNKNOWN_CMD = "UNKNOWN_CMD"
    PROTO_VERSION = "PROTO_VERSION"
    LINE_TOO_LONG = "LINE_TOO_LONG"
    TIMEOUT = "TIMEOUT"
    NOT_CONFIGURED = "NOT_CONFIGURED"
    HOST_TIMEOUT = "HOST_TIMEOUT"


class State(StrEnum):
    """SPEC 10."""

    IDLE = "IDLE"
    MOVING = "MOVING"
    STOPPING = "STOPPING"
    ESTOP = "ESTOP"
    FAULT = "FAULT"


class ProtocolError(Exception):
    """A line that cannot be read or written as a v1.0 message.

    `code` and `id` are what the device answers a request with (SPEC 2.4): `id` is None when it
    could not be read. On the host side, any ProtocolError from `decode` means a broken line.
    """

    def __init__(self, msg: str, code: ErrorCode = ErrorCode.BAD_ARG, id: int | None = None):
        super().__init__(msg)
        self.msg = msg
        self.code = code
        self.id = id

    def reply(self) -> ErrorReply:
        """The device's error reply to the request that raised this."""
        return ErrorReply(id=self.id, err=self.code, msg=self.msg)


def parse_proto(proto: str) -> tuple[int, int]:
    """`"major.minor"` as two integers."""
    m = _PROTO_RE.fullmatch(proto) if isinstance(proto, str) else None
    if m is None:
        raise ProtocolError("proto must be major.minor")
    return int(m.group(1)), int(m.group(2))


def is_compatible(device_proto: str) -> bool:
    """True when a host speaking PROTOCOL_VERSION can talk to a device speaking `device_proto`.

    Only the major number has to match: minor versions are additive (SPEC 4). Which features to
    use is decided from `caps`, never from the minor number.
    """
    return parse_proto(device_proto)[0] == PROTOCOL_VERSION[0]


# --- Settings (SPEC 5.10) -------------------------------------------------------------------------

ConfigValue = float | str | None


@dataclass(frozen=True)
class _Setting:
    """The type and range of one setting; ranges that come from the device's limits are not here."""

    text: bool = False  # a string, not a number
    nullable: bool = False
    above: float | None = None  # exclusive minimum
    minimum: float | None = None
    maximum: float | None = None
    max_len: int | None = None


SETTINGS: dict[str, _Setting] = {
    "pitch_mm": _Setting(nullable=True, above=0),
    "cruise_mm_s": _Setting(above=0),
    "accel_mm_s2": _Setting(above=0, maximum=50),
    "backlash_mm": _Setting(minimum=0, maximum=5),
    "pretension_mm": _Setting(minimum=0),
    "lead_pct": _Setting(minimum=0, maximum=2),
    "calib": _Setting(text=True, max_len=400),
}
CONFIG_KEYS = tuple(SETTINGS)


# --- Message base classes -------------------------------------------------------------------------

_OMIT = "omit_if_none"


def _optional(default: Any = None) -> Any:
    """An argument that is not sent when None (the device then uses its default)."""
    return field(default=default, metadata={_OMIT: True})


def _to_json(value: Any) -> Any:
    if isinstance(value, _Wire):
        return value.to_wire()
    if isinstance(value, tuple):
        return [_to_json(v) for v in value]
    if isinstance(value, StrEnum):
        return value.value
    return value


@dataclass(frozen=True, kw_only=True)
class _Wire:
    def _body(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for f in fields(self):
            value = getattr(self, f.name)
            if value is None and f.metadata.get(_OMIT):
                continue
            out[f.name] = _to_json(value)
        return out

    def to_wire(self) -> dict[str, Any]:
        """The message as the JSON object that goes on the wire."""
        return self._body()


@dataclass(frozen=True, kw_only=True)
class _Request(_Wire):
    CMD: ClassVar[str]
    id: int

    def to_wire(self) -> dict[str, Any]:
        body = self._body()
        return {"id": body.pop("id"), "cmd": self.CMD, **body}

    @classmethod
    def _read(cls, r: _Reader) -> _Request:
        return cls(id=r.id_)


@dataclass(frozen=True, kw_only=True)
class _Success(_Wire):
    id: int

    def to_wire(self) -> dict[str, Any]:
        body = self._body()
        return {"id": body.pop("id"), "ok": True, **body}

    @classmethod
    def _read(cls, r: _Reader) -> _Success:
        raise NotImplementedError


@dataclass(frozen=True, kw_only=True)
class _Event(_Wire):
    EV: ClassVar[str]

    def to_wire(self) -> dict[str, Any]:
        return {"ev": self.EV, **self._body()}

    @classmethod
    def _read(cls, r: _Reader) -> _Event:
        raise NotImplementedError


# --- Requests (host -> device, SPEC 3 and 5) ------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class Hello(_Request):
    CMD = "hello"
    client: str
    proto: str = PROTOCOL

    def to_wire(self) -> dict[str, Any]:
        return {"id": self.id, "cmd": self.CMD, "proto": self.proto, "client": self.client}

    @classmethod
    def _read(cls, r: _Reader) -> Hello:
        proto = r.string("proto")
        try:
            parse_proto(proto)
        except ProtocolError:
            r.fail("proto must be major.minor")
        client = r.get("client")
        if not isinstance(client, str) or len(client) > MAX_CLIENT:
            r.fail(f"client must be a string of at most {MAX_CLIENT} characters")
        return cls(id=r.id_, proto=proto, client=client)


@dataclass(frozen=True, kw_only=True)
class Status(_Request):
    CMD = "status"


@dataclass(frozen=True, kw_only=True)
class Move(_Request):
    """Move the film by `mm` (negative: reverse). `raw` is for the backlash measurement only."""

    CMD = "move"
    mm: float
    speed_mm_s: float | None = _optional()
    raw: bool | None = _optional()

    @classmethod
    def _read(cls, r: _Reader) -> Move:
        mm = r.number("mm")
        speed = r.opt_number("speed_mm_s", above=0)
        return cls(id=r.id_, mm=mm, speed_mm_s=speed, raw=r.opt_bool("raw"))


@dataclass(frozen=True, kw_only=True)
class Advance(_Request):
    """Move the film forward by `frames` x `pitch_mm`; None leaves the device's default of 1."""

    CMD = "advance"
    frames: int | None = _optional()

    @classmethod
    def _read(cls, r: _Reader) -> Advance:
        return cls(id=r.id_, frames=r.opt_int("frames", minimum=1))


@dataclass(frozen=True, kw_only=True)
class Stop(_Request):
    CMD = "stop"


@dataclass(frozen=True, kw_only=True)
class Estop(_Request):
    CMD = "estop"


@dataclass(frozen=True, kw_only=True)
class Reset(_Request):
    CMD = "reset"


@dataclass(frozen=True, kw_only=True)
class Tension(_Request):
    """Internal service command; never a user control. None leaves the device's `pretension_mm`."""

    CMD = "tension"
    mm: float | None = _optional()

    @classmethod
    def _read(cls, r: _Reader) -> Tension:
        return cls(id=r.id_, mm=r.opt_number("mm", above=0))


@dataclass(frozen=True, kw_only=True)
class Zero(_Request):
    CMD = "zero"


@dataclass(frozen=True, kw_only=True)
class ConfigGet(_Request):
    CMD = "config.get"
    key: str

    @classmethod
    def _read(cls, r: _Reader) -> ConfigGet:
        return cls(id=r.id_, key=r.config_key())


@dataclass(frozen=True, kw_only=True)
class ConfigSet(_Request):
    CMD = "config.set"
    key: str
    value: ConfigValue

    @classmethod
    def _read(cls, r: _Reader) -> ConfigSet:
        key = r.config_key()
        return cls(id=r.id_, key=key, value=r.config_value(key))


@dataclass(frozen=True, kw_only=True)
class Ping(_Request):
    CMD = "ping"


Request = Hello | Status | Move | Advance | Stop | Estop | Reset | Tension | Zero | ConfigGet | ConfigSet | Ping
REQUEST_TYPES: dict[str, type[_Request]] = {
    cls.CMD: cls for cls in (Hello, Status, Move, Advance, Stop, Estop, Reset, Tension, Zero, ConfigGet, ConfigSet, Ping)
}


# --- Replies (device -> host, SPEC 2.2, 3 and 5) --------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class Limits(_Wire):
    max_move_mm: float
    max_speed_mm_s: float
    max_tension_mm: float
    pitch_mm: tuple[float, float]


@dataclass(frozen=True, kw_only=True)
class HelloReply(_Success):
    device: str
    fw: str
    proto: str
    hw: str
    serial: str
    caps: tuple[str, ...]
    calibrated: bool
    limits: Limits

    @classmethod
    def _read(cls, r: _Reader) -> HelloReply:
        device = r.string("device")
        if device != DEVICE_NAME:
            r.fail(f"device is {device!r}, not {DEVICE_NAME}")
        proto = r.string("proto")
        try:
            parse_proto(proto)
        except ProtocolError:
            r.fail("proto must be major.minor")
        caps = r.get("caps")
        if not isinstance(caps, list) or not all(isinstance(c, str) for c in caps):
            r.fail("caps must be a list of strings")
        lim = _Reader(r.object("limits"), r.id_or_none)
        pitch = lim.get("pitch_mm")
        if not isinstance(pitch, list) or len(pitch) != 2 or not all(_is_number(p) for p in pitch):
            lim.fail("limits.pitch_mm must be [min, max]")
        limits = Limits(
            max_move_mm=lim.number("max_move_mm"),
            max_speed_mm_s=lim.number("max_speed_mm_s"),
            max_tension_mm=lim.number("max_tension_mm"),
            pitch_mm=(float(pitch[0]), float(pitch[1])),
        )
        return cls(
            id=r.id_,
            device=device,
            fw=r.string("fw"),
            proto=proto,
            hw=r.string("hw"),
            serial=r.string("serial"),
            caps=tuple(caps),
            calibrated=r.bool_("calibrated"),
            limits=limits,
        )


@dataclass(frozen=True, kw_only=True)
class StatusReply(_Success):
    state: State
    pos_mm: float
    zeroed: bool
    drive: str  # "on" or "off"
    fault: ErrorCode | str | None
    calibrated: bool
    uptime_ms: int

    @classmethod
    def _read(cls, r: _Reader) -> StatusReply:
        drive = r.string("drive")
        if drive not in ("on", "off"):
            r.fail("drive must be on or off")
        fault = r.get("fault", None)
        if fault is not None and not isinstance(fault, str):
            r.fail("fault must be a string or null")
        return cls(
            id=r.id_,
            state=r.state(),
            pos_mm=r.number("pos_mm"),
            zeroed=r.bool_("zeroed"),
            drive=drive,
            fault=None if fault is None else _code(fault),
            calibrated=r.bool_("calibrated"),
            uptime_ms=r.int_("uptime_ms", minimum=0),
        )


@dataclass(frozen=True, kw_only=True)
class MotionReply(_Success):
    """The reply to an accepted `move`, `advance` or `tension`. `moved_mm` is the net film move."""

    state: State
    eta_ms: int
    moved_mm: float

    @classmethod
    def _read(cls, r: _Reader) -> MotionReply:
        return cls(id=r.id_, state=r.state(), eta_ms=r.int_("eta_ms", minimum=0), moved_mm=r.number("moved_mm"))


@dataclass(frozen=True, kw_only=True)
class StateReply(_Success):
    """The reply to `stop` and `estop`."""

    state: State

    @classmethod
    def _read(cls, r: _Reader) -> StateReply:
        return cls(id=r.id_, state=r.state())


@dataclass(frozen=True, kw_only=True)
class ResetReply(_Success):
    state: State
    pos_mm: float

    @classmethod
    def _read(cls, r: _Reader) -> ResetReply:
        return cls(id=r.id_, state=r.state(), pos_mm=r.number("pos_mm"))


@dataclass(frozen=True, kw_only=True)
class ZeroReply(_Success):
    pos_mm: float

    @classmethod
    def _read(cls, r: _Reader) -> ZeroReply:
        return cls(id=r.id_, pos_mm=r.number("pos_mm"))


@dataclass(frozen=True, kw_only=True)
class ConfigReply(_Success):
    """The reply to `config.get` and `config.set`: the setting as stored."""

    key: str
    value: ConfigValue

    @classmethod
    def _read(cls, r: _Reader) -> ConfigReply:
        key = r.string("key")
        if key in SETTINGS:
            value = r.config_value(key)
        else:  # a setting added in a later minor version
            value = r.get("value")
            if not (value is None or isinstance(value, str) or _is_number(value)):
                r.fail("value must be a number, a string or null")
            value = float(value) if _is_number(value) else value
        return cls(id=r.id_, key=key, value=value)


@dataclass(frozen=True, kw_only=True)
class PingReply(_Success):
    pong: bool = True

    @classmethod
    def _read(cls, r: _Reader) -> PingReply:
        if r.get("pong") is not True:
            r.fail("pong must be true")
        return cls(id=r.id_)


@dataclass(frozen=True, kw_only=True)
class ErrorReply(_Wire):
    """`{"id": n, "ok": false, "err": CODE, "msg": ...}`; `proto` only with `PROTO_VERSION`."""

    id: int | None
    err: ErrorCode | str
    msg: str
    proto: str | None = _optional()

    def to_wire(self) -> dict[str, Any]:
        body = self._body()
        return {"id": body.pop("id"), "ok": False, **body}

    @classmethod
    def _read(cls, r: _Reader) -> ErrorReply:
        proto = r.get("proto", None)
        if proto is not None and not isinstance(proto, str):
            r.fail("proto must be a string")
        return cls(id=r.id_or_none, err=_code(r.string("err")), msg=r.string("msg"), proto=proto)


Reply = HelloReply | StatusReply | MotionReply | StateReply | ResetReply | ZeroReply | ConfigReply | PingReply | ErrorReply
REPLY_TYPES: dict[str, type[_Success]] = {
    "hello": HelloReply,
    "status": StatusReply,
    "move": MotionReply,
    "advance": MotionReply,
    "stop": StateReply,
    "estop": StateReply,
    "reset": ResetReply,
    "tension": MotionReply,
    "zero": ZeroReply,
    "config.get": ConfigReply,
    "config.set": ConfigReply,
    "ping": PingReply,
}


# --- Events (device -> host, SPEC 6) --------------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class BootEvent(_Event):
    """Once after every start. The host must send hello again (SPEC 4)."""

    EV = "boot"
    reason: str  # "por", "wdt", "brownout" or "sw"

    @classmethod
    def _read(cls, r: _Reader) -> BootEvent:
        return cls(reason=r.string("reason"))


@dataclass(frozen=True, kw_only=True)
class DoneEvent(_Event):
    """A motion ran to the end: the steps were made, which does not prove the film moved (SPEC 8)."""

    EV = "done"
    ref: int
    moved_mm: float
    pos_mm: float

    @classmethod
    def _read(cls, r: _Reader) -> DoneEvent:
        return cls(ref=r.int_("ref", minimum=1), moved_mm=r.number("moved_mm"), pos_mm=r.number("pos_mm"))


@dataclass(frozen=True, kw_only=True)
class StoppedEvent(_Event):
    EV = "stopped"
    ref: int
    moved_mm: float
    pos_mm: float
    reason: str  # "stop", "estop", "host_timeout", "timeout" or "disconnect"

    @classmethod
    def _read(cls, r: _Reader) -> StoppedEvent:
        return cls(
            ref=r.int_("ref", minimum=1),
            moved_mm=r.number("moved_mm"),
            pos_mm=r.number("pos_mm"),
            reason=r.string("reason"),
        )


@dataclass(frozen=True, kw_only=True)
class EstopEvent(_Event):
    EV = "estop"
    pos_mm: float

    @classmethod
    def _read(cls, r: _Reader) -> EstopEvent:
        return cls(pos_mm=r.number("pos_mm"))


@dataclass(frozen=True, kw_only=True)
class FaultEvent(_Event):
    EV = "fault"
    code: ErrorCode | str
    msg: str | None = _optional()

    @classmethod
    def _read(cls, r: _Reader) -> FaultEvent:
        msg = r.get("msg", None)
        if msg is not None and not isinstance(msg, str):
            r.fail("msg must be a string")
        return cls(code=_code(r.string("code")), msg=msg)


@dataclass(frozen=True, kw_only=True)
class LogEvent(_Event):
    """Debug builds only (`caps` has "log"). For people, not programs."""

    EV = "log"
    level: str  # "debug", "info", "warn" or "error"
    msg: str

    @classmethod
    def _read(cls, r: _Reader) -> LogEvent:
        return cls(level=r.string("level"), msg=r.string("msg"))


@dataclass(frozen=True, kw_only=True)
class UnknownEvent(_Event):
    """An event from a later minor version. The host ignores it (SPEC 2.4); it is kept for the log."""

    EV = ""
    ev: str
    data: Mapping[str, Any] = field(default_factory=dict)

    def to_wire(self) -> dict[str, Any]:
        return {"ev": self.ev, **self.data}


Event = BootEvent | DoneEvent | StoppedEvent | EstopEvent | FaultEvent | LogEvent | UnknownEvent
EVENT_TYPES: dict[str, type[_Event]] = {
    cls.EV: cls for cls in (BootEvent, DoneEvent, StoppedEvent, EstopEvent, FaultEvent, LogEvent)
}

Message = Request | Reply | Event


# --- Reading fields -------------------------------------------------------------------------------


def _is_number(value: Any) -> TypeGuard[int | float]:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _code(value: str) -> ErrorCode | str:
    try:
        return ErrorCode(value)
    except ValueError:
        return value  # a code from a later minor version


def _fmt(value: float) -> str:
    return f"{value:g}"


_MISSING = object()


class _Reader:
    """Reads typed fields from one JSON object; every failure is a ProtocolError carrying `id`."""

    def __init__(self, obj: Mapping[str, Any], id: int | None):
        self.obj = obj
        self.id_or_none = id

    @property
    def id_(self) -> int:
        if self.id_or_none is None:
            self.fail("id must be an integer")
        return self.id_or_none

    def fail(self, msg: str) -> NoReturn:
        raise ProtocolError(msg, ErrorCode.BAD_ARG, self.id_or_none)

    def get(self, name: str, default: Any = _MISSING) -> Any:
        value = self.obj.get(name, default)
        if value is _MISSING:
            self.fail(f"{name} is required")
        return value

    def number(self, name: str, **bounds: float) -> float:
        value = self.get(name)
        if not _is_number(value):
            self.fail(f"{name} must be a number")
        self._check_range(name, value, **bounds)
        return float(value)

    def opt_number(self, name: str, **bounds: float) -> float | None:
        return self.number(name, **bounds) if name in self.obj else None

    def int_(self, name: str, minimum: int | None = None) -> int:
        value = self.get(name)
        if not isinstance(value, int) or isinstance(value, bool) or (minimum is not None and value < minimum):
            self.fail(f"{name} must be an integer" + ("" if minimum is None else f" of at least {minimum}"))
        return value

    def opt_int(self, name: str, minimum: int | None = None) -> int | None:
        return self.int_(name, minimum) if name in self.obj else None

    def bool_(self, name: str) -> bool:
        value = self.get(name)
        if not isinstance(value, bool):
            self.fail(f"{name} must be true or false")
        return value

    def opt_bool(self, name: str) -> bool | None:
        return self.bool_(name) if name in self.obj else None

    def string(self, name: str) -> str:
        value = self.get(name)
        if not isinstance(value, str):
            self.fail(f"{name} must be a string")
        return value

    def object(self, name: str) -> Mapping[str, Any]:
        value = self.get(name)
        if not isinstance(value, dict):
            self.fail(f"{name} must be an object")
        return value

    def state(self) -> State:
        value = self.string("state")
        try:
            return State(value)
        except ValueError:
            self.fail(f"unknown state {value}")

    def config_key(self) -> str:
        key = self.string("key")
        if key not in SETTINGS:
            self.fail(f"unknown key {key}")
        return key

    def config_value(self, key: str) -> ConfigValue:
        s = SETTINGS[key]
        value = self.get("value")
        if s.text:
            if not isinstance(value, str):
                self.fail(f"{key} must be a string")
            if s.max_len is not None and len(value) > s.max_len:
                self.fail(f"{key} must be at most {s.max_len} characters")
            return value
        if value is None and s.nullable:
            return None
        if not _is_number(value):
            self.fail(f"{key} must be a number" + (" or null" if s.nullable else ""))
        self._check_range(key, value, above=s.above, minimum=s.minimum, maximum=s.maximum)
        return float(value)

    def _check_range(
        self,
        name: str,
        value: float,
        above: float | None = None,
        minimum: float | None = None,
        maximum: float | None = None,
    ) -> None:
        if (
            (above is None or value > above)
            and (minimum is None or value >= minimum)
            and (maximum is None or value <= maximum)
        ):
            return
        if minimum is not None and maximum is not None:
            self.fail(f"{name} must be {_fmt(minimum)} to {_fmt(maximum)}")
        parts = []
        if above is not None:
            parts.append(f"above {_fmt(above)}")
        if minimum is not None:
            parts.append(f"at least {_fmt(minimum)}")
        if maximum is not None:
            parts.append(f"at most {_fmt(maximum)}")
        self.fail(f"{name} must be {' and '.join(parts)}")


# --- The codec ------------------------------------------------------------------------------------


def encode(msg: Message) -> bytes:
    """One wire line: compact UTF-8 JSON and a "\\n". Raises ProtocolError over MAX_LINE bytes."""
    if not isinstance(msg, _Wire):
        raise TypeError(f"not a protocol message: {msg!r}")
    try:
        text = json.dumps(msg.to_wire(), separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except ValueError as e:  # NaN or infinity
        raise ProtocolError(f"not valid JSON: {e}") from e
    line = text.encode("utf-8") + b"\n"
    if len(line) > MAX_LINE:
        raise ProtocolError(f"{len(line)} bytes, above {MAX_LINE}", ErrorCode.LINE_TOO_LONG, getattr(msg, "id", None))
    return line


def _reject_constant(name: str) -> NoReturn:
    raise ValueError(f"{name} is not JSON")


def _parse(line: bytes) -> dict[str, Any]:
    """The JSON object on one line (SPEC 1). The caller skips empty lines before this."""
    if line.endswith(b"\n"):
        line = line[:-1]
    if len(line) + 1 > MAX_LINE:
        raise ProtocolError(f"line over {MAX_LINE} bytes discarded", ErrorCode.LINE_TOO_LONG)
    if line.endswith(b"\r"):
        line = line[:-1]
    if b"\n" in line:
        raise ProtocolError("more than one line")
    try:
        obj = json.loads(line.decode("utf-8"), parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError) as e:
        raise ProtocolError("not a JSON object") from e
    if not isinstance(obj, dict):
        raise ProtocolError("not a JSON object")
    return obj


def _id(obj: Mapping[str, Any]) -> int | None:
    value = obj.get("id")
    if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= MAX_ID:
        return value
    return None


def decode_request(line: bytes) -> Request:
    """A request line, as the device reads it (SPEC 2.4).

    Raises ProtocolError with the code and id the device answers with: LINE_TOO_LONG or BAD_ARG with
    no id for a line it cannot read, UNKNOWN_CMD for an unknown command, BAD_ARG otherwise.
    """
    obj = _parse(line)
    req_id = _id(obj)
    if req_id is None:
        raise ProtocolError(f"id must be an integer from 1 to {MAX_ID}")
    r = _Reader(obj, req_id)
    cmd = obj.get("cmd")
    if cmd is None:
        r.fail("cmd is missing")
    if not isinstance(cmd, str):
        r.fail("cmd must be a string")
    cls = REQUEST_TYPES.get(cmd)
    if cls is None:
        raise ProtocolError(f"unknown command {cmd}", ErrorCode.UNKNOWN_CMD, req_id)
    return cast(Request, cls._read(r))  # REQUEST_TYPES holds Request classes only


def _guess_reply(obj: Mapping[str, Any]) -> type[_Success]:
    """The reply class whose fields `obj` has, most specific first (the shapes overlap)."""
    if "device" in obj:
        return HelloReply
    if "zeroed" in obj:
        return StatusReply
    if "eta_ms" in obj:
        return MotionReply
    if "key" in obj:
        return ConfigReply
    if "pong" in obj:
        return PingReply
    if "state" in obj:
        return ResetReply if "pos_mm" in obj else StateReply
    if "pos_mm" in obj:
        return ZeroReply
    raise ProtocolError("a success reply of no known shape", ErrorCode.BAD_ARG, _id(obj))


def decode(line: bytes, expect: str | None = None) -> Reply | Event:
    """A line from the device: a reply or an event.

    `expect` is the command the next reply answers (the oldest request still waiting); it picks
    the reply class. Raises ProtocolError on bad JSON or a message of no known shape. An event
    this version does not know comes back as UnknownEvent, for the host to ignore.
    """
    if expect is not None and expect not in REPLY_TYPES:
        raise ValueError(f"unknown command {expect!r}")
    obj = _parse(line)
    if "ev" in obj:
        r = _Reader(obj, None)
        ev = r.string("ev")
        if "id" in obj:
            r.fail("an event has no id")
        cls = EVENT_TYPES.get(ev)
        if cls is None:
            return UnknownEvent(ev=ev, data={k: v for k, v in obj.items() if k != "ev"})
        return cast(Event, cls._read(r))  # EVENT_TYPES holds Event classes only
    if "ok" in obj:
        if "id" not in obj or (obj["id"] is not None and _id(obj) is None):
            raise ProtocolError(f"a reply's id must be null or an integer from 1 to {MAX_ID}")
        r = _Reader(obj, _id(obj))
        ok = r.bool_("ok")
        if not ok:
            return ErrorReply._read(r)
        cls = REPLY_TYPES[expect] if expect is not None else _guess_reply(obj)
        return cast(Reply, cls._read(r))  # REPLY_TYPES holds Reply classes only
    raise ProtocolError("neither a reply nor an event", ErrorCode.BAD_ARG, _id(obj))
