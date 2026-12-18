"""lobster_roll.camera.gphoto_backend on an injected fake gphoto module (`gp_module=`), one per brand.

The fake is built on the vendored simulator's python-gphoto2 stand-in (`negpy_capture.simulated.gphoto`),
with each body's own property names, a record of every write, and no hardware.
"""

import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from negpy_capture.simulated import gphoto as sim

from lobster_roll import camera
from lobster_roll.camera import gphoto_backend, macos_claim
from lobster_roll.camera.gphoto_backend import GphotoBackend


class RangeWidget(sim._Widget):
    """A numeric slider (GP_WIDGET_RANGE), as Sony and Fujifilm expose `colortemperature`: its value is a float."""

    def __init__(self, name: str, kelvin: float) -> None:
        super().__init__(name, None, [])
        self.value = self.pending = kelvin  # pyright: ignore[reportAttributeAccessIssue]

    def get_type(self) -> int:
        return FakeGphoto.GP_WIDGET_RANGE

    def get_range(self) -> tuple[float, float, float]:
        return 2500.0, 9900.0, 100.0


class FakeCamera(sim._Camera):
    def __init__(self, gp: "FakeGphoto") -> None:
        super().__init__(gp)
        self.fake = gp

    def init(self) -> None:
        self.fake.inits += 1
        if self.fake.claim_error:
            raise sim.GPhoto2Error("Could not claim the USB device", self.fake.claim_error)

    def get_summary(self) -> str:
        return f"Model: {self.fake.model}\nSerial: 0001"

    def get_abilities(self):
        abilities = sim._Abilities()
        abilities.model = self.fake.driver
        abilities.operations = self.fake.operations
        return abilities

    def set_single_config(self, name: str, widget) -> None:
        self.fake.writes.append((name, widget.pending))
        super().set_single_config(name, widget)

    def capture(self, kind: int):
        if self.fake.capture_error:
            raise sim.GPhoto2Error("I/O problem", self.fake.capture_error)
        self.fake.pending_raw = b"II*\x00" + bytes(4096)
        self.fake.shot_events = 1
        return sim._Path(self.fake.still_name)

    def file_delete(self, folder: str, name: str) -> None:
        self.fake.deleted.append(name)


class FakeGphoto(sim.SimGphoto):
    GP_WIDGET_RANGE = 3
    GP_OPERATION_CAPTURE_IMAGE = 1

    def __init__(
        self, model: str, driver: str, props: dict, still_name: str = "DSC_0001.NEF", operations: int = 1 | 8 | 16
    ):
        super().__init__()
        self.props = props
        self.model, self.driver, self.still_name, self.operations = model, driver, still_name, operations
        self.claim_error = 0
        self.capture_error = 0
        self.inits = 0
        self.writes: list[tuple[str, object]] = []
        self.deleted: list[str] = []
        self.Camera = lambda: FakeCamera(self)
        self.Camera.autodetect = lambda: sim._CameraList([(driver, "usb:020,007")])  # pyright: ignore[reportFunctionMemberAccess]  # as the simulator does

    def preview_jpeg(self) -> bytes:
        return b"\xff\xd8\xff\xe0" + bytes(64) + b"\xff\xd9"


def W(name, value, choices, readonly=False):
    return sim._Widget(name, value, list(choices), readonly)


SHUTTERS = ["1/250", "1/125", "1/60", "1/30", "1/15", "Bulb"]
NIKON_WB = ["Automatic", "Daylight", "Fluorescent", "Tungsten", "Flash", "Cloudy", "Shade", "Preset"]


def nikon_d810() -> FakeGphoto:
    """Nikon: `aperture`, generic `whitebalance`, no Kelvin control, card capture by default."""
    return FakeGphoto(
        "D810",
        "Nikon DSC D810",
        {
            "shutterspeed": W("shutterspeed", "1/60", SHUTTERS),
            "aperture": W("aperture", "f/8", ["f/5.6", "f/8", "f/11"]),
            "iso": W("iso", "100", ["64", "100", "200", "400"]),
            "whitebalance": W("whitebalance", "Automatic", NIKON_WB),
            "capturetarget": W("capturetarget", "Memory card", ["Internal RAM", "Memory card"]),
        },
    )


