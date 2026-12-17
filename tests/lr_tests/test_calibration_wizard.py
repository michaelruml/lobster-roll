"""lobster_roll/calibration/wizard.py: the calibration wizard against the simulator's hidden film truth.

A `Bench` runs every step of the wizard on a SimRobolobster (VirtualClock, no threads): it makes the
moves each step asks for and answers as a user would, reading the film truth (where the leading edge
is) for every mark, distance and position. The tests check what the wizard solves against what the
simulator hides: each section's film mm per step, each gearbox's backlash, slip, and which section
the film follows while both hold it.
"""

import re
import unittest
from collections.abc import Callable

from lobster_roll.calibration.calib_block import CalibBlock
from lobster_roll.calibration.wizard import (
    MIN_BACKLASH_MM,
    CalibrationWizard,
    CalibResult,
    MoveOrder,
    Step,
    StepKey,
    WizardError,
    WizardInputError,
    leg_backlash,
)
from lobster_roll.device import protocol as p
from lobster_roll.device.clock import VirtualClock
from lobster_roll.sim.robolobster import DEFAULT_MM_PER_STEP, FilmTruth, SimRobolobster

FOLLOWS = ("upstream", "downstream")
HOLDERS = {
    StepKey.FIRST_DISTANCE: "first",
    StepKey.FIRST_LOAD: "first",
    StepKey.FIRST_BACK: "first",
    StepKey.FIRST_RETURN: "first",
    StepKey.BOTH_DISTANCE: "both",
    StepKey.SECOND_DISTANCE: "second",
    StepKey.SECOND_LOAD: "second",
    StepKey.SECOND_BACK: "second",
    StepKey.SECOND_RETURN: "second",
}


class Bench:
    """A simulated Robolobster and a user who reads the film truth exactly."""

    def __init__(self, film: FilmTruth, resolution_mm: float = 0.0, **wizard_kwargs):
        self.resolution_mm = resolution_mm  # the user reads to this (0: exactly)
        self.clock = VirtualClock()
        self.sim = SimRobolobster(self.clock, film)
        self.film = film
        self.requests: list[p.Request] = []
        self.steps: list[Step] = []
        self.backlash_settings: list[float] = []  # the device's backlash_mm after every request
        self._id = 0
        self.wizard = CalibrationWizard(
            CalibBlock.decode(str(self.get("calib"))),
            lead_pct=float(self.get("lead_pct")),  # type: ignore[arg-type]
            pretension_mm=float(self.get("pretension_mm")),  # type: ignore[arg-type]
            **wizard_kwargs,
        )

    def req(self, req: p.Request) -> p.Reply:
        self.requests.append(req)
        reply = self.sim.request(req)
        self.backlash_settings.append(float(self.sim.config["backlash_mm"]))  # type: ignore[arg-type]
        return reply

    def take_id(self) -> int:
        self._id += 1
        return self._id

    def get(self, key: str) -> p.ConfigValue:
        reply = self.req(p.ConfigGet(id=self.take_id(), key=key))
        assert isinstance(reply, p.ConfigReply), reply
        return reply.value

    def move(self, order: MoveOrder) -> float:
        reply = self.req(p.Move(id=self.take_id(), mm=order.mm, raw=True if order.raw else None))
        assert isinstance(reply, p.MotionReply), reply
        self.sim.run()
        ends = [e for e in self.sim.drain_events() if isinstance(e, p.DoneEvent | p.StoppedEvent)]
        assert len(ends) == 1 and isinstance(ends[0], p.DoneEvent), ends
        return ends[0].moved_mm

    @property
    def edge(self) -> float:
        return self.film.leading_edge_mm

    def read(self, mm: float) -> float:
        return round(mm / self.resolution_mm) * self.resolution_mm if self.resolution_mm else mm

    def run(
        self,
        strip_mm: float,
        check: bool = False,
        before_moves: Callable[[StepKey], None] | None = None,
        after_moves: Callable[[StepKey], None] | None = None,
        save: bool = True,
    ) -> CalibResult:
        """Run the wizard from the strip length to the saved block."""
        wiz = self.wizard
        mark = 0.0
        while wiz.step.key is not StepKey.RESULT:
            key = wiz.step.key
            if before_moves is not None:
                before_moves(key)
            for order in wiz.pending_moves:
                wiz.moved(self.move(order))
            if after_moves is not None:
                after_moves(key)
            step = wiz.step
            self.steps.append(step)
            if key in HOLDERS:
                assert self.film.holders() == HOLDERS[key], (key, self.film.holders(), self.edge)
                assert self.film.in_gate(), (key, self.edge)
            match key:
                case StepKey.STRIP:
                    wiz.next(strip_mm=strip_mm)
                case StepKey.CHECK_OFFER:
                    wiz.next(check=check)
                case StepKey.FEED:
                    self.film.leading_edge_mm = 0.0  # the user feeds it to the crosshair by hand
                    wiz.next()
                case StepKey.FIRST_MARK | StepKey.SECOND_MARK | StepKey.BOTH_MARK:
                    mark = self.edge
                    wiz.next()
                case StepKey.FIRST_DISTANCE | StepKey.SECOND_DISTANCE | StepKey.BOTH_DISTANCE:
                    wiz.next(measured_mm=self.read(self.edge - mark))
                case _:
                    wiz.next(position_mm=self.read(self.edge))
        result = wiz.result
        assert result is not None
        self.steps.append(wiz.step)
        if save:
            reply = self.req(p.ConfigSet(id=self.take_id(), key="calib", value=result.encoded))
            assert isinstance(reply, p.ConfigReply), reply
            wiz.saved()
            self.steps.append(wiz.step)
        return result


