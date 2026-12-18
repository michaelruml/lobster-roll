<h1 align="center">Lobster Roll</h1>

<p align="center">
  Scan a whole roll of film with your camera, then convert it.<br>
  Lobster Roll controls the <b>Robolobster</b> film transport, a motorised film advance for the
  Lobster Holder AIO, and hands every finished roll to the DumbConvert negative converter.
</p>

> **Status: work in progress.** Nothing here is released yet. Until the first Lobster Roll release,
> everything below this section is DumbConvert's own README, kept unchanged.

- **Licence:** GPLv3, the same as DumbConvert and NegPy. See [LICENSE](LICENSE).
- **Based on:** [DumbConvert](https://github.com/jiijii0/dumbconvert) by jiijii0, which uses the
  [NegPy](https://github.com/marcinz606/NegPy) engine by marcinz606. All their copyright notices and
  the third-party notices in `vendor/negpy/NOTICE.md` are kept.
- **Platforms:** macOS first. Linux is kept portable. Windows is out of scope for now.
- **Run:** set up the venv as in DumbConvert's *Run from source* steps below, then add the vendored
  NegPy camera layer with `uv pip install -e './vendor/negpy-capture[camera]'` (see
  `vendor/negpy-capture/VENDORED.md`), then double-click
  `run-lobster-roll.command` (or `.venv/bin/python -m lobster_roll`). Lobster Roll keeps its settings,
  session, recovery file and log in its own `Lobster Roll` folder, apart from an installed DumbConvert.
- **Cameras:** which bodies work, the USB mode each brand needs, and what to do when macOS holds the
  camera: [docs/CAMERAS.md](docs/CAMERAS.md).
- **Try it without hardware:** double-click `run-lobster-roll-sim.command` (or
  `LOBSTER_ROLL_SIMULATE=1 .venv/bin/python -m lobster_roll`), or start the built app with
  `open -a "Lobster Roll" --args --simulate`. The app then runs on a simulated Robolobster and a
  simulated camera, and a **Simulated Robolobster** badge on the Capture page and in the window title
  says so. `run-robolobster-sim.command` (or `open -n -a "Lobster Roll" --args --robolobster-sim`)
  serves a simulator with its Simulator window on port 5555, and `--device socket://localhost:5555`
  connects the app to it, or to the firmware in QEMU served on that port. See
  [docs/SIMULATOR.md](docs/SIMULATOR.md) and [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md).
- **User guide:** installing, the simulator, connecting the Robolobster and the camera, film formats,
  calibration, Roll scan, short strips and the leader, troubleshooting:
  [docs/USER_GUIDE.md](docs/USER_GUIDE.md). A Developer-ID-signed, notarised build opens normally; an
  ad-hoc signed test build is blocked by Gatekeeper once per copy (the guide's *Install* says how to
  open it).
- **Build the app:** `./packaging/build_lobster_roll.sh` builds `dist/Lobster Roll.app` and its zip
  (Apple Silicon, signed ad hoc; needs PyInstaller in the venv, `uv pip install pyinstaller`, built
  with 6.22.3). `.venv/bin/python packaging/check_bundle.py` checks that it finds its camera drivers,
  and `.venv/bin/python packaging/check_simulator.py` that it runs on the simulated Robolobster. The
  built app takes the same options as `python -m lobster_roll`: `open -a "Lobster Roll" --args --simulate`,
  `--device socket://localhost:5555`, and `--robolobster-sim [--tcp PORT]` for the Simulator window
  (`open -n -a "Lobster Roll" --args --robolobster-sim`). Then `./packaging/sign_and_notarize.sh` signs
  it with a Developer ID and notarises it when that is set up, else keeps it ad hoc; its last line says
  which. The release checklist is [docs/RELEASING.md](docs/RELEASING.md). `packaging/build.sh` stays
  DumbConvert's.
- **Checks:** with `requirements-dev.txt` installed, `.venv/bin/ruff check .` lints everything outside
  `vendor/`, and `.venv/bin/pyright` type-checks Lobster Roll's own code (`lobster_roll/` and
  `tests/lr_tests/`, see `pyrightconfig.json`).

---

<h1 align="center">DumbConvert</h1>

<p align="center">
  Film negatives in, pictures out.<br>
  A quick converter for camera scans, before you catalogue them in your favourite program.
</p>

<p align="center">
  <a href="https://github.com/jiijii0/dumbconvert/releases/latest"><img alt="Release" src="https://img.shields.io/github/v/release/jiijii0/dumbconvert?label=release&color=2ee6ff"></a>
  <img alt="Status: beta" src="https://img.shields.io/badge/status-beta-orange">
  <img alt="macOS, Apple Silicon" src="https://img.shields.io/badge/macOS-Apple%20Silicon-000000?logo=apple&logoColor=white">
  <img alt="Python 3.13+" src="https://img.shields.io/badge/python-3.13%2B-3776AB?logo=python&logoColor=white">
  <a href="https://github.com/marcinz606/NegPy"><img alt="Engine: NegPy" src="https://img.shields.io/badge/engine-NegPy-8a2be2"></a>
  <a href="LICENSE"><img alt="Licence: GPLv3" src="https://img.shields.io/badge/licence-GPLv3-blue"></a>
</p>

<p align="center">
  <a href="https://github.com/jiijii0/dumbconvert/releases/tag/v0.2.1"><b>macOS</b></a>
  &nbsp;·&nbsp;
  <a href="https://github.com/jiijii0/dumbconvert/releases/tag/windows-0.2.1"><b>Windows</b></a>
  &nbsp;·&nbsp;
  <a href="https://github.com/jiijii0/dumbconvert/releases/tag/linux-0.2.1"><b>Linux</b></a>
  <br>
  <sub>The Windows and Linux builds have not been tested yet.</sub>
</p>

![DumbConvert](docs/screenshot.png)

## Why it's nice

- **Drop and go.** Drop a roll, pick its film, get good colour straight away.
- **Film-true colour.** Each stock gets the colours it takes on photo paper, worked out from its data sheet.
- **Decluttered.** Six faders, like a lab scanner. The rest stays folded away.
- **No library.** No projects, no catalogue, no sidecar files. Open, convert, close.
- **Rolls match.** A roll is measured as one, so its frames share the same colour.
- **Keyboard first.** Everything has a key, and every key can be changed.
- **Film data in the file.** Stock, camera, lens, date and place go into the EXIF.
- **Any format.** JPEG, HEIC, TIFF, PNG, AVIF, JPEG XL, WebP, or DNG for your raw editor.
- **Dust, your way.** Click a speck, or draw around an area and let it find the dust and scratches.
- **Contact sheets.** A whole roll on one sheet, film edges included.
- **Private.** Your scans are never changed and never uploaded.

Made for negatives scanned with a digital camera over a white light, colour or B&W.

## Install

1. Download the zip from the [macOS release](https://github.com/jiijii0/dumbconvert/releases/tag/v0.2.1) and unzip it.
2. Move **DumbConvert** to Applications.

Windows: unzip the [Windows release](https://github.com/jiijii0/dumbconvert/releases/tag/windows-0.2.1) and double-click
`DumbConvert.exe`. Linux: download the [Flatpak](https://github.com/jiijii0/dumbconvert/releases/tag/linux-0.2.1) for your
machine and run `flatpak install --user DumbConvert-x86_64.flatpak` (or `-aarch64` on ARM).
These builds have not been tested yet.

### First launch

The app is not signed by Apple, so macOS blocks it once.

1. Open DumbConvert. macOS says it cannot be opened. Click **Done**.
2. Go to **System Settings › Privacy & Security**, scroll down, click **Open Anyway**.
3. Click **Open Anyway** again and confirm.

On macOS 14 or older: right-click the app, choose **Open**, then **Open**.

Still blocked? Run this once in Terminal:

```sh
xattr -dr com.apple.quarantine /Applications/DumbConvert.app
```

## Run from source

Needs [uv](https://docs.astral.sh/uv/) and Rust (`brew install uv rust`). uv downloads
Python 3.13 itself, so the Python that ships with macOS (3.9, too old for this project) is
never involved.

```sh
git clone https://github.com/jiijii0/dumbconvert.git
cd dumbconvert
uv venv --python 3.13
uv pip install -r requirements.txt
uv pip install ./vendor/negpy/negpy_core
uv pip install --no-deps -e ./vendor/negpy
./run.command
```

`./packaging/build.sh` builds the app and its zip into `dist/`.

Want to help? See [CONTRIBUTING.md](CONTRIBUTING.md): how to run the tests, and what makes a pull
request easy to merge.

## More

Every key, how it works and why the defaults are what they are: [docs/details.md](docs/details.md).

The place search sends the text you type to [Photon](https://photon.komoot.io), a free
OpenStreetMap search. Nothing else leaves your computer.

## Thanks

To [NegPy](https://github.com/marcinz606/NegPy), by marcinz606 and its contributors. The conversion
engine is theirs; I built on it and tuned it for this app.

GPLv3, like NegPy. See [LICENSE](LICENSE).

## Support

If DumbConvert saves you some time, you can buy me a coffee.

[![Support me on Ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/jiijii0)
