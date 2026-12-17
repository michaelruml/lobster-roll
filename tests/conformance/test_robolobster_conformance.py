"""Robolobster protocol conformance (protocol/SPEC.md, v1.0), run against any device.

The target is the URL in `ROBOLOBSTER_URL`:

- `loop://sim` (the default; any `loop://` URL): a fresh in-process `SimRobolobster` per test, on a
  `VirtualClock`. Device time moves only when the suite moves it, so a 20 mm move costs no real time.
- anything else, opened with `SerialTransport`: `socket://localhost:5555` for
  `python -m lobster_roll.sim --tcp 5555` or the firmware in QEMU, `rfc2217://...` for Wokwi, or the
  real device's port. These run in real time, with short moves and generous timeouts.

    ROBOLOBSTER_URL=socket://localhost:5555 python -m unittest discover -s tests -p "test_*conformance*.py"

The suite speaks NDJSON itself instead of going through `RobolobsterClient`, so it can send what a
good host never would: unreadable lines, unknown fields, silence during a motion. Every line the
device sends is checked against `protocol/schema/` and the 512-byte line limit. One test at the end
runs `RobolobsterClient` itself over the same URL.

Every test starts from a known state: `hello`, an e-stop and `reset` if the device is not idle, the
default settings of SPEC §5.12 with `pitch_mm` unset, and `zero`. On a device that outlives the test
(anything but `loop://`) the settings found are written back afterwards, and `calib` is written only
on a simulator, so the suite can run against a calibrated unit. Limits are read from `hello`, not
assumed.

Simulator only (they skip elsewhere): a restart (`boot`), the time limit and a DTR drop, which need
the test to reach into the device. The `"unverified"` tests run on `loop://` and against a target that
reports `"unverified"` (`python -m lobster_roll.sim --tcp 5555 --unverified`); on such a target every
other test skips.

The device rounds every distance to whole drive steps (SPEC §5.2), so distances are compared within
`MM_TOL` and times (`eta_ms`) within 1 % or 20 ms.
"""

from __future__ import annotations

import json
import math
import os
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from lobster_roll import DEVICE_NAME
from lobster_roll.device import protocol as p
from lobster_roll.device.client import RobolobsterClient
from lobster_roll.device.clock import Clock, RealClock, VirtualClock
from lobster_roll.device.transport import LoopbackTransport, SerialTransport, Transport
from lobster_roll.sim.robolobster import HW as SIM_HW
from lobster_roll.sim.robolobster import SimRobolobster

URL = os.environ.get("ROBOLOBSTER_URL", "loop://sim")
SIMULATED = URL.startswith("loop://")  # an in-process simulator on a VirtualClock
SCHEMA_DIR = Path(__file__).resolve().parents[2] / "protocol" / "schema"

CLIENT = "Lobster Roll conformance"
CAPS_V1 = ("status", "move", "raw", "advance", "stop", "estop", "reset", "tension", "zero", "config", "ping")
# SPEC §5.12. Every test starts from these; pitch_mm is unset as after a fresh flash.
DEFAULTS: dict[str, p.ConfigValue] = {
    "pitch_mm": None,
    "cruise_mm_s": 6.0,
    "accel_mm_s2": 20.0,
    "backlash_mm": 0.5,
    "pretension_mm": 0.1,
    "lead_pct": 0.3,
}
SETTINGS = tuple(DEFAULTS)  # every setting but calib, which is written only on a simulator
KEEPALIVE_LAPSE_S = 1.5  # SPEC §9
RAW_CAP_MM = 10.0  # SPEC §5.3

MM_TOL = 0.02  # mm: whole drive steps (about 0.01 mm) and the 0.001 mm the device reports to
PING_S = 0.25  # the suite's keep-alive during motion (SPEC §9: a line at least every 500 ms)
STEP_S = 0.05  # device seconds per step when the suite moves a VirtualClock
REPLY_S = 2.0 if SIMULATED else 5.0  # real seconds to wait for a reply (SPEC §9, host side: 2 s)
SLACK_S = 0.5 if SIMULATED else 3.0  # device seconds an expected event may come late

Msg = dict[str, Any]


# --- Schemas ------------------------------------------------------------------------------------


def _load_schemas() -> dict[str, Msg]:
    return {
        kind: json.loads((SCHEMA_DIR / f"{kind}.schema.json").read_text(encoding="utf-8"))
        for kind in ("request", "reply", "event")
    }


SCHEMAS = _load_schemas()
REGISTRY: Registry = Registry().with_resources(
    (schema["$id"], Resource.from_contents(schema)) for schema in SCHEMAS.values()
)
REPLY_SCHEMA = Draft202012Validator(SCHEMAS["reply"], registry=REGISTRY)
EVENT_SCHEMA = Draft202012Validator(SCHEMAS["event"], registry=REGISTRY)


def _success_schema(cmd: str) -> Draft202012Validator:
    """A success reply to `cmd`: $defs/success together with $defs/<cmd> (reply.schema.json)."""
    base = SCHEMAS["reply"]["$id"]
    schema = {"allOf": [{"$ref": f"{base}#/$defs/success"}, {"$ref": f"{base}#/$defs/{cmd}"}]}
    return Draft202012Validator(schema, registry=REGISTRY)


SUCCESS_SCHEMAS = {cmd: _success_schema(cmd) for cmd in p.REQUEST_TYPES}


# --- Motion profiles (SPEC §5.2) ------------------------------------------------------------------


def profile_s(mm: float, speed: float, accel: float) -> float:
    """Seconds a trapezoidal profile takes over `mm` (a triangle when it never reaches `speed`)."""
    mm = abs(mm)
    if mm >= speed * speed / accel:
        return mm / speed + speed / accel
    return 2 * math.sqrt(mm / accel)


def eta_ms(mm: float, *, speed: float = 6.0, accel: float = 20.0, backlash: float = 0.5, raw: bool = False) -> float:
    """A move's eta: a reverse move overshoots by max(2 x backlash, 1 mm) and comes forward again."""
    if mm >= 0 or raw:
        return profile_s(mm, speed, accel) * 1000
    overshoot = max(2 * backlash, 1.0)
    return (profile_s(abs(mm) + overshoot, speed, accel) + profile_s(overshoot, speed, accel)) * 1000


# --- The wire -----------------------------------------------------------------------------------


