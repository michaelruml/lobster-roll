"""packaging/build_lobster_roll.sh and its helpers, without building: what the script must pass to
PyInstaller, and the link clean-up after upstream's slim.py. The build itself, and the checks of the built
app (packaging/check_bundle.py, packaging/check_simulator.py), run on a Mac; see docs/CI-LOCAL.md.
packaging/sign_and_notarize.sh: its signing order and its ad-hoc path on a small made-up app (macOS only);
the Developer ID path needs credentials and is recorded in docs/CI-LOCAL.md.
"""

import contextlib
import importlib.util
import io
import os
import plistlib
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PACKAGING = REPO / "packaging"
BUILD = PACKAGING / "build_lobster_roll.sh"
SIGN = PACKAGING / "sign_and_notarize.sh"
ON_MAC = sys.platform == "darwin" and shutil.which("codesign") is not None


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, PACKAGING / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(PACKAGING))          # slim_lobster_roll imports upstream's slim
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(PACKAGING))
    return module


class BuildScriptTest(unittest.TestCase):
    def pyinstaller_args(self) -> list[str]:
        text = BUILD.read_text(encoding="utf-8")
        start = text.index(".venv/bin/pyinstaller")
        end = text.index("packaging/launch_lobster_roll.py", start) + len("packaging/launch_lobster_roll.py")
        return shlex.split(text[start:end].replace("\\\n", " "), comments=False)

    def test_pyinstaller_gets_lobster_rolls_options(self):
        args = self.pyinstaller_args()
        joined = " ".join(args)
        self.assertEqual(args[args.index("--name") + 1], "Lobster Roll")
        self.assertEqual(args[args.index("--osx-bundle-identifier") + 1], "$BUNDLE_ID")
        for option in ("--collect-all gphoto2", "--collect-all negpy_capture", "--collect-submodules serial",
                       "--collect-submodules lobster_roll", "--hidden-import lobster_roll.sim.__main__",
                       "--hidden-import lobster_roll.sim.window", "--exclude-module PyQt6",
                       "--add-data $GP:gphoto2/libgphoto2"):
            with self.subTest(option):
                self.assertIn(option, joined)
        self.assertEqual(args[-1], "packaging/launch_lobster_roll.py")

    def test_bundle_id_is_a_marked_placeholder_and_version_is_lobster_rolls(self):
        text = BUILD.read_text(encoding="utf-8")
        self.assertIn("BUNDLE_ID=cz.lobsterholder.lobsterroll", text)
        self.assertIn("placeholder", text)
        self.assertIn("import lobster_roll; print(lobster_roll.__version__)", text)

    def test_slim_lcms2_licences_plist_and_ad_hoc_signature_follow_in_order(self):
        text = BUILD.read_text(encoding="utf-8")
        steps = [".venv/bin/python packaging/slim_lobster_roll.py", ".venv/bin/python packaging/fix_dylibs_lobster_roll.py",
                 'L="$APP/Contents/Resources/licenses"', "Set :CFBundleShortVersionString $VERSION",
                 "Add :LSEnvironment:MallocSpaceEfficient", 'codesign --force --deep --sign - "$APP"',
                 "ditto -c -k --keepParent"]
        where = [text.index(step) for step in steps]
        self.assertEqual(where, sorted(where))

    def test_the_licence_texts_are_in_the_repository(self):
        for name in ("LGPL-2.1.txt", "LGPL-3.0.txt", "README.md"):
            with self.subTest(name):
                self.assertTrue((PACKAGING / "licenses" / name).is_file())
        self.assertIn("Version 2.1, February 1999", (PACKAGING / "licenses" / "LGPL-2.1.txt").read_text())
        self.assertIn("Version 3, 29 June 2007", (PACKAGING / "licenses" / "LGPL-3.0.txt").read_text())
        self.assertTrue((REPO / "vendor" / "negpy" / "NOTICE.md").is_file())

    def test_the_launcher_starts_lobster_roll(self):
        text = (PACKAGING / "launch_lobster_roll.py").read_text(encoding="utf-8")
        self.assertIn("from lobster_roll.__main__ import main", text)


class SlimLinksTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = Path(tmp.name) / "Lobster Roll.app"
        (self.app / "Contents" / "Frameworks").mkdir(parents=True)
        (self.app / "Contents" / "Resources").mkdir()
        self.slim = load("slim_lobster_roll")

    def test_links_to_removed_files_go_and_the_rest_stay(self):
        frameworks, resources = self.app / "Contents" / "Frameworks", self.app / "Contents" / "Resources"
        (frameworks / "libkept.dylib").write_bytes(b"kept")
        (resources / "libkept.dylib").symlink_to("../Frameworks/libkept.dylib")
        (resources / "QtPdf").symlink_to("../Frameworks/QtPdf.framework")      # slim.py removed the framework
        (resources / "chain").symlink_to("QtPdf")                             # a link to that link
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.slim.remove_dangling_links(self.app), 2)
        self.assertEqual(sorted(p.name for p in resources.iterdir()), ["libkept.dylib"])
        self.assertEqual(self.slim.dangling_links(self.app), [])

    def test_no_binaries_no_broken_references(self):
        (self.app / "Contents" / "Frameworks" / "readme.txt").write_text("not a binary")
        self.assertEqual(self.slim.broken_references(self.app), [])


class SignScriptTest(unittest.TestCase):
    def test_entitlements_start_empty(self):
        with open(PACKAGING / "entitlements.plist", "rb") as f:
            self.assertEqual(plistlib.load(f), {})

    def test_developer_id_signing_is_hardened_inside_out_and_never_deep(self):
        text = SIGN.read_text(encoding="utf-8")
        sign_app = text[text.index("sign_app() {"):text.index("\n}\n", text.index("sign_app() {"))]
        self.assertIn("--force --options runtime --timestamp --entitlements \"$ENTITLEMENTS\" --sign \"$identity\"",
                      sign_app)
        self.assertNotIn("--deep", sign_app)
        self.assertIn("sign_order", sign_app)

    def test_it_finds_its_credentials_read_only(self):
        text = SIGN.read_text(encoding="utf-8")
        for needle in ("LOBSTER_ROLL_SIGN_IDENTITY", "LOBSTER_ROLL_NOTARY_PROFILE", "DEFAULT_PROFILE=lobster-roll-notary",
                       "security find-identity -v -p codesigning", "Developer ID Application: ",
                       'xcrun notarytool history --keychain-profile "$1"'):
            with self.subTest(needle):
                self.assertIn(needle, text)
        self.assertEqual(text.count("xcrun notarytool store-credentials"), 1)     # only in the printed steps

    def test_the_three_result_lines(self):
        text = SIGN.read_text(encoding="utf-8")
        for result in ('"ad-hoc signed (not for distribution)"', '"developer-id-signed, notarised"',
                       '"developer-id-signed, NOT notarised ('):
            with self.subTest(result):
                self.assertIn(result, text)

    @unittest.skipIf(shutil.which("bash") is None, "no bash")
    def test_syntax(self):
        subprocess.run(["bash", "-n", str(SIGN)], check=True)

    @unittest.skipIf(shutil.which("shellcheck") is None, "shellcheck not installed")
    def test_shellcheck(self):
        subprocess.run(["shellcheck", str(SIGN), str(BUILD)], check=True)


