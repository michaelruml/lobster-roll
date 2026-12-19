"""Re-centre and the hand-over in Roll scan (lobster_roll/capture/roll_job.py, `State.RECENTRE`).

The job on SimRobolobster and the simulated camera (the teach harness of test_teach.py). A
`SimulatedPerson` centres every frame the job asks to be centred (taught, re-centred, or at the hand-over)
with Manual mode's jog moves on the same client, then confirms. The truth is the simulator's film.

The precision figures are estimates (est.), to be checked on the D810 bench: re-centred every few frames,
a drifting roll keeps every frame within `KEPT_MM` of the centre; with the second roller 3 % off, the frames
it carries land within `KEPT_MM` with a measured trim, or after the one hand-over question without it.
"""

import shutil
import statistics
import tempfile
import unittest
from pathlib import Path

from PySide6.QtCore import QTimer

from lobster_roll.advance.strip import frames_length_mm
from lobster_roll.calibration.calib_block import CalibBlock
from lobster_roll.capture import roll_job as rj
from lobster_roll.capture.page import CENTRING_PROMPTS, RECENTRE_KEY, CapturePage
from lobster_roll.capture.roll_job import (
    HANDOVER_TEXT,
    OUTLIER_MM,
    Prompt,
    PromptKind,
    RollJob,
    RollSpec,
    RollState,
    State,
    recentre_text,
)
from lobster_roll.sim.robolobster import DEFAULT_MM_PER_STEP, FilmTruth
from lr_tests.centring import SimulatedPerson
from lr_tests.test_capture_page import hello
from lr_tests.test_teach import Teach
from support import pump

KEPT_MM = 0.3            # est.: every frame from the centre, re-centred every few frames or after the hand-over
TRIM = 1.03              # the second roller moves the film 3 % further than the first
FORMAT_35 = "35 mm"
FORMAT_120 = "120 6×7"


def drifting_roll(frames: int = 10, pitch: float = 77.0, drift: float = 0.02) -> FilmTruth:
    """An uncut 120 roll whose spacing grows by `drift` every frame (est.), on exact rollers."""
    return FilmTruth(strip_mm=frames_length_mm(frames, pitch, drift_mm=drift) + 1.0, pitch_mm=pitch,
                     pitch_drift_mm_per_frame=drift, uncut=True,
                     mm_per_step=(DEFAULT_MM_PER_STEP, DEFAULT_MM_PER_STEP))


def trimmed_strip(pitch: float = 38.0, frames: int = 6, trim: float = TRIM) -> FilmTruth:
    """A cut strip on rollers of which the second moves the film `trim` times what the first does."""
    return FilmTruth(strip_mm=frames * pitch, pitch_mm=pitch,
                     mm_per_step=(DEFAULT_MM_PER_STEP, DEFAULT_MM_PER_STEP * trim))


class Recentre(Teach):
    """The teach harness; RECENTRE questions are centred by the same person, and `recentre_after` asks
    for a re-centre once those frames are saved (as Re-centre clicked while they are scanned)."""

    def setUp(self):
        super().setUp()
        self.recentre_after: set[int] = set()
        self.aim_off: dict[int, float] = {}       # frame -> where the person centres it instead (mm)
        self.warnings: list[str] = []

    def on_prompt(self, job: RollJob, prompt: Prompt):
        if prompt.kind != PromptKind.RECENTRE or prompt.kind in self.hold:
            super().on_prompt(job, prompt)
            return
        self.prompts.append(prompt)

        def centre_and_confirm():
            assert self.person is not None
            off = self.aim_off.get(prompt.frame, 0.0)
            self.centred[prompt.frame] = off + self.person.centre(
                lambda: self.sim.film.nearest_frame()[1] - off, self.jog)
            job.answer()
        QTimer.singleShot(0, centre_and_confirm)

    def job_for(self, truth: FilmTruth, *, frames: int, per_strip: int, pitch: float, preset: str,
                teach: int = 3, seed: int = 0) -> RollJob:
        self.sim.film = truth
        self.next_film = truth.same_film                # every strip on the same rollers
        self.strips_loaded = 0
        self.person = SimulatedPerson(seed=seed)
        job = self.make_job(frames=frames, frames_per_strip=per_strip, pitch_mm=pitch, preset=preset,
                            teach_frames=teach, leader_mm=0.0)
        job.warning.connect(self.warnings.append)
        job.frame_saved.connect(lambda k, _path: k in self.recentre_after and job.recentre())
        return job

    def run_job(self, job: RollJob) -> RollJob:
        job.start()
        self.run_until(job, State.DONE)
        return job

    def offsets(self, truth: FilmTruth, per_strip: int) -> dict[int, float]:
        """Roll frame -> how far from the centre it was scanned (mm, + forward)."""
        shots = self.frame_shots()
        return {k: self.offset(shot) - truth.frame_centre_mm((k - 1) % per_strip + 1)
                for k, shot in enumerate(shots, 1)}

    def recentre_prompts(self) -> list[Prompt]:
        return [p for p in self.prompts if p.kind == PromptKind.RECENTRE]


