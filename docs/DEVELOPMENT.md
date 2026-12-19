# Developing Lobster Roll

Working on Lobster Roll without the hardware, and how the app finds the Robolobster. For setup and
the tests, see the [README](../README.md) and [CONTRIBUTING.md](../CONTRIBUTING.md); for how the
code is laid out, [ARCHITECTURE.md](ARCHITECTURE.md). How to play with the simulator, its control
port, the film numbers it uses and how to write an end-to-end test are in
[SIMULATOR.md](SIMULATOR.md).

## Running without hardware: `LOBSTER_ROLL_SIMULATE=1`

```sh
LOBSTER_ROLL_SIMULATE=1 .venv/bin/python -m lobster_roll
```

With the variable set to `1` (only `1`; any other value, or none, means real hardware), the app
uses the simulators instead of the hardware, as NegPy does with `NEGPY_SIMULATE_HARDWARE=1`. Code
checks the switch with `lobster_roll.simulating()`; the variable name is `lobster_roll.SIMULATE_ENV`.

- **Robolobster.** `lobster_roll.device.open_device()` returns a `RobolobsterClient` on an
  in-process `SimRobolobster` that runs in real time (`RealClock`): a move takes as long as it
  would on the device. The client's transport is a `SimTransport`, so `client.transport.sim` is
  the simulator; its `film_offset_mm()` is what the simulated camera looks at. The simulated
  device has the default film truth: a 6-frame 35 mm strip, 228 mm long, loaded at the first
  section. It is calibrated only once something writes `calib`, as on a new device.
- **Camera.** The simulated camera (`lobster_roll/camera/simulated.py`) is selected by the same
  switch (`lobster_roll.simulated_camera()`, which also picks it for a `socket://` device address):
  it draws the simulator's film where the film truth says it is.

## How the app opens the Robolobster

Every part of the app gets its client from `open_device()` in `lobster_roll/device/__init__.py`,
never by building a transport itself. The first of these that applies decides:

