"""The Capture tab: the page DumbConvert's window shows as tab 4 (hook `capture-tab` in dumbconvert/app.py).

    page = CapturePage(main_window)     # built once with the window, page 3 of its main_stack
    page.set_active(True)               # set_tab(4): the page's own keys on, the keyboard to the page
    page.set_active(False)              # any other tab: its keys off again

The page's keys are page-local `QShortcut`s in `shortcuts`, on only while the Capture tab shows.
DumbConvert's own keys (← → Space Return…) are off there: set_tab enables them on Convert and Exif only.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QWidget

__all__ = ["CapturePage"]


class CapturePage(QWidget):
    """Tab 4 of the window: the Robolobster and the camera, for capturing a roll."""

    def __init__(self, main_window: QWidget):
        super().__init__()
        self.setObjectName("capturePage")
        self.main_window = main_window
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)          # takes the keyboard from the photo on its tab
        self.shortcuts: list[QShortcut] = []
        self.active = False

    def add_shortcut(self, key, fn) -> QShortcut:
        """A key for this page only: on while the Capture tab shows, off on every other tab."""
        sc = QShortcut(QKeySequence(key), self, fn)
        sc.setEnabled(self.active)
        self.shortcuts.append(sc)
        return sc

    def set_active(self, on: bool):
        """Called by the window's set_tab: True when the Capture tab is shown, False for any other."""
        self.active = on
        for sc in self.shortcuts:
            sc.setEnabled(on)
        if on:
            self.setFocus()