@unittest.skipUnless(ON_MAC, "codesign is macOS only")
class SignScriptRunTest(unittest.TestCase):
    """The script on a small made-up app: never touches a real keychain credential (a made-up identity and
    profile name, or LOBSTER_ROLL_SIGN_IDENTITY=-), so it always takes the ad-hoc path."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = Path(tmp.name) / "Tiny.app"
        contents = self.app / "Contents"
        (contents / "MacOS").mkdir(parents=True)
        (contents / "Frameworks" / "pkg").mkdir(parents=True)
        with open(contents / "Info.plist", "wb") as f:
            plistlib.dump({"CFBundleExecutable": "Tiny", "CFBundleIdentifier": "cz.lobsterholder.tiny-test",
                           "CFBundlePackageType": "APPL", "CFBundleShortVersionString": "0.0.0"}, f)
        for where in ("MacOS/Tiny", "Frameworks/libtop.dylib", "Frameworks/pkg/_deep.so"):
            shutil.copy("/usr/bin/true", contents / where)
        (contents / "Frameworks" / "pkg" / "notes.txt").write_text("not a binary")
        subprocess.run(["codesign", "--force", "--deep", "--sign", "-", str(self.app)], check=True, capture_output=True)

    def run_script(self, **env) -> subprocess.CompletedProcess:
        environment = {k: v for k, v in os.environ.items() if not k.startswith("LOBSTER_ROLL_")}
        return subprocess.run([str(SIGN), str(self.app)], env={**environment, **env}, capture_output=True,
                              text=True, timeout=120)

    def test_sign_order_is_deepest_first_without_the_main_executable_or_other_files(self):
        fw = self.app / "Contents" / "Frameworks" / "Fake.framework" / "Versions" / "A"
        fw.mkdir(parents=True)
        shutil.copy("/usr/bin/true", fw / "Fake")
        out = subprocess.run(["bash", "-c", 'source "$1"; sign_order "$2"', "sign-test", str(SIGN), str(self.app)],
                             capture_output=True, text=True, check=True).stdout.splitlines()
        names = [str(Path(line).relative_to(self.app / "Contents")) for line in out]
        self.assertEqual(names, ["Frameworks/Fake.framework/Versions/A/Fake", "Frameworks/pkg/_deep.so",
                                 "Frameworks/Fake.framework", "Frameworks/libtop.dylib"])

    def test_ad_hoc_on_purpose(self):
        run = self.run_script(LOBSTER_ROLL_SIGN_IDENTITY="-")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.splitlines()[-1], "RESULT: ad-hoc signed (not for distribution)")

    def test_missing_credentials_are_named_with_the_setup_steps_and_exit_0(self):
        run = self.run_script(LOBSTER_ROLL_SIGN_IDENTITY="Developer ID Application: Nobody (0000000000)",
                              LOBSTER_ROLL_NOTARY_PROFILE="lobster-roll-test-no-such-profile")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn('the identity "Developer ID Application: Nobody (0000000000)"', run.stdout)
        self.assertIn('no notarytool keychain profile "lobster-roll-test-no-such-profile"', run.stdout)
        self.assertIn("xcrun notarytool store-credentials lobster-roll-test-no-such-profile", run.stdout)
        self.assertIn("Developer ID Application", run.stdout)
        self.assertEqual(run.stdout.splitlines()[-1], "RESULT: ad-hoc signed (not for distribution)")

    def test_a_broken_signature_fails_with_the_result_line_last(self):
        with open(self.app / "Contents" / "Frameworks" / "libtop.dylib", "ab") as f:
            f.write(b"changed after signing")
        run = self.run_script(LOBSTER_ROLL_SIGN_IDENTITY="-")
        self.assertEqual(run.returncode, 1)
        self.assertIn("codesign --verify --deep --strict FAILED", run.stderr)
        self.assertEqual(run.stdout.splitlines()[-1], "RESULT: ad-hoc signed (not for distribution)")

    def test_no_app_is_an_error(self):
        shutil.rmtree(self.app)
        run = self.run_script(LOBSTER_ROLL_SIGN_IDENTITY="-")
        self.assertEqual(run.returncode, 1)
        self.assertIn("build it first", run.stderr)


if __name__ == "__main__":
    unittest.main()
