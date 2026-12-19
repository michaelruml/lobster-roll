"""The live view's overlay and the fine jog (phase 09B): the centre line and the frame outline over the
Capture page's live view, scaled from the set-up's measurement or the frame finder; the page's keys (← →
1 mm, Shift 10 mm, Alt about 0.02 mm), Return confirming a centring question only while one is asked, and
C asking to re-centre only while a scan runs. The overlay's own drawing is checked in pixels."""

import io
import unittest

import numpy as np
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMainWindow

from lr_tests.centring import FINE_MM
from lobster_roll import prefs
from lobster_roll.advance.strategy import PRESETS, set_selected_preset
from lobster_roll.calibration.check import frame_px_per_mm
from lobster_roll.camera.simulated import FORMATS, SimulatedCamera
from lobster_roll.capture import manual
from lobster_roll.capture.page import CENTRING_PROMPTS, FINE_JOG_MM, CapturePage, LiveView
from lobster_roll.capture.roll_job import Prompt, PromptKind, State
from lobster_roll.device.clock import VirtualClock
from lobster_roll.sim.robolobster import FilmTruth, SimRobolobster
from lr_tests.test_capture_page import hello
from lr_tests.test_manual_mode import Harness, wait_until
import support
from support import close, close_all, pump, window

POSITION = Prompt(PromptKind.POSITION, "Is frame 4 centred in the gate?")
LOAD = Prompt(PromptKind.LOAD, "Load the next strip.")
GREY = "#808080"


def flat(w: int = 600, h: int = 400, colour: str = GREY) -> QImage:
    img = QImage(w, h, QImage.Format.Format_RGB32)
    img.fill(QColor(colour))
    return img


def frame_picture(w: int = 600, h: int = 400, frame_px: int = 360, seed: int = 0) -> QImage:
    """A bright, even gate with one textured frame `frame_px` wide in the middle: what the finder reads."""
    a = np.full((h, w), 230, np.uint8)
    rng = np.random.default_rng(seed)
    lo = (w - frame_px) // 2
    a[:, lo: lo + frame_px] = rng.integers(40, 200, (h, frame_px), dtype=np.uint8)
    rgb = np.ascontiguousarray(np.repeat(a[..., None], 3, axis=2))
    return QImage(rgb.data, w, h, 3 * w, QImage.Format.Format_RGB888).copy()


class Page(unittest.TestCase):
    def setUp(self):
        self.host = QMainWindow()
        self.page = CapturePage(self.host)
        self.host.setCentralWidget(self.page)
        self.host.resize(1200, 800)
        self.host.show()
        self.addCleanup(self.host.close)
        pump(0.05)

    @property
    def viewer(self) -> LiveView:
        return self.page.viewer


