"""The Roll scan panel on the Capture page (lobster_roll/capture/page.py, roll_scan.py) and the hand-off
to Convert (lobster_roll/capture/handoff.py).

The page on its own: which buttons are on in each job state, the questions with Continue, the convert
offer after Stop. `hand_over` on DumbConvert's real window. Then the panel driven end to end on
SimRobolobster and the simulated camera (the RollJob harness of test_roll_job.py), clicked as a person
would. The scan's own end-to-end cases (strips, jams, resume, ...) are in test_roll_scan.py.
"""

import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMainWindow, QPushButton

import support
from lobster_roll import prefs
from lobster_roll.advance import strategy as s
from lobster_roll.capture import roll_job as rj
from lobster_roll.capture import roll_scan as rs
from lobster_roll.capture.handoff import hand_over
from lobster_roll.capture.page import CapturePage, convert_text
from lobster_roll.capture.roll_job import Prompt, PromptKind, RollSpec, State
from lr_tests.test_roll_job import Harness, wait_until
from support import close, close_all, pump, window

MANUAL = ("jogBack10", "jogBack1", "jogForward1", "jogForward10", "advanceFrame", "captureFrame")
ROLL_KEYS = (rs.ROLL_FRAMES_KEY, rj.ROLL_DIR_KEY, rj.ROLL_ACTIVE_KEY, s.PRESET_KEY, s.STRATEGY_KEY, s.LEADER_KEY,
             "advance/presets/35/frames_per_strip", "advance/presets/120-67/frames_per_strip")


def clear_settings():
    store = prefs.settings()
    for key in ROLL_KEYS:
        store.remove(key)


def btn(page: CapturePage, name: str) -> QPushButton:
    b = page.findChild(QPushButton, name)
    assert b is not None, name
    return b


class Page(unittest.TestCase):
    """A Capture page in a window, shown as connected with a camera."""

    def setUp(self):
        clear_settings()
        self.addCleanup(clear_settings)
        self.host = QMainWindow()
        self.page = CapturePage(self.host)
        self.host.setCentralWidget(self.page)
        self.host.resize(1200, 800)
        self.host.show()
        self.addCleanup(self.host.close)
        pump(0.05)

    def connected(self):
        page = self.page
        page.connected, page.camera_ready = True, True
        page._update_buttons()


