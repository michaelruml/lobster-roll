"""The Check Calibration dialog: advance five frames on the Robolobster and measure the drift in live view.

    dlg = CheckCalibrationDialog(main_window, client, camera_worker, pitch_mm=38.0, strip_mm=228.0)
    dlg.checked.connect(...)                        # the result's summary: "Drift after 5 frames: 0.3 mm."
    dlg.open()                                      # window-modal; Cancel or Done closes it

Built like the Calibration dialog (`page.py`) and on the same device thread (`DeviceDialog`): the
instruction, the strip length in mm, a `hint` line saying what the film is doing, Cancel and Start
(the `primary` button, Done once the result shows). The logic is `check.py`'s `CalibrationCheck`.

After Start and after each advance the dialog waits for `FRESH_LIVE_FRAMES` live-view frames, as a Roll
scan does, so the frame it measures was taken after the film stopped; live view that sends nothing for
`LIVE_WAIT_MS` ends the check. Nothing is written to the device: the check only moves the film, and
Cancel stops a move under way at once. Like the wizard, nothing here names a motor or a nip.
"""

from __future__ import annotations

import logging
from typing import Any

from PySide6.QtCore import QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QFormLayout, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from dumbconvert import app as dc
from lobster_roll.calibration.check import ADVANCES, CalibrationCheck, CheckError, CheckResult, frame_offset_mm, min_strip_mm
from lobster_roll.calibration.page import DeviceDialog, MmField, failure_text
from lobster_roll.calibration.wizard import Field, WizardInputError
from lobster_roll.camera.simulated import format_for_pitch
from lobster_roll.capture.page import _Tinted
from lobster_roll.capture.roll_job import FRESH_LIVE_FRAMES, LIVE_WAIT_MS
from lobster_roll.device import protocol as p
from lobster_roll.device.client import RobolobsterClient

__all__ = ["CHECK_TITLE", "CheckCalibrationDialog", "intro_text"]

log = logging.getLogger("lobster_roll.calibration.check_page")

CHECK_TITLE = "Check Calibration"
START_TEXT = "Start"
MEASURING_TEXT = "Finding frame 1 in live view…"
NO_LIVE_VIEW = "Live view is off. The check measures the frames in live view: turn live view on, then try again."
LIVE_SILENT = "Live view sent no pictures. Cancel, then start the check again."
CHECK_FAILED = "Cancel, then start the check again."
ENTER_STRIP = "Enter the strip length."


def intro_text(advances: int = ADVANCES) -> str:
    return (f"Feed a strip of at least {advances + 1} frames in from the left, with no leader, until frame 1 is "
            f"centred at the crosshair. Then click {START_TEXT}: the film advances {advances} frames, and live "
            "view measures how far the frames drift.")


def advancing_text(frame: int, last: int) -> str:
    """"Advancing to frame 3 of 6…" """
    return f"Advancing to frame {frame} of {last}…"