def sony_a7iv() -> FakeGphoto:
    """Sony: `f-number`, `whitebalance` and a Kelvin slider; Auto ISO and multi-frame ISOs listed."""
    return FakeGphoto(
        "ILCE-7M4",
        "Sony Alpha-A7 IV (Control)",
        {
            "shutterspeed": W("shutterspeed", "1/125", SHUTTERS),
            "f-number": W("f-number", "f/8", ["f/4", "f/5.6", "f/8"]),
            "iso": W("iso", "Auto ISO", ["Auto ISO", "100", "200", "Multi Frame Noise Reduction 100"]),
            "whitebalance": W("whitebalance", "Automatic", ["Automatic", "Daylight", "Shade", "Color Temperature"]),
            "colortemperature": RangeWidget("colortemperature", 5500.0),
            "capturetarget": W("capturetarget", "sdram", ["sdram", "card"]),
        },
        still_name="DSC00001.ARW",
    )


def canon_r5() -> FakeGphoto:
    """Canon: `aperture`, `whitebalance` and `colortemperature` as a list of Kelvin steps."""
    return FakeGphoto(
        "Canon EOS R5",
        "Canon EOS R5",
        {
            "shutterspeed": W("shutterspeed", "1/60", SHUTTERS),
            "aperture": W("aperture", "8", ["5.6", "8", "11"]),
            "iso": W("iso", "100", ["Auto", "100", "200"]),
            "whitebalance": W("whitebalance", "Auto", ["Auto", "Daylight", "Shadow", "Cloudy", "Color Temperature"]),
            "colortemperature": W("colortemperature", "5200", ["5000", "5200", "5500"]),
            "capturetarget": W("capturetarget", "Memory card", ["Internal RAM", "Memory card"]),
        },
        still_name="IMG_0001.CR3",
    )


def fuji_xt5() -> FakeGphoto:
    """Fujifilm: no capture target (every shot must be deleted), WB labelled "Fine Weather", manual lens."""
    return FakeGphoto(
        "X-T5",
        "Fuji Fujifilm X-T5",
        {
            "shutterspeed": W("shutterspeed", "1/60", SHUTTERS),
            "aperture": W("aperture", None, [], readonly=True),  # a manual lens: no electronic aperture
            "iso": W("iso", "125", ["125", "160", "200"]),
            "whitebalance": W("whitebalance", "Auto", ["Auto", "Fine Weather", "Shade"]),
            "colortemperature": RangeWidget("colortemperature", 5000.0),
        },
        still_name="DSCF0001.RAF",
    )


def no_wb_body() -> FakeGphoto:
    """A body that exposes neither white balance control, and a read-only ISO."""
    return FakeGphoto(
        "Generic",
        "USB PTP Class Camera",
        {
            "shutterspeed": W("shutterspeed", "1/60", SHUTTERS),
            "f-number": W("f-number", "f/8", ["f/8"]),
            "iso": W("iso", "100", ["100", "200"], readonly=True),
        },
    )


class GphotoBackendTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def open(self, fake: FakeGphoto, neutral: bool = False) -> gphoto_backend.GphotoSession:
        backend = GphotoBackend(gp_module=fake, neutral_live_view=lambda: neutral)
        (info,) = backend.list_cameras()
        session = backend.open(info)
        self.addCleanup(session.close)
        return session

    def wb_writes(self, fake: FakeGphoto) -> list[object]:
        return [value for name, value in fake.writes if name == "whitebalance"]


