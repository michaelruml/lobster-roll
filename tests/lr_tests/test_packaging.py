"""packaging/build_lobster_roll.sh and its helpers, without building: what the script must pass to
PyInstaller, and the link clean-up after upstream's slim.py. The build itself, and the checks of the built
app (packaging/check_bundle.py, packaging/check_simulator.py), run on a Mac; see docs/CI-LOCAL.md.
"""

import contextlib
import importlib.util
import io
import shlex
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PACKAGING = REPO / "packaging"
BUILD = PACKAGING / "build_lobster_roll.sh"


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


if __name__ == "__main__":
    unittest.main()
