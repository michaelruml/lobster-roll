"""lobster_roll/camera/simulated.py: the simulated camera looking at SimRobolobster's film.

The film is moved by the simulated Robolobster (a VirtualClock, no threads) and read back from the
camera's live view and stills: frames move by the distance the film truth moved, the gaps between
frames land where the pitch puts them, and an empty gate is blank and bright.
"""

import io
import os
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import rawpy
from PIL import Image

import support
from lobster_roll import SIMULATE_ENV, camera
from lobster_roll.camera import base, simulated
from lobster_roll.camera.simulated import FORMAT_35, FilmStrip, SimulatedCamera, format_for_pitch
from lobster_roll.device import protocol as p
from lobster_roll.device.clock import VirtualClock
from lobster_roll.sim.robolobster import DEFAULT_MM_PER_STEP, FilmTruth, SimRobolobster

BRIGHT = 240  # grey level a bare, lit gate is above in live view


def grey(jpeg: bytes) -> np.ndarray:
    return np.asarray(Image.open(io.BytesIO(jpeg)).convert("L"), np.float64)


def rgb(jpeg: bytes) -> np.ndarray:
    return np.asarray(Image.open(io.BytesIO(jpeg)).convert("RGB"), np.float64)


def gap_centres_mm(cam: SimulatedCamera, jpeg: bytes) -> list[float]:
    """Where the bare-base gaps between frames are in a live-view frame, in mm from the gate centre.

    A gap is a run of columns that are even across the frame's height (no picture) but not the bright
    bare gate. This is the brightness profile along the film the frame detector will use.
    """
    g = grey(jpeg)
    h, w = g.shape
    along, across = cam.view_mm
    ppm = w / along
    half = 10.0  # mm either side of the film's middle: inside a 35 mm frame's 24 mm
    rows = slice(round(h / 2 - half * h / across), round(h / 2 + half * h / across))
    band = g[rows]
    gap = (band.std(axis=0) < 3.0) & (band.mean(axis=0) < BRIGHT)
    centres, start = [], None
    for c, is_gap in enumerate([*gap, False]):
        if is_gap and start is None:
            start = c
        elif not is_gap and start is not None:
            if c - start >= 0.5 * ppm and start > 0 and c < w:  # whole gaps only, not cut by the edge
                centres.append((start + c) / 2 / ppm - along / 2)
            start = None
    return centres


def shift_px(before: np.ndarray, after: np.ndarray, most: int) -> int:
    """The rightward shift (0..most px) that best lays `before` over `after`."""
    w = before.shape[1]
    errors = [np.abs(before[:, : w - d] - after[:, d:]).mean() for d in range(most + 1)]
    return int(np.argmin(errors))


class SimCase(unittest.TestCase):
    def robolobster(self, **truth) -> SimRobolobster:
        """A SimRobolobster on a VirtualClock whose film moves exactly as commanded."""
        truth.setdefault("mm_per_step", (DEFAULT_MM_PER_STEP, DEFAULT_MM_PER_STEP))
        self.sim = SimRobolobster(VirtualClock(), FilmTruth(**truth))
        self._id = 0
        return self.sim

    def move(self, mm: float) -> float:
        """Move the film `mm` through the protocol and return how far the film truth says it went."""
        before = self.sim.film.film_offset_mm()
        self._id += 1
        reply = self.sim.request(p.Move(id=self._id, mm=mm))
        self.assertIsInstance(reply, p.MotionReply, reply)
        self.sim.run()
        return self.sim.film.film_offset_mm() - before

    def centre_frame(self, n: int) -> None:
        self.sim.film.leading_edge_mm = self.sim.film.frame_centre_mm(n)