class Wire:
    """The suite's end of the link: raw NDJSON requests, and every line the device sends, checked.

    With a `clock` (a VirtualClock) device time moves only in `elapse`, `wait_event` and `track`;
    `sync` then brings the in-process simulator up to the clock without sending it a line. Without
    one, time is real.
    """

    def __init__(
        self, transport: Transport, clock: VirtualClock | None = None, sync: Callable[[], object] | None = None
    ):
        self.transport = transport
        self.clock = clock
        self.sync = sync
        self.events: list[Msg] = []  # events received and not yet taken by wait_event
        self.log: list[Msg] = []  # every event received, in order
        self.null_replies: list[Msg] = []  # replies with "id": null
        self.arrivals: list[int] = []  # reply ids in the order they came
        self.problems: list[str] = []  # lines that break the protocol
        self._next_id = 1
        self._cmds: dict[int, str] = {}  # requests not answered yet: id -> cmd
        self._replies: dict[int, Msg] = {}
        self._forget: set[int] = set()  # keep-alive pings whose replies nobody waits for
        self._last_write = time.monotonic()

    def close(self) -> None:
        self.transport.close()

    # --- Sending ---

    def write(self, line: bytes) -> None:
        """Send bytes as one line (a missing "\\n" is added), whatever they hold."""
        self.transport.write_line(line)
        self._last_write = time.monotonic()

    def send_obj(self, obj: Msg, end: bytes = b"") -> int:
        """Send one JSON object; `end` goes just before the "\\n" (a "\\r", say). Returns its id."""
        req_id = obj["id"]
        cmd = obj.get("cmd")
        self._cmds[req_id] = cmd if isinstance(cmd, str) else ""
        self.write(json.dumps(obj, separators=(",", ":")).encode() + end)
        return req_id

    def send(self, cmd: str, *, req_id: int | None = None, **args: Any) -> int:
        if req_id is None:
            req_id = self.take_id()
        return self.send_obj({"id": req_id, "cmd": cmd, **args})

    def take_id(self) -> int:
        req_id = self._next_id
        self._next_id += 1
        return req_id

    def request(self, cmd: str, **args: Any) -> Msg:
        return self.reply(self.send(cmd, **args))

    def ok(self, cmd: str, **args: Any) -> Msg:
        reply = self.request(cmd, **args)
        if reply.get("ok") is not True:
            raise AssertionError(f"{cmd} {args}: refused with {reply.get('err')} ({reply.get('msg')})")
        return reply

    def err(self, cmd: str, **args: Any) -> str:
        """The error code the device answers this request with."""
        reply = self.request(cmd, **args)
        if reply.get("ok") is not False:
            raise AssertionError(f"{cmd} {args}: expected an error, got {reply}")
        return reply["err"]

    # --- Receiving ---

    def reply(self, req_id: int) -> Msg:
        deadline = time.monotonic() + REPLY_S
        while req_id not in self._replies:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AssertionError(f"no reply to request {req_id} within {REPLY_S:g} s")
            self._read(min(remaining, 0.1))
        return self._replies.pop(req_id)

    def null_reply(self) -> Msg:
        """The next reply with "id": null (to a line the device could not read)."""
        deadline = time.monotonic() + REPLY_S
        while not self.null_replies:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AssertionError(f"no id-null reply within {REPLY_S:g} s")
            self._read(min(remaining, 0.1))
        return self.null_replies.pop(0)

    def drain(self) -> None:
        """Read every line already sent."""
        while self._read(0.002):
            pass

    def pump(self, seconds: float) -> None:
        """Read whatever arrives within `seconds` of real time."""
        deadline = time.monotonic() + seconds
        while (remaining := deadline - time.monotonic()) > 0:
            self._read(min(remaining, 0.05))

    def ends(self, ref: int) -> list[Msg]:
        """Every done or stopped event received for motion `ref`."""
        return [m for m in self.log if m["ev"] in ("done", "stopped") and m.get("ref") == ref]

    def _read(self, timeout: float) -> bool:
        line = self.transport.read_line(timeout)
        if line is None:
            return False
        if len(line) + 1 > p.MAX_LINE:
            self.problems.append(f"a line over {p.MAX_LINE} bytes: {line[:80]!r}")
            return True
        if not line:
            return True  # an empty line is ignored (SPEC §1)
        try:
            msg = json.loads(line.decode("utf-8"))
        except ValueError:
            self.problems.append(f"not JSON: {line[:120]!r}")
            return True
        if not isinstance(msg, dict):
            self.problems.append(f"not a JSON object: {line[:120]!r}")
        elif "ev" in msg:
            self._check(EVENT_SCHEMA, msg)
            self.events.append(msg)
            self.log.append(msg)
        elif "ok" in msg:
            self._reply(msg)
        else:
            self.problems.append(f"neither a reply nor an event: {msg}")
        return True

    def _reply(self, msg: Msg) -> None:
        req_id = msg.get("id")
        self._check(REPLY_SCHEMA, msg)
        if req_id is None:
            self.null_replies.append(msg)
            return
        if not isinstance(req_id, int) or isinstance(req_id, bool) or req_id not in self._cmds:
            self.problems.append(f"a reply to no request waiting: {msg}")
            return
        cmd = self._cmds.pop(req_id)
        if msg.get("ok") is True and cmd in SUCCESS_SCHEMAS:
            self._check(SUCCESS_SCHEMAS[cmd], msg)
        self.arrivals.append(req_id)
        if req_id in self._forget:
            self._forget.discard(req_id)
        else:
            self._replies[req_id] = msg

    def _check(self, validator: Draft202012Validator, msg: Msg) -> None:
        for error in validator.iter_errors(msg):
            self.problems.append(f"{msg}: {error.message}")

    # --- Time ---

    def elapse(self, seconds: float, keepalive: bool = True) -> None:
        """Let `seconds` of device time pass, with a `ping` every PING_S unless `keepalive` is False."""
        if self.clock is not None:
            left = seconds
            while left > 1e-9:
                step = min(STEP_S, left)
                self.clock.advance(step)
                left -= step
                self._tick(keepalive)
            return
        deadline = time.monotonic() + seconds
        while (remaining := deadline - time.monotonic()) > 0:
            if keepalive:
                self._keep_alive()
            self._read(min(remaining, 0.05))

    def wait_event(self, ev: str, *, within: float, keepalive: bool = True, **fields: Any) -> Msg:
        """The first event `ev` with these field values, letting up to `within` + SLACK_S device seconds pass."""

        def take() -> Msg | None:
            for m in self.events:
                if m["ev"] == ev and all(m.get(k) == v for k, v in fields.items()):
                    self.events.remove(m)
                    return m
            return None

        self.drain()
        budget = within + SLACK_S
        if self.clock is not None:
            spent = 0.0
            while (found := take()) is None and spent < budget:
                self.clock.advance(STEP_S)
                spent += STEP_S
                self._tick(keepalive)
        else:
            deadline = time.monotonic() + budget
            while (found := take()) is None and time.monotonic() < deadline:
                if keepalive:
                    self._keep_alive()
                self._read(0.05)
        if found is None:
            self.pump(0.2)
            found = take()
        if found is None:
            raise AssertionError(f"no {ev} event {fields} within {budget:g} s; events waiting: {self.events}")
        return found

    def track(self, ref: int, within: float) -> tuple[Msg, list[Msg]]:
        """Poll `status` until motion `ref` ends: its done or stopped event and every status reply."""
        statuses: list[Msg] = []
        budget = within + SLACK_S
        start = time.monotonic() if self.clock is None else self.clock.now()
        while True:
            self.drain()
            ended = next((m for m in self.events if m["ev"] in ("done", "stopped") and m.get("ref") == ref), None)
            if ended is not None:
                self.events.remove(ended)
                return ended, statuses
            if self.clock is not None:
                if self.clock.now() - start > budget:
                    break
                self.clock.advance(STEP_S)
            else:
                if time.monotonic() - start > budget:
                    break
                time.sleep(0.02)
            statuses.append(self.ok("status"))  # a line: it keeps the motion alive too
        raise AssertionError(f"motion {ref} did not end within {budget:g} s")

    def _tick(self, keepalive: bool) -> None:
        """After the VirtualClock moved: let the simulator catch up and read what it sent."""
        if keepalive:
            self.ok("ping")  # the device handles everything due before it answers
            return
        if self.sync is not None:
            self.sync()
        self.drain()

    def _keep_alive(self) -> None:
        if time.monotonic() - self._last_write >= PING_S:
            self._forget.add(self.send("ping"))


