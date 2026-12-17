# Robolobster firmware

The ESP-IDF project for the Robolobster: a Waveshare ESP32-S3-Zero that drives two 28BYJ-48
steppers through ULN2003 boards and talks to Lobster Roll over USB-C. It speaks the protocol in
[`protocol/SPEC.md`](../protocol/SPEC.md). See also [docs/ARCHITECTURE.md](../docs/ARCHITECTURE.md).

Status: the whole firmware is in place and both profiles build: board facts, settings, half-step
sequencer, coil HAL, motion planner, safety rules, protocol state machine and step executor (pure C,
host unit tests), and the ESP-IDF glue (step timer, USB CDC-ACM and UART transports, watchdogs,
brown-out). The `uart` build passes the protocol conformance suite in Espressif QEMU (see *QEMU*
below); a Wokwi project with modelled ULN2003 + 28BYJ-48 drivers is in `wokwi/` (see *Wokwi*);
nothing has run on real hardware yet.

## Layout

| Path | What it is | ESP-IDF? |
|---|---|---|
| `main/board_config.h` | The board facts: GPIO map, the unknown pin order and coil directions, `BOARD_PINMAP_VERIFIED` | yes |
| `main/Kconfig.projbuild` | The `Robolobster` menu: pin map verified, transport, USB VID/PID, hardware revision | yes |
| `main/main.c` | The ESP-IDF glue: coils off first, settings, the protocol core under one lock, the motion task and the step timer (see *Runtime* below) | yes |
| `components/rl_hal/` | GPIO and step-timer interface (the eight driver inputs, a gptimer) | yes |
| `components/stepper/` | Half-step sequencer for one ULN2003 channel | pure C |
| `components/motion/` | Trapezoidal planner in mm, two-nip coordinator, lead, pre-tension, forward finish | pure C |
| `components/protocol/` | NDJSON framing (512-byte cap), parser and replies (cJSON), the state machine, every command and error code, the calib block | pure C |
| `components/safety/` | Keep-alive, move cap and time limit, tension cap, e-stop latch, coils-off rule | pure C |
| `components/executor/` | Runs the active plan on the steppers: a queue of per-tick step targets, filled by the motion task, drained by the step timer's ISR | pure C |
| `components/transport/` | TinyUSB CDC-ACM (`transport_cdc.c`) or UART0 (`transport_uart.c`) behind one interface, with a receive and a send task | yes |
| `wokwi/` | The Wokwi project: `diagram.json`, `wokwi.toml`, the ULN2003 + 28BYJ-48 custom chip (`wokwi/README.md`) | no |
| `components/config/` | Settings (`pitch_mm`, speeds, `backlash_mm`, `pretension_mm`, `lead_pct`, the opaque `calib` block) and their NVS storage; `calib.c` encodes and decodes the calib block (protocol/CALIB.md) | pure C, NVS part ESP-IDF |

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
| `wokwi` | `sdkconfig.defaults` + `sdkconfig.product` + `sdkconfig.wokwi` | as `product`, for the Wokwi simulator | verified (emulation only) |

`BOARD_PINMAP_VERIFIED` follows `CONFIG_ROBOLOBSTER_PINMAP_VERIFIED` (default `n`). While it is 0
the device reports `"unverified"` in the `hello` caps and refuses `move`, `advance` and `tension`
with `NOT_CONFIGURED` (SPEC §3.1). Only the bench session (phase 11) may set it for `product`, after
it has written the measured pin order and directions into `main/board_config.h`.

In the `uart` build UART0 carries the protocol, so the application log is switched off. The ROM
still prints a few lines at reset; the host resynchronises on the next newline. The secondary
console on the USB-Serial-JTAG is off as well: it links ESP-IDF's USJ connection monitor, which
waits at start-up for a BBPLL calibration that QEMU does not emulate, so the firmware would hang
before `app_main`.

## Toolchain

