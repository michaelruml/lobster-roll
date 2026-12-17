# Robolobster in Wokwi

A [Wokwi](https://docs.wokwi.com) project for the firmware: an ESP32-S3 with the two nips' driver
inputs wired to two ULN2003 + 28BYJ-48 custom chips, and a logic analyser on all eight coil lines.
Unlike QEMU (`tools/run_qemu.sh`, `../README.md` § QEMU), Wokwi emulates the GPIOs and the S3's USB,
so it runs the `product` firmware's code paths, coils included.

| File | What it is |
|---|---|
| `wokwi.toml` | Loads `../build-wokwi/flasher_args.json` (and the ELF), the custom chip, and opens an RFC2217 server on port 4000 |
| `diagram.json` | `board-esp32-s3-devkitc-1`, chips `nip1` (GPIO 1/2/4/5 → IN1..IN4) and `nip2` (GPIO 10/11/12/13), logic analyser `la` on D0..D7 = those eight GPIOs in that order |
| `chips/uln2003-28byj48.chip.c` / `.chip.json` | The custom chip: source and pinout |
| `chips/uln2003-28byj48.chip.wasm` | The compiled chip, committed so the project runs without wokwi-cli; rebuild it after editing the `.c` |
| `scenarios/smoke.yaml` | The smoke scenario for wokwi-cli: boot, `hello`, a 10 mm move, an e-stop, a keep-alive fault, coils off after each (see *Scenarios*) |

## Build

The `wokwi` profile is the `product` firmware (TinyUSB CDC-ACM) plus `sdkconfig.wokwi`, which marks
the pin map verified so that `move`, `advance` and `tension` run. From `firmware/`:

```sh
idf.py -B build-wokwi -D SDKCONFIG_DEFAULTS="sdkconfig.defaults;sdkconfig.product;sdkconfig.wokwi" build
```

Never flash `build-wokwi` to a real board: its pin map is a guess until phase 11 (see
`../README.md` § Build profiles).

The chip, with [wokwi-cli](https://github.com/wokwi/wokwi-cli) (`curl -L https://wokwi.com/ci/install.sh | sh`).
The first compile downloads the WASI SDK into `~/.wokwi/` and `wokwi-api.h` next to the source
(git-ignored). From this folder:

```sh
wokwi-cli chip compile chips/uln2003-28byj48.chip.c -o chips/uln2003-28byj48.chip.wasm
```

Its logic is unit-tested on the host with the firmware's own half-step sequence
(`../test/host/test_uln2003_chip.c`, run with the other host tests).

## Run

- **VS Code:** open this folder (or *Wokwi: Select Config File* → `firmware/wokwi/wokwi.toml`) and
  start the simulator; keep its tab visible, or the simulation pauses. Lobster Roll (or the
  conformance suite) connects to `rfc2217://localhost:4000`.
- **CLI:** `WOKWI_CLI_TOKEN=… wokwi-cli firmware/wokwi --timeout 60000 --vcd-file coils.vcd`. The
  simulation runs in Wokwi's cloud and needs a token (free Community plan for open source: 50 CI
  minutes per 30 days). With the smoke scenario, see *Scenarios*.

## Scenarios

`scenarios/smoke.yaml` drives the firmware over its serial port and checks the coil lines. From the
repository root:

```sh
WOKWI_CLI_TOKEN=… wokwi-cli firmware/wokwi --timeout 30000 --scenario scenarios/smoke.yaml \
  --vcd-file coils.vcd --serial-log-file serial.log
python tools/check_vcd.py coils.vcd --serial-log serial.log
```

| Step | Sends | Waits for | Then |
|---|---|---|---|
| Boot | | `"ev":"boot"` | |
| Handshake | `hello` (id 1) | `"device":"Robolobster"` | |
| 1. Move | `move` 10 mm (id 2), a `ping` every 400 ms | `"ev":"done"` | all eight coil GPIOs low (`expect-pin`, 50 ms later) |
| 2. E-stop | `move` 50 mm (id 7), two pings, `estop` at 1 s | `"ev":"estop"`, the `stopped` event | coils low; `status` says `ESTOP`, `drive` `off`; `reset` |
| 3. Keep-alive | `move` 50 mm (id 13), no pings | `"reason":"host_timeout"`, `"code":"HOST_TIMEOUT"` | coils low; `status` says `FAULT`, `drive` `off` |

A `wait-serial` only matches output that arrives after it starts (the simulation pauses between
steps), so no reply or event may fall due during a `delay`; the scenario's header works out the
timing. `wokwi-cli` parses and validates the scenario before it connects, so a bad step key or a
delay without units fails even without a valid token.

`tools/check_vcd.py` then reads the logic analyser's VCD (channels `nip1_IN1`..`nip2_IN4`, or
`D0`..`D7`) and checks each of the three motions:

