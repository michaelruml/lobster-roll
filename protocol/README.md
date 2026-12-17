# Robolobster protocol

The versioned protocol between Lobster Roll and the Robolobster film transport: the written spec,
the JSON Schemas for every message and golden message examples that both sides are tested against.

| Path | What it is |
|---|---|
| [SPEC.md](SPEC.md) | The protocol, v1.0: framing, handshake, versioning, commands, events, error codes, states and safety rules. The source of truth. |
| [schema/](schema/) | JSON Schemas (draft 2020-12): `request`, `reply` and `event.schema.json`, with a `oneOf` branch per command or event. They refer to each other by `$id`, so load all three into one registry. A request the schema rejects is always answered `BAD_ARG` or `UNKNOWN_CMD`; ranges that depend on the device's `limits` are left to the device. |
| [examples/v1.0/](examples/) | Golden NDJSON examples, one file per command plus a few scenarios ([examples/README.md](examples/README.md)). |

`tests/lr_tests/test_protocol_schema.py` validates every golden line against the schemas (needs
`jsonschema`, in `requirements-dev.txt`).

See also [docs/ARCHITECTURE.md](../docs/ARCHITECTURE.md).