def open_target(**sim_kwargs: Any) -> tuple[Wire, SimRobolobster | None]:
    """A link to the device under test; on loop:// a new simulator (built with `sim_kwargs`) as well."""
    if SIMULATED:
        clock = VirtualClock()
        host, sim = SimRobolobster.loopback(clock, **sim_kwargs)
        return Wire(host, clock, sync=sim.film_offset_mm), sim
    transport = SerialTransport(URL)
    transport.open()
    return Wire(transport), None


# --- The test base --------------------------------------------------------------------------------


class DeviceTestCase(unittest.TestCase):
    """Opens the target and brings it to a known state; see the module doc."""

    sim_kwargs: dict[str, Any] = {}
    unverified_target = False  # the tests need a device that reports "unverified"

    def setUp(self) -> None:
        self.wire, self.sim = open_target(**self.sim_kwargs)
        self.addCleanup(self._close)
        self.info = self.wire.ok("hello", proto=p.PROTOCOL, client=CLIENT)
        self.limits: Msg = self.info["limits"]
        self.simulator = self.sim is not None or self.info["hw"] == SIM_HW
        if ("unverified" in self.info["caps"]) != self.unverified_target:
            self.skipTest("the target reports unverified" if not self.unverified_target else "the target is verified")
        self.idle()
        if self.sim is None:  # a device that outlives the test gets its settings back
            found = {key: self.wire.ok("config.get", key=key)["value"] for key in SETTINGS}
            self.addCleanup(self._restore, found)
        for key, value in DEFAULTS.items():
            self.wire.ok("config.set", key=key, value=value)
        self.wire.ok("zero")
        self.wire.drain()
        self.connect_events = list(self.wire.log)  # what came before the test proper (boot, estop, ...)
        self.wire.log.clear()
        self.wire.events.clear()

    def tearDown(self) -> None:
        self.assertEqual([], self.wire.problems, "the device sent lines that break the protocol")

    def _close(self) -> None:
        self.wire.close()
        if self.sim is not None:
            self.sim.close()

    def _restore(self, found: dict[str, p.ConfigValue]) -> None:
        self.idle()
        for key, value in found.items():
            self.wire.ok("config.set", key=key, value=value)

    def idle(self) -> None:
        """Bring the device to IDLE: an e-stop ends a running motion, `reset` clears ESTOP and FAULT."""
        state = self.wire.ok("status")["state"]
        if state in ("MOVING", "STOPPING"):
            self.wire.ok("estop")
        if state != "IDLE":
            self.wire.ok("reset")

    # --- Helpers ---

    def start(self, cmd: str = "move", **args: Any) -> tuple[int, Msg]:
        """Start a motion; returns its id and the device's reply."""
        ref = self.wire.send(cmd, **args)
        reply = self.wire.reply(ref)
        self.assertIs(True, reply["ok"], f"{cmd} {args} refused: {reply}")
        self.assertEqual("MOVING", reply["state"])
        return ref, reply

    def finish(self, ref: int, reply: Msg) -> Msg:
        """Wait for motion `ref` to run to the end; returns its done event."""
        return self.wire.wait_event("done", ref=ref, within=reply["eta_ms"] / 1000)

    def move(self, mm: float) -> Msg:
        """A whole move, start to done."""
        ref, reply = self.start("move", mm=mm)
        return self.finish(ref, reply)

    def stop_and_wait(self, ref: int) -> Msg:
        self.assertEqual("STOPPING", self.wire.ok("stop")["state"])
        return self.wire.wait_event("stopped", ref=ref, within=1.0)

    def status(self, state: str | None = None, drive: str | None = None) -> Msg:
        st = self.wire.ok("status")
        if state is not None:
            self.assertEqual(state, st["state"], st)
        if drive is not None:
            self.assertEqual(drive, st["drive"], st)
        return st

    def assertMm(self, expected: float, actual: float, msg: str | None = None) -> None:
        self.assertAlmostEqual(expected, actual, delta=MM_TOL, msg=msg)

    def assertEta(self, expected_ms: float, reply: Msg) -> None:
        self.assertIsInstance(reply["eta_ms"], int)
        self.assertAlmostEqual(expected_ms, reply["eta_ms"], delta=max(20.0, expected_ms * 0.01))

    def assertOneEnd(self, ref: int) -> None:
        """SPEC §6: every accepted motion ends with exactly one done or stopped."""
        self.wire.elapse(0.3)
        self.assertEqual(1, len(self.wire.ends(ref)), self.wire.ends(ref))

    def assertRefused(self, code: str, requests: list[tuple[str, Msg]]) -> None:
        for cmd, args in requests:
            with self.subTest(cmd=cmd, args=args, expect=code):
                self.assertEqual(code, self.wire.err(cmd, **args))


# --- Framing and malformed input (SPEC §1, §2) ----------------------------------------------------


def ping_args(size: int, req_id: int) -> Msg:
    """`pad` for a ping whose line is exactly `size` bytes, "\\n" included."""
    base = json.dumps({"id": req_id, "cmd": "ping", "pad": ""}, separators=(",", ":"))
    return {"pad": "x" * (size - 1 - len(base))}


