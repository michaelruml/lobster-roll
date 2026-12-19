"""The image-shift estimator (`calibration/shift.py`, phase 09B): how far the picture moved between two
live-view frames, whether the gate has enough in it to tell, and the 35 mm perforation spacing in pixels.

Synthetic textures are a function of position, so a fractional shift is exact (no resampling). The
simulated camera's frames are rendered at the film offset, so a move of d mm is d × `px_per_mm()` px.
The tolerances (±0.1 px clean, ±0.2 px with live-view noise and blur, ±0.1 px on the perforation
period) are estimates, to be checked on the D810 bench.
"""

import io
import unittest

import numpy as np
from PIL import Image

from lobster_roll.calibration import shift
from lobster_roll.calibration.shift import PERFORATION_PITCH_MM, Shift, perforation_period_px, shift_px, texture_ok
from lobster_roll.camera.simulated import BLUR_PX, FORMATS, NOISE, LiveViewEffects, SimulatedCamera
from lobster_roll.device import protocol as p
from lobster_roll.device.clock import VirtualClock
from lobster_roll.sim.robolobster import DEFAULT_MM_PER_STEP, FilmTruth, SimRobolobster

CLEAN_PX = 0.1  # est.
NOISY_PX = 0.2  # est.
PERIOD_PX = 0.1  # est.


def texture(shape: tuple[int, int], dx: float = 0.0, dy: float = 0.0, seed: int = 0) -> np.ndarray:
    """A detailed picture (0..1) moved `dx` px right and `dy` px down: random waves and soft discs, as a
    function of position."""
    rng = np.random.default_rng(seed)
    h, w = shape
    y, x = np.mgrid[0:h, 0:w].astype(np.float64)
    x, y = x - dx, y - dy
    out = np.zeros(shape)
    for _ in range(40):
        fx, fy = rng.uniform(-0.12, 0.12, 2)
        out += rng.uniform(0.2, 1.0) * np.sin(2 * np.pi * (fx * x + fy * y) + rng.uniform(0, 2 * np.pi))
    for _ in range(25):
        cx, cy, r = rng.uniform(0, w), rng.uniform(0, h), rng.uniform(5, 30)
        out += rng.uniform(-3, 3) * np.exp(-((x - cx) ** 2 + (y - cy) ** 2) / (2 * r * r))
    return (out - out.min()) / (out.max() - out.min())


def noisy(crop: str | None = None, seed: int = 0) -> LiveViewEffects:
    """Task 1's estimated live-view noise and blur, with no latency."""
    return LiveViewEffects(noise=NOISE, blur_px=BLUR_PX, crop=crop, seed=seed)


def live(cam: SimulatedCamera) -> np.ndarray:
    """One live-view frame, decoded as the app gets it: grey levels 0..255 (uint8)."""
    return np.asarray(Image.open(io.BytesIO(cam.live_view_frame())).convert("L"))


def rig(fmt_name: str = "35 mm", **truth) -> SimRobolobster:
    """A simulated Robolobster on a VirtualClock, its film moving exactly as commanded, frame 2 near
    the gate centre."""
    fmt = next(f for f in FORMATS if f.name == fmt_name)
    truth.setdefault("mm_per_step", (DEFAULT_MM_PER_STEP, DEFAULT_MM_PER_STEP))
    film = FilmTruth(pitch_mm=fmt.pitch_mm, strip_mm=6 * fmt.pitch_mm, format=fmt_name, **truth)
    sim = SimRobolobster(VirtualClock(), film)
    sim.film.leading_edge_mm = sim.film.frame_centre_mm(2) + 0.3
    return sim


