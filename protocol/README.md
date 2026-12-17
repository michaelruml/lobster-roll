# Robolobster protocol

The versioned protocol between Lobster Roll and the Robolobster film transport: the written spec,
the JSON Schemas for every message and golden message examples that both sides are tested against.

| Path | What it is |
|---|---|
| [SPEC.md](SPEC.md) | The protocol, v1.0: framing, handshake, versioning, commands, events, error codes, states and safety rules. The source of truth. |
| `schema/` | JSON Schemas (draft 2020-12) for requests, replies and events. Added in a later task. |
| `examples/v1.0/` | Golden NDJSON examples, one file per command. Added in a later task. |

See also [docs/ARCHITECTURE.md](../docs/ARCHITECTURE.md).
