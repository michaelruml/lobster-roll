"""The Roll scan state machine (lobster_roll/capture/roll_job.py) on SimRobolobster and the simulated camera,
sharing one film truth, with the client and the simulator on one VirtualClock.

The job runs its real threads (its device thread, the client's reader and keep-alive, the camera worker's
QThread); each test answers the job's prompts as a person would and spins the GUI thread's event loop
until the job ends. Where the film really is comes from the simulator's film truth and the camera's
shots, never from the job.
"""

import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QMainWindow

import support
from lobster_roll import prefs
from lobster_roll.advance import strategy as s
from lobster_roll.advance.strip import load_move_mm
from lobster_roll.calibration.calib_block import CalibBlock
from lobster_roll.camera.simulated import SimulatedCamera
from lobster_roll.capture import roll_job as rj
from lobster_roll.capture.camera_worker import CameraWorker
from lobster_roll.capture.page import CapturePage
from lobster_roll.capture.roll_job import (
    SHORT_STRIP_WARNING,
    Prompt,
    PromptKind,
    ResumeOffer,
    RollJob,
    RollSpec,
    State,
    frame_stem,
    load_state,
    next_roll_name,
)
from lobster_roll.device.client import RobolobsterClient
from lobster_roll.device.clock import VirtualClock
from lobster_roll.sim.robolobster import DEFAULT_MM_PER_STEP, FilmTruth, SimRobolobster
from lobster_roll.sim.transport import SimTransport

WAIT_S = 60.0
TOL_MM = 0.05            # the device rounds every move to whole steps (about 0.01 mm)


def wait_until(cond, timeout: float = WAIT_S, what: str = "condition") -> None:
    end = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > end:
            raise AssertionError(f"timed out waiting for {what}")
        support.qapp.processEvents()
        time.sleep(0.002)


def exact_film(frames: int = 6, pitch: float = 38.0, leader: float = 0.0) -> FilmTruth:
    """A strip on rollers that match the calibration, so the frame positions are exact."""
    return FilmTruth(strip_mm=frames * pitch, pitch_mm=pitch, leader_mm=leader,
                     mm_per_step=(DEFAULT_MM_PER_STEP, DEFAULT_MM_PER_STEP))


