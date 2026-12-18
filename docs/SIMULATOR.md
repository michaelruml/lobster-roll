# The simulator

Lobster Roll can run with no hardware: a simulated Robolobster moves a simulated strip of film, and a
simulated camera looks at it. This page is for playing with the simulator and for writing tests
against it. For connecting the app to a device by address, see
[DEVELOPMENT.md](DEVELOPMENT.md#connecting-by-address---device).

## The launchers and the badge

Two files in the repository's top folder start the simulators with a double-click in Finder:

- `run-lobster-roll-sim.command` starts Lobster Roll on the in-process simulator
  (`LOBSTER_ROLL_SIMULATE=1`). Its **Simulator** menu has *Show Simulator…*, which opens the
  Simulator window on that simulator.
- `run-robolobster-sim.command` starts a simulator on TCP port 5555 with its Simulator window
  (`python -m lobster_roll.sim --gui --tcp 5555`) and prints the address to give the app:
  `.venv/bin/python -m lobster_roll --device socket://localhost:5555`.

Whenever the app is connected to a simulator, in process or over TCP, the Capture page shows a
**Simulated Robolobster** badge under the firmware line, with the tooltip "Lobster Roll is connected to
a simulator, not to a real Robolobster.", and the window title reads "Lobster Roll (simulated
Robolobster)". A real Robolobster never gets the badge. The firmware in QEMU is not a simulator: it
gets "Robolobster firmware in QEMU" in the same place instead (any device at a `socket://` address
whose `hello` does not name the simulator; a real Robolobster is on a USB serial port). The badge
goes when the link closes.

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
             "drive": "off", "linked": true, "faults": {}, "faults_injected": 0},
  "sections": [{"x_mm": -101.5, "steps": 0, "coil": "off", "holds_film": true},
               {"x_mm": 101.5, "steps": 0, "coil": "off", "holds_film": false}]}}
```

- `film` is the simulator truth, which is not available on the device; it is `null` when no film is
  loaded. Positions are in mm from the gate centre, forward is `+`. `offset_mm` is how far along the
  film, from its leading edge, the gate centre is (what the simulated camera draws); `holders` is
  `first`, `second`, `both` or `none`; `frame_in_gate` is the frame number centred in the gate (2.5 is
  half-way between frames 2 and 3), or `null` when the gate is empty.
- `device` is what the device itself knows: its state, its commanded position `pos_mm`, and whether
  the drive is energised. Next to it, from the simulator: `linked` (a host is connected; a
  `disconnect` fault ends it), `faults`, the injected faults still in force (`armed` ones waiting for
  their `at_mm`, `jam`, `slip_rate`, `stall_steps`, `timeout`, `slow_ms`, `busy`; one-shot faults that
  already happened are not listed), and `faults_injected`, how many faults were injected so far.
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

## The Simulator window

`lobster_roll/sim/window.py` is a window on the simulator, built from DumbConvert's own panels and
controls. Open it with `python -m lobster_roll.sim --gui [--tcp PORT]` (it serves the simulator,
by default on port 5555, and opens the window on its control port; closing the window stops the
simulator), or, in the app with `LOBSTER_ROLL_SIMULATE=1`, from **Simulator › Show Simulator…** or
the **Simulator…** button on the Capture page (shown only while a simulator is connected; it also
opens the window on a simulator reached over TCP).

- **Film:** the format, an uncut roll (its frame count; the length is frames × pitch; leader off) or a
  strip (a length up to 2,000 mm, a placeholder, not a device limit), the leader and its length, then
  Load Film or Unload. The cut tongue at the start of a 35 mm roll is not modelled.
- **Faults:** one button per fault the simulator can inject, with its parameters (an `at` of 0 mm
  means at once), and Clear Faults. Slip is not measured on the hardware: it is a constant fraction
  of each move. Jam, stall and film end are seen only by the camera: the device has no sensors and
  still reports `done`.
- **Readouts:** what the device knows (state, commanded position, each section's half-steps and
  coils, the calibration, 102.2 half-steps per mm, an estimate with no microstepping), then under
  "Simulator truth (not available on the device)" where the film really is.

The window follows the simulator through `subscribe` (the in-process simulator is watched the same
way, at most 20 times a second) and stops following while it is hidden.

## Writing an E2E test

The end-to-end tests live in `tests/e2e/` and run with `tools/run_e2e.sh` (pytest and pytest-qt,
offscreen). A test takes the `app` fixture from `tests/e2e/conftest.py` and runs once per mode:
`inprocess` (`LOBSTER_ROLL_SIMULATE=1`) and `simserver` (a `SimServer(port=0)` with its control port,
the app started with `--device socket://127.0.0.1:<port>`). The fixture builds the real window through
the launcher (`lobster_roll.__main__.prepare()` and `install()`), with the test settings of
`tests/support.py`, clicks Connect and waits for live view. `app` (`tests/e2e/e2e_app.py`) has:

- `app.rig`: the simulator as a person at the bench handles it, the same control commands in both
  modes (`ControlHandler` in process, `ControlClient` over TCP): `load(format, uncut=…, frames=…,
  leader_mm=…)`, `fault("jam")`, `clear()`, and `truth()` / `film()` / `offset_mm()` for where the
  film really is. Check results against this and the camera's shots (`app.frame_shots()`), never
  against what the app believes.
- `app.click(name)`, `app.type_number(field, value)`, `app.choose_format(name)`, `app.jog_to(offset)`
  (the Manual panel's arrows, until the truth says the film is there): the page is driven as a person
  drives it.
- `app.start_roll(name, frames, per_strip)` and `app.answer(State.DONE, handle=…)`, which clicks
  Continue on each question after `handle(prompt)` has done its part (`app.loading(format, …)` feeds
  the strip in at "Load the strip").
- `app.wait(cond, what, timeout_s)`: waits on the event loop, never a fixed sleep.

Keep files inside `tmp_path` (the fixture points the Output and Manual folders there and empties it
afterwards), and let `tools/run_e2e.sh` own the temporary folders: it fails when a run leaves a
`dumbconvert-tests-*` or `pytest-of-*` folder behind.

