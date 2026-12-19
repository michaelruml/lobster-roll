"""Roll scan end to end: `RollJob` (lobster_roll/capture/roll_job.py), the Roll scan panel's controller
(roll_scan.py), `hand_over` (handoff.py) and the "image did not move" check (advance/motion_check.py),
on SimRobolobster and SimulatedCamera sharing one `FilmTruth`, with the client and the simulator on one
VirtualClock (the harness of test_roll_job.py).

Where the film really is comes from the film truth and the camera's shots, never from the job: every
frame's position is checked against `FilmTruth.frame_centre_mm`, and the spacing between frames
against the pitch. Which section holds the film at each frame is read from the film truth too, so the
hand-over from the first section to the second is seen happening, not assumed.
"""

import unittest
from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QMainWindow, QPushButton

import support
from dumbconvert.app import MainWindow
from lobster_roll.advance import motion_check
from lobster_roll.advance.strip import load_move_mm
from lobster_roll.camera.simulated import SimulatedCamera
from lobster_roll.capture import handoff
from lobster_roll.capture import roll_job as rj
from lobster_roll.capture import roll_scan as rs
from lobster_roll.capture.page import CapturePage
from lobster_roll.capture.roll_job import SHORT_STRIP_WARNING, PromptKind, ResumeOffer, RollJob, State
from lr_tests.test_roll_job import TOL_MM, Harness, exact_film, wait_until
from support import close, close_all, window

TOP_LEVEL = {".roll.json", "superseded", "liveview"}


class _Manual(QObject):
    """Manual mode as RollScan and ResumeOffer see it: the client and the camera worker, connected."""

    devices_ready = Signal()

    def __init__(self, client, camera):
        super().__init__()
        self.client, self.camera, self.camera_open = client, camera, True

    def connect_device(self):
        pass


class Scan(Harness):
    """The RollJob harness, plus what the film truth says at every saved frame."""

    def setUp(self):
        super().setUp()
        self.films: list = []                       # strips the user feeds in at the second LOAD and later
        self.next_film = lambda: self.films.pop(0)
        self.set_up_rollers()

    def track(self, job: RollJob) -> list[tuple[int, float, str, list[str]]]:
        """(frame, film offset, which section holds it, the truth's segments so far) at each saved frame,
        read while the film still stands at that frame."""
        seen = []

        def saved(k, _path):
            truth = self.sim.film
            seen.append((k, truth.film_offset_mm(), truth.holders(), [seg.holders for seg in truth.segments]))
        job.frame_saved.connect(saved)
        return seen

    def assert_spacing(self, shots, pitch: float):
        for n, (a, b) in enumerate(zip(shots, shots[1:]), 2):
            with self.subTest(spacing_to_frame=n):
                self.assertAlmostEqual(self.offset(b) - self.offset(a), pitch, delta=TOL_MM)

    def top_level(self, folder: Path) -> set[str]:
        return {f.name for f in folder.iterdir()}


