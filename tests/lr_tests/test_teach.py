"""Teaching the frame spacing in Roll scan (lobster_roll/capture/roll_job.py, `State.TEACH`).

The job on SimRobolobster and the simulated camera (the RollJob harness of test_roll_job.py). At each
TEACH prompt a `SimulatedPerson` centres the frame with the jog moves Manual mode sends (`move_mm` on the
same client) and confirms. The truth is the simulator's film: where each frame really is.

The precision figures are estimates (est.), to be checked on the D810 bench: the learned spacing within
`LEARNED_MM` of the truth under the person's ±0.2 mm centring error.
"""

import shutil
import tempfile
import unittest
from pathlib import Path

from PySide6.QtCore import QTimer

from lobster_roll import prefs
from lobster_roll.advance import strategy as s
from lobster_roll.capture import roll_job as rj
from lobster_roll.capture.page import CENTRING_PROMPTS, CapturePage
from lobster_roll.capture.roll_job import Prompt, PromptKind, RollJob, RollSpec, RollState, State, learned_text
from lobster_roll.sim.robolobster import DEFAULT_MM_PER_STEP, FilmTruth
from lr_tests.centring import SIGMA_MM, SimulatedPerson
from lr_tests.test_capture_page import hello
from lr_tests.test_roll_job import Harness
from support import pump

LEARNED_MM = 0.1        # est.: the learned spacing from the truth, with the person's ±0.2 mm centring error
CENTRED_MM = SIGMA_MM + 0.06   # a taught frame is scanned where the person left it (their aim, and the jog step)
FORMAT = "120 6×7"
CAMERA = "Nikon D810"


def film(frames: int, pitch: float, ratio: float = 1.0) -> FilmTruth:
    """A strip of `frames` frames every `pitch` mm (no leader needed), on rollers that both move the film
    `ratio` times what the device commands (1.0: the calibration is exact)."""
    return FilmTruth(strip_mm=frames * pitch, pitch_mm=pitch,
                     mm_per_step=(DEFAULT_MM_PER_STEP * ratio, DEFAULT_MM_PER_STEP * ratio))


def forget_spacing():
    store = prefs.settings()
    for preset in s.PRESETS.values():
        store.remove(f"advance/presets/{preset.key}/taught")
    store.remove(s.TEACH_KEY)


class Teach(Harness):
    """The harness, with a person who centres each frame the job asks to be taught."""

    def setUp(self):
        super().setUp()
        forget_spacing()
        self.addCleanup(forget_spacing)
        self.person: SimulatedPerson | None = None
        self.centred: dict[int, float] = {}        # frame -> where the person left it (its offset, mm)
        self.teach_again = False
        self.jogs: list[float] = []

    def jog(self, mm: float) -> None:
        """A jog key: Manual mode's move on the same client."""
        self.jogs.append(mm)
        self.client.move_mm(mm).wait()

    def on_prompt(self, job: RollJob, prompt: Prompt):
        if prompt.kind != PromptKind.TEACH or prompt.kind in self.hold:
            super().on_prompt(job, prompt)
            return
        self.prompts.append(prompt)

        def centre_and_confirm():
            if self.person is not None:
                self.centred[prompt.frame] = self.person.centre(lambda: self.sim.film.nearest_frame()[1], self.jog)
            if self.teach_again and prompt.saved_pitch_mm is not None:
                job.teach_again()
            else:
                job.answer()
        QTimer.singleShot(0, centre_and_confirm)

    def scan(self, truth: FilmTruth, *, frames: int = 6, teach: int = 3, pitch: float = 77.0, camera: str = "",
             remember: bool = False, seed: int = 0, sigma: float | None = SIGMA_MM) -> RollJob:
        """Scan `truth`; `sigma` None: nobody centres, Return is pressed at once."""
        self.sim.film = truth
        self.strips_loaded = 0                    # the harness feeds `next_film` in at a second LOAD only
        self.person = None if sigma is None else SimulatedPerson(sigma_mm=sigma, seed=seed)
        job = self.make_job(frames=frames, frames_per_strip=frames, pitch_mm=pitch, preset=FORMAT,
                            teach_frames=teach, camera=camera, leader_mm=0.0)
        job.remember_spacing = remember
        job.start()
        self.run_until(job, State.DONE)
        return job

    def teach_prompts(self) -> list[Prompt]:
        return [p for p in self.prompts if p.kind == PromptKind.TEACH]