class SessionTest(GphotoBackendTestCase):
    def test_list_cameras(self):
        (info,) = GphotoBackend(gp_module=nikon_d810()).list_cameras()
        self.assertEqual(
            (info.model, info.driver, info.backend, info.port),
            ("Nikon DSC D810", "Nikon DSC D810", "gphoto", "usb:020,007"),
        )
        self.assertTrue(info.can(camera.Capability.CAPTURE))

    def test_capabilities_come_from_libgphoto2s_database(self):
        try:
            import gphoto2
        except ImportError:
            self.skipTest("python-gphoto2 is not installed")
        caps = gphoto_backend._capabilities_for
        self.assertEqual(caps(gphoto2, "Nikon DSC D810"), frozenset(camera.Capability))
        self.assertEqual(caps(gphoto2, "Sony Alpha-A7 IV (MTP mode)"), frozenset())  # the wrong USB mode
        self.assertEqual(caps(gphoto2, "Sony Alpha-A7 IV (PC Control)"), frozenset(camera.Capability))
        self.assertEqual(caps(gphoto2, "No Such Camera"), frozenset(camera.Capability))  # unknown: assume it works

    def test_open_reads_the_model_and_the_driver_entry(self):
        session = self.open(nikon_d810())
        self.assertIsInstance(session, camera.Camera)
        self.assertEqual(session.info.model, "D810")
        self.assertEqual(session.info.driver, "Nikon DSC D810")
        self.assertEqual(session.info.capabilities, frozenset(camera.Capability))

    def test_capture_target_goes_to_ram_on_open(self):
        fake = nikon_d810()
        self.open(fake)
        self.assertIn(("capturetarget", "Internal RAM"), fake.writes)

    def test_body_without_preview_reports_no_live_view(self):
        fake = sony_a7iv()
        fake.operations = 1 | 16
        session = self.open(fake)
        self.assertFalse(session.info.can(camera.Capability.LIVE_VIEW))
        with self.assertRaises(camera.LiveViewUnsupported):
            session.start_live_view(lambda _: None)

    def test_claim_conflict_is_camera_claimed(self):
        fake = nikon_d810()
        fake.claim_error = -53
        backend = GphotoBackend(gp_module=fake, neutral_live_view=lambda: False)
        (info,) = backend.list_cameras()
        with (
            mock.patch.object(macos_claim, "IS_MACOS", True),
            mock.patch.object(macos_claim, "running_processes", return_value=["launchd", "ptpcamerad"]),
            self.assertRaises(camera.CameraClaimed) as caught,
        ):
            backend.open(info)
        self.assertEqual(fake.inits, 1)  # a held body is not retried: the message comes at once
        self.assertEqual(caught.exception.holders, ())
        self.assertIn("macOS is holding it", str(caught.exception))
        self.assertIn("Reconnect", str(caught.exception))

    def test_claim_conflict_names_the_app_holding_the_camera(self):
        fake = nikon_d810()
        fake.claim_error = -53
        backend = GphotoBackend(gp_module=fake, neutral_live_view=lambda: False)
        (info,) = backend.list_cameras()
        with (
            mock.patch.object(macos_claim, "running_processes", return_value=["Finder", "Photos", "ptpcamerad"]),
            self.assertRaises(camera.CameraClaimed) as caught,
        ):
            backend.open(info)
        self.assertEqual(caught.exception.holders, ("Photos",))
        self.assertEqual(str(caught.exception), "Photos is holding the camera. Quit Photos, then click Reconnect.")

    def test_other_open_errors_are_camera_unavailable(self):
        fake = nikon_d810()
        fake.claim_error = -7  # an I/O error, retried twice by the driver, then given up
        backend = GphotoBackend(gp_module=fake, neutral_live_view=lambda: False)
        (info,) = backend.list_cameras()
        with self.assertRaises(camera.CameraUnavailable) as caught:
            backend.open(info)
        self.assertNotIsInstance(caught.exception, camera.CameraClaimed)
        self.assertEqual(fake.inits, 3)

    def test_close_removes_the_scratch_folder(self):
        session = self.open(nikon_d810())
        scratch = session._scratch
        self.assertTrue(scratch.is_dir())
        session.close()
        session.close()  # harmless twice
        self.assertFalse(scratch.exists())


