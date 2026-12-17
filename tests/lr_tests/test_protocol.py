"""lobster_roll/device/protocol.py reads and writes every message of the Robolobster protocol v1.0
(protocol/SPEC.md): every golden example round-trips, broken lines raise ProtocolError with the
answer the device gives, unknown fields are ignored, and only a major version mismatch is refused."""

import json
import unittest

from lr_tests import test_protocol_schema as golden

from lobster_roll.device import protocol as p
from lobster_roll.device.protocol import ErrorCode, ProtocolError

HELLO_REPLY = golden.read_golden("hello")[2]


def line(obj: dict) -> bytes:
    return json.dumps(obj, separators=(",", ":")).encode() + b"\n"


def golden_lines(name: str) -> list[bytes]:
    with open(f"{golden.EXAMPLES}/{name}.ndjson", "rb") as f:
        return f.read().splitlines(keepends=True)


class RoundTripTest(unittest.TestCase):
    """Every golden line decodes to its dataclass and encodes back to the same JSON."""

    # Fields the golden examples add to show that unknown fields are ignored.
    UNKNOWN = {"note"}

    def test_every_golden_line(self):
        count = 0
        for name in golden.golden_names():
            pending: list[str] = []  # commands waiting for their reply, oldest first
            for n, raw in enumerate(golden_lines(name), 1):
                original = json.loads(raw)
                kind = golden.kind_of(original)
                with self.subTest(f"{name}:{n}"):
                    if kind == "request":
                        try:
                            msg = p.decode_request(raw)
                        except ProtocolError:
                            self.assertEqual(name, golden.REJECTED)  # RejectedTest checks these
                            pending.append(original.get("cmd", ""))
                            continue
                        self.assertIsInstance(msg, p.REQUEST_TYPES[original["cmd"]])
                        pending.append(original["cmd"])
                    elif kind == "reply" and original["id"] is not None:
                        cmd = pending.pop(0)
                        msg = p.decode(raw, expect=cmd if cmd in p.REPLY_TYPES else None)
                        if original["ok"]:
                            self.assertIsInstance(msg, p.REPLY_TYPES[cmd])
                            self.assertEqual(p.decode(raw), msg, "the guessed reply class is the right one")
                        else:
                            self.assertIsInstance(msg, p.ErrorReply)
                    else:
                        msg = p.decode(raw)
                        self.assertNotIsInstance(msg, p.UnknownEvent)
                    encoded = p.encode(msg)
                    self.assertTrue(encoded.endswith(b"\n"))
                    expected = {k: v for k, v in original.items() if k not in self.UNKNOWN}
                    self.assertEqual(json.loads(encoded), expected)
                    self.assertEqual(golden.errors(golden.kind_of(expected), json.loads(encoded)), [])
                    count += 1
        self.assertGreater(count, 200)

    def test_built_messages_encode_as_the_spec_shows(self):
        self.assertEqual(
            p.encode(p.Hello(id=1, client="Lobster Roll 0.1.0")),
            b'{"id":1,"cmd":"hello","proto":"1.0","client":"Lobster Roll 0.1.0"}\n',
        )
        self.assertEqual(p.encode(p.Move(id=7, mm=38.0)), b'{"id":7,"cmd":"move","mm":38.0}\n')
        self.assertEqual(
            p.encode(p.Move(id=12, mm=-2.0, speed_mm_s=2.0, raw=True)),
            b'{"id":12,"cmd":"move","mm":-2.0,"speed_mm_s":2.0,"raw":true}\n',
        )
        self.assertEqual(p.encode(p.Advance(id=4)), b'{"id":4,"cmd":"advance"}\n')
        self.assertEqual(p.encode(p.ConfigSet(id=13, key="pitch_mm", value=None)),
                         b'{"id":13,"cmd":"config.set","key":"pitch_mm","value":null}\n')
        self.assertEqual(p.encode(p.ErrorReply(id=None, err=ErrorCode.BAD_ARG, msg="not a JSON object")),
                         b'{"id":null,"ok":false,"err":"BAD_ARG","msg":"not a JSON object"}\n')
        self.assertEqual(p.encode(p.DoneEvent(ref=7, moved_mm=38.0, pos_mm=38.0)),
                         b'{"ev":"done","ref":7,"moved_mm":38.0,"pos_mm":38.0}\n')
        self.assertEqual(p.encode(p.FaultEvent(code=ErrorCode.TIMEOUT)), b'{"ev":"fault","code":"TIMEOUT"}\n')

    def test_decoded_fields_are_typed(self):
        reply = p.decode(line(HELLO_REPLY), expect="hello")
        assert isinstance(reply, p.HelloReply)
        self.assertEqual(reply.device, "Robolobster")
        self.assertEqual(reply.limits, p.Limits(max_move_mm=250, max_speed_mm_s=9, max_tension_mm=2, pitch_mm=(10, 120)))
        self.assertIn("raw", reply.caps)
        status = p.decode(line({"id": 8, "ok": True, "state": "FAULT", "pos_mm": 19.1, "zeroed": True, "drive": "off",
                                "fault": "HOST_TIMEOUT", "calibrated": False, "uptime_ms": 24876}))
        assert isinstance(status, p.StatusReply)
        self.assertIs(status.state, p.State.FAULT)
        self.assertIs(status.fault, ErrorCode.HOST_TIMEOUT)
        move = p.decode_request(b'{"id":10,"cmd":"move","mm":0}\n')
        assert isinstance(move, p.Move)
        self.assertEqual((move.mm, type(move.mm)), (0.0, float))