class FramingTest(DeviceTestCase):
    def test_replies_echo_the_id_in_the_order_received(self):
        ids = [7, p.MAX_ID, 3, 42, 11]
        self.wire.send("ping", req_id=ids[0])
        self.wire.send("status", req_id=ids[1])
        self.wire.send("config.get", req_id=ids[2], key="backlash_mm")
        self.wire.send("ping", req_id=ids[3])
        self.wire.send("hello", req_id=ids[4], proto=p.PROTOCOL, client=CLIENT)
        replies = [self.wire.reply(i) for i in ids]
        self.assertEqual(ids, self.wire.arrivals[-len(ids) :])
        self.assertEqual(ids, [r["id"] for r in replies])
        self.assertTrue(all(r["ok"] for r in replies))

    def test_a_512_byte_line_is_read_and_a_longer_one_is_line_too_long(self):
        req_id = self.wire.take_id()
        self.assertTrue(self.wire.ok("ping", req_id=req_id, **ping_args(512, req_id))["pong"])

        for size in (513, 2000):
            with self.subTest(size=size):
                req_id = self.wire.take_id()
                line = json.dumps({"id": req_id, "cmd": "ping", **ping_args(size, req_id)}, separators=(",", ":"))
                self.assertEqual(size, len(line) + 1)
                self.wire.write(line.encode())
                reply = self.wire.null_reply()
                self.assertEqual("LINE_TOO_LONG", reply["err"])
                self.assertIsNone(reply["id"])
                self.assertIs(False, reply["ok"])
                # resynchronised on the next "\n": the next request is read normally
                self.assertTrue(self.wire.ok("ping")["pong"])
                self.assertEqual([], self.wire.null_replies, "one LINE_TOO_LONG per discarded line")

    def test_an_unreadable_line_gets_bad_arg_with_a_null_id(self):
        lines = [
            b"not json",
            b"\xff\xfe{}",  # not UTF-8
            b'{"id":1,"cmd":"ping"',  # cut short
            b"[1,2,3]",
            b"42",
            b'"ping"',
            b"null",
            b"{}",
            b'{"cmd":"ping"}',
            b'{"id":null,"cmd":"ping"}',
            b'{"id":"5","cmd":"ping"}',
            b'{"id":5.5,"cmd":"ping"}',
            b'{"id":true,"cmd":"ping"}',
        ]
        for line in lines:
            with self.subTest(line=line):
                self.wire.write(line)
                reply = self.wire.null_reply()
                self.assertEqual("BAD_ARG", reply["err"])
                self.assertIsNone(reply["id"])
        self.assertTrue(self.wire.ok("ping")["pong"])
        self.assertEqual([], self.wire.null_replies)

    def test_an_id_without_a_string_cmd_gets_bad_arg_with_that_id(self):
        take = self.wire.take_id
        for obj in ({"id": take()}, {"id": take(), "cmd": 5}, {"id": take(), "cmd": None}):
            with self.subTest(obj=obj):
                reply = self.wire.reply(self.wire.send_obj(obj))
                self.assertEqual((False, "BAD_ARG", obj["id"]), (reply["ok"], reply["err"], reply["id"]))

    def test_an_unknown_command_gets_unknown_cmd(self):
        for cmd in ("home", "HELLO", "config", "move.raw", ""):
            with self.subTest(cmd=cmd):
                self.assertEqual("UNKNOWN_CMD", self.wire.err(cmd))

    def test_a_cr_before_the_newline_is_removed_and_empty_lines_are_ignored(self):
        req_id = self.wire.send_obj({"id": self.wire.take_id(), "cmd": "ping"}, end=b"\r")
        self.assertTrue(self.wire.reply(req_id)["pong"])
        self.wire.write(b"")
        self.wire.write(b"")
        self.wire.pump(0.2)
        self.assertEqual([], self.wire.null_replies, "an empty line is not answered")
        self.assertTrue(self.wire.ok("ping")["pong"])

    def test_bad_arguments_get_bad_arg_and_change_nothing(self):
        max_speed = self.limits["max_speed_mm_s"]
        max_tension = self.limits["max_tension_mm"]
        lo, hi = self.limits["pitch_mm"]
        bad = [
            ("move", {}),
            ("move", {"mm": "10"}),
            ("move", {"mm": None}),
            ("move", {"mm": True}),
            ("move", {"mm": 1.0, "speed_mm_s": 0}),
            ("move", {"mm": 1.0, "speed_mm_s": -2.0}),
            ("move", {"mm": 1.0, "speed_mm_s": "fast"}),
            ("move", {"mm": 1.0, "raw": "yes"}),
            ("move", {"mm": 1.0, "raw": 1}),
            ("advance", {"frames": 0}),
            ("advance", {"frames": -1}),
            ("advance", {"frames": 1.5}),
            ("advance", {"frames": "2"}),
            ("tension", {"mm": 0}),
            ("tension", {"mm": -1.0}),
            ("tension", {"mm": "1"}),
            ("config.get", {}),
            ("config.get", {"key": "speed"}),
            ("config.get", {"key": 5}),
            ("config.set", {"key": "lead_pct"}),
            ("config.set", {"key": "speed", "value": 1.0}),
            ("config.set", {"key": "backlash_mm", "value": 6.0}),
            ("config.set", {"key": "backlash_mm", "value": -0.1}),
            ("config.set", {"key": "backlash_mm", "value": None}),
            ("config.set", {"key": "accel_mm_s2", "value": 0}),
            ("config.set", {"key": "accel_mm_s2", "value": 51.0}),
            ("config.set", {"key": "lead_pct", "value": 2.5}),
            ("config.set", {"key": "cruise_mm_s", "value": 0}),
            ("config.set", {"key": "cruise_mm_s", "value": "6"}),
            ("config.set", {"key": "cruise_mm_s", "value": max_speed + 1}),  # a setting is never clamped
            ("config.set", {"key": "pretension_mm", "value": max_tension + 0.5}),
            ("config.set", {"key": "pretension_mm", "value": -0.1}),
            ("config.set", {"key": "pitch_mm", "value": lo - 1}),
            ("config.set", {"key": "pitch_mm", "value": hi + 1}),
            ("config.set", {"key": "pitch_mm", "value": "38"}),
            ("config.set", {"key": "calib", "value": 12}),
            ("config.set", {"key": "calib", "value": "x" * 401}),
            ("hello", {"proto": "1", "client": CLIENT}),
            ("hello", {"proto": "1.0.0", "client": CLIENT}),
            ("hello", {"client": CLIENT}),
            ("hello", {"proto": p.PROTOCOL}),
            ("hello", {"proto": p.PROTOCOL, "client": "x" * 65}),
        ]
        self.assertRefused("BAD_ARG", bad)
        self.status("IDLE", "off")
        for key, value in DEFAULTS.items():
            self.assertEqual(value, self.wire.ok("config.get", key=key)["value"], key)
        self.wire.elapse(0.2)
        self.assertEqual([], self.wire.log, "a refused request started nothing")

    def test_unknown_fields_are_ignored(self):
        hello = self.wire.ok("hello", proto=p.PROTOCOL, client=CLIENT, colour="red", extra={"a": [1, 2]})
        self.assertEqual(DEVICE_NAME, hello["device"])
        self.assertEqual("IDLE", self.wire.ok("status", verbose=True)["state"])
        self.assertTrue(self.wire.ok("ping", seq=3)["pong"])
        self.assertEqual(0.5, self.wire.ok("config.get", key="backlash_mm", unit="mm")["value"])
        ref, reply = self.start("move", mm=1.0, why="a test", crc=None)
        self.assertMm(1.0, reply["moved_mm"])
        self.assertMm(1.0, self.finish(ref, reply)["pos_mm"])