class DriftTest(Recentre):

    def scan_drifting(self, recentre_after: set[int], seed: int) -> tuple[RollJob, dict[int, float]]:
        self.prompts.clear()
        self.recentre_after = recentre_after
        truth = drifting_roll()
        job = self.run_job(self.job_for(truth, frames=10, per_strip=10, pitch=77.0, preset=FORMAT_120, seed=seed))
        return job, self.offsets(truth, 10)

    def test_re_centring_every_few_frames_keeps_a_drifting_roll_within_0_3_mm(self):
        job, offsets = self.scan_drifting({4, 6, 8}, seed=2)
        self.assertEqual([p.frame for p in self.recentre_prompts()], [5, 7, 9])
        self.assertEqual(len(offsets), 10, "every frame scanned, none wasted")
        for k, off in offsets.items():
            with self.subTest(frame=k):
                self.assertLessEqual(abs(off), KEPT_MM)
        for p in self.recentre_prompts():
            self.assertEqual(p.text, recentre_text(p.frame))
        self.assertGreater(job.pitch_mm, 77.05, "the spacing followed the drift (77.0 mm growing 0.02 mm a frame)")
        state = self.saved(self.folder(job))
        self.assertEqual(state.pitch_override_mm, job.roll.pitch_override_mm)
        self.assertEqual(len(state.travels_mm), rj.RUNNING_TRAVELS)
        self.assertEqual([m for m in self.jogs if m < 0], [], "each re-centred frame stops short: no reverse jog")

    def test_without_re_centring_the_drift_runs_off(self):
        """The same roll and person with no Re-centre: the frames after the taught ones drift away."""
        _, offsets = self.scan_drifting(set(), seed=2)
        self.assertEqual(self.recentre_prompts(), [])
        self.assertGreater(max(abs(off) for off in offsets.values()), 2 * KEPT_MM)


class OutlierTest(Recentre):

    def test_a_re_centre_far_off_the_spacing_is_ignored(self):
        """At frame 4 the person centres the wrong place, 3.5 mm short of the line (more than `OUTLIER_MM`
        off one spacing): the frame is scanned there, but the spacing stays, and the re-centre at frame 6
        measures from frame 3, the last frame taught. (Short, so every frame is centred coming forward: a
        reverse jog's gear play would go into the travel.)"""
        truth = FilmTruth(strip_mm=10 * 77.4, pitch_mm=77.4, mm_per_step=(DEFAULT_MM_PER_STEP, DEFAULT_MM_PER_STEP))
        self.recentre_after = {3, 5}
        self.aim_off = {4: -3.5}
        job = self.job_for(truth, frames=10, per_strip=10, pitch=77.0, preset=FORMAT_120, seed=7)
        spacings: list[float] = []
        job.spacing_set.connect(spacings.append)
        self.run_job(job)
        self.assertEqual([p.frame for p in self.recentre_prompts()], [4, 6])
        offsets = self.offsets(truth, 10)
        self.assertAlmostEqual(offsets[4], -3.5, delta=0.3, msg="scanned where the person left it")
        self.assertEqual(len(spacings), 2, "learned, then frame 6 only: frame 4 changed nothing")
        self.assertTrue(any("so the spacing stays" in w for w in self.warnings))
        self.assertAlmostEqual(job.pitch_mm, 77.4, delta=0.1)
        self.assertAlmostEqual(offsets[5], -3.5, delta=0.5, msg="the frames after it follow it until frame 6")
        self.assertEqual([m for m in self.jogs if m < 0], [])
        self.assertLessEqual(abs(offsets[6]), KEPT_MM)
        self.assertLessEqual(abs(offsets[7]), KEPT_MM)