class RejectedTest(unittest.TestCase):
    """decode_request refuses what the device refuses, with the device's code, id and message."""

    def test_rejected_golden_requests(self):
        messages = golden.read_golden(golden.REJECTED)
        requests = [m for m in messages if golden.kind_of(m) == "request"]
        replies = [m for m in messages if golden.kind_of(m) == "reply" and m["id"] is not None]
        checked = 0
        for request, reply in zip(requests, replies, strict=True):
            with self.subTest(request):
                if reply["ok"]:
                    p.decode_request(line(request))
                    continue
                with self.assertRaises(ProtocolError) as cm:
                    p.decode_request(line(request))
                self.assertEqual((cm.exception.code, cm.exception.id, cm.exception.msg),
                                 (reply["err"], reply["id"], reply["msg"]))
                self.assertEqual(p.encode(cm.exception.reply()), line(reply))
                checked += 1
        self.assertEqual(checked, len(requests) - 1)  # all but the opening hello

    def test_every_schema_rejection_is_refused(self):
        """A request the schema rejects never decodes (the schema is the stricter of the two)."""
        cases = [
            {"id": 0, "cmd": "ping"},
            {"id": True, "cmd": "ping"},
            {"id": 2147483648, "cmd": "ping"},
            {"id": 1, "cmd": 7},
            {"id": 1, "cmd": "move", "mm": True},
            {"id": 1, "cmd": "move", "mm": 1, "speed_mm_s": -1},
            {"id": 1, "cmd": "advance", "frames": True},
            {"id": 1, "cmd": "tension", "mm": -0.1},
            {"id": 1, "cmd": "hello", "proto": "01.0", "client": "x"},
            {"id": 1, "cmd": "hello", "proto": "1.0"},
            {"id": 1, "cmd": "hello", "proto": "1.0", "client": "x" * 65},
            {"id": 1, "cmd": "config.get"},
            {"id": 1, "cmd": "config.set", "key": "pitch_mm", "value": 0},
            {"id": 1, "cmd": "config.set", "key": "cruise_mm_s", "value": None},
            {"id": 1, "cmd": "config.set", "key": "accel_mm_s2", "value": 50.5},
            {"id": 1, "cmd": "config.set", "key": "pretension_mm", "value": -1},
            {"id": 1, "cmd": "config.set", "key": "lead_pct", "value": "0.3"},
            {"id": 1, "cmd": "config.set", "key": "calib", "value": "x" * 401},
        ]
        for case in cases:
            with self.subTest(case):
                self.assertNotEqual(golden.errors("request", case), [], "the schema rejects it")
                with self.assertRaises(ProtocolError) as cm:
                    p.decode_request(line(case))
                self.assertIn(cm.exception.code, golden.SCHEMA_ERRORS)

    def test_device_ranges_are_left_to_the_device(self):
        """LIMIT cases and ranges from `limits` decode; the device answers them (SPEC 5, 7)."""
        for case in (
            {"id": 1, "cmd": "move", "mm": -260.0},
            {"id": 1, "cmd": "move", "mm": 12.0, "raw": True},
            {"id": 1, "cmd": "move", "mm": 1.0, "speed_mm_s": 12.0},
            {"id": 1, "cmd": "tension", "mm": 3.0},
            {"id": 1, "cmd": "advance", "frames": 7},
            {"id": 1, "cmd": "config.set", "key": "pitch_mm", "value": 130.0},
            {"id": 1, "cmd": "hello", "proto": "2.0", "client": "Lobster Roll 9.0.0"},
        ):
            with self.subTest(case):
                self.assertEqual(json.loads(p.encode(p.decode_request(line(case)))), case)