- **sequence:** each nip steps forward along `components/stepper`'s half-step table, one place at a
  time, with no phase error;
- **count:** each nip's half-steps within ±1 of the plan for the motion's net move, taken from the
  `moved_mm` of the `done` and `stopped` events in the serial log (without `--serial-log`, only the
  first motion's 10 mm is known: `--expect 10,?,?`). At the defaults 10 mm is 1022 half-steps on the
  first nip and 1035 on the second, which leads by `lead_pct` and starts `pretension_mm` early;
- **coils off:** all eight lines low within 50 ms of the last half-step, and still low at the end.

It decodes a state once the lines have been still for 50 µs (`--settle-us`), well above a pattern
write at any simulated CPU clock and well below the 250 µs step tick. Its tests
(`tests/lr_tests/test_check_vcd.py`) feed it traces written the way `rl_hal` and the executor write
the lines, and check the scenario file against wokwi-cli's step keys.

**Status 2026-12-17: neither has run against Wokwi** (no token, see *Which serial port carries the
protocol*). The first run may need: the `uart` fallback if no `boot` arrives, `cpuFrequency` if the
moves time out, and a larger `settleUs` on the chips if their console shows phase errors that
`check_vcd.py` does not (the chip decodes after 5 µs, which a slow simulated CPU can exceed between
two line writes).

## CI

`.github/workflows/wokwi.yml` runs the smoke scenario nightly (02:17 UTC) and from the Actions tab
(*Wokwi* → *Run workflow*), in `espressif/idf:v5.5.7` like the firmware jobs:

1. **Token gate:** without the repository secret `WOKWI_CLI_TOKEN` the job posts the notice "Wokwi
   skipped" and passes; nothing else runs.
2. **Change gate:** a scheduled run goes on only when `firmware/`, `tools/check_vcd.py` or the
   workflow changed in the last 25 hours; a run by hand always goes on.
3. **Build** the `wokwi` profile into `firmware/build-wokwi`.
4. **Simulate** with `wokwi/wokwi-ci-action@v1`: `path: firmware/wokwi`,
   `scenario: scenarios/smoke.yaml`, `timeout: 30000` (simulated ms), `--vcd-file wokwi-coils.vcd`,
   serial log `wokwi-serial.log`, both in the repository root. The chip is the committed `.wasm`.
5. **Check** `python3 tools/check_vcd.py wokwi-coils.vcd --serial-log wokwi-serial.log`.
6. **Upload** the log and the VCD as the artefact `wokwi-smoke`, pass or fail.

**Budget:** the free Community plan gives 50 CI minutes per rolling 30 days and at most 5 minutes
per session. The simulation step stops after 5 minutes of wall time, one run goes at a time, and
the change gate keeps quiet nights free. After adding the token, start the first run by hand: a
scheduled run with no recent change skips. How many minutes a run costs is not measured yet (no
token); read it off the first run and record it here.

## The custom chip: ULN2003 + 28BYJ-48

Wokwi's own stepper part is bipolar, so the chip models the driver board and the unipolar motor
together. Pins `IN1`..`IN4`, `VCC`, `GND`.

- **Decoding:** it decodes the half-step sequence of `components/stepper` (IN1, IN1+IN2, IN2, …,
  IN4+IN1) and counts the motor's half-steps, +1 for the next pattern in that order, -1 for the
  previous one. A jump of two or more places, or a pattern outside the table (opposite coils, three
  or four coils), is a **phase error**. Coils off holds the phase; coming back on at the same phase
  or a neighbour is fine. The first pattern after reset sets the phase without a step.
- **Settling:** the firmware writes the four lines one after another, so a pattern change arrives as
  a burst of single-line changes a few cycles apart (and coils-off from IN1+IN2 passes through IN2,
  which looks like a step). The chip decodes only after the lines have been still for `settleUs`.
- **Attributes** (`attrs` in `diagram.json`): `label` (name in the log), `gearRatio` (default
  63.68395, the real 28BYJ-48 gear train; set `"64"` for the rounded datasheet value), `settleUs`
  (default 5), `verbose` (`"1"` logs every half-step).
- **Reporting:** printf to the chip's debug output (VS Code's *Chips Console*): the configuration
  at start, every phase error at once, and at each coils-off a summary:

  ```text
  [first nip] coils off: half-steps=1022 (+1022 -0) shaft=90.271 deg errors=0
  ```

  `shaft` is the output shaft angle, net half-steps / (64 × `gearRatio`) × 360°. "+" is the table
  order IN1 → IN4, i.e. film forward while `BOARD_*_NIP_DIR_INVERT` is 0.

