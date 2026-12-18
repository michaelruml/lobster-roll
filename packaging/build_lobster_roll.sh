#!/bin/bash
# Build "Lobster Roll.app" (and a zip to send) with PyInstaller.   Run:  ./packaging/build_lobster_roll.sh
# Lobster Roll's own copy of upstream's packaging/build.sh, which stays DumbConvert's and is never edited
# here (docs/UPSTREAM.md). After an upstream merge, re-diff the two:  diff packaging/build.sh packaging/build_lobster_roll.sh
# On top of build.sh: Lobster Roll's name, bundle ID and version; libgphoto2 and its camera and port
# drivers (python-gphoto2) with their folder layout; negpy_capture; pyserial; the Robolobster simulator
# (lobster_roll.sim, with its window); NegPy's liblcms2 fix; the licences in Contents/Resources/licenses.
# The app is for the Mac it is built on: Apple Silicon (arm64) here. Signed ad hoc, as build.sh does;
# packaging/sign_and_notarize.sh then signs it with a Developer ID when one is set up.
# Needs, on top of the README setup: vendor/negpy-capture[camera] (python-gphoto2) and PyInstaller
# (uv pip install pyinstaller). Then check the result:  .venv/bin/python packaging/check_bundle.py
# and  .venv/bin/python packaging/check_simulator.py
set -e
cd "$(dirname "$0")/.."
N=vendor/negpy
APP="dist/Lobster Roll.app"
# The bundle ID is a placeholder: which ID Lobster Roll ships under is an open decision (the domain,
# and whether it must differ per release channel). It changes where macOS keeps the app's permissions.
BUNDLE_ID=cz.lobsterholder.lobsterroll
VERSION=$(.venv/bin/python -c "import lobster_roll; print(lobster_roll.__version__)")
# libgphoto2 loads every camera and port driver from gphoto2/libgphoto2/{camlibs,iolibs} beside the
# package (python-gphoto2 sets CAMLIBS and IOLIBS to them when imported). --collect-all gphoto2 does
# not keep that tree, so it is added again as it is (NegPy's collect_gphoto2_plugins()).
GP=$(.venv/bin/python -c "import gphoto2, os; print(os.path.join(os.path.dirname(gphoto2.__file__), 'libgphoto2'))") || {
  echo "python-gphoto2 is missing: uv pip install -e './vendor/negpy-capture[camera]'" >&2; exit 1; }
[ -d "$GP/camlibs" ] && [ -d "$GP/iolibs" ] || { echo "libgphoto2 drivers not found in $GP" >&2; exit 1; }
rm -rf build dist
# The icon is DumbConvert's until Lobster Roll has its own.
.venv/bin/pyinstaller --noconfirm --windowed --name "Lobster Roll" \
  --icon packaging/DumbConvert.icns \
  --osx-bundle-identifier "$BUNDLE_ID" \
  --paths . --paths "$N" --paths vendor/negpy-capture \
  --collect-submodules negpy.features --collect-submodules negpy.services \
  --collect-submodules negpy.kernel --collect-submodules negpy.domain --collect-submodules negpy.infrastructure \
  --collect-all negpy_core --collect-all rawpy --collect-all imagecodecs --collect-all pillow_heif \
  --collect-all tifffile --collect-all wgpu \
  --collect-submodules lobster_roll --hidden-import lobster_roll.sim.__main__ --hidden-import lobster_roll.sim.window \
  --collect-all gphoto2 --add-data "$GP:gphoto2/libgphoto2" \
  --collect-all negpy_capture --copy-metadata negpy-capture \
  --collect-submodules serial --copy-metadata pyserial \
  --exclude-module PyQt6 --exclude-module pypdf --exclude-module pdfminer \
  --exclude-module matplotlib --exclude-module tkinter --exclude-module cryptography \
  --add-data "$N/negpy/features/exposure/shaders:negpy/features/exposure/shaders" \
  --add-data "$N/negpy/features/exposure/print_luts:negpy/features/exposure/print_luts" \
  --add-data "$N/negpy/features/geometry/shaders:negpy/features/geometry/shaders" \
  --add-data "$N/negpy/features/toning/shaders:negpy/features/toning/shaders" \
  --add-data "$N/negpy/features/lab/shaders:negpy/features/lab/shaders" \
  --add-data "$N/negpy/features/lith/shaders:negpy/features/lith/shaders" \
  --add-data "$N/negpy/features/cyanotype/shaders:negpy/features/cyanotype/shaders" \
  --add-data "$N/negpy/features/sabattier/shaders:negpy/features/sabattier/shaders" \
  --add-data "$N/negpy/features/finish/shaders:negpy/features/finish/shaders" \
  --add-data "$N/negpy/features/transparency/shaders:negpy/features/transparency/shaders" \
  --add-data "$N/icc:icc" --add-data "$N/crosstalk:crosstalk" --add-data "$N/gear:gear" \
  --add-data "$N/VERSION:." \
  --add-data "LICENSE:." \
  --add-data "dumbconvert/icons:dumbconvert/icons" \
  packaging/launch_lobster_roll.py
# What the app never uses (unused image codecs, Qt's PDF/QML/virtual keyboard); stops if anything still
# needs it. Upstream's slim.py as it is (it never touches libgphoto2, libusb or libltdl), then the links
# it leaves pointing at nothing, which codesign --verify --strict refuses (packaging/slim_lobster_roll.py)
.venv/bin/python packaging/slim_lobster_roll.py "$APP"
# Pillow, rawpy and imagecodecs each bring a liblcms2: the one all of them load must have every symbol
.venv/bin/python packaging/fix_dylibs_lobster_roll.py "$APP"
# Licences: Lobster Roll's (GPLv3), NegPy's notices, and the LGPL texts of libgphoto2 and python-gphoto2
# (packaging/licenses/README.md says which covers what)
L="$APP/Contents/Resources/licenses"
mkdir -p "$L"
cp LICENSE "$N/NOTICE.md" packaging/licenses/LGPL-2.1.txt packaging/licenses/LGPL-3.0.txt "$L/"
cp packaging/licenses/README.md "$L/README.md"
# Lobster Roll's version; memory: macOS gives freed picture memory back at once instead of caching
# gigabytes of it (see main() in dumbconvert/app.py). Must be in the Info.plist: it is read when the app starts.
/usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString $VERSION" "$APP/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Add :LSEnvironment dict" "$APP/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Add :LSEnvironment:MallocSpaceEfficient string 1" "$APP/Contents/Info.plist"
# ad-hoc signature: an unsigned Apple Silicon app is refused outright as "damaged"
codesign --force --deep --sign - "$APP"
# zip with ditto, which keeps the app's symlinks and signature intact
ZIP="dist/Lobster-Roll-$VERSION-macos-arm64.zip"
ditto -c -k --keepParent "$APP" "$ZIP"
echo "Built: $APP  ($(du -sh "$APP" | cut -f1))   zip: $ZIP"