class Harness(unittest.TestCase):
    """A connected SimRobolobster and a simulated camera looking at its film; prompts answered by `on_prompt`."""

    raw = True
    pinmap_verified = True

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="lr-roll-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        store = prefs.settings()
        for key in (rj.ROLL_ACTIVE_KEY, rj.ROLL_DIR_KEY, s.STRATEGY_KEY):
            store.remove(key)
        self.addCleanup(prefs.settings().remove, rj.ROLL_ACTIVE_KEY)

        self.clock = VirtualClock(autojump=0.02)
        self.sim = SimRobolobster(self.clock, film=exact_film(), pinmap_verified=self.pinmap_verified)
        self.addCleanup(self.sim.close)
        self.client = RobolobsterClient(SimTransport(self.sim), self.clock)
        self.addCleanup(self.client.close)
        self.client.connect()
        # No downstream lead and no pretension: on rollers that match the calibration the frames land
        # exactly, so a frame off its place is the job's error. (Real drift is what detection corrects.)
        self.client.set_config("lead_pct", 0.0)
        self.client.set_config("pretension_mm", 0.0)

        self.camera = CameraWorker(self.open_camera)
        self.addCleanup(self.camera.shutdown)
        self.camera.start()
        self.camera.open()
        wait_until(lambda: self.camera.camera is not None, what="the camera to open")

        self.prompts: list[Prompt] = []
        self.messages: list[str] = []
        self.strips_loaded = 0
        self.next_film = lambda: exact_film()     # what the user feeds in at the next LOAD
        self.leader_answer: float | None = None
        self.hold: set[PromptKind] = set()         # prompts the test answers itself

    def set_up_rollers(self) -> None:
        """Write the block Set Up Robolobster leaves on rollers that agree (the trim measured, 0.01 % off):
        a roll of cut strips is then not asked to re-centre at the hand-over (test_recentre.py)."""
        self.client.set_config("calib", CalibBlock(trim=1.0001).encode())

    def open_camera(self, _info):
        return SimulatedCamera(self.sim.film_offset_mm, live_view=False, raw=self.raw)

    @property
    def sim_camera(self) -> SimulatedCamera:
        return self.camera.camera  # type: ignore[return-value]

    def make_job(self, **spec) -> RollJob:
        """A job for `spec`. It does not teach the frame spacing unless `teach_frames` is given: these tests
        scan at the distance set, and frames to teach wait for a person to centre them (test_teach.py)."""
        spec.setdefault("frames", 6)
        spec.setdefault("leader_mm", 70.0)
        spec.setdefault("teach_frames", 0)
        job = RollJob(RollSpec(name="Roll_012", output=str(self.tmp), **spec),
                      device=lambda: self.client, camera=lambda: self.camera, settle_s=0.5)
        self.addCleanup(job.shutdown)
        job.prompt.connect(lambda pr, j=job: self.on_prompt(j, pr))
        job.message.connect(self.messages.append)
        return job

    def on_prompt(self, job: RollJob, prompt: Prompt):
        self.prompts.append(prompt)
        if prompt.kind in self.hold:
            return
        if prompt.kind == PromptKind.LOAD:
            if self.strips_loaded:
                with self.sim._lock:                                   # the user feeds the next strip in
                    self.sim.film = self.next_film()
            self.strips_loaded += 1
        answer = self.leader_answer if prompt.kind == PromptKind.LEADER else None
        QTimer.singleShot(0, lambda: job.answer(answer))

    def run_until(self, job: RollJob, *states: State, what: str = "the job"):
        wait_until(lambda: job.state in states, what=f"{what} to reach {', '.join(states)}")

    @staticmethod
    def folder(job: RollJob) -> Path:
        assert job.folder is not None, "the job made no folder"
        return job.folder

    @staticmethod
    def saved(folder: Path) -> rj.RollState:
        state = load_state(folder)
        assert state is not None, f"no {rj.STATE_FILE} in {folder}"
        return state

    @staticmethod
    def offset(shot) -> float:
        assert shot.film_offset_mm is not None, "the camera saw no film"
        return shot.film_offset_mm

    def frame_shots(self):
        return [sh for sh in self.sim_camera.shots if "liveview" not in sh.path.parts]

    def assert_frames_centred(self, truth: FilmTruth, shots, first: int = 1):
        for n, shot in enumerate(shots, first):
            with self.subTest(frame=n):
                self.assertAlmostEqual(self.offset(shot), truth.frame_centre_mm(n), delta=TOL_MM)


