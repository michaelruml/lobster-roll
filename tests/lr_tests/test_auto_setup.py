"""Set Up Robolobster (`calibration/auto.py`, phase 09B): the automatic set-up against the simulator's
hidden truth.

The set-up sees only what the app sees: the device's `moved_mm` and live-view frames. The rig streams
live view while the film moves (so a camera with latency shows the move late) and hands the set-up a
frame each 1/24 s after it. The results are checked against `FilmTruth`: each roller's backlash to
±0.05 mm, and the two rollers' film travel for the same move, with the new block, agreeing within 0.2 %
(both est., to be checked on the D810 bench).
"""

import io
import unittest

import numpy as np
from PIL import Image

from lobster_roll.calibration import auto
from lobster_roll.calibration.auto import (
    LOST,
    NO_LIVE_VIEW,
    NO_TEXTURE,
    SLIPPING,
    AutoSetup,
    Phase,
    tail_px,
)
from lobster_roll.calibration.calib_block import CalibBlock
from lobster_roll.calibration.wizard import MIN_BACKLASH_MM, MoveOrder
from lobster_roll.camera.simulated import BLUR_PX, FORMATS, LiveViewEffects, SimulatedCamera
from lobster_roll.device import protocol as p
from lobster_roll.device.clock import VirtualClock
from lobster_roll.sim.robolobster import DEFAULT_MM_PER_STEP, FilmTruth, SimRobolobster

BACKLASH_MM = 0.05  # est.
TRIM = 0.002  # est.
FRAME_S = 1 / 24  # live view's frame interval
# A camera's lens blurs the picture before the sensor samples it (the simulated camera then samples each
# pixel's area): without it the simulator's sharp edges alias, and a reading is off by up to 0.5 px.
LENS = LiveViewEffects(blur_px=BLUR_PX)
FORMAT_35 = next(f for f in FORMATS if f.name == "35 mm")
FORMAT_67 = next(f for f in FORMATS if f.name == "120 6×7")


def strip(fmt=FORMAT_35, frames: int = 6, **truth) -> FilmTruth:
    """A cut strip of `frames` frames, frame 1 centred in the gate (as the user puts it in), on rollers
    off by +2 % and -2 % with backlash 0.3 and 0.7 mm unless given."""
    truth.setdefault("mm_per_step", (DEFAULT_MM_PER_STEP * 1.02, DEFAULT_MM_PER_STEP * 0.98))
    truth.setdefault("backlash_mm", (0.3, 0.7))
    film = FilmTruth(pitch_mm=fmt.pitch_mm, strip_mm=frames * fmt.pitch_mm, format=fmt.name, **truth)
    film.leading_edge_mm = film.frame_centre_mm(1)
    return film


class Rig:
    """A SimRobolobster on a VirtualClock and a simulated camera on it, run like the set-up dialog."""

    def __init__(self, film: FilmTruth, effects: LiveViewEffects | None = None) -> None:
        self.sim = SimRobolobster(VirtualClock(), film)
        self.cam = SimulatedCamera(self.sim.film_offset_mm, effects=effects or LENS)
        self.start_mm = film.leading_edge_mm
        self.orders: list[MoveOrder] = []
        self.looks = 0
        self.live = True  # False: live view is off (frames are None)
        self.before_move = lambda order: None  # a test's hook, called before each move

    @property
    def film(self) -> FilmTruth:
        return self.sim.film

    def move(self, order: MoveOrder) -> float:
        self.before_move(order)
        self.orders.append(order)
        ref = len(self.orders)
        reply = self.sim.request(p.Move(id=ref, mm=order.mm, raw=order.raw))
        assert isinstance(reply, p.MotionReply), reply
        while self.sim.state != p.State.IDLE:  # live view streams while the film moves
            self.sim.advance(FRAME_S, step_s=FRAME_S)
            self.cam._seen_offset(self.cam.effects.latency_s)  # what each streamed frame samples
        done = [e for e in self.sim.drain_events() if isinstance(e, p.DoneEvent) and e.ref == ref]
        assert done, "no done event"
        return done[-1].moved_mm

    def frame(self) -> np.ndarray | None:
        self.looks += 1
        self.sim.advance(FRAME_S, step_s=FRAME_S)
        if not self.live:
            return None
        return np.asarray(Image.open(io.BytesIO(self.cam.live_view_frame())).convert("L"))

    def run(self, setup: AutoSetup) -> AutoSetup:
        while setup.measuring:
            order = setup.next_move
            if order is not None:
                setup.moved(self.move(order))
            else:
                setup.seen(self.frame())
        return setup

    def setup(self, **kwargs) -> AutoSetup:
        return self.run(AutoSetup(CalibBlock.estimate(), **kwargs))