class OverlayTest(Page):
    def test_the_overlay_is_centred_for_every_format(self):
        self.page.show_frame(flat())
        for name, preset in PRESETS.items():
            with self.subTest(format=name):
                self.page.show_overlay(preset.frame_mm, view_mm=120.0)
                shapes = self.viewer.overlay()
                assert shapes is not None
                line, outline = shapes
                r = self.viewer.view_rect()
                self.assertAlmostEqual(line.x1(), r.center().x(), places=3)
                self.assertAlmostEqual(line.x2(), r.center().x(), places=3)
                self.assertAlmostEqual(line.y1(), r.top(), places=3)
                self.assertAlmostEqual(line.y2(), r.bottom(), places=3)
                assert outline is not None
                self.assertAlmostEqual(outline.center().x(), r.center().x(), places=3)
                self.assertAlmostEqual(outline.center().y(), r.center().y(), places=3)
                px_per_mm = r.width() / 120.0
                self.assertAlmostEqual(outline.width(), preset.frame_mm[0] * px_per_mm, places=3)
                self.assertAlmostEqual(outline.height(), preset.frame_mm[1] * px_per_mm, places=3)

    def test_frame_sizes_are_the_reviewed_ones(self):
        self.assertEqual({n: p.frame_mm for n, p in PRESETS.items()}, {
            "35 mm": (36.0, 24.0), "120 6×4.5": (41.5, 56.0), "120 6×6": (56.0, 56.0),
            "120 6×7": (70.0, 56.0), "120 6×9": (84.0, 56.0)})
        self.assertEqual({p.name: p.frame_mm for p in PRESETS.values()}, {f.name: f.frame_mm for f in FORMATS},
                         "the app's frames and the simulated camera's differ")

    def test_the_overlay_is_drawn_on_the_picture(self):
        self.page.show_overlay(PRESETS["35 mm"].frame_mm, view_mm=60.0)
        self.page.show_frame(flat())
        pump(0.05)
        grab = self.viewer.grab().toImage()
        r = self.viewer.view_rect()
        dpr = grab.devicePixelRatio()

        def pixel(x: float, y: float) -> str:
            return QColor(grab.pixel(int(x * dpr), int(y * dpr))).name()

        cx, cy = r.center().x(), r.center().y()
        self.assertNotEqual(pixel(cx, r.top() + 5), GREY, "no centre line")
        self.assertNotEqual(pixel(cx, cy), GREY, "no centre line at the middle")
        self.assertEqual(pixel(cx + 20, r.top() + 5), GREY, "the line is one thin line")
        outline = self.viewer.overlay()[1]  # type: ignore[index]
        assert outline is not None
        left = outline.left()
        hits = [pixel(left + dx, cy + 7) for dx in (-0.5, 0.0, 0.5)]
        self.assertTrue(any(c != GREY for c in hits), f"no outline at its left edge: {hits}")
        self.assertEqual(pixel(left + 15, cy + 7), GREY, "the outline is not filled")

    def test_centring_draws_it_in_the_accent(self):
        self.page.show_frame(flat())
        self.page.show_overlay(PRESETS["35 mm"].frame_mm, view_mm=60.0)
        pump(0.05)
        r = self.viewer.view_rect()
        quiet = QColor(self.viewer.grab().toImage().pixel(int(r.center().x()), int(r.top() + 5)))
        self.assertFalse(self.viewer.centring)
        self.page.show_roll(State.FAULT)
        self.page.show_roll_prompt(POSITION)
        self.assertTrue(self.viewer.centring)
        pump(0.05)
        loud = QColor(self.viewer.grab().toImage().pixel(int(r.center().x()), int(r.top() + 5)))
        self.assertNotEqual(quiet.name(), loud.name())
        self.page.show_roll_prompt(None)
        self.assertFalse(self.viewer.centring)

    def test_without_a_scale_only_the_line(self):
        self.page.show_overlay(PRESETS["35 mm"].frame_mm)
        self.page.show_frame(flat())                     # an even picture: the finder finds no frame
        shapes = self.viewer.overlay()
        assert shapes is not None
        self.assertIsNone(shapes[1])
        self.page.show_overlay(None, view_mm=60.0)       # no format: only the line as well
        self.assertIsNone(self.viewer.overlay()[1])  # type: ignore[index]
        self.page.show_camera(None)
        self.assertIsNone(self.viewer.overlay(), "nothing over no picture")

    def test_the_frame_finder_scales_it_when_the_set_up_has_not_run(self):
        self.page.show_overlay((36.0, 24.0))
        self.page.show_frame(frame_picture(frame_px=360))   # 36 mm in 360 px: 10 px per mm, 60 mm across
        self.assertAlmostEqual(self.viewer.film_mm() or 0, 60.0, delta=0.5)
        outline = self.viewer.overlay()[1]  # type: ignore[index]
        assert outline is not None
        self.assertAlmostEqual(outline.width() / self.viewer.view_rect().width(), 0.6, delta=0.01)
        for _ in range(LiveView.FINDER_EVERY):              # a gap in view: the last scale stays
            self.page.show_frame(flat())
        self.assertAlmostEqual(self.viewer.film_mm() or 0, 60.0, delta=0.5)
        self.page.show_overlay((36.0, 24.0), view_mm=72.0)  # the set-up's measurement wins
        self.page.show_frame(frame_picture(frame_px=360))
        self.assertEqual(self.viewer.film_mm(), 72.0)
        self.page.show_overlay((70.0, 56.0))                # another format: the old finder scale is dropped
        self.assertIsNone(self.viewer.film_mm())

    def test_the_frame_finder_reads_the_simulated_camera(self):
        for fmt in (FORMATS[0], FORMATS[3]):                # 35 mm, 120 6×7
            with self.subTest(format=fmt.name):
                film = FilmTruth(pitch_mm=fmt.pitch_mm, strip_mm=6 * fmt.pitch_mm, format=fmt.name)
                film.leading_edge_mm = film.frame_centre_mm(2)
                sim = SimRobolobster(VirtualClock(), film)
                self.addCleanup(sim.close)
                cam = SimulatedCamera(sim.film_offset_mm)
                live = Image.open(io.BytesIO(cam.live_view_frame())).convert("RGB")
                img = QImage(live.tobytes(), live.width, live.height, 3 * live.width,
                             QImage.Format.Format_RGB888).copy()
                self.assertIsNotNone(frame_px_per_mm(img, fmt.frame_mm[0]))
                self.page.show_overlay(fmt.frame_mm)
                self.page.show_frame(img)
                self.assertAlmostEqual(self.viewer.film_mm() or 0, cam.view_mm[0], delta=0.02 * cam.view_mm[0])