# --- Handshake and versions (SPEC §3, §4) ---------------------------------------------------------


class HandshakeTest(DeviceTestCase):
    def test_hello_says_who_the_device_is(self):
        info = self.info
        self.assertEqual(DEVICE_NAME, info["device"])
        self.assertTrue(p.is_compatible(info["proto"]), info["proto"])
        self.assertRegex(info["fw"], r"^\d+\.\d+\.\d+([-+].+)?$")
        self.assertTrue(info["hw"])
        self.assertTrue(info["serial"])
        self.assertIsInstance(info["calibrated"], bool)
        for cap in CAPS_V1:
            self.assertIn(cap, info["caps"])
        self.assertNotIn("hello", info["caps"], "hello is always available and not listed")
        limits = self.limits
        for key in ("max_move_mm", "max_speed_mm_s", "max_tension_mm"):
            self.assertGreater(limits[key], 0, key)
        lo, hi = limits["pitch_mm"]
        self.assertLess(lo, hi)

    def test_a_newer_minor_version_is_accepted(self):
        major = p.PROTOCOL_VERSION[0]
        for proto in (f"{major}.0", f"{major}.7", f"{major}.12"):
            with self.subTest(proto=proto):
                reply = self.wire.ok("hello", proto=proto, client=CLIENT)
                self.assertTrue(p.is_compatible(reply["proto"]))
        self.status("IDLE")

    def test_a_different_major_version_gets_proto_version(self):
        major = p.PROTOCOL_VERSION[0]
        for proto in (f"{major + 1}.0", f"{major + 9}.3", f"{major - 1}.9"):
            with self.subTest(proto=proto):
                reply = self.wire.request("hello", proto=proto, client=CLIENT)
                self.assertEqual((False, "PROTO_VERSION"), (reply["ok"], reply["err"]))
                self.assertEqual(self.info["proto"], reply["proto"], "the reply adds the device's version")
        self.status("IDLE")
        self.assertEqual(DEVICE_NAME, self.wire.ok("hello", proto=p.PROTOCOL, client=CLIENT)["device"])


# --- Commands (SPEC §5, §6, §8) -------------------------------------------------------------------