class RollJobTest(Harness):

    def test_a_6_frame_strip_is_scanned_end_to_end(self):
        truth = self.sim.film
        job = self.make_job()
        finished = []
        job.finished.connect(lambda folder, name: finished.append((folder, name)))
        job.start()
        self.run_until(job, State.DONE)

        folder = self.folder(job)
        self.assertEqual(finished, [(folder, "Roll_012")])
        self.assertRegex(folder.name, r"^\d{4}-\d{2}-\d{2}_Roll_012$")
        self.assertEqual([p.kind for p in self.prompts], [PromptKind.FILM_PARTS, PromptKind.LOAD])
        self.assertEqual(self.prompts[0].text, s.FILM_PARTS_CHECK)
        names = sorted(f.name for f in folder.iterdir())
        self.assertEqual(names, [".roll.json", *[f"Roll_012_F0{n}.DNG" for n in range(1, 7)], "liveview", "superseded"])
        self.assertEqual([f.name for f in (folder / "liveview").iterdir()], ["test.DNG"])

        shots = self.frame_shots()
        self.assertEqual(len(shots), 6)
        self.assert_frames_centred(truth, shots)
        segments = [seg.holders for seg in truth.segments]
        self.assertIn("both", segments, "the strip was handed from the first section to the second")
        self.assertGreater(truth.trailing_edge_mm, 101.5, "the strip was moved out past the second section")

        state = self.saved(folder)
        self.assertEqual(state.state, State.DONE)
        self.assertEqual(state.saved, [f"Roll_012_F0{n}.DNG" for n in range(1, 7)])
        self.assertEqual(set(state.exposure), {"shutter", "aperture", "iso"})
        self.assertIn("Roll scanned: 6 frames.", self.messages)
        self.assertIn("Scanning frame 4 of 6…", self.messages)
        self.assertIsNone(rj.active_roll(), "nothing is left to resume")

    def test_the_film_moves_only_after_the_raw_is_on_disk(self):
        job = self.make_job()
        seen = []
        job.frame_saved.connect(lambda k, path: seen.append((k, path.is_file(), self.sim.film.film_offset_mm())))
        job.start()
        self.run_until(job, State.DONE)
        truth = self.sim.film
        self.assertEqual([k for k, *_ in seen], [1, 2, 3, 4, 5, 6])
        for k, on_disk, offset in seen:
            with self.subTest(frame=k):
                self.assertTrue(on_disk)
                self.assertAlmostEqual(offset, truth.frame_centre_mm(k), delta=TOL_MM, msg="still at the frame")

    def test_two_strips_come_back_to_load_between_them(self):
        films = [exact_film(), exact_film()]
        self.sim.film = films[0]
        self.next_film = lambda: films[1]
        self.set_up_rollers()
        job = self.make_job(frames=12, frames_per_strip=6)
        states = []
        job.state_changed.connect(states.append)
        job.start()
        self.run_until(job, State.DONE)

        loads = [p for p in self.prompts if p.kind == PromptKind.LOAD]
        self.assertEqual([p.text for p in loads],
                         ["Load the first strip, leader first, then click Continue.",
                          "Load the next strip, then click Continue."])
        self.assertEqual(states.count("LOAD"), 2)
        self.assertEqual(sorted(f.name for f in self.folder(job).glob("*.DNG")),
                         [f"{frame_stem('Roll_012', n, 12)}.DNG" for n in range(1, 13)])
        shots = self.frame_shots()
        self.assert_frames_centred(films[0], shots[:6])
        self.assert_frames_centred(films[1], shots[6:])

    def test_a_6x7_strip_with_a_leader_lands_both_frames_on_the_gate(self):
        truth = exact_film(frames=2, pitch=77.0, leader=70.0)
        self.sim.film = truth
        self.leader_answer = 70.0
        warnings = []
        job = self.make_job(frames=2, frames_per_strip=2, pitch_mm=77.0, preset="120 6×7")
        job.warning.connect(warnings.append)
        job.start()
        self.run_until(job, State.DONE)

        leader = [p for p in self.prompts if p.kind == PromptKind.LEADER]
        self.assertEqual(len(leader), 1)
        self.assertEqual(leader[0].text, "Add a leader of at least 70 mm.")
        self.assertEqual(warnings, [SHORT_STRIP_WARNING], "154 + 70 = 224 mm: little margin")
        shots = self.frame_shots()
        self.assertEqual(len(shots), 2)
        self.assert_frames_centred(truth, shots)
        self.assertAlmostEqual(self.offset(shots[0]), 70.0 + 77.0 / 2, delta=TOL_MM, msg="offset by the leader")
        self.assertIn("both", [seg.holders for seg in truth.segments], "it crossed to the second section")

    def test_a_strip_and_leader_under_215_mm_is_refused_before_any_move(self):
        job = self.make_job(frames=2, frames_per_strip=2, pitch_mm=77.0, leader_mm=60.0)   # 214 mm
        refused = []
        job.refused.connect(refused.append)
        job.start()
        self.assertEqual(job.state, State.IDLE)
        self.assertEqual(refused, ["This strip is too short to cross between the rollers. "
                                   "Add a leader of at least 70 mm."])
        self.assertEqual(self.prompts, [], "refused before anything is asked")
        self.assertEqual(self.sim.film.segments, [], "the film never moved")
        self.assertEqual(list(self.tmp.iterdir()), [], "no folder is left behind")

    def test_a_leader_answer_too_short_is_refused(self):
        self.leader_answer = 50.0
        job = self.make_job(frames=2, frames_per_strip=2, pitch_mm=77.0)
        refused = []
        job.refused.connect(refused.append)
        job.start()
        self.run_until(job, State.IDLE)
        self.assertEqual(len(refused), 1)
        self.assertIn("Add a leader of at least 70 mm.", refused[0])
        self.assertEqual(self.sim.film.segments, [])

    def test_228_mm_and_more_needs_no_leader_and_no_warning(self):
        job = self.make_job()
        warnings = []
        job.warning.connect(warnings.append)
        job.start()
        self.run_until(job, State.DONE)
        self.assertEqual(warnings, [])
        self.assertNotIn(PromptKind.LEADER, [p.kind for p in self.prompts])

    def test_pause_then_resume_carries_on(self):
        job = self.make_job()
        job.frame_saved.connect(lambda k, _: job.pause() if k == 2 else None)
        job.start()
        self.run_until(job, State.PAUSE)
        self.assertEqual(job.frames_saved, 2)
        self.assertEqual(self.saved(self.folder(job)).state, State.PAUSE)
        self.assertEqual(rj.active_roll(), self.folder(job))
        job.resume()
        self.run_until(job, State.DONE)
        self.assertEqual(job.frames_saved, 6)
        self.assert_frames_centred(self.sim.film, self.frame_shots())

    def test_stop_ends_the_scan_with_the_frames_taken(self):
        job = self.make_job()
        stopped = []
        job.stopped.connect(lambda folder, n: stopped.append(n))
        job.frame_saved.connect(lambda k, _: job.stop() if k == 3 else None)
        job.start()
        self.run_until(job, State.STOPPED)
        self.assertEqual(stopped, [3])
        self.assertEqual(len(list(self.folder(job).glob("*.DNG"))), 3)
        self.assertEqual(self.saved(self.folder(job)).state, State.STOPPED)
        self.assertIsNone(rj.active_roll())

    def test_a_retake_moves_the_old_file_into_superseded(self):
        job = self.make_job()
        job.frame_saved.connect(lambda k, _: job.pause() if k == 3 and not job.roll.superseded else None)
        job.start()
        self.run_until(job, State.PAUSE)
        first = (self.folder(job) / "Roll_012_F03.DNG").read_bytes()
        self.assertTrue(job.retake())
        wait_until(lambda: job.roll.superseded and job.state == State.PAUSE, what="the retake")
        self.assertEqual(job.roll.superseded, ["superseded/Roll_012_F03_take1.DNG"])
        self.assertEqual((self.folder(job) / "superseded" / "Roll_012_F03_take1.DNG").read_bytes(), first)
        self.assertTrue((self.folder(job) / "Roll_012_F03.DNG").is_file())
        job.resume()
        self.run_until(job, State.DONE)
        self.assertEqual(len(list(self.folder(job).glob("*.DNG"))), 6)
        shots = self.frame_shots()
        self.assertEqual(len(shots), 7)
        self.assertAlmostEqual(self.offset(shots[2]), self.offset(shots[3]), delta=TOL_MM, msg="same frame")

    def test_retake_is_refused_once_the_film_has_moved(self):
        job = self.make_job()
        self.assertFalse(job.retake())

    def test_a_disconnect_mid_move_faults_and_resume_completes(self):
        job = self.make_job()
        faults = []
        job.faulted.connect(faults.append)

        def arm(k, _):
            if k == 3:
                self.sim.inject("disconnect", at_mm=10.0)   # armed for the move to frame 4
        job.frame_saved.connect(arm)
        self.hold.add(PromptKind.POSITION)
        job.start()
        self.run_until(job, State.FAULT)
        self.assertEqual(faults, ["The Robolobster disconnected. Plug it in again, then click Resume."])
        self.assertEqual(self.saved(self.folder(job)).gate_frame, 0, "the film's position is unknown")

        job.resume()                                        # hello again over a new link
        wait_until(lambda: self.prompts[-1].kind == PromptKind.POSITION, what="the position question")
        self.assertEqual(self.prompts[-1].text, "Check that frame 4 is centred in the gate, then click Continue.")
        truth = self.sim.film
        self.client.move_mm(truth.frame_centre_mm(4) - truth.film_offset_mm()).wait()   # the user centres it
        job.answer()
        self.run_until(job, State.DONE)
        self.assertEqual(job.frames_saved, 6)
        self.assert_frames_centred(truth, self.frame_shots())

    def test_an_app_restart_resumes_from_roll_json(self):
        job = self.make_job()
        job.frame_saved.connect(lambda k, _: job.pause() if k == 2 else None)
        job.start()
        self.run_until(job, State.PAUSE)
        folder = self.folder(job)
        job.shutdown()                                      # the app quits

        again = RollJob.restore(folder, device=lambda: self.client, camera=lambda: self.camera, settle_s=0.5)
        self.addCleanup(again.shutdown)
        again.prompt.connect(lambda pr: self.on_prompt(again, pr))
        self.assertEqual(again.state, State.PAUSE)
        self.assertEqual(again.roll.next_frame, 3)
        again.resume()
        self.run_until(again, State.DONE)
        position = [p for p in self.prompts if p.kind == PromptKind.POSITION]
        self.assertEqual(position[-1].text, "Check that frame 2 is centred in the gate, then click Continue.")
        self.assertEqual(sorted(f.name for f in folder.glob("*.DNG")),
                         [f"Roll_012_F0{n}.DNG" for n in range(1, 7)])
        self.assert_frames_centred(self.sim.film, self.frame_shots())

    def test_a_jam_verdict_pauses_the_scan(self):
        class Jams(s.FixedIncrement):
            def after_move(self, live_frame):
                return s.Correction(None, verdict=s.Verdict.JAM)
        job = RollJob(RollSpec(name="Roll_012", frames=6, output=str(self.tmp)), device=lambda: self.client,
                      camera=lambda: self.camera, strategy=Jams(38.0), settle_s=0.5)
        self.addCleanup(job.shutdown)
        job.prompt.connect(lambda pr: self.on_prompt(job, pr))
        job.start()
        self.run_until(job, State.FAULT)
        self.assertEqual(job.frames_saved, 1, "frame 2 is not taken")
        self.assertIn("The image did not move", job.last_message)

    def test_frame_detection_says_it_is_not_written_yet(self):
        job = self.make_job(strategy=s.DETECT)
        self.assertIsInstance(job.strategy, s.FrameDetection)
        job.start()
        self.run_until(job, State.DONE)
        said = [m for m in self.messages if s.DETECTION_PENDING in m]
        self.assertEqual(len(said), 1)
        self.assertIn("stops after 6 frames", said[0])

    def test_a_changed_exposure_pauses_before_the_next_shot(self):
        job = self.make_job()
        job.frame_saved.connect(lambda k, _: self.camera.set_control("iso", "800") if k == 2 else None)
        job.start()
        self.run_until(job, State.FAULT)
        self.assertEqual(job.frames_saved, 2)
        self.assertIn("exposure changed", job.last_message)