class ControlsTest(GphotoBackendTestCase):
    def test_nikon_controls(self):
        controls = self.open(nikon_d810()).get_controls()
        self.assertEqual(list(controls), list(camera.CONTROL_NAMES))
        self.assertEqual(controls["shutter"], camera.Control("shutter", "1/60", tuple(SHUTTERS), True))
        self.assertEqual(controls["aperture"], camera.Control("aperture", "f/8", ("f/5.6", "f/8", "f/11"), True))
        self.assertEqual(controls["iso"], camera.Control("iso", "100", ("64", "100", "200", "400"), True))
        self.assertEqual(
            controls["white_balance"], camera.Control("white_balance", "Automatic", tuple(NIKON_WB), True, True, True)
        )
        # No Kelvin control on a Nikon: reported, greyed out, not an error.
        self.assertEqual(
            controls["colour_temperature"], camera.Control.unavailable("colour_temperature", live_view_only=True)
        )

    def test_aperture_is_f_number_on_sony_and_aperture_on_canon(self):
        sony = sony_a7iv()
        self.open(sony).set_control("aperture", "f/5.6")
        self.assertIn(("f-number", "f/5.6"), sony.writes)
        canon = canon_r5()
        self.open(canon).set_control("aperture", "11")
        self.assertIn(("aperture", "11"), canon.writes)

    def test_iso_lists_only_fixed_values_and_reading_changes_nothing(self):
        fake = sony_a7iv()
        iso = self.open(fake).get_controls()["iso"]
        self.assertEqual(iso.options, ("100", "200"))
        self.assertEqual(iso.value, "Auto ISO")
        self.assertNotIn("iso", [name for name, _ in fake.writes])

    def test_manual_lens_aperture_is_unavailable(self):
        aperture = self.open(fuji_xt5()).get_controls()["aperture"]
        self.assertFalse(aperture.available)
        with self.assertRaises(camera.ControlRejected):
            self.open(fuji_xt5()).set_control("aperture", "f/8")

    def test_each_control_is_set_and_read_back(self):
        cases = [
            (nikon_d810, "shutter", "1/125", "shutterspeed"),
            (nikon_d810, "aperture", "f/11", "aperture"),
            (nikon_d810, "iso", "200", "iso"),
            (nikon_d810, "white_balance", "Daylight", "whitebalance"),
            (canon_r5, "colour_temperature", "5500", "colortemperature"),
            (sony_a7iv, "colour_temperature", "6500", "colortemperature"),
        ]
        for make, name, value, prop in cases:
            with self.subTest(body=make.__name__, control=name):
                fake = make()
                after = self.open(fake).set_control(name, value)
                self.assertEqual(after.value, value)
                self.assertTrue(after.available)
                self.assertEqual(fake.writes[-1][0], prop)

    def test_kelvin_slider_takes_a_number(self):
        fake = sony_a7iv()
        session = self.open(fake)
        self.assertEqual(
            session.get_controls()["colour_temperature"],
            camera.Control("colour_temperature", "5500", (), True, True, True),
        )
        session.set_control("colour_temperature", "6500")
        self.assertEqual(fake.writes[-1], ("colortemperature", 6500.0))
        with self.assertRaises(camera.ControlRejected):
            session.set_control("colour_temperature", "warm")

    def test_rejections(self):
        session = self.open(no_wb_body())
        with self.assertRaises(camera.ControlRejected):
            session.set_control("white_balance", "Daylight")  # not exposed
        with self.assertRaises(camera.ControlRejected):
            session.set_control("iso", "200")  # read-only
        with self.assertRaises(camera.ControlRejected):
            session.set_control("shutter", "1/8000")  # not offered
        with self.assertRaises(KeyError):
            session.set_control("focus", "near")

    def test_a_write_that_does_not_land_is_rejected(self):
        fake = nikon_d810()
        session = self.open(fake)
        fake.props["iso"].set_value = lambda value: None  # the body ignores the write
        original = session._driver._set_verified  # and the read-back poll gives up after 0.2 s, not 3

        session._driver._set_verified = lambda name, value, settle_s=0.2, match=None: original(
            name, value, settle_s, match
        )
        with self.assertRaises(camera.ControlRejected) as caught:
            session.set_control("iso", "400")
        self.assertIn("still shows 100", str(caught.exception))

    def test_body_without_white_balance(self):
        controls = self.open(no_wb_body()).get_controls()
        self.assertFalse(controls["white_balance"].available)
        self.assertFalse(controls["colour_temperature"].available)
        self.assertFalse(controls["iso"].writable)