class RollPanelTest(Page):

    def test_start_needs_the_robolobster_and_the_camera(self):
        self.assertFalse(btn(self.page, "startRollScan").isEnabled())
        self.connected()
        self.assertTrue(btn(self.page, "startRollScan").isEnabled())
        for name in ("pauseRollScan", "stopRollScan", "retakeFrame"):
            with self.subTest(name):
                self.assertFalse(btn(self.page, name).isEnabled(), "no scan to act on")
        self.page.show_estop(True)
        self.assertFalse(btn(self.page, "startRollScan").isEnabled(), "not while the emergency stop is on")

    def test_while_the_scan_runs_the_manual_panel_and_the_fields_are_off(self):
        self.connected()
        page = self.page
        page.show_roll(State.SETTLE)
        self.assertTrue(page.roll_busy)
        for name in MANUAL:
            with self.subTest(name):
                self.assertFalse(btn(page, name).isEnabled(), "nothing moves the film behind the scan")
        self.assertFalse(btn(page, "startRollScan").isEnabled())
        self.assertTrue(all(btn(page, n).isEnabled() for n in ("pauseRollScan", "stopRollScan", "retakeFrame")))
        self.assertEqual(btn(page, "pauseRollScan").text(), "Pause")
        self.assertFalse(page.roll_name_edit.isEnabled())
        self.assertFalse(page.roll_frames.isEnabled())
        self.assertFalse(page.roll_per_strip.isEnabled())

        page.show_roll(State.ADVANCE)
        self.assertFalse(btn(page, "retakeFrame").isEnabled(), "the film is moving on: retake is too late")
        self.assertTrue(btn(page, "stopFilm").isEnabled(), "the Manual panel's Stop is always there")

    def test_a_question_waits_for_continue_and_lets_the_film_be_moved(self):
        self.connected()
        page = self.page
        page.show_roll(State.LOAD)
        page.show_roll_prompt(Prompt(PromptKind.LOAD, "Load the next strip, then click Continue.",
                                     "Strip 2 of 6: 6 frames."))
        self.assertFalse(page.roll_busy)
        self.assertFalse(page.prompt_box.isHidden())
        self.assertEqual(page.prompt_label.text(), "Load the next strip, then click Continue.")
        self.assertEqual(page.prompt_detail.text(), "Strip 2 of 6: 6 frames.")
        self.assertTrue(page.leader_row.isHidden())
        self.assertTrue(btn(page, "rollCancel").isHidden(), "Stop ends a scan that has started")
        self.assertTrue(all(btn(page, n).isEnabled() for n in MANUAL), "the user may move the film to load it")
        self.assertFalse(btn(page, "pauseRollScan").isEnabled(), "the scan already waits")
        answers = []
        page.roll_continue.connect(answers.append)
        btn(page, "rollContinue").click()
        self.assertEqual(answers, [None])

        page.set_moving(True)
        self.assertFalse(btn(page, "rollContinue").isEnabled(), "not while a jog is moving the film")

    def test_the_leader_question_sends_the_leader_used(self):
        page = self.page
        page.show_roll(State.ARM)
        page.show_roll_prompt(Prompt(PromptKind.LEADER, "Add a leader of at least 70 mm.",
                                     "How long is the leader you spliced on?", leader_needed_mm=70.0,
                                     leader_mm=80.0))
        self.assertFalse(page.leader_row.isHidden())
        self.assertEqual(page.leader_used.value(), 80.0)
        self.assertFalse(btn(page, "rollCancel").isHidden(), "nothing has moved yet: Cancel ends it")
        answers = []
        page.roll_continue.connect(answers.append)
        page.leader_used.set_value(90.0)
        btn(page, "rollContinue").click()
        self.assertEqual(answers, [90.0])
        cancels = []
        page.roll_cancel.connect(lambda: cancels.append(True))
        btn(page, "rollCancel").click()
        self.assertEqual(cancels, [True])

    def test_pause_becomes_resume_while_the_scan_is_held(self):
        self.connected()
        page = self.page
        pauses, resumes = [], []
        page.roll_pause.connect(lambda: pauses.append(True))
        page.roll_resume.connect(lambda: resumes.append(True))
        page.show_roll(State.CAPTURE)
        btn(page, "pauseRollScan").click()
        page.show_roll(State.FAULT)
        page.show_roll_fault("The Robolobster stopped answering. Click Resume to connect again.")
        self.assertEqual(btn(page, "pauseRollScan").text(), "Resume")
        self.assertFalse(page.roll_fault.isHidden())
        self.assertTrue(all(btn(page, n).isEnabled() for n in MANUAL[:-1]), "the film can be checked by hand")
        btn(page, "pauseRollScan").click()
        self.assertEqual((pauses, resumes), ([True], [True]))
        page.show_roll(State.SETTLE)
        self.assertTrue(page.roll_fault.isHidden(), "the fault goes once the scan carries on")

    def test_after_stop_the_frames_scanned_can_be_converted(self):
        page = self.page
        self.assertTrue(btn(page, "convertScanned").isHidden())
        page.offer_convert(14)
        self.assertFalse(btn(page, "convertScanned").isHidden())
        self.assertEqual(btn(page, "convertScanned").text(), "Convert the 14 frames scanned")
        self.assertEqual(convert_text(1), "Convert the 1 frame scanned")
        page.offer_convert(0)
        self.assertTrue(btn(page, "convertScanned").isHidden(), "nothing to convert")

    def test_typing_a_roll_name_does_not_move_the_film_or_capture(self):
        self.connected()
        page = self.page
        page.set_active(True)
        asked = []
        page.capture.connect(lambda: asked.append("capture"))
        page.advance.connect(lambda: asked.append("advance"))
        page.jog.connect(lambda mm: asked.append(f"jog {mm:g}"))
        self.host.activateWindow()
        page.roll_name_edit.setFocus()
        pump(0.05)
        page.roll_name_edit.clear()
        QTest.keyClicks(page.roll_name_edit, "Rome 2")
        for key in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Return):
            QTest.keyClick(page.roll_name_edit, key)
        pump(0.05)
        self.assertEqual(asked, [])
        self.assertEqual(page.roll_name(), "Rome 2")

    def test_progress_has_its_own_line_under_the_panel(self):
        page = self.page
        self.assertIsNot(page.roll_progress, getattr(self.host, "roll_progress", None))
        panel = btn(page, "startRollScan").parentWidget()
        assert panel is not None
        column = panel.parentWidget()
        self.assertIs(page.roll_progress.parentWidget(), column)
        assert column is not None
        lay = column.layout()
        assert lay is not None
        self.assertEqual(lay.indexOf(page.roll_progress), lay.indexOf(panel) + 1, "right under the Roll scan panel")