class FilmMovesInLiveViewTest(SimCase):
    def test_moving_one_pitch_shifts_the_picture_by_one_pitch(self):
        sim = self.robolobster()
        self.centre_frame(2)
        cam = SimulatedCamera(sim.film_offset_mm, view_mm=(128.0, 48.0))  # 5 px per mm, frames 2 to 4 in view
        self.assertEqual(cam.px_per_mm(), 5.0)
        before = grey(cam.live_view_frame())

        moved = self.move(38.0)
        self.assertAlmostEqual(moved, 38.0, delta=0.05)
        after = grey(cam.live_view_frame())

        # Frame 3, at x = -38 mm before, is in the gate now: the picture moved right by one pitch.
        self.assertEqual(shift_px(before, after, 300), round(moved * 5.0))
        self.assertGreater(np.abs(before - after).mean(), 10.0)  # and it is not the same picture as before
        self.assertAlmostEqual(sim.film.frame_at_gate(), 3.0, places=2)

    def test_gaps_land_where_the_pitch_puts_them(self):
        sim = self.robolobster()
        self.centre_frame(2)
        cam = SimulatedCamera(sim.film_offset_mm)
        first = cam.live_view_frame()
        self.assertEqual(len(gap_centres_mm(cam, first)), 2)
        for got, want in zip(gap_centres_mm(cam, first), (-19.0, 19.0)):
            self.assertAlmostEqual(got, want, delta=0.2)

        self.move(38.0)  # frame 3: the gaps are back where they were, the picture between them is new
        second = cam.live_view_frame()
        for got, want in zip(gap_centres_mm(cam, second), (-19.0, 19.0)):
            self.assertAlmostEqual(got, want, delta=0.2)
        middle = slice(200, 440)
        self.assertGreater(np.abs(grey(first)[:, middle] - grey(second)[:, middle]).mean(), 10.0)

        moved = self.move(10.0)  # part of a frame: the gap 19 mm behind the gate moves 10 mm forward
        self.assertEqual(len(gap_centres_mm(cam, cam.live_view_frame())), 1)
        self.assertAlmostEqual(gap_centres_mm(cam, cam.live_view_frame())[0], -19.0 + moved, delta=0.2)

    def test_a_jammed_film_does_not_move_in_live_view(self):
        sim = self.robolobster()
        self.centre_frame(2)
        cam = SimulatedCamera(sim.film_offset_mm)
        before = cam.live_view_frame()
        sim.film.jammed = True
        self.assertEqual(self.move(38.0), 0.0)  # the device reports done; only the camera can tell
        self.assertEqual(before, cam.live_view_frame())

    def test_the_picture_moves_during_a_move(self):
        sim = self.robolobster()
        self.centre_frame(2)
        cam = SimulatedCamera(sim.film_offset_mm)
        start = cam.live_view_frame()
        self.sim.request(p.Move(id=1, mm=38.0))
        sim.advance(1.0, step_s=1.0)
        self.assertEqual(sim.state, p.State.MOVING)
        self.assertNotEqual(start, cam.live_view_frame())

    def test_the_leader_pushes_frame_one_back(self):
        sim = self.robolobster(leader_mm=70.0)
        self.centre_frame(1)
        self.assertAlmostEqual(sim.film.film_offset_mm(), 70.0 + 19.0)
        cam = SimulatedCamera(sim.film_offset_mm)
        for got, want in zip(gap_centres_mm(cam, cam.live_view_frame()), (-19.0, 19.0)):
            self.assertAlmostEqual(got, want, delta=0.2)  # the 1 mm of base before frame 1, then the leader
        g = grey(cam.live_view_frame())
        self.assertTrue(BRIGHT - 25 < g[g.shape[0] // 2, -5] < BRIGHT)  # the clear leader: light, but not the gate


class EmptyGateTest(SimCase):
    def assert_blank(self, jpeg: bytes) -> None:
        g = grey(jpeg)
        self.assertGreater(g.min(), BRIGHT)
        self.assertLess(g.std(), 1.0)

    def test_no_film_yet(self):
        sim = self.robolobster()
        self.assertFalse(sim.film.in_gate())  # fed 5 mm into the first section, 96.5 mm short of the gate
        self.assert_blank(SimulatedCamera(sim.film_offset_mm).live_view_frame())

    def test_film_run_out(self):
        sim = self.robolobster()
        self.centre_frame(3)
        cam = SimulatedCamera(sim.film_offset_mm)
        sim.film.run_out()
        self.assert_blank(cam.live_view_frame())

    def test_no_film_source(self):
        self.assert_blank(SimulatedCamera().live_view_frame())


class FormatsTest(SimCase):
    def test_35mm_has_8_perforations_per_frame(self):
        sim = self.robolobster()
        self.centre_frame(2)
        cam = SimulatedCamera(sim.film_offset_mm)
        g = grey(cam.live_view_frame())
        h, w = g.shape
        ppm = cam.px_per_mm()
        row = round(h / 2 - (17.5 - 3.0) * h / cam.view_mm[1])  # through the top row of holes
        holes = np.flatnonzero(np.diff((g[row] > BRIGHT).astype(int)) == 1)
        spacing = np.diff(holes) / ppm
        self.assertGreaterEqual(len(holes), 9)
        np.testing.assert_allclose(spacing, 4.75, atol=0.15)

    def test_120_formats_follow_the_film_truths_pitch(self):
        self.assertEqual(format_for_pitch(38.0), FORMAT_35)
        self.assertEqual(format_for_pitch(77.0).name, "120 6×7")
        six = format_for_pitch(60.0)  # a 6×6 camera that spaces its frames tighter than typical
        self.assertEqual((six.name, six.pitch_mm, six.frame_mm[0]), ("120 6×6", 60.0, 56.0))
        self.assertFalse(six.perforations)

        sim = self.robolobster(pitch_mm=77.0, strip_mm=154.0, leader_mm=70.0)
        self.centre_frame(2)
        cam = SimulatedCamera(sim.film_offset_mm)
        self.assertEqual(cam.strip, FilmStrip(format_for_pitch(77.0), 154.0, 70.0))
        self.assertEqual(cam.strip.frames, 2)  # type: ignore[union-attr]
        # Frame 2 is the last: the 7 mm gap from frame 1 is 38.5 mm ahead, and behind it is half a gap of
        # base (x = -35 to -38.5 mm), then the end of the strip.
        gaps = gap_centres_mm(cam, cam.live_view_frame())
        self.assertEqual(len(gaps), 2)
        self.assertAlmostEqual(gaps[0], -36.75, delta=0.3)
        self.assertAlmostEqual(gaps[1], 38.5, delta=0.3)

    def test_strip_frames(self):
        self.assertEqual(FilmStrip().frames, 6)
        self.assertEqual(FilmStrip(strip_mm=36 * 38.0).frames, 36)
        self.assertEqual(FilmStrip(strip_mm=20.0).frames, 0)

    def test_the_strip_follows_the_film_truth(self):
        sim = self.robolobster()
        cam = SimulatedCamera(sim.film_offset_mm)
        sim.film = FilmTruth(pitch_mm=63.0, strip_mm=189.0)  # the next strip, loaded on the same device
        self.assertEqual(cam.strip.format.name, "120 6×6")  # type: ignore[union-attr]
        truth_cam = SimulatedCamera(sim.film.film_offset_mm)
        self.assertEqual(truth_cam.strip, cam.strip)


class ControlsTest(unittest.TestCase):
    def setUp(self):
        self.cam = SimulatedCamera()
        self.addCleanup(self.cam.close)

    def test_every_control_is_reported(self):
        controls = self.cam.get_controls()
        self.assertEqual(list(controls), list(camera.CONTROL_NAMES))
        self.assertTrue(all(c.available and c.writable and c.options for c in controls.values()))
        self.assertTrue(controls[camera.WHITE_BALANCE].live_view_only)
        self.assertTrue(controls[camera.COLOUR_TEMPERATURE].live_view_only)
        self.assertFalse(controls[camera.ISO].live_view_only)

    def test_set_control_is_read_back(self):
        got = self.cam.set_control(camera.SHUTTER, "1/30")
        self.assertEqual(got.value, "1/30")
        self.assertEqual(self.cam.get_controls()[camera.SHUTTER].value, "1/30")

    def test_bad_writes(self):
        with self.assertRaises(KeyError):
            self.cam.set_control("focus", "near")
        with self.assertRaises(camera.ControlRejected):
            self.cam.set_control(camera.ISO, "123")

    def test_an_unavailable_control_is_reported_not_raised(self):
        cam = SimulatedCamera(unavailable=[camera.APERTURE])  # a manual lens
        aperture = cam.get_controls()[camera.APERTURE]
        self.assertFalse(aperture.available)
        self.assertIsNone(aperture.value)
        with self.assertRaisesRegex(camera.ControlRejected, "no aperture"):
            cam.set_control(camera.APERTURE, "f/8")

    def test_white_balance_tints_live_view_only(self):
        self.cam.set_control(camera.WHITE_BALANCE, "Daylight")
        daylight = rgb(self.cam.live_view_frame()).mean(axis=(0, 1))
        self.cam.set_control(camera.WHITE_BALANCE, "Colour temperature")
        self.cam.set_control(camera.COLOUR_TEMPERATURE, "3200")
        tungsten = rgb(self.cam.live_view_frame()).mean(axis=(0, 1))
        self.assertLess(tungsten[0], daylight[0] - 20)  # bluer
        self.assertAlmostEqual(tungsten[2], daylight[2], delta=8)  # blue was already full


class CaptureTest(SimCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="lr-simcam-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_capture_writes_a_dng_the_engine_opens(self):
        sim = self.robolobster()
        self.centre_frame(2)
        cam = SimulatedCamera(sim.film_offset_mm)
        path = cam.capture(self.tmp / "roll", "frame-02")
        self.assertEqual(path, self.tmp / "roll" / "frame-02.DNG")
        self.assertEqual(cam.shots, [simulated.Shot(path, sim.film.frame_centre_mm(2))])

        with rawpy.imread(str(path)) as raw:
            self.assertEqual(raw.raw_image.shape, (2000, 3000))
        picture = support.engine.preview(path, support.engine.Settings(), 600)
        self.assertEqual(picture.shape[:2], (400, 600))
        self.assertGreater(picture.std(), 10)  # a converted picture, not a flat field

    def test_exposure_follows_iso(self):
        cam = SimulatedCamera()
        first = cam.capture(self.tmp, "a")
        cam.set_control(camera.ISO, "200")
        cam.set_control(camera.WHITE_BALANCE, "Tungsten")  # live view only: no effect on the RAW
        second = cam.capture(self.tmp, "b")
        with rawpy.imread(str(first)) as a, rawpy.imread(str(second)) as b:
            black = a.black_level_per_channel[0]
            ratio = (float(b.raw_image.mean()) - black) / (float(a.raw_image.mean()) - black)
            self.assertLess(int(a.raw_image.max()), a.white_level)  # the bare gate at 0.8 of full scale
            self.assertEqual(int(b.raw_image.max()), b.white_level)  # twice that clips
        self.assertGreater(ratio, 1.2)

    def test_jpeg_and_failures(self):
        with self.assertRaises(camera.NotRaw):
            SimulatedCamera(raw=False).capture(self.tmp, "x")
        cam = SimulatedCamera()
        cam.fail_next_capture()
        with self.assertRaises(camera.CaptureFailed):
            cam.capture(self.tmp, "x")
        self.assertTrue(cam.capture(self.tmp, "x").exists())  # only the next one fails
        cam.close()
        with self.assertRaises(camera.CameraUnavailable):
            cam.capture(self.tmp, "y")
        self.assertEqual(list(self.tmp.iterdir()), [self.tmp / "x.DNG"])


class LiveViewThreadTest(unittest.TestCase):
    def test_frames_arrive_as_jpeg_until_stopped(self):
        cam = SimulatedCamera(fps=100.0)
        self.addCleanup(cam.close)
        frames: list[bytes] = []
        three = threading.Event()

        def on_frame(data: bytes) -> None:
            frames.append(data)
            if len(frames) >= 3:
                three.set()

        cam.start_live_view(on_frame)
        self.assertTrue(three.wait(5.0))
        cam.stop_live_view()
        seen = len(frames)
        self.assertTrue(all(f.startswith(b"\xff\xd8") for f in frames))
        threading.Event().wait(0.1)
        self.assertEqual(len(frames), seen)  # none after stop_live_view returned
        cam.stop_live_view()  # harmless twice

    def test_a_body_without_live_view(self):
        cam = SimulatedCamera(live_view=False)
        self.assertFalse(cam.info.can(camera.Capability.LIVE_VIEW))
        with self.assertRaises(camera.LiveViewUnsupported):
            cam.start_live_view(lambda _data: None)

    def test_close_stops_live_view(self):
        cam = SimulatedCamera(fps=100.0)
        got = threading.Event()
        cam.start_live_view(lambda _data: got.set())
        self.assertTrue(got.wait(5.0))
        cam.close()
        self.assertTrue(cam.closed)
        with self.assertRaises(camera.CameraUnavailable):
            cam.get_controls()


class BackendTest(SimCase):
    def setUp(self):
        registry = mock.patch.dict(base._registry, {"simulated": "lobster_roll.camera.simulated"}, clear=True)
        registry.start()
        self.addCleanup(registry.stop)
        self.addCleanup(simulated.BACKEND.attach, None)

    def test_it_implements_the_interfaces(self):
        self.assertIsInstance(simulated.BACKEND, camera.Backend)
        self.assertIsInstance(SimulatedCamera(), camera.Camera)

    def test_selected_by_the_simulate_switch_only(self):
        with mock.patch.dict(os.environ, {SIMULATE_ENV: ""}):
            self.assertEqual(camera.list_cameras(), [])
        with mock.patch.dict(os.environ, {SIMULATE_ENV: "1"}):
            [info] = camera.list_cameras()
            cam = camera.open()
        self.assertEqual(info.model, simulated.MODEL)
        assert isinstance(cam, SimulatedCamera)
        self.assertIsNone(cam.film_offset_mm())  # nothing attached: an empty gate

    def test_attach_a_robolobster(self):
        sim = self.robolobster()
        self.centre_frame(2)
        simulated.BACKEND.attach(sim)
        with mock.patch.dict(os.environ, {SIMULATE_ENV: "1"}):
            cam = camera.open()
        assert isinstance(cam, SimulatedCamera)
        self.assertEqual(cam.film_offset_mm(), sim.film.frame_centre_mm(2))
        self.assertEqual(len(gap_centres_mm(cam, cam.live_view_frame())), 2)

    def test_a_claimed_camera_names_the_app(self):
        simulated.BACKEND.claimed_by = ("Photos",)
        self.addCleanup(setattr, simulated.BACKEND, "claimed_by", None)
        with mock.patch.dict(os.environ, {SIMULATE_ENV: "1"}), self.assertRaises(camera.CameraClaimed) as caught:
            camera.open()
        self.assertEqual(caught.exception.holders, ("Photos",))
        self.assertEqual(str(caught.exception), "Photos is holding the camera. Quit Photos, then click Reconnect.")


if __name__ == "__main__":
    unittest.main()
