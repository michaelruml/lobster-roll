"""tools/check_hooks.py finds every Lobster Roll hook in DumbConvert's files, and fails when one is
missing, doubled or not listed."""

import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPT = os.path.join(REPO, "tools", "check_hooks.py")


def _load():
    spec = importlib.util.spec_from_file_location("check_hooks", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CheckHooksTest(unittest.TestCase):
    def setUp(self):
        self.mod = _load()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name

    def _write(self, text):
        with open(os.path.join(self.root, "app.py"), "w", encoding="utf-8") as f:
            f.write(text)

    def test_the_repository_has_every_hook(self):
        self.assertEqual(self.mod.check(), [])
        result = subprocess.run([sys.executable, SCRIPT], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_every_listed_file_exists(self):
        for name in self.mod.HOOKS:
            with self.subTest(name):
                self.assertTrue(os.path.isfile(os.path.join(REPO, name)))

    def test_hook_in_place(self):
        self._write("x = 1  # LOBSTER-ROLL HOOK: about\n")
        self.assertEqual(self.mod.check(self.root, {"app.py": ("about",)}), [])

    def test_missing_hook_fails(self):
        self._write("x = 1\n")
        problems = self.mod.check(self.root, {"app.py": ("about",)})
        self.assertEqual(problems, ["app.py: hook 'about' is missing"])

    def test_doubled_hook_fails(self):
        self._write("# LOBSTER-ROLL HOOK: about\n# LOBSTER-ROLL HOOK: about\n")
        problems = self.mod.check(self.root, {"app.py": ("about",)})
        self.assertEqual(problems, ["app.py: hook 'about' is marked 2 times"])

    def test_unlisted_hook_fails(self):
        self._write("# LOBSTER-ROLL HOOK: about\n# LOBSTER-ROLL HOOK: capture-tab\n")
        problems = self.mod.check(self.root, {"app.py": ("about",)})
        self.assertEqual(problems, ["app.py: hook 'capture-tab' is not listed in tools/check_hooks.py"])

    def test_missing_file_fails(self):
        problems = self.mod.check(self.root, {"gone.py": ("about",)})
        self.assertEqual(len(problems), 1)
        self.assertTrue(problems[0].startswith("gone.py: cannot read it"), problems[0])


if __name__ == "__main__":
    unittest.main()