class SyntheticShiftTest(unittest.TestCase):
    SHAPE = (240, 360)

    def test_fractional_shifts_along_the_film(self):
        before = texture(self.SHAPE)
        for dx in (0.0, 0.1, 0.25, 0.5, 1.37, -2.73, 7.9, 20.45, -33.1):
            with self.subTest(dx=dx):
                s = shift_px(before, texture(self.SHAPE, dx=dx))
                assert s is not None
                self.assertAlmostEqual(s.px, dx, delta=CLEAN_PX)
                self.assertGreater(s.confidence, 0.5)  # a smooth picture: a broader peak than live view's

    def test_across_the_film(self):
        before = texture(self.SHAPE, seed=4)
        for dy in (0.4, -3.65, 12.2):
            with self.subTest(dy=dy):
                s = shift_px(before, texture(self.SHAPE, dy=dy, seed=4), axis="across")
                assert s is not None
                self.assertAlmostEqual(s.px, dy, delta=CLEAN_PX)

    def test_a_move_across_does_not_read_as_a_move_along(self):
        s = shift_px(texture(self.SHAPE, seed=5), texture(self.SHAPE, dx=3.3, dy=1.6, seed=5))
        assert s is not None
        self.assertAlmostEqual(s.px, 3.3, delta=CLEAN_PX)

    def test_integer_and_float_images_alike(self):
        a, b = texture(self.SHAPE, seed=2), texture(self.SHAPE, dx=4.6, seed=2)
        to_bytes = lambda t: (t * 255 + 0.5).astype(np.uint8)  # noqa: E731
        rgb = lambda t: np.repeat(to_bytes(t)[..., None], 3, axis=2)  # noqa: E731
        for before, after in ((a, b), (to_bytes(a), to_bytes(b)), (rgb(a), rgb(b))):
            s = shift_px(before, after)
            assert s is not None
            self.assertAlmostEqual(s.px, 4.6, delta=CLEAN_PX)

    def test_qimage(self):
        from PySide6.QtGui import QImage

        def qimage(t: np.ndarray) -> QImage:
            data = np.ascontiguousarray((t * 255 + 0.5).astype(np.uint8))
            h, w = data.shape
            return QImage(data.tobytes(), w, h, w, QImage.Format.Format_Grayscale8).copy()

        s = shift_px(qimage(texture(self.SHAPE, seed=6)), qimage(texture(self.SHAPE, dx=-6.2, seed=6)))
        assert s is not None
        self.assertAlmostEqual(s.px, -6.2, delta=CLEAN_PX)

    def test_nothing_to_compare(self):
        a = texture(self.SHAPE)
        self.assertIsNone(shift_px(None, a))
        self.assertIsNone(shift_px(a, None))
        self.assertIsNone(shift_px(a, texture((200, 300))), "live view restarted at another size")
        with self.assertRaises(ValueError):
            shift_px(a, a, axis="diagonal")

    def test_an_even_picture_has_no_confidence(self):
        rng = np.random.default_rng(1)
        flat = lambda: np.clip(0.8 + rng.normal(0, 0.01, self.SHAPE), 0, 1)  # noqa: E731
        s = shift_px(flat(), flat())
        assert s is not None
        self.assertLess(s.confidence, 0.2)
        self.assertEqual(shift_px(np.full(self.SHAPE, 0.5), np.full(self.SHAPE, 0.5)), Shift(0.0, 0.0))


class SimulatedLiveViewShiftTest(unittest.TestCase):
    """Moves read from the simulated camera's live view: frame content, gaps and perforations."""

    MOVES_MM = (0.05, 0.5, 2.0, -2.0, 2.37, 5.0, -5.0)

    def check(self, fmt_name: str, effects: LiveViewEffects, tolerance: float) -> None:
        sim = rig(fmt_name)
        cam = SimulatedCamera(sim.film_offset_mm, effects=effects)
        start = sim.film.leading_edge_mm
        before = live(cam)
        for mm in self.MOVES_MM:
            with self.subTest(fmt=fmt_name, crop=effects.crop, noise=effects.noise, mm=mm):
                sim.film.leading_edge_mm = start + mm
                s = shift_px(before, live(cam))
                assert s is not None
                self.assertAlmostEqual(s.px, mm * cam.px_per_mm(), delta=tolerance)
                self.assertGreater(s.confidence, 0.8)

    def test_clean_live_view(self):
        for fmt in ("35 mm", "120 6×4.5", "120 6×7"):
            self.check(fmt, LiveViewEffects(), CLEAN_PX)

    def test_noise_and_blur(self):
        for fmt in ("35 mm", "120 6×6", "120 6×9"):
            for crop in (None, "perforations", "edges"):
                self.check(fmt, noisy(crop=crop, seed=7), NOISY_PX)

    def test_with_latency_a_frame_newer_than_the_move_shows_all_of_it(self):
        sim = rig()
        cam = SimulatedCamera(sim.film_offset_mm, effects=LiveViewEffects.realistic(seed=2))
        before = live(cam)
        start = sim.film.film_offset_mm()
        sim.request(p.Move(id=1, mm=2.0))
        step = 0.025
        behind = []  # how far live view ran behind the film while it moved, px
        while sim.state != p.State.IDLE:
            seen = shift_px(before, live(cam))  # live view runs all the time
            assert seen is not None
            behind.append((sim.film.film_offset_mm() - start) * cam.px_per_mm() - seen.px)
            sim.advance(step, step_s=step)
        self.assertGreater(max(behind), 1.0, "while the film moved, live view showed it where it had been")
        moved_px = (sim.film.film_offset_mm() - start) * cam.px_per_mm()
        sim.advance(0.15, step_s=step)  # a frame newer than the move's end by more than the latency
        late = shift_px(before, live(cam))
        assert late is not None
        self.assertAlmostEqual(late.px, moved_px, delta=NOISY_PX)
        self.assertGreater(late.confidence, 0.8)


