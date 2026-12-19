"""The Capture page on its own (lobster_roll/capture/page.py): its panels and buttons, what each button
asks for, which buttons are on in each state, the notes, tooltips and status messages, and its keys.
Manual mode (the devices behind the buttons) is tested in test_manual_mode.py."""

import unittest

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMainWindow, QPushButton

from dumbconvert import app as dc
from lobster_roll.camera.base import APERTURE, ISO, SHUTTER, WHITE_BALANCE, Control
from lobster_roll.capture.page import (
    ESTOP_TIP,
    UNCALIBRATED_NOTE,
    UNVERIFIED_NOTE,
    CapturePage,
    EstopButton,
    JogButton,
    connected_text,
    moved_text,
)
from lobster_roll.device import protocol as p
from support import close, close_all, pump, window

MOVES = ("jogBack10", "jogBack1", "jogForward1", "jogForward10", "advanceFrame")
BUTTONS = (*MOVES, "captureConnect", "captureReconnect", "captureReset", "copyDiagnostics",
           "captureFrame", "stopFilm", "emergencyStop")


def hello(caps=("status", "move", "advance", "stop", "estop", "reset"), calibrated=True, fw="0.1.0"):
    return p.HelloReply(id=1, device="Robolobster", fw=fw, proto="1.0", hw="A", serial="RL-0001", caps=tuple(caps),
                        calibrated=calibrated, limits=p.Limits(max_move_mm=200.0, max_speed_mm_s=40.0,
                                                               max_tension_mm=3.0, pitch_mm=(36.0, 40.0)))


