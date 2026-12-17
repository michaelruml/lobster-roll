# Robolobster protocol v1.0

The protocol between a host (Lobster Roll, the simulator's test client, a bench tool) and
**Robolobster**, the film transport. It is the contract that the firmware (`firmware/`), the client
(`lobster_roll/device/`) and the simulator (`lobster_roll/sim/`) are each tested against. The JSON
Schemas in `schema/` and the golden examples in `examples/v1.0/` follow this document; when they
disagree with it, this document wins and they are fixed.

Status: **v1.0**, written 2026-12-17. No value marked *est.* has been measured on a bench yet.

## 0. Scope and wording

- **The protocol is film-level only.** Every command, field and event talks about the film: how far
  it moves, how fast, where it is. The protocol never names the parts that move it, and a host can
  never address one of them on its own. How the firmware turns a film move into drive steps
  (calibration, the two transport sections, the hand-over between them) is its own business and
  lives behind the opaque `calib` block (§8).
- **The device always calls itself `Robolobster`**: in the `hello` reply and in its USB product
  string.
- **Forward** (positive `mm`) is the direction the film travels away from the entry side, the
  direction it is loaded in. **Reverse** is negative `mm`.
- Values marked *est.* are estimates, to be tuned on the bench. A later minor version may change a
  default, never a meaning.
- Firmware-only remarks sit in fenced blocks tagged `internal`, like this one. They explain the
  film-level rules to the firmware author and are not part of the wire contract. They are the only
  place the document names the hardware behind the film transport; `tools/check_protocol_film_level.py`
  enforces that.

```internal
Internal: a fenced block whose info string is "internal" is a firmware note. Words naming the
hardware (the two steppers, the driver boards, their pins, the two transport sections by side) may
appear only inside such a block.
```

## 1. Transport and framing

| Link | Where |
|---|---|
| USB CDC-ACM (TinyUSB on the USB-OTG peripheral) | the real device; appears on a Mac as `/dev/cu.usbmodem<serial>` |
| TCP (`socket://host:port`) or RFC2217 (`rfc2217://host:port`) | emulation: the simulator server, QEMU, Wokwi |
| In-memory (`loop://` or a direct object) | tests |

- **Encoding:** UTF-8 **NDJSON**. Every message is one JSON object on one line, terminated by `\n`
  (0x0A).
- **Line length:** at most **512 bytes, including the `\n`**, in both directions. A receiver that
  reads more than 512 bytes without a `\n` discards everything up to and including the next `\n`.
  The device then answers with an error reply `LINE_TOO_LONG` (with `"id": null`, §2.2). A host that
  receives an overlong line from the device discards it and logs it.
- A `\r` immediately before the `\n` is removed, so a person can type into a serial terminal.
  Empty lines are ignored (but still count as traffic for the keep-alive, §9).
- Every message is a JSON **object**. Numbers are JSON numbers; distances are in millimetres and
  reported by the device to 0.001 mm; times are integer milliseconds.
- **No CRC.** USB bulk transfers are CRC-checked and retried by the hardware, and TCP is reliable.
  If the protocol ever runs over a raw UART or BLE, an optional `"crc"` field is added in a minor
  version instead of changing the framing.
- After a desync (a partial line when a port opens), the receiver resynchronises on the next `\n`.

## 2. Requests, replies and events

### 2.1 Requests (host → device)

```json
{"id": 7, "cmd": "move", "mm": 38.0}
```

| Field | Type | Rule |
|---|---|---|
| `id` | integer, 1 … 2147483647 | Chosen by the host and echoed in the reply. The host increments it per request and wraps to 1. |
| `cmd` | string | The command name (§5). |
| others | per command | Arguments. Unknown fields are ignored. |

The device handles requests one at a time, in the order received, and replies in the same order.
**Every reply is sent as soon as the request is handled; nothing waits for the film to stop moving.**
The end of a motion is reported by an event (§6).

### 2.2 Replies (device → host)

Success:

```json
{"id": 7, "ok": true, "state": "MOVING", "eta_ms": 6633, "moved_mm": 38.0}
```

Failure:

```json
{"id": 8, "ok": false, "err": "BUSY", "msg": "a move is running"}
```

| Field | Type | Rule |
|---|---|---|
| `id` | integer, or `null` | The request's `id`. `null` only when the device could not read one: `LINE_TOO_LONG`, a line that is not JSON, or a JSON value that is not an object or whose `id` is missing or not an integer. |
| `ok` | boolean | `true` for success, `false` for an error. |
| `err` | string | Only when `ok` is `false`: one of the error codes in §7. |
| `msg` | string | Only when `ok` is `false`: a short English explanation for logs. Hosts never parse it. |
| others | per command | Result fields (§5). An error reply may carry extra fields too (`PROTO_VERSION` adds `proto`). |

### 2.3 Events (device → host, unsolicited)

```json
{"ev": "done", "ref": 7, "moved_mm": 38.0, "pos_mm": 38.0}
```

An event has an `ev` string and **no `id`**. Events may arrive between any two replies. §6 lists
them.

### 2.4 Unknown and malformed input

| Input | Device answer |
|---|---|
| a line over 512 bytes | `LINE_TOO_LONG`, `id: null` |
| not valid UTF-8 or not valid JSON | `BAD_ARG`, `id: null` |
| valid JSON but not an object, or no integer `id` | `BAD_ARG`, `id: null` |
| an object with an `id` but no string `cmd` | `BAD_ARG` with that `id` |
| an unknown `cmd` | `UNKNOWN_CMD` |
| a known `cmd` with a missing or wrongly typed argument, or a value outside its range | `BAD_ARG` (or `LIMIT`, where §5 says so) |
| unknown fields in an otherwise valid request | ignored |

The host likewise ignores unknown fields in replies and events, and ignores an event whose `ev` it
does not know.

## 3. Handshake

After opening the port, the host sends `hello` before anything else:

```json
{"id": 1, "cmd": "hello", "proto": "1.0", "client": "Lobster Roll 0.1.0"}
```

| Argument | Type | Rule |
|---|---|---|
| `proto` | string `"major.minor"` | The protocol version the host speaks. |
| `client` | string, ≤ 64 characters | The host's name and version, for the device's log. |

The device answers `hello` **in every state**, including `MOVING`, `ESTOP` and `FAULT`, and
`hello` never changes the state. A successful reply:

```json
{"id": 1, "ok": true, "device": "Robolobster", "fw": "0.1.0", "proto": "1.0", "hw": "AIO-A",
 "serial": "F412FA6B1C30", "caps": ["status", "move", "raw", "advance", "stop", "estop", "reset",
 "tension", "zero", "config", "ping"], "calibrated": false,
 "limits": {"max_move_mm": 250, "max_speed_mm_s": 9, "max_tension_mm": 2, "pitch_mm": [10, 120]}}
```

(Shown wrapped; on the wire it is one line.)

| Field | Type | Meaning |
|---|---|---|
| `device` | string | Always `"Robolobster"`. A host refuses any other value. |
| `fw` | string, SemVer | Firmware version, independent of `proto`. |
| `proto` | string `"major.minor"` | The protocol version the device speaks. |
| `hw` | string | Hardware revision. |
| `serial` | string | Unique per unit; the same as the USB serial number (§11). |
| `caps` | list of strings | What this device offers (§4.1). |
| `calibrated` | boolean | `false` while the `calib` block is the firmware's built-in estimate, so the app can prompt for calibration; `true` once a measured block has been written with `config.set calib`. |
| `limits.max_move_mm` | number | Largest `|mm|` for one `move`, and the largest `advance` distance. |
| `limits.max_speed_mm_s` | number | Highest film speed the firmware will run. |
| `limits.max_tension_mm` | number | Largest `tension` take-up. |
| `limits.pitch_mm` | [min, max] | Range accepted for the `pitch_mm` setting. |

### 3.1 Unverified devices

A device whose transport wiring has not been verified on the bench reports `"unverified"` in
`caps`. Such a device answers every motion command (`move`, `advance`, `tension`) with
`NOT_CONFIGURED`. Every other command works as normal, so the app can connect, show the firmware
version and explain why the device cannot move film yet.

```internal
Internal: "unverified" is reported while BOARD_PINMAP_VERIFIED is 0, i.e. while the pin-to-IN order
and the direction of each 28BYJ-48 stepper (GPIO 1, 2, 4, 5 for the left nip, GPIO 10-13 for the
right nip) are still unmeasured guesses. Driving the steppers with a wrong coil sequence would buzz
or turn them the wrong way, so motion stays refused until the bench session sets the constants.
```

## 4. Versioning

1. `proto` is `"major.minor"`. This document is **1.0**.
2. **Major mismatch:** if the `proto` in `hello` has a different major number from the device's,
   the device answers with `PROTO_VERSION` and adds its own version:
   `{"id":1,"ok":false,"err":"PROTO_VERSION","msg":"device speaks 1.0","proto":"1.0"}`. The host
   then tells the user which side to update. A host that receives a successful `hello` reply with a
   different major `proto` treats it the same way and disconnects.
3. **Minor versions are additive only:** new commands, new optional arguments, new reply or event
   fields, new events, new error codes, new `caps` values. A minor version never removes a field,
   changes a meaning or changes a type. Both sides ignore unknown fields, so a 1.0 host works with a
   1.3 device and the other way round.
4. An unknown command is answered with `UNKNOWN_CMD`.
5. **The host decides which features to offer from `caps`**, never from version arithmetic.
6. `fw` is SemVer and is independent of `proto`.
7. After a `boot` event (§6) the host must send `hello` again before any other command. Every
   earlier position, setting cache and pending request is void.

### 4.1 Capabilities in v1.0

| Value | Meaning |
|---|---|
| `status`, `move`, `advance`, `stop`, `estop`, `reset`, `tension`, `zero`, `ping` | The command of that name is available. |
| `raw` | `move` accepts `raw: true` (§5.3). |
| `config` | `config.get` and `config.set` are available. |
| `log` | The device emits `log` events (debug builds). |
| `unverified` | Motion commands are refused with `NOT_CONFIGURED` (§3.1). |

`hello` is always available and is not listed.

## 5. Commands

Every command below is a request `{"id": n, "cmd": "<name>", ...arguments}`. "Allowed in" lists the
states in which the command can succeed; §10 gives the error for every other state.

| Command | Arguments | Success reply fields | Allowed in |
|---|---|---|---|
| `hello` | `proto`, `client` | §3 | every state |
| `status` | none | `state`, `pos_mm`, `zeroed`, `drive`, `fault`, `calibrated`, `uptime_ms` | every state |
| `move` | `mm`, `speed_mm_s?`, `raw?` | `state`, `eta_ms`, `moved_mm` | `IDLE` |
| `advance` | `frames?` (default 1) | `state`, `eta_ms`, `moved_mm` | `IDLE` |
| `stop` | none | `state` | every state |
| `estop` | none | `state` | every state |
| `reset` | none | `state`, `pos_mm` | `IDLE`, `ESTOP`, `FAULT` |
| `tension` | `mm?` | `state`, `eta_ms`, `moved_mm` | `IDLE` |
| `zero` | none | `pos_mm` | `IDLE` |
| `config.get` | `key` | `key`, `value` | every state |
| `config.set` | `key`, `value` | `key`, `value` | `IDLE`, `ESTOP`, `FAULT` |
| `ping` | none | `pong` | every state |

### 5.1 `status`

```json
{"id": 4, "cmd": "status"}
{"id": 4, "ok": true, "state": "IDLE", "pos_mm": 38.0, "zeroed": true, "drive": "off",
 "fault": null, "calibrated": false, "uptime_ms": 81234}
```

(The reply is shown wrapped.)

| Field | Type | Meaning |
|---|---|---|
| `state` | string | One of the states in §10. |
| `pos_mm` | number | The **commanded** film position since the last `zero` (§8). Not measured. |
| `zeroed` | boolean | `false` after `boot` and after a `reset` from `ESTOP` or `FAULT`, until the next `zero`. |
| `drive` | `"on"` or `"off"` | Whether the transport is energised (§9). `"off"` in every state except `MOVING` and `STOPPING`. |
| `fault` | string or `null` | The code of the current fault while in `FAULT`, otherwise `null`. |
| `calibrated` | boolean | As in `hello`. |
| `uptime_ms` | integer | Milliseconds since boot. |

### 5.2 `move`

Move the film by `mm` (positive forward, negative reverse).

| Argument | Type | Rule |
|---|---|---|
| `mm` | number | Required. `|mm|` above `limits.max_move_mm` gives `LIMIT`. `0` is accepted and ends at once with `done`. |
| `speed_mm_s` | number > 0 | Optional cruise speed. Default: the `cruise_mm_s` setting. A value above `limits.max_speed_mm_s` is **clamped** to it, not refused; `0` or below gives `BAD_ARG`. |
| `raw` | boolean | Optional, default `false`. See §5.3. |

The reply comes as soon as the move starts:

```json
{"id": 7, "ok": true, "state": "MOVING", "eta_ms": 6633, "moved_mm": 38.0}
```

- `eta_ms` is the time the whole profile takes, including any overshoot and forward finish. At the
  defaults a 38 mm move is two 0.3 s ramps plus 36.2 mm at 6 mm/s: 6633 ms.
- `moved_mm` is the **net** film move the device will make: `mm`, rounded to whole drive steps.
- The move ends with exactly one `done` or `stopped` event whose `ref` is this request's `id`.

**Reverse moves always finish forward.** A negative move runs past the target in reverse by an
overshoot of `max(2 × backlash_mm, 1 mm)`, then comes forward by the same amount, so every move ends
with the drive train loaded in the forward direction and the next forward move starts without lost
travel. The overshoot is not counted against `max_move_mm` and is not part of `moved_mm`: a
`{"mm": -38}` move with `backlash_mm` 0.5 runs 39 mm in reverse and 1 mm forward, and reports
`moved_mm: -38.0`.

Forward moves need no overshoot.

```internal
Internal: the backlash is the play in each 28BYJ-48 gearbox plus the loose printed coupler between
the motor shaft and the drive roller (LH-AIO §2, est. 0.3-1 mm of film).
```

### 5.3 Raw moves (`raw: true`, decision D9)

`raw: true` exists **only for measuring the backlash**. For that one move the device makes **no
overshoot and no forward finish**: the film moves exactly `mm` and the drive train stays loaded in
whichever direction the move ran.

- A raw move is limited to **10 mm in either direction**; `|mm|` above 10 gives `LIMIT`, whatever
  `max_move_mm` says.
- A raw move stores nothing. `backlash_mm`, `pretension_mm` and every other setting are unchanged,
  and every later non-raw move follows the normal rules, including the pre-tension rule (§8).
- `moved_mm` is the net move, as for any move.

**Never set `backlash_mm` to 0 to measure backlash.** If the link drops in the middle of the
measurement, the device keeps the 0 and every later reverse move ends with the drive train unloaded.
Use `raw: true` instead; it cannot outlive the move.

### 5.4 `advance`

`{"id": n, "cmd": "advance", "frames": 1}` moves the film forward by `frames × pitch_mm`.

- `frames` is an integer ≥ 1, default 1.
- If `pitch_mm` has not been set (it is `null` after a fresh flash), the answer is `NOT_CONFIGURED`.
- If `frames × pitch_mm` is above `limits.max_move_mm`, the answer is `LIMIT`.
- Otherwise it behaves exactly like `move` with `mm = frames × pitch_mm` at the cruise speed: the same
  reply, and it ends with `done` or `stopped`.

### 5.5 `stop`

A **ramped** stop: the film decelerates along the acceleration ramp and stops.

- In `MOVING`: the reply is `{"state": "STOPPING"}`, and the motion then ends with a `stopped`
  event (`reason: "stop"`). The device returns to `IDLE`.
- In `STOPPING`: the reply is `{"state": "STOPPING"}`; nothing else changes.
- In any other state: the reply gives the current state and nothing changes.

### 5.6 `estop`

An **immediate, latched** stop: no ramp, and the transport is de-energised at once (target 10 ms).

- From any state the device enters `ESTOP`, replies `{"state": "ESTOP"}` and emits an `estop`
  event. A motion that was running also ends with a `stopped` event (`reason: "estop"`).
- While latched, `move`, `advance`, `tension` and `zero` are refused with `ESTOP`. Only `reset`
  leaves `ESTOP`.
- E-stop is a host command over the same USB link: **the hardware has no e-stop button.** If the
  link itself is down, the protection is the keep-alive and the DTR stop (§9).

### 5.7 `reset`

Clears an e-stop or a fault.

- From `ESTOP` or `FAULT`: the device enters `IDLE`, `fault` becomes `null`, `pos_mm` is set to 0
  and `zeroed` to `false`. The film may have moved by an unknown amount (an e-stop skips the ramp),
  so the old position is void. The reply is `{"state": "IDLE", "pos_mm": 0.0}`.
- From `IDLE`: nothing changes; the reply gives the current state and position.
- In `MOVING` or `STOPPING`: `BUSY`.

### 5.8 `tension`

An **internal service command**: it briefly pulls the film taut between the two transport sections
and does not change the net film position. The calibration wizard and bench tools use it; **the app
never shows it as a user control.**

- `mm` is optional, default `pretension_mm`. It must be > 0 and at most `limits.max_tension_mm`
  (2 mm, est.); a larger value gives `LIMIT`.
- The reply is `{"state": "MOVING", "eta_ms": ..., "moved_mm": 0.0}`; it ends with a `done` event with
  `moved_mm: 0.0` (or `stopped`), and `pos_mm` is unchanged.

```internal
Internal: tension turns the downstream nip forward by mm while the upstream nip holds still, taking
up slack in the film between the two nips. The cap keeps the O-rings from being forced to slip.
```

### 5.9 `zero`

Sets `pos_mm` to 0 at the current film position and `zeroed` to `true`, because the user or the
camera has just centred a frame. **`zero` replaces "home":** there is no sensor to home against.
Reply: `{"pos_mm": 0.0}`.

### 5.10 `config.get` and `config.set`

Film-level settings, stored on the device (non-volatile, so they survive a reboot).

```json
{"id": 9, "cmd": "config.set", "key": "pitch_mm", "value": 38.0}
{"id": 9, "ok": true, "key": "pitch_mm", "value": 38.0}
{"id": 10, "cmd": "config.get", "key": "backlash_mm"}
{"id": 10, "ok": true, "key": "backlash_mm", "value": 0.5}
```

| Key | Type | Range | Default (est.) | Meaning |
|---|---|---|---|---|
| `pitch_mm` | number or `null` | `limits.pitch_mm` | `null` (unset) | Distance of one `advance` frame. |
| `cruise_mm_s` | number | > 0, ≤ `limits.max_speed_mm_s` | 6 | Default move speed. |
| `accel_mm_s2` | number | > 0, ≤ 50 | 20 | Acceleration and deceleration of every ramp. |
| `backlash_mm` | number | 0 … 5 | 0.5 | Drive-train play; sets the reverse overshoot (§5.2) and the pre-tension after a change of direction (§8). |
| `pretension_mm` | number | 0 … `limits.max_tension_mm` | 0.1 | Slack taken up at the start of a move in an unchanged direction; the default `tension` distance. |
| `lead_pct` | number | 0 … 2 | 0.3 | How far, in percent, the section pulling the film runs ahead of the section feeding it (§8). |
| `calib` | string | ≤ 400 characters | built-in estimate | An **opaque calibration block** written by the calibration wizard. The host never interprets it outside the wizard; its format (version 2, 32 characters) is in [CALIB.md](CALIB.md). Writing a measured block makes `calibrated` `true` and sets `backlash_mm` to the measured value; a block the device cannot read is refused with `BAD_ARG`. |

- `config.get` with an unknown key, or `config.set` with an unknown key, a wrongly typed value or a
  value outside its range, gives `BAD_ARG`. (Unlike `speed_mm_s` on a move, a setting is never
  clamped.)
- `config.set` replies with the value as stored. It is refused with `BUSY` in `MOVING` and
  `STOPPING`, so a move never runs with half-changed settings.

### 5.11 `ping`

The keep-alive (§9). `{"id": n, "cmd": "ping"}` is answered `{"id": n, "ok": true, "pong": true}`
in every state.

### 5.12 Defaults and limits

All estimates, to be tuned on the bench:

| Item | Value |
|---|---|
| `limits.max_move_mm` | 250 (covers the 203 mm loading run and the longest frame pitch of about 95 mm, 6×9) |
| `limits.max_speed_mm_s` | 9 |
| `limits.max_tension_mm` | 2 |
| `limits.pitch_mm` | [10, 120] |
| `cruise_mm_s` | 6 |
| `accel_mm_s2` | 20 |
| `backlash_mm` | 0.5 |
| `pretension_mm` | 0.1 |
| `lead_pct` | 0.3 |
| raw move cap | 10 mm |

Calibration and loading use moves up to `max_move_mm`; the app's jog buttons stay at 1 mm and 10 mm.

## 6. Events

| Event | Fields | When |
|---|---|---|
| `boot` | `reason`: `"por"` (power-on), `"wdt"` (watchdog), `"brownout"`, `"sw"` (software restart) | Once after every start, before anything else. The host must `hello` again (§4). |
| `done` | `ref`, `moved_mm`, `pos_mm` | A `move`, `advance` or `tension` ran to the end. |
| `stopped` | `ref`, `moved_mm`, `pos_mm`, `reason` | A motion ended early. `reason`: `"stop"`, `"estop"`, `"host_timeout"`, `"timeout"`, `"disconnect"`. |
| `estop` | `pos_mm` | The device entered `ESTOP`. |
| `fault` | `code`, `msg?` | The device entered `FAULT`. `code` is an error code from §7 (`HOST_TIMEOUT` or `TIMEOUT` in v1.0). |
| `log` | `level` (`"debug"`, `"info"`, `"warn"`, `"error"`), `msg` | Debug builds only (`caps` has `"log"`). For people, not programs. |

- `ref` is the `id` of the request that started the motion.
- `moved_mm` is the **net** film move actually made, after any overshoot and forward finish. It
  equals the reply's `moved_mm` for `done`, and is smaller in size for `stopped`.
- `pos_mm` is the commanded position after the event.
- **Every accepted motion ends with exactly one `done` or `stopped` event.** A `stopped` caused by a
  fault comes before the `fault` event; one caused by an e-stop comes after the `estop` event.

## 7. Error codes

| Code | Meaning | Sent as |
|---|---|---|
| `BUSY` | The command needs `IDLE` and a motion is running (`MOVING` or `STOPPING`). | reply |
| `BAD_ARG` | Missing, wrongly typed or out-of-range argument; unknown `config` key; input that is not a JSON object with an integer `id`. | reply |
| `LIMIT` | A distance over its cap: `move` above `max_move_mm`, a raw move above 10 mm, `advance` above `max_move_mm`, `tension` above `max_tension_mm`. | reply |
| `ESTOP` | Motion or `zero` refused because the e-stop is latched. | reply |
| `FAULT` | Motion or `zero` refused because the device is in `FAULT`. | reply |
| `UNKNOWN_CMD` | The `cmd` is not known to this device. | reply |
| `PROTO_VERSION` | `hello` with a different major version; the reply adds the device's `proto`. | reply |
| `LINE_TOO_LONG` | A line over 512 bytes was discarded. | reply, `id: null` |
| `TIMEOUT` | A motion ran past its time limit (§9). | `fault` code |
| `NOT_CONFIGURED` | Motion refused on an `"unverified"` device (§3.1), or `advance` with no `pitch_mm`. | reply |
| `HOST_TIMEOUT` | The host fell silent during motion (§9). | `fault` code |

When several errors apply, the device reports the first in this order: `BAD_ARG`, `NOT_CONFIGURED`
(unverified device), `ESTOP`, `FAULT`, `BUSY`, `LIMIT`, `NOT_CONFIGURED` (no pitch).

## 8. Position and sensing

- **There are no sensors.** No film sensor, no end stop, no encoder. `done` means the device made
  the steps for the move, **not that the film moved**. The host must detect a jam, slip, missing
  film and the end of the film from the camera image.
- **`pos_mm` is the commanded position**: the sum of the net `moved_mm` of every motion since the
  last `zero` (or since `boot` or `reset`). The real film position can differ by the lead and by the
  calibration error, because the device cannot tell which transport section is holding the film at
  any moment.
- The firmware keeps the film taut on its own: the section pulling the film runs `lead_pct` ahead of
  the section feeding it, and at the start of a move the pulling section starts `pretension_mm`
  early in an unchanged direction, or `backlash_mm` early after a change of direction. "Pulling"
  means in the current direction of travel.

```internal
Internal: Robolobster has two nips 203.0 mm apart, each a 28BYJ-48 stepper on a ULN2003 board
driving an O-ring roller (LH-AIO §3-§5). A 6-frame 35 mm strip (228 mm) is held by the upstream nip
for frames 1-3, by both for about 25 mm of travel, then by the downstream nip alone. The per-nip
film mm per step, the trim between the nips, the coil direction and the pin order live inside
calib or in board_config.h; the protocol never exposes them. The downstream nip (by direction of
travel) is the one that leads by lead_pct and starts pretension_mm early.
```

## 9. Safety rules

| Rule | Value (est.) |
|---|---|
| **Drive off unless moving.** The transport is de-energised in every state except `MOVING` and `STOPPING`: at boot, when idle, in `ESTOP` and in `FAULT`. After a motion ends it is de-energised within 50 ms (est.). | `status.drive` |
| **Keep-alive.** During motion (`MOVING` and `STOPPING`) the host sends a line at least every **500 ms**: `ping`, `status` or any other request; any complete line counts. After **1.5 s** with no line, the device stops (ramped), ends the motion with `stopped` (`reason: "host_timeout"`), enters `FAULT` and emits `fault` with `code: "HOST_TIMEOUT"`. Idle needs no keep-alive. | 500 ms / 1.5 s |
| **Disconnect.** When the host drops DTR (closes the port) or the USB bus is suspended, the device stops **immediately** (no ramp) and ends the motion with `stopped` (`reason: "disconnect"`), returning to `IDLE`. The TCP and QEMU builds have no DTR and rely on the keep-alive. | |
| **Per-move cap.** `|mm|` ≤ `max_move_mm` (250 mm); a raw move ≤ 10 mm. | `LIMIT` |
| **Time limit.** Each motion must finish within its profile time × 1.5 + 1 s. Past that, the device stops immediately, ends the motion with `stopped` (`reason: "timeout"`), enters `FAULT` and emits `fault` with `code: "TIMEOUT"`. | |
| **Speed and acceleration clamp.** The firmware never exceeds `max_speed_mm_s` or the `accel_mm_s2` ceiling, whatever the host asks, because a stalled drive loses steps silently. | 9 mm/s, 50 mm/s² |
| **E-stop.** Highest-priority handler, latched until `reset` (§5.6). It is a host command; there is no e-stop button. If the link is down, the keep-alive and the DTR stop protect the film. **Pulling the USB-C cable removes all power from the transport.** | 10 ms target |
| **Firmware health.** A task watchdog guards the motion and USB tasks; a watchdog reset reboots the device with `boot` `reason: "wdt"`. | |
| **Brown-out.** The brown-out detector reboots the device with `boot` `reason: "brownout"`, so the app can say that the USB port could not supply enough current. | |
| **Radio.** Wi-Fi and Bluetooth are never started. | |

```internal
Internal: "drive off" means the coils of both 28BYJ-48 steppers are switched off (all ULN2003 inputs
low). The coils are energised only in MOVING and STOPPING, and switched off within 50 ms (est.) of
the last step, at boot, when idle, in ESTOP and in FAULT. This saves about 0.4 A on a 500 mA USB port
(LH-AIO §1) and the heat in the motors; the gearbox holds the film. The USB-C cable is the only
power source, so pulling it removes motor power.
```

Host-side rules (informative; the client implements them): a reply is expected within 2 s, and
`done` or `stopped` within the reply's `eta_ms` + 2 s. On a timeout the host sends `stop`, then
`status`; if still nothing arrives, it closes the port and reconnects.

## 10. States

| State | Meaning | Drive |
|---|---|---|
| `IDLE` | Ready. No motion. | off |
| `MOVING` | A `move`, `advance` or `tension` is running. | on |
| `STOPPING` | A ramped stop is decelerating. | on |
| `ESTOP` | Latched e-stop. Motion and `zero` refused with `ESTOP`. | off |
| `FAULT` | A fault (`HOST_TIMEOUT`, `TIMEOUT`). Motion and `zero` refused with `FAULT`. | off |

The device starts in `IDLE` after `boot`.

### 10.1 Transition table

| From | Trigger | To | Messages |
|---|---|---|---|
| (power-on or restart) | boot finished | `IDLE` | `boot` event |
| `IDLE` | `move`, `advance` or `tension` accepted | `MOVING` | reply `state: "MOVING"` |
| `MOVING` | profile finished | `IDLE` | `done` |
| `MOVING` | `stop` | `STOPPING` | reply `state: "STOPPING"` |
| `STOPPING` | ramp finished | `IDLE` | `stopped` (`reason: "stop"`) |
| `MOVING`, `STOPPING` | keep-alive lapse (1.5 s) | `STOPPING`, then `FAULT` | `stopped` (`"host_timeout"`), then `fault HOST_TIMEOUT` |
| `MOVING`, `STOPPING` | time limit passed | `FAULT` | `stopped` (`"timeout"`), then `fault TIMEOUT` |
| `MOVING`, `STOPPING` | DTR drop or USB suspend | `IDLE` | `stopped` (`"disconnect"`) |
| any | `estop` | `ESTOP` | reply `state: "ESTOP"`, `estop`, then `stopped` (`"estop"`) if a motion was running |
| `ESTOP`, `FAULT` | `reset` | `IDLE` | reply `state: "IDLE"`; `pos_mm` 0, `zeroed` false |
| `IDLE` | `reset` | `IDLE` | reply, no change |
| `IDLE`, `ESTOP`, `FAULT` | `stop` | unchanged | reply with the current state |
| `STOPPING` | `stop` | `STOPPING` | reply `state: "STOPPING"` |
| any | watchdog or brown-out | (restart) | `boot` with `reason` `"wdt"` or `"brownout"` |

### 10.2 What each state accepts

| Command | `IDLE` | `MOVING` | `STOPPING` | `ESTOP` | `FAULT` |
|---|---|---|---|---|---|
| `hello`, `status`, `ping`, `config.get` | ok | ok | ok | ok | ok |
| `move`, `advance`, `tension` | ok | `BUSY` | `BUSY` | `ESTOP` | `FAULT` |
| `zero` | ok | `BUSY` | `BUSY` | `ESTOP` | `FAULT` |
| `config.set` | ok | `BUSY` | `BUSY` | ok | ok |
| `stop` | ok (no-op) | ok | ok | ok (no-op) | ok (no-op) |
| `estop` | ok | ok | ok | ok | ok |
| `reset` | ok (no-op) | `BUSY` | `BUSY` | ok | ok |

On an `"unverified"` device, `move`, `advance` and `tension` give `NOT_CONFIGURED` in every state.

## 11. USB identity

| Descriptor | Value |
|---|---|
| Manufacturer | `Lobster Holder` |
| Product | **`Robolobster`** |
| Serial number | unique per unit, from the eFuse MAC (12 upper-case hex digits); the same as `hello.serial` |
| VID / PID | **to be decided**: 0x303A with a free PID from Espressif (espressif/usb-pids, by pull request), or 0x1209 from pid.codes (needs public firmware and hardware sources). Until then the firmware uses Espressif's TinyUSB default. |

The host finds the device by VID/PID and product string, and **always confirms with `hello`**
before trusting it.

## 12. A session, end to end

```text
→ {"id":1,"cmd":"hello","proto":"1.0","client":"Lobster Roll 0.1.0"}
← {"id":1,"ok":true,"device":"Robolobster","fw":"0.1.0","proto":"1.0","hw":"AIO-A","serial":"F412FA6B1C30","caps":["status","move","raw","advance","stop","estop","reset","tension","zero","config","ping"],"calibrated":false,"limits":{"max_move_mm":250,"max_speed_mm_s":9,"max_tension_mm":2,"pitch_mm":[10,120]}}
→ {"id":2,"cmd":"config.set","key":"pitch_mm","value":38.0}
← {"id":2,"ok":true,"key":"pitch_mm","value":38.0}
→ {"id":3,"cmd":"zero"}
← {"id":3,"ok":true,"pos_mm":0.0}
→ {"id":4,"cmd":"advance","frames":1}
← {"id":4,"ok":true,"state":"MOVING","eta_ms":6633,"moved_mm":38.0}
→ {"id":5,"cmd":"ping"}                      (every 500 ms while moving)
← {"id":5,"ok":true,"pong":true}
← {"ev":"done","ref":4,"moved_mm":38.0,"pos_mm":38.0}
→ {"id":6,"cmd":"move","mm":-38.0}
← {"id":6,"ok":true,"state":"MOVING","eta_ms":7247,"moved_mm":-38.0}
← {"ev":"done","ref":6,"moved_mm":-38.0,"pos_mm":0.0}
→ {"id":7,"cmd":"move","mm":38.0}
← {"id":7,"ok":true,"state":"MOVING","eta_ms":6633,"moved_mm":38.0}
→ {"id":8,"cmd":"move","mm":38.0}
← {"id":8,"ok":false,"err":"BUSY","msg":"a move is running"}
→ {"id":9,"cmd":"stop"}
← {"id":9,"ok":true,"state":"STOPPING"}
← {"ev":"stopped","ref":7,"moved_mm":12.4,"pos_mm":12.4,"reason":"stop"}
```

The golden examples in `examples/v1.0/` cover every command and the cases above.