def film(follows: str = "upstream", **kwargs) -> FilmTruth:
    return FilmTruth(follows=follows, **kwargs)  # type: ignore[arg-type]


class DistanceTest(unittest.TestCase):
    def assert_recovered(self, bench: Bench, result: CalibResult) -> None:
        for i in (0, 1):
            self.assertAlmostEqual(result.block.mm_per_step[i] / bench.film.mm_per_step[i], 1.0, delta=0.002)
        self.assertEqual(result.block.trim, 1.0)

    def test_each_section_is_recovered_within_0_2_percent_whichever_section_the_film_follows(self):
        for follows in FOLLOWS:
            for errors in ((1.02, 0.98), (0.98, 1.02), (1.0, 1.0)):
                with self.subTest(follows=follows, errors=errors):
                    truth = (DEFAULT_MM_PER_STEP * errors[0], DEFAULT_MM_PER_STEP * errors[1])
                    bench = Bench(film(follows, mm_per_step=truth))
                    result = bench.run(228.0)
                    self.assert_recovered(bench, result)
                    self.assertAlmostEqual(result.ratio[0], errors[0], delta=0.002)
                    self.assertAlmostEqual(result.quotient, errors[1] / errors[0], delta=0.004)
                    self.assertTrue(bench.sim.calibrated)

    def test_readings_to_0_1_mm_still_recover_each_section_within_0_2_percent(self):
        for follows in FOLLOWS:
            for errors in ((1.02, 0.98), (0.984, 1.016)):
                with self.subTest(follows=follows, errors=errors):
                    truth = (DEFAULT_MM_PER_STEP * errors[0], DEFAULT_MM_PER_STEP * errors[1])
                    bench = Bench(film(follows, mm_per_step=truth, backlash_mm=(0.45, 0.75)), resolution_mm=0.1)
                    result = bench.run(228.0)
                    self.assert_recovered(bench, result)
                    self.assertAlmostEqual(result.block.backlash_mm, 0.75, delta=0.1)

    def test_long_strips_are_placed_for_the_second_half_with_the_film_in_the_gate(self):
        # Up to about 297 mm the hand-over is placed from the first half's value; above, a move through
        # both sections is measured first (without the check's report). Bench asserts the film is in
        # the gate and held by the right section at every measuring step.
        for follows in FOLLOWS:
            for errors in ((1.02, 0.98), (0.98, 1.02)):
                for length, both_run in ((297.0, False), (298.0, True), (330.0, True), (1200.0, True)):
                    with self.subTest(follows=follows, errors=errors, length=length):
                        truth = (DEFAULT_MM_PER_STEP * errors[0], DEFAULT_MM_PER_STEP * errors[1])
                        bench = Bench(film(follows, strip_mm=length, mm_per_step=truth))
                        result = bench.run(length)
                        keys = [s.key for s in bench.steps]
                        self.assertEqual(StepKey.BOTH_DISTANCE in keys, both_run)
                        self.assertEqual(StepKey.CHECK_OFFER in keys, length >= 400.0)
                        self.assertIsNone(result.both_ok)
                        self.assertNotIn("both rollers", result.summary)
                        self.assert_recovered(bench, result)

    def test_after_saving_each_section_moves_the_film_as_asked(self):
        for follows in FOLLOWS:
            with self.subTest(follows=follows):
                bench = Bench(film(follows))
                bench.run(228.0)
                bench.film.leading_edge_mm = 0.0  # held by the first section only
                start = bench.edge
                bench.move(MoveOrder(50.0))
                self.assertAlmostEqual(bench.edge - start, 50.0, delta=0.1)
                bench.film.leading_edge_mm = 240.0  # tail at 12 mm: held by the second only
                start = bench.edge
                moved = bench.move(MoveOrder(50.0))
                # The pulling section still runs lead_pct ahead and starts pretension_mm early (SPEC §8).
                self.assertAlmostEqual(bench.edge - start, moved * 1.003 + 0.1, delta=0.1)

    def test_a_calibrated_device_is_calibrated_again_from_its_own_block(self):
        bench = Bench(film())
        bench.run(228.0)
        bench2 = Bench(bench.film)
        bench2.sim = bench.sim  # the same device, now holding the first result
        bench2.wizard = CalibrationWizard(
            CalibBlock.decode(str(bench.sim.config["calib"])), lead_pct=0.3, pretension_mm=0.1
        )
        result = bench2.run(228.0)
        self.assert_recovered(bench, result)
        self.assertAlmostEqual(result.ratio[0], 1.0, delta=0.002)
        self.assertAlmostEqual(result.ratio[1], 1.0, delta=0.002)

    def test_a_long_strip_is_moved_on_in_moves_the_device_allows(self):
        for follows in FOLLOWS:
            with self.subTest(follows=follows):
                bench = Bench(film(follows, strip_mm=400.0), max_move_mm=100.0)
                seen: list[tuple[MoveOrder, ...]] = []
                result = bench.run(400.0, before_moves=lambda k, b=bench, s=seen: s.append(b.wizard.pending_moves))
                self.assertTrue(any(len(m) > 1 for m in seen))
                self.assertTrue(all(abs(o.mm) <= 100.0 for m in seen for o in m))
                self.assert_recovered(bench, result)

    def test_a_strip_shorter_than_228_mm_is_refused(self):
        wiz = CalibrationWizard()
        for length in (100.0, 203.0, 215.0, 227.9):
            with self.subTest(length=length), self.assertRaises(WizardInputError) as cm:
                wiz.next(strip_mm=length)
            self.assertIn("228 mm", str(cm.exception))
            self.assertIn("leader", str(cm.exception))
            self.assertIs(wiz.step.key, StepKey.STRIP)
        wiz.next(strip_mm=228.0)
        self.assertIs(wiz.step.key, StepKey.FEED)

    def test_a_misread_distance_is_refused_and_can_be_entered_again(self):
        bench = Bench(film())
        wiz = bench.wizard
        wiz.next(strip_mm=228.0)
        wiz.next()
        for order in wiz.pending_moves:
            wiz.moved(bench.move(order))
        wiz.next()
        self.assertIs(wiz.step.key, StepKey.FIRST_DISTANCE)
        with self.assertRaises(WizardError):
            wiz.next(measured_mm=80.0)  # the 80 mm move has not been made yet
        wiz.moved(bench.move(wiz.pending_moves[0]))
        with self.assertRaises(WizardInputError):
            wiz.next(measured_mm=120.0)
        with self.assertRaises(WizardInputError):
            wiz.next()
        self.assertIs(wiz.step.key, StepKey.FIRST_DISTANCE)
        wiz.next(measured_mm=81.6)
        self.assertIs(wiz.step.key, StepKey.FIRST_LOAD)

    def test_35_mm_film_is_offered_perforations(self):
        wiz = CalibrationWizard()
        wiz.next(strip_mm=228.0)
        wiz.next()
        wiz.moved(3.0)
        wiz.next()
        self.assertEqual(wiz.step.fields[0].hint, "17 perforations = 80.75 mm")
        self.assertEqual(CalibrationWizard(perforation_mm=None)._build(StepKey.FIRST_DISTANCE).fields[0].hint, "")