ESP-IDF v5.3 or later (developed with v5.5.7), target `esp32s3`, C. The first build fetches
`espressif/esp_tinyusb` 3.0.x from the ESP Component Registry (`components/transport/idf_component.yml`,
pinned in `dependencies.lock`) into `managed_components/`, so it needs network access once. Either:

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
idf.py -B build-wokwi   -D SDKCONFIG_DEFAULTS="sdkconfig.defaults;sdkconfig.product;sdkconfig.wokwi" build
```

Each profile keeps its generated `sdkconfig` inside its build folder (`CMakeLists.txt` sets
`SDKCONFIG`), so the profiles never overwrite each other. To change a setting for one build, run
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
| `test_calib.c` | The calib block (`components/config/calib.c`) against `protocol/examples/calib/vectors.ndjson`: every readable vector decodes to exactly its values and encodes back to exactly its block, every refused one gives its reason, the built-in estimate is the first vector and the default setting, and any single changed bit is refused. |
| `test_golden.c` | Replays every file in `protocol/examples/v1.0/` against the core and compares each reply and event byte for byte (see its header for how the illustrative parts are settled). |
| `test_uln2003_chip.c` | The Wokwi custom chip (`wokwi/chips/uln2003-28byj48.chip.c`, against the fake Chips API in `wokwi_fake/`) fed with `components/stepper`'s patterns, written line by line as `rl_hal` writes them: signed half-step counts, no false steps from the line bursts, phase errors for skipped phases and patterns outside the table, phase held through coils off, gear ratio 63.68395 (default) or 64. |
| `test_executor.c` | The core, the executor and a simulated step timer wired as `main.c` wires them: moves step exactly to their final targets, one half-step per tick at most, one reversal in a reverse move; coils on only in `MOVING`/`STOPPING` and off within one 2 ms motion-task period of the last step; e-stop, disconnect and fault turn them off in the call that handles them; a ramped stop never steps back; a stuck step timer ends in the time-limit fault. |

`device_fixture.c` runs the core on a virtual clock with a fake host and a fake step executor.

## QEMU

The `uart` build runs in [Espressif's QEMU](https://github.com/espressif/esp-toolchain-docs/tree/main/qemu/esp32s3),
which emulates the S3's CPUs, UART and timers but no USB and no GPIO: the protocol core, the
planner, the executor and the step timer run as on the board, the coils and the product's USB link
do not. Install it once into ESP-IDF's tools:

```sh
python "$IDF_PATH/tools/idf_tools.py" install qemu-xtensa
```

It links against a few shared libraries: on Debian/Ubuntu
`apt-get install libgcrypt20 libglib2.0-0 libpixman-1-0 libsdl2-2.0-0 libslirp0`, on macOS
`brew install libgcrypt glib pixman sdl2 libslirp`. Then, from the repository root:

```sh
tools/run_qemu.sh            # build uart, merge the flash image, start QEMU, wait for `boot`
ROBOLOBSTER_URL=socket://localhost:5555 python -m unittest discover -s tests -p "test_*conformance*.py"
tools/run_qemu.sh --stop
```

`tools/run_qemu.sh` builds the `uart` profile, merges bootloader, partition table and app into one
4 MB image (`build-uart/flash.bin`, `esptool.py merge_bin`), and starts
`qemu-system-xtensa -machine esp32s3 -nographic -drive file=flash.bin,if=mtd,format=raw -serial tcp::5555,server,nowait`
in the background (log in `build-uart/qemu.log`). It returns once the port accepts connections and
the firmware has sent its `boot` event, so nothing reaches UART0 while it boots. `--no-build` reuses
the last build; `QEMU_PORT` and `QEMU_WAIT_S` change the port (5555) and the wait (30 s). After
changing `sdkconfig.defaults` or `sdkconfig.uart` the script starts `build-uart/sdkconfig` afresh,
so the profile change takes effect.

QEMU runs in real time, and the suite treats it like any real target: 5 s for a reply, 3 s of slack
on every expected event, short moves. On Linux every test that applies passes (36 of 42, in about
100 s); the 6 skipped are the ones that skip on any non-simulated target (the four that reach into a
simulator, the calib write, the unverified device). No test is skipped for QEMU's sake.

**Use Linux for the motion tests.** On macOS QEMU's timers fire only to the millisecond, so the
250 µs step timer runs at about a fifth of its rate: every move falls behind its plan and ends in
the firmware's `TIMEOUT` fault, and the 13 tests that move fail there (the other 23 pass). QEMU's
`-icount` does not cure it (idle time still follows the host's coarse sleeps) and brings boot-time
crashes of its own, so the script does not use it.

## Wokwi

`wokwi/` runs the `wokwi` build in the [Wokwi](https://docs.wokwi.com) simulator, which emulates
the GPIOs and the S3's USB: an ESP32-S3 with a ULN2003 + 28BYJ-48 custom chip on each nip's four
driver inputs (GPIO 1/2/4/5 and 10/11/12/13) that counts half-steps and reports phase errors, and an
8-channel logic analyser on the same lines (VCD export). The serial port is offered as
`rfc2217://localhost:4000`. Running it needs the VS Code extension or wokwi-cli with a
`WOKWI_CLI_TOKEN`; see `wokwi/README.md`, which also records which serial port carries the protocol.
The smoke scenario `wokwi/scenarios/smoke.yaml` (boot, `hello`, a 10 mm move, an e-stop, a
keep-alive fault) records the coil lines as VCD, and `tools/check_vcd.py` checks the half-step
counts and sequence and that the coils are off after each motion (`wokwi/README.md` § Scenarios).

## CI

