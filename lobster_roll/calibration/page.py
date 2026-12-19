"""Set Up Robolobster and the Calibration dialog: the automatic set-up (`auto.py`) and the measuring
wizard (`wizard.py`), each run on the Robolobster.

    dlg = SetUpDialog(main_window, client, camera_worker)   # Capture page › Set Up Robolobster…
    dlg.saved.connect(...)                          # the block was written: hello now says calibrated
    dlg.advanced.connect(...)                       # Advanced…: open the measuring wizard instead
    dlg.open()                                      # window-modal; Cancel or Done closes it

    dlg = CalibrationDialog(main_window, client)    # Set Up Robolobster › Advanced…: the measuring wizard

**Set Up Robolobster** (`SetUpDialog`) asks nobody to measure anything. Step 1 says how to put the film
in, [Continue]; step 2 runs `AutoSetup` ("Setting up…", with DumbConvert's progress line): its moves on
the device thread, and after each move the `FRESH_LIVE_FRAMES`-th live-view frame from the camera
worker (as a Roll scan waits), so a frame taken before the film stopped is never handed on; each further
frame the set-up asks for is the next one live view sends. No camera, live view off, or live view that
sends nothing for `LIVE_WAIT_MS` is no frame (`seen(None)`): the set-up refuses with its own sentence.
Step 3 shows the summary and [Save to Robolobster]. A refusal shows step 1 again with the reason and
[Try Again]. Below the buttons, while the film is still, an "Advanced…" link ("For bench testing. Needs
a ruler.") closes the dialog and asks for the measuring wizard: the only way to it.

**The Calibration dialog** (`CalibrationDialog`, the measuring wizard, for the bench):

Built like DumbConvert's own dialogs (Export, Contact Sheet): a form of fields with their units, a
`hint` line, Cancel / Back / Next at the bottom right with Next as the `primary` button. The step's
title and instruction come from the wizard; the dialog adds only what the film is doing ("Moving the
film…") and what went wrong.

Threads. On opening, each dialog reads `calib`, `lead_pct` and `pretension_mm` from the device; each
step's moves run one at a time (`client.move_mm(mm, raw=...)` and the wait for its end); Save to
Robolobster writes the block with `config.set calib`. All of them run on one device thread of the
dialog's own and come back to the GUI thread as a queued signal. Cancel during a move stops the film
at once, ahead of that thread. A reply that arrives after Cancel is dropped.

Nothing is written to the device before Save, so Cancel leaves it as it was. Like the wizard, nothing
here names a motor or a nip: the film moves, rollers hold it, the path has a first and a second half.
"""

from __future__ import annotations

import concurrent.futures
import logging
import threading
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QCoreApplication, Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from dumbconvert import app as dc
from lobster_roll import DEVICE_NAME
from lobster_roll.calibration.auto import AutoSetup, Phase
from lobster_roll.calibration.calib_block import CalibBlock, CalibBlockError
from lobster_roll.calibration.wizard import DEFAULT_MAX_MOVE_MM, CalibrationWizard, Field, StepKey, WizardInputError
from lobster_roll.messages import refusal_text
from lobster_roll.capture.page import _Tinted
from lobster_roll.capture.roll_job import FRESH_LIVE_FRAMES, LIVE_WAIT_MS
from lobster_roll.device import protocol as p
from lobster_roll.device.client import DeviceCommandError, DeviceDisconnectedError, DeviceError, RobolobsterClient

__all__ = [
    "ADVANCED_NOTE",
    "ADVANCED_TEXT",
    "SAVE_TEXT",
    "SETUP_INTRO",
    "SETUP_RUNNING",
    "SETUP_TITLE",
    "CalibrationDialog",
    "DeviceDialog",
    "MmField",
    "SetUpDialog",
    "failure_text",
    "parse_mm",
]

log = logging.getLogger("lobster_roll.calibration.page")

TITLE = "Calibrate"
SAVE_TEXT = f"Save to {DEVICE_NAME}"
READING_TEXT = f"Reading the calibration from the {DEVICE_NAME}…"
MOVING_TEXT = "Moving the film…"
SAVING_TEXT = f"Saving to the {DEVICE_NAME}…"
NOT_A_NUMBER = "Enter a number in mm, such as 80.75."
MOVE_FAILED = "Cancel, then start the calibration again."
READ_FAILED = "Cancel and try again."
SAVE_FAILED = f"Nothing was saved. Click {SAVE_TEXT} to try again."
_STOP_REASONS = {"estop": "emergency stop", "stop": "Stop was clicked", "fault": "a fault"}