class TeachTest(Teach):

    def test_the_learned_spacing_is_within_0_1_mm_of_the_truth_for_3_to_5_frames(self):
        truth_pitch = 77.6                       # this camera spaces 6×7 frames 0.6 mm wider than the preset
        for n, seed in ((3, 11), (4, 12), (5, 13)):
            with self.subTest(frames_taught=n):
                self.prompts.clear()
                truth = film(6, truth_pitch)
                job = self.scan(truth, teach=n, seed=seed)
                learned = job.roll.pitch_override_mm
                assert learned is not None
                self.assertAlmostEqual(learned, truth_pitch, delta=LEARNED_MM)
                self.assertEqual([p.frame for p in self.teach_prompts()], list(range(1, n + 1)))
                self.assertIn(learned_text(learned), self.messages)
                state = self.saved(self.folder(job))
                self.assertEqual(state.pitch_override_mm, learned, ".roll.json keeps the spacing")
                self.assertEqual(len(state.taught_mm), n - 1)
                self.assertEqual(state.teach_frames, 0, "teaching is over")

    def test_every_taught_frame_is_scanned_where_it_was_centred(self):
        truth = film(6, 77.6)
        job = self.scan(truth, seed=5)
        names = sorted(f.name for f in self.folder(job).glob("*.DNG"))
        self.assertEqual(names, [f"Roll_012_F0{k}.DNG" for k in range(1, 7)], "no frame is wasted")
        shots = self.frame_shots()
        self.assertEqual(len(shots), 6)
        for k in (1, 2, 3):
            with self.subTest(frame=k):
                at = self.offset(shots[k - 1]) - truth.frame_centre_mm(k)
                self.assertAlmostEqual(at, self.centred[k], delta=0.01, msg="scanned where the person left it")
                self.assertLessEqual(abs(at), CENTRED_MM)
        for k in (4, 5, 6):                      # moved by the learned spacing
            with self.subTest(frame=k):
                self.assertLess(abs(self.offset(shots[k - 1]) - truth.frame_centre_mm(k)), 0.5)

    def test_an_error_in_steps_per_mm_cancels_out(self):
        """Rollers 2 % fast: the spacing is learned in the device's own mm (2 % short) and lands every frame."""
        truth = film(6, 77.6, ratio=1.02)
        job = self.scan(truth, seed=3)
        learned = job.roll.pitch_override_mm
        assert learned is not None
        self.assertAlmostEqual(learned * 1.02, 77.6, delta=LEARNED_MM, msg="what the device moves is the truth")
        self.assertLess(abs(learned - 77.6), 2.0)
        shots = self.frame_shots()
        for k in (4, 5, 6):
            with self.subTest(frame=k):
                self.assertLess(abs(self.offset(shots[k - 1]) - truth.frame_centre_mm(k)), 0.5)

    def test_two_frames_may_teach(self):
        truth = film(4, 77.6)
        job = self.scan(truth, frames=4, teach=2, seed=2)
        self.assertEqual([p.frame for p in self.teach_prompts()], [1, 2])
        learned = job.roll.pitch_override_mm
        assert learned is not None
        self.assertAlmostEqual(learned, 77.6, delta=2 * SIGMA_MM + 0.05, msg="one spacing: both errors in it")

    def test_a_jam_while_teaching_pauses_before_the_frame_is_to_be_centred(self):
        """The picture is checked when the frame arrives, before the user is asked to centre it."""
        class JamsAtFrame2(s.FixedIncrement):
            def after_move(self, live_frame):
                return s.Correction(None, verdict=s.Verdict.JAM)
        self.sim.film = film(6, 77.6)
        self.person = SimulatedPerson(seed=1)
        job = RollJob(RollSpec(name="Roll_012", frames=6, pitch_mm=77.0, preset=FORMAT, leader_mm=0.0,
                               output=str(self.tmp)),
                      device=lambda: self.client, camera=lambda: self.camera, strategy=JamsAtFrame2(77.0),
                      settle_s=0.5)
        self.addCleanup(job.shutdown)
        job.prompt.connect(lambda pr: self.on_prompt(job, pr))
        job.start()
        self.run_until(job, State.FAULT)
        self.assertEqual([p.frame for p in self.teach_prompts()], [1], "frame 2 is not asked for")
        self.assertEqual(job.frames_saved, 1)
        self.assertIn("The image did not move", job.last_message)
        self.assertIsNone(job.roll.teach_pos_mm, "after a fault the next spacing starts afresh")

    def test_a_short_first_strip_teaches_what_it_holds(self):
        spec = RollSpec(name="R", frames=12, frames_per_strip=2, teach_frames=3)
        self.assertEqual(spec.frames_to_teach(), 2)
        self.assertEqual(RollSpec(name="R", frames=12, frames_per_strip=1, teach_frames=3).frames_to_teach(), 0)
        self.assertEqual(RollSpec(name="R", frames=1, teach_frames=5).frames_to_teach(), 0)
        self.assertEqual(RollSpec(name="R", frames=36, frames_per_strip=6, teach_frames=5).frames_to_teach(), 5)

    def test_each_frame_to_teach_stops_short_so_it_is_centred_coming_forward(self):
        truth = film(6, 77.6)
        self.scan(truth, seed=21)
        for prompt in self.teach_prompts():
            self.assertIn("Bring it forward onto the lines.", prompt.detail.replace("bring it", "Bring it"))
        reverse = [mm for mm in self.jogs if mm < 0]
        self.assertEqual(reverse, [], "a reverse jog would put the gear play into the spacing")

    def test_return_at_once_teaches_the_spacing_asked_for_and_puts_the_shortfall_back(self):
        """Nobody centres: the frames to teach stand short, but nothing wrong is learned, and the frames
        after them are where the distance puts them. What the device rounded is not learned either."""
        truth = film(6, 77.0)
        job = self.scan(truth, sigma=None)
        self.assertAlmostEqual(job.roll.pitch_override_mm or 0.0, 77.0, delta=0.001, msg="not a step (0.01 mm) off")
        shots = self.frame_shots()
        for k in (1, 2, 3):
            with self.subTest(frame=k):
                self.assertLess(self.offset(shots[k - 1]) - truth.frame_centre_mm(k), -1.0, "left short")
        for k in (4, 5, 6):
            with self.subTest(frame=k):
                self.assertAlmostEqual(self.offset(shots[k - 1]), truth.frame_centre_mm(k), delta=0.05)


