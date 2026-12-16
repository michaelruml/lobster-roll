# Local CI runs

GitHub Actions are not yet enabled on the fork (`gh run list -R michaelruml/lobster-roll` shows no
runs). Until they are, the workflow's jobs are run on the Mac after each push and recorded here
(decision D8). A green local run counts as passing. Jobs that need Linux, Windows, Docker or ESP-IDF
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