class CommandTest(DeviceTestCase):
    def test_status_when_idle(self):
        st = self.status("IDLE", "off")
        self.assertEqual(0.0, st["pos_mm"])
        self.assertIs(True, st["zeroed"])
        self.assertIsNone(st["fault"])
        self.assertEqual(self.info["calibrated"], st["calibrated"])
        self.wire.elapse(0.4, keepalive=False)
        later = self.status("IDLE")
        self.assertGreaterEqual(later["uptime_ms"] - st["uptime_ms"], 300)

    def test_idle_needs_no_keepalive(self):
        self.wire.elapse(KEEPALIVE_LAPSE_S + 1.0, keepalive=False)
        st = self.status("IDLE", "off")
        self.assertIsNone(st["fault"])
        self.assertEqual([], self.wire.log)

    def test_ping(self):
        self.assertIs(True, self.wire.ok("ping")["pong"])

    def test_move_forward_runs_to_done(self):
        ref, reply = self.start("move", mm=3.0)
        self.assertMm(3.0, reply["moved_mm"])
        self.assertEta(eta_ms(3.0), reply)
        st = self.status("MOVING", "on")
        self.assertIsNone(st["fault"])
        done = self.finish(ref, reply)
        self.assertEqual(reply["moved_mm"], done["moved_mm"], "done reports the move the reply promised")
        self.assertMm(3.0, done["pos_mm"])
        st = self.status("IDLE", "off")
        self.assertEqual(done["pos_mm"], st["pos_mm"])
        self.assertOneEnd(ref)

    def test_a_zero_move_is_done_at_once(self):
        ref = self.wire.send("move", mm=0)
        reply = self.wire.reply(ref)
        self.assertIs(True, reply["ok"])
        self.assertEqual(0.0, reply["moved_mm"])
        done = self.wire.wait_event("done", ref=ref, within=0.0)
        self.assertEqual((0.0, 0.0), (done["moved_mm"], done["pos_mm"]))
        self.status("IDLE", "off")
        self.assertOneEnd(ref)

    def test_a_speed_above_the_limit_is_clamped_not_refused(self):
        max_speed = self.limits["max_speed_mm_s"]
        ref, reply = self.start("move", mm=4.0, speed_mm_s=max_speed * 10)
        self.assertEta(eta_ms(4.0, speed=max_speed), reply)
        self.finish(ref, reply)
        ref, reply = self.start("move", mm=2.0, speed_mm_s=3.0)
        self.assertEta(eta_ms(2.0, speed=3.0), reply)
        self.assertMm(6.0, self.finish(ref, reply)["pos_mm"])

    def test_a_reverse_move_overshoots_and_finishes_forward(self):
        for backlash, mm in ((0.5, -3.0), (1.5, -2.0)):
            with self.subTest(backlash=backlash, mm=mm):
                self.wire.ok("config.set", key="backlash_mm", value=backlash)
                self.wire.ok("zero")
                overshoot = max(2 * backlash, 1.0)
                ref, reply = self.start("move", mm=mm)
                self.assertMm(mm, reply["moved_mm"], "moved_mm is the net move")
                self.assertEta(eta_ms(mm, backlash=backlash), reply)  # includes the overshoot and the finish
                end, statuses = self.wire.track(ref, reply["eta_ms"] / 1000)
                deepest = min(s["pos_mm"] for s in statuses)
                self.assertLess(deepest, mm - overshoot / 2, "the move ran past the target in reverse")
                self.assertGreaterEqual(deepest, mm - overshoot - MM_TOL)
                for st in statuses:
                    if st["state"] == "MOVING":
                        self.assertEqual("on", st["drive"])
                self.assertEqual("done", end["ev"])
                self.assertMm(mm, end["moved_mm"])
                self.assertMm(mm, end["pos_mm"])
                self.assertMm(mm, self.status("IDLE", "off")["pos_mm"])

    def test_a_raw_move_has_no_overshoot_and_stores_nothing(self):
        ref, reply = self.start("move", mm=-3.0, raw=True)
        self.assertMm(-3.0, reply["moved_mm"])
        self.assertEta(eta_ms(-3.0, raw=True), reply)
        end, statuses = self.wire.track(ref, reply["eta_ms"] / 1000)
        self.assertGreaterEqual(min(s["pos_mm"] for s in statuses), -3.0 - MM_TOL, "a raw move does not overshoot")
        self.assertMm(-3.0, end["moved_mm"])
        self.assertEqual(0.5, self.wire.ok("config.get", key="backlash_mm")["value"])
        self.assertEqual(0.1, self.wire.ok("config.get", key="pretension_mm")["value"])

        # the next ordinary reverse move follows the normal rules again
        ref, reply = self.start("move", mm=-2.0)
        self.assertEta(eta_ms(-2.0), reply)
        end, statuses = self.wire.track(ref, reply["eta_ms"] / 1000)
        self.assertLess(min(s["pos_mm"] for s in statuses), -3.0 - 2.0 - 0.5)
        self.assertMm(-5.0, end["pos_mm"])

    def test_the_raw_move_cap(self):
        over = RAW_CAP_MM + 0.5
        self.assertRefused("LIMIT", [("move", {"mm": over, "raw": True}), ("move", {"mm": -over, "raw": True})])
        ref, reply = self.start("move", mm=RAW_CAP_MM, raw=True)
        self.assertMm(RAW_CAP_MM, reply["moved_mm"])
        self.assertEqual("stop", self.stop_and_wait(ref)["reason"])

    def test_the_move_cap(self):
        cap = self.limits["max_move_mm"]
        self.assertRefused("LIMIT", [("move", {"mm": cap + 0.5}), ("move", {"mm": -cap - 0.5})])
        for mm in (cap, -cap):  # the reverse overshoot does not count against the cap
            with self.subTest(mm=mm):
                ref, reply = self.start("move", mm=mm)
                self.assertMm(mm, reply["moved_mm"])
                self.assertEqual("stop", self.stop_and_wait(ref)["reason"])
                self.status("IDLE", "off")

    def test_advance(self):
        self.assertEqual("NOT_CONFIGURED", self.wire.err("advance"), "pitch_mm is not set")
        lo, hi = self.limits["pitch_mm"]
        pitch = float(lo)
        self.assertEqual(pitch, self.wire.ok("config.set", key="pitch_mm", value=pitch)["value"])
        ref, reply = self.start("advance")  # one frame by default
        self.assertMm(pitch, reply["moved_mm"])
        self.assertEta(eta_ms(pitch), reply)
        self.assertMm(pitch, self.finish(ref, reply)["pos_mm"])

        ref, reply = self.start("advance", frames=2)
        self.assertMm(2 * pitch, reply["moved_mm"])
        self.stop_and_wait(ref)

        cap = self.limits["max_move_mm"]
        self.assertRefused("LIMIT", [("advance", {"frames": math.floor(cap / pitch) + 1})])
        self.wire.ok("config.set", key="pitch_mm", value=float(hi))
        self.assertRefused("LIMIT", [("advance", {"frames": math.floor(cap / hi) + 1})])

    def test_stop_ramps_down_and_ends_with_stopped(self):
        self.wire.ok("config.set", key="accel_mm_s2", value=5.0)  # a ramp long enough to see STOPPING
        ref, reply = self.start("move", mm=20.0)
        self.wire.elapse(1.0)
        self.assertEqual("STOPPING", self.wire.ok("stop")["state"])
        self.status("STOPPING", "on")
        self.assertEqual("STOPPING", self.wire.ok("stop")["state"], "stop while STOPPING changes nothing")
        stopped = self.wire.wait_event("stopped", ref=ref, within=2.0)
        self.assertEqual("stop", stopped["reason"])
        self.assertGreater(stopped["moved_mm"], 0.0)
        self.assertLess(stopped["moved_mm"], 20.0)
        self.assertEqual(stopped["moved_mm"], stopped["pos_mm"])
        st = self.status("IDLE", "off")
        self.assertEqual(stopped["pos_mm"], st["pos_mm"])
        self.assertOneEnd(ref)

    def test_stop_when_idle_changes_nothing(self):
        self.assertEqual("IDLE", self.wire.ok("stop")["state"])
        self.wire.elapse(0.2)
        self.assertEqual([], self.wire.log)

    def test_estop_latches_until_reset(self):
        self.move(2.0)
        ref, _ = self.start("move", mm=20.0)
        self.wire.elapse(0.5)
        self.assertEqual("ESTOP", self.wire.ok("estop")["state"])
        estop = self.wire.wait_event("estop", within=0.1)
        stopped = self.wire.wait_event("stopped", ref=ref, within=0.1)
        self.assertEqual("estop", stopped["reason"])
        self.assertLess(self.wire.log.index(estop), self.wire.log.index(stopped), "stopped comes after estop")
        self.assertMm(estop["pos_mm"], stopped["pos_mm"])
        self.assertGreater(stopped["moved_mm"], 0.0)
        self.assertLess(stopped["moved_mm"], 20.0)
        self.assertMm(2.0 + stopped["moved_mm"], stopped["pos_mm"])

        st = self.status("ESTOP", "off")
        self.assertIsNone(st["fault"])
        self.assertRefused("ESTOP", [("move", {"mm": 1.0}), ("advance", {}), ("tension", {}), ("zero", {})])
        self.assertEqual("ESTOP", self.wire.ok("stop")["state"])
        self.assertEqual("ESTOP", self.wire.ok("estop")["state"])
        self.wire.wait_event("estop", within=0.1)
        self.wire.ok("config.set", key="backlash_mm", value=0.5)
        self.wire.ok("hello", proto=p.PROTOCOL, client=CLIENT)
        self.status("ESTOP", "off")
        self.wire.elapse(KEEPALIVE_LAPSE_S + 0.5, keepalive=False)  # a latched e-stop does not time out
        self.status("ESTOP", "off")

        reset = self.wire.ok("reset")
        self.assertEqual(("IDLE", 0.0), (reset["state"], reset["pos_mm"]))
        st = self.status("IDLE", "off")
        self.assertEqual((0.0, False, None), (st["pos_mm"], st["zeroed"], st["fault"]))
        self.assertMm(1.0, self.move(1.0)["pos_mm"])
        self.assertOneEnd(ref)

    def test_estop_when_idle(self):
        self.assertEqual("ESTOP", self.wire.ok("estop")["state"])
        self.assertEqual(0.0, self.wire.wait_event("estop", within=0.1)["pos_mm"])
        self.wire.elapse(0.2)
        self.assertEqual([], [m for m in self.wire.log if m["ev"] == "stopped"])
        self.status("ESTOP", "off")
        self.assertEqual("IDLE", self.wire.ok("reset")["state"])

    def test_reset_when_idle_changes_nothing(self):
        self.move(2.0)
        reset = self.wire.ok("reset")
        self.assertEqual("IDLE", reset["state"])
        self.assertMm(2.0, reset["pos_mm"])
        st = self.status("IDLE")
        self.assertIs(True, st["zeroed"])
        self.assertMm(2.0, st["pos_mm"])

    def test_zero(self):
        self.move(2.0)
        self.assertMm(2.0, self.status()["pos_mm"])
        self.assertEqual(0.0, self.wire.ok("zero")["pos_mm"])
        st = self.status("IDLE")
        self.assertEqual((0.0, True), (st["pos_mm"], st["zeroed"]))
        self.assertMm(1.0, self.move(1.0)["pos_mm"])

    def test_tension_keeps_the_position(self):
        self.move(1.0)
        cap = self.limits["max_tension_mm"]
        ref, reply = self.start("tension", mm=cap)
        self.assertEqual(0.0, reply["moved_mm"])
        self.assertGreater(reply["eta_ms"], 0)
        done = self.finish(ref, reply)
        self.assertEqual(0.0, done["moved_mm"])
        self.assertMm(1.0, done["pos_mm"])

        ref, reply = self.start("tension")  # pretension_mm by default
        self.assertEqual(0.0, self.finish(ref, reply)["moved_mm"])
        self.assertRefused("LIMIT", [("tension", {"mm": cap + 0.5})])
        self.assertMm(1.0, self.status("IDLE", "off")["pos_mm"])

    def test_config_round_trip(self):
        for key in SETTINGS:
            reply = self.wire.ok("config.get", key=key)
            self.assertEqual((key, DEFAULTS[key]), (reply["key"], reply["value"]))
        lo, hi = self.limits["pitch_mm"]
        values: list[tuple[str, p.ConfigValue]] = [
            ("pitch_mm", 38.0),
            ("pitch_mm", float(lo)),
            ("pitch_mm", float(hi)),
            ("pitch_mm", None),
            ("cruise_mm_s", 5.0),
            ("cruise_mm_s", float(self.limits["max_speed_mm_s"])),
            ("accel_mm_s2", 50.0),
            ("backlash_mm", 0.0),
            ("backlash_mm", 5.0),
            ("pretension_mm", 0.0),
            ("pretension_mm", float(self.limits["max_tension_mm"])),
            ("lead_pct", 0.0),
            ("lead_pct", 2.0),
        ]
        for key, value in values:
            with self.subTest(key=key, value=value):
                reply = self.wire.ok("config.set", key=key, value=value)
                self.assertEqual((key, value), (reply["key"], reply["value"]))
                self.assertEqual(value, self.wire.ok("config.get", key=key)["value"])
        calib = self.wire.ok("config.get", key="calib")["value"]
        self.assertIsInstance(calib, str)
        self.assertLessEqual(len(calib), 400)

    def test_writing_calib_sets_calibrated(self):
        if not self.simulator:
            self.skipTest("writes calib, which would mark a real device calibrated")
        block = self.wire.ok("config.get", key="calib")["value"]
        self.assertEqual(block, self.wire.ok("config.set", key="calib", value=block)["value"])
        self.assertIs(True, self.wire.ok("hello", proto=p.PROTOCOL, client=CLIENT)["calibrated"])
        self.assertIs(True, self.status()["calibrated"])