class StripTest(Scan):

    def test_a_6_frame_35_mm_strip_is_scanned_across_the_hand_over(self):
        truth = self.sim.film
        self.assertEqual(truth.length_mm, 228.0)
        job = self.make_job()
        seen = self.track(job)
        job.start()
        self.run_until(job, State.DONE)

        shots = self.frame_shots()
        self.assertEqual(len(shots), 6)
        self.assert_frames_centred(truth, shots)
        self.assert_spacing(shots, 38.0)
        self.assertEqual([h for _, _, h, _ in seen], ["first"] * 3 + ["second"] * 3,
                         "frames 1-3 in the first section's grip, 4-6 in the second's")
        self.assertEqual(seen[2][3], ["first"])
        self.assertEqual(seen[3][3], ["first", "both", "second"],
                         "handed from the first section to the second between frames 3 and 4")
        self.assertEqual(self.top_level(self.folder(job)), TOP_LEVEL | {f"Roll_012_F0{n}.DNG" for n in range(1, 7)})

    def test_36_frames_on_six_cut_strips(self):
        self.films = [exact_film() for _ in range(5)]
        strips = [self.sim.film, *self.films]
        job = self.make_job(frames=36, frames_per_strip=6)
        states = []
        job.state_changed.connect(states.append)
        job.start()
        self.run_until(job, State.DONE)

        self.assertEqual(states.count("LOAD"), 6, "one LOAD for each strip")
        loads = [p for p in self.prompts if p.kind == PromptKind.LOAD]
        self.assertEqual([p.frame for p in loads], [1, 7, 13, 19, 25, 31])
        self.assertEqual([p.detail for p in loads[:2]], ["Strip 1 of 6: 6 frames.", "Strip 2 of 6: 6 frames."])
        self.assertEqual(self.films, [], "every strip was fed in")

        folder = self.folder(job)
        frames = [f"Roll_012_F{n:02d}.DNG" for n in range(1, 37)]
        self.assertEqual(self.top_level(folder), TOP_LEVEL | set(frames), "nothing else at the top level")
        self.assertTrue((folder / "superseded").is_dir())
        self.assertTrue((folder / "liveview").is_dir())
        self.assertEqual(MainWindow._images_in([folder]), [folder / name for name in frames],
                         "Convert takes exactly the 36 frames, in frame order")
        shots = self.frame_shots()
        self.assertEqual(len(shots), 36)
        for i, truth in enumerate(strips):
            with self.subTest(strip=i + 1):
                strip = shots[6 * i:6 * i + 6]
                self.assert_frames_centred(truth, strip)
                self.assert_spacing(strip, 38.0)
                self.assertIn("both", [seg.holders for seg in truth.segments])
        self.assertEqual(self.saved(folder).saved, frames)

    def test_36_frames_on_one_long_strip(self):
        truth = exact_film(frames=36)
        self.sim.film = truth
        job = self.make_job(frames=36, frames_per_strip=36)
        states = []
        job.state_changed.connect(states.append)
        job.start()
        self.run_until(job, State.DONE)

        self.assertEqual(states.count("LOAD"), 1, "one strip, loaded once")
        self.assertNotIn(PromptKind.LEADER, [p.kind for p in self.prompts], "1368 mm needs no leader")
        shots = self.frame_shots()
        self.assertEqual(len(shots), 36)
        self.assert_frames_centred(truth, shots)
        self.assert_spacing(shots, 38.0)
        folder = self.folder(job)
        self.assertEqual(MainWindow._images_in([folder]),
                         [folder / f"Roll_012_F{n:02d}.DNG" for n in range(1, 37)])

    def test_a_6x7_strip_with_a_70_mm_leader_crosses_to_the_second_section(self):
        truth = exact_film(frames=2, pitch=77.0, leader=70.0)
        self.sim.film = truth
        self.leader_answer = 70.0
        job = self.make_job(frames=2, frames_per_strip=2, pitch_mm=77.0, preset="120 6×7", leader_mm=70.0)
        seen = self.track(job)
        job.start()
        self.run_until(job, State.DONE)

        shots = self.frame_shots()
        self.assertEqual(len(shots), 2)
        self.assert_frames_centred(truth, shots)
        self.assertAlmostEqual(self.offset(shots[0]), 70.0 + 77.0 / 2, delta=TOL_MM,
                               msg="frame 1 sits behind the leader")
        self.assert_spacing(shots, 77.0)
        self.assertAlmostEqual(load_move_mm(70.0, 77.0) - load_move_mm(0.0, 77.0), 70.0)
        self.assertEqual([h for _, _, h, _ in seen], ["both", "second"])
        self.assertEqual(seen[-1][3], ["first", "both", "second"],
                         "the 154 mm strip went from the first section to the second")


