"""lobster_roll.camera.base: the Camera protocol, Control, the typed errors and the backend registry."""

import ast
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from lobster_roll import SIMULATE_ENV, camera
from lobster_roll.camera import base

REPO = Path(__file__).resolve().parents[2]
BUILTIN = dict(base._registry)  # as the app starts, before any test registers its own


class FakeCamera:
    """The smallest thing that satisfies `Camera`, for the registry tests."""

    def __init__(self, info: base.CameraInfo) -> None:
        self._info = info
        self.closed = False

    @property
    def info(self) -> base.CameraInfo:
        return self._info

    def start_live_view(self, on_frame: base.FrameCallback) -> None:
        on_frame(b"\xff\xd8\xff\xd9")

    def stop_live_view(self) -> None:
        pass

    def get_controls(self) -> dict[str, base.Control]:
        return {name: base.Control.unavailable(name) for name in base.CONTROL_NAMES}

    def set_control(self, name: str, value: str) -> base.Control:
        raise base.ControlRejected(f"{name} is not available")

    def capture(self, out_dir: Path, stem: str) -> Path:
        return Path(out_dir) / f"{stem}.NEF"

    def close(self) -> None:
        self.closed = True


class FakeBackend:
    def __init__(self, name: str, models: list[str], simulated: bool = False, fail: Exception | None = None):
        self.name = name
        self.simulated = simulated
        self.models = models
        self.fail = fail
        self.opened: list[base.CameraInfo] = []

    def list_cameras(self) -> list[base.CameraInfo]:
        if self.fail:
            raise self.fail
        caps = frozenset({base.Capability.CAPTURE})
        return [base.CameraInfo(model=m, driver=f"{m} driver", capabilities=caps, backend=self.name) for m in self.models]

    def open(self, info: base.CameraInfo) -> base.Camera:
        self.opened.append(info)
        return FakeCamera(info)


class RegistryTest(unittest.TestCase):
    """Each test runs on its own copy of the registry, with LOBSTER_ROLL_SIMULATE unset."""

    def setUp(self):
        registry = mock.patch.dict(base._registry, clear=True)
        registry.start()
        self.addCleanup(registry.stop)
        env = mock.patch.dict(os.environ, {SIMULATE_ENV: ""})
        env.start()
        self.addCleanup(env.stop)
        self.real = FakeBackend("real", ["Nikon DSC D810", "Sony ILCE-7M4"])
        self.sim = FakeBackend("sim", ["Simulated camera"], simulated=True)
        base.register_backend("real", self.real)
        base.register_backend("sim", self.sim)

    def test_builtin_backends_are_registered_by_module_path(self):
        self.assertEqual(BUILTIN.get("gphoto"), "lobster_roll.camera.gphoto_backend")
        self.assertEqual(BUILTIN.get("simulated"), "lobster_roll.camera.simulated")

    def test_list_cameras_leaves_out_the_simulator_on_hardware(self):
        self.assertEqual([c.model for c in base.list_cameras()], ["Nikon DSC D810", "Sony ILCE-7M4"])

    def test_list_cameras_is_only_the_simulator_when_simulating(self):
        with mock.patch.dict(os.environ, {SIMULATE_ENV: "1"}):
            self.assertEqual([c.model for c in base.list_cameras()], ["Simulated camera"])

    def test_a_backend_that_cannot_look_is_skipped(self):
        base.register_backend("broken", FakeBackend("broken", [], fail=base.CameraUnavailable("no gphoto2")))
        with self.assertLogs("lobster_roll.camera", "INFO") as logs:
            self.assertEqual(len(base.list_cameras()), 2)
        self.assertIn("no gphoto2", "\n".join(logs.output))

    def test_a_backend_module_that_does_not_import_is_skipped(self):
        base.register_backend("missing", "lobster_roll.camera.no_such_backend")
        self.assertEqual(len(base.list_cameras()), 2)
        with self.assertRaises(base.CameraUnavailable):
            base.get_backend("missing")

    def test_a_module_path_is_loaded_once_and_cached(self):
        module = type(sys)("lr_fake_backend_module")
        module.BACKEND = FakeBackend("lazy", ["Canon EOS R5"])  # type: ignore[attr-defined]
        with mock.patch.dict(sys.modules, {"lr_fake_backend_module": module}):
            base.register_backend("lazy", "lr_fake_backend_module")
            self.assertIs(base.get_backend("lazy"), module.BACKEND)
        self.assertIs(base._registry["lazy"], module.BACKEND)
        self.assertEqual(base.backend_names(), ["real", "sim", "lazy"])

    def test_unknown_backend(self):
        with self.assertRaisesRegex(base.CameraUnavailable, "nope"):
            base.get_backend("nope")

    def test_open_without_info_opens_the_first_camera(self):
        cam = base.open()
        self.assertIsInstance(cam, base.Camera)
        self.assertEqual(cam.info.model, "Nikon DSC D810")
        self.assertEqual([i.model for i in self.real.opened], ["Nikon DSC D810"])

    def test_open_goes_to_the_backend_named_in_the_info(self):
        info = base.list_cameras()[1]
        cam = base.open(info)
        self.assertEqual(cam.info, info)
        self.assertEqual(self.real.opened, [info])
        self.assertEqual(self.sim.opened, [])

    def test_open_with_no_camera_says_what_to_do(self):
        base._registry.clear()
        with self.assertRaises(base.CameraUnavailable) as caught:
            base.open()
        self.assertIn("No camera found", str(caught.exception))
        self.assertIn(SIMULATE_ENV, str(caught.exception))

    def test_open_needs_a_backend(self):
        with self.assertRaises(base.CameraUnavailable):
            base.open(base.CameraInfo(model="Mystery", driver="?"))