class KeysTest(Page):
    def setUp(self):
        super().setUp()
        self.got: list = []
        pg = self.page
        pg.jog.connect(self.got.append)
        pg.capture.connect(lambda: self.got.append("capture"))
        pg.roll_continue.connect(lambda v: self.got.append(("continue", v)))
        pg.roll_recentre.connect(lambda: self.got.append("recentre"))
        pg.show_connected(hello())
        pg.show_camera("Simulated camera")
        pg.set_active(True)

    def press(self, key, mod=Qt.KeyboardModifier.NoModifier):
        QTest.keyClick(self.page, key, mod)
        pump(0.02)

    def test_each_jog_key_moves_its_distance(self):
        left, right = Qt.Key.Key_Left, Qt.Key.Key_Right
        shift, alt = Qt.KeyboardModifier.ShiftModifier, Qt.KeyboardModifier.AltModifier
        for key, mod in ((left, Qt.KeyboardModifier.NoModifier), (right, Qt.KeyboardModifier.NoModifier),
                         (left, shift), (right, shift), (left, alt), (right, alt)):
            self.press(key, mod)
        self.assertEqual(self.got, [-1.0, 1.0, -10.0, 10.0, -FINE_JOG_MM, FINE_JOG_MM])
        self.assertAlmostEqual(FINE_JOG_MM, 0.0196, places=4)
        self.assertEqual(FINE_JOG_MM, FINE_MM, "the simulated person's Alt press and the app's differ")
        self.got.clear()
        self.page.set_moving(True)                       # Alt waits for the move, as the tiles do
        self.press(right, alt)
        self.assertEqual(self.got, [])

    def test_tooltips_name_the_fine_keys(self):
        self.assertEqual(self.page.jog_buttons["jogBack1"].toolTip(),
                         "Move the film 1 mm back (←; Alt+← for about 0.02 mm)")
        self.assertEqual(self.page.jog_buttons["jogForward1"].toolTip(),
                         "Move the film 1 mm forward (→; Alt+→ for about 0.02 mm)")

    def test_return_confirms_only_while_a_frame_is_centred(self):
        self.press(Qt.Key.Key_Return)
        self.assertEqual(self.got, ["capture"], "no question: Return captures, as before")
        self.got.clear()
        self.page.show_roll(State.FAULT)
        self.page.show_roll_prompt(POSITION)
        self.assertIn(POSITION.kind, CENTRING_PROMPTS)
        self.press(Qt.Key.Key_Return)
        self.press(Qt.Key.Key_Enter)
        self.assertEqual(self.got, [("continue", None), ("continue", None)])
        self.got.clear()
        self.page.set_moving(True)                       # while the film moves, Continue waits
        self.press(Qt.Key.Key_Return)
        self.assertEqual(self.got, [])
        self.page.set_moving(False)
        self.page.show_roll_prompt(LOAD)                 # a question that is not about centring
        self.press(Qt.Key.Key_Return)
        self.assertNotIn(("continue", None), self.got, "Return answered a question that is not centring")

    def test_c_recentres_only_during_a_scan(self):
        for state in (State.IDLE, State.ARM, State.PAUSE, State.FAULT, State.DONE, State.STOPPED):
            with self.subTest(state=state):
                self.page.show_roll(state)
                self.press(Qt.Key.Key_C)
                self.assertEqual(self.got, [])
                self.assertFalse(self.page.recentre_key.isEnabled())
        for state in (State.SETTLE, State.CAPTURE, State.SAVED, State.ADVANCE):
            with self.subTest(state=state):
                self.page.show_roll(state)
                self.press(Qt.Key.Key_C)
                self.assertEqual(self.got, ["recentre"])
                self.got.clear()
        self.page.show_roll_prompt(LOAD)                 # the scan asks something: C waits
        self.press(Qt.Key.Key_C)
        self.assertEqual(self.got, [])
        self.page.show_roll_prompt(None)
        self.page.set_active(False)                      # another tab
        self.press(Qt.Key.Key_C)
        self.assertEqual(self.got, [])
        self.page.set_active(True)
        self.press(Qt.Key.Key_C)
        self.assertEqual(self.got, ["recentre"])

    def test_c_types_in_the_roll_name_when_no_scan_runs(self):
        edit = self.page.roll_name_edit
        self.host.activateWindow()
        edit.setFocus()
        pump(0.05)
        edit.clear()
        QTest.keyClicks(edit, "Cats")
        pump(0.02)
        self.assertEqual(edit.text(), "Cats")
        self.assertEqual(self.got, [])