# --- States and safety (SPEC §9, §10) -------------------------------------------------------------


class StateTest(DeviceTestCase):
    def check_running(self, state: str) -> None:
        """What MOVING and STOPPING accept (SPEC §10.2), without leaving the state."""
        cap = self.limits["max_move_mm"]
        self.wire.ok("hello", proto=p.PROTOCOL, client=CLIENT)
        self.assertTrue(self.wire.ok("ping")["pong"])
        self.wire.ok("config.get", key="backlash_mm")
        self.status(state, "on")
        self.assertRefused(
            "BUSY",
            [
                ("move", {"mm": 1.0}),
                ("move", {"mm": cap + 100}),  # BUSY comes before LIMIT
                ("advance", {}),  # and before NOT_CONFIGURED for a missing pitch
                ("tension", {}),
                ("tension", {"mm": 100.0}),
                ("zero", {}),
                ("config.set", {"key": "backlash_mm", "value": 0.5}),
                ("reset", {}),
            ],
        )
        self.assertRefused(
            "BAD_ARG", [("move", {"mm": "x"}), ("config.set", {"key": "backlash_mm", "value": 9.0})]
        )  # BAD_ARG comes first
        self.status(state, "on")

    def test_moving_and_stopping(self):
        self.wire.ok("config.set", key="accel_mm_s2", value=2.0)  # long ramps: STOPPING lasts in real time
        ref, _ = self.start("move", mm=40.0)
        self.wire.elapse(1.5)
        self.check_running("MOVING")
        self.assertEqual("STOPPING", self.wire.ok("stop")["state"])
        self.check_running("STOPPING")
        stopped = self.wire.wait_event("stopped", ref=ref, within=2.0)
        self.assertEqual("stop", stopped["reason"])
        self.status("IDLE", "off")

    def test_idle(self):
        self.wire.ok("hello", proto=p.PROTOCOL, client=CLIENT)
        self.wire.ok("ping")
        self.wire.ok("config.get", key="lead_pct")
        self.wire.ok("config.set", key="lead_pct", value=0.3)
        self.assertEqual("IDLE", self.wire.ok("stop")["state"])
        self.assertEqual("IDLE", self.wire.ok("reset")["state"])
        self.assertEqual(0.0, self.wire.ok("zero")["pos_mm"])
        self.status("IDLE", "off")

    def test_error_precedence(self):
        cap = self.limits["max_move_mm"]
        self.assertRefused("NOT_CONFIGURED", [("advance", {"frames": 1000})])  # no pitch: no LIMIT to check
        self.wire.ok("estop")
        self.assertRefused(
            "ESTOP", [("move", {"mm": cap + 100}), ("advance", {}), ("tension", {"mm": 100.0})]
        )  # ESTOP comes before LIMIT and the missing pitch
        self.assertRefused("BAD_ARG", [("move", {"mm": "x"}), ("tension", {"mm": 0})])
        self.wire.ok("reset")

    def test_keepalive_lapse_stops_the_motion_and_faults(self):
        ref, _ = self.start("move", mm=20.0)
        began = time.monotonic() if self.wire.clock is None else self.wire.clock.now()
        stopped = self.wire.wait_event("stopped", ref=ref, within=KEEPALIVE_LAPSE_S + 0.5, keepalive=False)
        now = time.monotonic() if self.wire.clock is None else self.wire.clock.now()
        self.assertGreaterEqual(now - began, KEEPALIVE_LAPSE_S - 0.1, "stopped before the keep-alive lapsed")
        self.assertEqual("host_timeout", stopped["reason"])
        self.assertLess(stopped["moved_mm"], 20.0)
        fault = self.wire.wait_event("fault", within=0.2, keepalive=False)
        self.assertEqual("HOST_TIMEOUT", fault["code"])
        self.assertLess(self.wire.log.index(stopped), self.wire.log.index(fault), "stopped comes before fault")

        st = self.status("FAULT", "off")
        self.assertEqual("HOST_TIMEOUT", st["fault"])
        self.assertRefused("FAULT", [("move", {"mm": 1.0}), ("advance", {}), ("tension", {}), ("zero", {})])
        self.assertEqual("FAULT", self.wire.ok("stop")["state"])
        self.wire.ok("config.set", key="backlash_mm", value=0.5)
        self.wire.ok("hello", proto=p.PROTOCOL, client=CLIENT)
        self.status("FAULT", "off")

        reset = self.wire.ok("reset")
        self.assertEqual(("IDLE", 0.0), (reset["state"], reset["pos_mm"]))
        st = self.status("IDLE", "off")
        self.assertEqual((None, False), (st["fault"], st["zeroed"]))
        self.assertOneEnd(ref)

    def test_a_line_every_second_keeps_a_long_move_alive(self):
        ref, reply = self.start("move", mm=12.0)  # longer than the 1.5 s lapse
        self.assertGreater(reply["eta_ms"], KEEPALIVE_LAPSE_S * 1000)
        deadline = reply["eta_ms"] / 1000 + SLACK_S
        spent = 0.0
        while not self.wire.ends(ref) and spent < deadline:
            self.wire.elapse(1.0, keepalive=False)
            spent += 1.0
            self.wire.ok("status")
            self.wire.drain()
        self.assertEqual("done", self.wire.wait_event("done", ref=ref, within=0.0)["ev"])
        self.status("IDLE", "off")