class WhiteBalanceTest(GphotoBackendTestCase):
    def test_open_never_touches_white_balance(self):
        for make in (nikon_d810, sony_a7iv, canon_r5, fuji_xt5):
            with self.subTest(make.__name__):
                fake = make()
                self.open(fake).close()
                self.assertEqual(self.wb_writes(fake), [])

    def test_neutral_live_view_sets_daylight_and_puts_it_back(self):
        for make, daylight, before in (
            (nikon_d810, "Daylight", "Automatic"),
            (canon_r5, "Daylight", "Auto"),
            (fuji_xt5, "Fine Weather", "Auto"),
        ):
            with self.subTest(make.__name__):
                fake = make()
                session = self.open(fake, neutral=True)
                self.assertEqual(session.get_controls()["white_balance"].value, daylight)
                session.close()
                self.assertEqual(self.wb_writes(fake), [daylight, before])
                self.assertEqual(fake.props["whitebalance"].value, before)

    def test_neutral_live_view_can_be_switched_at_run_time(self):
        fake = sony_a7iv()
        session = self.open(fake)
        self.assertTrue(session.set_neutral_live_view(True))
        self.assertTrue(session.set_neutral_live_view(True))  # twice keeps the first "before"
        self.assertTrue(session.set_neutral_live_view(False))
        self.assertEqual(self.wb_writes(fake), ["Daylight", "Daylight", "Automatic"])

    def test_neutral_live_view_without_daylight_does_nothing(self):
        fake = no_wb_body()
        session = self.open(fake, neutral=True)
        self.assertFalse(session.set_neutral_live_view(True))
        self.assertEqual(self.wb_writes(fake), [])

    def test_the_setting_is_read_from_prefs_and_off_by_default(self):
        from lobster_roll import prefs

        store = prefs.settings()
        store.remove(gphoto_backend.NEUTRAL_LIVE_VIEW_KEY)
        self.assertFalse(gphoto_backend._neutral_live_view_setting())
        store.setValue(gphoto_backend.NEUTRAL_LIVE_VIEW_KEY, True)
        self.addCleanup(store.remove, gphoto_backend.NEUTRAL_LIVE_VIEW_KEY)
        self.assertTrue(gphoto_backend._neutral_live_view_setting())


class LiveViewTest(GphotoBackendTestCase):
    def test_frames_arrive_in_memory_and_stop(self):
        session = self.open(nikon_d810())
        frames: list[bytes] = []
        got = threading.Event()

        def on_frame(data: bytes) -> None:
            frames.append(data)
            got.set()

        session.start_live_view(on_frame)
        self.assertTrue(got.wait(5.0), "no live-view frame")
        session.stop_live_view()
        count = len(frames)
        self.assertTrue(frames[0].startswith(b"\xff\xd8"), frames[0][:4])
        self.assertFalse((session._scratch / "live.jpg").exists())  # no file to poll
        threading.Event().wait(0.2)
        self.assertEqual(len(frames), count)  # nothing after stop

    def test_a_failing_receiver_does_not_stop_live_view(self):
        session = self.open(nikon_d810())
        calls = []

        def on_frame(data: bytes) -> None:
            calls.append(data)
            raise RuntimeError("boom")

        with self.assertLogs("lobster_roll.camera.gphoto", "ERROR"):
            session.start_live_view(on_frame)
            deadline = threading.Event()
            for _ in range(100):
                if len(calls) >= 4:
                    break
                deadline.wait(0.05)
        session.stop_live_view()
        self.assertGreaterEqual(len(calls), 4)
        self.assertIsNone(session.live_view_stopped_reason)


class CaptureTest(GphotoBackendTestCase):
    def test_capture_keeps_the_cameras_suffix_and_deletes_off_the_body(self):
        for make, suffix in ((nikon_d810, ".NEF"), (sony_a7iv, ".ARW"), (canon_r5, ".CR3"), (fuji_xt5, ".RAF")):
            with self.subTest(make.__name__):
                fake = make()
                session = self.open(fake)
                path = session.capture(self.tmp / make.__name__, "frame-01")
                self.assertEqual(path, self.tmp / make.__name__ / f"frame-01{suffix}")
                self.assertEqual(path.read_bytes()[:4], b"II*\x00")
                self.assertEqual(fake.deleted, [fake.still_name])
                session.close()  # joins the post-shot drain
                self.assertEqual(fake.shot_events, 0)  # the shot's events were drained

    def test_jpeg_is_not_raw(self):
        fake = nikon_d810()
        fake.still_name = "DSC_0001.JPG"
        with self.assertRaises(camera.NotRaw) as caught:
            self.open(fake).capture(self.tmp, "frame-01")
        self.assertIn("RAW only", str(caught.exception))
        self.assertEqual(os.listdir(self.tmp), [])

    def test_a_failed_shot_is_capture_failed(self):
        fake = nikon_d810()
        session = self.open(fake)
        fake.capture_error = -7
        with self.assertRaises(camera.CaptureFailed) as caught:
            session.capture(self.tmp, "frame-01")
        self.assertNotIsInstance(caught.exception, camera.NotRaw)