class BacklashTest(unittest.TestCase):
    def test_the_larger_section_value_is_stored(self):
        for follows in FOLLOWS:
            for hidden in ((0.4, 0.9), (0.9, 0.4), (0.3, 0.3)):
                with self.subTest(follows=follows, hidden=hidden):
                    bench = Bench(film(follows, backlash_mm=hidden))
                    result = bench.run(228.0)
                    self.assertAlmostEqual(result.backlash_mm[0], hidden[0], delta=0.02)
                    self.assertAlmostEqual(result.backlash_mm[1], hidden[1], delta=0.02)
                    self.assertAlmostEqual(result.block.backlash_mm, max(hidden), delta=0.02)
                    self.assertAlmostEqual(float(bench.sim.config["backlash_mm"]), max(hidden), delta=0.02)  # type: ignore[arg-type]

    def test_a_reading_only_at_the_end_of_the_back_and_forth_gives_zero(self):
        bench = Bench(film(backlash_mm=(0.7, 0.7)))
        bench.film.leading_edge_mm = 20.0
        bench.move(MoveOrder(5.0))
        a = bench.edge
        back = bench.move(MoveOrder(-5.0, raw=True))
        b = bench.edge
        forth = bench.move(MoveOrder(5.0, raw=True))
        c = bench.edge
        ratio = bench.film.mm_per_step[0] / DEFAULT_MM_PER_STEP
        # Read only at the end: the net move asked is 0 and the film is back where it was.
        self.assertAlmostEqual(leg_backlash(back + forth, a, c), 0.0, delta=0.001)
        # Read after each leg: each shows the backlash.
        self.assertAlmostEqual(leg_backlash(abs(back) * ratio, a, b), 0.7, delta=0.01)
        self.assertAlmostEqual(leg_backlash(abs(forth) * ratio, b, c), 0.7, delta=0.01)

    def test_a_slip_between_a_and_c_repeats_the_step(self):
        bench = Bench(film(backlash_mm=(0.6, 0.5)))
        slipped = []

        def slip(key: StepKey) -> None:
            if key is StepKey.FIRST_BACK and not slipped:
                bench.film.slip_rate = 0.2
                slipped.append(key)

        def stop_slipping(key: StepKey) -> None:
            bench.film.slip_rate = 0.0

        result = bench.run(228.0, before_moves=slip, after_moves=stop_slipping)
        keys = [s.key for s in bench.steps]
        self.assertEqual(keys.count(StepKey.FIRST_BACK), 2)
        self.assertEqual(keys.count(StepKey.FIRST_RETURN), 2)
        self.assertEqual(keys.count(StepKey.FIRST_LOAD), 1)  # C, with the gears loaded forward, is the new A
        repeat = bench.steps[keys.index(StepKey.FIRST_BACK, keys.index(StepKey.FIRST_RETURN))]
        self.assertIn("slipped", repeat.notice)
        self.assertEqual(bench.steps[keys.index(StepKey.FIRST_BACK)].notice, "")
        self.assertAlmostEqual(result.backlash_mm[0], 0.6, delta=0.02)
        self.assertAlmostEqual(result.backlash_mm[1], 0.5, delta=0.02)

    def test_backlash_mm_is_never_written_as_0(self):
        for hidden in ((0.0, 0.0), (0.5, 0.6)):
            with self.subTest(hidden=hidden):
                bench = Bench(film(backlash_mm=hidden))
                result = bench.run(228.0)
                sets = [r for r in bench.requests if isinstance(r, p.ConfigSet)]
                self.assertEqual([r.key for r in sets], ["calib"])  # the wizard never sets backlash_mm itself
                self.assertGreaterEqual(result.block.backlash_mm, MIN_BACKLASH_MM)
                self.assertTrue(all(b > 0 for b in bench.backlash_settings), bench.backlash_settings)
                raw = [r for r in bench.requests if isinstance(r, p.Move) and r.raw]
                self.assertEqual([r.mm for r in raw], [-5.0, 5.0, -5.0, 5.0])


