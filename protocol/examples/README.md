# Golden protocol examples

Wire-exact NDJSON for the Robolobster protocol, one folder per protocol version. Every line is one
message exactly as it travels: a request (`cmd`), a reply (`ok`) or an event (`ev`). The firmware,
the client and the simulator are tested against these files; `tests/lr_tests/test_protocol_schema.py`
validates every line against `../schema/` and checks that each file hangs together.

## v1.0

| File | Shows |
|---|---|
| `<cmd>.ndjson` | One file per command (`hello`, `status`, `move`, `advance`, `stop`, `estop`, `reset`, `tension`, `zero`, `config.get`, `config.set`, `ping`): its successes, its refusals, and the events it causes. |
| `session.ndjson` | The end-to-end session of SPEC §12. |
| `events.ndjson` | `boot` reasons, `log` events and a `stopped` with `reason: "disconnect"`. |
| `unverified.ndjson` | An `"unverified"` device: every motion command refused with `NOT_CONFIGURED`, even in `ESTOP`. |
| `rejected.ndjson` | Requests the request schema rejects, each answered `BAD_ARG` or `UNKNOWN_CMD`, and the `id: null` replies to lines that could not be read (`LINE_TOO_LONG`, not JSON). |

Rules every file follows (the test enforces them):

- Each file is one connection, in wire order, starting with `hello` (after a `boot` event if the
  device has just started). After every `boot`, the next request is `hello` again.
- Request ids rise through a file. Every request gets exactly one reply, in order; only an `id: null`
  reply stands alone.
- Every accepted `move`, `advance` and `tension` ends with exactly one `done` or `stopped` whose
  `ref` is its id. `moved_mm` is the net move, and each `pos_mm` is the start position plus it.
- Every line, `\n` included, is at most 512 bytes.
- Outside `rejected.ndjson`, every request is valid against the request schema.
- Times (`eta_ms`, `uptime_ms`) follow the default settings (cruise 6 mm/s, 20 mm/s², backlash
  0.5 mm) but are illustrative: the keep-alive `ping`s a host sends every 500 ms during motion are
  shown once or twice, not at their real rate.

Between them, the files use every command, event, error code, `boot` and `stopped` reason and
config key at least once.