class FramingTest(unittest.TestCase):
    def test_overlong_lines(self):
        pad = {"id": 1, "cmd": "ping", "pad": ""}
        room = p.MAX_LINE - len(line(pad))
        at_limit = line({**pad, "pad": "x" * room})
        self.assertEqual(len(at_limit), p.MAX_LINE)
        self.assertIsInstance(p.decode_request(at_limit), p.Ping)
        self.assertIsInstance(p.decode_request(at_limit[:-1]), p.Ping, "the newline is optional")
        over = line({**pad, "pad": "x" * (room + 1)})
        for decoder in (p.decode_request, p.decode):
            with self.subTest(decoder.__name__), self.assertRaises(ProtocolError) as cm:
                decoder(over)
            self.assertEqual((cm.exception.code, cm.exception.id), (ErrorCode.LINE_TOO_LONG, None))
            self.assertEqual(json.loads(p.encode(cm.exception.reply())), golden.read_golden("rejected")[2])

    def test_encode_refuses_overlong_messages(self):
        fixed = len(p.encode(p.LogEvent(level="info", msg="")))
        self.assertEqual(len(p.encode(p.LogEvent(level="info", msg="x" * (p.MAX_LINE - fixed)))), p.MAX_LINE)
        with self.assertRaises(ProtocolError) as cm:
            p.encode(p.LogEvent(level="info", msg="x" * (p.MAX_LINE - fixed + 1)))
        self.assertIs(cm.exception.code, ErrorCode.LINE_TOO_LONG)
        # Multi-byte characters count as bytes, not characters.
        with self.assertRaises(ProtocolError):
            p.encode(p.LogEvent(level="info", msg="é" * (p.MAX_LINE // 2)))
        with self.assertRaises(ProtocolError):
            p.encode(p.Move(id=1, mm=float("nan")))
        with self.assertRaises(TypeError):
            p.encode({"id": 1, "cmd": "ping"})  # type: ignore[arg-type]

    def test_carriage_return_is_removed(self):
        self.assertEqual(p.decode_request(b'{"id":1,"cmd":"ping"}\r\n'), p.Ping(id=1))

    def test_malformed_lines(self):
        for raw in (
            b"{not json\n",
            b'{"id":1,"cmd":"ping"\n',
            b"\xff\xfe\n",
            b"[1, 2]\n",
            b'"ping"\n',
            b"null\n",
            b"\n",
            b'{"id":1,"cmd":"move","mm":NaN}\n',
            b'{"id":1,"cmd":"move","mm":Infinity}\n',
            b'{"id":1,"cmd":"ping"}\n{"id":2,"cmd":"ping"}\n',
        ):
            for decoder in (p.decode_request, p.decode):
                with self.subTest(raw=raw, decoder=decoder.__name__), self.assertRaises(ProtocolError) as cm:
                    decoder(raw)
                self.assertEqual((cm.exception.code, cm.exception.id), (ErrorCode.BAD_ARG, None))

    def test_unknown_shapes(self):
        for obj in (
            {"id": 1, "cmd": "ping"},  # a request is not something the device sends
            {"foo": 1},
            {"id": 1, "ok": True},
            {"id": 1, "ok": True, "something": 1},
            {"ok": True, "pong": True},
            {"id": 0, "ok": True, "pong": True},
            {"id": None, "ok": True, "pong": True},
            {"id": 1, "ok": "yes", "pong": True},
            {"id": 1, "ok": False, "err": "BUSY"},
            {"id": 1, "ok": True, "state": "SLEEPING"},
            {"id": 1, "ok": True, "pong": False},
            {"id": 1, "ok": True, "state": "MOVING", "eta_ms": 1.5, "moved_mm": 1},
            {"id": 1, "ok": True, "key": "backlash_mm", "value": 9},
            {**HELLO_REPLY, "device": "Lobsterbot"},
            {**HELLO_REPLY, "proto": "1"},
            {**HELLO_REPLY, "limits": {**HELLO_REPLY["limits"], "pitch_mm": [10]}},
            {"ev": 1},
            {"ev": "done", "id": 1, "ref": 1, "moved_mm": 1, "pos_mm": 1},
            {"ev": "done", "ref": 1, "moved_mm": "1", "pos_mm": 1},
            {"ev": "stopped", "ref": 1, "moved_mm": 1, "pos_mm": 1},
        ):
            with self.subTest(obj), self.assertRaises(ProtocolError):
                p.decode(line(obj))

    def test_expect_must_be_a_command(self):
        with self.assertRaises(ValueError):
            p.decode(b'{"id":1,"ok":true,"pong":true}\n', expect="home")


class ForwardCompatibilityTest(unittest.TestCase):
    """Both sides ignore unknown fields; a host ignores unknown events (SPEC 2.4, 4)."""

    def test_unknown_fields_are_ignored(self):
        cases = [
            (p.decode_request, {"id": 1, "cmd": "move", "mm": 1.0}, {"added_in_1_3": [1, 2]}),
            (p.decode_request, {"id": 1, "cmd": "hello", "proto": "1.0", "client": "x"}, {"features": {}}),
            (p.decode, {"id": 1, "ok": True, "pong": True}, {"rtt_us": 12}),
            (p.decode, HELLO_REPLY, {"board": "S3"}),
            (p.decode, {"id": 1, "ok": False, "err": "BUSY", "msg": "x"}, {"detail": 1}),
            (p.decode, {"ev": "done", "ref": 1, "moved_mm": 1.0, "pos_mm": 1.0}, {"steps": 1234}),
        ]
        for decoder, known, extra in cases:
            with self.subTest(known):
                self.assertEqual(decoder(line({**known, **extra})), decoder(line(known)))
        limits = {**HELLO_REPLY["limits"], "max_accel_mm_s2": 50}
        self.assertEqual(p.decode(line({**HELLO_REPLY, "limits": limits})), p.decode(line(HELLO_REPLY)))

    def test_a_field_added_to_a_reply_does_not_change_its_class(self):
        """With `expect`, a stop reply that gains pos_mm in a later minor version is still a StateReply."""
        reply = p.decode(b'{"id":1,"ok":true,"state":"IDLE","pos_mm":4.0}\n', expect="stop")
        self.assertEqual(reply, p.StateReply(id=1, state=p.State.IDLE))

    def test_unknown_events_codes_and_settings(self):
        ev = p.decode(b'{"ev":"jam_suspected","pos_mm":4.0}\n')
        self.assertEqual(ev, p.UnknownEvent(ev="jam_suspected", data={"pos_mm": 4.0}))
        self.assertEqual(p.encode(ev), b'{"ev":"jam_suspected","pos_mm":4.0}\n')
        err = p.decode(b'{"id":3,"ok":false,"err":"OVERHEAT","msg":"x"}\n')
        assert isinstance(err, p.ErrorReply)
        self.assertEqual(err.err, "OVERHEAT")
        self.assertNotIsInstance(err.err, ErrorCode)
        cfg = p.decode(b'{"id":3,"ok":true,"key":"hold_ms","value":20}\n', expect="config.get")
        self.assertEqual(cfg, p.ConfigReply(id=3, key="hold_ms", value=20.0))
        with self.assertRaises(ProtocolError) as cm:  # but the device does not know it in v1.0
            p.decode_request(b'{"id":3,"cmd":"config.get","key":"hold_ms"}\n')
        self.assertEqual(cm.exception.msg, "unknown key hold_ms")


class VersionTest(unittest.TestCase):
    def test_version(self):
        self.assertEqual(p.PROTOCOL_VERSION, (1, 0))
        self.assertEqual(p.PROTOCOL, "1.0")
        self.assertEqual(p.parse_proto("1.12"), (1, 12))

    def test_major_mismatch_is_rejected(self):
        for proto in ("2.0", "0.9", "10.0"):
            with self.subTest(proto):
                self.assertFalse(p.is_compatible(proto))

    def test_minor_mismatch_is_accepted(self):
        for proto in ("1.0", "1.1", "1.3", "1.10"):
            with self.subTest(proto):
                self.assertTrue(p.is_compatible(proto))

    def test_malformed_versions(self):
        for proto in ("1", "1.0.0", "v1.0", "01.0", "", "1.x"):
            with self.subTest(proto), self.assertRaises(ProtocolError):
                p.is_compatible(proto)

    def test_golden_handshakes(self):
        """hello.ndjson: a 2.0 host is refused with the device's version, a 1.2 host is accepted."""
        replies = [p.decode(raw, expect="hello") for raw in golden_lines("hello") if b'"ok"' in raw]
        ok, refused, newer_host = replies
        assert isinstance(ok, p.HelloReply) and isinstance(newer_host, p.HelloReply)
        self.assertTrue(p.is_compatible(ok.proto))
        self.assertEqual(refused, p.ErrorReply(id=2, err=ErrorCode.PROTO_VERSION, msg="device speaks 1.0", proto="1.0"))
        self.assertTrue(p.is_compatible("1.2") and p.is_compatible(newer_host.proto))


class CoverageTest(unittest.TestCase):
    """The module and the schemas name the same commands, events, codes, states and settings."""

    def test_same_names_as_the_schemas(self):
        schemas = golden.SCHEMAS
        self.assertEqual(set(p.REQUEST_TYPES), set(golden.COMMANDS))
        self.assertEqual(set(p.REPLY_TYPES), set(golden.COMMANDS))
        self.assertEqual(set(p.EVENT_TYPES), set(golden.EVENTS))
        self.assertEqual([c.value for c in ErrorCode], schemas["reply"]["$defs"]["error_code"]["enum"])
        self.assertEqual([s.value for s in p.State], schemas["reply"]["$defs"]["state"]["enum"])
        self.assertEqual(list(p.CONFIG_KEYS), schemas["request"]["$defs"]["config_key"]["enum"])

    def test_protocol_error_reply(self):
        err = ProtocolError("a move is running", ErrorCode.BUSY, 8)
        self.assertEqual(p.encode(err.reply()), b'{"id":8,"ok":false,"err":"BUSY","msg":"a move is running"}\n')


if __name__ == "__main__":
    unittest.main()
