# Local CI runs

Until 2026-12-16 GitHub Actions had never run on the fork (`gh run list -R michaelruml/lobster-roll`
showed no runs), so the workflow's jobs were run on the Mac after each push and recorded here
(decision D8). Since 2026-12-17 the *Lobster Roll* workflow runs on GitHub; this file now records
only jobs that GitHub could not run, run on the Mac instead. A green local run counts as passing. Jobs that need Linux, Windows, Docker or ESP-IDF
are run as far as the Mac allows, otherwise marked "not run".

## 2026-12-16, commit `e997fc8` (package skeleton)

Workflow: upstream's `tests.yml` (Lobster Roll's own `lobster-roll.yml` does not exist yet).
Mac: macOS 26.1 (Darwin 25.1.0), Apple Silicon. No Docker.

| Job | Result |
|---|---|
| lint | passed: `ruff check .` (ruff 0.17.5), all checks passed |
| test (macos-latest) | passed: `QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests`, 241 tests OK (5 skipped, 1 expected failure), 8 min 18 s. Python 3.13 from the README setup, not the workflow's 3.14 |
| test (ubuntu-latest) | not run: no Linux or Docker on this Mac |
| test (windows-latest) | not run: no Windows |
| negpy | passed on macOS instead of Linux: `uv run pytest -q -p no:cacheprovider` in `vendor/negpy` (Python 3.13.15), 4040 passed, 1884 skipped, 7 deselected, 1 xfailed. Linux-only OpenCV comparisons and pins skip here |

## 2026-12-16, commit `ac2fef5` (app identity)

Workflow: upstream's `tests.yml` (`lobster-roll.yml` does not exist yet). Same Mac as above.
`gh run list` showed no run for the push.

| Job | Result |
|---|---|
| lint | passed: `ruff check .` (ruff 0.17.5), all checks passed |
| test (macos-latest) | passed: `QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests`, 247 tests OK (5 skipped, 1 expected failure), 8 min 31 s. Includes the 6 new `lr_tests.test_identity` tests. Python 3.13 |
| test (ubuntu-latest) | not run: no Linux or Docker on this Mac |
| test (windows-latest) | not run: no Windows |
| negpy | not re-run: `vendor/negpy` is unchanged since `e997fc8`, where it passed |

## 2026-12-16, commit `aa87bc1` (vendored NegPy capture layer)

Workflow: upstream's `tests.yml` (`lobster-roll.yml` does not exist yet). Same Mac as above.
`gh run list` showed no run for the push. The venv also has `vendor/negpy-capture[camera]`
installed (gphoto2 2.6.4), as the README now says. Upstream's `tests.yml` does not install it, so
under that workflow `lr_tests.test_vendored_capture` would fail on import; `lobster-roll.yml`
(the CI task) installs it.

| Job | Result |
|---|---|
| lint | passed: `ruff check .` (ruff 0.17.5), all checks passed. `vendor/` is excluded, as before |
| test (macos-latest) | passed: `QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests`, 250 tests OK (5 skipped, 1 expected failure), 8 min 22 s. Includes the 3 new `lr_tests.test_vendored_capture` tests. Python 3.13 |
| test (ubuntu-latest) | not run: no Linux or Docker on this Mac |
| test (windows-latest) | not run: no Windows |
| negpy | not re-run: `vendor/negpy` is unchanged since `e997fc8`, where it passed |

## 2026-12-16, commit `b08d7b6` (pyserial, pyright and `pyrightconfig.json`)

Workflow: upstream's `tests.yml` (`lobster-roll.yml` does not exist yet), plus pyright, which
`lobster-roll.yml` will run. Same Mac as above. `gh run list` showed no run for the push. The venv
now also has pyserial 3.5 and pyright 1.1.414.

| Job | Result |
|---|---|
| lint | passed: `ruff check .` (ruff 0.17.5), all checks passed |
| pyright | passed: `.venv/bin/pyright` (1.1.414, standard mode, `lobster_roll/` and `tests/lr_tests/`), 0 errors, 0 warnings |
| test (macos-latest) | passed: `QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests`, 250 tests OK (5 skipped, 1 expected failure), 8 min 30 s. Python 3.13 |
| test (ubuntu-latest) | not run: no Linux or Docker on this Mac |
| test (windows-latest) | not run: no Windows |
| negpy | not re-run: `vendor/negpy` is unchanged since `e997fc8`, where it passed |

## 2026-12-17, commit `68c6527` (UPSTREAM.md and the hook check)