class ValueTypesTest(unittest.TestCase):
    def test_control_names(self):
        self.assertEqual(
            base.CONTROL_NAMES, ("shutter", "aperture", "iso", "white_balance", "colour_temperature")
        )

    def test_unavailable_control_is_a_value_not_an_error(self):
        wb = base.Control.unavailable(base.WHITE_BALANCE, live_view_only=True)
        self.assertFalse(wb.available)
        self.assertFalse(wb.writable)
        self.assertIsNone(wb.value)
        self.assertEqual(wb.options, ())
        self.assertTrue(wb.live_view_only)

    def test_control_carries_value_options_and_writable(self):
        iso = base.Control(base.ISO, "100", ("64", "100", "200"), writable=True)
        self.assertTrue(iso.available)
        self.assertEqual((iso.value, iso.options, iso.writable), ("100", ("64", "100", "200"), True))

    def test_camera_info_capabilities(self):
        info = base.CameraInfo(
            "Nikon DSC D810", "Nikon DSC D810", frozenset({base.Capability.LIVE_VIEW, base.Capability.CAPTURE})
        )
        self.assertTrue(info.can(base.Capability.LIVE_VIEW))
        self.assertFalse(info.can(base.Capability.CONTROLS))
        self.assertIsNone(info.port)

    def test_errors(self):
        for cls in (base.CameraClaimed, base.CameraUnavailable, base.LiveViewUnsupported, base.CaptureFailed,
                    base.NotRaw, base.ControlRejected):
            with self.subTest(cls.__name__):
                self.assertTrue(issubclass(cls, base.CameraError))
                self.assertTrue(issubclass(cls, RuntimeError))
        self.assertTrue(issubclass(base.NotRaw, base.CaptureFailed))

    def test_claimed_carries_the_holders(self):
        error = base.CameraClaimed("Photos is holding the camera.", ["Photos"])
        self.assertEqual(error.holders, ("Photos",))
        self.assertEqual(str(error), "Photos is holding the camera.")
        self.assertEqual(base.CameraClaimed("held").holders, ())

    def test_fake_camera_satisfies_the_protocol(self):
        cam = FakeCamera(base.CameraInfo("Sim", "sim"))
        self.assertIsInstance(cam, base.Camera)
        frames: list[bytes] = []
        cam.start_live_view(frames.append)
        self.assertEqual(frames, [b"\xff\xd8\xff\xd9"])
        self.assertEqual(set(cam.get_controls()), set(base.CONTROL_NAMES))
        self.assertEqual(cam.capture(Path("/tmp"), "frame-01"), Path("/tmp/frame-01.NEF"))
        self.assertNotIsInstance(object(), base.Camera)

    def test_package_reexports_the_interface(self):
        for name in base.__all__:
            with self.subTest(name):
                self.assertIs(getattr(camera, name), getattr(base, name))

    def test_vendor_sdk_note(self):
        self.assertIn("separate helper process", base.__doc__ or "")


class NoDirectGphotoImportTest(unittest.TestCase):
    """App code reaches cameras only through lobster_roll.camera: gphoto2 is imported by the gphoto
    backend alone, and negpy_capture only inside lobster_roll/camera/."""

    def imports(self, path: Path) -> set[str]:
        names: set[str] = set()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                names.add(node.module)
        return names

    def test_no_direct_import(self):
        package = REPO / "lobster_roll"
        for path in sorted(package.rglob("*.py")):
            rel = path.relative_to(package).as_posix()
            roots = {name.split(".")[0] for name in self.imports(path)}
            with self.subTest(rel):
                if rel != "camera/gphoto_backend.py":
                    self.assertNotIn("gphoto2", roots)
                if not rel.startswith("camera/"):
                    self.assertNotIn("negpy_capture", roots)


if __name__ == "__main__":
    unittest.main()