class RememberTest(Teach):

    def test_remembered_per_camera_and_format_and_offered_next_time(self):
        truth = film(6, 77.6)
        first = self.scan(truth, camera=CAMERA, remember=True, seed=4)
        learned = first.roll.pitch_override_mm
        assert learned is not None
        self.assertAlmostEqual(s.taught_pitch_mm(CAMERA, FORMAT) or 0.0, learned, places=3)
        self.assertTrue(all(p.remember for p in self.teach_prompts()), "the box is offered with a camera")
        self.assertIsNone(s.taught_pitch_mm(CAMERA, "120 6×6"), "another format has none")
        self.assertIsNone(s.taught_pitch_mm("Nikon Z 7", FORMAT), "another camera has none")

        self.prompts.clear()
        self.sim_camera.shots.clear()
        second = self.scan(film(6, 77.6), camera=CAMERA, seed=6)
        teach = self.teach_prompts()
        self.assertEqual(len(teach), 1, "frame 1 offers the saved spacing; Continue uses it")
        self.assertAlmostEqual(teach[0].saved_pitch_mm or 0.0, learned, places=3)
        self.assertAlmostEqual(second.roll.pitch_override_mm or 0.0, learned, places=3)
        self.assertIn(f"Using the saved frame spacing: {learned:.1f} mm.", self.messages)
        shots = self.frame_shots()
        self.assertEqual(len(shots), 6)
        for k in range(2, 7):                    # from the frame centred on, every frame one saved spacing on
            with self.subTest(frame=k):
                self.assertAlmostEqual(self.offset(shots[k - 1]) - self.offset(shots[k - 2]), learned, delta=0.02)

    def test_teach_again_learns_anew_and_replaces_the_saved_spacing(self):
        s.set_taught_pitch_mm(CAMERA, FORMAT, 76.0)
        self.teach_again = True
        job = self.scan(film(6, 77.6), camera=CAMERA, remember=True, seed=8)
        self.assertEqual([p.saved_pitch_mm for p in self.teach_prompts()], [76.0, None, None])
        learned = job.roll.pitch_override_mm
        assert learned is not None
        self.assertAlmostEqual(learned, 77.6, delta=LEARNED_MM)
        self.assertAlmostEqual(s.taught_pitch_mm(CAMERA, FORMAT) or 0.0, learned, places=3)

    def test_not_remembered_unless_asked_or_without_a_camera(self):
        self.scan(film(6, 77.6), camera=CAMERA, remember=False, seed=9)
        self.assertIsNone(s.taught_pitch_mm(CAMERA, FORMAT))
        self.prompts.clear()
        self.scan(film(6, 77.6), camera="", remember=True, seed=9)
        self.assertFalse(any(p.remember for p in self.teach_prompts()), "no camera model: nothing to key it by")