class TextureTest(unittest.TestCase):
    def frames(self, effects: LiveViewEffects) -> dict[str, np.ndarray]:
        sim = rig(leader_mm=150.0)
        cam = SimulatedCamera(sim.film_offset_mm, effects=effects)
        film = sim.film
        out = {}
        film.leading_edge_mm = film.frame_centre_mm(2)
        out["frame"] = live(cam)
        film.leading_edge_mm = film.frame_centre_mm(2) + film.pitch_mm / 2  # a gap between two frames
        out["gap"] = live(cam)
        film.leading_edge_mm = film.leader_mm / 2  # the leader fills the gate
        out["clear film"] = live(cam)
        film.leading_edge_mm = -500.0  # the film is out of the gate
        out["empty gate"] = live(cam)
        return out

    def test_exposed_film_passes_clear_film_and_an_empty_gate_fail(self):
        for effects in (LiveViewEffects(), noisy(seed=3), LiveViewEffects(noise=0.03, seed=4)):
            frames = self.frames(effects)
            for name, expected in (("frame", True), ("gap", True), ("clear film", False), ("empty gate", False)):
                with self.subTest(noise=effects.noise, image=name):
                    self.assertIs(texture_ok(frames[name]), expected)

    def test_120_frame_and_cropped_views(self):
        for fmt, crop in (("120 6×7", None), ("35 mm", "perforations"), ("120 6×6", "edges")):
            sim = rig(fmt)
            cam = SimulatedCamera(sim.film_offset_mm, effects=noisy(crop=crop, seed=1))
            with self.subTest(fmt=fmt, crop=crop):
                self.assertTrue(texture_ok(live(cam)))

    def test_no_image(self):
        self.assertFalse(texture_ok(None))


class PerforationPeriodTest(unittest.TestCase):
    def period(self, fmt: str, effects: LiveViewEffects) -> tuple[float | None, float]:
        sim = rig(fmt)
        cam = SimulatedCamera(sim.film_offset_mm, effects=effects)
        return perforation_period_px(live(cam)), PERFORATION_PITCH_MM * cam.px_per_mm()

    def test_35mm_perforations_give_the_scale(self):
        for effects in (LiveViewEffects(), noisy(seed=5),
                        noisy(crop="edges", seed=6)):
            with self.subTest(crop=effects.crop, noise=effects.noise):
                found, expected = self.period("35 mm", effects)
                assert found is not None
                self.assertAlmostEqual(found, expected, delta=PERIOD_PX)

    def test_no_perforations_in_view(self):
        cases = (("35 mm", LiveViewEffects(crop="perforations")),
                 ("35 mm", noisy(crop="perforations", seed=1)),
                 ("120 6×7", LiveViewEffects()),
                 ("120 6×4.5", noisy(seed=2)))
        for fmt, effects in cases:
            with self.subTest(fmt=fmt, crop=effects.crop):
                self.assertIsNone(self.period(fmt, effects)[0])

    def test_empty_gate_and_no_image(self):
        sim = rig()
        sim.film.leading_edge_mm = -500.0
        cam = SimulatedCamera(sim.film_offset_mm, effects=noisy(seed=1))
        self.assertIsNone(perforation_period_px(live(cam)))
        self.assertIsNone(perforation_period_px(None))

    def test_constants(self):
        self.assertEqual(shift.PERFORATION_PITCH_MM, 4.75)


if __name__ == "__main__":
    unittest.main()