- An address: the `device=` argument, or else `LOBSTER_ROLL_DEVICE` (which `--device URL` sets; see
  [Connecting by address](#connecting-by-address---device)). It wins over `LOBSTER_ROLL_SIMULATE`.
- With `LOBSTER_ROLL_SIMULATE=1`: the in-process simulator above. Closing the client and calling
  `connect()` again reaches the same simulated device (like unplugging and replugging the cable;
  only the first connection gets `boot "por"`), and closing it mid-motion stops the motion at once,
  as a DTR drop does.
- Otherwise: the first port `discover_devices()` lists, that is a USB serial port whose product
  string is `Robolobster` (sorted by path; a warning is logged when there are several). With none
  plugged in it raises `DeviceNotFoundError`, whose message names both variables.

`open_device()` does not connect: call `client.connect()`, which opens the link and runs `hello`
(and raises `DeviceVersionError` on a major protocol mismatch). Keyword arguments go to
`RobolobsterClient` (`on_event`, `on_disconnect`, ...), and `clock` replaces `RealClock` (tests pass
a `VirtualClock`, which drives the simulator too).

## Connecting by address: `--device`

```sh
.venv/bin/python -m lobster_roll --device socket://localhost:5555
LOBSTER_ROLL_DEVICE=socket://localhost:5555 .venv/bin/python -m lobster_roll   # the same
```

The address is any URL pyserial's `serial_for_url` opens: a port path (`/dev/cu.usbmodem…`),
`socket://host:port` (the simulator over TCP, or the firmware in QEMU) or `rfc2217://host:port`.
`open_device()` opens it with `SerialTransport`, the transport real ports use, so the app takes the
same path to all of them. The launcher reads `--device` (and `--check-connection`) before DumbConvert
starts and passes the address on as `LOBSTER_ROLL_DEVICE`; the other arguments still go to
DumbConvert. An address pyserial cannot open (an unknown scheme, `socket://` without a port) is
refused at once with `DeviceAddressError`; one where nothing answers fails on `connect()` with
`DeviceDisconnectedError`, naming the address.

`--check-connection` connects to the Robolobster the app would use, runs `hello`, prints one line
and exits (0 when it answered, 1 when not) without starting Qt:

```sh
.venv/bin/python -m lobster_roll --device socket://localhost:5555 --check-connection
# Robolobster 0.1.0 (hw SIM, serial 51D000000001, protocol 1.0, not calibrated) at socket://localhost:5555, simulated
```

`client.simulated` is true when the device's `hello` reports a `hw` containing `sim`: the
simulator sends `SIM`, in process and over TCP. The protocol has no field for it, and real hardware
(`AIO-A`, ...) and the firmware in QEMU (`CONFIG_ROBOLOBSTER_HW_REV`, `AIO-A` by default) never
contain `sim`. `lobster_roll.capture.manual.link_kind(client)` builds on it for the Capture page's
badge: `"simulator"`, `"qemu"` (a `socket://` device that is not a simulator) or None, shown by
`CapturePage.show_link_kind()` as the Simulated Robolobster badge or "Robolobster firmware in QEMU",
in the window title too ([SIMULATOR.md](SIMULATOR.md#the-launchers-and-the-badge)).

**The firmware in QEMU.** Start it with `tools/run_qemu.sh` (it serves the `uart` build on
`socket://localhost:5555`; see [firmware/README.md](../firmware/README.md#qemu)), then:

```sh
tools/run_qemu.sh
.venv/bin/python -m lobster_roll --device socket://localhost:5555
tools/run_qemu.sh --stop
```

On macOS QEMU's timers run slow and every move ends in the firmware's `TIMEOUT` fault, so use a
Linux host for anything that moves. The firmware has no film model, so the simulated camera shows a
labelled test pattern instead of film ([SIMULATOR.md](SIMULATOR.md)).

## Other simulated targets

The same client reaches a simulator over TCP, as it reaches the firmware in QEMU:

```sh
.venv/bin/python -m lobster_roll.sim --tcp 5555 [--fault KIND[:key=value,...]] [--unverified]
```

then start the app with `--device socket://localhost:5555`, or in code
`open_device(device="socket://localhost:5555")`. A `socket://` address selects the simulated camera
(`lobster_roll.simulated_camera()`), which follows the simulator's film through its control port on
the next port up (5556): JSON lines that read the film truth, load film, inject faults and restart
the device, described in [SIMULATOR.md](SIMULATOR.md#control-port). The protocol conformance suite
runs against any of them through `ROBOLOBSTER_URL` (see [protocol/README.md](../protocol/README.md)):

```sh
.venv/bin/python -m unittest discover -s tests -p "test_*conformance*.py"
ROBOLOBSTER_URL=socket://localhost:5555 .venv/bin/python -m unittest discover -s tests -p "test_*conformance*.py"
```

`tools/run_qemu.sh` serves the firmware itself on the same port, in Espressif QEMU (see
[firmware/README.md](../firmware/README.md#qemu); the motion tests need a Linux host).

Tests that need the switch set it with `unittest.mock.patch.dict(os.environ, ...)`, never in the
shell that runs the suite; `tests/lr_tests/test_open_device.py` shows how.

## End-to-end tests

`tests/e2e/` runs the real Lobster Roll window on the simulated Robolobster and the simulated camera:
manual capture, whole uncut 35 mm and 120 rolls, a short strip with its leader (and the app's refusal
of anything under 215 mm), Resume after a disconnect, a jam, a slip and the end of the film, Set Up
Robolobster (and the measuring wizard behind its Advanced…) with Check Calibration, teaching the frame
spacing on an uncut 120 roll with live view's noise and latency on, Re-centre on a roll whose spacing
drifts, and the hand-over to Convert with an export. Each scenario runs twice: on the
in-process simulator (`LOBSTER_ROLL_SIMULATE=1`) and on a `SimServer` reached with `--device
socket://…`. The film moves in real time, so the whole run takes about 40 minutes:

```sh
tools/run_e2e.sh                  # everything, offscreen; leaves nothing in $TMPDIR
tools/run_e2e.sh -k inprocess     # pytest's own arguments are passed on
```

These are the only pytest tests (pytest and pytest-qt are in `requirements-dev.txt`); the folder has no
`__init__.py`, so `python -m unittest discover -s tests` never collects them. CI runs them in the
`e2e` job on Linux. How to write one: [SIMULATOR.md](SIMULATOR.md#writing-an-e2e-test).

## The Capture tab picture

`docs/img/capture-tab.png` is made by `tests/lr_tests/test_capture_page_render.py`: it renders the
Capture page offscreen, connected to the simulators with a strip in the gate, and checks that every
button is in the widget tree. The test rewrites the picture only when its pixels change, so after a
change to the page, run it and commit the new picture with the change:

```sh
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests -p "test_capture_page_render.py"
```

## Logs and Copy Diagnostics

`python -m lobster_roll` starts the log before the window (`lobster_roll/logging_setup.py`):
`lobster-roll.log` in Lobster Roll's data folder (`~/Library/Application Support/Lobster Roll/` on a
Mac), beside the recovery file and the `dumbconvert.log` DumbConvert writes there when it runs without
a console. It rotates at 5 MB and keeps 5 older files. It holds the `lobster_roll` loggers at INFO
and every other logger's warnings.

- **Robolobster traffic** (Settings › About, saved as `diagnostics/robolobster_traffic`) adds DEBUG
  for `lobster_roll.device` (every line to and from the Robolobster), `lobster_roll.camera` (every
  call the camera worker makes, as `lobster_roll.camera.calls`) and libgphoto2's own log (`gphoto2`).
- **An error nobody caught**, on any thread, is written to the log with its traceback; the window
  shows "Something went wrong. Use Copy Diagnostics in Settings › About and send the file to us." and
  the app keeps running.
- **Copy Diagnostics…** (Settings › About, and the Robolobster panel on the Capture tab) saves one zip
  (`lobster_roll/diagnostics.py`): the logs, `about.txt` with the app's, DumbConvert's, NegPy's and
  libgphoto2's versions, the Robolobster's firmware and protocol, the camera model, and the last
  roll's `.roll.json`. Never an image. The zip is put on the clipboard as a file, to paste into an email.

### Error messages

What the user is told when something goes wrong lives in `lobster_roll/messages.py`: one message
for each Robolobster error code (`ErrorCode`, SPEC §7) and one next step for each camera error class
(`CameraError` and its subclasses). Every message says what happened and then what to do ("… Click
Reconnect."). A new error code or camera error class fails `tests/lr_tests/test_messages.py` until
it has its message there. Device and camera calls catch the typed errors (`DeviceError`,
`CameraError`); the gphoto backend turns every libgphoto2 and driver failure into a `CameraError`,
and a broad `except Exception` is kept only where a worker thread must survive a bug, with a
`noqa: BLE001` that says why. There is no bare `except` in `lobster_roll/` (the same test checks).
