# The simulator

Lobster Roll can run with no hardware: a simulated Robolobster moves a simulated strip of film, and a
simulated camera looks at it. This page is for playing with the simulator and for writing tests
against it. For connecting the app to a device by address, see
[DEVELOPMENT.md](DEVELOPMENT.md#connecting-by-address---device).

## Serving the simulator over TCP

```sh
.venv/bin/python -m lobster_roll.sim --tcp 5555
# listening on socket://127.0.0.1:5555
# control port on socket://127.0.0.1:5556
.venv/bin/python -m lobster_roll --device socket://localhost:5555
```

The simulator speaks the Robolobster protocol on the `--tcp` port, as the firmware in QEMU does. Next
to it, on the next port up, is the **control port**: it reports what the device cannot see and does
what you would do to the device by hand. `--control-port PORT` moves it, and `--control-port 0`
turns it off. With `--tcp 0` both ports are free ones picked for you, still next to each other.

When the app is given a `socket://` address, it uses the simulated camera, and the camera looks for a
control port on the next port up. If one answers, the camera follows that simulator's film. If none
does (the firmware in QEMU has no film model), the camera shows colour bars labelled "Test pattern:
this device has no film model (QEMU)."

## Control port

The Robolobster has no sensors: it cannot tell where the film is, whether it slipped, or whether a
section still holds it. The simulator knows, because it models the film (its *film truth*). The
control port reads that truth, and loads film, injects faults and restarts the device.

It takes JSON lines: one request per line, one reply per line. Every request has a `cmd` and may have
an `id`, which the reply repeats. A reply has `"ok": true` and the command's fields, or `"ok": false`
and `err`, a sentence saying what was wrong. Any number of connections can be open at once. In Python,
`lobster_roll.sim.control.ControlClient` does the talking:

```python
from lobster_roll.sim.control import ControlClient

with ControlClient("socket://localhost:5556") as control:
    control.load("35 mm", uncut=True)
    control.fault("slip:rate=0.02")
    print(control.truth()["film"]["offset_mm"])
```

### `truth`

```json
{"id": 1, "cmd": "truth"}
```

```json
{"id": 1, "ok": true, "truth": {
  "film": {"format": "35 mm", "uncut": false, "strip_mm": 228.0, "leader_mm": 0.0, "length_mm": 228.0,
           "pitch_mm": 38.0, "frames": 6, "offset_mm": -96.5, "leading_edge_mm": -96.5,
           "trailing_edge_mm": -324.5, "holders": "first", "in_gate": false, "frame_in_gate": null,
           "jammed": false, "slip_rate": 0.0},
  "device": {"state": "IDLE", "pos_mm": 0.0, "fault": null, "zeroed": false, "calibrated": false,
             "drive": "off"},
  "sections": [{"x_mm": -101.5, "steps": 0, "coil": "off", "holds_film": true},
               {"x_mm": 101.5, "steps": 0, "coil": "off", "holds_film": false}]}}
```

- `film` is the simulator truth, which is not available on the device; it is `null` when no film is
  loaded. Positions are in mm from the gate centre, forward is `+`. `offset_mm` is how far along the
  film, from its leading edge, the gate centre is (what the simulated camera draws); `holders` is
  `first`, `second`, `both` or `none`; `frame_in_gate` is the frame number centred in the gate (2.5 is
  half-way between frames 2 and 3), or `null` when the gate is empty.
- `device` is what the device itself knows: its state, its commanded position `pos_mm`, and whether
  the drive is energised.
- `sections` are the two transport sections, 203.0 mm apart: the half-steps each motor has been
  driven (signed, forward `+`), its coils, and whether it holds the film (simulator truth).

### `load`

```json
{"id": 2, "cmd": "load", "format": "35 mm", "uncut": true}
{"id": 3, "cmd": "load", "format": "120 6×7", "length_mm": 140, "leader_mm": 70}
{"id": 4, "cmd": "load", "format": "120 6×6", "frames": 3}
```

Takes the film out and feeds a new one in at the loading point, 5 mm past the first section. The reply
carries the new `truth`. `format` is one of `35 mm`, `120 6×4.5`, `120 6×6`, `120 6×7` and
`120 6×9`, and sets the pitch: 38, 47, 63, 77 or 92 mm (`advance/strategy.py`'s `PRESETS`).

- `"uncut": true` is a whole roll: `frames` (default the first value of `UNCUT_FRAMES`: 36 for 35 mm,
  16, 12, 10 and 8 for 120) times the pitch long, so 1,368 mm for 36 frames of 35 mm. It has no
  leader unless you give `leader_mm` (`UNCUT_LEADER_MM`, 0).
- Otherwise it is a cut strip: `length_mm` long, or `frames` times the pitch, or the format's default
  strip (6 frames of 35 mm, 228 mm). Its leader is `leader_mm`, none by default.
- Film is at most 2,000 mm long (`SIM_MAX_STRIP_MM`, a placeholder for the simulator, not a device
  limit) and a leader 0 to 300 mm.

The rollers stay as they were: their hidden calibration error and backlash, an injected slip and
lost steps carry over to the new film. A jam does not: it was the old film's.

### `unload`

```json
{"id": 5, "cmd": "unload"}
```

Takes the film out. The truth's `film` is `null`, no section holds anything, moves turn the rollers
and move nothing, and the camera sees an empty gate.

### `fault`

```json
{"id": 6, "cmd": "fault", "spec": "jam:at_mm=30"}
{"id": 7, "cmd": "fault", "spec": "slip:rate=0.02"}
```

Injects a fault. `spec` is the text `--fault` takes on the command line, `KIND` or
`KIND:key=value,...`, read by `parse_fault` and applied with `SimRobolobster.inject`. The kinds are
`disconnect`, `reset`, `jam`, `slip`, `stall`, `timeout`, `slow`, `garbage`, `long_line`, `busy` and
`film_end`; their parameters are in `inject`'s documentation (`lobster_roll/sim/robolobster.py`).
`garbage` and `long_line` need an app connected on the protocol port.

### `clear`

```json
{"id": 8, "cmd": "clear", "kind": "jam"}
{"id": 9, "cmd": "clear"}
```

Removes injected faults of one kind, or all of them. A jam or a slip ends; a disconnect, a restart or
the end of the film that already happened stays.

### `reset`

```json
{"id": 10, "cmd": "reset"}
```

Switches the simulated device off and on. It comes back as a new device: default settings, not
calibrated, position 0, no faults, and it sends `boot "por"` to the app. The same film is fed in
again at the loading point. The rollers' hidden calibration error and backlash stay.

### `subscribe`

```json
{"id": 11, "cmd": "subscribe"}
```

Replies `{"id": 11, "ok": true}`, then sends a line on this connection whenever the truth changes, at
most 20 a second, until the connection closes:

```json
{"ev": "truth", "truth": {"film": {...}, "device": {...}, "sections": [...]}}
```

The first line is the truth as it is now. Nothing is sent while nothing changes. Use a connection of
its own for it (`ControlClient.subscribe(on_truth)` opens one).
