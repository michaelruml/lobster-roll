"""protocol/schema/ validates every golden example in protocol/examples/v1.0/, and the examples hang
together: every request is answered once and in order, every accepted motion ends with one `done` or
`stopped`, and the positions add up (protocol/SPEC.md)."""

import json
import math
import os
import unittest
from dataclasses import dataclass, field
from typing import Any

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCHEMA_DIR = os.path.join(REPO, "protocol", "schema")
EXAMPLES = os.path.join(REPO, "protocol", "examples", "v1.0")

MAX_LINE = 512  # bytes, including the "\n" (SPEC 1)
MOTION = ("move", "advance", "tension")
# Golden files that are not named after a command (protocol/examples/README.md).
SCENARIOS = ("session", "events", "unverified", "rejected")
# Requests the schema rejects may appear only here.
REJECTED = "rejected"
# The device's answers to a request the schema rejects (request.schema.json's description).
SCHEMA_ERRORS = ("BAD_ARG", "UNKNOWN_CMD")

Message = dict[str, Any]


def _load_schemas() -> dict[str, Message]:
    schemas = {}
    for kind in ("request", "reply", "event"):
        with open(os.path.join(SCHEMA_DIR, f"{kind}.schema.json"), encoding="utf-8") as f:
            schemas[kind] = json.load(f)
    return schemas


SCHEMAS = _load_schemas()
REGISTRY: Registry = Registry().with_resources(
    (schema["$id"], Resource.from_contents(schema)) for schema in SCHEMAS.values()
)


def validator(schema: Message) -> Draft202012Validator:
    return Draft202012Validator(schema, registry=REGISTRY)


VALIDATORS = {kind: validator(schema) for kind, schema in SCHEMAS.items()}
COMMANDS = tuple(ref["$ref"].rsplit("/", 1)[1] for ref in SCHEMAS["request"]["oneOf"])
EVENTS = tuple(ref["$ref"].rsplit("/", 1)[1] for ref in SCHEMAS["event"]["oneOf"])


def _reply_validator(cmd: str) -> Draft202012Validator:
    """A success reply to `cmd`: $defs/success together with $defs/<cmd> (reply.schema.json)."""
    base = SCHEMAS["reply"]["$id"]
    return validator({"allOf": [{"$ref": f"{base}#/$defs/success"}, {"$ref": f"{base}#/$defs/{cmd}"}]})


REPLY_VALIDATORS = {cmd: _reply_validator(cmd) for cmd in COMMANDS}


def kind_of(msg: Message) -> str:
    if "ev" in msg:
        return "event"
    if "ok" in msg:
        return "reply"
    return "request"


def errors(kind: str, msg: Message) -> list[str]:
    return [e.message for e in VALIDATORS[kind].iter_errors(msg)]


def golden_names() -> list[str]:
    return sorted(n[: -len(".ndjson")] for n in os.listdir(EXAMPLES) if n.endswith(".ndjson"))


def read_golden(name: str) -> list[Message]:
    with open(os.path.join(EXAMPLES, f"{name}.ndjson"), "rb") as f:
        data = f.read()
    if not data.endswith(b"\n"):
        raise AssertionError(f"{name}: the last line has no newline")
    messages = []
    for n, line in enumerate(data.split(b"\n")[:-1], 1):
        if len(line) + 1 > MAX_LINE:
            raise AssertionError(f"{name}:{n}: {len(line) + 1} bytes, above {MAX_LINE}")
        msg = json.loads(line.decode("utf-8"))
        if not isinstance(msg, dict):
            raise AssertionError(f"{name}:{n}: not a JSON object")
        messages.append(msg)
    return messages


def same(a: float, b: float) -> bool:
    return math.isclose(a, b, abs_tol=1e-9)


@dataclass
class Exchange:
    """One request, its reply and, for an accepted motion, the event that ended it."""

    file: str
    request: Message
    reply: Message | None = None
    end: Message | None = None
    start_pos: float | None = None

    @property
    def cmd(self) -> str:
        return self.request.get("cmd", "")