class StripLengthTest(Scan):
    """strip + leader: under 215 mm refused, 215-228 mm warned, 228 mm and more nothing."""

    def run_6x7(self, leader: float) -> tuple[RollJob, list[str], list[str]]:
        self.sim.film = exact_film(frames=2, pitch=77.0, leader=leader)
        self.leader_answer = leader
        job = self.make_job(frames=2, frames_per_strip=2, pitch_mm=77.0, preset="120 6×7", leader_mm=leader)
        warnings, refused = [], []
        job.warning.connect(warnings.append)
        job.refused.connect(refused.append)
        job.start()
        self.run_until(job, State.DONE, State.IDLE)
        return job, warnings, refused

    def test_under_215_mm_is_refused_before_any_move(self):
        job, warnings, refused = self.run_6x7(60.0)        # 154 + 60 = 214 mm
        self.assertEqual(job.state, State.IDLE)
        self.assertEqual(refused, ["This strip is too short to cross between the rollers. "
                                   "Add a leader of at least 70 mm."])
        self.assertEqual(self.prompts, [])
        self.assertEqual(self.sim.film.segments, [], "the film never moved")
        self.assertEqual(self.sim.pos_mm, 0.0)
        self.assertEqual(list(self.tmp.iterdir()), [])

    def test_215_to_228_mm_warns_that_the_hand_over_has_little_margin(self):
        job, warnings, refused = self.run_6x7(70.0)        # 224 mm
        self.assertEqual(job.state, State.DONE)
        self.assertEqual(refused, [])
        self.assertEqual(warnings, [SHORT_STRIP_WARNING])
        leader = [p for p in self.prompts if p.kind == PromptKind.LEADER]
        self.assertEqual([p.text for p in leader], ["Add a leader of at least 70 mm."])
        self.assertIn(SHORT_STRIP_WARNING, leader[0].detail)

    def test_228_mm_and_more_shows_nothing(self):
        job, warnings, refused = self.run_6x7(80.0)        # 234 mm: a leader is needed, no warning
        self.assertEqual(job.state, State.DONE)
        self.assertEqual((warnings, refused), ([], []))
        self.assertNotIn(SHORT_STRIP_WARNING, self.prompts[1].detail)

    def test_a_228_mm_strip_needs_no_leader_and_shows_nothing(self):
        job = self.make_job(frames=6)                      # 6 frames of 35 mm
        warnings = []
        job.warning.connect(warnings.append)
        job.start()
        self.run_until(job, State.DONE)
        self.assertEqual(warnings, [])
        self.assertEqual([p.kind for p in self.prompts], [PromptKind.FILM_PARTS, PromptKind.LOAD])
        self.assertNotIn(SHORT_STRIP_WARNING, self.messages)


class FaultTest(Scan):

    def test_a_disconnect_at_frame_10_pauses_and_resume_completes(self):
        self.films = [exact_film()]
        strips = [self.sim.film, self.films[0]]
        job = self.make_job(frames=12, frames_per_strip=6)
        faults = []
        job.faulted.connect(faults.append)
        job.frame_saved.connect(lambda k, _: self.sim.inject("disconnect", at_mm=10.0) if k == 10 else None)
        self.hold.add(PromptKind.POSITION)
        job.start()
        self.run_until(job, State.FAULT)

        self.assertEqual(faults, ["The Robolobster disconnected. Plug it in again, then click Resume."])
        self.assertEqual(job.frames_saved, 10)
        saved = self.saved(self.folder(job))
        self.assertEqual((saved.state, saved.gate_frame), (State.FAULT, 0), "position unknown after the cut")
        self.assertEqual(rj.active_roll(), self.folder(job))

        job.resume()                                       # plugged in again: hello over a new link
        wait_until(lambda: self.prompts[-1].kind == PromptKind.POSITION, what="the position question")
        self.assertEqual(self.prompts[-1].text, "Check that frame 11 is centred in the gate, then click Continue.")
        truth = self.sim.film
        self.client.move_mm(truth.frame_centre_mm(5) - truth.film_offset_mm()).wait()   # frame 11 = 5th on strip 2
        job.answer()
        self.run_until(job, State.DONE)

        self.assertEqual(job.frames_saved, 12)
        shots = self.frame_shots()
        self.assertEqual(len(shots), 12)
        self.assert_frames_centred(strips[0], shots[:6])
        self.assert_frames_centred(strips[1], shots[6:], first=1)
        self.assertEqual(sorted(f.name for f in self.folder(job).glob("*.DNG")),
                         [f"Roll_012_F{n:02d}.DNG" for n in range(1, 13)])

    def test_an_app_restart_resumes_from_roll_json(self):
        self.films = [exact_film()]
        strips = [self.sim.film, self.films[0]]
        job = self.make_job(frames=12, frames_per_strip=6)
        job.frame_saved.connect(lambda k, _: job.pause() if k == 8 else None)
        job.start()
        self.run_until(job, State.PAUSE)
        folder = self.folder(job)
        job.shutdown()                                     # the app quits
        state = self.saved(folder)
        self.assertEqual((state.state, len(state.saved), state.gate_frame), (State.PAUSE, 8, 8))

        # The app starts again: a new Capture page, the offer, the panel's controller.
        host = QMainWindow()
        page = CapturePage(host)
        host.setCentralWidget(page)
        host.show()
        self.addCleanup(host.close)
        page.connected, page.camera_ready = True, True
        page._update_buttons()
        manual = _Manual(self.client, self.camera)
        offer = ResumeOffer(page, host, manual, job_kwargs={"settle_s": 0.5})
        handed = []
        scan = rs.RollScan(page, host, manual, offer, job_kwargs={"settle_s": 0.5},
                           hand_over=lambda win, f, name: handed.append((f, name)))
        self.addCleanup(scan.shutdown)
        offer.schedule()
        wait_until(lambda: offer.state is not None, what="the resume offer")
        self.assertEqual(host.statusBar().currentMessage(), "Roll_012 can be resumed at frame 9.")
        self.assertFalse(page.resume_roll_btn.isHidden())

        page.resume_roll_btn.click()
        again = scan.job
        assert again is not None and again is offer.job
        self.addCleanup(again.shutdown)
        positions = []
        again.prompt.connect(positions.append)

        def answer():
            box = page.findChild(QPushButton, "rollContinue")
            if page.roll_prompt is not None and box is not None and box.isEnabled():
                box.click()
            return again.state == State.DONE
        wait_until(answer, what="the resumed roll to finish")

        self.assertEqual([p.text for p in positions if p.kind == PromptKind.POSITION],
                         ["Check that frame 8 is centred in the gate, then click Continue."])
        self.assertEqual(handed, [(folder, "Roll_012")], "handed to Convert once, under its name")
        self.assertEqual(sorted(f.name for f in folder.glob("*.DNG")),
                         [f"Roll_012_F{n:02d}.DNG" for n in range(1, 13)])
        shots = self.frame_shots()
        self.assertEqual(len(shots), 12)
        self.assert_frames_centred(strips[0], shots[:6])
        self.assert_frames_centred(strips[1], shots[6:])
        self.assertIsNone(rj.active_roll())

    def test_a_retake_moves_the_old_file_into_superseded(self):
        job = self.make_job()
        first = {}

        def saved(k, path):
            if k == 3 and not first:
                first["bytes"] = path.read_bytes()
                self.assertTrue(job.retake(), "frame 3 is still in the gate")
        job.frame_saved.connect(saved)
        job.start()
        self.run_until(job, State.DONE)

        folder = self.folder(job)
        self.assertEqual(sorted(f.name for f in (folder / "superseded").iterdir()), ["Roll_012_F03_take1.DNG"])
        self.assertEqual((folder / "superseded" / "Roll_012_F03_take1.DNG").read_bytes(), first["bytes"])
        self.assertNotEqual((folder / "Roll_012_F03.DNG").read_bytes(), first["bytes"], "the new take")
        self.assertEqual(self.saved(folder).superseded, ["superseded/Roll_012_F03_take1.DNG"])
        self.assertEqual(MainWindow._images_in([folder]),
                         [folder / f"Roll_012_F0{n}.DNG" for n in range(1, 7)], "one file per frame")
        shots = self.frame_shots()
        self.assertEqual(len(shots), 7)
        self.assertAlmostEqual(self.offset(shots[2]), self.offset(shots[3]), delta=TOL_MM,
                               msg="the film did not move between the two takes")
        self.assert_frames_centred(self.sim.film, shots[:3] + shots[4:])


