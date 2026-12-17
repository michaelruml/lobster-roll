# Developing Lobster Roll

Working on Lobster Roll without the hardware, and how the app finds the Robolobster. For setup and
the tests, see the [README](../README.md) and [CONTRIBUTING.md](../CONTRIBUTING.md); for how the
code is laid out, [ARCHITECTURE.md](ARCHITECTURE.md).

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
- **Camera.** The simulated camera (`lobster_roll/camera/simulated.py`, not written yet) is to be
  selected by the same switch.

## How the app opens the Robolobster

Every part of the app gets its client from `open_device()` in `lobster_roll/device/__init__.py`,
never by building a transport itself:

- With `LOBSTER_ROLL_SIMULATE=1`: the in-process simulator above. Closing the client and calling
  `connect()` again reaches the same simulated device (like unplugging and replugging the cable;
  only the first connection gets `boot "por"`), and closing it mid-motion stops the motion at once,
  as a DTR drop does.
- Otherwise: the first port `discover_devices()` lists, that is a USB serial port whose product
  string is `Robolobster` (sorted by path; a warning is logged when there are several). With none
  plugged in it raises `DeviceNotFoundError`, whose message names the variable.

`open_device()` does not connect: call `client.connect()`, which opens the link and runs `hello`
(and raises `DeviceVersionError` on a major protocol mismatch). Keyword arguments go to
`RobolobsterClient` (`on_event`, `on_disconnect`, ...), and `clock` replaces `RealClock` (tests pass
a `VirtualClock`, which drives the simulator too).

## Other simulated targets

The same client reaches a simulator over TCP, as it reaches the firmware in QEMU:

```sh
.venv/bin/python -m lobster_roll.sim --tcp 5555 [--fault KIND[:key=value,...]] [--unverified]
```

then `RobolobsterClient(SerialTransport("socket://localhost:5555"))`. The protocol conformance suite
runs against any of them through `ROBOLOBSTER_URL` (see [protocol/README.md](../protocol/README.md)):

```sh
.venv/bin/python -m unittest discover -s tests -p "test_*conformance*.py"
ROBOLOBSTER_URL=socket://localhost:5555 .venv/bin/python -m unittest discover -s tests -p "test_*conformance*.py"
```

`tools/run_qemu.sh` serves the firmware itself on the same port, in Espressif QEMU (see
[firmware/README.md](../firmware/README.md#qemu); the motion tests need a Linux host).

Tests that need the switch set it with `unittest.mock.patch.dict(os.environ, ...)`, never in the
shell that runs the suite; `tests/lr_tests/test_open_device.py` shows how.

## The Capture tab picture

`docs/img/capture-tab.png` is made by `tests/lr_tests/test_capture_page_render.py`: it renders the
Capture page offscreen, connected to the simulators with a strip in the gate, and checks that every
button is in the widget tree. The test rewrites the picture only when its pixels change, so after a
change to the page, run it and commit the new picture with the change:

```sh
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests -p "test_capture_page_render.py"
```