# --- Simulator only -------------------------------------------------------------------------------


@unittest.skipUnless(SIMULATED, "needs to reach into the device: ROBOLOBSTER_URL=loop://sim only")
class SimulatorOnlyTest(DeviceTestCase):
    sim: SimRobolobster

    def test_boot_por_comes_before_anything_else(self):
        self.assertEqual({"ev": "boot", "reason": "por"}, self.connect_events[0])

    def test_after_boot_the_device_answers_a_new_hello(self):
        self.wire.ok("config.set", key="backlash_mm", value=0.7)
        ref, _ = self.start("move", mm=20.0)
        self.wire.elapse(0.5)
        self.sim.inject("reset", reason="wdt")
        boot = self.wire.wait_event("boot", within=0.0, keepalive=False)
        self.assertEqual("wdt", boot["reason"])
        self.wire.elapse(0.3, keepalive=False)
        self.assertEqual([], self.wire.ends(ref), "a restart voids the motion: no done, no stopped")

        hello = self.wire.ok("hello", proto=p.PROTOCOL, client=CLIENT)
        self.assertEqual(DEVICE_NAME, hello["device"])
        st = self.status("IDLE", "off")
        self.assertEqual((0.0, False, None), (st["pos_mm"], st["zeroed"], st["fault"]))
        self.assertLess(st["uptime_ms"], 1000)
        self.assertEqual(0.7, self.wire.ok("config.get", key="backlash_mm")["value"], "settings survive a reboot")
        self.assertMm(1.0, self.move(1.0)["pos_mm"])

    def test_the_time_limit_stops_the_motion_and_faults(self):
        self.sim.time_limit_factor = 0.5  # the motion cannot finish in time
        self.sim.time_limit_extra_s = 0.0
        ref, reply = self.start("move", mm=10.0)
        stopped = self.wire.wait_event("stopped", ref=ref, within=reply["eta_ms"] / 1000)
        self.assertEqual("timeout", stopped["reason"])
        fault = self.wire.wait_event("fault", within=0.0)
        self.assertEqual("TIMEOUT", fault["code"])
        self.assertLess(self.wire.log.index(stopped), self.wire.log.index(fault))
        st = self.status("FAULT", "off")
        self.assertEqual("TIMEOUT", st["fault"])
        self.assertRefused("FAULT", [("move", {"mm": 1.0}), ("zero", {})])
        self.assertEqual("IDLE", self.wire.ok("reset")["state"])

    def test_a_dtr_drop_stops_at_once(self):
        ref, _ = self.start("move", mm=20.0)
        self.wire.elapse(1.0)
        self.wire.close()  # on a USB port this drops DTR
        end = time.monotonic() + REPLY_S
        while self.sim.state != p.State.IDLE and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual(p.State.IDLE, self.sim.state)
        self.assertFalse(self.sim.coils_energised)
        pos = self.sim.pos_mm
        self.assertGreater(pos, 0.0)
        self.assertLess(pos, 20.0)

        host, dev = LoopbackTransport.pair()
        self.sim.serve(dev)
        assert self.wire.clock is not None
        self.wire = Wire(host, self.wire.clock, sync=self.sim.film_offset_mm)
        self.wire.ok("hello", proto=p.PROTOCOL, client=CLIENT)
        st = self.status("IDLE", "off")
        self.assertEqual(pos, st["pos_mm"])
        self.assertEqual([], self.wire.ends(ref))


# --- Unverified devices (SPEC §3.1) ---------------------------------------------------------------


class UnverifiedTest(DeviceTestCase):
    sim_kwargs = {"pinmap_verified": False}
    unverified_target = True

    def test_motion_is_refused_with_not_configured(self):
        self.assertIn("unverified", self.info["caps"])
        motion = [("move", {"mm": 1.0}), ("move", {"mm": 1.0, "raw": True}), ("advance", {}), ("tension", {})]
        self.assertRefused("NOT_CONFIGURED", motion)
        self.wire.ok("config.set", key="pitch_mm", value=38.0)
        self.assertRefused("NOT_CONFIGURED", [("advance", {}), ("move", {"mm": 1000.0})])  # before LIMIT
        self.assertRefused("BAD_ARG", [("move", {"mm": "x"})])  # BAD_ARG still comes first

        # every other command works as normal
        self.assertEqual(0.0, self.wire.ok("zero")["pos_mm"])
        self.wire.ok("ping")
        self.wire.ok("config.get", key="backlash_mm")
        self.status("IDLE", "off")

        self.wire.ok("estop")
        self.assertRefused("NOT_CONFIGURED", motion)  # in every state, before ESTOP
        self.assertRefused("ESTOP", [("zero", {})])
        self.assertEqual("IDLE", self.wire.ok("reset")["state"])
        self.wire.elapse(0.2)
        self.assertEqual([], [m for m in self.wire.log if m["ev"] in ("done", "stopped")])


# --- The client over the same URL -----------------------------------------------------------------


class ClientOverTargetTest(unittest.TestCase):
    """`RobolobsterClient` works unchanged over the target's URL."""

    def test_connect_move_and_status(self):
        clock: Clock
        transport: Transport
        if SIMULATED:
            clock = VirtualClock(autojump=0.03)
            transport, sim = SimRobolobster.loopback(clock)
            self.addCleanup(sim.close)
        else:
            clock, transport = RealClock(), SerialTransport(URL)
        client = RobolobsterClient(transport, clock)
        self.addCleanup(client.close)

        hello = client.connect()
        self.assertEqual(DEVICE_NAME, hello.device)
        if client.unverified:
            self.skipTest("the target reports unverified")
        if client.status().state != p.State.IDLE:
            client.estop()
            client.reset()
        client.zero()
        end = client.move_mm(2.0).wait(30.0)
        self.assertIsInstance(end, p.DoneEvent)
        self.assertAlmostEqual(2.0, end.moved_mm, delta=MM_TOL)
        end = client.move_mm(-1.0).wait(30.0)
        self.assertAlmostEqual(-1.0, end.moved_mm, delta=MM_TOL)
        st = client.status()
        self.assertEqual(p.State.IDLE, st.state)
        self.assertAlmostEqual(1.0, st.pos_mm, delta=MM_TOL)


if __name__ == "__main__":
    unittest.main()
