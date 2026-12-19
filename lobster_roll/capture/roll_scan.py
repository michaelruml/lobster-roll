"""Roll scan: the Capture page's Roll scan panel, run as a `RollJob` on Manual mode's devices.

    scan = RollScan(page, main_window, manual, resume_offer)    # built with the window (hook `capture-tab`)
    # Start Roll Scan: a RollJob for the name, frames and Settings › Frame advance; Continue answers it
    # when it ends, the folder goes to Convert under the roll's name (handoff.hand_over)
    scan.shutdown()                                             # also runs when the app quits

One job at a time. The page shows the job's state, its questions (Continue, and Cancel before the film
moves), its warnings and faults; status messages go to the window's status bar ("Scanning frame 12 of
36…", "Load the next strip, then click Continue.", "Roll scanned: 36 frames."), and the progress to the
page's own `RollProgress`, never the window's (DumbConvert drives that one). A job ended by Stop offers
"Convert the 14 frames scanned", which hands the folder over the same way. A roll resumed at start
(`ResumeOffer.resumed`) is taken over here like one started here.

While the job teaches the frame spacing, Continue (or Return) confirms the frame centred, with the page's
"Remember for this camera and format" box; Teach Again turns down a remembered spacing. The spacing the
job moves by once taught shows in the summary under the fields. Re-centre (or C) during the scan makes
the next frame wait to be centred the same way; the spacing follows it.

The roll's frame count is saved under `capture/roll_frames` (default 36); frames per strip is the selected
film format's own setting, shared with Settings › Frame advance.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import QCoreApplication, QObject

from lobster_roll import prefs
from lobster_roll.advance import strategy as s
from lobster_roll.advance.strip import leader_needed_mm, strip_length_mm
from lobster_roll.capture import handoff
from lobster_roll.capture.roll_job import (
    DEFAULT_FRAMES,
    ENDED,
    PromptKind,
    RollJob,
    RollSpec,
    State,
    next_roll_name,
)

__all__ = ["ROLL_FRAMES_KEY", "RollScan", "advance_summary", "clean_roll_name", "roll_frames", "set_roll_frames"]

log = logging.getLogger("lobster_roll.capture.roll_scan")

ROLL_FRAMES_KEY = "capture/roll_frames"
FRAMES_MAX = 999

_UNSAFE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


def roll_frames() -> int:
    """How many frames a Roll scan takes (default 36)."""
    try:
        n = int(float(str(prefs.settings().value(ROLL_FRAMES_KEY, DEFAULT_FRAMES))))
    except Exception as e:  # noqa: BLE001 — a broken store must not stop a scan
        log.warning("could not read %s: %s", ROLL_FRAMES_KEY, e)
        n = DEFAULT_FRAMES
    return min(max(n, 1), FRAMES_MAX)


def set_roll_frames(n: int) -> None:
    prefs.settings().setValue(ROLL_FRAMES_KEY, min(max(int(n), 1), FRAMES_MAX))


def clean_roll_name(text: str) -> str:
    """A name safe for the roll's folder and file names: no path or reserved characters, no leading dot
    (DumbConvert skips files that start with one). "" when nothing is left."""
    name = _UNSAFE.sub("-", text).strip().strip(".").strip()
    return re.sub(r"\s+", " ", name)


def _strips_text(spec: RollSpec) -> str:
    strips = spec.strips()
    if len(strips) == 1:
        return f"One strip of {strips[0]}"
    full = strips.count(spec.frames_per_strip)
    if full == len(strips):
        return f"{full} strips of {spec.frames_per_strip}"
    return f"{full} strip{'s' if full != 1 else ''} of {spec.frames_per_strip} and one of {strips[-1]}"


def advance_summary(spec: RollSpec, learned_mm: float | None = None) -> str:
    """The frame-advance summary under the panel's fields:
    "35 mm film, 38 mm a frame. 6 strips of 6, no leader." Detection adds that it is not here yet; a
    spacing the scan learned (`learned_mm`) replaces the distance: "77.3 mm a frame (learned)"."""
    pitch = f"{spec.pitch_mm:g} mm a frame" if learned_mm is None else f"{learned_mm:.1f} mm a frame (learned)"
    text = f"{spec.preset} film, {pitch}. {_strips_text(spec)}"
    needs = any(leader_needed_mm(strip_length_mm(f, spec.pitch_mm)) for f in set(spec.strips()))
    text += f", {spec.leader_mm:g} mm leader." if needs else ", no leader."
    if spec.strategy == s.DETECT:
        text += " Detect is not ready yet: the film moves by the distance."
    return text


class RollScan(QObject):
    """Runs the Roll scan panel; see the module doc. `job_kwargs` go to every `RollJob` (tests pass a
    shorter `settle_s`); `hand_over` is `handoff.hand_over` unless given."""

    def __init__(self, page: Any, main_window: Any, manual: Any, resume_offer: Any = None, *,
                 job_kwargs: dict | None = None, hand_over: Callable[..., Any] | None = None) -> None:
        super().__init__(page)
        self.page = page
        self.main_window = main_window
        self.manual = manual
        self.resume_offer = resume_offer
        self.job_kwargs = job_kwargs or {}
        self._hand_over = hand_over or handoff.hand_over
        self.job: RollJob | None = None
        self.stopped_folder: Path | None = None     # what Convert the N frames scanned hands over
        self.stopped_name = ""

        page.roll_start.connect(self.start)
        page.roll_pause.connect(self.pause)
        page.roll_resume.connect(self.resume)
        page.roll_stop.connect(self.stop)
        page.roll_retake.connect(self.retake)
        page.roll_continue.connect(self.answer)
        page.roll_cancel.connect(self.cancel)
        page.roll_teach_again.connect(self.teach_again)
        page.roll_recentre.connect(self.recentre)
        page.roll_convert.connect(self.convert_stopped)
        page.roll_frames_set.connect(self._frames_set)
        page.roll_per_strip_set.connect(self._per_strip_set)
        page.activated.connect(self.refresh)
        if resume_offer is not None:
            resume_offer.resumed.connect(self.adopt)
        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)
        self.refresh(name=True)

    # --- The fields -------------------------------------------------------------------------------

    def spec(self) -> RollSpec:
        """The roll as the panel and Settings › Frame advance have it now, for the camera open."""
        name = clean_roll_name(self.page.roll_name()) or next_roll_name()
        info = getattr(self.manual, "camera_info", None)
        camera = info.model if info is not None and getattr(self.manual, "camera_open", False) else ""
        return RollSpec.from_settings(name, frames=roll_frames(), camera=camera)

    def refresh(self, name: bool = False) -> None:
        """Show the saved fields and the summary again (the Settings page may have changed them). The
        roll name is suggested anew with `name`, or when the field is empty; a running job's are kept."""
        if self.job is not None and self.job.state not in (*ENDED, State.IDLE):
            return
        text = self.page.roll_name() if not name else ""
        text = clean_roll_name(text) or next_roll_name()
        spec = RollSpec.from_settings(text, frames=roll_frames())
        self.page.show_roll_fields(text, spec.frames, spec.frames_per_strip, advance_summary(spec))

    def _frames_set(self, n: int) -> None:
        set_roll_frames(n)
        self.refresh()

    def _per_strip_set(self, n: int) -> None:
        s.set_preset_frames_per_strip(s.selected_preset(), n)
        panel = getattr(self.main_window, "frame_advance", None)   # Settings › Frame advance shows it too
        if panel is not None and hasattr(panel, "reload"):
            panel.reload()
        self.refresh()

    # --- The job ----------------------------------------------------------------------------------

    def start(self) -> None:
        """Start Roll Scan: a new job for the roll in the fields."""
        if self.job is not None and self.job.state not in (*ENDED, State.IDLE):
            return
        self._drop_job()
        self.page.offer_convert(0)
        self.page.show_roll_warning(None)
        self.page.show_roll_fault(None)
        self.stopped_folder = None
        spec = self.spec()
        self.page.roll_name_edit.setText(spec.name)
        job = RollJob(spec, device=lambda: self.manual.client, camera=lambda: self.manual.camera,
                      **self.job_kwargs)
        self._attach(job)
        if self.resume_offer is not None:              # a new roll takes the place of the one left over
            self.resume_offer.folder = None
            self.page.show_resumable(None)
        job.start()

    def adopt(self, job: RollJob) -> None:
        """A roll resumed at start (Resume Roll): show and run it like one started here."""
        self._drop_job()
        self.page.offer_convert(0)
        spec = job.spec
        self.page.show_roll_fields(spec.name, spec.frames, spec.frames_per_strip,
                                   advance_summary(spec, job.roll.pitch_override_mm))
        self._attach(job)
        self.page.show_roll(job.state)
        self.page.roll_progress.show_progress(spec.name, job.frames_saved / spec.frames,
                                              self._progress_text(job.frames_saved, spec.frames))

    def _attach(self, job: RollJob) -> None:
        self.job = job
        job.setParent(self)
        job.state_changed.connect(self._on_state)
        job.message.connect(lambda text: self.page.say(text, 0))
        job.warning.connect(self.page.show_roll_warning)
        job.prompt.connect(self.page.show_roll_prompt)
        job.progress.connect(self._on_progress)
        job.refused.connect(self._on_refused)
        job.faulted.connect(self.page.show_roll_fault)
        job.spacing_set.connect(self._on_spacing)
        job.finished.connect(self._on_finished)
        job.stopped.connect(self._on_stopped)

    def _drop_job(self) -> None:
        job, self.job = self.job, None
        if job is not None:
            job.shutdown()
            job.deleteLater()

    def pause(self) -> None:
        if self.job is not None:
            self.job.pause()

    def resume(self) -> None:
        if self.job is not None:
            self.page.show_roll_fault(None)
            self.job.resume()

    def stop(self) -> None:
        if self.job is not None:
            self.job.stop()

    def retake(self) -> None:
        if self.job is not None:
            self.job.retake()

    def answer(self, leader_mm: float | None = None) -> None:
        job = self.job
        if job is None:
            return
        self._remember_choice(job)
        self.page.show_roll_prompt(None)
        job.answer(leader_mm)

    def teach_again(self) -> None:
        job = self.job
        if job is None:
            return
        self._remember_choice(job)
        self.page.show_roll_prompt(None)
        job.teach_again()

    def recentre(self) -> None:
        """Re-centre (or C): the next frame waits to be centred on the lines before it is scanned."""
        if self.job is not None:
            self.job.recentre()

    def _remember_choice(self, job: RollJob) -> None:
        prompt = job.pending_prompt
        if prompt is not None and prompt.kind == PromptKind.TEACH:
            job.remember_spacing = prompt.remember and self.page.remember_spacing.isChecked()

    def cancel(self) -> None:
        if self.job is not None:
            self.page.show_roll_prompt(None)
            self.job.cancel()

    def shutdown(self) -> None:
        """The app is closing: end the job's thread; its saved state stays for Resume Roll."""
        if self.job is not None:
            self.job.shutdown()

    # --- What the job says ------------------------------------------------------------------------

    def _on_state(self, state: str) -> None:
        job = self.job
        if job is not None and job.pending_prompt is None and self.page.roll_prompt is not None:
            self.page.show_roll_prompt(None)            # the question was answered or dropped (a fault)
        self.page.show_roll(state)

    @staticmethod
    def _progress_text(saved: int, frames: int) -> str:
        return f"{saved} of {frames} frames"

    def _on_spacing(self, pitch_mm: float) -> None:
        job = self.job
        if job is not None:
            spec = job.spec
            self.page.show_roll_fields(spec.name, spec.frames, spec.frames_per_strip, advance_summary(spec, pitch_mm))

    def _on_progress(self, saved: int, frames: int) -> None:
        job = self.job
        if job is None or job.state in ENDED:          # a frame's report after Stop: "stopped after" stays
            return
        name = job.spec.name
        self.page.roll_progress.show_progress(name, saved / max(frames, 1),
                                              f"{name}: {self._progress_text(saved, frames)}")

    def _on_refused(self, _text: str) -> None:
        self.page.show_roll_prompt(None)
        self.page.roll_progress.hide()
        self.page.show_roll(State.IDLE)

    def _on_finished(self, folder: Path, name: str) -> None:
        self.page.roll_progress.show_done(name, "roll scanned")
        self.refresh(name=True)
        self.hand_over(folder, name)

    def _on_stopped(self, folder: Path, frames: int) -> None:
        job = self.job
        name = job.spec.name if job is not None else folder.name
        self.page.roll_progress.show_done(name, f"stopped after {frames} frame{'s' if frames != 1 else ''}")
        self.stopped_folder, self.stopped_name = (folder, name) if frames else (None, "")
        self.page.offer_convert(frames)
        self.refresh(name=True)

    def convert_stopped(self) -> None:
        """Convert the N frames scanned: the stopped roll's folder to Convert, as a finished one."""
        folder, name = self.stopped_folder, self.stopped_name
        if folder is None:
            return
        self.stopped_folder = None
        self.page.offer_convert(0)
        self.hand_over(folder, name)

    def hand_over(self, folder: Path, name: str) -> None:
        try:
            self._hand_over(self.main_window, folder, name)
        except Exception:  # noqa: BLE001 — the frames are on disk; the user can still drop the folder in
            log.exception("hand-over of %s failed", folder)
            self.page.say(f"Could not open {name} in Convert. Its frames are in {folder}.", 0)
