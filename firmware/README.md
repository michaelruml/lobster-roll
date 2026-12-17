# Robolobster firmware

The ESP-IDF project for the Robolobster: a Waveshare ESP32-S3-Zero that drives two 28BYJ-48
steppers through ULN2003 boards and talks to Lobster Roll over USB-C. It speaks the protocol in
[`protocol/SPEC.md`](../protocol/SPEC.md). See also [docs/ARCHITECTURE.md](../docs/ARCHITECTURE.md).

Status: the board facts, settings, half-step sequencer, coil HAL, the motion planner, the safety
rules and the protocol state machine are in place, all pure C with host unit tests; the ESP-IDF glue
(step timer, USB CDC-ACM and UART transports, watchdogs) is filled in by the remaining tasks of
LOBSTER-ROLL-04. Nothing has run on real hardware yet.

## Layout

| Path | What it is | ESP-IDF? |
|---|---|---|
| `main/board_config.h` | The board facts: GPIO map, the unknown pin order and coil directions, `BOARD_PINMAP_VERIFIED` | yes |
| `main/Kconfig.projbuild` | The `Robolobster` menu: pin map verified, transport, USB VID/PID, hardware revision | yes |
| `main/main.c` | Boot: coils off first, then settings | yes |
| `components/rl_hal/` | GPIO and step-timer interface (the eight driver inputs, a gptimer) | yes |
| `components/stepper/` | Half-step sequencer for one ULN2003 channel | pure C |
| `components/motion/` | Trapezoidal planner in mm, two-nip coordinator, lead, pre-tension, forward finish | pure C |
| `components/protocol/` | NDJSON framing (512-byte cap), parser and replies (cJSON), the state machine, every command and error code, the calib block | pure C |
| `components/safety/` | Keep-alive, move cap and time limit, tension cap, e-stop latch, coils-off rule | pure C |
| `components/transport/` | TinyUSB CDC-ACM or UART0 behind one interface | yes |
| `components/config/` | Settings (`pitch_mm`, speeds, `backlash_mm`, `pretension_mm`, `lead_pct`, the opaque `calib` block) and their NVS storage | pure C, NVS part ESP-IDF |

The pure-C components have no ESP-IDF dependency: their `CMakeLists.txt` registers an ESP-IDF
component inside `idf.py` and a plain CMake library otherwise, so the host unit tests
(`test/host/`) can build them with the Mac's own compiler.

The HAL component is called `rl_hal`, not `hal`: ESP-IDF already has a component named `hal`, and a
project component of the same name would replace it and break the build.

## Build profiles

| Profile | Files | Protocol on | Pin map |
|---|---|---|---|
| `product` | `sdkconfig.defaults` + `sdkconfig.product` | TinyUSB CDC-ACM on the USB-C port, product string "Robolobster" | unverified until phase 11 |
| `uart` | `sdkconfig.defaults` + `sdkconfig.uart` | UART0, 115200 baud, for QEMU | verified (emulation only) |

`BOARD_PINMAP_VERIFIED` follows `CONFIG_ROBOLOBSTER_PINMAP_VERIFIED` (default `n`). While it is 0
the device reports `"unverified"` in the `hello` caps and refuses `move`, `advance` and `tension`
with `NOT_CONFIGURED` (SPEC §3.1). Only the bench session (phase 11) may set it for `product`, after
it has written the measured pin order and directions into `main/board_config.h`.

In the `uart` build UART0 carries the protocol, so the application log is switched off. The ROM
still prints a few lines at reset; the host resynchronises on the next newline.

## Toolchain

ESP-IDF v5.x (developed with v5.5.7), target `esp32s3`, C. Either:

