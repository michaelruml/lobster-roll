"""Smoke test: the lobster_roll package and every sub-package import, from the app, not from tests/."""

import importlib
import os
import unittest

SUBPACKAGES = ("device", "camera", "capture", "advance", "calibration", "sim")
TESTS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class ImportTest(unittest.TestCase):
    def test_package(self):
        import lobster_roll
        self.assertEqual(lobster_roll.__version__, "0.0.1")
        self.assertEqual(lobster_roll.APP_NAME, "Lobster Roll")
        self.assertEqual(lobster_roll.DEVICE_NAME, "Robolobster")

    def test_not_shadowed_by_tests(self):
        import lobster_roll
        path = os.path.abspath(lobster_roll.__file__)
        self.assertFalse(os.path.commonpath([path, TESTS_DIR]) == TESTS_DIR, path)

    def test_subpackages(self):
        for name in SUBPACKAGES:
            with self.subTest(name):
                module = importlib.import_module(f"lobster_roll.{name}")
                self.assertTrue(module.__doc__)


if __name__ == "__main__":
    unittest.main()
