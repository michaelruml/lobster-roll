---
type: reference
title: Merging upstream into Lobster Roll
created: 2026-12-17
tags:
  - upstream
  - dumbconvert
  - negpy
  - merge
related:
  - '[[ARCHITECTURE]]'
  - '[[VENDORED]]'
  - '[[CI-LOCAL]]'
---

# Merging upstream

Lobster Roll is a fork of DumbConvert that stays close to it, so DumbConvert's releases can be
merged often and cheaply. This is the procedure. For the layout, see [ARCHITECTURE.md](ARCHITECTURE.md).

## Remotes

| Remote | Repository | Push |
|---|---|---|
| `origin` | michaelruml/lobster-roll (ours) | yes, `main` only |
| `upstream` | jiijii0/dumbconvert | disabled |
| `negpy` | marcinz606/NegPy | disabled; `tagOpt --no-tags` |

## Merge DumbConvert

Merge `upstream/main` at least for every DumbConvert release, and whenever it has changed a file
Lobster Roll hooks into.

```sh
git switch main && git pull
git fetch upstream
git log --oneline main..upstream/main          # what is coming
git merge upstream/main                        # a merge commit; never rebase main, it is pushed
```

Then, before pushing:

1. **Resolve conflicts** at the hooks by keeping upstream's change and putting the hook back on
   top of it, as small as before.
2. **Check the hooks:** `.venv/bin/python tools/check_hooks.py`. It fails if a hook marker is gone,
   doubled or unlisted. A merge can drop a hook without any conflict, so run it every time.
3. **Check the seams below** that carry no marker.
4. **Re-diff the copied files** (next section).
5. **Reinstall and test:** `uv pip install -r requirements.txt -r requirements-dev.txt`, and if
   `vendor/negpy` changed, `uv pip install ./vendor/negpy/negpy_core` and
   `uv pip install --no-deps -e ./vendor/negpy`. Then `.venv/bin/ruff check .`, `.venv/bin/pyright` and
   `QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests`.
6. **Push** to `origin` and wait for the *Lobster Roll* workflow to pass.
7. **Workflows:** `gh workflow list -R michaelruml/lobster-roll --all`. Upstream's *Tests*,
   *Flatpak* and *website* stay disabled across merges. If the merge brought a new upstream
   workflow, disable it the same way: `gh workflow disable "<name>" -R michaelruml/lobster-roll`.

DumbConvert's tags (`v0.2.1`, `linux-0.2.1`, …) come with the fetch, as in any fork. Give Lobster
Roll's own release tags a prefix that cannot collide with them.

## Where Lobster Roll touches DumbConvert

**Marked hooks.** The only edits to DumbConvert's own files. Each is marked
`# LOBSTER-ROLL HOOK: <name>` and listed in `HOOKS` in `tools/check_hooks.py`; add any new hook to
both this table and that list.

| Hook | File | What it does |
|---|---|---|
| `settings-identity` | `dumbconvert/__init__.py` | `IDENTITY`, the settings' organisation and app name (`Lobster Roll`). Under any name but DumbConvert's, `settings()` skips the legacy copy. |
| `about` | `dumbconvert/app.py` (Settings › About, after the About text) | When the app runs as Lobster Roll: rewrites the About text to "Lobster Roll 0.0.1, built on DumbConvert …" and adds the Robolobster traffic switch and Copy Diagnostics… (`lobster_roll.diagnostics.build_about_rows`). |
| `capture-tab` | `dumbconvert/app.py` (the tab row) | Adds `"Capture"` as the last name in the tab tuple, so it is tab 4 and tabs 0–3 keep their meaning; builds `lobster_roll.capture.page.CapturePage` as `main_stack` page 3, `lobster_roll.capture.manual.ManualMode` behind it (no thread or device until Connect), `lobster_roll.capture.roll_job.ResumeOffer` (Resume Roll, checked once `offer_restore()` has returned), `lobster_roll.capture.roll_scan.RollScan` (the Roll scan panel; a finished roll goes to Convert through `handoff.hand_over()`), and moves its button to the front of the row. |
| `capture-tab-switch` | `dumbconvert/app.py` (`set_tab`) | Maps tab 4 to page 3 (`{2: 1, 3: 2, 4: 3}`) and, at the end of `set_tab`, calls `capture_page.set_active(index == 4)`, so the page's own keys are on only there. DumbConvert's keys stay off on Capture (`working = index in (0, 1)`). |
| `capture-tab-toolbars` | `dumbconvert/app.py` (`_update_toolbars`) | No toolbar and no Pro tools while the Capture page shows. |
| `manual-folder` | `dumbconvert/app.py` (`_build_settings`, Scanning setup) | Adds the "Manual captures" row (`lobster_roll.capture.manual.build_settings_row`): the folder Capture Frame saves single frames in, and Choose…. |
| `frame-advance` | `dumbconvert/app.py` (`_build_settings`, after Scanning setup) | Adds the "Frame advance" section (`lobster_roll.advance.settings_panel.build`) as `self.frame_advance`: Fixed / Detect, film format, distance, frames per strip and leader. |