class SummaryTest(Page):

    def test_the_summary_says_format_distance_strips_and_leader(self):
        self.assertEqual(rs.advance_summary(RollSpec("R", frames=36)),
                         "35 mm film, 38 mm a frame. 6 strips of 6, no leader.")
        self.assertEqual(rs.advance_summary(RollSpec("R", frames=10, frames_per_strip=2, pitch_mm=77.0,
                                                     preset="120 6×7")),
                         "120 6×7 film, 77 mm a frame. 5 strips of 2, 70 mm leader.")
        self.assertEqual(rs.advance_summary(RollSpec("R", frames=14)),
                         "35 mm film, 38 mm a frame. 2 strips of 6 and one of 2, 70 mm leader.")
        self.assertEqual(rs.advance_summary(RollSpec("R", frames=6, strategy=s.DETECT)),
                         "35 mm film, 38 mm a frame. One strip of 6, no leader. "
                         "Detect is not ready yet: the film moves by the distance.")

    def test_roll_names_are_safe_for_files(self):
        self.assertEqual(rs.clean_roll_name("  Holiday/Rome: day 2 "), "Holiday-Rome- day 2")
        self.assertEqual(rs.clean_roll_name(".hidden"), "hidden")
        self.assertEqual(rs.clean_roll_name(" ... "), "")

    def test_the_fields_are_saved_and_frames_per_strip_is_the_formats(self):
        tmp = Path(tempfile.mkdtemp(prefix="lr-roll-fields-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        rj.set_roll_dir(tmp)
        (tmp / "2026-12-01_Roll_004").mkdir()
        manual = SimpleNamespace(client=None, camera=None)
        scan = rs.RollScan(self.page, self.host, manual)
        page = self.page
        self.assertEqual(page.roll_name(), "Roll_005", "one more than the rolls already in the Output folder")
        self.assertEqual(page.roll_frames.value(), 36)
        self.assertEqual(page.roll_per_strip.value(), 6)

        page.roll_frames.set_value(12, emit=True)
        page.roll_per_strip.set_value(4, emit=True)
        self.assertEqual(rs.roll_frames(), 12)
        self.assertEqual(s.preset_frames_per_strip("35 mm"), 4)
        self.assertEqual(page.roll_summary.text(), "35 mm film, 38 mm a frame. 3 strips of 4, 70 mm leader.")

        s.set_selected_preset("120 6×7")             # changed on the Settings page
        page.set_active(True)
        self.assertEqual(page.roll_per_strip.value(), 2)
        self.assertTrue(page.roll_summary.text().startswith("120 6×7 film, 77 mm a frame."))
        self.assertIsNone(scan.job)


class HandOverTest(unittest.TestCase):
    """hand_over() on DumbConvert's window: one roll, titled with the roll's name, on the Convert tab."""

    def setUp(self):
        self.win = window()
        self.addCleanup(close_all)
        self.addCleanup(close, self.win)
        self.tmp = Path(tempfile.mkdtemp(prefix="lr-handoff-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def roll_folder(self, frames=3) -> Path:
        folder = self.tmp / "2026-12-17_Roll_012"
        (folder / rj.SUPERSEDED).mkdir(parents=True)
        (folder / rj.LIVEVIEW).mkdir()
        src = sorted(support.test_roll(4).iterdir())
        for n in range(1, frames + 1):
            shutil.copy(src[n - 1], folder / f"Roll_012_F{n:02d}.tif")
        shutil.copy(src[3], folder / rj.SUPERSEDED / "Roll_012_F02_take1.tif")
        shutil.copy(src[3], folder / rj.LIVEVIEW / "test.tif")
        (folder / rj.STATE_FILE).write_text("{}", encoding="utf-8")
        return folder

    def test_the_roll_goes_to_convert_under_its_own_name(self):
        win = self.win
        win.set_tab(4)
        folder = self.roll_folder()
        group = hand_over(win, folder, "Roll_012")
        pump(0.1)
        self.assertIsNotNone(group)
        self.assertEqual(len(win.groups), 1)
        self.assertIs(win.group, group)
        self.assertEqual(group.name, "Roll_012", "the roll's name, not the dated folder's")
        self.assertEqual([ph.path.name for ph in group.photos], ["Roll_012_F01.tif", "Roll_012_F02.tif",
                                                                  "Roll_012_F03.tif"])
        self.assertEqual(win.main_stack.currentIndex(), 0)
        self.assertTrue(win.tab_buttons[0].isChecked(), "the Convert tab is shown")
        support.idle(win)

    def test_an_empty_folder_is_not_renamed_or_shown(self):
        win = self.win
        win.set_tab(4)
        folder = self.tmp / "2026-12-17_Roll_013"
        folder.mkdir()
        self.assertIsNone(hand_over(win, folder, "Roll_013"))
        self.assertEqual(win.groups, [])
        self.assertTrue(win.tab_buttons[4].isChecked(), "the Capture tab stays")


class _Manual(QObject):
    devices_ready = Signal()

    def __init__(self, client, camera):
        super().__init__()
        self.client, self.camera, self.camera_open = client, camera, True

    def connect_device(self):
        pass


class RollScanTest(Harness):
    """The panel clicked as a person would, on the simulators; the hand-off recorded."""

    def setUp(self):
        super().setUp()
        clear_settings()
        self.addCleanup(clear_settings)
        rj.set_roll_dir(self.tmp)
        rs.set_roll_frames(6)
        self.host = QMainWindow()
        self.page = CapturePage(self.host)
        self.host.setCentralWidget(self.page)
        self.host.resize(1200, 800)
        self.host.show()
        self.addCleanup(self.host.close)
        self.page.connected, self.page.camera_ready = True, True
        self.page._update_buttons()
        self.handed: list[tuple] = []
        self.scan = rs.RollScan(self.page, self.host, _Manual(self.client, self.camera),
                                job_kwargs={"settle_s": 0.5},
                                hand_over=lambda win, folder, name: self.handed.append((win, folder, name)))
        self.addCleanup(self.scan.shutdown)
        self.busy_moves_on: list[bool] = []
        self.page.roll_name_edit.setText("Roll_012")

    def answer_prompts_until(self, *states: State):
        """Click Continue on every question, as the user would, until the job is in one of `states`."""
        def step():
            job = self.scan.job
            page = self.page
            if page.roll_prompt is not None and btn(page, "rollContinue").isEnabled():
                btn(page, "rollContinue").click()
            if job is not None and job.state == State.SETTLE:
                self.busy_moves_on.append(btn(page, "advanceFrame").isEnabled() or
                                          btn(page, "captureFrame").isEnabled())
            return job is not None and job.state in states
        wait_until(step, what=f"the scan to reach {', '.join(states)}")

    def status(self) -> str:
        return self.host.statusBar().currentMessage()

    def test_start_scans_the_roll_and_hands_it_to_convert(self):
        btn(self.page, "startRollScan").click()
        job = self.scan.job
        assert job is not None
        self.assertEqual(self.page.prompt_label.text(), s.FILM_PARTS_CHECK)
        statuses = []
        job.message.connect(lambda _t: statuses.append(self.status()))
        self.answer_prompts_until(State.DONE)

        folder = self.folder(job)
        self.assertEqual(self.handed, [(self.host, folder, "Roll_012")], "handed over once, under its name")
        self.assertEqual(sorted(f.name for f in folder.glob("*.DNG")),
                         [f"Roll_012_F0{n}.DNG" for n in range(1, 7)])
        self.assertIn("Scanning frame 6 of 6…", statuses)
        self.assertIn("Load the first strip, leader first, then click Continue.", statuses)
        self.assertEqual(self.status(), "Roll scanned: 6 frames.")
        self.assertTrue(self.busy_moves_on and not any(self.busy_moves_on),
                        "Manual's moves and Capture Frame stay off while a frame is scanned")
        self.assertEqual(self.page.roll_progress.label.text(), "Roll_012: roll scanned")
        self.assertEqual(self.page.roll_name(), "Roll_013", "the next roll's name is suggested")
        self.assertTrue(btn(self.page, "startRollScan").isEnabled())
        self.assertTrue(btn(self.page, "advanceFrame").isEnabled())
        self.assertTrue(self.page.prompt_box.isHidden())

    def test_stop_offers_to_convert_the_frames_scanned(self):
        self.page.roll_name_edit.setText("Holiday")
        btn(self.page, "startRollScan").click()
        job = self.scan.job
        assert job is not None
        job.frame_saved.connect(lambda k, _p: btn(self.page, "stopRollScan").click() if k == 2 else None)
        self.answer_prompts_until(State.STOPPED)

        convert = btn(self.page, "convertScanned")
        self.assertFalse(convert.isHidden())
        self.assertEqual(convert.text(), "Convert the 2 frames scanned")
        self.assertEqual(self.handed, [], "nothing goes to Convert by itself after Stop")
        self.assertEqual(self.page.roll_progress.label.text(), "Holiday: stopped after 2 frames")
        convert.click()
        self.assertEqual(self.handed, [(self.host, self.folder(job), "Holiday")])
        self.assertTrue(convert.isHidden())

    def test_a_refused_start_leaves_the_panel_ready_again(self):
        s.set_selected_preset("120 6×7")
        s.set_preset_frames_per_strip("120 6×7", 1)  # 77 mm + 70 mm leader: too short to cross
        self.scan.refresh()
        btn(self.page, "startRollScan").click()
        wait_until(lambda: self.scan.job is not None and self.scan.job.state == State.IDLE, what="the refusal")
        self.assertTrue(self.status().startswith("This strip is too short to cross between the rollers."))
        self.assertTrue(btn(self.page, "startRollScan").isEnabled())
        self.assertTrue(self.page.prompt_box.isHidden())
        self.assertEqual(list(self.tmp.iterdir()), [], "no folder is left behind")

    def test_pause_and_resume_from_the_panel(self):
        btn(self.page, "startRollScan").click()
        job = self.scan.job
        assert job is not None
        job.frame_saved.connect(lambda k, _p: btn(self.page, "pauseRollScan").click() if k == 3 else None)
        self.answer_prompts_until(State.PAUSE)
        self.assertEqual(btn(self.page, "pauseRollScan").text(), "Resume")
        self.assertEqual(job.frames_saved, 3)
        self.assertTrue(btn(self.page, "advanceFrame").isEnabled(), "the film can be moved by hand while paused")
        btn(self.page, "pauseRollScan").click()
        self.answer_prompts_until(State.DONE)
        self.assertEqual(job.frames_saved, 6)
        self.assertEqual(len(self.handed), 1)


if __name__ == "__main__":
    unittest.main()