Workflow: `lobster-roll.yml`, run 49934058263. On GitHub, `test (ubuntu-latest)` and `negpy`
passed. `test (macos-latest)` never started: "The job was not acquired by Runner of type hosted even
after multiple attempts" (GitHub's macOS arm64 capacity); a re-run was still queued after 10 minutes.
So the macOS job was run on the Mac (macOS 26.1, Apple Silicon, Python 3.13 as the workflow).

| Job | Result |
|---|---|
| test (macos-latest) | passed on the Mac: lint `ruff check .` (ruff 0.17.5) clean; hooks `python tools/check_hooks.py`, all 2 hooks in place; type checks `pyright` (1.1.414), 0 errors; tests `QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests`, 257 tests OK (5 skipped, 1 expected failure), 8 min 26 s. Includes the 7 new `lr_tests.test_check_hooks` tests |
| test (ubuntu-latest) | passed on GitHub: lint, hooks (all 2 in place), pyright 0 errors, tests OK |
| negpy | passed on GitHub |

## 2026-12-17: test scratch clean-up after the phase 02 gate failure

The runner's phase 02 check failed because the Mac's disk was full: DumbConvert's `tests/support.py` makes a
`dumbconvert-tests-*` scratch folder (about 2.2 GB) on every full run and never removes it, and 31 of them had
piled up. `tests/lr_tests/__init__.py` now removes `support.TMP` when the test process exits (upstream's file is unchanged).

| Job | Result |
|---|---|
| test (macos-latest) | run on the Mac: `ruff check .` clean; `pyright` 0 errors; unittest 304 tests OK (5 skipped, 1 expected failure, all upstream); no scratch folder left afterwards |

## 2026-12-17, commit `cf051b3` (the `firmware` job)

Workflow: `lobster-roll.yml`, run 49975138962. `firmware`, `test (ubuntu-latest)` and `negpy` passed
on GitHub. `test (macos-latest)` failed again before it started: "The job was not acquired by Runner
of type hosted even after multiple attempts" (GitHub's macOS arm64 capacity). So its steps were run
on the Mac (macOS 26.1, Apple Silicon, `.venv`, Python 3.13).

| Job | Result |
|---|---|
| firmware | passed on GitHub in 3 min 19 s (`espressif/idf:v5.5.7`): `product` build (`robolobster.bin` 0x4d740 bytes) and `uart` build (0x48ec0 bytes), no compiler warnings, esp_tinyusb 3.0.1 fetched from the registry; host unit tests 5/5 suites passed (`test_motion`, `test_safety`, `test_protocol`, `test_golden`, `test_executor`); artefact `robolobster-firmware` (355 KB, `build-product/robolobster.bin`, `build-uart/robolobster.bin`) |
| test (macos-latest) | passed on the Mac: `ruff check .` clean; hooks, all 2 in place; protocol film-level, 23 files checked; `pyright` 0 errors; unittest 462 tests OK (5 skipped, 1 expected failure), 8 min 36 s; conformance `loop://sim` 42 OK; conformance `socket://localhost:5555` 42 OK (5 skipped) |
| test (ubuntu-latest) | passed on GitHub |
| negpy | passed on GitHub |

## 2026-12-17, commit `a0fa299` (the `firmware-qemu` job)

Workflow: `lobster-roll.yml`, run 49984486065. `firmware`, `firmware-qemu`, `test (ubuntu-latest)` and
`negpy` passed on GitHub. `test (macos-latest)` sat queued without a runner and was cancelled (GitHub's
macOS arm64 capacity, as before), so its steps were run on the Mac (macOS 26.1, Apple Silicon, `.venv`,
Python 3.13).

| Job | Result |
|---|---|
| firmware-qemu | passed on GitHub in 3 min 54 s (`espressif/idf:v5.5.7`, Python 3.12.3): QEMU `esp_develop_9.2.2_20260417` from `idf_tools.py`; `tools/run_qemu.sh` built `uart`, merged the image and saw `boot`; conformance over `socket://localhost:5555` 42 tests in 93 s, 36 OK, 6 skipped (the usual non-simulator skips). The trial before it (run 49982446268, branch `qemu-ci-trial`, since deleted) had the same 36 OK without `-icount` and 5 motion failures with `-icount shift=auto` |
| firmware | passed on GitHub |
| test (macos-latest) | passed on the Mac: `ruff check .` clean; hooks, all 2 in place; protocol film-level, 23 files checked; `pyright` 0 errors; unittest 462 tests OK (5 skipped, 1 expected failure), 8 min 42 s; conformance `loop://sim` 42 OK; conformance against `python -m lobster_roll.sim --tcp` 42 OK (5 skipped; port 5556 on the Mac) |
| test (ubuntu-latest) | passed on GitHub |
| negpy | passed on GitHub |

The `uart` firmware in QEMU on this Mac (not a CI job, for the record): 23 of the 36 applicable
conformance tests pass, the 13 that move fail with the firmware's `TIMEOUT` fault, because QEMU's
timers on macOS fire only to the millisecond (firmware/README.md, *QEMU*).

## 2026-12-17: macOS tests run locally at each phase gate, on GitHub only nightly or by hand

GitHub's macOS arm64 runners were often unavailable: `test (macos-latest)` sat in the queue for about
15 minutes, ended "not acquired by Runner of type hosted", and marked every push run as failed. The job
no longer runs on push or pull request. On GitHub it runs nightly (03:47 UTC, `schedule`) and by hand
(`workflow_dispatch`, which runs Linux and macOS), with a 30-minute limit. `test (ubuntu-latest)`,
`firmware`, `firmware-qemu` and `negpy` still run on every push.

The macOS tests run on the Mac at every phase gate: the playbook runner runs `unittest` (the whole
suite, offscreen), `ruff check .` and `pyright` before it starts the next phase.

## 2026-12-17: macOS job on GitHub only by hand

The nightly schedule is gone (Michael, 2026-12-17). macOS tests run on the Mac at every phase gate (the
runner's `unittest`, `ruff check .` and `pyright`), and on GitHub only when started by hand: Actions tab →
Lobster Roll → Run workflow (runs Linux and macOS, 30-minute limit on macOS). Every push still runs
`test (ubuntu-latest)`, `firmware`, `firmware-qemu` and `negpy`. Wokwi's nightly 02:17 UTC run is unchanged.

## 2026-12-18, commit `9962fcab` (phase 09A gate: simulator and end-to-end tests)

Workflow: `lobster-roll.yml`, run 50197618854: `firmware`, `firmware-qemu`, `negpy`, `test (ubuntu-latest)`
(23 min 28 s) and the new `e2e` (28 min 27 s) all passed on GitHub. `test (macos-latest)` runs on GitHub only
by hand, so the phase gate ran on the Mac (macOS 26.1, Apple Silicon, `.venv`, Python 3.13.15).

| Check | Result |
|---|---|
| `ruff check .` | clean |
| `pyright` | 0 errors, 0 warnings |
| `tools/check_hooks.py` | all 7 Lobster Roll hooks in place |
| `tools/check_protocol_film_level.py` | protocol is film-level, 25 files checked |
| unittest (`QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests`) | 939 tests OK (5 skipped, 1 expected failure, all upstream), 16 min 58 s. The log also shows the usual teardown tracebacks from DumbConvert's background jobs finishing after their window was closed (`'MainWindow' object has no attribute 'signals'`, `Signal source has been deleted`) and the "broken file" test images; none fails a test |
| `tools/run_e2e.sh` | 22 passed (11 tests × `inprocess` and `simserver`) in 25 min 16 s, pytest 9.2.0, pytest-qt 4.5.0, PySide6 6.12.1 |
| launchers | `git ls-files -s`: `run-lobster-roll-sim.command` and `run-robolobster-sim.command` both `100755` |
| `--check-connection` | `python -m lobster_roll.sim --tcp 5599` (control port 5600) in the background; `python -m lobster_roll --device socket://localhost:5599 --check-connection` printed "Robolobster 0.1.0 (hw SIM, serial 51D000000001, protocol 1.0, not calibrated) at socket://localhost:5599, simulated" and exited 0; simulator stopped, port free |
| `e2e` job | PyYAML: `jobs.e2e` on `ubuntu-latest`, 75 min limit, same install as `test`, runs `PYTHON=python tools/run_e2e.sh`; workflow on push to `main`, pull request and by hand |
| `tests/lr_tests/test_film_constants.py` | 13 tests OK (120 width 61.5 mm, uncut lengths, reviewed values unchanged) |
| grep | scenario 4: `test_a_strip_and_leader_under_215_mm_is_refused_before_the_film_moves` asserts the app's refusal; scenario 6: `SLIP_RATE = 0.02` sent as `slip:rate=…` and read back; `docs/SIMULATOR.md`: the review table (12 × "Reviewed by LH-AIO, 2026-12-17"), the three labels and the cut-tongue note |
| scratch | no `dumbconvert-tests-*`, `pytest-of-*` or `lobster-roll-e2e*` folder in `$TMPDIR` newer than the start of the gate |

Older scratch still in `$TMPDIR`, left alone because it predates the gate: three `dumbconvert-tests-*`
folders from 2026-12-17 19:58–20:57 (about 410 MB each) and `pytest-of-michaelruml` from 2026-12-16 (3.7 GB).

## 2026-12-18, phase 10 build script (on top of `6af705e7`)

`packaging/build_lobster_roll.sh` is not a CI job (it needs a Mac with the app's venv), so it and the
two checks of the built app ran on the Mac (macOS 26.1, Apple Silicon, `.venv`, Python 3.13, PyInstaller
6.22.3 installed into the venv for this, python-gphoto2 2.6.4 / libgphoto2 2.5.34).

| Check | Result |
|---|---|
| `./packaging/build_lobster_roll.sh` | built `dist/Lobster Roll.app` (182 MB) and `dist/Lobster-Roll-0.0.1-macos-arm64.zip`, about 35 s; `slim.py` removed 122 files (45.4 MB), `slim_lobster_roll.py` then 114 links left pointing at them; liblcms2 repointed at imagecodecs' copy with no missing symbols; Info.plist `CFBundleShortVersionString` 0.0.1, `CFBundleIdentifier` `cz.lobsterholder.lobsterroll` (placeholder); `Contents/Resources/licenses/` holds `LICENSE`, `NOTICE.md`, `LGPL-2.1.txt`, `LGPL-3.0.txt`, `README.md` |
| `codesign --verify --deep --strict --verbose=2 "dist/Lobster Roll.app"` | passes (ad-hoc). Before `slim_lobster_roll.py` it failed with "No such file or directory": the 114 dangling links |
| `packaging/check_bundle.py` | OK: 21 camera drivers in the bundle's `gphoto2/libgphoto2/camlibs`, 2797 camera models, 4 port drivers, 7 ports, negpy_capture 0.71.1 |
| `packaging/check_simulator.py` | OK: "SIMULATED Robolobster badge: shown", "Robolobster 0.1.0 (hw SIM, serial 51D000000001, protocol 1.0, not calibrated) at the in-process simulator, simulated", about 1 s |
| `--robolobster-sim --tcp 0` (bundled, offscreen) | served the simulator and its control port; `python -m lobster_roll --device socket://127.0.0.1:<port> --check-connection` got hello from it; stopped afterwards |
| `ruff check .` / `pyright` / `tools/check_hooks.py` | clean / 0 errors / all 7 hooks in place |
| `shellcheck packaging/build_lobster_roll.sh` | clean |
| unittest (`QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests`) | 1009 tests OK (5 skipped, 1 expected failure), 17 min 3 s; includes the new `lr_tests.test_launch_options` (15) and `lr_tests.test_packaging` (7) |

## 2026-12-18, phase 10 signing (on top of `b5e088dc`)

`packaging/sign_and_notarize.sh` and `packaging/entitlements.plist`, run on the Mac (macOS 26.1, Apple
Silicon, `.venv`). Not a CI job: it needs the built app and, for its Developer ID path, the keychain.

| Check | Result |
|---|---|
| `bash -n packaging/sign_and_notarize.sh` | OK |
| `shellcheck packaging/*.sh` | clean (shellcheck installed, `/opt/homebrew/bin/shellcheck`) |
| `./packaging/build_lobster_roll.sh` | built `dist/Lobster Roll.app` (182 MB) and its zip, ad hoc |
| `./packaging/sign_and_notarize.sh` | **`RESULT: ad-hoc signed (not for distribution)`**, exit 0. **Ad-hoc path**, because both credentials are missing: `security find-identity -v -p codesigning` lists only `Apple Development: Michael Ruml (AX2G9QKL54)` (no `Developer ID Application` identity), and `xcrun notarytool history --keychain-profile lobster-roll-notary` answers "No Keychain password item found for profile". The script named both and printed the one-time setup. Notarisation was therefore not attempted (not a failure) |
| `codesign --verify --deep --strict "dist/Lobster Roll.app"` | passes (valid on disk, satisfies its Designated Requirement) |
| `packaging/check_simulator.py` / `check_bundle.py` on the signed app | OK (badge shown, hello from the in-process simulator) / OK (21 camlibs, negpy_capture 0.71.1) |
| Developer ID signing, rehearsed | on a copy of the app, the script's own `sign_app` with the `Apple Development` identity (the same team signs every file, so library validation applies as for a Developer ID): 189 Mach-O files and frameworks deepest first, then the app, hardened runtime (`flags=0x10000(runtime)`), secure timestamp, empty entitlements, about 40 s; `codesign --verify --deep --strict` passed, `check_bundle.py` OK (21 camlibs), `check_simulator.py` OK. No entitlement needed so far (`docs/RELEASING.md`, *Entitlements*). The copy was deleted |
| `ruff check .` / `pyright` / `tools/check_hooks.py` | clean / 0 errors / all 7 hooks in place |
| unittest (`QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests`) | 1020 tests OK (5 skipped, 1 expected failure), 17 min 6 s; includes `lr_tests.test_packaging` (18: `SignScriptTest` 6, `SignScriptRunTest` 5 on a made-up app with `LOBSTER_ROLL_SIGN_IDENTITY=-` or a made-up identity and profile) |

## 2026-12-18, phase 10 docs (on top of `4a45b547`)

Docs only, plus `tests/lr_tests/test_docs.py`. Run on the Mac (macOS 26.1, Apple Silicon, `.venv`).
No build or signing step changed, so the app was not rebuilt.

| Check | Result |
|---|---|
| `tests/lr_tests/test_docs.py` | 9 tests OK: every relative link and `#anchor` in `README.md`, `CONTRIBUTING.md`, `docs/USER_GUIDE.md` and `docs/RELEASING.md` resolves; the User Guide's film numbers match `MIN_STRIP_MM`, `RECOMMENDED_STRIP_MM`, `NIP_SPACING_MM`, `DEFAULT_LEADER_MM` and the 35 mm pitch, and it quotes the app's own texts; the three `RESULT:` lines are the script's; the app's, firmware's and SPEC's protocol versions agree |
| `ruff check .` / `pyright` / `tools/check_hooks.py` | clean / 0 errors / all 7 hooks in place |
| unittest (`QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests`) | 1029 tests OK (5 skipped, 1 expected failure), 17 min 7 s |

## 2026-12-18, phase 10 Linux portability job (on top of `9cb3aa6b`)

The new *portability* job in `lobster-roll.yml` runs on GitHub (ubuntu-latest); its steps were first
rehearsed on the Mac (macOS 26.1, Apple Silicon, `.venv`), where the macOS-only check has teeth.

| Check | Result |
|---|---|
| `tools/check_portable_imports.py` | OK: 41 `lobster_roll` modules imported on darwin, nothing macOS-only (`_scproxy`, which `urllib.request` imports for itself on macOS, is allowed) |
| `python -m unittest discover -s tests/lr_tests -t tests` (the job's step) | 756 tests OK, 7 min 52 s; includes the new `lr_tests.test_check_portable_imports` (7) |
| `LOBSTER_ROLL_CHECK_SIMULATOR=1 python -m lobster_roll --simulate` | "SIMULATED Robolobster badge: shown", hello from the in-process simulator, exit 0 |
| `--robolobster-sim --tcp 5555`, then `--device socket://localhost:5555 --check-connection` and the conformance suite over it | hello answered; 42 tests OK (5 skipped), 51 s; the simulator stopped on `kill` |
| `ruff check .` / `pyright` / `tools/check_hooks.py` / `actionlint` | clean / 0 errors / all 7 hooks in place / clean |

## 2026-12-19, phase 09B gate (on top of `20b6ec00`)

The phase's gate, run on the Mac (macOS 26.1, Apple Silicon, `.venv`, Python 3.13.15) before the
commit that adds the 09B end-to-end tests and docs. The unit suite and the E2E run were run one after
the other (run together, `run_e2e.sh` reports the unit suite's scratch folder as left behind).

| Check | Result |
|---|---|
| `ruff check .` / `pyright` / `tools/check_hooks.py` | clean / 0 errors / all 7 hooks in place (no new hook this phase) |
| `tools/check_protocol_film_level.py` | protocol is film-level: 25 files checked |
| `git diff 23fbcf83 -- protocol firmware` (the phase's start, before `5ba594d1`) | empty: no protocol or firmware change |
| unittest (`QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests`) | 1184 tests OK (10 skipped, 1 expected failure), 28 min 15 s |
| `tools/run_e2e.sh` (both modes, offscreen) | 28 passed in 40 min 58 s, nothing left in `$TMPDIR`. New: `test_set_up_robolobster_then_check_calibration_agrees` (live view with latency, noise and blur; Check Calibration's drift after the set-up 0.26 mm on the truth, limit 0.5 mm est.), `test_teaching_an_uncut_120_roll_with_noise_and_latency_then_scanning_it` (learned spacing 0.03 mm of film from the truth, limit 0.1 mm est.) and `test_re_centre_mid_roll_keeps_a_drifting_roll_centred` (frames 1-9 within 0.18 mm, limit 0.3 mm est.); the measuring wizard still tested once, through Advanced… |