class CaptureTabKeysTest(unittest.TestCase):
    def setUp(self):
        self.win = window()
        self.addCleanup(close_all)
        self.addCleanup(close, self.win)

    def test_dumbconvert_keys_stay_off_with_the_new_keys(self):
        win = self.win
        page = win.capture_page
        got = []
        page.jog.connect(got.append)
        page.roll_recentre.connect(lambda: got.append("recentre"))
        page.show_connected(hello())
        win.set_tab(4)
        pump()
        frame = win.current
        for key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            QTest.keyClick(page, key, Qt.KeyboardModifier.AltModifier)
            pump()
        page.show_roll(State.SETTLE)                     # a scan runs: C asks to re-centre, the moves wait
        for key, mod in ((Qt.Key.Key_C, Qt.KeyboardModifier.NoModifier),
                         (Qt.Key.Key_Right, Qt.KeyboardModifier.AltModifier)):
            QTest.keyClick(page, key, mod)
            pump()
        self.assertEqual(got, [-FINE_JOG_MM, FINE_JOG_MM, "recentre"])
        self.assertIs(win.current, frame, "a key reached Convert from the Capture tab")
        page.show_roll(State.IDLE)
        win.set_tab(0)
        pump()
        got.clear()
        QTest.keyClick(win.preview, Qt.Key.Key_C)
        QTest.keyClick(win.preview, Qt.Key.Key_Right, Qt.KeyboardModifier.AltModifier)
        pump()
        self.assertEqual(got, [], "a Capture key worked on Convert")


class ManualOverlayTest(Harness):
    def setUp(self):
        super().setUp()
        prefs.settings().remove(manual.VIEW_KEY)
        self.addCleanup(prefs.settings().remove, "advance/preset")
        self.addCleanup(prefs.settings().remove, manual.VIEW_KEY)

    def test_the_format_and_the_measured_scale_reach_the_overlay(self):
        self.assertEqual(self.page.viewer.frame_mm, (36.0, 24.0))
        self.connect()
        model = self.manual.camera_info.model  # type: ignore[union-attr]
        self.assertIsNone(manual.view_mm(model))
        self.assertIsNone(self.page.viewer.view_mm, "no set-up yet: the finder's scale")
        manual.set_view_mm(model, 66.5)
        set_selected_preset("120 6×7")
        self.page.set_active(True)                       # back from Settings: the page is shown again
        self.assertEqual(self.page.viewer.frame_mm, (70.0, 56.0))
        self.assertEqual(self.page.viewer.view_mm, 66.5)
        self.assertIsNone(manual.view_mm("Another camera"))
        self.assertIsNone(manual.view_mm(None))

    def test_a_saved_set_up_keeps_the_scale_for_the_camera(self):
        self.connect()

        class Result:
            view_mm = 61.25

        class Setup:
            result = Result()

        class Dialog:
            setup = Setup()

        self.manual._remember_view(Dialog())
        self.assertEqual(manual.view_mm("Simulated camera"), 61.25)
        self.assertEqual(self.page.viewer.view_mm, 61.25)

    def test_each_key_sends_its_move(self):
        self.connect()
        client = self.manual.client
        assert client is not None
        sent: list[float] = []
        move_mm = client.move_mm

        def record(mm, *args, **kwargs):
            sent.append(mm)
            return move_mm(mm, *args, **kwargs)

        client.move_mm = record  # type: ignore[method-assign]
        self.page.set_active(True)
        start = self.pos()
        left, right = Qt.Key.Key_Left, Qt.Key.Key_Right
        shift, alt, none = Qt.KeyboardModifier.ShiftModifier, Qt.KeyboardModifier.AltModifier, \
            Qt.KeyboardModifier.NoModifier
        for key, mod in ((right, shift), (right, none), (right, alt), (left, alt), (left, none), (right, alt)):
            QTest.keyClick(self.page, key, mod)
            wait_until(lambda: not self.page.moving, what="the move to end")
            support.pump(0.02)
        self.assertEqual(sent, [10.0, 1.0, FINE_JOG_MM, -FINE_JOG_MM, -1.0, FINE_JOG_MM])
        self.assertAlmostEqual(self.pos() - start, 10.0 + FINE_JOG_MM, delta=0.011)
        self.assertEqual(self.status_text(), "Moved the film 0.02 mm forward.")

if __name__ == "__main__":
    unittest.main()