@dataclass
class Walk:
    """Plays one golden file through the rules of SPEC 2, 4, 5, 6 and 8."""

    name: str
    exchanges: list[Exchange] = field(default_factory=list)
    unpaired_replies: list[Message] = field(default_factory=list)
    events: list[Message] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    def run(self, messages: list[Message]) -> "Walk":
        pending: list[Exchange] = []  # requests not answered yet, oldest first
        running: dict[int, Exchange] = {}  # accepted motions not ended yet, by id
        last_id = 0
        pos: float | None = None  # commanded position, once known
        pitch: float | None = None
        need_hello = True
        for n, msg in enumerate(messages, 1):
            where = f"{self.name}:{n}"
            kind = kind_of(msg)
            if kind == "request":
                ex = Exchange(self.name, msg)
                req_id = msg.get("id")
                if not isinstance(req_id, int) or req_id <= last_id:
                    self.problems.append(f"{where}: ids must be integers and rise through a file")
                else:
                    last_id = req_id
                if need_hello and msg.get("cmd") != "hello":
                    self.problems.append(f"{where}: the first request, and the first after boot, must be hello")
                need_hello = False
                self.exchanges.append(ex)
                pending.append(ex)
            elif kind == "reply":
                if msg["id"] is None:
                    self.unpaired_replies.append(msg)
                    continue
                if not pending or pending[0].request.get("id") != msg["id"]:
                    self.problems.append(f"{where}: reply {msg['id']} does not answer the oldest open request")
                    continue
                ex = pending.pop(0)
                ex.reply = msg
                if msg["ok"] and ex.cmd in MOTION:
                    ex.start_pos = pos
                    running[msg["id"]] = ex
                    self._check_motion_reply(where, ex, pitch)
                if msg["ok"] and ex.cmd == "zero":
                    pos = 0.0
                if msg["ok"] and ex.cmd == "reset":
                    pos = msg["pos_mm"]
                if msg["ok"] and ex.cmd == "config.set" and msg["key"] == "pitch_mm":
                    pitch = msg["value"]
                if msg["ok"] and ex.cmd == "status" and msg["state"] not in ("MOVING", "STOPPING"):
                    if pos is not None and not same(msg["pos_mm"], pos):
                        self.problems.append(f"{where}: status pos_mm {msg['pos_mm']}, expected {pos}")
                    pos = msg["pos_mm"]
            else:
                self.events.append(msg)
                if msg["ev"] == "boot":
                    pos, need_hello = 0.0, True
                    pending.clear()
                    running.clear()
                elif msg["ev"] in ("done", "stopped"):
                    ex = running.pop(msg["ref"], None)
                    if ex is None:
                        self.problems.append(f"{where}: {msg['ev']} for {msg['ref']}, which is not a running motion")
                        continue
                    ex.end = msg
                    self._check_motion_end(where, ex)
                    pos = msg["pos_mm"]
        for ex in pending:
            self.problems.append(f"{self.name}: request {ex.request.get('id')} has no reply")
        for ref in running:
            self.problems.append(f"{self.name}: motion {ref} never ends with done or stopped")
        return self

    def _check_motion_reply(self, where: str, ex: Exchange, pitch: float | None) -> None:
        req, moved = ex.request, ex.reply["moved_mm"] if ex.reply else 0.0
        if ex.cmd == "move":
            expected = req["mm"]
        elif ex.cmd == "advance":
            expected = req.get("frames", 1) * (pitch or math.nan)
        else:
            expected = 0.0
        if not same(moved, expected):
            self.problems.append(f"{where}: {ex.cmd} reply moved_mm {moved}, expected the net {expected}")

    def _check_motion_end(self, where: str, ex: Exchange) -> None:
        end = ex.end or {}
        planned = ex.reply["moved_mm"] if ex.reply else 0.0
        moved = end["moved_mm"]
        if end["ev"] == "done" and not same(moved, planned):
            self.problems.append(f"{where}: done moved_mm {moved}, the reply said {planned}")
        if end["ev"] == "stopped" and (abs(moved) > abs(planned) or moved * planned < 0):
            self.problems.append(f"{where}: stopped moved_mm {moved} is not part of the planned {planned}")
        if ex.start_pos is not None and not same(end["pos_mm"], ex.start_pos + moved):
            self.problems.append(f"{where}: pos_mm {end['pos_mm']}, expected {ex.start_pos} + {moved}")