**Seams with no marker.** Upstream names Lobster Roll relies on without editing them. If a merge
renames or changes one, the tests in `tests/lr_tests/` usually fail; check them by hand anyway.

- `dumbconvert.app.APP_NAME`, patched by `lobster_roll/__main__.py` before `main()`.
- The `MallocSpaceEfficient` restart at the top of `dumbconvert.app.main()`: the launcher sets the
  variable first and restarts as `python -m lobster_roll`. If upstream's restart changes, follow it.
- `dumbconvert.settings()`, called by `lobster_roll.prefs.settings()`.
- `MainWindow.add_rolls(list[Path])`, the entry point for a finished roll
  (`lobster_roll.capture.handoff.hand_over()`), with `MainWindow.group` (the roll `add_rolls` shows),
  `MainWindow.groups`, `MainWindow.rename_group(group, name)` and `MainWindow.set_tab(0)`.
- `dumbconvert.app.RollProgress`, a second instance of which shows a Roll scan's progress on the Capture page.
- `MainWindow._recovery_path()`: Lobster Roll's log (`lobster_roll.logging_setup`) sits in its folder,
  beside DumbConvert's `dumbconvert.log`. `MainWindow.toast` and `dumbconvert.app.Switch` are used for the
  error notice and the Robolobster traffic switch.
- `tests/support._isolated_settings`, used by `tests/lr_tests/__init__.py`.

Never edit `packaging/build.sh`, `.github/workflows/*.yml` (other than `lobster-roll.yml`),
`dumbconvert/keys.py`, `tests/support.py` or DumbConvert's tests. Leave `run.command` and
`packaging/launch.py` as upstream's.

## Re-diff the copied files

Two Lobster Roll files started as copies of upstream ones. After each merge, see what upstream
changed in the original and carry over what applies:

```sh
git diff ORIG_HEAD HEAD -- packaging/build.sh .github/workflows/tests.yml
```

| Upstream | Lobster Roll |
|---|---|
| `packaging/build.sh` | `packaging/build_lobster_roll.sh` |
| `.github/workflows/tests.yml` | `.github/workflows/lobster-roll.yml` |

To compare them side by side: `git diff --no-index .github/workflows/tests.yml .github/workflows/lobster-roll.yml`
and `git diff --no-index packaging/build.sh packaging/build_lobster_roll.sh`. Expected differences in
the workflows: the Python version, the extra installs (`requirements-dev.txt`, `vendor/negpy-capture[camera]`),
pyright, the hook check, no Windows job. In the build scripts: the app's name, bundle ID and version
(`lobster_roll.__version__`), the launcher (`packaging/launch_lobster_roll.py`), the extra collects
(`lobster_roll` with its simulator, `gphoto2` and its `libgphoto2` driver tree, `negpy_capture`,
`serial`), `slim_lobster_roll.py` instead of `slim.py`, `fix_dylibs_lobster_roll.py`, the licences folder
and the zip's name. Upstream's `slim.py` is not copied: `packaging/slim_lobster_roll.py` imports it and
calls its `main()`, `links()` and `is_macho()`, so a merge that renames those breaks the build (on
purpose, loudly).

## Refresh `vendor/negpy-capture`

`vendor/negpy-capture` is NegPy's Qt-free capture layer, pinned to one NegPy tag. To move it to a
new tag, fetch only that tag under its own ref name and rewrite the files with the script:

```sh
.venv/bin/python tools/vendor_negpy_capture.py <tag> --fetch
```

`--fetch` runs `git fetch negpy refs/tags/<tag>:refs/negpy-tags/<tag>` (with
`remote.negpy.tagOpt --no-tags`), so NegPy's tags never enter the fork's tag namespace or get
pushed with `--tags`. Then follow the update procedure in
[vendor/negpy-capture/VENDORED.md](../vendor/negpy-capture/VENDORED.md): review the diff, update
`VENDORED.md` and the version in `pyproject.toml`, reinstall, test, and commit the refresh on its own.

## `vendor/negpy` is DumbConvert's

`vendor/negpy` is DumbConvert's own fork of NegPy, with DumbConvert's changes in it. It is only
ever updated by merging DumbConvert. Never edit it here, and never copy files into it from the
`negpy` remote: anything Lobster Roll needs from NegPy goes into `vendor/negpy-capture`.
