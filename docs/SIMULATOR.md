# The simulator

Lobster Roll can run with no hardware: a simulated Robolobster moves a simulated strip of film, and a
simulated camera looks at it. You can scan a whole roll on your desk, make the film jam or slip, and
see what the app does about it. The same simulator is what the end-to-end tests run on.

This page is for Michael and for contributors: how to play with the simulator, how to connect the app
to it (or to the firmware in QEMU) by address, the control port's protocol, the film numbers the
simulator uses and how sure we are of each, and how to write a new end-to-end test. How the app finds
its Robolobster in code is in [DEVELOPMENT.md](DEVELOPMENT.md); the device protocol itself is in
[protocol/SPEC.md](../protocol/SPEC.md).

## Playing with the simulator

### The launchers and the badge

Two files in the repository's top folder start the simulators with a double-click in Finder:

- `run-lobster-roll-sim.command` starts Lobster Roll on the in-process simulator
  (`LOBSTER_ROLL_SIMULATE=1`). Its **Simulator** menu has *Show Simulator…*, which opens the
  Simulator window on that simulator.
- `run-robolobster-sim.command` starts a simulator on TCP port 5555 with its Simulator window
  (`python -m lobster_roll.sim --gui --tcp 5555`) and prints the address to give the app:
  `.venv/bin/python -m lobster_roll --device socket://localhost:5555`. Closing the window stops the
  simulator.

Whenever the app is connected to a simulator, in process or over TCP, the Capture page shows a
**Simulated Robolobster** badge under the firmware line, with the tooltip "Lobster Roll is connected to
a simulator, not to a real Robolobster.", and the window title reads "Lobster Roll (simulated
Robolobster)". The badge is there so that a scan made on the simulator is never mistaken for a real
one. A real Robolobster never gets the badge. The firmware in QEMU is not a simulator: it gets
"Robolobster firmware in QEMU" in the same place instead (any device at a `socket://` address whose
`hello` does not name the simulator; a real Robolobster is on a USB serial port). The badge goes when
the link closes.

### The Simulator window

`lobster_roll/sim/window.py` is a window on the simulator, built from DumbConvert's own panels and
controls. Open it with `python -m lobster_roll.sim --gui [--tcp PORT]` (it serves the simulator,
by default on port 5555, and opens the window on its control port; closing the window stops the
simulator), or, in the app with `LOBSTER_ROLL_SIMULATE=1`, from **Simulator › Show Simulator…** or
the **Simulator…** button on the Capture page (shown only while a simulator is connected; it also
opens the window on a simulator reached over TCP). It has three panels:

- **Film:** the format, an uncut roll (its frame count; the length is frames × pitch; leader off) or a
  strip (a length up to 2,000 mm, a placeholder, not a device limit), the leader and its length, then
  Load Film or Unload. The cut tongue at the start of a 35 mm roll is not modelled.
- **Faults:** one button per fault the simulator can inject, with its parameters (an `at` of 0 mm
  means at once), and Clear Faults. Slip is not measured on the hardware: it is a constant fraction
  of each move. Jam, stall and film end are seen only by the camera: the device has no sensors and
  still reports `done`.
- **Readouts:** what the device knows (state, commanded position, each section's half-steps and
  coils, the calibration, 102.2 half-steps per mm, an estimate with no microstepping), then under
  "Simulator truth (not available on the device)" where the film really is: the true position,
  which sections hold the film, its leading and trailing edges and the frame in the gate. **Switch
  Off and On** restarts the simulated device with the same film.

The window follows the simulator through `subscribe` (the in-process simulator is watched the same
way, at most 20 times a second) and stops following while it is hidden.

### Loading film

The simulator starts with a 6-frame 35 mm strip (228 mm, no leader) at the loading point, 5 mm past
the first section. To scan something else, choose it in the Film panel and press **Load Film**: the old
film comes out and the new one goes in at the loading point, as you would feed it by hand.

- **Uncut roll** is a whole roll: 36 or 24 frames of 35 mm (1,368 or 912 mm), or 16, 12, 10 or 8
  frames of 120 in 6×4.5, 6×6, 6×7 and 6×9. There is no leader, because an uncut roll crosses from one
  section to the other on its own.