SETUP_TITLE = f"Set Up {DEVICE_NAME}"
SETUP_INTRO = ("Put film in from the left until a frame is in the gate. Any film works: a strip of at least "
               "6 frames or a whole roll.")
SETUP_RUNNING_TITLE = "Setting up"
SETUP_RUNNING = "Setting up… the film moves a few millimetres back and forth. Don't touch it."
SETUP_RESULT_TITLE = "Result"
SETUP_SAVED = f"Saved to the {DEVICE_NAME}."
SETUP_MOVE_FAILED = "Cancel, then start the set-up again."
CONTINUE_TEXT = "Continue"
TRY_AGAIN_TEXT = "Try Again"
ADVANCED_TEXT = "Advanced…"
ADVANCED_NOTE = "For bench testing. Needs a ruler."


def parse_mm(text: str) -> float | None:
    """A typed distance: "80.75", "80,75", "−0.4" -> the number; "" or anything else -> None.
    DumbConvert's own number fields take the same (NumberEdit.number)."""
    return dc.NumberEdit.number(text.removesuffix("mm").strip())


def failure_text(e: object, then: str) -> str:
    """Why a device call failed, as the Capture page says it, followed by `then` (what to do now):
    "Emergency stop is on. Reset to carry on. Cancel, then start the calibration again." """
    if isinstance(e, p.StoppedEvent):
        why = f"The film stopped before the move ended ({_STOP_REASONS.get(e.reason, e.reason.replace('_', ' '))})."
    elif isinstance(e, DeviceCommandError):
        why = refusal_text(e)
    elif isinstance(e, DeviceDisconnectedError):
        why = f"The {DEVICE_NAME} disconnected."
    else:
        why = f"The {DEVICE_NAME} did not answer."
    return f"{why} {then}"


class MmField(QWidget):
    """A distance typed in mm: the text field with "mm" beside it, as the Export dialog's fields carry
    their unit."""

    def __init__(self, field: Field):
        super().__init__()
        self.field = field
        self.edit = QLineEdit()
        self.edit.setObjectName(f"calib_{field.key}")
        self.edit.setFixedWidth(110)
        self.edit.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.edit.setToolTip(field.label)
        unit = QLabel("mm")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        lay.addWidget(self.edit)
        lay.addWidget(unit)
        lay.addStretch(1)

    def answer(self) -> float | None:
        """The number typed; None when the field is empty. Raises WizardInputError for anything else."""
        text = self.edit.text().strip()
        if not text:
            return None
        value = parse_mm(text)
        if value is None:
            raise WizardInputError(NOT_A_NUMBER)
        return value


class DeviceDialog(QDialog):
    """A dialog that talks to the Robolobster on a device thread of its own (the Calibration dialog and
    Check Calibration's): `_run(signal, job)` runs `job(client)` there and emits `signal(token, result)`;
    `_token` is bumped by Cancel, so a reply that comes back after it is dropped. The thread ends with
    the dialog."""

    def __init__(self, parent: QWidget | None, client: RobolobsterClient):
        super().__init__(parent)
        self.client = client
        self._token = 0                           # bumped by Cancel, so a late reply is dropped
        self._executor: concurrent.futures.ThreadPoolExecutor | None = None
        self.finished.connect(self._shutdown)

    def _run(self, signal, job: Callable[[RobolobsterClient], object]) -> None:
        """Run `job(client)` on the dialog's device thread; its result (or the DeviceError) comes back
        through `signal` with the token of the moment it was asked for."""
        if self._executor is None:
            self._executor = concurrent.futures.ThreadPoolExecutor(1, thread_name_prefix="calibration")
            app = QCoreApplication.instance()
            if app is not None:
                app.aboutToQuit.connect(self._shutdown)
        token, client = self._token, self.client

        def work():
            try:
                result: object = job(client)
            except DeviceError as e:
                result = e
            except Exception as e:  # noqa: BLE001 — the device thread must survive any one failed call
                log.exception("calibration device call failed")
                result = DeviceError(str(e))
            try:
                signal.emit(token, result)
            except RuntimeError:                  # the dialog was deleted with its window
                pass
        self._executor.submit(work)

    def _shutdown(self, *_args) -> None:
        executor, self._executor = self._executor, None
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)

    def _stop_film(self) -> None:
        """Stop the film at once, ahead of the device thread (Cancel during a move)."""
        threading.Thread(target=self._stop, args=(self.client,), name="calibration-stop", daemon=True).start()

    @staticmethod
    def _stop(client: RobolobsterClient) -> None:
        try:
            client.stop()
        except DeviceError as e:
            log.info("stop after Cancel failed: %s", e)


