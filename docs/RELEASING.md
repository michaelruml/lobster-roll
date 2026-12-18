# Releasing Lobster Roll

The release checklist first, then how a release build of `Lobster Roll.app` is made and signed. What
users see of a signed versus an ad-hoc build is in the [User Guide](USER_GUIDE.md#signed-or-ad-hoc).

## Release checklist

Work down the list in order; tick it in the release's pull request or issue.

1. **Merge upstream first.** Merge DumbConvert's latest `main` as [UPSTREAM.md](UPSTREAM.md) says, run
   `tools/check_hooks.py`, and **re-diff `packaging/build.sh` against `packaging/build_lobster_roll.sh`**
   (and check that upstream's `slim.py` still has the `main()`, `links()` and `is_macho()` that
   `slim_lobster_roll.py` calls): a flag upstream added or changed belongs in ours too ([UPSTREAM.md › Re-diff the copied files](UPSTREAM.md#re-diff-the-copied-files)).
2. **Bump the versions.**
   - The app: `__version__` in `lobster_roll/__init__.py` (the build reads it for the bundle and the
     zip's name).
   - The firmware: `PROJECT_VER` in `firmware/CMakeLists.txt` (`fw` in `hello`, SemVer, independent of
     the protocol).
3. **Check the protocol version.** The app's `PROTOCOL_VERSION` (`lobster_roll/device/protocol.py`), the
   firmware's `PROTO_VERSION` (`firmware/components/protocol/include/protocol.h`) and the version at the
   top of `protocol/SPEC.md` must agree. A change since the last release that removes a field or
   changes a meaning needs a new **major** version; an additive change a new minor
   ([SPEC §4](../protocol/SPEC.md#4-versioning)). Then `.venv/bin/python tools/check_protocol_film_level.py`.
4. **CI green** on the release commit: every job of `.github/workflows/lobster-roll.yml` (tests on
   macOS and Linux, e2e, negpy, firmware, firmware-qemu). While GitHub Actions are not enabled on the
   fork, run the steps locally and record them in [CI-LOCAL.md](CI-LOCAL.md).
5. **Build:** `./packaging/build_lobster_roll.sh`.
6. **Sign:** `./packaging/sign_and_notarize.sh`, then read its last line
   ([The RESULT line](#the-result-line)). **Only `RESULT: developer-id-signed, notarised` is released
   publicly.** An ad-hoc build, or one that is signed but not notarised, is for testing only: Gatekeeper
   blocks it on every other Mac.
7. **One-time Developer ID setup**, if step 6 took the ad-hoc path because something is missing: the
   Developer ID Application certificate and the `lobster-roll-notary` profile
   ([Developer ID setup](#developer-id-setup)). Then run step 6 again.
8. **Check the release build:** `.venv/bin/python packaging/check_bundle.py` (it finds its camera
   drivers) and `.venv/bin/python packaging/check_simulator.py` (it runs on the simulated Robolobster
   and shows the badge), both on the signed app.
9. **Attach to the release:**
   - `dist/Lobster-Roll-<version>-macos-arm64.zip` (made again from the stapled app by step 6);
   - the firmware: `build-product/robolobster.bin` from the `product` profile (the CI artefact
     `robolobster-firmware`);
   - checksums of both: `shasum -a 256 <files> > SHA256SUMS.txt`, attached too.

   Tag the release with a prefix that cannot collide with DumbConvert's tags (`v0.2.1`,
   `linux-0.2.1`, …), e.g. `lobster-roll-v<version>`.
10. **Release notes:** what changed for users, the firmware version it needs and the protocol version,
    known problems, and whether notarisation passed. Write them as `docs/release-<version>.md`, as
    DumbConvert does.
11. **Smoke test on a clean Mac (manual):** a Mac (or a new macOS user account) that has never run
    Lobster Roll. Download the zip from the release page, unzip, move to Applications, and open it with
    a double-click: it must open without any Gatekeeper warning. Then connect a Robolobster and a camera
    (or `open -a "Lobster Roll" --args --simulate`), scan a short roll and convert it.

## Build and sign

```bash
./packaging/build_lobster_roll.sh            # dist/Lobster Roll.app and its zip, signed ad hoc
./packaging/sign_and_notarize.sh             # Developer ID + notarisation when set up, else stays ad hoc
.venv/bin/python packaging/check_bundle.py   # finds its camera drivers
.venv/bin/python packaging/check_simulator.py  # runs on the simulated Robolobster, badge shown
```

`sign_and_notarize.sh` takes the app's path as an optional argument (default `dist/Lobster Roll.app`).
It picks its signing path itself and never fails because credentials are missing.

### What it looks for

| Variable | Meaning | Default |
|---|---|---|
| `LOBSTER_ROLL_SIGN_IDENTITY` | The identity to sign with, by name or SHA-1 as `security find-identity -v -p codesigning` lists it. `-` keeps the ad-hoc signature on purpose. | The first `Developer ID Application: …` identity in the keychain. An `Apple Development` identity does not count: it cannot sign an app for distribution outside the App Store. |
| `LOBSTER_ROLL_NOTARY_PROFILE` | The `notarytool` keychain profile. Checked read-only with `xcrun notarytool history --keychain-profile …`; an error counts as missing. | `lobster-roll-notary` |

The script never creates or stores credentials.

### The two paths

**Developer ID path** (an identity **and** the notary profile found):

1. Re-signs every Mach-O file in the bundle and every `.framework`, deepest first (dylibs, the `.so`
   camera and port drivers, the Python library, Qt's frameworks), then the app itself, with
   `codesign --force --options runtime --timestamp --entitlements packaging/entitlements.plist`.
   No `--deep`: the hardened runtime needs inside-out signing.
2. Runs the signed app's bundle check (`packaging/check_bundle.py`, `LOBSTER_ROLL_CHECK_BUNDLE=1`). If it
   fails, the app stays signed but is not sent for notarisation (see *Entitlements*).
3. Zips the app with `ditto` and sends it with `xcrun notarytool submit … --wait`.
4. On success: `xcrun stapler staple`, `xcrun stapler validate`, `spctl -a -vv -t exec`, and the release
   zip (`dist/Lobster-Roll-<version>-macos-arm64.zip`) is made again from the stapled app.
5. If notarisation is rejected or invalid, the script prints `xcrun notarytool log <id>` and leaves the
   app Developer-ID-signed but not notarised. **This does not fail the script**: the fix usually needs
   Michael (entitlements, an Apple agreement, the account). Say plainly in the release notes or the phase
   report that notarisation failed, and why.

**Ad-hoc path** (either missing): keeps the ad-hoc signature `build_lobster_roll.sh` applied
(`codesign --force --deep -s -`, as upstream's `build.sh`), names exactly what is missing and prints the
one-time setup below, then exits 0. An ad-hoc build is for testing only.

**Always last:** `codesign --verify --deep --strict --verbose=2`. The script exits non-zero only when
this fails (or when there is no app to sign).

### The RESULT line

The script's last line is always one of:

| Line | Meaning | Release it? |
|---|---|---|
| `RESULT: developer-id-signed, notarised` | Signed, notarised, ticket stapled. Opens normally on any Mac. | Yes |
| `RESULT: developer-id-signed, NOT notarised (<why>)` | Signed, but notarisation failed or was not attempted; the reason is in brackets and the log above it. Gatekeeper still blocks it on other Macs. | No |
| `RESULT: ad-hoc signed (not for distribution)` | No Developer ID set up (or `LOBSTER_ROLL_SIGN_IDENTITY=-`). Blocked by Gatekeeper the first time on any other Mac. | No, testing only |

## Developer ID setup

Michael already has an Apple Developer Program membership (used for Caroline and Setlist), so no
enrolment is needed. Once per Mac:

1. **Developer ID Application certificate** (only the account holder can create it): Xcode › Settings ›
   Accounts › select the team › Manage Certificates… › + › Developer ID Application. Or create it at
   developer.apple.com › Certificates and install it in the login keychain. Check with
   `security find-identity -v -p codesigning`.
2. **Notary profile:** create an app-specific password at account.apple.com, then run
   `xcrun notarytool store-credentials lobster-roll-notary --apple-id <Apple ID> --team-id <Team ID>`
   and type the password when asked. It goes into the keychain; never put it on the command line or in
   the repository.

Then run `./packaging/sign_and_notarize.sh` again.

## Entitlements

`packaging/entitlements.plist` is empty on purpose: no sandbox and no hardened-runtime exceptions. Add
`com.apple.security.cs.allow-unsigned-executable-memory` or `com.apple.security.cs.disable-library-validation`
only if the signed app fails its bundle check, and record here which one and why.

Checked 2026-12-18 on a copy of the app, signed inside-out under the hardened runtime with the
`Apple Development` identity (the same team signs every binary, so library validation applies exactly as
for a Developer ID): `codesign --verify --deep --strict` passed, `check_bundle.py` found 21 camera
drivers, and `check_simulator.py` showed the SIMULATED Robolobster badge. No entitlement is needed so far.
Notarisation itself has not run yet (no Developer ID on this Mac).
