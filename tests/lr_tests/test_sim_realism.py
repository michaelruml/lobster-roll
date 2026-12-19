"""Simulator realism for calibration (phase 09B): live-view latency, noise, blur and cropped views; uneven
and drifting frame spacing; the control port's `load` options; and `SimulatedPerson`.

The simulated Robolobster runs on a VirtualClock (no threads) except where the control port is tested
over TCP. Every effect is off unless asked for, so the simulator's earlier behaviour is unchanged.
"""

import io
import unittest

import numpy as np
from PIL import Image

from lobster_roll.advance.strip import frame_centre_mm, frame_spacing_mm, frames_length_mm, frames_on_strip
from lobster_roll.calibration.check import frame_offset_mm
from lobster_roll.calibration.shift import shift_px
from lobster_roll.camera import simulated
from lobster_roll.camera.simulated import (
    FORMATS,
    FilmStrip,
    LiveViewEffects,
    SimulatedBackend,
    SimulatedCamera,
    crop_view_mm,
)
from lobster_roll.device import protocol as p
from lobster_roll.device.clock import VirtualClock
from lobster_roll.sim import control
from lobster_roll.sim.control import ControlError, ControlHandler, film_to_load
from lobster_roll.sim.robolobster import DEFAULT_MM_PER_STEP, FilmTruth, SimRobolobster
from lr_tests.centring import ACCEPT_MM, FINE_MM, SimulatedPerson
from lr_tests.test_sim_control import ControlTestCase
from lr_tests.test_simulated_camera import BRIGHT, gap_centres_mm, grey

FORMAT_67 = next(f for f in FORMATS if f.name == "120 6×7")
PITCHES = (38.0, 40.0, 37.5, 39.0, 38.5)  # an uneven 35 mm strip: frame 1 to 2 is 38 mm, 2 to 3 is 40 mm ...


def exact(**truth) -> FilmTruth:
    """Film on rollers with no calibration error: it moves exactly as commanded (backlash as given)."""
    truth.setdefault("mm_per_step", (DEFAULT_MM_PER_STEP, DEFAULT_MM_PER_STEP))
    return FilmTruth(**truth)


def seen_offset(cam: SimulatedCamera) -> float:
    """The nearest 35 mm frame's offset from the centre, as calibration's check reads it in live view."""
    mm = frame_offset_mm(grey(cam.live_view_frame()), 36.0)
    assert mm is not None, "no whole frame in live view"
    return mm


class Rig:
    """A SimRobolobster on a VirtualClock, moved through the protocol."""

    def __init__(self, film: FilmTruth) -> None:
        self.sim = SimRobolobster(VirtualClock(), film)
        self._id = 0

    def move(self, mm: float) -> None:
        self._id += 1
        reply = self.sim.request(p.Move(id=self._id, mm=round(mm, 4)))
        assert isinstance(reply, p.MotionReply), reply
        self.sim.run()

    def centre(self, n: int, off_mm: float = 0.0) -> None:
        """Put frame n `off_mm` forward of the gate centre, by hand."""
        self.sim.film.leading_edge_mm = self.sim.film.frame_centre_mm(n) + off_mm


# --- Live view -------------------------------------------------------------------------------------


class LatencyTest(unittest.TestCase):
    def test_live_view_shows_the_film_as_it_was_the_latency_ago(self):
        rig = Rig(exact())
        rig.centre(2)
        now = SimulatedCamera(rig.sim.film_offset_mm)
        late = SimulatedCamera(rig.sim.film_offset_mm, effects=LiveViewEffects(latency_s=0.1))
        rig.sim.request(p.Move(id=1, mm=5.0))
        step, lag = 0.025, 4  # 0.1 s is 4 steps of the clock
        shown, behind = [], 0
        for i in range(80):  # 2 s: the move (about 1.2 s) and well past it
            shown.append(now.live_view_frame())
            frame = late.live_view_frame()
            self.assertEqual(frame, shown[max(0, i - lag)], f"step {i}")
            behind += frame != shown[i]
            rig.sim.advance(step, step_s=step)
        self.assertEqual(rig.sim.state, p.State.IDLE)
        self.assertGreater(behind, 20, "while the film moved, live view ran behind it")
        self.assertEqual(late.live_view_frame(), now.live_view_frame(), "and caught up once it stopped")

    def test_without_latency_live_view_is_the_film_now(self):
        rig = Rig(exact())
        rig.centre(2)
        cam = SimulatedCamera(rig.sim.film_offset_mm)
        before = cam.live_view_frame()
        rig.move(5.0)
        self.assertNotEqual(cam.live_view_frame(), before)