def _read_settings(client: RobolobsterClient) -> tuple[object, ...]:
    """On the device thread: what both dialogs start from."""
    return (client.get_config("calib"), client.get_config("lead_pct"), client.get_config("pretension_mm"),
            client.limits)


def _settings(result: tuple[object, ...]) -> tuple[CalibBlock, float, float, float]:
    """`_read_settings`' answer as (the block the device holds, lead_pct, pretension_mm, its longest move).
    A block that does not decode is the built-in estimate: the device moves by that then, too."""
    calib, lead_pct, pretension_mm, limits = result
    try:
        current = CalibBlock.decode(str(calib))
    except CalibBlockError:
        current = CalibBlock.estimate()
    max_move = float(limits.max_move_mm) if isinstance(limits, p.Limits) else DEFAULT_MAX_MOVE_MM
    return current, float(lead_pct), float(pretension_mm), max_move  # type: ignore[arg-type]


def _title_label() -> QLabel:
    label = QLabel("")
    label.setObjectName("calibTitle")
    f = QFont(label.font())
    f.setPixelSize(15)
    f.setWeight(QFont.Weight.DemiBold)
    label.setFont(f)
    return label


class CalibrationDialog(DeviceDialog):
    """See the module doc. `client` is the connected Robolobster; `wizard` is made from the device's own
    settings when it is not given (tests may pass one)."""

    saved = Signal(str)                           # the block written, base64 (protocol/CALIB.md)

    # From the device thread to the GUI thread (queued: this object lives in the GUI thread)
    _loaded = Signal(int, object)                 # token, (calib, lead_pct, pretension_mm) or the error
    _moved = Signal(int, object)                  # token, the end event or the error
    _written = Signal(int, object)                # token, the value stored or the error

    def __init__(self, parent: QWidget | None, client: RobolobsterClient, wizard: CalibrationWizard | None = None):
        super().__init__(parent, client)
        self.setObjectName("calibrationDialog")
        self.setWindowTitle(TITLE)
        self.setMinimumWidth(520)
        self.wizard = wizard
        self.busy = ""                            # what the device thread is doing: "", "load", "move", "save"
        self.failed = False                       # a move failed: only Cancel is left
        self.texts: list[str] = []                # every title, text, label and hint shown (the wording test)
        self._inputs: dict[str, MmField | QCheckBox] = {}

        self.title = _title_label()
        self.text = QLabel("")
        self.text.setObjectName("calibText")
        self.text.setWordWrap(True)
        self.notice = _Tinted("warn")
        self.notice.setObjectName("calibNotice")
        self.error = _Tinted("danger")
        self.error.setObjectName("calibError")
        self.form_box = QWidget()
        self.form = QFormLayout(self.form_box)
        self.form.setContentsMargins(0, 4, 0, 0)
        self.form.setVerticalSpacing(10)
        self.form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.status = QLabel("")
        self.status.setObjectName("hint")
        self.status.setWordWrap(True)

        self.cancel_btn = dc.button("Cancel", self.reject)
        self.cancel_btn.setObjectName("calibrationCancel")
        self.back_btn = dc.button("Back", self._back)
        self.back_btn.setObjectName("calibrationBack")
        self.next_btn = dc.button("Next", self._next)
        self.next_btn.setObjectName("primary")
        self.next_btn.setDefault(True)
        for b in (self.cancel_btn, self.back_btn):
            b.setAutoDefault(False)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.cancel_btn)
        buttons.addWidget(self.back_btn)
        buttons.addWidget(self.next_btn)

        lay = QVBoxLayout(self)
        lay.setSpacing(10)
        lay.addWidget(self.title)
        lay.addWidget(self.text)
        lay.addWidget(self.notice)
        lay.addWidget(self.form_box)
        lay.addWidget(self.status)
        lay.addWidget(self.error)
        lay.addStretch(1)
        lay.addLayout(buttons)

        self._loaded.connect(self._on_loaded)
        self._moved.connect(self._on_moved)
        self._written.connect(self._on_written)

        if wizard is None:
            self._show_reading()
            self._run(self._loaded, _read_settings)
        else:
            self._show_step()

    # --- The device thread ------------------------------------------------------------------------

    def _on_loaded(self, token: int, result: object) -> None:
        if token != self._token:
            return
        self.busy = ""
        if not isinstance(result, tuple):
            self._fail(failure_text(result, READ_FAILED))
            return
        current, lead_pct, pretension_mm, max_move = _settings(result)
        self.wizard = CalibrationWizard(current, lead_pct=lead_pct, pretension_mm=pretension_mm,
                                        max_move_mm=max_move)
        self._show_step()

    # --- Showing a step ---------------------------------------------------------------------------

    def _show_reading(self) -> None:
        self.busy = "load"
        self.title.setText(TITLE)
        self.text.setText("")
        self.status.setText(READING_TEXT)
        self._set_fields(())
        self._update_buttons()

    def _set_fields(self, fields: tuple[Field, ...]) -> None:
        while self.form.rowCount():
            self.form.removeRow(0)
        self._inputs = {}
        for f in fields:
            if f.kind == "yes_no":
                box = QCheckBox(f.label)
                box.setObjectName(f"calib_{f.key}")
                self.form.addRow("", box)
                self._inputs[f.key] = box
                self.texts.append(f.label)
            else:
                field = MmField(f)
                self.form.addRow(f.label, field)
                self._inputs[f.key] = field
                self.texts.append(f.label)
            if f.hint:
                hint = QLabel(f.hint)
                hint.setObjectName("hint")
                self.form.addRow("", hint)
                self.texts.append(f.hint)
        self.form_box.setVisible(bool(fields))
        first = next((w for w in self._inputs.values() if isinstance(w, MmField)), None)
        if first is not None:
            first.edit.setFocus()

    def _show_step(self) -> None:
        wiz = self.wizard
        assert wiz is not None
        step = wiz.step
        self.title.setText(step.title)
        self.text.setText(step.text)
        self.notice.setText(step.notice)
        self.notice.setVisible(bool(step.notice))
        self.error.setVisible(False)
        self.texts += [step.title, step.text, step.notice]
        self._set_fields(step.fields)
        self.status.setText("")
        if step.key is StepKey.RESULT:
            self.next_btn.setText(SAVE_TEXT)
        elif wiz.finished:
            self.next_btn.setText("Done")
        else:
            self.next_btn.setText("Next")
        self._update_buttons()
        self._move_on()

    def _update_buttons(self) -> None:
        wiz = self.wizard
        done = wiz is not None and wiz.step.key is StepKey.DONE
        waiting = bool(self.busy) or (wiz is not None and bool(wiz.pending_moves))
        self.next_btn.setEnabled(wiz is not None and not waiting and not self.failed)
        self.back_btn.setVisible(not done)
        self.back_btn.setEnabled(wiz is not None and wiz.can_back and not waiting)
        self.cancel_btn.setVisible(not done)
        self.form_box.setEnabled(not waiting)

    def _fail(self, text: str) -> None:
        self.failed = True
        self.status.setText("")
        self.error.setText(text)
        self.error.setVisible(True)
        self.texts.append(text)
        self._update_buttons()

    # --- Moves ------------------------------------------------------------------------------------

    def _move_on(self) -> None:
        """Make the step's next pending move, if there is one."""
        wiz = self.wizard
        if wiz is None or self.busy or self.failed or not wiz.pending_moves:
            return
        order = wiz.pending_moves[0]
        self.busy = "move"
        self.status.setText(MOVING_TEXT)
        self._update_buttons()
        self._run(self._moved, lambda c: c.move_mm(order.mm, raw=order.raw).wait())

    def _on_moved(self, token: int, result: object) -> None:
        if token != self._token:
            return
        self.busy = ""
        wiz = self.wizard
        assert wiz is not None
        if not isinstance(result, p.DoneEvent):
            self._fail(failure_text(result, MOVE_FAILED))
            return
        wiz.moved(result.moved_mm)
        if wiz.pending_moves:
            self._move_on()
            return
        self.status.setText("")
        self._update_buttons()

    # --- The buttons ------------------------------------------------------------------------------

    def answers(self) -> dict[str, float | bool]:
        """The step's answers as the wizard takes them; an empty field is left out (the wizard asks
        for it). Raises WizardInputError for text that is not a number."""
        out: dict[str, float | bool] = {}
        for key, w in self._inputs.items():
            if isinstance(w, QCheckBox):
                out[key] = w.isChecked()
            elif (value := w.answer()) is not None:
                out[key] = value
        return out

    def _next(self) -> None:
        wiz = self.wizard
        if wiz is None or not self.next_btn.isEnabled():
            return
        key = wiz.step.key
        if key is StepKey.DONE:
            self.accept()
            return
        if key is StepKey.RESULT:
            self._save()
            return
        try:
            wiz.next(**self.answers())
        except WizardInputError as e:
            self.error.setText(str(e))
            self.error.setVisible(True)
            self.texts.append(str(e))
            return
        self._show_step()

    def _back(self) -> None:
        wiz = self.wizard
        if wiz is not None and wiz.can_back and not self.busy:
            wiz.back()
            self._show_step()

    def _save(self) -> None:
        wiz = self.wizard
        assert wiz is not None and wiz.result is not None
        encoded = wiz.result.encoded
        self.busy = "save"
        self.error.setVisible(False)
        self.status.setText(SAVING_TEXT)
        self._update_buttons()
        self._run(self._written, lambda c: c.set_config("calib", encoded))

    def _on_written(self, token: int, result: object) -> None:
        if token != self._token:
            return
        self.busy = ""
        wiz = self.wizard
        assert wiz is not None and wiz.result is not None
        if isinstance(result, DeviceError):
            self.status.setText("")
            self.error.setText(failure_text(result, SAVE_FAILED))
            self.error.setVisible(True)
            self.texts.append(self.error.text())
            self._update_buttons()
            return
        encoded = wiz.result.encoded
        wiz.saved()
        self._show_step()
        self.saved.emit(encoded)

    def reject(self) -> None:
        """Cancel (or Esc, or closing the window): stop a move under way, and write nothing."""
        self._token += 1                          # whatever the device thread still answers is dropped
        if self.busy == "move":
            self._stop_film()
        self.busy = ""
        wiz = self.wizard
        if wiz is not None and not wiz.finished:
            wiz.cancel()
        super().reject()