class TeachRulesTest(unittest.TestCase):
    """What is counted as a spacing, without a device: the job's bookkeeping alone."""

    def job(self, teach: int = 3, pitch: float = 77.0) -> RollJob:
        job = RollJob(RollSpec(name="R", pitch_mm=pitch, preset=FORMAT, teach_frames=teach),
                      device=lambda: None, camera=lambda: None)
        job.roll.teach_frames = job.spec.frames_to_teach()
        self.addCleanup(job.deleteLater)
        return job

    def test_the_spacing_is_the_travel_from_frame_1_to_n_over_n_minus_1(self):
        job = self.job(teach=4)
        for k, pos in ((1, 0.0), (2, 77.5), (3, 155.1), (4, 232.2)):
            job._taught(k, pos)
        self.assertAlmostEqual(job.pitch_mm, 232.2 / 3)
        self.assertAlmostEqual(job.strategy.next_move_mm(s.AdvanceContext(frame=5)), 232.2 / 3)

    def test_the_rounding_of_the_advance_is_added_back(self):
        job = self.job(teach=2)
        job._taught(1, 0.0)
        job._carry_mm = 0.004                    # the advance fell 0.004 mm short of what was asked
        job._taught(2, 76.996)
        self.assertAlmostEqual(job.pitch_mm, 77.0)

    def test_after_a_fault_the_next_frame_only_starts_afresh(self):
        job = self.job(teach=4)
        job._taught(1, 0.0)
        job._taught(2, 77.5)
        job.roll.teach_pos_mm = None             # a fault: where the film stood is not trusted
        job._taught(3, 5.0, measure=False)       # the position question after it
        job._taught(4, 82.7)
        self.assertEqual(job.roll.taught_mm, [77.5, 77.7])
        self.assertAlmostEqual(job.pitch_mm, 77.6)

    def test_a_spacing_far_from_the_expected_is_not_used(self):
        job = self.job(teach=3)
        warnings: list[str] = []
        job.warning.connect(warnings.append)
        job._taught(1, 0.0)
        job._taught(2, 155.0)                    # the person centred the frame after the next one
        job._taught(3, 232.0)
        self.assertIsNone(job.roll.pitch_override_mm)
        self.assertEqual(job.pitch_mm, 77.0)
        self.assertEqual(warnings, ["The frames centred are 116.0 mm apart, too far from 77 mm to be this film's "
                                    "spacing. The scan goes on at 77 mm."])

    def test_roll_json_round_trip_and_resume_keep_the_spacing(self):
        tmp = Path(tempfile.mkdtemp(prefix="lr-teach-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        state = RollState(RollSpec(name="R", pitch_mm=77.0, preset=FORMAT, camera=CAMERA, teach_frames=4),
                          str(tmp), state=State.SETTLE, saved=["R_F01.DNG", "R_F02.DNG", "R_F03.DNG"],
                          gate_frame=4, pitch_override_mm=77.31, taught_mm=[77.3, 77.32], teach_frame=3,
                          teach_pos_mm=154.62)
        rj.write_state(tmp, state)
        back = rj.load_state(tmp)
        assert back is not None
        self.assertEqual(back, state)
        job = RollJob.restore(tmp, device=lambda: None, camera=lambda: None)
        self.addCleanup(job.deleteLater)
        self.assertEqual(job.pitch_mm, 77.31)
        self.assertEqual(job.strategy.next_move_mm(s.AdvanceContext(frame=5)), 77.31, "resume moves by it")

    def test_an_old_roll_json_without_teaching_still_loads(self):
        tmp = Path(tempfile.mkdtemp(prefix="lr-teach-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        text = RollState(RollSpec(name="R"), str(tmp), state=State.PAUSE).to_json()
        for key in ("pitch_override_mm", "teach_frames", "taught_mm", "teach_frame", "teach_pos_mm"):
            text = text.replace(f'"{key}"', f'"old_{key}"')       # fields the reader does not know are skipped
        text = text.replace('"old_teach_frames": 3', '"teach_frames": 3')  # the spec's own field stays
        (tmp / rj.STATE_FILE).write_text(text, encoding="utf-8")
        back = rj.load_state(tmp)
        assert back is not None
        self.assertIsNone(back.pitch_override_mm)
        self.assertEqual(back.teach_frames, 0, "a roll started before teaching is not taught on resume")


class SettingsTest(unittest.TestCase):

    def setUp(self):
        forget_spacing()
        self.addCleanup(forget_spacing)

    def test_frames_to_teach_is_3_by_default_and_2_to_5(self):
        self.assertEqual(s.teach_frames(), 3)
        for n in (2, 5):
            s.set_teach_frames(n)
            self.assertEqual(s.teach_frames(), n)
        for bad in (1, 6, 2.5):
            with self.assertRaises(ValueError):
                s.set_teach_frames(bad)  # type: ignore[arg-type]
        prefs.settings().setValue(s.TEACH_KEY, 9)
        self.assertEqual(s.teach_frames(), 3, "out of range in the store: the default")
        s.set_teach_frames(4)
        self.assertEqual(RollSpec.from_settings("R").teach_frames, 4)

    def test_the_saved_spacing_is_per_camera_and_format(self):
        self.assertIsNone(s.taught_pitch_mm(CAMERA, FORMAT))
        self.assertIsNone(s.taught_pitch_mm("", FORMAT))
        s.set_taught_pitch_mm(CAMERA, FORMAT, 77.3)
        s.set_taught_pitch_mm("Canon EOS R5/Mark II", "35 mm", 37.9)
        self.assertEqual(s.taught_pitch_mm(CAMERA, FORMAT), 77.3)
        self.assertEqual(s.taught_pitch_mm("Canon EOS R5/Mark II", "35 mm"), 37.9)
        self.assertIsNone(s.taught_pitch_mm(CAMERA, "35 mm"))
        s.reset_preset(FORMAT)
        self.assertEqual(s.taught_pitch_mm(CAMERA, FORMAT), 77.3, "resetting the distance keeps what was taught")
        s.set_taught_pitch_mm(CAMERA, FORMAT, None)
        self.assertIsNone(s.taught_pitch_mm(CAMERA, FORMAT))
        with self.assertRaises(ValueError):
            s.set_taught_pitch_mm("", FORMAT, 77.0)
        with self.assertRaises(ValueError):
            s.set_taught_pitch_mm(CAMERA, FORMAT, 500.0)


class PageTest(unittest.TestCase):
    """The Capture page while the job teaches: Return confirms, the saved spacing's two buttons, the box."""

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
        self.page.show_roll(State.TEACH)
        pump(0.05)
        self.continued: list[object] = []
        self.again: list[bool] = []
        self.page.roll_continue.connect(self.continued.append)
        self.page.roll_teach_again.connect(lambda: self.again.append(True))

    def test_teach_is_a_centring_question(self):
        self.assertIn(PromptKind.TEACH, CENTRING_PROMPTS)
        self.page.show_roll_prompt(Prompt(PromptKind.TEACH, rj.teach_text(1), frame=1, remember=True))
        self.assertTrue(self.page.centring)
        self.assertTrue(self.page.viewer.centring, "the lines in the accent")
        self.assertEqual(self.page.prompt_label.text(), "Centre frame 1 on the lines with ← →, then press Return.")
        self.assertEqual(self.page.continue_btn.text(), "Continue")
        self.assertFalse(self.page.teach_again_btn.isVisibleTo(self.host))
        self.assertTrue(self.page.remember_spacing.isVisibleTo(self.host))
        self.assertFalse(self.page.cancel_btn.isVisibleTo(self.host), "the film has moved: Stop ends the scan")
        self.page._return_key()
        self.assertEqual(self.continued, [None], "Return confirms the frame")
        for b in self.page.jog_buttons.values():
            self.assertTrue(b.isEnabled(), "the arrows move the film while it is being centred")

    def test_a_saved_spacing_is_offered_with_teach_again(self):
        self.page.show_roll_prompt(Prompt(PromptKind.TEACH, rj.teach_text(1), frame=1, saved_pitch_mm=77.31,
                                          remember=True))
        self.assertEqual(self.page.continue_btn.text(), "Use Saved Spacing (77.3 mm)")
        self.assertTrue(self.page.teach_again_btn.isVisibleTo(self.host))
        self.page._return_key()
        self.assertEqual(self.continued, [None], "Return uses the saved spacing")
        self.page.teach_again_btn.click()
        self.assertEqual(self.again, [True])
        self.page.show_roll_prompt(Prompt(PromptKind.LOAD, "Load the next strip, then click Continue."))
        self.assertEqual(self.page.continue_btn.text(), "Continue")
        self.assertFalse(self.page.teach_again_btn.isVisibleTo(self.host))
        self.assertFalse(self.page.remember_spacing.isVisibleTo(self.host))

    def test_no_box_without_a_camera_model(self):
        self.page.show_roll_prompt(Prompt(PromptKind.TEACH, rj.teach_text(2), frame=2, remember=False))
        self.assertFalse(self.page.remember_spacing.isVisibleTo(self.host))
        self.assertEqual(self.page.prompt_label.text(), "Centre frame 2, then press Return.")

    def test_continue_waits_while_the_film_moves(self):
        self.page.show_roll_prompt(Prompt(PromptKind.TEACH, rj.teach_text(1), frame=1, saved_pitch_mm=77.0))
        self.page.set_moving(True)
        self.assertFalse(self.page.continue_btn.isEnabled())
        self.assertFalse(self.page.teach_again_btn.isEnabled())
        self.page._return_key()
        self.assertEqual(self.continued, [])
        self.page.set_moving(False)
        self.assertTrue(self.page.teach_again_btn.isEnabled())


if __name__ == "__main__":
    unittest.main()