class NoiseAndBlurTest(unittest.TestCase):
    def setUp(self):
        self.rig = Rig(exact())
        self.rig.centre(2)

    def camera(self, **effects) -> SimulatedCamera:
        return SimulatedCamera(self.rig.sim.film_offset_mm, effects=LiveViewEffects(**effects))

    def test_off_by_default_every_frame_is_the_same(self):
        cam = SimulatedCamera(self.rig.sim.film_offset_mm)
        self.assertTrue(cam.effects.off)
        self.assertEqual(cam.live_view_frame(), cam.live_view_frame())
        self.assertEqual(cam.live_view_frame(), self.camera().live_view_frame())

    def test_noise_differs_frame_to_frame_and_averages_out(self):
        clean = grey(self.camera().live_view_frame())
        cam = self.camera(noise=0.02, seed=3)
        a, b = grey(cam.live_view_frame()), grey(cam.live_view_frame())
        self.assertGreater(np.std(a - b), 3.0)  # 2 % of 255 in each frame
        self.assertLess(abs(np.mean(a - clean)), 1.0)
        self.assertEqual(self.camera(noise=0.02, seed=3).live_view_frame(), self.camera(noise=0.02, seed=3).live_view_frame(),
                         "the seed picks the noise")

    def test_blur_softens_edges(self):
        sharp = grey(self.camera().live_view_frame())
        soft = grey(self.camera(blur_px=1.5).live_view_frame())
        self.assertLess(np.abs(np.diff(soft, axis=1)).max(), 0.7 * np.abs(np.diff(sharp, axis=1)).max())
        self.assertLess(abs(soft.mean() - sharp.mean()), 1.0)

    def test_blur_is_the_lens_so_each_pixel_is_sampled_over_its_area(self):
        """With blur on, the view is sampled over each pixel's area along the film: a move of a fraction of
        a pixel reads as one (no aliasing of sharp edges), as `calibration/auto.py` needs."""
        def frame(cam: SimulatedCamera) -> np.ndarray:
            return np.asarray(Image.open(io.BytesIO(cam.live_view_frame())).convert("L"))

        cam = self.camera(blur_px=simulated.BLUR_PX)
        ppm, errors = cam.px_per_mm(), []
        for start in (0.0, 1.37, 4.2):
            for d_px in (66.3, 100.5, 150.7, 224.4):
                self.rig.centre(2, start)
                before = frame(cam)
                self.rig.centre(2, start + d_px / ppm)
                s = shift_px(before, frame(cam))
                assert s is not None
                errors.append(s.px - d_px)
        self.assertLess(max(abs(e) for e in errors), 0.1)  # point-sampled: up to about 0.2 px

    def test_realistic_takes_the_estimates(self):
        e = LiveViewEffects.realistic()
        self.assertEqual((e.latency_s, e.noise, e.blur_px, e.crop), (0.1, 0.01, 0.7, None))
        self.assertFalse(e.off)


class CropTest(unittest.TestCase):
    def frame(self, fmt_name: str, crop: str | None) -> tuple[SimulatedCamera, np.ndarray]:
        film = film_to_load(exact(), format=fmt_name)
        rig = Rig(film)
        rig.centre(2)  # film on both sides of the frame: no bare gate beyond the strip's end
        cam = SimulatedCamera(rig.sim.film_offset_mm, effects=LiveViewEffects(crop=crop))
        return cam, grey(cam.live_view_frame())

    def test_perforations_crop_leaves_out_the_perforations(self):
        cam, g = self.frame("35 mm", None)
        self.assertGreater(g.max(), BRIGHT, "the default view shows the lit perforations")
        cam, g = self.frame("35 mm", "perforations")
        self.assertEqual(cam.view_mm, (39.0, 26.0))
        self.assertLess(g.max(), BRIGHT - 10, "no perforation, no film edge, no bare gate")
        self.assertAlmostEqual(g.shape[1] / g.shape[0], 1.5, delta=0.01)

    def test_edges_crop_leaves_out_both_film_edges(self):
        for name in ("35 mm", "120 6×7"):
            cam, g = self.frame(name, "edges")
            fmt = next(f for f in FORMATS if f.name == name)
            self.assertEqual(cam.view_mm[1], fmt.width_mm - 2.0)
            self.assertLess(g[0].mean(), BRIGHT - 10, f"{name}: the top row is film, not the gate")
            self.assertLess(g[-1].mean(), BRIGHT - 10, f"{name}: so is the bottom row")
        cam, g = self.frame("35 mm", "edges")
        self.assertGreater(g.max(), BRIGHT, "35 mm: the perforations are still in view")

    def test_120_crops_keep_a_whole_frame_in_view(self):
        for crop in ("perforations", "edges"):
            along, across = crop_view_mm(FORMAT_67, crop)
            self.assertGreaterEqual(along, FORMAT_67.frame_mm[0] + 2.0)
            self.assertLess(across, FORMAT_67.width_mm)

    def test_an_explicit_view_wins(self):
        rig = Rig(exact())
        cam = SimulatedCamera(rig.sim.film_offset_mm, view_mm=(60.0, 40.0), effects=LiveViewEffects(crop="edges"))
        self.assertEqual(cam.view_mm, (60.0, 40.0))