class NotRawTest(Harness):
    raw = False

    def test_a_jpeg_test_still_aborts_before_any_move(self):
        job = self.make_job()
        refused = []
        job.refused.connect(refused.append)
        job.start()
        self.run_until(job, State.IDLE)
        self.assertEqual(len(refused), 1)
        self.assertIn("RAW only", refused[0])
        self.assertEqual(self.sim.film.segments, [], "the film never moved")
        self.assertEqual(list(self.tmp.iterdir()), [])


class UnverifiedTest(Harness):
    pinmap_verified = False

    def test_an_unverified_robolobster_is_refused(self):
        job = self.make_job()
        refused = []
        job.refused.connect(refused.append)
        job.start()
        self.assertEqual(refused, [rj.UNVERIFIED])
        self.assertEqual(self.prompts, [])


class NamesAndStateTest(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="lr-roll-names-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_frame_names_sort_in_frame_order(self):
        self.assertEqual(frame_stem("Roll_012", 7, 36), "Roll_012_F07")
        self.assertEqual(frame_stem("Roll_012", 36, 36), "Roll_012_F36")
        self.assertEqual(frame_stem("Roll_012", 7, 120), "Roll_012_F007")

    def test_next_roll_name(self):
        self.assertEqual(next_roll_name(self.tmp), "Roll_001")
        (self.tmp / "2026-12-01_Roll_011").mkdir()
        (self.tmp / "2026-12-02_Roll_009").mkdir()
        self.assertEqual(next_roll_name(self.tmp), "Roll_012")

    def test_strips(self):
        self.assertEqual(RollSpec("R", frames=36).strips(), [6] * 6)
        self.assertEqual(RollSpec("R", frames=36, frames_per_strip=36).strips(), [36])
        self.assertEqual(RollSpec("R", frames=14, frames_per_strip=6).strips(), [6, 6, 2])
        self.assertEqual(RollSpec("R", frames=14, frames_per_strip=6).strip_of(13), (2, 1, 2))

    def test_state_is_written_atomically_and_reads_back(self):
        spec = RollSpec("Roll_012", frames=36, preset="120 6×7", pitch_mm=77.0)
        state = rj.RollState(spec, str(self.tmp), state=State.FAULT, saved=["Roll_012_F01.NEF"], gate_frame=0)
        rj.write_state(self.tmp, state)
        self.assertEqual(sorted(f.name for f in self.tmp.iterdir()), [".roll.json"], "no temp file left")
        data = json.loads((self.tmp / ".roll.json").read_text(encoding="utf-8"))
        self.assertEqual(data["state"], "FAULT")
        self.assertEqual(data["spec"]["preset"], "120 6×7")
        back = load_state(self.tmp)
        assert back is not None
        self.assertEqual(back.spec, spec)
        self.assertEqual(back.next_frame, 2)

    def test_the_load_move_matches_the_spec_wording(self):
        self.assertAlmostEqual(load_move_mm(70.0, 77.0) - load_move_mm(0.0, 77.0), 70.0)


class ResumeOfferTest(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="lr-roll-offer-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(prefs.settings().remove, rj.ROLL_ACTIVE_KEY)
        self.win = QMainWindow()
        self.page = CapturePage(self.win)
        self.win.setCentralWidget(self.page)
        self.addCleanup(self.win.close)

    def offer(self):
        class Manual:
            client = None
            camera_open = False
        return ResumeOffer(self.page, self.win, Manual())

    def test_an_unfinished_roll_is_offered_in_the_status_bar_and_on_the_page(self):
        folder = self.tmp / "2026-12-17_Roll_012"
        folder.mkdir()
        rj.write_state(folder, rj.RollState(RollSpec("Roll_012"), str(folder), state=State.FAULT,
                                            saved=[f"Roll_012_F{n:02d}.DNG" for n in range(1, 14)]))
        prefs.settings().setValue(rj.ROLL_ACTIVE_KEY, str(folder))
        offer = self.offer()
        offer.schedule()
        wait_until(lambda: offer.state is not None, what="the offer")
        self.assertEqual(self.win.statusBar().currentMessage(), "Roll_012 can be resumed at frame 14.")
        self.assertFalse(self.page.resume_roll_btn.isHidden())
        self.assertEqual(self.page.resume_roll_btn.toolTip(), "Roll_012 can be resumed at frame 14.")

    def test_nothing_is_offered_for_a_finished_roll_or_none(self):
        offer = self.offer()
        self.assertIsNone(offer.check())
        folder = self.tmp / "done"
        folder.mkdir()
        rj.write_state(folder, rj.RollState(RollSpec("Roll_012"), str(folder), state=State.DONE))
        prefs.settings().setValue(rj.ROLL_ACTIVE_KEY, str(folder))
        self.assertIsNone(offer.check())
        self.assertTrue(self.page.resume_roll_btn.isHidden())
        self.assertEqual(self.win.statusBar().currentMessage(), "")


if __name__ == "__main__":
    unittest.main()
