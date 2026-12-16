"""The vendored NegPy capture layer (vendor/negpy-capture) imports as `negpy_capture` and drives its
simulated camera, with no hardware attached."""

import importlib
import os
import tempfile
import unittest
from unittest import mock

VENDOR_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "vendor", "negpy-capture")


class VendoredCaptureTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, {"NEGPY_SIMULATE_HARDWARE": "1"})
        patcher.start()
        self.addCleanup(patcher.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name

    def test_imports_from_the_vendored_folder(self):
        import negpy_capture

        path = os.path.abspath(negpy_capture.__file__)
        self.assertEqual(os.path.commonpath([path, VENDOR_DIR]), VENDOR_DIR, path)
        for name in ("base", "gphoto", "settings", "protocol", "simulated.gphoto", "simulated.scanlight"):
            with self.subTest(name):
                importlib.import_module(f"negpy_capture.{name}")

    def test_simulated_camera_opens_and_shoots(self):
        from negpy_capture import gphoto
        from negpy_capture.simulated.gphoto import MODEL, SimGphoto

        camera = gphoto.GphotoCamera(
            jpeg_path=os.path.join(self.tmp, "live.jpg"),
            settings_path=os.path.join(self.tmp, "live.json"),
        )
        self.assertIsInstance(camera._gp, SimGphoto)  # chosen by NEGPY_SIMULATE_HARDWARE, not passed in
        camera.open()
        try:
            self.assertTrue(camera.is_open())
            self.assertEqual(camera.model, MODEL)
            settings = camera.read_settings()
            self.assertEqual([o["label"] for o in settings["iso"]["options"]], ["100", "200", "400", "800"])
            shot = camera.capture(os.path.join(self.tmp, "frame.raw"))
        finally:
            camera.close()
        self.assertFalse(camera.is_open())
        self.assertTrue(shot.endswith("frame.DNG"), shot)
        self.assertGreater(os.path.getsize(shot), 1024 * 1024)

    def test_settings_use_dumbconverts_process_modes(self):
        from negpy.features.process.models import ProcessMode
        from negpy_capture.settings import ScanlightSettings, WhiteCaptureMode

        self.assertEqual(WhiteCaptureMode.C41, ProcessMode.C41)
        saved = ScanlightSettings(white_process_mode="b&w")  # pyright: ignore[reportArgumentType]  # as read from a settings file
        self.assertEqual(saved.white_process_mode, WhiteCaptureMode.BW)


if __name__ == "__main__":
    unittest.main()