# --- Frame spacing ---------------------------------------------------------------------------------


class UnevenSpacingTest(unittest.TestCase):
    def test_the_arithmetic(self):
        self.assertEqual([frame_centre_mm(n, 38.0) for n in (1, 2, 6)], [19.0, 57.0, 209.0])
        self.assertEqual([frame_centre_mm(n, 38.0, PITCHES) for n in range(1, 7)], [19.0, 57.0, 97.0, 134.5, 173.5, 212.0])
        self.assertEqual(frame_spacing_mm(6, 38.0, PITCHES), 38.0, "past the list: the pitch")
        self.assertEqual(frames_length_mm(6, 38.0), 228.0)
        self.assertEqual(frames_length_mm(6, 38.0, PITCHES), 231.0)
        self.assertEqual(frames_on_strip(228.0, 38.0), 6)
        self.assertEqual(frames_on_strip(228.0, 38.0, PITCHES), 5)
        # Spool drift on 6×7: 77 mm, then 0.5 mm more every frame.
        for n in (1, 2, 5, 10):
            self.assertAlmostEqual(frame_centre_mm(n, 77.0, drift_mm=0.5), 77.0 * (n - 0.5) + 0.25 * (n - 1) * (n - 2))

    def test_uneven_frames_sit_where_their_pitches_put_them(self):
        rig = Rig(exact(strip_mm=240.0, frame_pitches=PITCHES))
        film = rig.sim.film
        self.assertEqual(film.frames, 6)
        cam = SimulatedCamera(rig.sim.film_offset_mm)
        self.assertEqual(cam.strip.frames if cam.strip else None, 6)
        for n in range(2, 6):
            rig.centre(n)
            self.assertAlmostEqual(film.frame_at_gate(), n)
            self.assertEqual(film.nearest_frame(), (n, 0.0))
            gaps = gap_centres_mm(cam, cam.live_view_frame())
            want = (-film.spacing_mm(n) / 2, film.spacing_mm(n - 1) / 2)  # the next frame is behind (-x)
            self.assertEqual(len(gaps), 2, f"frame {n}: {gaps}")
            for got, w in zip(gaps, want):
                self.assertAlmostEqual(got, w, delta=0.2, msg=f"frame {n}")
            self.assertAlmostEqual(seen_offset(cam), 0.0, delta=0.15)

    def test_moving_by_each_pitch_centres_each_frame(self):
        rig = Rig(exact(strip_mm=240.0, frame_pitches=PITCHES, backlash_mm=(0.0, 0.0)))
        rig.centre(1)
        for n in range(2, 6):
            rig.move(rig.sim.film.spacing_mm(n - 1))
            k, off = rig.sim.film.nearest_frame()
            self.assertEqual(k, n)
            # Exact rollers; only the second section's lead (0.3 %, `lead_pct`) shows once it alone holds the film.
            self.assertAlmostEqual(off, 0.0, delta=0.005 * rig.sim.film.spacing_mm(n - 1))

    def test_a_drifting_roll_puts_every_frame_where_the_drift_does(self):
        film = film_to_load(exact(), format="120 6×7", uncut=True, frames=10, pitch_drift_mm_per_frame=0.5)
        self.assertEqual(film.frames, 10, "the roll is long enough for all its frames")
        self.assertAlmostEqual(film.strip_mm, 749.5 + (77.0 + 4.5) / 2)
        rig = Rig(film)
        cam = SimulatedCamera(rig.sim.film_offset_mm, view_mm=(110.0, 110.0 / 1.5))
        for n in (2, 9):
            rig.centre(n)
            self.assertAlmostEqual(film.frame_at_gate(), n)
            gaps = gap_centres_mm(cam, cam.live_view_frame())
            want = (-(77.0 + 0.5 * (n - 1)) / 2, (77.0 + 0.5 * (n - 2)) / 2)
            self.assertEqual(len(gaps), 2, f"frame {n}: {gaps}")
            for got, w in zip(gaps, want):
                self.assertAlmostEqual(got, w, delta=0.2, msg=f"frame {n}")

    def test_the_sign_of_a_frame_offset_matches_live_view(self):
        rig = Rig(exact(strip_mm=240.0, frame_pitches=PITCHES))
        rig.centre(3, off_mm=+3.0)
        self.assertAlmostEqual(rig.sim.film.frame_offset_mm(3), 3.0)
        self.assertEqual(rig.sim.film.nearest_frame()[0], 3)
        cam = SimulatedCamera(rig.sim.film_offset_mm)
        self.assertAlmostEqual(seen_offset(cam), 3.0, delta=0.15)

    def test_a_power_cycle_keeps_the_spacing(self):
        sim = SimRobolobster(VirtualClock(), exact(strip_mm=240.0, frame_pitches=PITCHES, pitch_drift_mm_per_frame=0.2))
        sim.camera_options = {"noise": 0.01}
        sim.power_cycle()
        self.assertEqual((sim.film.frame_pitches, sim.film.pitch_drift_mm_per_frame), (PITCHES, 0.2))
        self.assertEqual(sim.camera_options, {"noise": 0.01})