class FlowTest(unittest.TestCase):
    def test_the_both_rollers_check_is_offered_from_400_mm_and_agrees(self):
        for follows in FOLLOWS:
            with self.subTest(follows=follows):
                bench = Bench(film(follows, strip_mm=400.0))
                result = bench.run(400.0, check=True)
                keys = [s.key for s in bench.steps]
                self.assertIn(StepKey.CHECK_OFFER, keys)
                self.assertIn(StepKey.BOTH_DISTANCE, keys)
                self.assertTrue(result.both_ok)
                self.assertIn("as expected", result.summary)
                self.assertAlmostEqual(result.block.mm_per_step[1] / bench.film.mm_per_step[1], 1.0, delta=0.002)

        bench = Bench(film(strip_mm=400.0))
        result = bench.run(400.0, check=False)
        # The run through both sections still places a strip this long for the second half; it is not reported.
        both_mark = next(s for s in bench.steps if s.key is StepKey.BOTH_MARK)
        self.assertIn("to place it for the second half", both_mark.text)
        self.assertIsNone(result.both_ok)
        self.assertNotIn("both rollers", result.summary)

        bench = Bench(film(strip_mm=300.0))
        bench.run(300.0)
        self.assertNotIn(StepKey.CHECK_OFFER, [s.key for s in bench.steps])

    def test_back_only_before_the_film_moves_and_cancel_writes_nothing(self):
        wiz = CalibrationWizard()
        self.assertFalse(wiz.can_back)
        wiz.next(strip_mm=500.0)
        self.assertIs(wiz.step.key, StepKey.CHECK_OFFER)
        wiz.back()
        self.assertIs(wiz.step.key, StepKey.STRIP)
        wiz.next(strip_mm=228.0)
        self.assertIs(wiz.step.key, StepKey.FEED)
        wiz.back()
        self.assertIs(wiz.step.key, StepKey.STRIP)
        wiz.next(strip_mm=228.0)
        wiz.next()
        self.assertIs(wiz.step.key, StepKey.FIRST_MARK)
        self.assertFalse(wiz.can_back)
        with self.assertRaises(WizardError):
            wiz.back()
        wiz.cancel()
        self.assertTrue(wiz.finished)
        self.assertIsNone(wiz.result)
        self.assertIn("Nothing was changed", wiz.step.text)

    def test_the_summary_reports_the_result_in_mm(self):
        bench = Bench(film(backlash_mm=(0.6, 0.4)))
        result = bench.run(228.0)
        self.assertRegex(result.summary, r"film moves 1\.0[12]\d mm for every 1 mm asked")
        self.assertIn("Backlash 0.6 mm.", result.summary)
        self.assertIs(bench.steps[-1].key, StepKey.DONE)

    def test_no_wizard_string_says_motor_or_nip(self):
        bench = Bench(film(strip_mm=400.0))
        bench.run(400.0, check=True)
        texts = [t for s in bench.steps for t in (s.title, s.text, s.notice, *(f.label for f in s.fields))]
        texts += [f.hint for s in bench.steps for f in s.fields]
        wiz = CalibrationWizard()
        for bad in ({"strip_mm": 100.0}, {}):
            with self.assertRaises(WizardInputError) as cm:
                wiz.next(**bad)
            texts.append(str(cm.exception))
        wiz.cancel()
        texts.append(wiz.step.text)
        self.assertGreater(len(texts), 30)
        for text in texts:
            self.assertIsNone(re.search(r"motor|\bnips?\b", text, re.IGNORECASE), text)


if __name__ == "__main__":
    unittest.main()
