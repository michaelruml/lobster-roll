"""The Capture tab (hooks capture-tab, capture-tab-switch and capture-tab-toolbars in dumbconvert/app.py):
tab 4, page 3 of main_stack, first in the tab row. Tabs 0-3 keep their meaning, and DumbConvert's
frame keys (← → Space Return) are off while Capture shows."""

import unittest

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QPushButton

from lobster_roll.capture.page import CapturePage
from support import close, close_all, idle, pump, test_roll, window


class CaptureTabTest(unittest.TestCase):
    def setUp(self):
        self.win = window()
        self.addCleanup(close_all)
        self.addCleanup(close, self.win)

    def open_roll(self, frames=4):
        self.win.add_rolls([test_roll(frames)])
        idle(self.win)
        return self.win

    def test_capture_is_tab_4_and_shows_its_page(self):
        win = self.win
        self.assertIsInstance(win.capture_page, CapturePage)
        self.assertEqual(win.main_stack.indexOf(win.capture_page), 3)
        self.assertEqual(win.tab_buttons[4].text(), "Capture")
        win.set_tab(4)
        pump()
        self.assertIs(win.main_stack.currentWidget(), win.capture_page)
        self.assertTrue(win.capture_page.isVisible())
        self.assertTrue(win.tab_buttons[4].isChecked())
        self.assertFalse(win.title_box.isVisible(), "the photo's name shows over the Capture page")

    def test_capture_button_comes_first_in_the_row(self):
        win = self.win
        lay = win.tab_plate.layout()
        assert lay is not None
        row = [item.widget() for item in map(lay.itemAt, range(4)) if item is not None]
        self.assertIs(row[0], win.tab_buttons[4])
        names = [b.text() for b in row if isinstance(b, QPushButton)]
        self.assertEqual(names, ["Capture", "Convert", "Exif", "Keys"])

    def test_tabs_0_to_3_behave_as_before(self):
        win = self.open_roll()
        pages = {0: (0, 0), 1: (0, 1), 2: (1, 0), 3: (2, 0)}    # tab -> (main_stack page, right_stack page)
        for tab, (page, right) in pages.items():
            with self.subTest(tab=tab):
                win.set_tab(4)
                win.set_tab(tab)
                pump()
                self.assertEqual(win.main_stack.currentIndex(), page)
                self.assertEqual(win.right_stack.currentIndex(), right)
                self.assertTrue(win.tab_buttons[tab].isChecked())
                working = tab in (0, 1)
                self.assertTrue(all(sc.isEnabled() == working for sc in win._shortcuts + win._fixed_shortcuts))
                self.assertEqual(win.export_wrap.isVisible(), working)
                self.assertFalse(win.capture_page.active)
        win.set_tab(0)
        pump()
        self.assertTrue(win.toolbar.isVisible(), "the Convert toolbar did not come back after Capture")

    def test_frame_keys_are_off_on_the_capture_tab(self):
        win = self.open_roll()
        win.set_tab(0)
        pump()
        QTest.keyClick(win.preview, Qt.Key.Key_Right)          # the keys work on Convert
        pump()
        self.assertEqual(win.current, win.photos[1])
        win.set_tab(4)
        pump()
        self.assertFalse(win.toolbar.isVisible())
        self.assertFalse(win.pro_bar.isVisible())
        for key in (Qt.Key.Key_Right, Qt.Key.Key_Left, Qt.Key.Key_Space, Qt.Key.Key_Return):
            with self.subTest(key=key):
                QTest.keyClick(win.capture_page, key)
                pump()
                self.assertEqual(win.current, win.photos[1], f"{key} changed the frame on the Capture tab")

    def test_page_keys_are_on_only_on_the_capture_tab(self):
        win = self.win
        pressed = []
        sc = win.capture_page.add_shortcut("Ctrl+Alt+J", lambda: pressed.append(1))
        self.assertFalse(sc.isEnabled())
        win.set_tab(4)
        self.assertTrue(sc.isEnabled())
        self.assertTrue(win.capture_page.active)
        for tab in (0, 1, 2, 3):
            with self.subTest(tab=tab):
                win.set_tab(tab)
                self.assertFalse(sc.isEnabled())
        win.set_tab(4)
        later = win.capture_page.add_shortcut("Ctrl+Alt+K", lambda: None)
        self.assertTrue(later.isEnabled(), "a key added while Capture shows starts off")


if __name__ == "__main__":
    unittest.main()