- **Strip** is a cut strip of the length you give, with or without the 70 mm leader that comes with
  the kit. Lobster Roll refuses a strip that, with its leader, is under 215 mm, and warns about one
  under 228 mm; the simulator itself lets a shorter one through (see
  [Known differences](#known-differences)), so try one to see the app's refusal.

Then, in the app, start a Roll scan with the same format and frame count, or use the Manual panel.
**Unload** empties the gate: moves then turn the rollers and move nothing, and the camera sees the
light source.

### Injecting faults

Press a fault's button in the Faults panel, during a scan or before one. The jam, film end, disconnect
and restart faults take an `at` distance: they fire that many mm into the running move (or the next
one), so a jam can happen half-way through an advance. A few things to try:

- **Jam** in the middle of a roll: the device still reports `done`, and the app stops at the next
  frame because the picture did not move.
- **Slip** with a rate of 0.02: every move is 2 % short. The app does not notice a slip this small
  today, so each frame lands 2 % of the pitch short of the one before.
- **Film end:** the tail leaves the second section and the gate empties; the app takes one frame of
  the empty gate, then stops on the next move.
- **Disconnect** mid-roll, then Connect again and **Resume Roll**: the scan continues where it stopped.

**Clear Faults** ends the faults still in force (a jam, a slip, a stall, a timeout); a disconnect, a
restart or the end of the film that already happened stays. The same faults are on the command line
(`python -m lobster_roll.sim --tcp 5555 --fault jam:at_mm=30`) and on the control port's `fault`.

## Connecting by address

The app finds its Robolobster in this order: a `--device` address, then `LOBSTER_ROLL_DEVICE`, then
`LOBSTER_ROLL_SIMULATE=1` (the in-process simulator), then a Robolobster on a USB serial port. An
address is any URL pyserial's `serial_for_url` opens; for the simulator and QEMU it is
`socket://host:port`:

```sh
.venv/bin/python -m lobster_roll --device socket://localhost:5555
LOBSTER_ROLL_DEVICE=socket://localhost:5555 .venv/bin/python -m lobster_roll   # the same
.venv/bin/python -m lobster_roll --device socket://localhost:5555 --check-connection
# Robolobster 0.1.0 (hw SIM, serial 51D000000001, protocol 1.0, not calibrated) at socket://localhost:5555, simulated
```

`--check-connection` connects, runs `hello`, prints that line and exits (0 when the device answered, 1
when not) without opening a window. The details, and the errors for a bad address, are in
[DEVELOPMENT.md](DEVELOPMENT.md#connecting-by-address---device).

### The simulator over TCP

```sh
.venv/bin/python -m lobster_roll.sim --tcp 5555
# listening on socket://127.0.0.1:5555
# control port on socket://127.0.0.1:5556
.venv/bin/python -m lobster_roll --device socket://localhost:5555
```

The simulator speaks the Robolobster protocol on the `--tcp` port, as the firmware in QEMU does. Next
to it, on the next port up, is the **control port**: it reports what the device cannot see and does
what you would do to the device by hand (see [Control port](#control-port)). `--control-port PORT`
moves it, and `--control-port 0` turns it off. With `--tcp 0` both ports are free ones picked for you,
still next to each other. Add `--gui` for the Simulator window, and `--fault KIND[:key=value,...]` to
start with a fault injected.

When the app is given a `socket://` address, it uses the simulated camera, and the camera looks for a
control port on the next port up. If one answers, the camera follows that simulator's film.

### The firmware in QEMU

```sh
tools/run_qemu.sh
.venv/bin/python -m lobster_roll --device socket://localhost:5555
tools/run_qemu.sh --stop
```

`tools/run_qemu.sh` serves the firmware's `uart` build in Espressif's QEMU on
`socket://localhost:5555` (see [firmware/README.md](../firmware/README.md#qemu)). It is the real
firmware, so it tests what the simulator only imitates: the protocol, the state machine, the caps and
the watchdog. What QEMU cannot show:

- **The film.** The firmware has no film model, so there is no control port, no Simulator window, and
  nothing to load or jam. The camera shows colour bars labelled "Test pattern: this device has no
  film model (QEMU)." instead of film, so a Roll scan runs but its pictures say nothing.
- **Faults.** Only what you can do to the firmware itself: stop QEMU to pull the cable.
- **Timing on macOS.** QEMU's timers run slow on a Mac and every move ends in the firmware's `TIMEOUT`
  fault, so use a Linux host for anything that moves.

The Capture page says "Robolobster firmware in QEMU" instead of the Simulated Robolobster badge.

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
           "pitch_mm": 38.0, "frame_pitches": [], "pitch_drift_mm_per_frame": 0.0, "frames": 6,
           "offset_mm": -96.5, "leading_edge_mm": -96.5, "trailing_edge_mm": -324.5, "holders": "first",
           "in_gate": false, "frame_in_gate": null, "jammed": false, "slip_rate": 0.0},
  "camera": {},
  "device": {"state": "IDLE", "pos_mm": 0.0, "fault": null, "zeroed": false, "calibrated": false,
             "drive": "off", "linked": true, "faults": {}, "faults_injected": 0},
  "sections": [{"x_mm": -101.5, "steps": 0, "coil": "off", "holds_film": true},
               {"x_mm": 101.5, "steps": 0, "coil": "off", "holds_film": false}]}}
```

- `film` is the simulator truth, which is not available on the device; it is `null` when no film is
  loaded. Positions are in mm from the gate centre, forward is `+`. `offset_mm` is how far along the
  film, from its leading edge, the gate centre is (what the simulated camera draws); `holders` is
  `first`, `second`, `both` or `none`; `frame_in_gate` is the frame number centred in the gate (2.5 is
  half-way between frames 2 and 3), or `null` when the gate is empty. `frame_pitches` and
  `pitch_drift_mm_per_frame` are the uneven spacing `load` was given (empty and 0 when the frames sit
  every `pitch_mm`), and `frames` counts the frames that fit with their whole spacing.
- `camera` is the simulated camera's live-view effects as `load` set them (empty: none), see
  [Live-view effects](#live-view-effects).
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

Uneven frame spacing, for testing how Lobster Roll learns and follows it:

```json
{"id": 6, "cmd": "load", "format": "35 mm", "length_mm": 240, "frame_pitches": [38, 40, 37.5, 39, 38.5]}
{"id": 7, "cmd": "load", "format": "120 6×7", "uncut": true, "pitch_drift_mm_per_frame": 0.3}
```

- `frame_pitches` is the spacing after each frame, centre to centre: frame 1 to 2 first, then 2 to 3,
  and so on; past the end of the list the format's pitch applies. Frame 1 has half its spacing in front
  of it, as on an evenly spaced strip.
- `pitch_drift_mm_per_frame` is spool drift (est.): every spacing is that much longer than the one
  before, as on cameras that space frames by turning the take-up spool, where the gap grows along a
  120 roll. It adds to `frame_pitches` when both are given, and may be negative; at most 5 mm.
- Every spacing must be 10 to 120 mm, the range Settings takes for a pitch. With either option,
  "`frames` times the pitch" (an uncut roll, or a strip given by `frames`) means the length those frames
  fill, so all of them fit.
- `FilmTruth.frame_centre_mm(n)`, `film_offset_mm`, `frame_in_gate` and the simulated camera all follow
  the spacing (`advance/strip.py`'s `frame_centre_mm`). `FilmTruth.nearest_frame()` gives the frame
  nearest the gate centre and how far it sits from it (+ forward), as a person sees it in live view.

### Live-view effects

`load` also sets how the simulated camera's live view falls short of perfect, with `camera`:

```json
{"id": 8, "cmd": "load", "format": "120 6×7", "uncut": true,
 "camera": {"latency_s": true, "noise": 0.02, "blur_px": true, "crop": "perforations", "seed": 4}}
```

| Option | What it does | `true` means |
|---|---|---|
| `latency_s` | each frame shows the film as it was this long ago (at most 2 s) | 0.1 s (est.) |
| `noise` | Gaussian noise on every frame, its standard deviation a share of full scale (at most 0.5) | 0.01 (est.) |
| `blur_px` | a Gaussian blur of this radius in live-view pixels (at most 10); the lens's, so with it each pixel is also sampled over its area along the film (3 samples), and sharp edges do not alias | 0.7 px (est.) |
| `crop` | a tighter 3:2 view across the film: `perforations` leaves out the perforations and both film edges (35 mm: 26 mm across), `edges` leaves out only both film edges (1 mm in from each) | (no default) |
| `seed` | picks the noise | |

Every effect is off unless given, and a `load` without `camera` turns them all off again, so the
camera behaves exactly as before. A power cycle keeps them (they belong to the camera, not the device).
Latency, noise and blur are for live view only (a still is taken when it is taken, and its DNG
has its own sensor noise); a crop frames stills too. In Python the same effects are `camera/simulated.py`'s `LiveViewEffects`
(`LiveViewEffects.realistic()` turns on every estimate), passed as `SimulatedCamera(..., effects=...)`
or read from `SimRobolobster.camera_options`.

Latency is what a calibration has to wait out: after a move ends, live view goes on showing the film
moving for `latency_s`. The camera samples the film position every time it draws a frame and shows the
newest sample at least that old, on the simulator's clock (a `VirtualClock` in tests).

### A simulated person

`tests/lr_tests/centring.py`'s `SimulatedPerson(sigma_mm=0.2, seed=…)` centres a frame on the live-view
centre line with the jog keys as a person at the bench does: it reads the nearest frame's true offset
(`FilmTruth.nearest_frame()`, or the control port's truth), presses Shift+arrow (10 mm), the arrow
(1 mm) or Alt+arrow (about 0.02 mm), one at a time, looking after each, and always finishes coming
forward. Its aim is off by a seeded error of at most `sigma_mm` (est. 0.2 mm), and it stops within
0.05 mm of that aim. `person.centre(read_offset, jog)` does one frame and returns where it left it;
`person.moves(offset_mm)` lists the presses for film that follows every jog exactly. The unit tests
(`test_teach.py`, `test_recentre.py`) jog with it on the device client; the end-to-end tests press the
Capture page's real keys with it (`app.person`, below).

Why it backs off and comes forward: a reverse move ends with the device's forward finish, and only the
section downstream of the motion gets its gear play taken up early. When the film is held by the other
section alone, a reverse move lands up to the backlash (about 0.5 mm) away from what was asked, so a
reverse Alt press can even move the film forward. Forward moves land where asked.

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

## Film numbers

Every distance the simulator and the app use for film comes from the Lobster Holder AIO design. LH-AIO
reviewed them on 2026-12-17 against the v16 model, the v16 PDF and the hardware fact sheet. Nothing is
built yet, so "reviewed" means the number matches the design, not that it was measured on a bench.
A module that repeats one of these numbers carries a `# FILM-NUMBER:` comment naming its source.

| Constant | Value | Status | Source |
|---|---|---|---|
| `SECTION_X` (`sim/robolobster.py`, also `calibration/wizard.py`), `NIP_SPACING_MM` (`advance/strip.py`) | ±101.5 mm, 203.0 mm apart | Reviewed by LH-AIO, 2026-12-17 | v16 model parameter `nipX`; fact sheet §4 |
| `STEPS_PER_MM` (`sim/robolobster.py`, also `calibration/calib_block.py`'s `ESTIMATE_STEPS_PER_MM`) | 102.2 half-steps per mm | Reviewed by LH-AIO, 2026-12-17; an estimate, no microstepping (ULN2003 half-steps), calibrated per section | fact sheet §2–§3 (4,075.77 half-steps per turn ÷ 39.90 mm per turn); v16 model O-ring body Ø12.7 mm |
| 35 mm pitch and frames per strip (`advance/strategy.py`'s `PRESETS`); 36 × 24 mm frame, 35.0 mm width, 4.75 mm perforation pitch (`camera/simulated.py`) | 38.0 mm, 6 | Reviewed by LH-AIO, 2026-12-17 | fact sheet §7; v16 model `film35Width` |
| 120 pitches and frames per strip (6×4.5, 6×6, 6×7, 6×9; `PRESETS`) | 47, 63, 77, 92 mm; 4, 3, 2, 2 | Reviewed by LH-AIO, 2026-12-17 (mid-range of the estimates 46–48, 62–64, 76–78, 90–95); editable in Settings | fact sheet §7; LH-AIO's D10 answer |
| 120 image sizes (`camera/simulated.py`) | 41.5, 56, 70, 84 × 56 mm | Reviewed by LH-AIO, 2026-12-17 (estimates) | fact sheet §7 |
| 120 film width (`camera/simulated.py`) | 61.5 mm (was 61.0) | Reviewed by LH-AIO, 2026-12-17; corrected | v16 model `filmHeight120` 61.5; `modelling-report.md` (120 strip z −27.8 to 33.7) |
| `DEFAULT_LEADER_MM` (`advance/strategy.py`) | 70 mm | Reviewed by LH-AIO, 2026-12-17 | `hardware-bom.md` item 20; v16 PDF p. 4 item 20 |
| `MIN_STRIP_MM` (`advance/strip.py`) | 215 mm (203 + 2 × 6 mm grip, estimated) | Reviewed by LH-AIO, 2026-12-17; unchanged until the grip is measured | LH-AIO's D10 answer |
| `RECOMMENDED_STRIP_MM` (`advance/strip.py`) | 228 mm (6 × 38; both sections hold it for 25 mm) | Reviewed by LH-AIO, 2026-12-17 | fact sheet §5; LH-AIO's D10 answer |
| Jam, stall, film end (`SimRobolobster.inject`) | the film stops or the gate empties; the device keeps stepping and still reports `done` | Reviewed by LH-AIO, 2026-12-17; no sensors, only the camera can detect it | fact sheet §8; v16 PDF p. 4 (no sensor in the parts list) |
| Slip (`slip_rate`, a constant fraction of each move, default 0) | as modelled | Reviewed by LH-AIO, 2026-12-17, as a placeholder; not measured on the hardware, real slip will be uneven | fact sheet §3, §5 (estimates) |
| Speeds and acceleration (`cruise_mm_s` 6, `accel_mm_s2` 20, top speed 9 mm/s), `backlash_mm` 0.5, `lead_pct` 0.3, `pretension_mm` 0.1, the rollers' hidden ±2 % calibration error, feed-in 5 mm (`FEED_IN_MM`), eject margin 10 mm (`EJECT_MARGIN_MM`) | as in the simulator | Reviewed by LH-AIO, 2026-12-17 (estimates or placeholders) | fact sheet; LH-AIO review "Other numbers" |
| `UNCUT_FRAMES`, `uncut_length_mm()`, `UNCUT_LEADER_MM` (`advance/strip.py`) | 35 mm: 36 or 24 frames (1,368 or 912 mm); 120: 16, 12, 10, 8 frames for 6×4.5, 6×6, 6×7, 6×9; length = frames × pitch; no leader on an uncut roll | Not defined in the design, placeholder | standard film arithmetic and convention (LH-AIO review 3b, 4c) |
| `SIM_MAX_STRIP_MM` (`advance/strip.py`), the Simulator window's strip-length cap | 2,000 mm | Not defined in the design, placeholder; not a device limit (the only device limit is `max_move_mm`, 250 mm per move) | LH-AIO review item 5 |

Three labels go with these numbers wherever the app, the Simulator window or a document shows them:

- "`STEPS_PER_MM` 102.2 half-steps per mm is an estimate (no microstepping)". The device drives each
  28BYJ-48 through a ULN2003 in half-steps, and calibration measures the real figure for each section.
  The simulator's rollers are 2 % off it on purpose (one fast, one slow), so calibration has
  something to find.
- "slip is not measured on the hardware". The simulator's slip is a placeholder: a constant fraction
  of every move, none by default. Real slip will be uneven.
- "jams, stalls and film end are detected only by the camera: the device has no sensors and still
  reports `done`". Nothing on Robolobster can tell it the film has stopped. The Simulator window's
  readouts that come from the film model sit under "Simulator truth (not available on the device)"
  for the same reason.

**The 120 width correction.** 120 film was drawn 61.0 mm wide until LH-AIO's review; the v16 model's
`filmHeight120` is 61.5 mm, so all four 120 formats are now 61.5 mm. It only changes how the strip is
drawn: no move, pitch or limit depends on the width.

### Known differences

- **Short strips.** The simulator counts film as held by a section as soon as its edge reaches the
  rollers (`FilmTruth.holding()`, with no grip margin), so it lets a 204 to 214 mm strip cross from one
  section to the other. Lobster Roll refuses anything, strip plus leader, under 215 mm before it moves.
  The app is the stricter side, and the tests check the app's refusal, not a failure in the simulator.
- **The cut tongue** at the start of an uncut 35 mm roll is not modelled, and it was not considered in
  the hardware design either. An uncut roll in the simulator starts square, like a cut strip.

## Writing an E2E test

The end-to-end tests drive the real Lobster Roll window on the simulated Robolobster and the simulated
camera, as a person would: they click, type and wait, then check the result against where the film
really is. They live in `tests/e2e/` and use pytest with pytest-qt (`requirements-dev.txt`), unlike the
rest of the suite, which is `unittest`. `tests/e2e/` has no `__init__.py`, so
`python -m unittest discover -s tests` never collects them.

### Running them

```sh
tools/run_e2e.sh                    # every scenario in both modes, offscreen (about 40 minutes)
tools/run_e2e.sh -k inprocess       # pytest's own arguments are passed on
tools/run_e2e.sh tests/e2e/test_manual_capture.py
```

The film moves in real time, so a full uncut roll takes a few minutes. The `e2e` job of
`.github/workflows/lobster-roll.yml` runs the same script on Linux on every push.

### The fixture

A test takes the `app` fixture from `tests/e2e/conftest.py` and runs once per mode, so every scenario
is checked on both paths the app has to a simulator:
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
  the strip in at "Load the strip"; `stop=` ends it early, for example to click Re-centre once a frame
  is saved). A frame that teaches the frame spacing or is to be re-centred is centred first
  (`app.centre_frame(k)`): by default with the Manual panel's 1 mm arrows (`jog_to` on the truth's
  frame centre, to 0.6 mm); with `app.person = SimulatedPerson(seed=…)` set, that person centres it
  with the page's keys (`app.press_jog`: Shift+arrow, arrow, Alt+arrow) and confirms with Return
  (`app.press(key)`), as at the bench. `app.use_saved_spacing(format, pitch)` stands for an earlier
  roll that remembered the spacing: frame 1 offers it, and the scan runs at that distance without
  teaching.
- `app.rig.load(…, camera={"latency_s": True, "noise": True, "blur_px": True})` turns live view's
  effects on at their estimates for that film ([Live-view effects](#live-view-effects));
  `pitch_drift_mm_per_frame=…` and `frame_pitches=…` space its frames unevenly.
- `app.wait(cond, what, timeout_s)`: waits on the event loop, never a fixed sleep.

A new test is a function in a `tests/e2e/test_*.py` file that takes `app`. Scenario 1, shortened:

```python
from e2e_app import ROLLER_ERROR, App

from lobster_roll.advance.strategy import PRESETS

PITCH_35_MM = PRESETS["35 mm"].pitch_mm     # 38 mm: reviewed by LH-AIO 2026-12-17 (fact sheet §7)


def test_advance_one_frame(app: App):
    app.rig.load("35 mm")                       # a 6-frame strip at the loading point
    start = app.rig.offset_mm()
    app.click("advanceFrame")
    app.wait_still()
    moved = app.rig.offset_mm() - start
    assert abs(moved - PITCH_35_MM) <= PITCH_35_MM * ROLLER_ERROR, "one 35 mm frame"
```

Take film numbers from their constants (`PRESETS`, `UNCUT_FRAMES`, `uncut_length_mm()`,
`DEFAULT_LEADER_MM`, `MIN_STRIP_MM`), never as bare numbers, and cite the review where a test spells
one out. Allow for the rollers' hidden 2 % calibration error (`ROLLER_ERROR`) when you compare a
distance. Give a fault its parameters explicitly (`slip:rate=0.02`, not `slip`), so the test does not
depend on a default. A test that expects the app to refuse something (a strip under 215 mm) checks the
refusal before any move: the device's position and step counters unchanged, no roll folder.

### Disk hygiene

Keep files inside `tmp_path` (the fixture points the Output and Manual folders there and empties it
afterwards), and let `tools/run_e2e.sh` own the temporary folders. It gives pytest a fresh
`--basetemp` under `$TMPDIR`, points `TMPDIR` itself there for the run (so the scratch folder of
`tests/support.py` lands there too), turns pytest's cache off, and removes the lot on exit, also when
a test fails. It then fails the run if a `dumbconvert-tests-*` or `pytest-of-*` folder was left
behind. Simulated captures are the camera's small DNG stills, not full-size frames; keep it that way.
