"""What the end-to-end tests drive: `Rig` (the simulator at the bench) and `App` (the running window).

The fixture that makes them is `app` in `conftest.py`; the module doc there says how the tests run.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

TESTS = Path(__file__).resolve().parents[1]
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

import lr_tests  # noqa: E402, F401  (isolated settings for DumbConvert and Lobster Roll; scratch removed at exit)
from lr_tests.centring import SimulatedPerson  # noqa: E402
from PySide6.QtCore import Qt, QTimer  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QComboBox, QMessageBox, QPushButton  # noqa: E402

import dumbconvert.app as dc  # noqa: E402
from lobster_roll.advance import strategy as s  # noqa: E402
from lobster_roll.advance.settings_panel import NumberField  # noqa: E402
from lobster_roll.advance.strip import frame_centre_mm  # noqa: E402
from lobster_roll.camera import simulated  # noqa: E402
from lobster_roll.capture import roll_job as rj  # noqa: E402
from lobster_roll.capture.roll_job import Prompt, PromptKind, RollJob, State  # noqa: E402
from lobster_roll.device import protocol as p  # noqa: E402
from lobster_roll.sim.robolobster import LIMITS  # noqa: E402

JOG_NAMES = {10.0: "jogForward10", 1.0: "jogForward1", -1.0: "jogBack1", -10.0: "jogBack10"}
CENTRED_MM = 0.6           # a frame jogged into place with the 1 mm buttons is within this of the centre
MOVE_TIMEOUT_S = 60.0
# The film moves at the device's top speed (`LIMITS.max_speed_mm_s`, 9 mm/s; the default cruise is 6),
# set over the protocol as any host may, so a 36-frame roll takes minutes, not more.
CRUISE_MM_S = float(LIMITS.max_speed_mm_s)
# Until it is calibrated, the simulated Robolobster's rollers move the film 2 % more (first section) or
# less (second) than asked: the hidden calibration error of `FilmTruth.mm_per_step`, a placeholder
# (docs/SIMULATOR.md). Distances the film really moved are checked against what was asked within this,
# with room for the gearbox play and the downstream lead.
ROLLER_ERROR = 0.025


class Rig:
    """The simulator as a person at the bench handles it: `ControlHandler` (in process) or
    `ControlClient` (a SimServer's control port); both take the control port's commands."""

    def __init__(self, link: Any):
        self.link = link

    def request(self, cmd: str, **params: Any) -> dict[str, Any]:
        return self.link.request(cmd, **params)

    def truth(self) -> dict[str, Any]:
        return self.request("truth")["truth"]

    def film(self) -> dict[str, Any]:
        """The film part of the truth: where the film really is (the device cannot tell)."""
        film = self.truth()["film"]
        assert film is not None, "no film in the simulator"
        return film

    def offset_mm(self) -> float:
        """The film's true offset under the gate centre, from its leading edge (`FilmTruth.film_offset_mm`)."""
        return float(self.film()["offset_mm"])

    def load(self, format: str, **params: Any) -> dict[str, Any]:
        """Feed film in at the loading point (`load`): a strip, or `uncut=True` for a whole roll."""
        return self.request("load", format=format, **params)["truth"]["film"]

    def fault(self, spec: str) -> None:
        """Inject a fault, written as `--fault` takes it: `disconnect:at_mm=10`, `slip:rate=0.02`."""
        self.request("fault", spec=spec)

    def clear(self, kind: str | None = None) -> None:
        self.request("clear", **({} if kind is None else {"kind": kind}))

    def close(self) -> None:
        self.link.close()


@dataclass
class App:
    """The running app in one mode, and what a test needs to drive it."""

    mode: str
    win: Any
    rig: Rig
    qtbot: Any
    output: Path                                   # Settings › Output folder (Roll scan)
    manual_folder: Path                            # Settings › Manual folder (Capture Frame)
    events: list[p.Event] = field(default_factory=list)   # every event the app's client received
    # Who centres the frames the roll asks to be centred: None, the Manual panel's 1 mm arrows to
    # `CENTRED_MM` (`jog_to`); a `SimulatedPerson`, the page's keys to their aim, then Return
    person: SimulatedPerson | None = None

    # --- What is on screen ------------------------------------------------------------------------

    @property
    def page(self) -> Any:
        return self.win.capture_page

    @property
    def manual(self) -> Any:
        return self.win.capture_manual

    @property
    def job(self) -> RollJob:
        job = self.win.capture_roll.job
        assert job is not None, "no Roll scan was started"
        return job

    def button(self, name: str) -> QPushButton:
        b = self.page.findChild(QPushButton, name)
        assert b is not None, name
        return b

    def status(self) -> str:
        return self.win.statusBar().currentMessage()

    def camera(self) -> simulated.SimulatedCamera:
        """The simulated camera the app opened (inside its camera worker)."""
        worker = self.manual.camera
        assert worker is not None and isinstance(worker.camera, simulated.SimulatedCamera)
        return worker.camera

    def frame_shots(self) -> list[simulated.Shot]:
        """Every still the camera took, except the Roll scan's test still in `liveview/`."""
        return [sh for sh in self.camera().shots if rj.LIVEVIEW not in sh.path.parts]

    def done_events(self) -> list[p.DoneEvent]:
        return [e for e in self.events if isinstance(e, p.DoneEvent)]

    # --- Doing things ---------------------------------------------------------------------------

    def wait(self, cond: Callable[[], object], what: str, timeout_s: float = MOVE_TIMEOUT_S) -> None:
        """Spin the event loop until `cond()` is true; fail naming `what` and what the app shows."""
        try:
            self.qtbot.waitUntil(lambda: bool(cond()), timeout=int(timeout_s * 1000))
        except Exception as e:  # pytest-qt's TimeoutError
            job = self.win.capture_roll.job
            asked = self.page.roll_prompt
            raise AssertionError(
                f"[{self.mode}] timed out after {timeout_s:g} s waiting for {what}; status bar "
                f"{self.status()!r}, roll {job.state if job is not None else None}, "
                f"question {asked.text if asked is not None else None!r}") from e

    def click(self, widget: QPushButton | str) -> None:
        """Click a button the way a person does: it must be shown and enabled."""
        b = self.button(widget) if isinstance(widget, str) else widget
        assert b.isVisibleTo(self.win), f"{b.objectName() or b.text()} is not shown"
        assert b.isEnabled(), f"{b.objectName() or b.text()} is not enabled"
        b.click()          # QTest's synthetic clicks in quick succession turn into double-clicks

    def show_tab(self, index: int) -> None:
        self.win.tab_buttons[index].click()
        self.wait(lambda: self.win.tab_buttons[index].isChecked(), "the tab to show")

    def type_number(self, number: NumberField, value: float) -> None:
        """Click a number field, type `value` and press Return (DumbConvert's NumberEdit)."""
        number.button.click()
        edits = [e for e in number.findChildren(dc.NumberEdit) if e.isVisible()]
        assert edits, "the field did not open for typing"
        edit = edits[-1]
        edit.selectAll()
        self.qtbot.keyClicks(edit, f"{value:g}")
        self.qtbot.keyClick(edit, Qt.Key.Key_Return)
        self.wait(lambda: number.value() == value, f"the field to read {value:g}", 5)

    def choose_format(self, name: str) -> None:
        """Settings › Frame advance › Film format, then back to the Capture tab (which reads it again)."""
        self.show_tab(3)
        combo = self.win.findChild(QComboBox, "filmFormat")
        assert combo is not None
        i = combo.findData(name)
        assert i >= 0, name
        boxes: list[str] = []
        asks = s.film_changes(s.selected_preset(), name)  # 35 mm <-> 120: check the film parts first
        if asks:
            self.answer_message_box("Continue", boxes)
        combo.setCurrentIndex(i)
        combo.activated.emit(i)                       # what picking it in the list sends
        assert s.selected_preset() == name
        assert boxes == ([s.FILM_PARTS_CHECK] if asks else []), boxes
        self.show_tab(4)

    def answer_message_box(self, button: str, texts: list[str], tries: int = 100) -> None:
        """Click `button` on the next message box (a modal one runs its own event loop, so this waits
        for it on a timer); its text goes to `texts`."""

        def look(left: int = tries) -> None:
            box = QApplication.activeModalWidget()
            if isinstance(box, QMessageBox) and box.isVisible():
                texts.append(box.text())
                go = next((b for b in box.buttons() if b.text() == button), None)
                assert go is not None, [b.text() for b in box.buttons()]
                go.click()
            elif left > 0:
                QTimer.singleShot(50, lambda: look(left - 1))
        QTimer.singleShot(0, look)

    def connect(self) -> None:
        """Connect on the Capture page: hello, then the camera opens and live view runs."""
        self.click("captureConnect")
        self.wait(lambda: self.page.connected, "the Robolobster to connect")
        self.wait(lambda: self.manual.camera_open and self.manual.camera.live_view_running,
                  "the camera and live view")
        client = self.manual.client
        assert client is not None and client.simulated
        client.set_config("cruise_mm_s", CRUISE_MM_S)

    def wait_still(self) -> None:
        """Until the film has stopped and the page takes the next request."""
        self.wait(lambda: not self.page.moving, "the move to end")

    def jog_to(self, offset_mm: float, tol_mm: float = CENTRED_MM) -> None:
        """Jog the film with the Manual panel's arrows until the gate centre is within `tol_mm` of
        `offset_mm` along the film, reading where the film really is from the rig, as a person
        reads the crosshair. Tens first, then ones; the rollers' hidden error is why it looks again."""
        for _ in range(60):
            miss = offset_mm - self.rig.offset_mm()
            if abs(miss) <= tol_mm:
                return
            step = 10.0 if abs(miss) >= 10 else 1.0
            self.click(JOG_NAMES[step if miss > 0 else -step])
            assert self.page.moving, "the jog started"
            self.wait_still()
        raise AssertionError(f"could not jog the film to {offset_mm:g} mm (at {self.rig.offset_mm():g} mm)")

    def frame_centre_mm(self, k: int) -> float:
        """Where frame `k` of the film in the simulator is centred, from its leading edge (`FilmTruth`)."""
        film = self.rig.film()
        return film["leader_mm"] + frame_centre_mm(k, film["pitch_mm"], tuple(film["frame_pitches"]),
                                                    film["pitch_drift_mm_per_frame"])

    def centre_frame(self, k: int) -> float:
        """Centre frame `k` as the frames that teach the spacing or are re-centred are: with the Manual
        panel's arrows (`jog_to`), or, when `person` is set, with the page's keys as that person does
        (`SimulatedPerson.centre`, reading the rig's truth for live view). Returns where frame `k` was
        left from the gate centre (mm, + forward)."""
        if self.person is None:
            self.jog_to(self.frame_centre_mm(k))
        else:
            centre = self.frame_centre_mm(k)
            self.person.centre(lambda: self.rig.offset_mm() - centre, self.press_jog)
        return self.rig.offset_mm() - self.frame_centre_mm(k)

    def press(self, key: Qt.Key, mod: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier) -> None:
        """Press a key on the Capture page (its page-local shortcuts). The window is brought to the front
        first: a shortcut only fires in the active window, and a message box closed earlier leaves none."""
        if not self.win.isActiveWindow():
            self.win.activateWindow()
            self.wait(self.win.isActiveWindow, "the window to be active", 5)
        QTest.keyClick(self.page, key, mod)

    def press_jog(self, mm: float) -> None:
        """The jog key for `mm` (a `SimulatedPerson`'s press): Shift+arrow 10 mm, the arrow 1 mm, Alt+arrow
        the nudge (`FINE_JOGS`, about 0.02 mm); waits for the device's done of that move."""
        key = Qt.Key.Key_Right if mm > 0 else Qt.Key.Key_Left
        if abs(mm) >= 5:
            mod = Qt.KeyboardModifier.ShiftModifier
        elif abs(mm) >= 0.5:
            mod = Qt.KeyboardModifier.NoModifier
        else:
            mod = Qt.KeyboardModifier.AltModifier
        done = len(self.done_events())
        self.press(key, mod)
        self.wait(lambda: len(self.done_events()) > done and not self.page.moving, f"the {mm:+g} mm jog to end", 10)

    def use_saved_spacing(self, format: str, pitch_mm: float) -> None:
        """As if an earlier roll had taught `pitch_mm` for the camera open and `format` and remembered it:
        the next roll's frame 1 offers it, and Continue scans the roll at it without teaching."""
        info = self.manual.camera_info
        assert info is not None, "no camera open"
        s.set_taught_pitch_mm(info.model, format, pitch_mm)

    def start_roll(self, name: str, frames: int, per_strip: int) -> RollJob:
        """Fill in the Roll scan panel and click Start Roll Scan."""
        edit = self.page.roll_name_edit
        edit.selectAll()
        self.qtbot.keyClicks(edit, name)
        assert self.page.roll_name() == name
        self.type_number(self.page.roll_frames, frames)
        self.type_number(self.page.roll_per_strip, per_strip)
        self.click("startRollScan")
        return self.job

    def answer(self, *until: State, handle: Callable[[Prompt], None] | None = None,
               stop: Callable[[], bool] | None = None, timeout_s: float = MOVE_TIMEOUT_S) -> list[Prompt]:
        """Answer the roll's questions with Continue until it reaches one of `until` (or `stop()` is
        true); `handle(prompt)` runs first (load the strip, type the leader, centre the frame). A frame
        that teaches the spacing or is to be centred again (`PromptKind.TEACH`, `RECENTRE`) is centred first
        (`centre_frame`), as a person does; with `person` set, Return confirms it instead of Continue.
        Returns the prompts seen. `timeout_s` is per step: the longest a frame, a load or a question may take."""
        seen: list[Prompt] = []

        def ended() -> bool:
            return self.job.state in until or (stop is not None and stop())
        while True:
            mark = self.progress()
            self.wait(lambda was=mark: ended() or self.prompt_ready() or self.progress() != was,
                      f"the roll to move on, ask something or reach {', '.join(until) or 'its end'}", timeout_s)
            if ended():
                return seen
            if not self.prompt_ready():
                continue                              # a step further: the timeout starts again
            prompt = self.page.roll_prompt
            seen.append(prompt)
            if handle is not None:
                handle(prompt)
            if prompt.kind in (PromptKind.TEACH, PromptKind.RECENTRE):
                self.centre_frame(self.job.spec.strip_of(prompt.frame)[1])
                self.wait(self.prompt_ready, "Continue after the jogs", 10)
                if self.person is not None:
                    self.press(Qt.Key.Key_Return)          # Return confirms the centring (as Continue)
                    self.wait(lambda asked=prompt: self.page.roll_prompt is not asked, "Return to confirm", 10)
                    continue
            self.click(self.page.continue_btn)
            self.wait(lambda asked=prompt: self.page.roll_prompt is not asked, "the question to go", 10)

    def loading(self, format: str, **film: Any) -> Callable[[Prompt], None]:
        """A `handle` for `answer`: at "Load the strip", feed this film in (`Rig.load`), as the user does."""

        def handle(prompt: Prompt) -> None:
            if prompt.kind == PromptKind.LOAD:
                self.rig.load(format, **film)

        return handle

    def progress(self) -> tuple[str, int]:
        """Where the roll is: its state and the frames saved (they change at every step)."""
        job = self.job
        return job.state, job.frames_saved

    def prompt_ready(self) -> bool:
        return self.page.roll_prompt is not None and self.page.continue_btn.isEnabled()

    def roll_folder(self) -> Path:
        folder = self.job.folder
        assert folder is not None, "the roll made no folder"
        return folder


def assert_spacing(shots: list[simulated.Shot], pitch_mm: float, tol: float = ROLLER_ERROR) -> None:
    """Consecutive frames, as the camera saw them, are one pitch apart (within the rollers' hidden error)."""
    offsets = [sh.film_offset_mm for sh in shots]
    assert all(o is not None for o in offsets), "the camera saw film at every frame"
    gaps = [b - a for a, b in zip(offsets, offsets[1:])]  # type: ignore[operator]
    bad = [(n, round(g, 3)) for n, g in enumerate(gaps, 2) if abs(g - pitch_mm) > pitch_mm * tol]
    assert not bad, f"frames not {pitch_mm:g} mm apart (frame, gap from the one before): {bad}"