class NotRawTest(Scan):
    raw = False

    def test_a_non_raw_test_still_aborts_before_any_move(self):
        job = self.make_job()
        refused = []
        job.refused.connect(refused.append)
        job.start()
        self.run_until(job, State.IDLE)
        self.assertEqual(len(refused), 1)
        self.assertIn("RAW only", refused[0])
        self.assertEqual([p.kind for p in self.prompts], [PromptKind.FILM_PARTS], "the test still comes first")
        self.assertEqual(self.sim.film.segments, [], "the film never moved")
        self.assertEqual(self.sim.pos_mm, 0.0)
        self.assertEqual(list(self.tmp.iterdir()), [], "no folder is left behind")
        self.assertIsNone(rj.active_roll())


class LiveViewScan(Scan):
    """With live view on, as on the Capture page: the "image did not move" check looks at every move."""

    def open_camera(self, _info):
        return SimulatedCamera(self.sim.film_offset_mm, raw=self.raw)

    def setUp(self):
        super().setUp()
        self.camera.start_live_view()
        wait_until(lambda: self.camera.live_view_running and self.camera.frames_shown > 0, what="live view")
        self.differences: list[float | None] = []

    def make_job(self, **spec) -> RollJob:
        job = super().make_job(**spec)

        def frame_check(before, after):
            self.differences.append(motion_check.difference(before, after))
            return motion_check.check(before, after)
        job.frame_check = frame_check
        return job

    def test_every_move_is_seen_to_move_the_picture(self):
        job = self.make_job()
        job.start()
        self.run_until(job, State.DONE)
        self.assertEqual(len(self.differences), 5, "one look after each frame-to-frame move")
        for n, d in enumerate(self.differences, 2):
            with self.subTest(frame=n):
                assert d is not None, "live frames from before and after the move"
                self.assertGreater(d, motion_check.THRESHOLD * 3)
        self.assert_frames_centred(self.sim.film, self.frame_shots())

    def test_the_default_check_is_the_motion_check(self):
        job = RollJob(rj.RollSpec("R"), device=lambda: None, camera=lambda: None)
        self.addCleanup(job.shutdown)
        self.assertIs(job.frame_check, motion_check.check)

    def test_a_jam_mid_roll_is_caught_by_the_image_did_not_move_check(self):
        job = self.make_job()
        faults = []
        job.faulted.connect(faults.append)
        job.frame_saved.connect(lambda k, _: self.sim.inject("jam") if k == 3 else None)
        self.hold.add(PromptKind.POSITION)
        job.start()
        self.run_until(job, State.FAULT)

        truth = self.sim.film
        self.assertTrue(truth.jammed)
        self.assertEqual(faults, ["The image did not move: the film may be jammed or slipping. "
                                  "Check the film, then click Resume."])
        self.assertEqual(job.frames_saved, 3, "frame 4 is not taken")
        self.assertEqual(len(self.frame_shots()), 3)
        self.assertAlmostEqual(truth.film_offset_mm(), truth.frame_centre_mm(3), delta=TOL_MM,
                               msg="the device said done, but the film stayed at frame 3")
        self.assertEqual(self.differences[-1], 0.0)

        self.sim.clear("jam")                              # the user frees the film
        job.resume()
        wait_until(lambda: self.prompts[-1].kind == PromptKind.POSITION, what="the position question")
        self.assertEqual(self.prompts[-1].text, "Check that frame 4 is centred in the gate, then click Continue.")
        self.client.move_mm(truth.frame_centre_mm(4) - truth.film_offset_mm()).wait()
        job.answer()
        self.run_until(job, State.DONE)
        self.assertEqual(job.frames_saved, 6)
        self.assert_frames_centred(truth, self.frame_shots())


