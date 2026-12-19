# Lobster Roll roadmap

What comes after the first release, in priority order. Each increment has a goal, its scope, what it
depends on, and how it is tested. Every test plan starts in simulation: `unittest` on
`SimRobolobster` and `SimulatedCamera` (in-process, or `python -m lobster_roll.sim --tcp 5555` for the
whole app), the same way `tests/lr_tests/` tests the Roll scan today ([ARCHITECTURE.md](ARCHITECTURE.md#roll-scan)).
Hardware tests on the bench (the Nikon D810 first) come after the simulated ones pass.

The rules that hold for every increment:

- DumbConvert's own files change only at a `# LOBSTER-ROLL HOOK:` marker ([UPSTREAM.md](UPSTREAM.md));
  increment 13 is about having fewer of them, so no increment should add one without a reason.
- Protocol changes are minor versions: additive only, offered through `caps`
  ([protocol/SPEC.md](../protocol/SPEC.md#4-versioning)).
- Importing `lobster_roll` never imports a macOS-only module ([ARCHITECTURE.md](ARCHITECTURE.md#platform-policy)).
- Numbers marked *est.* are estimates to be checked on the bench.

| # | Increment | Depends on | Issue |
|---|---|---|---|
| 1 | [Histogram in the Capture tab](#1-histogram-in-the-capture-tab) | — | [#1](https://github.com/michaelruml/lobster-roll/issues/1) |
| 2 | [Frame detection v1](#2-frame-detection-v1) | — | [#2](https://github.com/michaelruml/lobster-roll/issues/2) |
| 3 | [End-of-film and jam detection](#3-end-of-film-and-jam-detection) | 2 | [#3](https://github.com/michaelruml/lobster-roll/issues/3) |
| 4 | [Live Roll analysis](#4-live-roll-analysis) | — | [#4](https://github.com/michaelruml/lobster-roll/issues/4) |
| 5 | [Focus helpers](#5-focus-helpers) | — | [#5](https://github.com/michaelruml/lobster-roll/issues/5) |
| 6 | [Camera breadth](#6-camera-breadth) | — | [#6](https://github.com/michaelruml/lobster-roll/issues/6) |
| 7 | [ImageCaptureCore fallback backend](#7-imagecapturecore-fallback-backend) | — | [#7](https://github.com/michaelruml/lobster-roll/issues/7) |
| 8 | [Vendor SDK helpers](#8-vendor-sdk-helpers) | 7 | [#8](https://github.com/michaelruml/lobster-roll/issues/8) |
| 9 | [Firmware over the app](#9-firmware-over-the-app) | — | [#9](https://github.com/michaelruml/lobster-roll/issues/9) |
| 10 | [Optional film sensor hardware](#10-optional-film-sensor-hardware) | 3 | [#10](https://github.com/michaelruml/lobster-roll/issues/10) |
| 11 | [Single-cable setup](#11-single-cable-setup) | — | [#11](https://github.com/michaelruml/lobster-roll/issues/11) |
| 12 | [Linux packaging](#12-linux-packaging) | a stable macOS release | [#12](https://github.com/michaelruml/lobster-roll/issues/12) |
| 13 | [Upstreaming an "extra tab" hook](#13-upstreaming-an-extra-tab-hook) | — | [#13](https://github.com/michaelruml/lobster-roll/issues/13) |

## 1. Histogram in the Capture tab

Issue: [#1](https://github.com/michaelruml/lobster-roll/issues/1).

**Goal.** See exposure and clipping while setting up a roll, before the first frame is wasted:
an R/G/B histogram of the live view, then of the RAW after each capture, with a clipping warning.

**Scope.**
- A histogram on the Capture page, fed from the camera worker's `live_frame`. Reuse DumbConvert's
  `dumbconvert/pro.py`: `image_rgb()` (safe off the UI thread), `histogram()`, `clipped_counts()` and
  its `Histogram` widget, imported, not copied. If the widget does not fit the Capture page, wrap it
  in `lobster_roll/capture/` rather than changing `pro.py`.
- Computed on a shrunk frame, latest-frame-only like live view itself, so a fast body never queues
  histogram work.
- After each capture (Manual mode's Capture Frame and every Roll scan frame), a second histogram from
  the RAW: per channel, against the camera's white level, through the same RAW reader DumbConvert
  uses. Live view is a JPEG, so it is labelled as live view and the RAW one as the frame.
- A clipping line ("Highlights clip in R.", "Shadows clip.") in DumbConvert's `warn` colour
  (`COLORS["warn"]` in `dumbconvert/app.py`), with `pro.py`'s `CLIP_SHARE` as the threshold.
- Not in scope: exposure advice, auto exposure.

**Depends on.** Nothing new. Uses the camera worker and the simulated camera as they are.

**Test plan (simulation first).**
- Unit: a synthetic frame with a known share of 255 values per channel gives the expected
  `clipped_counts()` and warning text; one under `CLIP_SHARE` gives none.
- `SimulatedCamera` with its exposure raised until the gate is blown out: the live-view histogram
  warns, and the RAW histogram of the DNG it captures warns too; at a normal exposure neither does.
- Capture-page render test (offscreen Qt): the histogram is drawn and the warning uses `COLORS["warn"]`.
- A slow-paint test: with live view at full rate, at most one histogram is pending.

## 2. Frame detection v1

Issue: [#2](https://github.com/michaelruml/lobster-roll/issues/2).

**Goal.** Replace the `FrameDetection` stub in `lobster_roll/advance/strategy.py` (which today moves by
the fixed pitch and says "Frame detection is coming in a later version.") with a detector that finds
the gap between frames, centres each frame before it is captured, and returns verdicts the Roll scan
already understands (`Verdict.FRAME`, `NO_FILM`, `JAM`; `Correction.offset_mm`, `confidence`).

**Scope.**
- **Brightness profile along the film axis.** Average the live view across the film, find the frame
  gap (the bright band between two dense frames on a negative), and return its offset from the gate
  centre in mm, using the gate's mm per pixel from the camera's view. A weak or ambiguous profile
  returns a low `confidence`, which the Roll scan ignores.
- **Nudge before capture.** After the frame-to-frame move, SETTLE asks the strategy; a confident
  offset becomes a small correcting move (within a limit, *est.* a quarter of the pitch) before
  CAPTURE.
- **Re-check after capture** on the NEF's embedded preview (any RAW with an embedded JPEG), which is
  sharper than live view and not blurred by motion. A large error there pauses the scan or corrects
  the next move.
- **Verdicts from the camera.** "No film" when the gate is blank and bright; "jam" when the image did
  not move although the film should have (today's `motion_check`, folded into the detector).
- **Per-roll pitch learning for 120.** 120 frame spacing varies by camera back. Learn the pitch from
  the first frames' measured gaps and use it for the rest of the roll; save it in `.roll.json` so a
  resumed roll keeps it.
- **Live-view shutter, only if needed.** If motion blur in live view while the film moves hurts
  detection, add a live-view shutter setting that applies only while live view runs and never touches
  the exposure locked at ARM (which is read back before every shot).

**Depends on.** Nothing new. Uses the `AdvanceStrategy` protocol, `Correction` and `Verdict` as they are.

**Test plan (simulation first).**
- Unit tests on rendered `SimulatedCamera` frames (`render()` with known offsets) for 35 mm and each
  120 format: the detected offset is within *est.* 0.3 mm of the film truth's, at known confidence.
- Whole-roll tests in `test_roll_scan.py` style with `slip` and `stall` faults injected: with detection
  on, every captured frame's position (from the film truth, not from the job) stays within tolerance
  over a 36-frame strip; with `FixedIncrement` it drifts.
- 120 roll with a pitch that differs from the preset: the learned pitch converges within the first
  frames and survives a resume.
- Recorded live-view clips from the bench (dense frames, thin frames, a blank frame, a frame with a
  dark sky edge) stored as test fixtures; the detector's answers on them are pinned in tests.

**Note from phase 09B (calibration redesign, 2026-12-19).** Set Up Robolobster (`calibration/auto.py`),
the taught frame spacing and Re-centre (`capture/roll_job.py`) were built and tested on the simulator
only. Their precision figures are *estimates* still to be checked on the D810 bench with real
negatives, dense and thin: image shift read to *est.* ±0.1 px (`calibration/shift.py`), each roller's
backlash to *est.* ±0.05 mm, the learned frame spacing to *est.* ±0.1 mm, and a person centring a frame
by eye to *est.* ±0.2 mm (`tests/lr_tests/centring.py`). The teach step is manual today: the person
centres the first frames on the live-view centre line. Once this detector centres frames reliably, it
can replace that step (and the Re-centre prompt): the same commanded travel between centred frames
gives the spacing, with the detector doing the centring.

## 3. End-of-film and jam detection

Issue: [#3](https://github.com/michaelruml/lobster-roll/issues/3).

**Goal.** End a Roll scan by itself when the film runs out, and stop on a jam, from frame detection
alone, with no hardware sensor.

**Scope.**
- "No film" in the gate after a frame-to-frame move ends the strip: on cut strips it goes to the next
  strip's LOAD, on a single strip it finishes the roll at the last frame seen, instead of the frame
  count. The frame count stays as an upper limit.
- "Jam" pauses in FAULT with one sentence, as `motion_check` does now; a slip that frame detection
  corrected does not count as a jam.
- The Roll scan panel no longer needs the user to know the frame count in advance; "End" in
  [ARCHITECTURE.md](ARCHITECTURE.md#roll-scan) is updated.

**Depends on.** Increment 2.

**Test plan (simulation first).** `SimRobolobster`'s `film_end` and `jam` faults at chosen `at_mm`:
the job ends or pauses at the right frame, with the right message, on 35 mm and 120, on a single strip
and on cut strips. A thin, almost clear frame is not taken for "no film".

## 4. Live Roll analysis

Issue: [#4](https://github.com/michaelruml/lobster-roll/issues/4).

**Goal.** Show converted thumbnails while the roll is being scanned, so a bad exposure or a
mis-loaded strip shows up early, without re-running DumbConvert's whole-roll `analyze_roll`
(`dumbconvert/engine.py`) for every frame.

**Scope.**
- A provisional conversion of each new frame, on DumbConvert's existing render pools, with the roll
  baseline measured from the frames scanned so far, refreshed at a few points (*est.* after 3, 6 and
  12 frames), not every frame.
- The final hand-off is unchanged: the finished roll is still handed over whole and analysed once by
  DumbConvert ([ARCHITECTURE.md](ARCHITECTURE.md#how-the-parts-talk)).
- No new hook in `dumbconvert/app.py` if the engine's functions are enough; otherwise one hook, named.

**Depends on.** Nothing new.

**Test plan (simulation first).** A simulated 36-frame roll: a thumbnail appears for each frame
within a time limit on a `VirtualClock`; `analyze_roll` is called a bounded number of times (counted
with a patch); the hand-off result is identical to today's.

## 5. Focus helpers

Issue: [#5](https://github.com/michaelruml/lobster-roll/issues/5).

**Goal.** Make focusing on the film grain quick and repeatable.

**Scope.**
- **Aimable magnifier.** Canon `eoszoom` + `eoszoomposition`, Nikon `liveviewimagezoomratio` +
  `changeafarea`. The vendored `negpy_capture/gphoto.py` aims only Sony's today (`_MAGNIFIERS`); add the
  others in Lobster Roll's camera backend, with each body's coordinate space tested and recorded.
- **Focus meter.** A sharpness score (gradient energy) of the magnified live view, with peak hold, on
  the Capture page.
- **AF and MF drive** (`autofocusdrive`, `manualfocusdrive`) where libgphoto2 offers them for the body,
  as buttons; hidden where it does not.

**Depends on.** Nothing new. Bench time per body for the coordinate spaces.

**Test plan (simulation first).** `SimulatedCamera` gains a focus position that blurs its rendering
and fake magnifier/focus widgets: the meter peaks at the in-focus position, the magnifier lands where
it was aimed, and a body without the widgets hides the controls. Then the D810 on the bench.

## 6. Camera breadth

Issue: [#6](https://github.com/michaelruml/lobster-roll/issues/6).

**Goal.** Move Fujifilm, OM System and Panasonic from "expected to work" to tested and documented
([CAMERAS.md](CAMERAS.md)), handle Sony's mode-2 shutter, and keep up with libgphoto2.

**Scope.**
- Bench tests and per-brand notes for Fujifilm (USB TETHER SHOOTING AUTO; no `capturetarget`, so shots
  are deleted after download; capture re-fires when AF fails, which matters for manual-focus macro
  lenses), OM System (RAW/Control mode; OM-1 II manual-focus capture fixed only in libgphoto2 master)
  and Panasonic (PC(Tether); slow captures on S5II and G9II).
- A Sony mode-2 workaround: such bodies step the shutter one notch at a time, so setting a shutter
  speed walks the steps and reads back until the value matches.
- Track libgphoto2 releases after 2.5.34 (python-gphoto2 wheels): A7C II, OM-5 and the OM-1 II fix
  arrive that way. Bump the pin, rerun the bench list, update CAMERAS.md.

**Depends on.** Access to the bodies; nothing in the code.

**Test plan (simulation first).** Fake gphoto bodies in `test_gphoto_backend.py` for each quirk: a
Fuji body whose buffer fills unless shots are deleted, a Sony mode-2 body that only steps one notch,
a slow Panasonic capture within the timeout. Then a bench checklist per body, recorded in CAMERAS.md.

## 7. ImageCaptureCore fallback backend

Issue: [#7](https://github.com/michaelruml/lobster-roll/issues/7).

**Goal.** A camera backend for when libgphoto2 cannot hold the camera on macOS (`ptpcamerad`, error
-53, and Quit X / Reconnect does not help), built on ImageCaptureCore, which works alongside the daemon.

**Scope.**
- A small Swift helper process that reuses D810 Remote's PTP code (`photoclient`:
  `Transport/ICCTransport.swift`, `PTP/PTPCodes.swift`, `PTP/PTPData.swift`), spoken to over
  stdin/stdout JSON lines. Bundled inside `Lobster Roll.app` and signed with it.
- A Python backend in `lobster_roll/camera/macos_icc*.py` behind the existing `Camera` interface,
  chosen only after libgphoto2 fails with -53 or by a setting; it imports nothing macOS-only at import
  time.
- Nikon first (what D810 Remote already speaks); other vendors only as their PTP logic is added.
- D810 Remote's code has no repository and no licence yet: Michael decides its licence before it is
  bundled in a GPLv3 app.

**Depends on.** Nothing in Lobster Roll; the licence decision above.

**Test plan (simulation first).** The helper protocol tested against a fake helper (a Python script
speaking the same JSON lines), covering live view, the five controls, capture, errors and the helper
dying. D810 Remote's `FakeD810` covers the Swift side. Then the D810 with `ptpcamerad` holding it.

## 8. Vendor SDK helpers

Issue: [#8](https://github.com/michaelruml/lobster-roll/issues/8).

**Goal.** Reach bodies or features that libgphoto2 cannot, through the vendors' own SDKs, without
putting proprietary code in a GPLv3 app.

**Scope.**
- Each SDK only in a separate helper process speaking the increment 7 helper protocol, never linked
  into Lobster Roll.
- Only where the licence allows: Sony's Camera Remote SDK forbids redistribution without
  authorisation, Canon's EDSDK is proprietary, Fujifilm X Acquire is non-redistributable. The likely
  form is a helper the user builds or installs with their own SDK copy; check each licence first.

**Depends on.** Increment 7 (the helper protocol and the backend switch).

**Test plan (simulation first).** The same fake-helper tests as increment 7; a helper that is missing
or refuses gives a clear message and falls back to libgphoto2.

## 9. Firmware over the app

Issue: [#9](https://github.com/michaelruml/lobster-roll/issues/9).

**Goal.** Update the Robolobster firmware from Lobster Roll, without `idf.py`, a terminal or the
BOOT button.

**Scope.**
- The app knows which firmware it bundles and compares it with `hello`'s `fw`; it offers the update,
  never forces it, and refuses during a roll.
- Two routes, picked after a spike: esptool through the ESP32-S3's ROM download mode (today it needs
  BOOT + RESET by hand, [firmware/README.md](../firmware/README.md#flash)), with a protocol command that
  restarts the board into download mode, offered through a new `caps` value; or a UF2 bootloader
  (TinyUF2) and a copy to its drive.
- After flashing: `hello` again, the protocol version checked, the `calib` block kept (it lives in
  NVS, so a flash that keeps NVS keeps it; tested).

**Depends on.** Nothing new; a protocol minor version for the restart-to-download command.

**Test plan (simulation first).** `SimRobolobster` gains the new cap and the restart; a fake flasher
records the steps; tests cover the happy path, an unplug mid-flash (the app says how to recover with
BOOT + RESET), and a device that lacks the cap (the app shows the manual route). The firmware side is
tested in QEMU where it can be, then on a board.

## 10. Optional film sensor hardware

Issue: [#10](https://github.com/michaelruml/lobster-roll/issues/10).

**Goal.** An optional sensor for "film present" and end of film, for users who want certainty
without relying on the camera.

**Scope.**
- A reflective sensor (for example a TCRT5000-class module, *est.*) on a free GPIO of the
  ESP32-S3-Zero (not the drivers' 1/2/4/5 and 10–13, nor the console's 43/44), with a printed mount.
- A protocol minor version: a `film_sensor` value in `caps`, a `film` field in `status` and a `film`
  event. A device without it is unchanged; the host decides from `caps`.
- The Roll scan uses it alongside frame detection's "no film" (increment 3), not instead of it.

**Depends on.** Increment 3 for the host behaviour; a hardware revision of the holder.

**Test plan (simulation first).** Golden protocol examples for the new fields and the conformance
suite; `SimRobolobster` with the sensor cap following the film truth; a Roll scan that ends at the film
end by the sensor alone, and one with the sensor disagreeing with the camera (the scan pauses and
says which).

## 11. Single-cable setup

Issue: [#11](https://github.com/michaelruml/lobster-roll/issues/11).

**Goal.** One cable from the computer for the light, the camera and the Robolobster.

**Scope.**
- From the parked single-cable study (lobster-holder `auto-scan/PROGRESS.md`, 2026-12-15): one cable
  only works on a USB-C port that supplies 3 A, and the CS-LITE alone needs 1.6 A. An off-the-shelf
  powered hub for the prototype; one custom board with a hub and a power input in the tray for
  production.
- Software: find the Robolobster and the camera behind a hub, and say "the USB port could not supply
  enough current" on a brown-out (`boot` with `reason: "brownout"`).

**Depends on.** Michael un-parking the topic; the hardware choice.

**Test plan (simulation first).** `SimRobolobster`'s `reset` fault with a `brownout` boot reason gives
the right message and a clean `hello`; device discovery tested with fake port lists behind a hub.
Then the bench: current measured on each port with the motors at the hand-over.

## 12. Linux packaging

Issue: [#12](https://github.com/michaelruml/lobster-roll/issues/12).

**Goal.** A Linux build (Flatpak or AppImage) once the macOS release is stable.

**Scope.**
- Pick Flatpak or AppImage after a spike; package python-gphoto2's libgphoto2 the way the macOS
  build keeps its camlibs and iolibs layout.
- udev rules for the Robolobster's CDC port and the camera, and a note on desktop volume monitors
  (gvfs) that claim cameras the way `ptpcamerad` does on macOS.
- The portability CI job already imports every module and runs the simulators on Linux; the package
  adds a built-app check like `packaging/check_bundle.py`.

**Depends on.** A stable macOS release.

**Test plan (simulation first).** CI builds the package and runs it with `--simulate` and the
simulator over TCP, offscreen; then a real Linux machine with the Robolobster and a camera.

## 13. Upstreaming an "extra tab" hook

Issue: [#13](https://github.com/michaelruml/lobster-roll/issues/13).

**Goal.** Fewer Lobster Roll hooks in DumbConvert's `app.py`, so merges from upstream stay cheap.

**Scope.**
- Offer DumbConvert a small, generic "extra tab" hook (a tab, its page, its toolbar visibility,
  maybe a Settings section) that any add-on could use, as a pull request to jiijii0/dumbconvert.
- If accepted, replace the `capture-tab`, `capture-tab-switch` and `capture-tab-toolbars` hooks (and
  possibly `frame-advance` and `manual-folder`) with one registration call, and shrink
  `tools/check_hooks.py`'s list.
- If declined, nothing changes.

**Depends on.** Upstream's interest; nothing in Lobster Roll.

**Test plan (simulation first).** `test_check_hooks.py` with the shorter list, `test_capture_tab.py`
and the e2e tests in both modes unchanged and green after the switch.
