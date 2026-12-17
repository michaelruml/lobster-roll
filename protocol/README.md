# Robolobster protocol

The versioned protocol between Lobster Roll and the Robolobster film transport: the written spec,
the JSON Schemas for every message and golden message examples that both sides are tested against.

| Path | What it is |
|---|---|
| [SPEC.md](SPEC.md) | The protocol, v1.0: framing, handshake, versioning, commands, events, error codes, states and safety rules. The source of truth. |
| [schema/](schema/) | JSON Schemas (draft 2020-12): `request`, `reply` and `event.schema.json`, with a `oneOf` branch per command or event. They refer to each other by `$id`, so load all three into one registry. A request the schema rejects is always answered `BAD_ARG` or `UNKNOWN_CMD`; ranges that depend on the device's `limits` are checked by the device. |
| [examples/v1.0/](examples/) | Golden NDJSON examples, one file per command plus a few scenarios ([examples/README.md](examples/README.md)). |

`tests/lr_tests/test_protocol_schema.py` validates every golden line against the schemas (needs
`jsonschema`, in `requirements-dev.txt`).

The Python side is `lobster_roll/device/protocol.py`: a frozen dataclass per request, reply and
event, `encode` / `decode` (device lines) / `decode_request` (host lines, for the simulator), the
`ErrorCode` and `State` enums, and `is_compatible`. A `ProtocolError` carries the code and id the
device answers a bad line with. A reply does not name its command, so `decode(line, expect=cmd)`
takes the command it answers. `tests/lr_tests/test_protocol.py` round-trips every golden line through it.

`tools/check_protocol_film_level.py` (run in CI) fails if this folder or `protocol.py` names the
hardware behind the film transport (the word list is in the script) outside a fenced block tagged
`internal` (SPEC.md §0).

See also [docs/ARCHITECTURE.md](../docs/ARCHITECTURE.md).