# --- The control port ------------------------------------------------------------------------------

OPTIONS = {"camera": {"latency_s": True, "noise": 0.02, "crop": "perforations", "seed": 4}}


class LoadOptionsCases(unittest.TestCase):
    """The same checks in process (`ControlHandler`) and over TCP (`ControlClient` on a SimServer)."""

    def setUp(self) -> None:
        if type(self) is LoadOptionsCases:
            self.skipTest("the cases run in LoadInProcessTest and LoadOverTcpTest")

    def load(self, **params) -> dict:
        raise NotImplementedError

    def load_truth(self) -> dict:
        raise NotImplementedError

    def camera(self) -> SimulatedCamera:
        raise NotImplementedError

    def test_load_takes_drift_and_camera_options(self):
        t = self.load(format="120 6×7", uncut=True, frames=10, pitch_drift_mm_per_frame=0.5, **OPTIONS)
        self.assertEqual(t["film"]["pitch_drift_mm_per_frame"], 0.5)
        self.assertEqual(t["film"]["frames"], 10)
        self.assertEqual(t["camera"], {"latency_s": 0.1, "noise": 0.02, "crop": "perforations", "seed": 4})
        cam = self.camera()
        self.assertEqual(cam.effects, LiveViewEffects(latency_s=0.1, noise=0.02, crop="perforations", seed=4))
        self.assertEqual(cam.view_mm, crop_view_mm(FORMAT_67, "perforations"))
        strip = cam.strip
        assert strip is not None
        self.assertEqual(strip.pitch_drift_mm_per_frame, 0.5)

    def test_load_takes_frame_pitches(self):
        t = self.load(format="35 mm", length_mm=240.0, frame_pitches=list(PITCHES))
        self.assertEqual(t["film"]["frame_pitches"], list(PITCHES))
        self.assertEqual(t["film"]["frames"], 6)
        self.assertEqual(t["camera"], {}, "no camera options: none")
        strip = self.camera().strip
        assert strip is not None
        self.assertEqual(strip.frame_pitches, PITCHES)

    def test_a_load_without_camera_options_turns_them_off(self):
        self.load(format="35 mm", **OPTIONS)
        self.assertEqual(self.load(format="35 mm")["camera"], {})
        self.assertTrue(self.camera().effects.off)

    def test_bad_options_are_refused_and_change_nothing(self):
        self.load(format="35 mm", camera={"noise": 0.01})
        for bad in ({"camera": {"crop": "sides"}}, {"camera": {"noise": -1}}, {"camera": {"latency_s": "fast"}},
                    {"camera": {"exposure": 1}}, {"camera": "realistic"}, {"frame_pitches": "38"},
                    {"frame_pitches": [38.0, 5.0]}, {"pitch_drift_mm_per_frame": 9.0},
                    {"pitch_drift_mm_per_frame": "a lot"}):
            with self.subTest(bad=bad), self.assertRaises(ControlError):
                self.load(format="120 6×6", **bad)
        t = self.load_truth()
        self.assertEqual((t["film"]["format"], t["camera"]), ("35 mm", {"noise": 0.01}))

    def test_defaults_are_unchanged(self):
        t = self.load(format="35 mm")
        self.assertEqual((t["film"]["frame_pitches"], t["film"]["pitch_drift_mm_per_frame"]), ([], 0.0))
        self.assertEqual(t["film"]["frames"], 6)
        self.assertEqual(t["camera"], {})
        cam = self.camera()
        self.assertTrue(cam.effects.off)
        self.assertEqual(cam.view_mm, (48.0, 32.0))