def agreement(film: FilmTruth, block: CalibBlock) -> float:
    """With `block` on the device, the second roller's film travel over the first's for the same move."""
    first = film.mm_per_step[0] / block.mm_per_step[0]
    second = block.trim * film.mm_per_step[1] / block.mm_per_step[1]
    return second / first


class AutoSetupTest(unittest.TestCase):
    def check(self, rig: Rig, setup: AutoSetup, trim: bool = True) -> None:
        self.assertEqual(setup.phase, Phase.RESULT, setup.refusal)
        r = setup.result
        assert r is not None
        truth = rig.film.backlash_mm
        self.assertAlmostEqual(r.backlash_mm[0], truth[0], delta=BACKLASH_MM)
        self.assertAlmostEqual(r.block.backlash_mm, max(truth if trim else truth[:1]), delta=BACKLASH_MM)
        if trim:
            assert r.backlash_mm[1] is not None
            self.assertAlmostEqual(r.backlash_mm[1], truth[1], delta=BACKLASH_MM)
            self.assertAlmostEqual(agreement(rig.film, r.block), 1.0, delta=TRIM)
            self.assertTrue(r.trim_measured)
        self.assertAlmostEqual(rig.film.leading_edge_mm, rig.start_mm, delta=1.0, msg="the film went back")
        CalibBlock.decode(r.encoded)

    def test_a_35mm_strip(self):
        rig = Rig(strip())
        setup = rig.setup()
        self.check(rig, setup)
        r = setup.result
        assert r is not None and r.film_per_mm is not None
        self.assertAlmostEqual(rig.film.mm_per_step[0] / r.block.mm_per_step[0], 1.0, delta=TRIM,
                               msg="the perforations set the absolute scale")
        self.assertAlmostEqual(r.film_per_mm, 1.02, delta=TRIM)
        assert r.view_mm is not None
        self.assertAlmostEqual(r.view_mm, rig.cam.view_mm[0], delta=0.002 * rig.cam.view_mm[0],
                               msg="the film across live view, for the overlay")
        self.assertIn("the two rollers agree to 3.9 %", r.summary)  # 0.98 / 1.02
        self.assertIn("gear play 0.7 mm", r.summary)
        self.assertIn("perforations", r.summary)
        for word in ("motor", "nip", "step"):
            self.assertNotIn(word, r.summary.lower())

    def test_differing_backlash_both_ways(self):
        for backlash in ((0.8, 0.2), (0.05, 0.05)):  # the default strip has (0.3, 0.7)
            with self.subTest(backlash=backlash):
                rig = Rig(strip(backlash_mm=backlash))
                setup = rig.setup()
                self.check(rig, setup)
                r = setup.result
                assert r is not None
                self.assertGreaterEqual(r.block.backlash_mm, MIN_BACKLASH_MM)

    def test_trim_whichever_roller_the_film_follows(self):
        cases = (("upstream", (0.985, 1.015)), ("downstream", (1.02, 0.98)), ("downstream", (0.985, 1.015)))
        for follows, ratios in cases:  # upstream with (1.02, 0.98) is the default strip
            with self.subTest(follows=follows, ratios=ratios):
                rig = Rig(strip(follows=follows, mm_per_step=tuple(DEFAULT_MM_PER_STEP * r for r in ratios)))
                self.check(rig, rig.setup())

    def test_a_120_strip_has_no_absolute_scale(self):
        rig = Rig(strip(FORMAT_67, frames=3))
        setup = rig.setup()
        self.check(rig, setup)
        r = setup.result
        assert r is not None
        self.assertIsNone(r.film_per_mm)
        self.assertEqual(r.block.mm_per_step, CalibBlock.estimate().mm_per_step, "kept: nothing measured it")
        assert r.view_mm is not None                   # in mm asked: the first roller runs 2 % fast
        self.assertAlmostEqual(r.view_mm, rig.cam.view_mm[0] / 1.02, delta=0.002 * rig.cam.view_mm[0])
        self.assertNotIn("perforations", r.summary)

    def test_a_cropped_view_and_film_not_centred(self):
        film = strip()
        film.leading_edge_mm = 40.0  # put in until a frame shows in the gate, not centred
        rig = Rig(film, LiveViewEffects(blur_px=BLUR_PX, crop="perforations"))
        setup = rig.setup()
        self.check(rig, setup)
        assert setup.result is not None
        self.assertIsNone(setup.result.film_per_mm, "no perforations in view")

    def test_an_uncut_roll_leaves_the_trim(self):
        film = strip(FORMAT_67, frames=10, uncut=True)
        rig = Rig(film)
        setup = rig.setup()
        self.check(rig, setup, trim=False)
        r = setup.result
        assert r is not None
        self.assertFalse(r.trim_measured)
        self.assertIsNone(r.backlash_mm[1])
        self.assertEqual(r.block.trim, 1.0)
        self.assertIn("was not measured", r.summary)
        self.assertGreaterEqual(max(o.mm for o in rig.orders), 10.0)

    def test_whole_roll_skips_the_search(self):
        rig = Rig(strip(FORMAT_67, frames=10, uncut=True))
        setup = rig.setup(whole_roll=True)
        self.check(rig, setup, trim=False)
        self.assertLessEqual(len(rig.orders), 8, "one roller's moves and the return: no search")

    def test_a_measured_trim_is_kept_by_a_whole_roll(self):
        rig = Rig(strip(FORMAT_67, frames=10, uncut=True))
        current = CalibBlock(trim=1.03)
        setup = rig.run(AutoSetup(current, whole_roll=True))
        assert setup.result is not None
        self.assertEqual(setup.result.block.trim, current.trim)

    def test_slip_during_a_leg_repeats_it(self):
        rig = Rig(strip())
        raw = []

        def hook(order: MoveOrder) -> None:
            if order.raw:
                raw.append(order)
            rig.film.slip_rate = 0.3 if len(raw) == 1 and order.raw else 0.0  # the first leg B slips

        rig.before_move = hook
        setup = rig.setup()
        self.check(rig, setup)
        self.assertEqual(len(raw), 6, "the first roller's two legs (B, C) ran twice")

    def test_film_that_keeps_slipping_is_refused(self):
        rig = Rig(strip())
        rig.before_move = lambda order: setattr(rig.film, "slip_rate", 0.3 if order.mm < 0 and order.raw else 0.0)
        setup = rig.setup()
        self.assertEqual(setup.phase, Phase.REFUSED)
        self.assertEqual(setup.refusal, SLIPPING)
        self.assertAlmostEqual(setup.travel_mm, 0.0, delta=0.01, msg="the film went back first")

    def test_no_live_view_is_refused_without_moving(self):
        rig = Rig(strip())
        rig.live = False
        setup = rig.setup()
        self.assertEqual((setup.phase, setup.refusal), (Phase.REFUSED, NO_LIVE_VIEW))
        self.assertEqual(setup.refusal,
                         "Live view is needed for set-up. Check the camera is on and in live view, then click Try Again.")
        self.assertEqual(rig.orders, [])
        self.assertIsNone(setup.result)

    def test_an_empty_gate_or_clear_film_is_refused(self):
        empty = FilmTruth()  # at the loading point: the gate is empty
        leader = strip(leader_mm=70.0)
        leader.leading_edge_mm = 40.0  # clear leader fills the gate
        for film in (empty, leader):
            with self.subTest(leading_edge=film.leading_edge_mm):
                rig = Rig(film)
                setup = rig.setup()
                self.assertEqual((setup.phase, setup.refusal), (Phase.REFUSED, NO_TEXTURE))
                self.assertEqual(setup.refusal,
                                 "Put an exposed frame in the gate. Clear film or an empty gate has nothing to measure.")
                self.assertEqual(rig.orders, [])

    def test_live_view_lost_mid_way_returns_the_film_and_try_again_works(self):
        rig = Rig(strip())
        rig.before_move = lambda order: setattr(rig, "live", len(rig.orders) < 4)
        setup = rig.setup()
        self.assertEqual((setup.phase, setup.refusal), (Phase.REFUSED, NO_LIVE_VIEW))
        self.assertAlmostEqual(rig.film.leading_edge_mm, rig.start_mm, delta=1.0)
        rig.before_move = lambda order: None
        rig.live = True
        setup.retry()
        rig.run(setup)
        self.check(rig, setup)

    def test_a_shift_it_cannot_follow_is_refused(self):
        rig = Rig(strip())
        setup = AutoSetup()
        while setup.measuring and setup.phase is not Phase.SEARCH:
            order = setup.next_move
            if order is not None:
                setup.moved(rig.move(order))
            else:
                frame = rig.frame()
                setup.seen(frame if len(rig.orders) < 2 else np.full_like(frame, 128))
        self.assertEqual(setup.refusal, LOST)

    def test_cancel_stops_at_once(self):
        rig = Rig(strip())
        setup = AutoSetup()
        while len(rig.orders) < 3:
            order = setup.next_move
            if order is not None:
                setup.moved(rig.move(order))
            else:
                setup.seen(rig.frame())
        setup.cancel()
        self.assertEqual(setup.phase, Phase.CANCELLED)
        self.assertTrue(setup.finished)
        self.assertFalse(setup.measuring)
        self.assertGreater(setup.travel_mm, 10.0, "how far the film is from where it was put")
        with self.assertRaises(auto.WizardError):
            setup.saved()

    def test_saved_ends_it(self):
        rig = Rig(strip())
        setup = rig.setup(whole_roll=True)
        self.assertEqual(setup.progress, 1.0)
        setup.saved()
        self.assertEqual(setup.phase, Phase.DONE)
        self.assertTrue(setup.finished)

    def test_calls_out_of_turn_are_errors(self):
        setup = AutoSetup()
        self.assertTrue(setup.wants_frame)
        self.assertIsNone(setup.next_move)
        with self.assertRaises(auto.WizardError):
            setup.moved(1.0)
        with self.assertRaises(auto.WizardError):
            setup.retry()


