---
type: reference
title: Vendored NegPy capture layer
created: 2026-12-16
tags:
  - vendor
  - negpy
  - camera
related:
  - '[[ARCHITECTURE]]'
---

# Vendored: NegPy's capture layer (`negpy_capture`)

NegPy's Qt-free camera capture code, copied from one NegPy release so Lobster Roll can drive a
tethered camera through libgphoto2, or a simulated one, without NegPy's desktop app.

This is **not** DumbConvert's NegPy. DumbConvert's own NegPy fork lives in `vendor/negpy/` as the
package `negpy` and is only ever updated by merging DumbConvert. This folder holds a second, smaller
copy under its own package name, `negpy_capture`, so the two never collide.

## Source

| | |
|---|---|
| Repository | https://github.com/marcinz606/NegPy |
| Tag | `0.71.1` (fetched as `refs/negpy-tags/0.71.1`) |
| Commit | `95003af8f82a1f9e2fc284b3456f0b4cbff2e667` |
| Licence | GPLv3, by marcinz606 and the NegPy contributors. `LICENSE` is NegPy's, copied unchanged from the tag. |
| Vendored | 2026-12-16 |

## Files

| NegPy 0.71.1 (`negpy/infrastructure/…`) | Here (`negpy_capture/…`) |
|---|---|
| `capture/__init__.py` | `__init__.py` |
| `capture/base.py` | `base.py` |
| `capture/gphoto.py` | `gphoto.py` |
| `capture/settings.py` | `settings.py` |
| `capture/protocol.py` | `protocol.py` |
| `simulated/__init__.py` | `simulated/__init__.py` |
| `simulated/gphoto.py` | `simulated/gphoto.py` |
| `simulated/images.py` | `simulated/images.py` |
| `simulated/scanlight.py` | `simulated/scanlight.py` |

Left out: the Lento Dock (`capture/lento_dock.py`, `simulated/lento_dock.py`), the Scanlight driver
and lights (`capture/scanlight.py`, `capture/lights.py`), `capture/raw_demosaic.py`, the simulated
film scanner (`simulated/scanner.py`), `services/capture/` (`meter.py` and `focus_meter.py` are
vendored later only if a task uses them) and all PyQt6 desktop code. `gphoto.py` needs none of them.

## Local changes

Every change is made by `tools/vendor_negpy_capture.py`; nothing is edited by hand. Re-running it
on the same tag (`.venv/bin/python tools/vendor_negpy_capture.py 0.71.1`) must leave `git diff` empty.

1. **One header line** at the top of each file: `# Vendored from NegPy 0.71.1 (95003af), <source path>; imports moved, see VENDORED.md.`
   (`imports moved and patched for Lobster Roll` on a file that change 5 touches).
2. **Imports moved** to the `negpy_capture` package (plain text replacements, in this order):

   | NegPy | Here |
   |---|---|
   | `from negpy.infrastructure.capture import protocol` | `from negpy_capture import protocol` |
   | `negpy.infrastructure.capture.<module>` | `negpy_capture.<module>` |
   | `from negpy.infrastructure import simulated` | `from negpy_capture import simulated` |
   | `negpy.infrastructure.simulated.<module>` | `negpy_capture.simulated.<module>` |

3. **Imports kept on DumbConvert's NegPy** (`vendor/negpy`, package `negpy`). All exist there with
   the same interface: `negpy.kernel.system.i18n` (`tr(source, /, **values)`),
   `negpy.kernel.system.logging` (`get_logger`), `negpy.infrastructure.loaders.constants`
   (`SUPPORTED_JPEG_EXTENSIONS`, `SUPPORTED_RAW_EXTENSIONS`, `SUPPORTED_TIFF_EXTENSIONS`) and
   `negpy.features.process.models` (`ProcessMode`, same three values as in NegPy 0.71.1). The script
   fails if a file imports any other `negpy` module.
4. **Packaging added:** `pyproject.toml` (distribution `negpy-capture`, package `negpy_capture`,
   GPL-3.0; optional extra `camera` = `gphoto2>=2.5` outside Windows), this file and `LICENSE`.
5. **Patches in `gphoto.py`** (`PATCHES` in the script: exact replacements, each of which must match
   once, so a NegPy update that moves the code fails instead of shipping unpatched). Added
   2026-12-17 for Lobster Roll's gphoto backend (`lobster_roll/camera/gphoto_backend.py`):

   | Change | Why |
   |---|---|
   | `GphotoCamera(..., on_frame=None)`, stored as `self._on_frame`; `_publish_frame` calls it with the JPEG bytes and returns, instead of writing `jpeg_path` | Live view in memory: Lobster Roll's camera interface delivers frames to a callback, with no file to poll. Without `on_frame` the file is written as before. |
   | `class NotRawError(GphotoError)`, raised by `_require_raw` in place of `GphotoError` | So the backend can tell "the camera is set to JPEG" (`camera.NotRaw`) from a failed shot (`camera.CaptureFailed`) without matching the translated message. Still a `GphotoError`, so NegPy's own `except` clauses are unchanged. |

With neither option used, behaviour is NegPy's. Two things to know:

- The simulator is switched on by NegPy's own variable, `NEGPY_SIMULATE_HARDWARE=1`.
- The live-view files keep NegPy's names in the temp folder (`negpy_scanlight_live.jpg`,
  `negpy_scanlight_settings*.json`). Lobster Roll's gphoto backend passes `on_frame`, so it writes
  no live-view file, and points `jpeg_path` and `settings_path` (the settings JSON the preview
  thread still writes every 2 s) at a folder of its own that it removes on close, so it never
  shares them with a running NegPy.

## Install

Part of the source setup in the README, after DumbConvert's steps:

```sh
uv pip install -e './vendor/negpy-capture[camera]'
```

Without the `camera` extra only the simulated camera works.

## Update to a new NegPy tag

1. Fetch only that tag, under its own ref name, and rewrite the files:

   ```sh
   .venv/bin/python tools/vendor_negpy_capture.py <tag> --fetch
   ```

   `--fetch` sets `remote.negpy.tagOpt` to `--no-tags` and runs
   `git fetch negpy refs/tags/<tag>:refs/negpy-tags/<tag>`, so NegPy's tags never enter the fork's
   tag namespace or get pushed with `--tags`.
2. If the script reports a new `negpy` import, either add that module to the file list (and to
   `FILES` in the script) or confirm it exists in `vendor/negpy` and add it to `ALLOWED_NEGPY`.
3. Review `git diff vendor/negpy-capture`. Update this file: tag, commit, date, file list, and any
   new local change. Set `version` in `pyproject.toml` to the tag.
4. Reinstall (`uv pip install -e './vendor/negpy-capture[camera]'`) and run the tests
   (`QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests`).
5. Commit the refresh on its own.