class CheckCalibrationDialog(DeviceDialog):
    """See the module doc. `client` is the connected Robolobster; `camera` the camera worker whose
    `live_frame` signal carries live view (with `live_view_running`); `pitch_mm` the frame advance from
    Settings; `strip_mm` the strip length the field starts with; `frame_mm` the frame's length along the
    film (default: the simulated camera's frame for that pitch)."""

    checked = Signal(str)                         # the result's summary, once every advance is measured

    _moved = Signal(int, object)                  # token, the end event or the error

    def __init__(self, parent: QWidget | None, client: RobolobsterClient, camera: Any, pitch_mm: float,
                 strip_mm: float, frame_mm: float | None = None):
        super().__init__(parent, client)
        self.setObjectName("checkCalibrationDialog")
        self.setWindowTitle(CHECK_TITLE)
        self.setMinimumWidth(520)
        self.camera = camera
        self.pitch_mm = float(pitch_mm)
        self.frame_mm = float(frame_mm) if frame_mm is not None else format_for_pitch(self.pitch_mm).frame_mm[0]
        self.check: CalibrationCheck | None = None
        self.outcome: CheckResult | None = None
        self.busy = ""                            # "", "live" (waiting for live view), "move"
        self.failed = False                       # the check cannot carry on: only Cancel is left
        self.texts: list[str] = []                # every text shown (the wording test)
        self._live: Any = None
        self._fresh = 0                           # live frames received since the film last stopped
        self._wait = 0                            # bumped per wait for live view, so an old timeout is dropped

        self.title = QLabel(CHECK_TITLE)
        self.title.setObjectName("calibTitle")
        f = QFont(self.title.font())
        f.setPixelSize(15)
        f.setWeight(QFont.Weight.DemiBold)
        self.title.setFont(f)
        self.text = QLabel(intro_text())
        self.text.setObjectName("calibText")
        self.text.setWordWrap(True)
        self.form_box = QWidget()
        form = QFormLayout(self.form_box)
        form.setContentsMargins(0, 4, 0, 0)
        self.strip = MmField(Field("strip_mm", "Strip length"))
        self.strip.edit.setText(f"{strip_mm:g}")
        form.addRow("Strip length", self.strip)
        self.strip_hint = QLabel(f"At least {min_strip_mm(self.pitch_mm):g} mm: frame 1 and the {ADVANCES} after it.")
        self.strip_hint.setObjectName("hint")
        form.addRow("", self.strip_hint)
        self.details = QLabel("")
        self.details.setObjectName("hint")
        self.details.setWordWrap(True)
        self.details.setVisible(False)
        self.status = QLabel("")
        self.status.setObjectName("hint")
        self.status.setWordWrap(True)
        self.error = _Tinted("danger")
        self.error.setObjectName("calibError")
        self.error.setVisible(False)

        self.cancel_btn = dc.button("Cancel", self.reject)
        self.cancel_btn.setObjectName("checkCancel")
        self.cancel_btn.setAutoDefault(False)
        self.next_btn = dc.button(START_TEXT, self._next)
        self.next_btn.setObjectName("primary")
        self.next_btn.setDefault(True)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.cancel_btn)
        buttons.addWidget(self.next_btn)

        lay = QVBoxLayout(self)
        lay.setSpacing(10)
        for w in (self.title, self.text, self.form_box, self.details, self.status, self.error):
            lay.addWidget(w)
        lay.addStretch(1)
        lay.addLayout(buttons)
        self.texts += [CHECK_TITLE, self.text.text(), self.strip_hint.text()]

        self._moved.connect(self._on_moved)
        camera.live_frame.connect(self._on_live_frame)
        self.finished.connect(self._detach_camera)
        self._update_buttons()

    # --- Showing ----------------------------------------------------------------------------------

    def _say(self, text: str) -> None:
        self.status.setText(text)
        if text:
            self.texts.append(text)

    def _show_error(self, text: str) -> None:
        self.error.setText(text)
        self.error.setVisible(True)
        self.texts.append(text)

    def _fail(self, text: str) -> None:
        """The check cannot carry on: the reason, and only Cancel."""
        self.busy = ""
        self.failed = True
        self._say("")
        self._show_error(text)
        self._update_buttons()

    def _update_buttons(self) -> None:
        done = self.outcome is not None
        self.next_btn.setText("Done" if done else START_TEXT)
        self.next_btn.setEnabled(done or (self.check is None and not self.busy and not self.failed))
        self.cancel_btn.setVisible(not done)
        self.form_box.setEnabled(self.check is None and not self.busy)

    def _show_result(self, result: CheckResult) -> None:
        self.outcome = result
        self.busy = ""
        self.title.setText("Result")
        self.text.setText(result.summary)
        self.details.setText(result.details)
        self.details.setVisible(True)
        self.form_box.setVisible(False)
        self._say("")
        self.texts += ["Result", result.summary, result.details]
        self._update_buttons()
        self.checked.emit(result.summary)

    # --- The buttons ------------------------------------------------------------------------------

    def _next(self) -> None:
        if self.outcome is not None:
            self.accept()
            return
        if not self.next_btn.isEnabled():
            return
        self.error.setVisible(False)
        try:
            strip = self.strip.answer()
            if strip is None:
                raise WizardInputError(ENTER_STRIP)
            check = CalibrationCheck(self.pitch_mm, strip, self.frame_mm)
        except (WizardInputError, CheckError) as e:
            self._show_error(str(e))
            return
        if not getattr(self.camera, "live_view_running", False):
            self._show_error(NO_LIVE_VIEW)
            return
        self.check = check
        self._say(MEASURING_TEXT)
        self._wait_for_live()

    def reject(self) -> None:
        """Cancel (or Esc, or closing the window): stop a move under way; the film stays where it is."""
        self._token += 1                          # whatever the device thread still answers is dropped
        self._wait += 1
        if self.busy == "move":
            self._stop_film()
        self.busy = ""
        super().reject()

    # --- Live view --------------------------------------------------------------------------------

    def _wait_for_live(self) -> None:
        """Wait for `FRESH_LIVE_FRAMES` frames taken since now, at most `LIVE_WAIT_MS`."""
        self.busy = "live"
        self._fresh = 0
        self._wait += 1
        wait = self._wait
        self._update_buttons()
        QTimer.singleShot(LIVE_WAIT_MS, self, lambda: self._live_timeout(wait))

    def _on_live_frame(self, image: Any) -> None:
        self._live = image
        self._fresh += 1
        if self.busy == "live" and self._fresh >= FRESH_LIVE_FRAMES:
            self._wait += 1
            self._measure()

    def _live_timeout(self, wait: int) -> None:
        if wait != self._wait or self.busy != "live":
            return
        log.warning("live view sent %d frames in %d ms; the check stops", self._fresh, LIVE_WAIT_MS)
        self._fail(LIVE_SILENT)

    def _detach_camera(self, *_args) -> None:
        try:
            self.camera.live_frame.disconnect(self._on_live_frame)
        except (RuntimeError, TypeError):
            pass

    def _measure(self) -> None:
        """A fresh frame came: where frame 1 sits before the first advance, or where the next one landed."""
        check = self.check
        assert check is not None
        self.busy = ""
        try:
            if not check.started:
                check.start(frame_offset_mm(self._live, self.frame_mm))
            else:
                check.measured(frame_offset_mm(self._live, self.frame_mm, near_mm=check.last_mm))
        except CheckError as e:
            if not check.started:                 # frame 1 is not at the crosshair: centre it, Start again
                self.check = None
                self._say("")
                self._show_error(str(e))
                self._update_buttons()
            else:
                self._fail(str(e))
            return
        result = check.result
        if result is not None:
            self._show_result(result)
        else:
            self._advance()

    # --- Moves ------------------------------------------------------------------------------------

    def _advance(self) -> None:
        check = self.check
        assert check is not None
        mm = check.next_move_mm
        self.busy = "move"
        self._say(advancing_text(check.done_advances + 2, check.advances + 1))
        self._update_buttons()
        self._run(self._moved, lambda c: c.move_mm(mm).wait())

    def _on_moved(self, token: int, result: object) -> None:
        if token != self._token:
            return
        check = self.check
        assert check is not None
        if not isinstance(result, p.DoneEvent):
            self._fail(failure_text(result, CHECK_FAILED))
            return
        check.moved(result.moved_mm)
        self._wait_for_live()