The logic analyser records the same eight lines; `--vcd-file` (CLI) or `vcdFile` (VS Code) saves
them as VCD for an offline check of the step counts and sequence.

## Which serial port carries the protocol

**Status 2026-12-17: not yet run in Wokwi** (no `WOKWI_CLI_TOKEN` on the build machine; see the
manual follow-up in the playbook). The project is set up for the first of these options; the first
run decides, and this section must then say which one works.

1. **Chosen: the `product` transport, TinyUSB CDC-ACM on the S3's USB-OTG, with no
   `serialInterface` attribute and nothing wired to `$serialMonitor`.** Wokwi's own S3 test of
   Espressif's TinyUSB console example
   ([esp32-test-binaries `test_usb_otg.py`](https://github.com/wokwi/esp32-test-binaries/blob/main/test/test_usb_otg.py),
   diagram `test/usb_otg/diagram.esp32s3.json`) uses exactly that diagram and reads the CDC output
   as the serial monitor.
   Two things are still unconfirmed: that the RFC2217 server carries this port (the docs do not
   say), and that the simulated host raises DTR: the firmware holds its `boot` event and drops
   output until a host opens the port (`components/transport/transport_cdc.c`).
2. **Not used: `"serialInterface": "USB_SERIAL_JTAG"`.** That attribute selects the S3's *other* USB
   peripheral, the USB-Serial/JTAG controller. The Robolobster firmware does not talk on it:
   TinyUSB takes over the USB PHY for the OTG controller, and the USB-Serial/JTAG secondary console
   is switched off. Setting it would route the serial monitor to a port the firmware never writes.
3. **Fallback: the `uart` build.** If option 1 shows no `boot`, point `wokwi.toml` at
   `../build-uart/flasher_args.json` and `../build-uart/robolobster.elf`, and wire the board's UART0
   to the serial monitor in `diagram.json`:
   `["esp:TX", "$serialMonitor:RX", "", []]`, `["esp:RX", "$serialMonitor:TX", "", []]`. The `uart`
   profile already counts the pin map as verified and keeps logs off UART0.

**CPU clock:** Wokwi caps the simulated CPU at about 8 MHz by default (`cpuFrequency` "auto");
peripheral timers keep real time. If moves end in the firmware's `TIMEOUT` fault because the 250 µs
step interrupt cannot keep up, set `"cpuFrequency": "80"` (or `"max"`) on `esp` in `diagram.json`,
at the cost of a slower simulation.

**Lint:** `wokwi-cli lint firmware/wokwi` warns that `channelNames` is unknown for the logic
analyser; it is documented on the [part's page](https://docs.wokwi.com/parts/wokwi-logic-analyzer)
and only names the VCD's channels.
