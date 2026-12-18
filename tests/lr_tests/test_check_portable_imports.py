"""tools/check_portable_imports.py passes lobster_roll, and fails on a package that imports a macOS-only
module or cannot be imported."""

import importlib.util
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPT = os.path.join(REPO, "tools", "check_portable_imports.py")


def _load():
    spec = importlib.util.spec_from_file_location("check_portable_imports", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class MacosOnlyTest(unittest.TestCase):
    def setUp(self):
        self.mod = _load()

    def test_named_frameworks(self):
        found = self.mod.macos_only(["AppKit", "Foundation.NSString", "objc", "rubicon.objc", "json"], {})
        self.assertEqual(found, ["AppKit", "Foundation.NSString", "objc", "rubicon.objc"])

    def test_by_distribution(self):
        dists = {"Vision": ["pyobjc-framework-Vision"], "Rubicon2": ["rubicon-objc"], "serial": ["pyserial"]}
        self.assertEqual(self.mod.macos_only(["Vision", "Rubicon2", "serial"], dists), ["Rubicon2", "Vision"])

    def test_portable_and_allowed_modules(self):
        names = ["_scproxy", "fcntl", "plistlib", "subprocess", "PySide6.QtCore", "gphoto2", "serial"]
        self.assertEqual(self.mod.macos_only(names, {}), [])


class CheckScriptTest(unittest.TestCase):
    def _run(self, *args, pythonpath=None):
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        if pythonpath:
            env["PYTHONPATH"] = pythonpath
        return subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True, env=env,
                              timeout=120)

    def _package(self, files):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, text in files.items():
            path = os.path.join(tmp.name, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(textwrap.dedent(text))
        return tmp.name

    def test_lobster_roll_is_portable(self):
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("nothing macOS-only", result.stdout)

    def test_a_macos_import_in_a_submodule_fails(self):
        # A stand-in AppKit, so the import works here on any platform, as the real one does on a Mac.
        root = self._package({
            "AppKit.py": "",
            "pkg_mac/__init__.py": "",
            "pkg_mac/fine.py": "import json\n",
            "pkg_mac/window.py": "import AppKit  # noqa: F401\n",
        })
        result = self._run("--package", "pkg_mac", pythonpath=root)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("AppKit: macOS-only module", result.stdout)

    def test_a_module_that_cannot_be_imported_fails(self):
        # On Linux a module-level import of a Mac framework fails like this one.
        root = self._package({
            "pkg_broken/__init__.py": "",
            "pkg_broken/mac.py": "import NoSuchFramework  # noqa: F401\n",
        })
        result = self._run("--package", "pkg_broken", pythonpath=root)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("pkg_broken.mac: cannot import it (ModuleNotFoundError", result.stdout)

    def test_a_portable_package_passes(self):
        root = self._package({
            "pkg_ok/__init__.py": "import sys\nif sys.platform == 'darwin':\n    pass\n",
            "pkg_ok/__main__.py": "if __name__ == '__main__':\n    raise SystemExit('must not run on import')\n",
        })
        result = self._run("--package", "pkg_ok", pythonpath=root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("OK: 2 pkg_ok modules", result.stdout)


if __name__ == "__main__":
    unittest.main()