class TypedErrorsTest(GphotoBackendTestCase):
    """Every way the driver fails reaches the app as a CameraError, never as a library exception."""

    def test_a_body_that_stops_answering_is_camera_unavailable(self):
        session = self.open(nikon_d810())
        session.get_controls()  # each control's property is looked up while the body still answers
        with mock.patch.object(FakeCamera, "get_single_config", side_effect=sim.GPhoto2Error("I/O problem", -7)):
            for name, call in (("get_controls", session.get_controls),
                               ("set_control", lambda: session.set_control("iso", "100")),
                               ("set_neutral_live_view", lambda: session.set_neutral_live_view(True))):
                with self.subTest(name), self.assertRaises(camera.CameraUnavailable):
                    call()

    def test_a_session_that_cannot_reopen_is_camera_unavailable(self):
        session = self.open(nikon_d810())
        gphoto = gphoto_backend._driver()
        for failure in (gphoto.GphotoError("could not open the camera"), gphoto.CameraUnavailable("no camera")):
            with self.subTest(type(failure).__name__), \
                    mock.patch.object(session._driver, "_require", side_effect=failure):
                with self.assertRaises(camera.CameraUnavailable):
                    session.get_controls()
                with self.assertRaises(camera.CameraUnavailable):
                    session.set_neutral_live_view(True)

    def test_live_view_that_cannot_reopen_is_typed(self):
        session = self.open(nikon_d810())
        gphoto = gphoto_backend._driver()
        for failure, expected in (
            (gphoto.CameraClaimedError("claimed"), camera.CameraClaimed),
            (gphoto.CameraUnavailable("no camera"), camera.CameraUnavailable),
            (gphoto.GphotoError("could not open the camera"), camera.CameraUnavailable),
        ):
            with self.subTest(type(failure).__name__), mock.patch.object(session._driver, "start", side_effect=failure):
                with self.assertRaises(expected):
                    session.start_live_view(lambda _data: None)

    def test_a_capture_on_a_session_that_cannot_reopen_is_camera_unavailable(self):
        session = self.open(nikon_d810())
        gphoto = gphoto_backend._driver()
        with mock.patch.object(session._driver, "capture", side_effect=gphoto.CameraUnavailable("no camera")):
            with self.assertRaises(camera.CameraUnavailable):
                session.capture(self.tmp, "frame-01")


class RegistryTest(unittest.TestCase):
    def test_module_exposes_the_backend(self):
        self.assertEqual(camera.get_backend("gphoto").name, "gphoto")
        self.assertIs(camera.get_backend("gphoto"), gphoto_backend.BACKEND)
        self.assertFalse(gphoto_backend.BACKEND.simulated)



class LibraryHelpersTest(unittest.TestCase):
    """The two helpers Copy Diagnostics and the Robolobster traffic switch use, so that only this
    module imports gphoto2."""

    def test_versions_with_python_gphoto2(self):
        fake = mock.Mock(__version__="2.6.3")
        fake.gp_library_version.return_value = ["2.5.34", "gcc"]
        with mock.patch.dict("sys.modules", {"gphoto2": fake}):
            self.assertEqual(gphoto_backend.library_version(), "python-gphoto2 2.6.3, libgphoto2 2.5.34")

    def test_versions_without_python_gphoto2(self):
        with mock.patch.dict("sys.modules", {"gphoto2": None}):           # import gphoto2 raises ImportError
            self.assertEqual(gphoto_backend.library_version(), "python-gphoto2 not available")
            self.assertIsNone(gphoto_backend.route_library_log())

    def test_library_log_returns_the_callback_to_keep(self):
        fake = mock.Mock()
        with mock.patch.dict("sys.modules", {"gphoto2": fake}):
            self.assertIs(gphoto_backend.route_library_log(), fake.use_python_logging.return_value)


if __name__ == "__main__":
    unittest.main()
