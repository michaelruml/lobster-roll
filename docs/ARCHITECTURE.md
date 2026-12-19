# Lobster Roll architecture

How the repository is laid out, which part owns what, and how the parts talk to each other.
For installing and running the app, see the [README](../README.md). For DumbConvert's own
behaviour, see [details.md](details.md).

Lobster Roll is DumbConvert with a capture side added. It drives **Robolobster**, the film
transport (an ESP32-S3-Zero and two 28BYJ-48 steppers on ULN2003 boards, at two nips 203 mm
apart, over USB-C), takes each frame with a tethered camera, and hands the finished roll to
DumbConvert's converter. DumbConvert itself stays as close to upstream as possible, so its
releases can be merged often.

## Repository layout

| Path | What it is | Who changes it |
|---|---|---|
| `dumbconvert/` | The upstream app (jiijii0/dumbconvert). Its own files change only through a few small hooks, each marked `# LOBSTER-ROLL HOOK: <name>` and checked by `tools/check_hooks.py`. | Upstream, through merges. Lobster Roll only at the marked hooks. |
| `lobster_roll/` | The Lobster Roll package. Everything new goes here. | Lobster Roll. |
| `lobster_roll/__main__.py` | The launcher, `python -m lobster_roll` and the packaged app's entry point. Gives the app its own name (so its data, session, recovery file and log live in a `Lobster Roll` folder), installs the hooks, then starts DumbConvert's `main()`. Its options: `--device`, `--check-connection`, `--simulate` (as `LOBSTER_ROLL_SIMULATE=1`, for the app started from Finder), `--robolobster-sim [--tcp PORT]` (the Simulator window, as `python -m lobster_roll.sim --gui`), and the packaged app's two checks, `LOBSTER_ROLL_CHECK_BUNDLE=1` and `LOBSTER_ROLL_CHECK_SIMULATOR=1`. | Lobster Roll. |
| `lobster_roll/prefs.py` | `settings()`: the only way `lobster_roll` code reads or writes preferences. Tests swap it for an isolated store. | Lobster Roll. |
| `lobster_roll/logging_setup.py` | The log, installed by the launcher before the window: `lobster-roll.log` beside the recovery file (5 MB × 5), the Robolobster traffic switch (device and camera at DEBUG), and the hooks that log an error nobody caught and show the "Something went wrong" notice ([DEVELOPMENT.md](DEVELOPMENT.md#logs-and-copy-diagnostics)). | Lobster Roll. |
| `lobster_roll/diagnostics.py` | Copy Diagnostics… (Settings › About and the Capture page's Robolobster panel): one zip with the logs, the versions, the firmware, the camera model and the last `.roll.json`, never an image. | Lobster Roll. |
| `lobster_roll/messages.py` | Every error message the user sees: one per Robolobster error code and one next step per camera error class, each saying what to do next (`refusal_text`, `fault_text`, `device_error_text`, `camera_error_text`). | Lobster Roll. |
| `lobster_roll/device/` | The link to Robolobster: the transport (pyserial), `RobolobsterClient` (the only code that knows the protocol) and the `Clock` it waits on (`RealClock`, or `VirtualClock` in tests). `open_device()` is how the app gets its client: the address in `--device` / `LOBSTER_ROLL_DEVICE` (a port or `socket://host:port`, through the same `SerialTransport`), else the in-process simulator with `LOBSTER_ROLL_SIMULATE=1`, else the first Robolobster on USB ([DEVELOPMENT.md](DEVELOPMENT.md)). `client.simulated` says whether `hello` came from a simulator. | Lobster Roll. |
| `lobster_roll/camera/` | The camera interface and its backends: libgphoto2 (through `vendor/negpy-capture`) and a simulated camera. macOS-only code goes in `lobster_roll/camera/macos*`. | Lobster Roll. |
| `lobster_roll/capture/` | The Capture tab, Manual mode, the Roll scan job, and `handoff.hand_over()`, which gives a finished roll to DumbConvert. | Lobster Roll. |
| `lobster_roll/advance/` | Frame-advance strategies: how far to move the film to the next frame (fixed pitch, corrected from the camera image, and so on), the per-format presets, the strip and leader rules, the "image did not move" check (`motion_check`), and Settings › Frame advance (`settings_panel`), which saves the chosen strategy, format and leader. Manual mode's Advance One Frame moves by the chosen format's distance. | Lobster Roll. |
| `lobster_roll/calibration/` | Film mm per step for each nip, the trim between them, backlash, and the wizards that measure them. `calib_block.py` encodes and decodes the `calib` block (`protocol/CALIB.md`); `wizard.py` is the calibration wizard's logic, a state machine without Qt that measures each section on its own and solves the block; `page.py` holds the dialogs: Set Up Robolobster… on the Capture page (the automatic set-up, `auto.py`, run on the Robolobster and live view) and, only through its Advanced… link, the wizard's dialog, which runs the wizard's moves on the Robolobster and saves the block. `check.py` is Check Calibration…'s logic: five frame advances from frame 1, the frame's position read in live view after each (a simple finder for the simulated camera, until frame detection), the drift reported in mm and a jump at the hand-over between the rollers named (the same finder's scale, `frame_px_per_mm`, sizes the Capture page's live-view overlay until the set-up has measured it); `check_page.py` is its dialog. `shift.py` reads how far the picture moved between two live-view frames (phase correlation, to a fraction of a pixel), whether the gate has enough detail to measure, and the 35 mm perforation spacing in pixels. `auto.py` is the automatic set-up (Set Up Robolobster), a state machine without Qt like the wizard: it moves the film, reads each move in live view with `shift.py`, and from that alone finds each roller's backlash, the trim between them (on a cut strip, once its tail has left the first roller) and, on 35 mm, the scale from the perforations; it writes the same block. | Lobster Roll. |
| `lobster_roll/sim/` | `SimRobolobster`: a simulated Robolobster that speaks the same protocol as the firmware, with a hidden film truth and scriptable faults (`inject`). Runs in-process for tests and with `LOBSTER_ROLL_SIMULATE=1` (`SimTransport`, which can be closed and opened again like a cable), or as a TCP server with `python -m lobster_roll.sim --tcp 5555 [--fault …]` (`SimServer`), reached as `socket://localhost:5555`, with a control port on 5556 (`sim/control.py`: the film truth, load film, faults, restart; [SIMULATOR.md](SIMULATOR.md)). The Simulator window (`sim/window.py`, `--gui`, or Simulator › Show Simulator… in the app) drives either one. | Lobster Roll. |
| `protocol/` | The versioned Robolobster protocol: the spec, JSON Schemas and golden message examples. Firmware, client and simulator are all tested against it. | Lobster Roll. |
| `firmware/` | The ESP-IDF project for the ESP32-S3-Zero. | Lobster Roll. |
| `vendor/negpy/` | DumbConvert's own fork of NegPy (the conversion engine). Never edited here; updated only by merging DumbConvert. | Upstream (DumbConvert). |
| `vendor/negpy-capture/` | NegPy 0.71.1's Qt-free capture layer (libgphoto2 camera and the simulated camera), pinned, as the package `negpy_capture`. `VENDORED.md` lists the source, the files and every local change. | Lobster Roll, from a single NegPy tag. |
| `tests/` | DumbConvert's tests, unchanged. | Upstream. |
| `tests/lr_tests/`, `tests/conformance/` | Lobster Roll's tests, and the protocol conformance tests. Never named after an app package: `unittest discover -s tests` puts `tests/` first on `sys.path`, so a `tests/lobster_roll/` folder would hide the real package. | Lobster Roll. |
| `docs/` | `ARCHITECTURE.md` (this file), `DEVELOPMENT.md` (working without hardware: `LOBSTER_ROLL_SIMULATE=1`, `open_device()`), `UPSTREAM.md` (the merge procedure), `CI-LOCAL.md` (CI runs made on this Mac), `RELEASING.md` (the release checklist and signing), `USER_GUIDE.md` (for users: install, the simulator, film formats, calibration, Roll scan, the leader, troubleshooting), `SIMULATOR.md`, `CAMERAS.md` and `ROADMAP.md` (the later increments, in priority order), and DumbConvert's own docs. | Both. |
| `packaging/build_lobster_roll.sh` and the other `packaging/*lobster_roll*` files | Builds `Lobster Roll.app` (PyInstaller, then `slim_lobster_roll.py`, `fix_dylibs_lobster_roll.py`, the licences in `Contents/Resources/licenses/`, an ad-hoc signature). `sign_and_notarize.sh` (with `entitlements.plist`) then signs it with a Developer ID under the hardened runtime and notarises it when that is set up, else keeps the ad-hoc signature ([RELEASING.md](RELEASING.md)). `check_bundle.py` and `check_simulator.py` check the built app. Upstream's `build.sh`, `slim.py` and `launch.py` stay DumbConvert's ([UPSTREAM.md](UPSTREAM.md#re-diff-the-copied-files)). | Lobster Roll. |
| `.github/workflows/lobster-roll.yml` | Lobster Roll's CI. Upstream's workflow files are left untouched and disabled on the fork. | Lobster Roll. |

All of it is GPLv3. `LICENSE`, `vendor/negpy/LICENSE` and `vendor/negpy/NOTICE.md` are kept as they are.

## How the parts talk

```mermaid
flowchart LR
  UI["UI: Capture tab,<br/>Manual mode, Roll scan<br/>(lobster_roll.capture)"]

  subgraph device["lobster_roll.device"]
    CL["RobolobsterClient<br/>(protocol, ids, timeouts, events)"]
    T{{"Transport<br/>pyserial serial_for_url"}}
  end
  UI --> CL --> T
  T -- "/dev/cu.usbmodem…" --> HW["Robolobster<br/>(firmware/)"]
  T -- "socket://" --> NET["SimRobolobster server<br/>(python -m lobster_roll.sim)<br/>or QEMU"]
  T -- "rfc2217://" --> WOK["Wokwi"]
  T -- "loop://" --> SIM["SimRobolobster<br/>in-process (tests)"]

  subgraph camera["lobster_roll.camera"]
    CI{{"Camera interface"}}
    GP["gphoto backend<br/>(negpy_capture.gphoto)"]
    SC["Simulated camera<br/>(film at SimRobolobster's offset)"]
  end
  UI --> CI
  CI --> GP --> CAM["Camera over USB<br/>(libgphoto2)"]
  CI --> SC

  UI -- "finished roll folder" --> HO["lobster_roll.capture.handoff<br/>hand_over()"]
  HO --> AR["dumbconvert MainWindow.add_rolls(list[Path])"]
```

- **Robolobster.** `RobolobsterClient` is the only code that knows the protocol; the UI sees
  film-level calls (move, stop, status) and events. The transport is pyserial's
  `serial_for_url`, so one class reaches the real device (`/dev/cu.usbmodem…`), QEMU or the
  simulator server (`socket://`), Wokwi (`rfc2217://`) and the in-process simulator used by tests
  (`loop://`). Only the URL differs. The protocol is defined in `protocol/`; the firmware, the
  client and the simulator are each tested against its golden messages.
- **Camera.** The UI talks to one camera interface, `Camera` in `lobster_roll/camera/base.py`
  (live view as JPEG bytes through a callback, the five controls, blocking RAW capture, typed
  errors), and finds cameras through its backend registry. The gphoto backend
  (`lobster_roll/camera/gphoto_backend.py`) wraps `negpy_capture.gphoto` (libgphoto2: live view,
  exposure and white-balance settings, RAW stills), with live view taken in memory through a small
  patch to the vendored driver (`vendor/negpy-capture/VENDORED.md`). White balance only tints live
  view and is never changed on open; the "Neutral live view" setting (`camera/neutral_live_view`,
  off by default) sets it to daylight while the app holds the camera. When macOS holds the camera
  (libgphoto2 -53), `lobster_roll/camera/macos_claim.py` names the running app that holds or wakes
  it ("Photos is holding the camera. Quit Photos, then click Reconnect."), and `retry_open()`
  opens with backoff. It never kills `ptpcamerad` on its own: `take_from_macos()` kills it and opens
  in the same call, only with the experimental "Take the camera from macOS" setting
  (`camera/take_from_macos`, off by default). On Linux the module imports and does nothing. The simulated
  camera (`lobster_roll/camera/simulated.py`, selected by `LOBSTER_ROLL_SIMULATE=1` or a `socket://` device address) stands in for it
  in tests and on a Mac with no camera attached. It renders a synthetic strip (35 mm with
  perforations, or 120 at the film truth's pitch) at `SimRobolobster.film_offset_mm()`, so frames
  move in live view when the simulated Robolobster moves the film, a jam leaves the picture still and
  an empty gate is blank and bright. Its stills are DNGs the DumbConvert engine opens. The app points
  it at the simulator with `simulated.BACKEND.attach(client.transport.sim)`, or at a simulator over TCP
  through its control port (`sim.control.attach_camera`); with no control port (the firmware in QEMU)
  it shows a labelled test pattern.
- **Hand-off to Convert.** A Roll scan writes its frames into one roll folder, named so that
  file-name order is frame order. When the roll is finished, `lobster_roll.capture.handoff.hand_over()`
  passes that folder to `MainWindow.add_rolls([folder])`, the same entry point as dropping a
  folder on the window. DumbConvert analyses a roll's colour from all its frames at once, so the
  roll is handed over whole, not frame by frame. Anything in the folder that is not a frame (the
  flat field, retakes, live-view images) goes into a subfolder, because every image directly in
  the folder becomes a frame.
- **Threads.** Camera and serial work run on their own threads and never call the NegPy engine;
  rendering stays on DumbConvert's existing pools. The camera runs in
  `lobster_roll/capture/camera_worker.py`: a `CameraWorker` (`QObject`) on its own `QThread` owns
  the one open `Camera`. The GUI calls its methods (`open`, `start_live_view`, `set_control`,
  `capture`, ...), which only queue work, and gets the results back as signals (`live_frame(QImage)`,
  `controls_changed(dict)`, `captured(Path)`, `error(str)`, `claimed(str)`). Live view is
  latest-frame-only: one frame at a time is on its way to the screen, newer ones replace the one
  waiting, so a fast body never builds a queue behind a slow paint. Manual mode
  (`lobster_roll/capture/manual.py`, `ManualMode`) runs the Robolobster client's blocking calls on
  one command thread of its own (connect, a move and the wait for its end, reset); Stop and
  Emergency Stop each run at once on a short thread of their own, never behind that queue. Results
  and the client's events come back to the GUI as queued signals. Nothing starts until Connect.

## Film path

The film travels left to right through two transport sections (nips), each a driven roller with
O-rings on the film edges and a sprung pinch roller. The two sections sit **203.0 mm apart**
(measured from the model). Neither has a film sensor, so the device only knows the steps it has
commanded.

A 6-frame strip of 35 mm film is 228 mm long (6 × 38 mm). Moving through the holder:

- **frames 1–3:** the strip is held and moved by the first section alone;
- **between frames 3 and 4:** both sections hold it, for about 25 mm of travel (228 − 203,
  calculated);
- **frames 4–6:** the second section alone moves it.

This hand-over from one section to the other is the normal case for cut film, not an edge case,
so the frame-advance strategies and calibration must handle it on every strip. A strip shorter
than 203 mm cannot cross from one section to the other.

`lobster_roll/advance/strip.py` turns this into rules: each section needs about 6 mm of film to
grip (estimated), so a strip plus its leader must be at least **215 mm** (calculated) or it is
refused; 215–228 mm crosses with little margin and gets a warning; **228 mm** and more is fine.
Every default 120 strip (2–4 frames) is shorter, so it needs clear leader spliced to its front:
215 mm minus the strip, rounded up to 10 mm. The first frame then sits the leader plus half a
frame from the leading edge.

## Roll scan

`lobster_roll/capture/roll_job.py` holds `RollJob`, a `QObject` state machine that moves only when a
signal arrives: a result from its device thread, the camera worker's `captured`, `error` or
`controls_changed`, the user's answer to a `Prompt`, or a button (Pause, Resume, Stop, Retake).

```mermaid
stateDiagram-v2
  [*] --> ARM
  ARM --> LOAD: checks passed, test still is RAW, exposure locked, zeroed
  ARM --> [*]: refused (no device, unverified, strip too short, not RAW)
  LOAD --> SETTLE: strip fed in, first frame brought to the gate
  LOAD --> TEACH: the first frames teach the spacing
  ADVANCE --> TEACH: a frame still to teach
  TEACH --> SETTLE: centred, Return, position read
  ADVANCE --> RECENTRE: Re-centre asked, or the hand-over question
  RECENTRE --> SETTLE: centred again, Return, position read
  SETTLE --> CAPTURE: 0.5-1 s, exposure read back
  CAPTURE --> SAVED: the RAW is on disk
  SAVED --> ADVANCE
  ADVANCE --> SETTLE: next frame on the strip
  ADVANCE --> LOAD: strip moved out, next strip
  ADVANCE --> DONE: frame count reached
  SETTLE --> PAUSE
  SAVED --> PAUSE
  PAUSE --> SETTLE: Resume
  CAPTURE --> FAULT: camera error
  ADVANCE --> FAULT: lost link, stopped move
  SETTLE --> FAULT: image did not move, jam, no film, exposure changed
  FAULT --> SETTLE: Resume, hello, frame confirmed
  PAUSE --> STOPPED: Stop
  FAULT --> STOPPED: Stop
  SAVED --> STOPPED: Stop
  DONE --> [*]
  STOPPED --> [*]
```

- **ARM** checks the Robolobster, the camera and every strip with `check_strip()` before asking
  anything, then asks for the O-ring, Insert and adapter check and, for strips under 228 mm, the
  leader used. It takes a test still into `liveview/` and refuses with the `NotRaw` text if that
  still is not a camera RAW. Then it locks the exposure: shutter, aperture and ISO are written once
  and read back before every shot. Last, it zeroes the device. Nothing moves before this.
- **Loading.** The user feeds a strip into the first section, leader first, until it grips (about
  5 mm past the rollers, estimated). The first move is `load_move_mm()`: 96.5 mm to the gate centre,
  plus the leader, plus half a frame. A roll is one long strip, or cut strips of the frames per
  strip set in Settings. After a strip's last frame `eject_move_mm()` moves it out past the second
  section and the job asks for the next one.
- **Teaching the frame spacing.** The first frames of the roll (`teach_frames`, 3 by default, 2-5 in
  Settings › Frame advance, no more than the first strip holds) stop in TEACH: "Centre frame 1 on the
  lines with ← →, then press Return." The user centres the frame with Manual mode's jogs; on Return
  the job reads the device's position (`status`) and scans the frame as any other. The spacing is
  the travel commanded between consecutive centred frames, averaged (frame 1 to N ÷ (N − 1)), with
  each advance's step rounding (`moved_mm` against what was asked) added back. It is in the device's
  own mm, so an error in its steps per mm cancels out. Each frame to teach stops `TEACH_SHORT` (5 % of
  its move, est.) short, so it is always centred coming forward: a reverse move ends up to a gear play
  off, because the forward finish takes up the play only on the downstream roller, and that would
  go into the spacing. A frame confirmed untouched is taken to stand where it was expected. The
  result is `pitch_override_mm` in `.roll.json` (resume keeps it) and moves every later frame
  ("Frame spacing learned: 77.3 mm."); one further than `TEACH_MAX_CHANGE` (a fifth, est.) from the
  distance set is not used. "Remember for this camera and format" keeps it under
  `advance/presets/<format>/taught/<camera model>` (`strategy.taught_pitch_mm`); the next roll's frame 1
  offers it (Use Saved Spacing, or Teach Again). A fault drops the position the next spacing is measured
  from; the frame confirmed after it starts afresh.
- **Re-centre.** Re-centre (the Roll scan panel's button, or C) sets a request (`RollJob.recentre`): the
  next frame to arrive (the one settling, if not scanned yet) stops in RECENTRE ("Centre frame 7, then
  press Return."), short by `TEACH_SHORT` when its move had not started. On Return the job reads the
  position; the travel asked since the last frame the user centred (taught or re-centred), jogs
  included, per frame, goes into `travels_mm`, and the spacing moved by is the median of the last
  `RUNNING_TRAVELS` (5, est.) without those more than `OUTLIER_MM` (3 mm, est.) from their median. A
  re-centre more than `OUTLIER_MM` off the spacing so far is not used, and the next one is measured from
  the frame before it.
- **The second roller.** The spacing is in the first roller's mm. `RollJob` follows the strip's leading
  edge from the frame positions and asks the part of an advance after the tail has left the first roller
  (`NIP_SPACING_MM` / 2 behind the gate) divided by `second_scale`, the film the second roller alone
  moves per mm asked over the first's. ARM reads the device's `calib`, `lead_pct` and `pretension_mm`:
  a trim other than 1.0 was measured by a set-up, the device turns the second roller by it, and the scale
  left is `1 + lead_pct/100 + pretension_mm/spacing`. With no measured trim, a roll of several strips asks
  once (`HANDOVER_TEXT`) at the first frame the second roller alone carried `HANDOVER_LEVER_MM` (30 mm,
  est.) towards; the scale is the film it should have carried over the mm asked of it, kept in
  `.roll.json` (`second_scale`). While both rollers hold the film it is taken to follow the first, as the
  simulator's default does. This is the app's side only: the device's moves and `calib` are unchanged.
- **Order.** The film moves only after `captured` reports the RAW on disk. Each move is split into
  pieces the device accepts (`max_move_mm`). The device rounds each move to whole steps and reports
  the move it made (`moved_mm`); the job adds what a move fell short by to the next one, so frames do
  not drift along a 36-frame strip.
- **"Image did not move."** With no film sensors, the device reports `done` even when the film jammed.
  `lobster_roll/advance/motion_check.py` compares the live view from before a frame-to-frame move with
  the live view after it. Both are made grey and shrunk to 64 px across. If their mean difference is
  under 1 % (estimated), the job goes to FAULT with "The image did not move…". It is `RollJob`'s
  default `frame_check`. With live view on, SETTLE also waits for four live frames taken after the film
  stopped, at most 2 s; up to three earlier ones can still be in the pipeline. Without live view
  there is nothing to compare, and no verdict.
- **Folder.** `<Output>/<YYYY-MM-DD>_<RollName>/` holds `<RollName>_F01.<raw>` … and nothing else
  at the top level, apart from `superseded/` (earlier takes of retaken frames), `liveview/` (the test
  still) and `.roll.json`. The Output folder is `capture/roll_dir` (default
  `~/Pictures/Lobster Roll`).
- **State.** `.roll.json` (the spec, the files saved, the frame in the gate, the locked exposure, the
  spacing taught and how far teaching got) is
  written atomically, as a temp file renamed over the old one, at every step. During a move the
  frame in the gate is saved as 0 (unknown). `capture/roll_active` names the roll not finished yet.
- **Faults and resume.** A lost link, a move that ended early, a camera error, a changed exposure,
  an image that did not move or a strategy verdict (`jam`, `no film`) puts the job in FAULT with one sentence. Resume runs
  `hello` again and asks the user to confirm which frame is centred in the gate, or to load the
  strip again if the fault came while one was being loaded. After an app restart, `ResumeOffer`
  waits until DumbConvert's `offer_restore()` dialog has closed, then shows "Roll_012 can be resumed
  at frame 14." (the next frame to scan) in the status bar and a Resume Roll button on the Capture page. No second dialog
  follows.
- **Tests.** `tests/lr_tests/test_roll_scan.py` runs whole rolls on `SimRobolobster` and
  `SimulatedCamera`, which share one `FilmTruth`, on a `VirtualClock`. It covers one strip across the
  hand-over, six cut strips and one 36-frame strip, a 6×7 strip with a leader, the strip-length rules,
  a jam, a disconnect, an app restart, a retake, a non-RAW test still, and the hand-off to the real
  window. Each frame's position comes from the film truth, not from the job. Those scan at the
  distance set (on a device set up with its rollers agreeing, so not asked at the hand-over);
  `tests/lr_tests/test_teach.py` teaches it, and `tests/lr_tests/test_recentre.py` re-centres a drifting
  roll and answers the hand-over question, with `SimulatedPerson` (`centring.py`) centring each frame on
  the film truth with the jog moves.
- **End.** The job stops at the frame count the user set (default 36), or on Stop. With no film
  sensor it cannot find the end of the film; the frame-detection stub says so when it is chosen.
- **The panel.** `lobster_roll/capture/roll_scan.py` (`RollScan`) runs the Capture page's Roll scan
  panel: roll name (suggested as the next `Roll_NNN` in the Output folder), frame count
  (`capture/roll_frames`, default 36), frames per strip (the selected format's, shared with
  Settings › Frame advance) and a one-line frame-advance summary; Start Roll Scan, Pause/Resume, Stop
  and Retake Frame; the job's questions with Continue (and Cancel before the film moves). One job at a
  time. While a job moves the film or takes a picture and is not waiting for the user, the Manual
  panel's moves and Capture Frame are off. Status messages go to the status bar; progress goes to the
  page's own `RollProgress`, under the panel. The window's `roll_progress` belongs to DumbConvert.
- **Hand-off.** At DONE, `handoff.hand_over(main_window, folder, name)` calls `add_rolls([folder])`,
  then `rename_group(main_window.group, name)` (the roll's own name, not the dated folder's), then
  `set_tab(0)`. DumbConvert's analysis ("Analysing the roll…") follows by itself. After Stop the
  panel offers "Convert the 14 frames scanned", which calls the same function.

## Platform policy

- **macOS** is the platform for v0.
- **Linux** is kept portable: importing `lobster_roll` (any of its modules) never imports a macOS-only
  module, not even in `lobster_roll/camera/macos*`; macOS-only work runs inside functions that check
  the platform first (`camera/macos_claim.py` runs `/bin/ps` that way). `tools/check_portable_imports.py`
  checks it, and CI's *portability* job runs it on Linux with Lobster Roll's tests and the simulators.
- **Windows** is out of scope for now.