The `firmware` job in `.github/workflows/lobster-roll.yml` runs the two builds above and the host
unit tests inside `espressif/idf:v5.5.7`. It uploads `build-product/*.bin` and `build-uart/*.bin` as
the artefact `robolobster-firmware`.

The `firmware-qemu` job, in the same image, installs QEMU with `idf_tools.py install qemu-xtensa`,
starts `tools/run_qemu.sh` and runs the conformance suite against `socket://localhost:5555`. It
discovers from `tests/conformance` (`-s tests/conformance -t tests`): the image has none of the
app's dependencies, and discovering from `tests` would import `tests/lr_tests`, which loads the
whole app.

`.github/workflows/wokwi.yml` runs the smoke scenario in Wokwi nightly (and on *Run workflow*): it
builds the `wokwi` profile in the same image, runs `wokwi/wokwi-ci-action@v1` with
`scenarios/smoke.yaml` and `--vcd-file`, then `tools/check_vcd.py` on the trace and the serial log,
and uploads both as the artefact `wokwi-smoke`. Without the repository secret `WOKWI_CLI_TOKEN` it
stops at its first step with a notice and passes. To save the free plan's 50 CI minutes per 30
days, a scheduled run simulates only when `firmware/`, `tools/check_vcd.py` or the workflow changed
in the last 25 hours; a run started by hand always simulates (`wokwi/README.md` § CI).

## How the glue drives the protocol core

`components/protocol/include/protocol.h` is the contract for the ESP-IDF glue: `proto_init()` at
boot (emits `boot`), `proto_rx()` with the host's bytes, `proto_tick()` every few ms, the step timer
runs `proto_active_plan()` and reports `proto_motion_progress()`, `proto_drive_on()` decides the
coils, `proto_disconnect()` on a DTR drop. All calls from one task or under one lock.

## Runtime

| Who | Where | What |
|---|---|---|
| Step timer (gptimer, interrupt level 3, every 250 µs) | core 1 | `exec_isr_tick()`: at most one half-step per nip per tick towards the next queued target, coils through `rl_hal`. Integer only. |
| Motion task (`rl_motion`, every 2 ms) | core 1 | `proto_tick()` (keep-alive, time limit), reports the steps made (`exec_sync`), keeps about 20 ms of targets queued (`exec_apply`). |
| Receive task (`rl_rx`) | core 0 | The host's bytes to `proto_rx()` as they arrive. |
| Send task (`rl_tx`) | core 0 | Writes the queued lines out; the core never waits on the host. |
| TinyUSB task (product) | core 0 | DTR drop, bus suspend or detach → `proto_disconnect()`: stop at once. |

Every call into the protocol core runs under one mutex, between `exec_sync()` and `exec_apply()`, so a
request that turns the drive off (e-stop, fault, disconnect) has all eight coil lines low before the
mutex is released. The motion, receive and send tasks are on the task watchdog (2 s, reboot with
`boot` `reason: "wdt"`); the brown-out detector reboots with `reason: "brownout"`; a crash restarts
with `reason: "sw"`. The FreeRTOS tick is 1 ms (`sdkconfig.defaults`).

USB (product): manufacturer "Lobster Holder", product "Robolobster", serial = the 12 hex digits of
the eFuse MAC (also `hello.serial`), VID/PID `CONFIG_ROBOLOBSTER_USB_VID/PID` (Espressif's TinyUSB
default 0x303A/0x4001 until the PID decision, SPEC §11). The `boot` event is held until a host first
opens the port (raises DTR); after that, lines written while no host has the port open are dropped.

## The calib block

The `calib` setting is opaque to the host. On this device, as on the simulator, it is the version 2
block of [protocol/CALIB.md](../protocol/CALIB.md): 24 bytes as 32 characters of base64, holding the
film mm per half-step of each section and the trim on the second as fixed point, the backlash, and
a CRC-32, because the block lives in NVS. `components/config/calib.c` (`rl_config.h`'s neighbour
`rl_calib.h`) encodes and decodes it; `test_calib.c` checks it against the golden vectors in
`protocol/examples/calib/vectors.ndjson`, the same ones `lobster_roll/calibration/calib_block.py`
is tested against.

`config.set calib` refuses a block it cannot read with `BAD_ARG` and the reason
(`calib block not readable: checksum does not match`); a readable one is stored, sets
`backlash_mm` to the block's value and makes `calibrated` true. A stored block that cannot be read
(damaged, or the version 1 JSON this firmware used before) falls back to the built-in estimate,
`TFICAKBNlQCgTZUAAMqaOyChBwC/T2St`, with `calibrated: false`. The golden files show placeholder
blocks (`"1:est:…"`, `"1:cal:…"`); the replay swaps them for real ones.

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

Never flash the `uart` or `wokwi` build to a real board: each treats the pin map as verified and
would drive the motors with guessed coil sequences, which buzz them or turn them the wrong way.