class SetUpDialog(DeviceDialog):
    """See the module doc. `client` is the connected Robolobster; `camera` the camera worker whose
    `live_frame` signal carries live view (with `live_view_running`), or None with no camera; `setup` is
    made from the device's own settings when it is not given (tests may pass one)."""

    saved = Signal(str)                           # the block written, base64 (protocol/CALIB.md)
    advanced = Signal()                           # Advanced…: the dialog closed, open the measuring wizard

    # From the device thread to the GUI thread (queued: this object lives in the GUI thread)
    _loaded = Signal(int, object)                 # token, the device's settings or the error
    _moved = Signal(int, object)                  # token, the end event or the error
    _written = Signal(int, object)                # token, the value stored or the error

    def __init__(self, parent: QWidget | None, client: RobolobsterClient, camera: Any,
                 setup: AutoSetup | None = None):
        super().__init__(parent, client)
        self.setObjectName("setUpDialog")
        self.setWindowTitle(SETUP_TITLE)
        self.setMinimumWidth(520)
        self.camera = camera
        self.setup = setup
        self.started = False                      # Continue was clicked: the set-up runs or ran
        self.busy = ""                            # "", "load", "move", "live" (waiting for a frame), "save"
        self.failed = False                       # a device call failed: only Cancel is left
        self.texts: list[str] = []                # every text shown (the wording test)
        self._need = FRESH_LIVE_FRAMES            # live frames to wait for: after a move, the fresh one
        self._fresh = 0                           # live frames received in this wait
        self._wait = 0                            # bumped per wait for live view, so an old timeout is dropped

        self.title = _title_label()
        self.text = QLabel("")
        self.text.setObjectName("calibText")
        self.text.setWordWrap(True)
        self.progress = dc.RollProgress()
        self.progress.setObjectName("setUpProgress")
        self.status = QLabel("")
        self.status.setObjectName("hint")
        self.status.setWordWrap(True)
        self.error = _Tinted("danger")
        self.error.setObjectName("calibError")
        self.error.setVisible(False)

        self.advanced_link = QLabel(f'<a href="advanced" style="color: {dc.COLORS["accent2"]}; '
                                    f'text-decoration: none;">{ADVANCED_TEXT}</a>')   # the lighter accent
        self.advanced_link.setObjectName("setUpAdvanced")
        self.advanced_link.setTextInteractionFlags(Qt.TextInteractionFlag.LinksAccessibleByMouse)
        self.advanced_link.setToolTip(f"Calibrate the {DEVICE_NAME} by measuring the film with a ruler")
        self.advanced_link.linkActivated.connect(self._advanced)
        self.advanced_note = QLabel(ADVANCED_NOTE)
        self.advanced_note.setObjectName("hint")
        self.cancel_btn = dc.button("Cancel", self.reject)
        self.cancel_btn.setObjectName("setUpCancel")
        self.cancel_btn.setAutoDefault(False)
        self.next_btn = dc.button(CONTINUE_TEXT, self._next)
        self.next_btn.setObjectName("primary")
        self.next_btn.setDefault(True)
        buttons = QHBoxLayout()
        buttons.addWidget(self.advanced_link)
        buttons.addWidget(self.advanced_note)
        buttons.addStretch(1)
        buttons.addWidget(self.cancel_btn)
        buttons.addWidget(self.next_btn)

        lay = QVBoxLayout(self)
        lay.setSpacing(10)
        for w in (self.title, self.text, self.progress, self.status, self.error):
            lay.addWidget(w)
        lay.addStretch(1)
        lay.addLayout(buttons)
        self.texts += [SETUP_TITLE, ADVANCED_TEXT, ADVANCED_NOTE, self.advanced_link.toolTip()]

        self._loaded.connect(self._on_loaded)
        self._moved.connect(self._on_moved)
        self._written.connect(self._on_written)
        if camera is not None:
            camera.live_frame.connect(self._on_live_frame)
            self.finished.connect(self._detach_camera)

        self._show_intro()
        if setup is None:
            self.busy = "load"
            self._say(READING_TEXT)
            self._run(self._loaded, _read_settings)
        self._update_buttons()

    # --- Showing ----------------------------------------------------------------------------------

    def _say(self, text: str) -> None:
        self.status.setText(text)
        if text:
            self.texts.append(text)

    def _show_error(self, text: str) -> None:
        self.error.setText(text)
        self.error.setVisible(bool(text))
        if text:
            self.texts.append(text)

    def _show(self, title: str, text: str) -> None:
        self.title.setText(title)
        self.text.setText(text)
        self.texts += [title, text]

    def _show_intro(self) -> None:
        self._show(SETUP_TITLE, SETUP_INTRO)

    def _fail(self, text: str) -> None:
        """A device call failed: the reason, and only Cancel."""
        self.busy = ""
        self.failed = True
        self._say("")
        self._show_error(text)
        self._update_buttons()

    @property
    def running(self) -> bool:
        """The set-up is moving the film or reading live view."""
        return self.setup is not None and self.setup.measuring and self.started

    def _update_buttons(self) -> None:
        setup = self.setup
        phase = setup.phase if setup is not None else None
        done = phase is Phase.DONE
        if done:
            self.next_btn.setText("Done")
        elif phase is Phase.RESULT:
            self.next_btn.setText(SAVE_TEXT)
        elif phase is Phase.REFUSED:
            self.next_btn.setText(TRY_AGAIN_TEXT)
        else:
            self.next_btn.setText(CONTINUE_TEXT)
        self.next_btn.setEnabled(setup is not None and not self.busy and not self.failed and not self.running)
        self.cancel_btn.setVisible(not done)
        still = not self.running and self.busy != "save" and phase is not Phase.DONE   # the film is still
        self.advanced_link.setVisible(still)
        self.advanced_note.setVisible(still)
        if self.running:
            frac = setup.progress if setup is not None else 0.0
            self.progress.show_progress(SETUP_TITLE, frac, text=f"{round(frac * 100)} %")
        else:
            self.progress.hide()

    # --- The buttons ------------------------------------------------------------------------------

    def _next(self) -> None:
        setup = self.setup
        if setup is None or not self.next_btn.isEnabled():
            return
        phase = setup.phase
        if phase is Phase.DONE:
            self.accept()
            return
        if phase is Phase.RESULT:
            self._save()
            return
        if phase is Phase.REFUSED:
            setup.retry()
        self._show_error("")
        self._show(SETUP_RUNNING_TITLE, SETUP_RUNNING)
        self.started = True
        self._need = FRESH_LIVE_FRAMES            # the film was just put in: a frame from now on
        self._drive()

    def _advanced(self, *_args) -> None:
        """Advanced…: close (writing nothing) and ask for the measuring wizard."""
        if self.advanced_link.isHidden():
            return
        self.advanced.emit()
        self.reject()

    def reject(self) -> None:
        """Cancel (or Esc, or closing the window): stop a move under way, and write nothing. The film
        stays where it is."""
        self._token += 1                          # whatever the device thread still answers is dropped
        self._wait += 1
        if self.busy == "move":
            self._stop_film()
        self.busy = ""
        setup = self.setup
        if setup is not None and not setup.finished:
            setup.cancel()
        super().reject()

    # --- Running the set-up -----------------------------------------------------------------------

    def _on_loaded(self, token: int, result: object) -> None:
        if token != self._token:
            return
        self.busy = ""
        if not isinstance(result, tuple):
            self._fail(failure_text(result, READ_FAILED))
            return
        current, lead_pct, pretension_mm, max_move = _settings(result)
        self.setup = AutoSetup(current, lead_pct=lead_pct, pretension_mm=pretension_mm, max_move_mm=max_move)
        self._say("")
        self._update_buttons()

    def _drive(self) -> None:
        """Hand the set-up what it asks for next: make its move, wait for a frame, or show how it ended."""
        setup = self.setup
        assert setup is not None
        order = setup.next_move
        if order is not None:
            self.busy = "move"
            self._update_buttons()
            self._run(self._moved, lambda c: c.move_mm(order.mm, raw=order.raw).wait())
        elif setup.wants_frame:
            self._wait_for_live()
        else:
            self._show_end()

    def _on_moved(self, token: int, result: object) -> None:
        if token != self._token:
            return
        self.busy = ""
        setup = self.setup
        assert setup is not None
        if not isinstance(result, p.DoneEvent):
            self._fail(failure_text(result, SETUP_MOVE_FAILED))
            return
        setup.moved(result.moved_mm)
        self._need = FRESH_LIVE_FRAMES            # live view runs behind: skip frames taken before the stop
        self._drive()

    def _wait_for_live(self) -> None:
        """Wait for the `_need`-th live frame from now, at most `LIVE_WAIT_MS`; no live view is no frame."""
        if self.camera is None or not getattr(self.camera, "live_view_running", False):
            self._hand(None)
            return
        self.busy = "live"
        self._fresh = 0
        self._wait += 1
        wait = self._wait
        self._update_buttons()
        QTimer.singleShot(LIVE_WAIT_MS, self, lambda: self._live_timeout(wait))

    def _on_live_frame(self, image: Any) -> None:
        if self.busy != "live":
            return
        self._fresh += 1
        if self._fresh >= self._need:
            self._hand(image)

    def _live_timeout(self, wait: int) -> None:
        if wait != self._wait or self.busy != "live":
            return
        log.warning("live view sent %d frames in %d ms during set-up", self._fresh, LIVE_WAIT_MS)
        self._hand(None)

    def _hand(self, image: Any) -> None:
        """Give the set-up the frame it asked for (None: no live view) and carry on."""
        setup = self.setup
        assert setup is not None
        self._wait += 1
        self.busy = ""
        self._need = 1                            # the film has not moved since: the next frame will do
        setup.seen(image)
        self._drive()

    def _detach_camera(self, *_args) -> None:
        try:
            self.camera.live_frame.disconnect(self._on_live_frame)
        except (RuntimeError, TypeError):
            pass

    def _show_end(self) -> None:
        setup = self.setup
        assert setup is not None
        if setup.phase is Phase.REFUSED:
            self._show_intro()
            self._show_error(setup.refusal or "")
        elif setup.result is not None:
            self._show(SETUP_RESULT_TITLE, setup.result.summary)
        self._update_buttons()

    # --- Saving -----------------------------------------------------------------------------------

    def _save(self) -> None:
        setup = self.setup
        assert setup is not None and setup.result is not None
        encoded = setup.result.encoded
        self.busy = "save"
        self._show_error("")
        self._say(SAVING_TEXT)
        self._update_buttons()
        self._run(self._written, lambda c: c.set_config("calib", encoded))

    def _on_written(self, token: int, result: object) -> None:
        if token != self._token:
            return
        self.busy = ""
        setup = self.setup
        assert setup is not None and setup.result is not None
        if isinstance(result, DeviceError):
            self._say("")
            self._show_error(failure_text(result, SAVE_FAILED))
            self._update_buttons()
            return
        setup.saved()
        self._say(SETUP_SAVED)
        self._update_buttons()
        self.saved.emit(setup.result.encoded)