class HandoverTest(Recentre):
    """A roll of two cut 35 mm strips (6 frames, 228 mm: frames 1-3 on the first roller, the hand-over on
    the way to frame 4, frames 4-6 on the second roller alone)."""

    def scan_strips(self, *, measured_trim: bool, seed: int) -> tuple[RollJob, dict[int, float]]:
        truth = trimmed_strip()
        if measured_trim:                                 # Set Up Robolobster measured it, 0.1 % off
            block = CalibBlock(mm_per_step=(DEFAULT_MM_PER_STEP, DEFAULT_MM_PER_STEP), trim=1.001 / TRIM)
            self.client.set_config("calib", block.encode())
        job = self.run_job(self.job_for(truth, frames=12, per_strip=6, pitch=38.0, preset=FORMAT_35, seed=seed))
        return job, self.offsets(truth, 6)

    def test_with_the_measured_trim_the_second_roller_lands_every_frame_without_a_question(self):
        job, offsets = self.scan_strips(measured_trim=True, seed=8)
        self.assertTrue(job.roll.trim_measured)
        self.assertEqual(self.recentre_prompts(), [])
        for k in (4, 5, 6, 10, 11, 12):
            with self.subTest(frame=k):
                self.assertLessEqual(abs(offsets[k]), KEPT_MM)

    def test_without_it_the_hand_over_asks_once_and_the_frames_after_follow(self):
        job, offsets = self.scan_strips(measured_trim=False, seed=9)
        self.assertFalse(job.roll.trim_measured)
        asked = self.recentre_prompts()
        self.assertEqual([p.frame for p in asked], [5], "once on the roll, when the second roller has carried "
                                                        "the film far enough to learn from")
        self.assertEqual(asked[0].text, HANDOVER_TEXT)
        self.assertIsNotNone(job.roll.second_scale)
        self.assertAlmostEqual(job.roll.second_scale or 0.0, TRIM, delta=0.01)
        self.assertTrue(job.roll.handover_asked)
        for k in (4, 5, 6, 10, 11, 12):
            with self.subTest(frame=k):
                self.assertLessEqual(abs(offsets[k]), KEPT_MM)

    def test_an_uncut_roll_is_not_asked(self):
        truth = FilmTruth(strip_mm=8 * 38.0, pitch_mm=38.0, mm_per_step=(DEFAULT_MM_PER_STEP, DEFAULT_MM_PER_STEP))
        job = self.run_job(self.job_for(truth, frames=8, per_strip=8, pitch=38.0, preset=FORMAT_35, seed=1))
        self.assertEqual(self.recentre_prompts(), [])
        self.assertFalse(job.roll.handover_asked)


