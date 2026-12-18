# Contributing to DumbConvert

Thanks for helping. DumbConvert is meant to stay simple: drop a roll, get good colour, make a few
tweaks, export. Fixes are very welcome; for a new feature, open an issue first so we can talk about
whether it fits (use the "Idea" form in Issues).

## Set up

Needs Python 3.13+ and Rust (`brew install rust` on a Mac, [rustup](https://rustup.rs) elsewhere).

```sh
git clone https://github.com/jiijii0/dumbconvert.git
cd dumbconvert
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt -r requirements-dev.txt
.venv/bin/pip install ./vendor/negpy/negpy_core
.venv/bin/pip install --no-deps -e ./vendor/negpy
./run.command
```

`run.command` starts the app on a Mac. On Linux, start it with `.venv/bin/python -m dumbconvert`.
On Windows, use `.venv\Scripts\` wherever these steps say `.venv/bin/`, and start the app with
`.venv\Scripts\python -m dumbconvert`.

## Before you open a pull request

1. **Run the tests** (they open the app without a window, about a minute):

   ```sh
   QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests
   ```

2. **Run the linter:** `.venv/bin/ruff check .`
3. **Add a test** for the bug you fixed, so it cannot come back. `tests/test_app.py` drives the
   window like a person would (keys, clicks, the crop tool); `tests/test_engine.py` checks the
   conversion itself. Test scans are made in code by `tests/support.py`.
4. **Try it in the real app** on your system, and say which one in the pull request.

The same tests run automatically on macOS, Windows and Linux for every pull request.

## Rules of the road

- **One fix per pull request.** Small pull requests get reviewed and merged quickly; a pull request
  that fixes five things waits until all five are right.
- **Colours.** `tests/test_colour.py` compares the colours of the test negatives with
  `tests/golden/colours.json`. If your change is *meant* to change colours, update the reference
  (`DUMBCONVERT_UPDATE_GOLDEN=1` in front of the test command) and explain why in the pull request,
  with a before / after of a real scan.
- **NegPy is part of this repository.** `vendor/negpy` is a copy of [NegPy](https://github.com/marcinz606/NegPy)
  with a few changes of DumbConvert's own. Fix a conversion bug where it is, NegPy included, and keep
  the change as small as the fix.
- **No scans or sample packs in the repository**, not even small ones. Use `tests/support.py` to make
  what a test needs.
- **AI help is fine**, as long as you have read the change, tested it, and can explain it.
- **Keep it simple.** Every option added is one more thing for everyone to understand. The defaults
  and the reasons behind them are in [docs/details.md](docs/details.md).
- **Settings are not touched by tests.** If a test needs `QSettings` or the recovery file, go through
  `tests/support.py`, which points them at a temporary folder.

## Lobster Roll

Lobster Roll (`lobster_roll/`, the Robolobster firmware in `firmware/` and the protocol in
`protocol/`) lives in this fork of DumbConvert. The rules above apply to it too. You do not need a
Robolobster or a camera to work on it.

### Set up

As above, with uv and Python 3.13, plus the vendored NegPy camera layer:

```sh
uv venv --python 3.13
uv pip install -r requirements.txt -r requirements-dev.txt
uv pip install ./vendor/negpy/negpy_core
uv pip install --no-deps -e ./vendor/negpy
uv pip install -e './vendor/negpy-capture[camera]'
./run-lobster-roll.command                # or .venv/bin/python -m lobster_roll
```

`uv pip install pyinstaller` as well if you build the app (`packaging/build_lobster_roll.sh`).

### Simulators

[docs/SIMULATOR.md](docs/SIMULATOR.md) is the full story; [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md)
says how the app finds its Robolobster.

- `LOBSTER_ROLL_SIMULATE=1 .venv/bin/python -m lobster_roll` runs the app on the in-process simulated
  Robolobster and the simulated camera (`run-lobster-roll-sim.command` does the same). The Capture page
  shows the **Simulated Robolobster** badge.
- `.venv/bin/python -m lobster_roll.sim --tcp 5555` serves a simulator over TCP; add `--gui` for the
  Simulator window (`run-robolobster-sim.command` runs `--gui --tcp 5555`). Its **control port**, on
  the next port up (5556), loads film, injects faults and reports where the film really is.
- `.venv/bin/python -m lobster_roll --device socket://localhost:5555` connects the app to it, or to the
  firmware in QEMU on that port. `--check-connection` connects, prints the `hello` line and exits.
- **End-to-end tests** drive the real window on the simulators, in both modes:
  `tools/run_e2e.sh` (about 30 minutes; pytest's arguments are passed on, e.g. `-k inprocess`). How to
  write one: [docs/SIMULATOR.md › Writing an E2E test](docs/SIMULATOR.md#writing-an-e2e-test).

### Tests and checks

```sh
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests   # everything, unittest
.venv/bin/ruff check .
.venv/bin/pyright                          # lobster_roll/ and tests/lr_tests/ only
.venv/bin/python tools/check_hooks.py      # the hooks into DumbConvert's files
.venv/bin/python tools/check_portable_imports.py   # importing lobster_roll pulls in nothing macOS-only
```

- Lobster Roll's tests go in `tests/lr_tests/` and use `unittest`; the end-to-end tests in `tests/e2e/`
  are the only pytest ones. **Never name a test package after an app package:** `unittest discover -s
  tests` puts `tests/` first on the import path, so a `tests/lobster_roll/` would hide the real package.
- Take film numbers from their constants (`PRESETS`, `MIN_STRIP_MM`, `DEFAULT_LEADER_MM`, …), never
  as bare numbers ([docs/SIMULATOR.md › Film numbers](docs/SIMULATOR.md#film-numbers)).
- A new Robolobster error code or camera error class needs its user message in
  `lobster_roll/messages.py`, saying what to do next; `tests/lr_tests/test_messages.py` fails until it
  has one.
- Keep Lobster Roll portable to Linux: no macOS-only import (PyObjC, `AppKit`, …) anywhere in
  `lobster_roll/`, even behind a platform check at module level; do macOS-only work inside a function
  that checks `sys.platform` first. CI's *portability* job runs `tools/check_portable_imports.py` and
  Lobster Roll's tests on Linux with the simulators.
- CI is `.github/workflows/lobster-roll.yml` (GitHub Actions, since 2026-12-17). Jobs GitHub cannot run
  (the macOS test job is started only by hand) are run on the Mac and recorded in
  [docs/CI-LOCAL.md](docs/CI-LOCAL.md).

### Hooks

Lobster Roll changes DumbConvert's own files only at a few places, each marked
`# LOBSTER-ROLL HOOK: <name>` (the Capture tab, Settings' Frame advance and Manual captures rows,
Settings › About, the settings identity). Keep a hook as small as it is; put the code in
`lobster_roll/` and call it from the hook. Add a new hook to the list in `tools/check_hooks.py`, which
fails when a marker is missing, doubled or unlisted.

### Firmware, QEMU and Wokwi

All in [firmware/README.md](firmware/README.md). In short, with ESP-IDF v5.3 or later (or the
`espressif/idf:v5.5.7` Docker image), from `firmware/`:

- **Build:** `idf.py -B build-product -D SDKCONFIG_DEFAULTS="sdkconfig.defaults;sdkconfig.product" build`
  (and the `uart` and `wokwi` profiles the same way).
- **Host tests** (no board, no ESP-IDF target): `cmake -S test/host -B build-host`,
  `cmake --build build-host`, `ctest --test-dir build-host --output-on-failure`.
- **QEMU:** `tools/run_qemu.sh` (from the repository root) serves the `uart` build on
  `socket://localhost:5555`; run the conformance tests against it with
  `ROBOLOBSTER_URL=socket://localhost:5555 python -m unittest discover -s tests -p "test_*conformance*.py"`,
  then `tools/run_qemu.sh --stop`. Use Linux for anything that moves: on macOS QEMU's timers run slow
  and every move ends in a `TIMEOUT` fault.
- **Wokwi:** `firmware/wokwi/` runs the `wokwi` build with the motor drivers emulated; the smoke
  scenario's coil trace is checked by `tools/check_vcd.py`. It needs the VS Code extension or wokwi-cli
  with a `WOKWI_CLI_TOKEN` (`firmware/wokwi/README.md`).

A change to the protocol goes into `protocol/SPEC.md`, its schema and golden examples, and both sides (the app's
`lobster_roll/device/` and the firmware) in the same pull request.

### Upstream merges

DumbConvert is merged in often, as a merge commit, never a rebase. The procedure, the hooks to check
after each merge and the copied files to re-diff (`packaging/build.sh` against
`packaging/build_lobster_roll.sh` among them) are in [docs/UPSTREAM.md](docs/UPSTREAM.md). Fixes that
are DumbConvert's or NegPy's own belong upstream first.

### Licence

Lobster Roll is GPLv3, like DumbConvert and NegPy, and so are your contributions to it, the firmware
included. Keep every copyright notice and `vendor/negpy/NOTICE.md`.

## Reporting a bug

Use the bug report form in Issues. Say which system you use, what you did and what happened. If the
app has a log file (Windows: `%APPDATA%\DumbConvert\dumbconvert.log`), attach it.

By contributing you agree that your contribution is licensed under the GPLv3, like the rest of the
project.