class CapturePageTest(unittest.TestCase):
    def setUp(self):
        self.host = QMainWindow()
        self.page = CapturePage(self.host)
        self.host.setCentralWidget(self.page)
        self.host.resize(1200, 800)
        self.host.show()
        self.addCleanup(self.host.close)
        pump(0.05)

    def btn(self, name) -> QPushButton:
        b = self.page.findChild(QPushButton, name)
        assert b is not None, name
        return b

    def enabled(self):
        return {name: self.btn(name).isEnabled() for name in BUTTONS}

    def test_every_button_is_there_with_its_wording(self):
        texts = {name: self.btn(name).text() for name in BUTTONS}
        self.assertEqual(texts, {
            "jogBack10": "10 mm", "jogBack1": "1 mm", "jogForward1": "1 mm", "jogForward10": "10 mm",
            "advanceFrame": "Advance One Frame", "captureConnect": "Connect", "captureReconnect": "Reconnect",
            "captureReset": "Reset", "copyDiagnostics": "Copy Diagnostics…", "captureFrame": "Capture Frame",
            "stopFilm": "Stop", "emergencyStop": "Emergency Stop"})
        for name in ("jogBack10", "jogBack1", "jogForward1", "jogForward10"):
            self.assertIsInstance(self.btn(name), JogButton)
            self.assertIsInstance(self.btn(name), dc.IconButton)
        self.assertIsInstance(self.btn("emergencyStop"), EstopButton)

    def test_nothing_names_a_motor_or_tension(self):
        words = []
        for w in self.page.findChildren(QPushButton):
            words += [w.text(), w.toolTip()]
        words += [lbl.text() for lbl in self.page.findChildren(dc.QLabel)]
        text = " ".join(words).lower()
        for banned in ("motor", "nip", "tension", "stepper"):
            self.assertNotIn(banned, text)

    def test_tooltips_name_the_keys(self):
        self.assertEqual(self.btn("jogBack1").toolTip(), "Move the film 1 mm back (←; Alt+← for about 0.02 mm)")
        self.assertEqual(self.btn("jogBack10").toolTip(), "Move the film 10 mm back (Shift+←)")
        self.assertEqual(self.btn("jogForward1").toolTip(), "Move the film 1 mm forward (→; Alt+→ for about 0.02 mm)")
        self.assertEqual(self.btn("jogForward10").toolTip(), "Move the film 10 mm forward (Shift+→)")
        self.assertIn("(Space)", self.btn("advanceFrame").toolTip())
        self.assertIn("(Return)", self.btn("captureFrame").toolTip())
        self.assertIn("(Esc)", self.btn("stopFilm").toolTip())
        self.assertEqual(self.btn("emergencyStop").toolTip(), ESTOP_TIP)
        self.assertEqual(ESTOP_TIP, "Stops the film at once. Reset to carry on.")

    def test_messages(self):
        self.assertEqual(connected_text("0.1.0"), "Robolobster connected: firmware 0.1.0.")
        self.assertEqual(moved_text(10.0), "Moved the film 10 mm forward.")
        self.assertEqual(moved_text(-1.0), "Moved the film 1 mm back.")
        self.assertEqual(moved_text(0.5), "Moved the film 0.5 mm forward.")
        self.assertEqual(moved_text(-2 / 102.2), "Moved the film 0.02 mm back.")

    def test_before_connecting_only_connect_is_on(self):
        on = self.enabled()
        self.assertTrue(on.pop("captureConnect"))
        self.assertFalse(any(on.values()), on)
        self.assertEqual(self.page.link_label.text(), "Not connected")

    def test_connected_turns_the_moves_on_and_says_so(self):
        self.page.show_connected(hello())
        on = self.enabled()
        for name in (*MOVES, "stopFilm", "emergencyStop"):
            self.assertTrue(on[name], name)
        for name in ("captureConnect", "captureReconnect", "captureReset", "captureFrame"):
            self.assertFalse(on[name], name)
        self.assertEqual(self.page.version_label.text(), "Firmware 0.1.0 · protocol 1.0")
        self.assertEqual(self.host.statusBar().currentMessage(), "Robolobster connected: firmware 0.1.0.")
        self.assertFalse(self.page.note_label.isVisible())

    def test_unverified_device_disables_moves_with_a_note(self):
        self.page.show_connected(hello(caps=("status", "unverified")))
        on = self.enabled()
        for name in MOVES:
            self.assertFalse(on[name], name)
        self.assertTrue(on["stopFilm"] and on["emergencyStop"])
        self.assertTrue(self.page.note_label.isVisible())
        self.assertEqual(self.page.note_label.text(),
                         "This Robolobster has not been set up yet. Moves are disabled.")
        self.assertEqual(UNVERIFIED_NOTE, self.page.note_label.text())

    def test_uncalibrated_device_moves_with_a_note(self):
        self.page.show_connected(hello(calibrated=False))
        self.assertTrue(self.btn("jogForward1").isEnabled())
        self.assertTrue(self.page.note_label.isVisible())
        self.assertEqual(self.page.note_label.text(), UNCALIBRATED_NOTE)
        self.assertEqual(UNCALIBRATED_NOTE, "Not calibrated yet. Use Set Up Robolobster… for accurate frame spacing.")

    def test_while_moving_only_stop_and_emergency_stop_are_on(self):
        self.page.show_connected(hello())
        self.page.show_camera("Nikon D810")
        self.page.set_moving(True)
        on = self.enabled()
        self.assertEqual({n for n, v in on.items() if v}, {"stopFilm", "emergencyStop"})
        self.page.set_moving(False)
        self.assertTrue(self.btn("jogBack1").isEnabled() and self.btn("captureFrame").isEnabled())

    def test_emergency_stop_latches_until_reset(self):
        self.page.show_connected(hello())
        self.page.show_estop(True)
        self.assertTrue(self.page.estop_label.isVisible())
        self.assertTrue(self.btn("captureReset").isEnabled())
        for name in (*MOVES, "stopFilm"):
            self.assertFalse(self.btn(name).isEnabled(), name)
        self.assertTrue(self.btn("emergencyStop").isEnabled())
        self.page.show_estop(False)
        self.assertFalse(self.page.estop_label.isVisible())
        self.assertFalse(self.btn("captureReset").isEnabled())
        self.assertTrue(self.btn("jogForward10").isEnabled())

    def test_a_lost_link_offers_reconnect(self):
        self.page.show_connected(hello())
        self.page.show_disconnected()
        self.assertTrue(self.btn("captureReconnect").isEnabled())
        self.assertEqual(self.page.link_label.text(), "Disconnected")
        for name in (*MOVES, "stopFilm", "emergencyStop"):
            self.assertFalse(self.btn(name).isEnabled(), name)
        self.page.show_connecting()
        self.assertFalse(self.btn("captureReconnect").isEnabled() or self.btn("captureConnect").isEnabled())

    def test_buttons_ask_for_film_level_actions(self):
        got = []
        pg = self.page
        pg.jog.connect(got.append)
        for sig, name in ((pg.advance, "advance"), (pg.capture, "capture"), (pg.stop, "stop"), (pg.estop, "estop"),
                          (pg.reset_requested, "reset"), (pg.connect_requested, "connect"),
                          (pg.reconnect_requested, "reconnect")):
            sig.connect(lambda n=name: got.append(n))
        self.btn("captureConnect").click()
        pg.show_connected(hello())
        pg.show_camera("Simulated camera")
        for name in ("jogBack10", "jogBack1", "jogForward1", "jogForward10", "advanceFrame", "captureFrame",
                     "stopFilm", "emergencyStop"):
            self.btn(name).click()
        pg.show_estop(True)
        self.btn("captureReset").click()
        pg.show_disconnected()
        self.btn("captureReconnect").click()
        self.assertEqual(got, ["connect", -10.0, -1.0, 1.0, 10.0, "advance", "capture", "stop", "estop", "reset",
                               "reconnect"])

    def test_keys_press_the_buttons_only_while_active(self):
        got = []
        pg = self.page
        pg.jog.connect(got.append)
        pg.advance.connect(lambda: got.append("advance"))
        pg.capture.connect(lambda: got.append("capture"))
        pg.stop.connect(lambda: got.append("stop"))
        pg.show_connected(hello())
        pg.show_camera("Simulated camera")
        keys = ((Qt.Key.Key_Left, Qt.KeyboardModifier.NoModifier), (Qt.Key.Key_Left, Qt.KeyboardModifier.ShiftModifier),
                (Qt.Key.Key_Right, Qt.KeyboardModifier.NoModifier), (Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier),
                (Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier), (Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier),
                (Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))
        for key, mod in keys:
            QTest.keyClick(pg, key, mod)
        pump(0.02)
        self.assertEqual(got, [], "a key worked while the page was not the shown tab")
        pg.set_active(True)
        for key, mod in keys:
            QTest.keyClick(pg, key, mod)
            pump(0.02)
        self.assertEqual(got, [-1.0, -10.0, 1.0, 10.0, "advance", "capture", "stop"])
        got.clear()
        pg.set_moving(True)                        # a disabled button's key does nothing
        QTest.keyClick(pg, Qt.Key.Key_Right)
        pump(0.02)
        self.assertEqual(got, [])

    def test_camera_rows_list_the_body_choices(self):
        boxes = self.page.control_boxes
        self.assertEqual(list(boxes), [SHUTTER, APERTURE, ISO, WHITE_BALANCE])
        self.assertTrue(all(not b.isEnabled() for b in boxes.values()), "settings on with no camera")
        self.assertIsInstance(boxes[ISO], dc.exif_panel.ChevronCombo)
        self.page.show_camera("Nikon D810")
        self.page.show_controls({
            SHUTTER: Control(SHUTTER, "1/125", ("1/60", "1/125", "1/250"), writable=True),
            APERTURE: Control.unavailable(APERTURE),
            ISO: Control(ISO, "64", ("64", "100", "200"), writable=True),
            WHITE_BALANCE: Control(WHITE_BALANCE, "Daylight", ("Auto", "Daylight"), writable=True, live_view_only=True),
        })
        self.assertTrue(boxes[SHUTTER].isEnabled())
        self.assertEqual(boxes[SHUTTER].currentText(), "1/125")
        self.assertEqual([boxes[SHUTTER].itemText(i) for i in range(boxes[SHUTTER].count())], ["1/60", "1/125", "1/250"])
        self.assertFalse(boxes[APERTURE].isEnabled())
        self.assertEqual(self.page.camera_label.text(), "Nikon D810")
        labels = [lbl.text() for lbl in self.page.findChildren(dc.QLabel)]
        self.assertIn("Live view only", labels)
        chosen = []
        self.page.control_chosen.connect(lambda n, v: chosen.append((n, v)))
        boxes[ISO].setCurrentIndex(2)
        boxes[ISO].activated.emit(2)
        self.assertEqual(chosen, [(ISO, "200")])
        self.page.show_camera(None)
        self.assertEqual(self.page.camera_label.text(), "No camera")
        self.assertFalse(boxes[SHUTTER].isEnabled())
        self.assertFalse(self.btn("captureFrame").isEnabled())

    def test_live_view_shows_the_newest_frame(self):
        img = QImage(300, 200, QImage.Format.Format_RGB32)
        img.fill(QColor("#336699"))
        self.page.show_frame(img)
        pump(0.05)
        r = self.page.viewer.view_rect()
        self.assertAlmostEqual(r.width() / r.height(), 1.5, places=2)
        grab = self.page.viewer.grab().toImage()
        quarter = r.left() + r.width() / 4               # clear of the overlay's centre line
        self.assertEqual(QColor(grab.pixel(int(quarter), int(r.center().y()))).name(), "#336699")
        self.page.show_camera(None)
        self.assertIsNone(self.page.viewer.image)


class CapturePageInWindowTest(unittest.TestCase):
    def setUp(self):
        self.win = window()
        self.addCleanup(close_all)
        self.addCleanup(close, self.win)

    def test_arrow_keys_move_the_film_on_the_capture_tab_only(self):
        win = self.win
        got = []
        win.capture_page.jog.connect(got.append)
        win.capture_page.show_connected(hello())
        win.set_tab(0)
        pump()
        QTest.keyClick(win.preview, Qt.Key.Key_Right)
        pump()
        self.assertEqual(got, [])
        win.set_tab(4)
        pump()
        QTest.keyClick(win.capture_page, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
        QTest.keyClick(win.capture_page, Qt.Key.Key_Left)
        pump()
        self.assertEqual(got, [10.0, -1.0])
        self.assertEqual(win.statusBar().currentMessage(), "Robolobster connected: firmware 0.1.0.")


if __name__ == "__main__":
    unittest.main()