class RecentreRulesTest(unittest.TestCase):
    """The job's bookkeeping alone, without a device."""

    def job(self, pitch: float = 77.0, frames: int = 10, per_strip: int = 10) -> RollJob:
        job = RollJob(RollSpec(name="R", frames=frames, frames_per_strip=per_strip, pitch_mm=pitch,
                               preset=FORMAT_120, teach_frames=0),
                      device=lambda: None, camera=lambda: None)
        self.addCleanup(job.deleteLater)
        job._centred = lambda untouched=False: None     # no device: the frame is not scanned here
        return job

    def centre(self, job: RollJob, k: int, since: tuple[float, float]) -> None:
        """Frame k re-centred with `since` mm asked since the last frame centred, the jogs included."""
        job.roll.gate_frame = k
        job._since = list(since)
        job._recentre_at = k
        job._landed_pos = 100.0
        job._after_recentre(100.0)               # untouched: no jog of its own

    def test_the_running_spacing_is_the_median_of_the_last_5_travels(self):
        job = self.job()
        job.roll.travels_mm = [77.0, 77.2]
        job._anchor = 3
        self.centre(job, 5, (155.0, 0.0))        # 77.5 a frame, for 2 frames
        self.assertEqual(job.roll.travels_mm, [77.0, 77.2, 77.5, 77.5])
        self.assertAlmostEqual(job.pitch_mm, 77.35)
        self.assertEqual(job._anchor, 5)
        self.centre(job, 6, (77.6, 0.0))
        self.centre(job, 7, (77.7, 0.0))
        self.assertEqual(job.roll.travels_mm, [77.2, 77.5, 77.5, 77.6, 77.7], "the last 5 are kept")
        self.assertAlmostEqual(job.pitch_mm, statistics.median([77.2, 77.5, 77.5, 77.6, 77.7]))

    def test_a_travel_more_than_3_mm_off_is_not_used_and_the_frame_before_stays_the_anchor(self):
        job = self.job()
        job.roll.travels_mm = [77.0, 77.0]
        job._anchor = 3
        warnings: list[str] = []
        job.warning.connect(warnings.append)
        self.centre(job, 4, (77.0 + OUTLIER_MM + 0.5, 0.0))
        self.assertEqual(job.roll.travels_mm, [77.0, 77.0])
        self.assertIsNone(job.roll.pitch_override_mm)
        self.assertEqual(job._anchor, 3)
        self.assertEqual(len(warnings), 1)

    def test_no_frame_centred_before_only_sets_where_the_next_is_measured_from(self):
        job = self.job()
        self.centre(job, 4, (300.0, 0.0))
        self.assertEqual(job.roll.travels_mm, [])
        self.assertEqual(job._anchor, 4)

    def test_the_second_roller_alone_is_asked_the_film_over_its_scale(self):
        job = self.job(pitch=38.0, frames=12, per_strip=6)
        job.roll.second_scale = 1.03
        job._strip_leader = 0.0
        self.assertEqual(job._split(2, 38.0), (38.0, 0.0), "frame 2: the first roller")
        first, second = job._split(4, 38.0)       # the hand-over: the tail leaves the first roller at 126.5
        self.assertAlmostEqual(first, 126.5 - 95.0)
        self.assertAlmostEqual(second, (38.0 - 31.5) / 1.03)
        self.assertEqual(job._split(5, 38.0), (0.0, 38.0 / 1.03))
        self.assertFalse(job._on_second(3))
        self.assertTrue(job._on_second(4))
        self.assertTrue(job._on_second(10), "strip 2's frame 4")

    def test_the_scale_without_a_learned_one_is_the_lead_and_pre_tension(self):
        job = self.job(pitch=38.0)
        self.assertEqual(job.second_scale, 1.0)
        job.roll.lead_pct, job.roll.pretension_mm = 0.3, 0.1
        self.assertAlmostEqual(job.second_scale, 1.003 + 0.1 / 38.0)

    def test_the_hand_over_learns_the_scale_from_the_film_it_should_have_carried(self):
        job = self.job(pitch=38.0, frames=12, per_strip=6)
        job._anchor = 3
        job._handover_at = 5
        job.roll.gate_frame = 5
        job._since = [31.5, 44.5 / 1.03]      # what the second roller alone needed, 3 % further than asked
        job._landed_pos = 10.0
        job._after_recentre(10.0)
        self.assertAlmostEqual(job.roll.second_scale or 0.0, 1.03)
        self.assertTrue(job.roll.handover_asked)
        self.assertFalse(job._handover_due(50.0), "asked once")

    def test_roll_json_round_trip(self):
        tmp = Path(tempfile.mkdtemp(prefix="lr-recentre-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        state = RollState(RollSpec(name="R", pitch_mm=38.0, frames=12), str(tmp), state=State.SETTLE,
                          gate_frame=7, travels_mm=[38.1, 38.2], trim_measured=False, lead_pct=0.3,
                          pretension_mm=0.1, second_scale=1.0284, handover_asked=True)
        rj.write_state(tmp, state)
        self.assertEqual(rj.load_state(tmp), state)
        job = RollJob.restore(tmp, device=lambda: None, camera=lambda: None)
        self.addCleanup(job.deleteLater)
        self.assertEqual(job.second_scale, 1.0284)


class RecentreCallTest(Recentre):

    def test_re_centre_is_refused_when_no_scan_runs_or_a_question_is_open(self):
        job = self.make_job()
        self.assertFalse(job.recentre())
        self.hold = {PromptKind.FILM_PARTS}
        job.start()
        self.assertFalse(job.recentre(), "the first question is open")
        job.stop()

    def test_c_while_a_frame_settles_asks_for_that_frame(self):
        truth = FilmTruth(strip_mm=6 * 77.0, pitch_mm=77.0, mm_per_step=(DEFAULT_MM_PER_STEP, DEFAULT_MM_PER_STEP))
        job = self.job_for(truth, frames=6, per_strip=6, pitch=77.0, preset=FORMAT_120, teach=2, seed=3)
        asked: list[bool] = []
        job.state_changed.connect(lambda st: st == State.SETTLE and job.roll.gate_frame == 4 and not asked
                                  and asked.append(job.recentre()))
        self.run_job(job)
        self.assertEqual(asked, [True])
        self.assertEqual([p.frame for p in self.recentre_prompts()], [4])
        self.assertLessEqual(abs(self.offsets(truth, 6)[4]), KEPT_MM)


class PageTest(unittest.TestCase):
    """The Capture page: the Re-centre button and C, and Return on a re-centre question."""

    def setUp(self):
        from PySide6.QtWidgets import QMainWindow

        self.host = QMainWindow()
        self.page = CapturePage(self.host)
        self.host.setCentralWidget(self.page)
        self.host.resize(1200, 800)
        self.host.show()
        self.addCleanup(self.host.close)
        self.page.set_active(True)
        self.page.show_connected(hello())
        pump(0.05)
        self.recentred: list[bool] = []
        self.continued: list[object] = []
        self.page.roll_recentre.connect(lambda: self.recentred.append(True))
        self.page.roll_continue.connect(self.continued.append)

    def test_the_button_works_while_a_scan_runs_and_its_tooltip_names_c(self):
        self.assertEqual(self.page.recentre_btn.text(), "Re-centre")
        self.assertIn(f"({RECENTRE_KEY})", self.page.recentre_btn.toolTip())
        for state, on in ((State.IDLE, False), (State.SETTLE, True), (State.ADVANCE, True), (State.PAUSE, False),
                          (State.RECENTRE, False), (State.DONE, False)):
            with self.subTest(state=state):
                self.page.show_roll(state)
                self.assertEqual(self.page.recentre_btn.isEnabled(), on)
        self.page.show_roll(State.CAPTURE)
        self.page.recentre_btn.click()
        self.assertEqual(self.recentred, [True])
        self.page.show_roll_prompt(Prompt(PromptKind.TEACH, rj.teach_text(1), frame=1))
        self.assertFalse(self.page.recentre_btn.isEnabled(), "not while a question is open")

    def test_return_confirms_a_re_centre_question(self):
        self.assertIn(PromptKind.RECENTRE, CENTRING_PROMPTS)
        self.page.show_roll(State.RECENTRE)
        self.page.show_roll_prompt(Prompt(PromptKind.RECENTRE, HANDOVER_TEXT, frame=5))
        self.assertTrue(self.page.centring)
        self.assertEqual(self.page.prompt_label.text(), HANDOVER_TEXT)
        self.assertEqual(self.page.continue_btn.toolTip(), "The frame is centred: scan it (Return)")
        self.page._return_key()
        self.assertEqual(self.continued, [None])
        for b in self.page.jog_buttons.values():
            self.assertTrue(b.isEnabled(), "the arrows move the film while it is being centred")

    def test_the_roll_scan_panel_passes_re_centre_to_the_job(self):
        from lobster_roll.capture.roll_scan import RollScan

        calls: list[bool] = []

        class FakeJob:
            def recentre(self):
                calls.append(True)
                return True

        scan = RollScan.__new__(RollScan)
        scan.job = FakeJob()  # type: ignore[assignment]
        RollScan.recentre(scan)
        self.assertEqual(calls, [True])


if __name__ == "__main__":
    unittest.main()