class HandOverTest(Scan):
    """The finished roll goes to DumbConvert's real window: once, under the roll's name, on Convert."""

    def test_the_scanned_roll_is_handed_to_convert_once_under_its_name(self):
        win = window()
        self.addCleanup(close_all)
        self.addCleanup(close, win)
        win.set_tab(4)
        rj.set_roll_dir(self.tmp)
        self.addCleanup(rj.set_roll_dir, None)
        rs.set_roll_frames(6)
        self.addCleanup(support.qapp.processEvents)
        host = QMainWindow()
        page = CapturePage(host)
        host.setCentralWidget(page)
        host.show()
        self.addCleanup(host.close)
        page.connected, page.camera_ready = True, True
        page._update_buttons()
        calls = []

        def hand_over(main_window, folder, name):
            calls.append((folder, name))
            return handoff.hand_over(main_window, folder, name)
        scan = rs.RollScan(page, win, _Manual(self.client, self.camera), job_kwargs={"settle_s": 0.5},
                           hand_over=hand_over)
        self.addCleanup(scan.shutdown)
        page.roll_name_edit.setText("Roll_012")
        start = page.findChild(QPushButton, "startRollScan")
        assert start is not None
        start.click()
        job = scan.job
        assert job is not None

        def answer():
            box = page.findChild(QPushButton, "rollContinue")
            if page.roll_prompt is not None and box is not None and box.isEnabled():
                box.click()
            return job.state == State.DONE
        wait_until(answer, what="the roll to finish")
        support.pump(0.1)

        folder = self.folder(job)
        self.assertRegex(folder.name, r"^\d{4}-\d{2}-\d{2}_Roll_012$")
        self.assertEqual(calls, [(folder, "Roll_012")], "hand_over is called once")
        self.assertEqual(len(win.groups), 1)
        group = win.group
        assert group is not None
        self.assertEqual(group.name, "Roll_012", "the roll's name, not the dated folder's")
        self.assertNotEqual(group.name, folder.name)
        self.assertEqual([ph.path.name for ph in group.photos], [f"Roll_012_F0{n}.DNG" for n in range(1, 7)])
        self.assertEqual(win.main_stack.currentIndex(), 0)
        self.assertTrue(win.tab_buttons[0].isChecked(), "the Convert tab is shown")
        support.idle(win)


if __name__ == "__main__":
    unittest.main()