def walk_all() -> dict[str, Walk]:
    return {name: Walk(name).run(read_golden(name)) for name in golden_names()}


class SchemaFilesTest(unittest.TestCase):
    def test_schemas_are_valid_draft_2020_12(self):
        for kind, schema in SCHEMAS.items():
            with self.subTest(kind):
                self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
                Draft202012Validator.check_schema(schema)

    def test_one_branch_per_command_and_event(self):
        self.assertEqual(
            set(COMMANDS),
            {"hello", "status", "move", "advance", "stop", "estop", "reset", "tension", "zero",
             "config.get", "config.set", "ping"},
        )
        self.assertEqual(set(EVENTS), {"boot", "done", "stopped", "estop", "fault", "log"})
        for cmd in COMMANDS:
            with self.subTest(cmd):
                self.assertIn(cmd, SCHEMAS["reply"]["$defs"], "every command has a reply shape")

    def test_forward_compatible_and_strict_where_it_matters(self):
        ok = {"id": 1, "ok": True, "pong": True, "added_in_1_3": 1}
        self.assertEqual(errors("reply", ok), [])
        self.assertEqual(errors("request", {"id": 1, "cmd": "ping", "added_in_1_3": 1}), [])
        self.assertEqual(errors("event", {"ev": "done", "ref": 1, "moved_mm": 1, "pos_mm": 1, "x": 0}), [])
        bad = {
            "an event with an id": ("event", {"ev": "done", "id": 1, "ref": 1, "moved_mm": 1, "pos_mm": 1}),
            "another device name": ("reply", {**read_golden("hello")[2], "device": "Lobsterbot"}),
            "id null on BUSY": ("reply", {"id": None, "ok": False, "err": "BUSY", "msg": "x"}),
            "PROTO_VERSION without proto": ("reply", {"id": 1, "ok": False, "err": "PROTO_VERSION", "msg": "x"}),
            "an unknown error code": ("reply", {"id": 1, "ok": False, "err": "JAM", "msg": "x"}),
            "an id of 0": ("request", {"id": 0, "cmd": "ping"}),
            "a fault code that is not a fault": ("event", {"ev": "fault", "code": "BUSY"}),
        }
        for what, (kind, msg) in bad.items():
            with self.subTest(what):
                self.assertNotEqual(errors(kind, msg), [])


class GoldenExamplesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.walks = walk_all()
        cls.exchanges = [ex for w in cls.walks.values() for ex in w.exchanges]

    def test_one_file_per_command_and_no_strays(self):
        names = set(self.walks)
        self.assertEqual(set(COMMANDS) - names, set(), "commands without a golden file")
        self.assertEqual(names - set(COMMANDS) - set(SCENARIOS), set(), "golden files that are not listed")

    def test_every_line_validates(self):
        for name in self.walks:
            for n, msg in enumerate(read_golden(name), 1):
                kind = kind_of(msg)
                if kind == "request" and name == REJECTED:
                    continue  # test_rejected_requests
                with self.subTest(f"{name}:{n}"):
                    self.assertEqual(errors(kind, msg), [], json.dumps(msg))

    def test_every_success_reply_fits_its_command(self):
        for ex in self.exchanges:
            if ex.reply is None or not ex.reply["ok"]:
                continue
            with self.subTest(f"{ex.file}: {ex.request}"):
                problems = [e.message for e in REPLY_VALIDATORS[ex.cmd].iter_errors(ex.reply)]
                self.assertEqual(problems, [], json.dumps(ex.reply))

    def test_files_hang_together(self):
        for name, w in self.walks.items():
            with self.subTest(name):
                self.assertEqual(w.problems, [])

    def test_rejected_requests(self):
        """A request the schema rejects is answered BAD_ARG or UNKNOWN_CMD, and lives in rejected."""
        for ex in self.exchanges:
            rejected = errors("request", ex.request) != []
            with self.subTest(f"{ex.file}: {ex.request}"):
                self.assertIsNotNone(ex.reply)
                assert ex.reply is not None
                if rejected:
                    self.assertEqual(ex.file, REJECTED)
                    self.assertIn(ex.reply.get("err"), SCHEMA_ERRORS)
                unknown = isinstance(ex.request.get("cmd"), str) and ex.cmd not in COMMANDS
                self.assertEqual(unknown, ex.reply.get("err") == "UNKNOWN_CMD")
        rejected_file = [ex for ex in self.exchanges if ex.file == REJECTED and ex.cmd != "hello"]
        self.assertGreater(len(rejected_file), 0)
        for ex in rejected_file:
            with self.subTest(ex.request):
                self.assertNotEqual(errors("request", ex.request), [], "rejected.ndjson holds a valid request")
        codes = {r["err"] for r in self.walks[REJECTED].unpaired_replies}
        self.assertEqual(codes, {"LINE_TOO_LONG", "BAD_ARG"})

    def test_everything_appears(self):
        events = [ev for w in self.walks.values() for ev in w.events]
        replies = [ex.reply for ex in self.exchanges if ex.reply] + [
            r for w in self.walks.values() for r in w.unpaired_replies
        ]
        self.assertEqual({ev["ev"] for ev in events}, set(EVENTS))
        codes = {r["err"] for r in replies if not r["ok"]} | {ev["code"] for ev in events if ev["ev"] == "fault"}
        self.assertEqual(codes, set(SCHEMAS["reply"]["$defs"]["error_code"]["enum"]))
        stop_reasons = SCHEMAS["event"]["$defs"]["stopped"]["properties"]["reason"]["enum"]
        self.assertEqual({ev["reason"] for ev in events if ev["ev"] == "stopped"}, set(stop_reasons))
        boot_reasons = SCHEMAS["event"]["$defs"]["boot"]["properties"]["reason"]["enum"]
        self.assertEqual({ev["reason"] for ev in events if ev["ev"] == "boot"}, set(boot_reasons))
        keys = set(SCHEMAS["request"]["$defs"]["config_key"]["enum"])
        for cmd in ("config.get", "config.set"):
            with self.subTest(cmd):
                seen = {ex.request["key"] for ex in self.exchanges if ex.cmd == cmd and ex.reply and ex.reply["ok"]}
                self.assertEqual(seen, keys)

    def _find(self, cmd: str, ok: bool, test) -> list[Exchange]:
        return [
            ex
            for ex in self.exchanges
            if ex.file != REJECTED and ex.cmd == cmd and ex.reply and ex.reply["ok"] is ok and test(ex)
        ]

    def test_required_cases(self):
        """The cases LOBSTER-ROLL-02 asks the golden examples to show."""
        reverse = self._find("move", True, lambda ex: ex.request["mm"] < 0 and not ex.request.get("raw"))
        self.assertTrue(
            any(ex.end and ex.end["ev"] == "done" and same(ex.end["moved_mm"], ex.request["mm"]) for ex in reverse),
            "a reverse move whose done reports the net moved_mm",
        )
        self.assertTrue(self._find("move", True, lambda ex: ex.request.get("raw") is True), "a raw move")
        over = self._find("move", False, lambda ex: ex.request.get("raw") is True and abs(ex.request["mm"]) > 10)
        self.assertTrue(over and all(ex.reply and ex.reply["err"] == "LIMIT" for ex in over), "raw over 10 mm")
        over = self._find("tension", False, lambda ex: ex.request.get("mm", 0) > 2)
        self.assertTrue(over and all(ex.reply and ex.reply["err"] == "LIMIT" for ex in over), "tension over cap")
        unverified = [
            ex for ex in self.exchanges if ex.cmd == "hello" and ex.reply and "unverified" in ex.reply.get("caps", ())
        ]
        self.assertEqual({ex.file for ex in unverified}, {"unverified"})
        refused = self._find("move", False, lambda ex: ex.file == "unverified")
        self.assertTrue(refused and all(ex.reply and ex.reply["err"] == "NOT_CONFIGURED" for ex in refused))


if __name__ == "__main__":
    unittest.main()
