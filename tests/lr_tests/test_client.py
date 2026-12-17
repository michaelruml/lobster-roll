"""lobster_roll/device/client.py and clock.py: RobolobsterClient against a scripted fake device on a
LoopbackTransport, driven by a VirtualClock (handshake, film-level commands, routing by id, events,
malformed lines, keep-alive, timeouts, disconnect and restart)."""

import logging
import threading
import time
import unittest
from collections.abc import Callable

from lobster_roll import __version__
from lobster_roll.device import protocol as p
from lobster_roll.device.client import (
    DeviceCommandError,
    DeviceDisconnectedError,
    DeviceNotReadyError,
    DeviceProtocolError,
    DeviceRebootedError,
    DeviceTimeoutError,
    DeviceVersionError,
    Motion,
    RobolobsterClient,
)
from lobster_roll.device.clock import Clock, RealClock, VirtualClock
from lobster_roll.device.transport import LoopbackTransport, TransportError

CAPS = ("status", "move", "raw", "advance", "stop", "estop", "reset", "tension", "zero", "config", "ping")
LIMITS = p.Limits(max_move_mm=250, max_speed_mm_s=9, max_tension_mm=2, pitch_mm=(10, 120))

Handler = Callable[[p.Request], list[p.Message] | None]


def wait_until(predicate: Callable[[], bool], timeout: float = 2.0) -> bool:
    """Poll in real time; for things other threads do in microseconds."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.001)
    return predicate()


class FakeDevice:
    """The device end of a loopback pair: answers each request with `handlers[cmd]` or a default.

    A handler returns the messages to send back (a reply and maybe events), or None to stay silent.
    Every request is recorded with the clock time it arrived.
    """

    def __init__(self, end: LoopbackTransport, clock: Clock):
        self.end = end
        self.clock = clock
        self.requests: list[tuple[float, p.Request]] = []
        self.handlers: dict[str, Handler] = {}
        self.hello_fields: dict = {}
        self.hung_up = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def send(self, *msgs: p.Message) -> None:
        for msg in msgs:
            self.end.write_line(p.encode(msg))

    def cmds(self) -> list[str]:
        return [r.CMD for _, r in self.requests]

    def last(self, cmd: str) -> p.Request:
        return [r for _, r in self.requests if r.CMD == cmd][-1]

    def times(self, cmd: str) -> list[float]:
        return [t for t, r in self.requests if r.CMD == cmd]

    def wait_for(self, cmd: str, count: int = 1) -> None:
        if not wait_until(lambda: self.cmds().count(cmd) >= count):
            raise AssertionError(f"the device never got {count} x {cmd}: {self.cmds()}")

    def _loop(self) -> None:
        while True:
            try:
                line = self.end.read_line(0.05)
            except TransportError:
                self.hung_up.set()
                return
            if not line:
                continue
            req = p.decode_request(line)
            self.requests.append((self.clock.now(), req))
            out = self.handlers.get(req.CMD, self.default)(req)
            if out:
                try:
                    self.send(*out)
                except TransportError:
                    pass

    def default(self, req: p.Request) -> list[p.Message] | None:
        if isinstance(req, p.Hello):
            fields = {
                "device": "Robolobster",
                "fw": "0.1.0",
                "proto": "1.0",
                "hw": "AIO-A",
                "serial": "F412FA6B1C30",
                "caps": CAPS,
                "calibrated": False,
                "limits": LIMITS,
                **self.hello_fields,
            }
            return [p.HelloReply(id=req.id, **fields)]
        if isinstance(req, p.Ping):
            return [p.PingReply(id=req.id)]
        if isinstance(req, p.Status):
            return [
                p.StatusReply(
                    id=req.id,
                    state=p.State.IDLE,
                    pos_mm=12.5,
                    zeroed=True,
                    drive="off",
                    fault=None,
                    calibrated=True,
                    uptime_ms=1000,
                )
            ]
        if isinstance(req, p.Move):
            return [p.MotionReply(id=req.id, state=p.State.MOVING, eta_ms=2000, moved_mm=req.mm)]
        if isinstance(req, p.Advance):
            return [p.MotionReply(id=req.id, state=p.State.MOVING, eta_ms=6633, moved_mm=38.0 * (req.frames or 1))]
        if isinstance(req, p.Tension):
            return [p.MotionReply(id=req.id, state=p.State.MOVING, eta_ms=200, moved_mm=0.0)]
        if isinstance(req, p.Stop | p.Estop):
            return [p.StateReply(id=req.id, state=p.State.STOPPING if isinstance(req, p.Stop) else p.State.ESTOP)]
        if isinstance(req, p.Reset):
            return [p.ResetReply(id=req.id, state=p.State.IDLE, pos_mm=0.0)]
        if isinstance(req, p.Zero):
            return [p.ZeroReply(id=req.id, pos_mm=0.0)]
        if isinstance(req, p.ConfigGet):
            return [p.ConfigReply(id=req.id, key=req.key, value=0.5)]
        if isinstance(req, p.ConfigSet):
            return [p.ConfigReply(id=req.id, key=req.key, value=req.value)]
        raise AssertionError(f"unhandled {req!r}")


class ClientTestCase(unittest.TestCase):
    autojump: float | None = None

    def setUp(self):
        self.clock = VirtualClock(autojump=self.autojump)
        host, dev = LoopbackTransport.pair()
        self.device = FakeDevice(dev, self.clock)
        self.events: list[p.Event] = []
        self.disconnects: list[str] = []
        self.client = RobolobsterClient(
            host, self.clock, on_event=self.events.append, on_disconnect=self.disconnects.append
        )
        self.addCleanup(self.client.close)
        self.addCleanup(dev.close)

    def done(self, motion: Motion, moved_mm: float | None = None, pos_mm: float = 0.0) -> None:
        moved = motion.moved_mm if moved_mm is None else moved_mm
        assert moved is not None
        self.device.send(p.DoneEvent(ref=motion.ref, moved_mm=moved, pos_mm=pos_mm))


class ClockTest(unittest.TestCase):
    def test_real_clock(self):
        clock = RealClock()
        self.assertIsInstance(clock, Clock)
        event = threading.Event()
        self.assertFalse(clock.wait(event, 0.01))
        event.set()
        self.assertTrue(clock.wait(event, 5))
        self.assertLessEqual(clock.now(), time.monotonic())

    def test_virtual_wait_ends_only_when_time_is_advanced(self):
        clock = VirtualClock()
        self.assertIsInstance(clock, Clock)
        result: list[bool] = []
        t = threading.Thread(target=lambda: result.append(clock.wait(threading.Event(), 2.0)))
        t.start()
        self.assertTrue(wait_until(lambda: clock.waiting() == [2.0]))
        clock.advance(1.5)
        time.sleep(0.02)
        self.assertEqual(result, [])
        clock.advance(0.5)
        t.join(2)
        self.assertEqual(result, [False])
        self.assertEqual(clock.waiting(), [])
        with self.assertRaises(ValueError):
            clock.advance(-1)
        with self.assertRaises(ValueError):
            clock.advance_to(1.0)

    def test_virtual_wait_returns_when_the_event_is_set(self):
        clock = VirtualClock()
        event = threading.Event()
        threading.Timer(0.01, event.set).start()
        self.assertTrue(clock.wait(event, 10))
        self.assertEqual(clock.now(), 0.0)
        self.assertFalse(clock.wait(threading.Event(), 0))

    def test_autojump_wakes_the_earliest_deadline_first(self):
        clock = VirtualClock(autojump=0.01)
        woke: list[tuple[str, float]] = []

        def sleeper(name, seconds):
            clock.sleep(seconds)
            woke.append((name, clock.now()))

        threads = [threading.Thread(target=sleeper, args=a) for a in (("late", 3.0), ("early", 1.0))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(2)
        self.assertEqual(woke, [("early", 1.0), ("late", 3.0)])


class HandshakeTest(ClientTestCase):
    def test_hello_sends_the_protocol_and_client_and_exposes_the_device(self):
        reply = self.client.connect()
        hello = self.device.last("hello")
        assert isinstance(hello, p.Hello)
        self.assertEqual(hello.proto, "1.0")
        self.assertEqual(hello.client, f"Lobster Roll {__version__}")
        self.assertEqual(self.device.cmds(), ["hello"])
        self.assertTrue(self.client.ready)
        self.assertIs(self.client.info, reply)
        self.assertEqual(reply.serial, "F412FA6B1C30")
        self.assertFalse(self.client.calibrated)
        self.assertFalse(self.client.unverified)
        self.assertTrue(self.client.has_cap("raw"))
        self.assertEqual(self.client.limits, LIMITS)

    def test_calibrated_and_unverified(self):
        self.device.hello_fields = {"calibrated": True, "caps": (*CAPS, "unverified")}
        self.client.connect()
        self.assertTrue(self.client.calibrated)
        self.assertTrue(self.client.unverified)

    def test_proto_version_error_is_a_version_error(self):
        self.device.handlers["hello"] = lambda r: [
            p.ErrorReply(id=r.id, err=p.ErrorCode.PROTO_VERSION, msg="device speaks 2.0", proto="2.0")
        ]
        with self.assertRaises(DeviceVersionError) as cm:
            self.client.connect()
        self.assertEqual(cm.exception.device_proto, "2.0")
        self.assertIn("Update Lobster Roll", str(cm.exception))
        self.assertFalse(self.client.connected)
        self.assertTrue(self.device.hung_up.wait(2))

    def test_a_successful_hello_with_another_major_is_refused(self):
        self.device.hello_fields = {"proto": "0.9"}
        with self.assertRaises(DeviceVersionError) as cm:
            self.client.connect()
        self.assertIn("Update the Robolobster firmware", str(cm.exception))
        self.assertFalse(self.client.connected)

    def test_a_newer_minor_version_with_unknown_fields_is_accepted(self):
        self.device.handlers["hello"] = lambda r: None
        t = threading.Thread(target=self.client.connect)
        t.start()
        self.device.wait_for("hello")
        line = (
            b'{"id":1,"ok":true,"device":"Robolobster","fw":"0.4.0","proto":"1.3","hw":"AIO-B","serial":"X",'
            b'"caps":["status","move","sparkle"],"calibrated":true,"future":{"a":1},'
            b'"limits":{"max_move_mm":250,"max_speed_mm_s":9,"max_tension_mm":2,"pitch_mm":[10,120],"x":1}}'
        )
        self.device.end.write_line(line)
        t.join(2)
        self.assertTrue(self.client.ready)
        assert self.client.info is not None
        self.assertEqual(self.client.info.proto, "1.3")

    def test_a_device_that_is_not_a_robolobster_is_refused(self):
        self.device.hello_fields = {"device": "Toaster"}
        with self.assertLogs("lobster_roll.device", logging.WARNING), self.assertRaises(DeviceProtocolError):
            self.client.connect()
        self.assertFalse(self.client.connected)

    def test_commands_need_connect_first(self):
        with self.assertRaises(DeviceDisconnectedError):
            self.client.status()
        self.client.connect()
        self.client.status()

    def test_connect_raises_disconnected_when_the_link_cannot_open(self):
        client = RobolobsterClient(LoopbackTransport("unpaired"), self.clock)
        with self.assertRaises(DeviceDisconnectedError):
            client.connect()
        self.assertFalse(client.connected)


class CommandTest(ClientTestCase):
    def setUp(self):
        super().setUp()
        self.client.connect()

    def test_move_mm_returns_a_motion_that_ends_with_done(self):
        motion = self.client.move_mm(38)
        req = self.device.last("move")
        assert isinstance(req, p.Move)
        self.assertEqual((req.mm, req.speed_mm_s, req.raw), (38.0, None, None))
        self.assertEqual((motion.eta_ms, motion.moved_mm, motion.finished), (2000, 38.0, False))
        self.assertIs(self.client.motion, motion)
        self.assertEqual(self.client.state, p.State.MOVING)
        self.done(motion, pos_mm=38.0)
        end = motion.wait(5)
        self.assertIsInstance(end, p.DoneEvent)
        self.assertTrue(motion.completed)
        self.assertEqual(self.client.pos_mm, 38.0)
        self.assertEqual(self.client.state, p.State.IDLE)
        self.assertIsNone(self.client.motion)
        self.assertTrue(wait_until(lambda: self.events == [end]))

    def test_move_speed_and_raw_go_on_the_wire(self):
        self.client.move_mm(-5, speed_mm_s=3, raw=True)
        req = self.device.last("move")
        assert isinstance(req, p.Move)
        self.assertEqual((req.mm, req.speed_mm_s, req.raw), (-5.0, 3.0, True))

    def test_advance_and_tension(self):
        motion = self.client.advance(2)
        req = self.device.last("advance")
        assert isinstance(req, p.Advance)
        self.assertEqual(req.frames, 2)
        self.assertEqual(motion.moved_mm, 76.0)
        self.done(motion)
        motion.wait(5)
        tension = self.client.tension(0.5)
        req = self.device.last("tension")
        assert isinstance(req, p.Tension)
        self.assertEqual(req.mm, 0.5)
        self.assertEqual(tension.moved_mm, 0.0)
        self.client.tension()
        req = self.device.last("tension")
        assert isinstance(req, p.Tension)
        self.assertIsNone(req.mm)

    def test_the_other_commands(self):
        status = self.client.status()
        self.assertEqual((status.pos_mm, status.zeroed), (12.5, True))
        self.assertIs(self.client.last_status, status)
        self.assertTrue(self.client.calibrated)  # status updates the flag
        self.assertEqual(self.client.zero(), 0.0)
        self.assertEqual(self.client.pos_mm, 0.0)
        self.assertEqual(self.client.get_config("backlash_mm"), 0.5)
        self.assertEqual(self.client.set_config("pitch_mm", 38.0), 38.0)
        req = self.device.last("config.set")
        assert isinstance(req, p.ConfigSet)
        self.assertEqual((req.key, req.value), ("pitch_mm", 38.0))
        self.assertEqual(self.client.stop(), p.State.STOPPING)
        self.assertEqual(self.client.estop(), p.State.ESTOP)
        self.assertEqual(self.client.reset().state, p.State.IDLE)
        self.client.ping()
        self.assertEqual(
            self.device.cmds(),
            ["hello", "status", "zero", "config.get", "config.set", "stop", "estop", "reset", "ping"],
        )

    def test_an_error_reply_raises_with_its_code_and_starts_no_motion(self):
        self.device.handlers["move"] = lambda r: [p.ErrorReply(id=r.id, err=p.ErrorCode.LIMIT, msg="over the cap")]
        with self.assertRaises(DeviceCommandError) as cm:
            self.client.move_mm(400)
        self.assertEqual((cm.exception.code, cm.exception.cmd), (p.ErrorCode.LIMIT, "move"))
        self.assertIsNone(self.client.motion)
        self.assertTrue(self.client.ready)

    def test_replies_are_routed_by_id(self):
        held: list[p.Request] = []

        def hold(req):
            held.append(req)
            if len(held) == 2:  # answer both, the second first
                return [*(self.device.default(held[1]) or []), *(self.device.default(held[0]) or [])]
            return None

        self.device.handlers["status"] = hold
        self.device.handlers["config.get"] = hold
        results: dict[str, object] = {}
        t = threading.Thread(target=lambda: results.update(status=self.client.status()))
        t.start()
        self.device.wait_for("status")
        results["config"] = self.client.get_config("backlash_mm")
        t.join(2)
        self.assertIsInstance(results["status"], p.StatusReply)
        self.assertEqual(results["config"], 0.5)

    def test_events_update_the_state_and_reach_the_callback(self):
        motion = self.client.move_mm(38)
        with self.assertLogs("lobster_roll.device", logging.WARNING):
            self.device.send(
                p.EstopEvent(pos_mm=12.0),
                p.StoppedEvent(ref=motion.ref, moved_mm=12.0, pos_mm=12.0, reason="estop"),
            )
            end = motion.wait(5)
        assert isinstance(end, p.StoppedEvent)
        self.assertEqual(end.reason, "estop")
        self.assertFalse(motion.completed)
        self.assertEqual(motion.moved_mm, 12.0)
        self.assertTrue(wait_until(lambda: len(self.events) == 2))
        self.assertEqual(self.client.state, p.State.ESTOP)
        with self.assertLogs("lobster_roll.device", logging.WARNING):
            self.device.send(p.FaultEvent(code=p.ErrorCode.HOST_TIMEOUT))
            self.assertTrue(wait_until(lambda: len(self.events) == 3))
        self.assertEqual(self.client.state, p.State.FAULT)

    def test_unknown_events_are_ignored_and_log_events_logged(self):
        with self.assertLogs("lobster_roll.device", logging.DEBUG) as logs:
            self.device.end.write_line(b'{"ev":"sparkle","n":1}')
            self.device.send(p.LogEvent(level="warn", msg="hot"))
            self.assertTrue(wait_until(lambda: len(self.events) == 1))
        self.assertIsInstance(self.events[0], p.LogEvent)
        self.assertTrue(any("Robolobster: hot" in m and m.startswith("WARNING") for m in logs.output))

    def test_malformed_lines_are_logged_and_skipped(self):
        with self.assertLogs("lobster_roll.device", logging.WARNING) as logs:
            self.device.end.write_raw(b'{"id":3,"ok":tr\n')  # cut-off JSON
            self.device.end.write_raw(b"[1,2]\n\xff\xfe\n\n")  # not an object, not UTF-8, empty
            self.device.end.write_raw(b"x" * 700 + b"\n")  # overlong
            self.device.end.write_line(b'{"id":null,"ok":false,"err":"LINE_TOO_LONG","msg":"discarded"}')
            self.device.end.write_line(b'{"hello":"there"}')  # neither a reply nor an event
            status = self.client.status()
        self.assertEqual(status.pos_mm, 12.5)
        self.assertEqual(sum("malformed" in m for m in logs.output), 5)
        self.assertTrue(any("LINE_TOO_LONG" in m for m in logs.output))
        self.assertTrue(self.client.ready)
        self.assertEqual(self.events, [])

    def test_a_malformed_reply_fails_its_request(self):
        self.device.handlers["status"] = lambda r: None
        t_err: list[BaseException] = []

        def call():
            try:
                self.client.status()
            except BaseException as e:
                t_err.append(e)

        t = threading.Thread(target=call)
        t.start()
        self.device.wait_for("status")
        with self.assertLogs("lobster_roll.device", logging.WARNING):
            self.device.end.write_line(b'{"id":2,"ok":true,"state":"IDLE"}')  # status without its fields
            t.join(2)
        self.assertIsInstance(t_err[0], DeviceProtocolError)
        self.client.ping()  # the link stays up

    def test_a_late_reply_is_dropped(self):
        self.device.end.write_line(b'{"id":99,"ok":true,"pong":true}')
        self.client.ping()
        self.assertTrue(self.client.ready)

    def test_ids_wrap_to_1(self):
        self.client._next_id = p.MAX_ID
        self.client.ping()
        self.client.ping()
        self.assertEqual([r.id for _, r in self.device.requests[-2:]], [p.MAX_ID, 1])

    def test_callbacks_cannot_make_blocking_calls(self):
        errors: list[BaseException] = []

        def on_event(ev):
            try:
                self.client.status()
            except RuntimeError as e:
                errors.append(e)
            raise ValueError("a broken callback")

        self.client.on_event = on_event
        with self.assertLogs("lobster_roll.device", logging.ERROR):
            self.device.send(p.LogEvent(level="info", msg="hi"))
            self.assertTrue(wait_until(lambda: len(errors) == 1))
        self.client.ping()  # the reader survived the callback's exception

    def test_a_boot_event_voids_everything_and_needs_hello(self):
        motion = self.client.move_mm(38)
        with self.assertLogs("lobster_roll.device", logging.WARNING):
            self.device.send(p.BootEvent(reason="brownout"))
            with self.assertRaises(DeviceRebootedError):
                motion.wait(5)
        self.assertFalse(self.client.ready)
        self.assertTrue(self.client.connected)
        self.assertIsNone(self.client.pos_mm)
        with self.assertRaises(DeviceNotReadyError):
            self.client.status()
        self.assertEqual(self.client.estop(), p.State.ESTOP)  # e-stop never waits for hello
        self.client.connect()
        self.client.status()
        self.assertEqual(self.device.cmds().count("hello"), 2)
        self.assertTrue(wait_until(lambda: isinstance(self.events[0], p.BootEvent)))

    def test_the_peer_hanging_up_disconnects(self):
        motion = self.client.move_mm(38)
        with self.assertLogs("lobster_roll.device", logging.WARNING):
            self.device.end.close()
            with self.assertRaises(DeviceDisconnectedError):
                motion.wait(5)
        self.assertTrue(wait_until(lambda: len(self.disconnects) == 1))
        self.assertIn("broke", self.disconnects[0])
        self.assertFalse(self.client.connected)
        with self.assertRaises(DeviceDisconnectedError):
            self.client.status()

    def test_close_fails_a_running_motion_without_on_disconnect(self):
        motion = self.client.move_mm(38)
        self.client.close()
        with self.assertRaises(DeviceDisconnectedError):
            motion.wait(1)
        self.assertEqual(self.disconnects, [])
        self.assertTrue(self.device.hung_up.wait(2))

    def test_motion_wait_with_a_timeout(self):
        motion = self.client.move_mm(38)
        t = threading.Thread(target=lambda: (time.sleep(0.02), self.clock.advance(0.5)))
        t.start()
        with self.assertRaises(TimeoutError):
            motion.wait(0.5)
        t.join()


class KeepAliveTest(ClientTestCase):
    autojump = 0.03

    def setUp(self):
        super().setUp()
        self.client.connect()

    def test_pings_every_300_ms_while_a_motion_runs(self):
        def ping(req: p.Request) -> list[p.Message]:
            if self.device.cmds().count("ping") == 5:
                motion = self.client.motion
                assert motion is not None
                return [p.PingReply(id=req.id), p.DoneEvent(ref=motion.ref, moved_mm=38.0, pos_mm=38.0)]
            return [p.PingReply(id=req.id)]

        self.device.handlers["ping"] = ping
        start = self.clock.now()
        motion = self.client.move_mm(38)
        motion.wait()
        times = [t - start for t in self.device.times("ping")]
        self.assertEqual(len(times), 5)
        for got, want in zip(times, (0.3, 0.6, 0.9, 1.2, 1.5)):
            self.assertAlmostEqual(got, want, places=6)
        time.sleep(0.15)  # several autojump periods: nothing left to wait for, so no more pings
        self.assertEqual(self.device.cmds().count("ping"), 5)
        self.assertEqual(self.clock.waiting(), [])

    def test_no_pings_when_idle(self):
        time.sleep(0.1)
        self.assertEqual(self.device.cmds(), ["hello"])

    def test_other_traffic_postpones_the_ping(self):
        motion = self.client.move_mm(38)
        self.device.wait_for("ping", 1)
        self.client.status()  # at 0.3 + a ping's worth: the next ping comes 0.3 after this
        self.device.wait_for("ping", 2)
        self.done(motion)
        motion.wait()
        pings = self.device.times("ping")
        status_at = self.device.times("status")[0]
        self.assertAlmostEqual(pings[1] - max(pings[0], status_at), 0.3, places=6)


class TimeoutTest(ClientTestCase):
    autojump = 0.03

    def setUp(self):
        super().setUp()
        self.client.connect()

    def test_a_request_timeout_sends_stop_then_status_then_disconnects(self):
        self.device.handlers["status"] = lambda r: None  # never answered
        with self.assertLogs("lobster_roll.device", logging.WARNING):
            with self.assertRaises(DeviceTimeoutError):
                self.client.status()
            self.assertTrue(wait_until(lambda: not self.client.connected))
        self.assertEqual(self.device.cmds(), ["hello", "status", "stop", "status"])
        t_status, t_stop, t_status2 = (t for t, _ in self.device.requests[1:])
        self.assertAlmostEqual(t_stop - t_status, 2.0, places=6)
        self.assertAlmostEqual(self.clock.now() - t_status2, 2.0, places=6)  # the 2nd status timed out too
        self.assertEqual(len(self.disconnects), 1)
        self.assertIn("status", self.disconnects[0])
        self.assertTrue(self.device.hung_up.wait(2))

    def test_a_missing_done_times_out_after_eta_plus_2_s(self):
        with self.assertLogs("lobster_roll.device", logging.WARNING) as logs:
            start = self.clock.now()
            motion = self.client.move_mm(38)  # eta 2 s, and done never comes
            with self.assertRaises(DeviceTimeoutError):
                motion.wait()
            self.assertTrue(wait_until(lambda: not self.client.connected))
        self.assertAlmostEqual(self.device.times("stop")[0] - start, 4.0, places=6)
        self.assertEqual(self.device.cmds()[-2:], ["stop", "status"])
        self.assertTrue(any("did not come in time" in m for m in logs.output))
        self.assertEqual(len(self.disconnects), 1)
        self.assertIn("end of move", self.disconnects[0])

    def test_a_slow_reply_inside_the_timeout_is_fine(self):
        def slow(req):
            self.clock.sleep(1.5)
            return self.device.default(req)

        self.device.handlers["status"] = slow
        start = self.clock.now()
        self.client.status()
        self.assertAlmostEqual(self.clock.now() - start, 1.5, places=6)
        self.assertTrue(self.client.ready)
        self.assertEqual(self.disconnects, [])


class RealClockTest(unittest.TestCase):
    def test_a_move_in_real_time(self):
        host, dev = LoopbackTransport.pair()
        clock = RealClock()
        device = FakeDevice(dev, clock)
        device.handlers["move"] = lambda r: [
            p.MotionReply(id=r.id, state=p.State.MOVING, eta_ms=10, moved_mm=1.0),
            p.DoneEvent(ref=r.id, moved_mm=1.0, pos_mm=1.0),
        ]
        with RobolobsterClient(host) as client:
            self.assertIsInstance(client.clock, RealClock)
            client.connect()
            self.assertEqual(client.move_mm(1).wait(5).pos_mm, 1.0)
        dev.close()


if __name__ == "__main__":
    unittest.main()