- **Native:** follow Espressif's
  [installation guide](https://docs.espressif.com/projects/esp-idf/en/v5.5.7/esp32s3/get-started/),
  e.g. `git clone -b v5.5.7 --recursive https://github.com/espressif/esp-idf.git` then
  `./esp-idf/install.sh esp32s3` and `. ./esp-idf/export.sh`. (`install.sh` needs a Python whose
  `venv` module works; if `ensurepip` fails, create the environment with
  `uv venv --seed --managed-python --python 3.13 <IDF_TOOLS_PATH>/python_env/idf5.5_py3.13_env`
  and run `python esp-idf/tools/idf_tools.py install-python-env` again.)
- **Docker:** prefix each command below with
  `docker run --rm -v "$PWD":/project -w /project espressif/idf:v5.5.7`.

## Build

From this folder:

```sh
idf.py -B build-product -D SDKCONFIG_DEFAULTS="sdkconfig.defaults;sdkconfig.product" build
idf.py -B build-uart    -D SDKCONFIG_DEFAULTS="sdkconfig.defaults;sdkconfig.uart"    build
```

Each profile keeps its generated `sdkconfig` inside its build folder (`CMakeLists.txt` sets
`SDKCONFIG`), so the two never overwrite each other. To change a setting for one build, run
`idf.py -B build-product menuconfig`; to change it for good, edit the profile file and delete the
build folder.

The firmware version (`fw` in `hello`) is `PROJECT_VER` in `CMakeLists.txt`.

## Host unit tests

The pure-C components are tested on the host with [Unity](https://github.com/ThrowTheSwitch/Unity),
no board and no ESP-IDF target needed. From this folder:

```sh
cmake -S test/host -B build-host
cmake --build build-host
ctest --test-dir build-host --output-on-failure
```

Unity and cJSON come from the ESP-IDF checkout when `IDF_PATH` is set (after `export.sh`),
otherwise CMake fetches them from GitHub at the same releases.

| Test | What it checks |
|---|---|
| `test_motion.c` | The planner against the simulator's numbers (`lobster_roll/sim/robolobster.py`) at the default settings: a 38 mm move reports `eta_ms` 6634 and `moved_mm` 38.004 at the built-in 102.2 half-steps per mm. |
| `test_safety.c` | The caps, the time limit (profile × 1.5 + 1 s), the keep-alive (1.5 s), the e-stop latch, the drive rule. |
| `test_protocol.c` | The protocol core end to end: the state table of SPEC §10.2, the error order of §7, framing and the 512-byte cap, hello and the unverified device, keep-alive, time limit, e-stop, disconnect, coils off within 50 ms of the last step, settings and the calib block. |
| `test_golden.c` | Replays every file in `protocol/examples/v1.0/` against the core and compares each reply and event byte for byte (see its header for how the illustrative parts are settled). |

`device_fixture.c` runs the core on a virtual clock with a fake host and a fake step executor.

### How the glue drives the protocol core

`components/protocol/include/protocol.h` is the contract for the ESP-IDF glue: `proto_init()` at
boot (emits `boot`), `proto_rx()` with the host's bytes, `proto_tick()` every few ms, the step timer
runs `proto_active_plan()` and reports `proto_motion_progress()`, `proto_drive_on()` decides the
coils, `proto_disconnect()` on a DTR drop. All calls from one task or under one lock.

### The calib block

The `calib` setting is opaque to the host. On this device it is the simulator's version 1 block,
`{"v":1,"mm_per_step":[first,second],"trim":t}` (film mm per half-step of each section, and the
trim on the second); `config.set calib` refuses anything else with `BAD_ARG`, and a stored block
that cannot be read falls back to the built-in estimate with `calibrated: false`. The golden files
show placeholder blocks (`"1:est:…"`, `"1:cal:…"`); the replay swaps them for real ones.

## Flash

The ESP32-S3-Zero has no USB-to-UART chip: flashing goes over its native USB port. Once the
`product` firmware runs, that port is the Robolobster's CDC-ACM device and no longer the ROM's
serial/JTAG port, so put the board in download mode first: hold **BOOT**, press and release
**RESET** (or plug the cable in while holding BOOT), then release BOOT. Then:

```sh
idf.py -B build-product -p /dev/cu.usbmodem<NNN> flash
```

Press **RESET** afterwards if the board does not restart on its own. `idf.py -B build-product
monitor` does not show the log in the `product` build: the console is on UART0 (GPIO 43/44), which
needs a 3.3 V USB-UART adapter.

Never flash the `uart` build to a real board: it treats the pin map as verified and would drive the
motors with guessed coil sequences, which buzz them or turn them the wrong way.