class RealisticLiveViewTest(unittest.TestCase):
    """Noise, blur and latency at their estimates."""

    def test_strips_with_noise_blur_and_latency(self):
        for fmt, frames, seed in ((FORMAT_35, 6, 1), (FORMAT_67, 3, 2)):
            with self.subTest(format=fmt.name):
                rig = Rig(strip(fmt, frames=frames, backlash_mm=(0.6, 0.35)), LiveViewEffects.realistic(seed=seed))
                AutoSetupTest.check(self, rig, rig.setup())  # type: ignore[arg-type]

    def test_latency_cannot_fool_it(self):
        rig = Rig(strip(), LiveViewEffects(latency_s=0.25))
        looks = []

        def hook(order: MoveOrder) -> None:
            looks.append(rig.looks)

        rig.before_move = hook
        setup = rig.setup()
        AutoSetupTest.check(self, rig, setup)  # type: ignore[arg-type]
        per_move = np.diff(looks)
        self.assertGreaterEqual(per_move.min(), 6, "it waited until live view caught up (0.25 s: 6 frames)")


class TailTest(unittest.TestCase):
    def frame(self, tail_at_mm: float | None) -> tuple[np.ndarray, float]:
        film = strip()
        cam = SimulatedCamera(film.film_offset_mm, effects=LiveViewEffects(noise=0.01, blur_px=0.7))
        if tail_at_mm is not None:
            film.leading_edge_mm = tail_at_mm + film.length_mm
        img = np.asarray(Image.open(io.BytesIO(cam.live_view_frame())).convert("L"))
        return img, cam.px_per_mm()

    def test_film_filling_the_view(self):
        img, _ = self.frame(None)
        self.assertEqual(tail_px(img), 0)

    def test_the_tail_in_view(self):
        for at in (-20.0, -5.0, 10.0):
            with self.subTest(at=at):
                img, ppm = self.frame(at)
                self.assertAlmostEqual(tail_px(img) or 0, img.shape[1] / 2 + at * ppm, delta=2)

    def test_an_empty_gate(self):
        img, _ = self.frame(40.0)
        self.assertEqual(tail_px(img), img.shape[1])
        self.assertIsNone(tail_px(None))


if __name__ == "__main__":
    unittest.main()