class LoadInProcessTest(LoadOptionsCases):
    def setUp(self):
        self.sim = SimRobolobster(VirtualClock())
        self.handler = ControlHandler(self.sim)

    def load(self, **params):
        return self.handler.request("load", **params)["truth"]

    def load_truth(self):
        return self.handler.truth()

    def camera(self) -> SimulatedCamera:
        backend = SimulatedBackend()
        backend.attach(self.sim)
        return backend.open(backend.info())


class LoadOverTcpTest(LoadOptionsCases, ControlTestCase):
    def setUp(self):
        server = self.server()
        self.client = self.control(server)
        self.backend = SimulatedBackend()
        self.assertIsNotNone(control.attach_camera(server.url, self.backend))
        self.addCleanup(control.attach_camera, "socket://127.0.0.1:1", SimulatedBackend())  # closes it

    def load(self, **params):
        fmt = params.pop("format")
        return self.client.load(fmt, **params)

    def load_truth(self):
        return self.client.truth()

    def camera(self) -> SimulatedCamera:
        assert control._attached is not None
        control._attached._effects = None  # the effects are read at most twice a second: read them now
        return self.backend.open(self.backend.info())


class EffectsOptionsTest(unittest.TestCase):
    def test_round_trip_and_true_takes_the_estimate(self):
        e = LiveViewEffects.from_options({"latency_s": True, "noise": True, "blur_px": True, "crop": "edges"})
        self.assertEqual(e, LiveViewEffects.realistic("edges"))
        self.assertEqual(LiveViewEffects.from_options(e.to_options()), e)
        self.assertEqual(LiveViewEffects().to_options(), {})
        self.assertEqual(LiveViewEffects.from_options(None), LiveViewEffects())
        self.assertEqual(LiveViewEffects.from_options({"latency_s": False}), LiveViewEffects())

    def test_the_strip_reads_spacing_from_a_truth_dict(self):
        film = control.truth(SimRobolobster(VirtualClock(), exact(frame_pitches=PITCHES)))["film"]
        strip = FilmStrip.from_truth(type("T", (), film))
        self.assertEqual(strip.frame_pitches, PITCHES)
        self.assertIs(simulated.FilmStrip, FilmStrip)


# --- SimulatedPerson -------------------------------------------------------------------------------


class SimulatedPersonTest(unittest.TestCase):
    def test_moves_bring_the_frame_to_the_aim(self):
        person = SimulatedPerson(sigma_mm=0.0)
        for offset in (23.47, -3.2, 0.6, 0.004, -77.0):
            moves = person.moves(offset)
            self.assertAlmostEqual(offset + sum(moves), 0.0, delta=FINE_MM / 2 + 1e-9, msg=str(offset))
            self.assertTrue(all(abs(m) in (10.0, 1.0, FINE_MM) for m in moves))
        self.assertEqual(person.moves(0.003), [], "it already looks centred")
        self.assertEqual(person.moves(23.47)[:2], [-10.0, -10.0], "Shift+arrow while far off")

    def test_centres_a_frame_on_the_simulator_within_the_error(self):
        rig = Rig(FilmTruth())  # rollers 2 % off and with backlash, as the default device
        person = SimulatedPerson(sigma_mm=0.2, seed=7)
        errors = []
        for n, off in ((2, 3.3), (3, -6.1), (4, 0.7), (5, -14.0), (4, 2.2), (3, -0.4)):
            rig.centre(n, off)
            left = person.centre(lambda: rig.sim.film.nearest_frame()[1], rig.move)
            self.assertEqual(rig.sim.film.nearest_frame()[0], n)
            assert person.aim_mm is not None
            self.assertAlmostEqual(left, person.aim_mm, delta=ACCEPT_MM)
            errors.append(left)
        self.assertLessEqual(max(abs(e) for e in errors), 0.2 + ACCEPT_MM)
        self.assertGreater(max(abs(e) for e in errors), 0.01, "a person is not exact")

    def test_errors_are_seeded_and_within_sigma(self):
        def aims(seed: int) -> list[float]:
            person = SimulatedPerson(sigma_mm=0.2, seed=seed)
            return [person.new_frame() for _ in range(200)]

        self.assertEqual(aims(1), aims(1))
        self.assertNotEqual(aims(1), aims(2))
        a = aims(1)
        self.assertLessEqual(max(map(abs, a)), 0.2)
        self.assertAlmostEqual(float(np.std(a)), 0.09, delta=0.03)  # about sigma / 2, cut off at sigma


if __name__ == "__main__":
    unittest.main()
