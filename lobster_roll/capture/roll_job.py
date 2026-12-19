"""Roll scan: `RollJob`, the state machine that scans a roll frame by frame, and the folder it fills.

    spec = RollSpec.from_settings("Roll_012", frames=36)    # format, pitch, strips, leader: Settings
    job = RollJob(spec, device=lambda: manual.client, camera=lambda: manual.camera)
    job.prompt.connect(panel.ask)          # a Prompt: the panel shows it, Continue calls job.answer()
    job.start()                            # ARM -> LOAD -> TEACH -> per frame SETTLE, CAPTURE, SAVED, ADVANCE -> DONE
    job.pause(); job.resume(); job.stop(); job.retake(); job.teach_again(); job.recentre()

States (`State`), each entered only from a slot that reacts to a signal: the device thread's result, the
camera worker's `captured` / `error` / `controls_changed`, the user's answer to a prompt, or a button.
Nothing blocks the GUI thread and nothing polls.

- `ARM`: refuses to start without a connected, verified Robolobster and an open camera, or when a strip
  plus its leader is too short to cross between the sections (`strip.check_strip`). Then it asks for the
  O-ring, Insert and adapter check, asks for the leader when the strips need one (and warns when the
  hand-over has little margin), takes one test still into `liveview/` and aborts with `NotRaw` if it is
  not a RAW, before the film has moved at all; reads the exposure and sets it once (it is read back
  before every shot), `zero`s the Robolobster and reads how its rollers are set up (`calib`'s trim,
  `lead_pct`, `pretension_mm`: see "The second roller"). Capture to the camera's memory is set by the camera
  backend itself when it opens (NegPy's guard, kept in `gphoto_backend`).
- `LOAD`: asks for the next strip ("Load the next strip, then click Continue."); the user feeds it in
  leader first. The first move brings frame 1 to the gate: the way from the loading point to the gate
  plus the leader plus half a frame (`strip.load_move_mm`), so every later frame position includes the
  leader. A roll is one long strip or several cut strips of `frames_per_strip` frames each; after the
  last frame of a strip the film is moved out (`strip.eject_move_mm`) and the job comes back here.
- `TEACH`: the first `teach_frames` frames of the roll (3 by default, 2-5, Settings › Frame advance; no
  more than the first strip holds) teach the frame spacing. Each arrives and settles as before (the
  "image did not move" check included), then the job asks "Centre frame 1 on the lines with ← →, then
  press Return." (`PromptKind.TEACH`); the user centres it with Manual mode's jogs and confirms, the job
  reads the device's position (`status`), lets the film settle again and scans the frame as any other,
  so no frame is wasted. The learned spacing is the travel commanded from one centred frame to the
  next, averaged (`frame 1 to frame N ÷ (N − 1)`): the device's own units, so an error in its steps
  per mm cancels out. It is saved as `pitch_override_mm` in `.roll.json` and used for every later move
  ("Frame spacing learned: 77.3 mm."); with `remember_spacing` it is also kept for the camera model and
  format (`strategy.set_taught_pitch_mm`), and the next roll's frame 1 offers it (Continue: use it;
  `teach_again()`: teach anyway). A spacing more than `TEACH_MAX_CHANGE` from the one expected is not
  used. Each frame to teach stops `TEACH_SHORT` of its move short of where it is expected, so the user
  brings it forward onto the lines: a reverse move ends a gear play off (the forward finish takes up
  the play only on the downstream roller), which would put that play into the spacing; forward moves
  land where asked. A frame confirmed without being moved is taken to stand where it was expected (the
  shortfall is added back), so Return pressed at once teaches nothing wrong. A fault loses the position
  the next spacing is measured from; the frame confirmed after it (the position question) starts afresh.
- `RECENTRE`: Re-centre (or C) during a scan asks the user to centre a frame again before it is scanned:
  the next frame to arrive (the one settling, if it has not been scanned yet), which then stops
  `TEACH_SHORT` short like a frame to teach when its move has not started. Return reads the position and
  scans it where the user left it. The correction feeds a running spacing: the travel commanded from the
  last frame centred (taught or re-centred) to this one, per frame, goes into `travels_mm`; the spacing
  moved by is the median of the last `RUNNING_TRAVELS`, leaving out any more than `OUTLIER_MM` from their
  median. A re-centre whose travel is that far off the spacing so far is not used (the frame is still
  scanned where it was centred, and the next re-centre measures from the frame before it).
- The second roller. Frames are spaced in the first roller's mm: the spacing is taught while the first
  roller carries the film. Once a strip's tail has left the first roller (`NIP_SPACING_MM` / 2 behind
  the gate), the second carries it alone, and the job asks it for the film's travel divided by its scale
  (`second_scale`): how far it moves the film per mm asked, over the first. When Set Up Robolobster
  measured the trim (the device's `calib` trim is not 1.0), the device already turns the second roller by
  it, so the scale left is the second roller's lead and its pre-tension at the start of each move
  (`1 + lead_pct / 100 + pretension_mm / spacing`). When the trim was never measured, a roll of cut strips
  asks once ("Centre this frame, then press Return. The film has moved to the second roller."), at the
  first frame the second roller alone has carried `HANDOVER_LEVER_MM` towards, and learns the scale from
  that re-centre: the film it should have carried over the mm asked of it. The roll keeps it in
  `.roll.json` for its later strips. While both rollers hold the film it is taken to follow the first.
- per frame: `SETTLE` (`settle_s`, 0.5-1 s, on the device clock; the exposure is read back; with live
  view on, `FRESH_LIVE_FRAMES` frames taken after the film stopped arrive, and after a move the
  "image did not move" check (`motion_check`) and the strategy look at them) -> `CAPTURE` -> `SAVED`
  (the RAW is on disk: only now can the film move) -> `ADVANCE` (the strategy's distance) -> the next
  `SETTLE`. The device rounds every move to whole steps and says by how much (`moved_mm`); what a
  move fell short by is added to the next one on the strip, so the frames do not drift along a long
  strip.
- `DONE` after the frame count the user set (default 36). There are no film sensors, so the end of the
  film is never found by itself; `STOPPED` after Stop.
- `PAUSE`: Pause waits for the step under way to end. `FAULT`: a lost link, a refused or cut-short move,
  a camera error, a changed exposure, or a strategy verdict ("jam", "no film") pauses the job with a
  message. Resume after a fault (or an app restart) runs `hello` again and asks the user to confirm
  which frame is in the gate before the film moves.

The folder (one roll for DumbConvert's `add_rolls`, frame order = file-name order):

    <Output>/<YYYY-MM-DD>_<RollName>/<RollName>_F01.<raw> ...   the frames, nothing else at the top
                                    superseded/                  retaken frames' earlier takes
                                    liveview/                    the ARM test still
                                    .roll.json                   the job's state (temp file, then rename)

Device calls run on one thread of the job's own, in order; Stop runs at once on a short thread of its
own. Results come back to the GUI thread as a queued signal, tagged with the step they belong to, so a
late answer for a step the job has left is dropped.
"""

from __future__ import annotations

import concurrent.futures
import datetime as dt
import json
import logging
import os
import re
import shutil
import statistics
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import Any

from PySide6.QtCore import QCoreApplication, QObject, QTimer, Signal

from lobster_roll import DEVICE_NAME, prefs
from lobster_roll.advance import motion_check
from lobster_roll.advance import strategy as s
from lobster_roll.advance.strip import (
    NIP_SPACING_MM,
    StripCheck,
    check_strip,
    eject_move_mm,
    leader_needed_mm,
    load_move_mm,
    strip_length_mm,
)
from lobster_roll.calibration.calib_block import CalibBlock, CalibBlockError
from lobster_roll.device import protocol as p
from lobster_roll.device.client import (
    DeviceCommandError,
    DeviceDisconnectedError,
    DeviceError,
    DeviceRebootedError,
    DeviceTimeoutError,
    RobolobsterClient,
)
from lobster_roll.device.clock import Clock, RealClock
from lobster_roll.messages import refusal_text

__all__ = [
    "DEFAULT_FRAMES",
    "DEFAULT_SETTLE_S",
    "FRESH_LIVE_FRAMES",
    "HANDOVER_TEXT",
    "LOCKED_CONTROLS",
    "ROLL_DIR_KEY",
    "ROLL_ACTIVE_KEY",
    "SHORT_STRIP_WARNING",
    "STATE_FILE",
    "SUPERSEDED",
    "LIVEVIEW",
    "Prompt",
    "PromptKind",
    "ResumeOffer",
    "RollJob",
    "RollSpec",
    "State",
    "active_roll",
    "default_roll_dir",
    "frame_stem",
    "is_camera_raw",
    "learned_text",
    "load_state",
    "next_roll_name",
    "recentre_text",
    "resumable_text",
    "roll_dir",
    "roll_folder_name",
    "set_roll_dir",
    "teach_text",
    "too_short_text",
    "write_state",
]

log = logging.getLogger("lobster_roll.capture.roll_job")

ROLL_DIR_KEY = "capture/roll_dir"        # the Output folder rolls are scanned into ("" or unset: the default)
ROLL_ACTIVE_KEY = "capture/roll_active"  # the folder of the roll not finished yet, for Resume Roll at start
STATE_FILE = ".roll.json"
SUPERSEDED = "superseded"
LIVEVIEW = "liveview"
STATE_VERSION = 1

DEFAULT_FRAMES = 36
DEFAULT_SETTLE_S = 0.7                   # vibration dies down; the spec allows 0.5-1 s
# Live frames the job waits for after a move before it compares the picture: up to three can predate the
# stop (one on its way to the GUI, one waiting, one being drawn), so the fourth is surely after it.
FRESH_LIVE_FRAMES = 4
LIVE_WAIT_MS = 2000                      # live view that sends no frames is not waited on longer
CORRECTION_CONFIDENCE = 0.5              # a detector's offset below this confidence is ignored
CORRECTION_MIN_MM = 0.05                 # less than this is not worth a move
FALLBACK_MAX_MOVE_MM = 200.0             # when the device has not said its own limit
LOCKED_CONTROLS = ("shutter", "aperture", "iso")   # white balance only tints live view: not locked
TEACH_MAX_CHANGE = 0.2                   # est.: a learned spacing further than this from the expected is a mistake
# est.: a frame to teach stops this much of its move short, more than the rollers' error (2 %) and a camera's
# spacing (3 %) put it off, so it is always centred coming forward
TEACH_SHORT = 0.05
RUNNING_TRAVELS = 5                      # est.: the running spacing is the median of this many frame-to-frame travels
OUTLIER_MM = 3.0                         # est.: a travel further than this from their median is left out
HANDOVER_LEVER_MM = 30.0                 # est.: film the second roller alone carries before the hand-over question
SECOND_MAX_CHANGE = 0.1                  # est.: a second roller's scale further than this from the expected is a mistake
ROLLER_X = NIP_SPACING_MM / 2            # each roller's distance from the gate centre: 101.5 mm

SHORT_STRIP_WARNING = "Short strip: the hand-over between the rollers has little margin."
TOO_SHORT = "This strip is too short to cross between the rollers."
NOT_READY = f"Connect the {DEVICE_NAME} first."
NO_CAMERA = "Connect a camera first."
UNVERIFIED = (f"This {DEVICE_NAME} has not been set up yet, so it cannot scan a roll. Update its firmware to a "
              "release, then click Reconnect.")
NOT_RAW = ("The camera sent a JPEG or another non-RAW file. Set its image quality to RAW only "
           "(not RAW + JPEG), then try again.")
NO_END_YET = "Without film sensors the end of the film is not found yet, so the scan stops after {n} frames."
HANDOVER_TEXT = "Centre this frame, then press Return. The film has moved to the second roller."


class State(StrEnum):
    IDLE = "IDLE"            # made, not started (or refused to start)
    ARM = "ARM"
    LOAD = "LOAD"
    TEACH = "TEACH"          # a frame waits to be centred, to learn the frame spacing
    RECENTRE = "RECENTRE"    # a frame waits to be centred again (Re-centre, or the hand-over)
    SETTLE = "SETTLE"
    CAPTURE = "CAPTURE"
    SAVED = "SAVED"
    ADVANCE = "ADVANCE"
    DONE = "DONE"
    PAUSE = "PAUSE"
    STOPPED = "STOPPED"
    FAULT = "FAULT"


RUNNING = (State.ARM, State.LOAD, State.TEACH, State.RECENTRE, State.SETTLE, State.CAPTURE, State.SAVED,
           State.ADVANCE)
ENDED = (State.DONE, State.STOPPED)


class PromptKind(StrEnum):
    FILM_PARTS = "film-parts"   # the O-ring, Insert and adapter check, at ARM
    LEADER = "leader"           # how much leader the strips need, and how long the one used is
    LOAD = "load"               # load the next strip
    POSITION = "position"       # after a fault or a restart: is this frame centred in the gate?
    TEACH = "teach"             # centre this frame on the lines: the frame spacing is learned from it
    RECENTRE = "recentre"       # centre this frame again (Re-centre, or once at the hand-over): the spacing follows


@dataclass(frozen=True)
class Prompt:
    """A question the job waits on. The UI shows `text` (and `detail`) with a Continue button that calls
    `job.answer()`; for `LEADER`, `answer(leader_mm)` with the leader used (`leader_mm` is the default).
    A `TEACH` prompt with `saved_pitch_mm` offers that spacing: Continue uses it, `job.teach_again()`
    teaches anyway; `remember` says whether "Remember for this camera and format" can be offered."""

    kind: PromptKind
    text: str
    detail: str = ""
    leader_needed_mm: float = 0.0
    leader_mm: float = 0.0
    frame: int = 0
    saved_pitch_mm: float | None = None
    remember: bool = False


# --- Settings and names ---------------------------------------------------------------------------


def default_roll_dir() -> Path:
    return Path.home() / "Pictures" / "Lobster Roll"


def roll_dir() -> Path:
    """The Output folder Roll scan makes each roll's folder in (default `~/Pictures/Lobster Roll`)."""
    try:
        value = str(prefs.settings().value(ROLL_DIR_KEY, "", type=str) or "")
    except Exception as e:  # noqa: BLE001 — a broken store must not stop a scan
        log.warning("could not read %s: %s", ROLL_DIR_KEY, e)
        value = ""
    return Path(value).expanduser() if value else default_roll_dir()


def set_roll_dir(path: Path | str | None) -> None:
    prefs.settings().setValue(ROLL_DIR_KEY, "" if path is None else str(path))


def active_roll() -> Path | None:
    """The folder of the roll that was being scanned and has not ended, if any."""
    try:
        value = str(prefs.settings().value(ROLL_ACTIVE_KEY, "", type=str) or "")
    except Exception as e:  # noqa: BLE001
        log.warning("could not read %s: %s", ROLL_ACTIVE_KEY, e)
        return None
    return Path(value) if value else None


def _set_active_roll(folder: Path | None) -> None:
    try:
        prefs.settings().setValue(ROLL_ACTIVE_KEY, "" if folder is None else str(folder))
    except Exception as e:  # noqa: BLE001 — the scan goes on without the resume offer
        log.warning("could not write %s: %s", ROLL_ACTIVE_KEY, e)


_ROLL_NAME = re.compile(r"^\d{4}-\d{2}-\d{2}_Roll_(\d+)")


def next_roll_name(output: Path | None = None) -> str:
    """"Roll_001", or one more than the highest Roll_NNN already in the Output folder."""
    folder = output or roll_dir()
    taken = [int(m.group(1)) for f in (folder.iterdir() if folder.is_dir() else ()) if (m := _ROLL_NAME.match(f.name))]
    return f"Roll_{max(taken, default=0) + 1:03d}"


def roll_folder_name(name: str, day: dt.date | None = None) -> str:
    """`2026-12-17_Roll_012`: the date first, so the Output folder lists rolls in scanning order."""
    return f"{(day or dt.date.today()).isoformat()}_{name}"


def frame_stem(name: str, frame: int, total: int) -> str:
    """`Roll_012_F07`: zero-padded to at least two digits (three for a roll of 100 or more)."""
    return f"{name}_F{frame:0{max(2, len(str(total)))}d}"


def is_camera_raw(path: Path) -> bool:
    """Whether `path` is a camera RAW DumbConvert opens (not a JPEG or a TIFF)."""
    from dumbconvert.engine import CAMERA_RAW_EXTENSIONS  # NegPy's list; heavy, so only when needed

    return path.suffix.lower() in CAMERA_RAW_EXTENSIONS


def too_short_text(strip_mm: float) -> str:
    return f"{TOO_SHORT} Add a leader of at least {leader_needed_mm(strip_mm):g} mm."


def resumable_text(name: str, frame: int) -> str:
    return f"{name} can be resumed at frame {frame}."


def learned_text(pitch_mm: float) -> str:
    return f"Frame spacing learned: {pitch_mm:.1f} mm."


def recentre_text(frame: int) -> str:
    return f"Centre frame {frame}, then press Return."


def teach_text(frame: int) -> str:
    """What a TEACH prompt asks: the keys are named for the first frame only."""
    if frame == 1:
        return "Centre frame 1 on the lines with ← →, then press Return."
    return f"Centre frame {frame}, then press Return."


# --- The roll and its saved state -----------------------------------------------------------------


@dataclass
class RollSpec:
    """What to scan: the roll's name, how many frames, the strips, and how the film moves."""

    name: str
    frames: int = DEFAULT_FRAMES
    frames_per_strip: int = 6
    pitch_mm: float = 38.0
    preset: str = s.DEFAULT_PRESET
    strategy: str = s.FIXED
    leader_mm: float = s.DEFAULT_LEADER_MM
    output: str = ""                     # the Output folder ("" : `roll_dir()`)
    teach_frames: int = s.DEFAULT_TEACH_FRAMES   # frames centred to learn the spacing (fewer on a short first strip)
    camera: str = ""                     # the camera model, which a remembered spacing belongs to

    @classmethod
    def from_settings(cls, name: str, frames: int = DEFAULT_FRAMES, output: Path | None = None,
                      camera: str = "") -> RollSpec:
        """The roll as Settings › Frame advance has it now: format, distance, frames per strip, leader,
        frames to teach; `camera` is the camera model."""
        preset = s.selected_preset()
        return cls(name=name, frames=frames, frames_per_strip=s.preset_frames_per_strip(preset),
                   pitch_mm=s.preset_pitch_mm(preset), preset=preset, strategy=s.selected_strategy(),
                   leader_mm=s.leader_mm(), output=str(output or roll_dir()), teach_frames=s.teach_frames(),
                   camera=camera)

    def strips(self) -> list[int]:
        """Frames on each strip, in order: full strips, then what is left over."""
        if self.frames < 1 or self.frames_per_strip < 1:
            raise ValueError(f"a roll needs frames: {self.frames} on strips of {self.frames_per_strip}")
        full, rest = divmod(self.frames, self.frames_per_strip)
        return [self.frames_per_strip] * full + ([rest] if rest else [])

    def strip_of(self, frame: int) -> tuple[int, int, int]:
        """(strip index from 0, frame on that strip from 1, frames on that strip) for roll frame `frame`."""
        index, in_strip = divmod(frame - 1, self.frames_per_strip)
        return index, in_strip + 1, self.strips()[index]

    def leader_for(self, frames_on_strip: int, leader_mm: float | None = None) -> float:
        """The leader in front of a strip: none when the strip is long enough without one."""
        if leader_needed_mm(strip_length_mm(frames_on_strip, self.pitch_mm)) == 0:
            return 0.0
        return self.leader_mm if leader_mm is None else leader_mm

    def make_strategy(self) -> s.AdvanceStrategy:
        return s.FrameDetection(self.pitch_mm) if self.strategy == s.DETECT else s.FixedIncrement(self.pitch_mm)

    def frames_to_teach(self) -> int:
        """How many frames teach the spacing: `teach_frames`, no more than the first strip holds; 0 when
        fewer than two are left (one frame has no spacing)."""
        n = min(self.teach_frames, self.strips()[0])
        return n if n >= s.TEACH_FRAMES_MIN else 0


@dataclass
class RollState:
    """`.roll.json`: the spec and how far the scan got."""

    spec: RollSpec
    folder: str
    state: str = State.IDLE
    saved: list[str] = field(default_factory=list)       # frame files, in frame order
    superseded: list[str] = field(default_factory=list)  # relative to the folder
    gate_frame: int = 0                                  # the frame in the gate (0: none, or unknown)
    exposure: dict[str, str] = field(default_factory=dict)
    raw_suffix: str = ""
    message: str = ""
    # The frame spacing learned (or the remembered one used), in the device's mm; None: the spec's pitch.
    pitch_override_mm: float | None = None
    teach_frames: int = 0                                # frames still teaching up to this one (0: done)
    taught_mm: list[float] = field(default_factory=list)  # the travel between consecutive centred frames
    teach_frame: int = 0                                 # the last frame centred while teaching
    teach_pos_mm: float | None = None                    # the device's position there (None: not known)
    travels_mm: list[float] = field(default_factory=list)  # per frame, between frames centred: the running spacing
    trim_measured: bool = False                          # the device's calib holds a measured trim
    lead_pct: float = 0.0                                # the device's lead_pct and pretension_mm (SPEC §8)
    pretension_mm: float = 0.0
    second_scale: float | None = None                    # learned at the hand-over (None: not learned)
    handover_asked: bool = False                         # the hand-over question was asked on this roll
    version: int = STATE_VERSION
    updated: str = ""

    @property
    def next_frame(self) -> int:
        return len(self.saved) + 1

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2, ensure_ascii=False)

    @classmethod
    def from_json(cls, text: str) -> RollState:
        data = json.loads(text)
        spec = RollSpec(**data.pop("spec"))
        known = {f for f in cls.__dataclass_fields__ if f != "spec"}
        return cls(spec=spec, **{k: v for k, v in data.items() if k in known})


def write_state(folder: Path, state: RollState) -> None:
    """Write `.roll.json` atomically: a temp file in the same folder, then a rename over the old one."""
    state.updated = dt.datetime.now().isoformat(timespec="seconds")
    path = folder / STATE_FILE
    tmp = folder / f"{STATE_FILE}.tmp"
    tmp.write_text(state.to_json(), encoding="utf-8")
    os.replace(tmp, path)


def load_state(folder: Path) -> RollState | None:
    try:
        return RollState.from_json((folder / STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError, KeyError) as e:
        log.info("no roll state in %s: %s", folder, e)
        return None


def _resumable(state: RollState | None) -> bool:
    return state is not None and state.state not in (State.IDLE, State.ARM, *ENDED)


def _camera_open(camera: Any) -> bool:
    """A camera worker with its thread running and a body open."""
    return (camera is not None and getattr(camera, "thread_running", True)
            and getattr(camera, "camera", True) is not None)


def _unique_folder(output: Path, name: str) -> Path:
    base = output / roll_folder_name(name)
    folder, n = base, 1
    while folder.exists():
        n += 1
        folder = base.with_name(f"{base.name}-{n}")
    return folder


# --- The job --------------------------------------------------------------------------------------


DeviceSource = Callable[[], RobolobsterClient | None]
CameraSource = Callable[[], Any]        # a CameraWorker (captured, error, controls_changed, live_frame)
FrameCheck = Callable[[Any, Any], "s.Correction | None"]


class RollJob(QObject):
    """Scans one roll; see the module doc. Lives in the GUI thread.

    `device` and `camera` give the Robolobster client and the `CameraWorker` when asked (Manual mode
    owns both). `strategy` defaults to the spec's; `frame_check(before, after)` compares the live view
    before and after each move and returns a `Correction` whose verdict pauses the job; it defaults to
    `motion_check.check` (the "image did not move" check). `clock` is the device's unless given;
    `settle_s` is how long the film rests.
    """

    state_changed = Signal(str)
    message = Signal(str)                 # a status-bar sentence: "Scanning frame 12 of 36…"
    warning = Signal(str)                 # the short-strip warning
    prompt = Signal(object)               # a Prompt; the job waits for answer()
    progress = Signal(int, int)           # frames saved, frames in the roll
    frame_saved = Signal(int, Path)
    refused = Signal(str)                 # did not start, or aborted at ARM before the film moved
    faulted = Signal(str)
    spacing_set = Signal(float)           # the spacing moved by from now on (learned or remembered), device mm
    finished = Signal(Path, str)          # DONE: the folder and the roll's name
    stopped = Signal(Path, int)           # STOPPED: the folder and how many frames it holds

    _device_result = Signal(int, str, object)   # (step, what, result or DeviceError), from the device thread

    def __init__(
        self,
        spec: RollSpec,
        *,
        device: DeviceSource,
        camera: CameraSource,
        strategy: s.AdvanceStrategy | None = None,
        frame_check: FrameCheck | None = None,
        clock: Clock | None = None,
        settle_s: float | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.spec = spec
        self._device = device
        self._camera_source = camera
        self.strategy = strategy or spec.make_strategy()
        self.frame_check = motion_check.check if frame_check is None else frame_check
        self._clock = clock
        self.settle_s = DEFAULT_SETTLE_S if settle_s is None else settle_s
        self.state = State.IDLE
        self.folder: Path | None = None
        self.roll = RollState(spec, "")
        self.pending_prompt: Prompt | None = None
        self.last_message = ""
        self.remember_spacing = False     # keep the spacing learned for this camera and format

        self._step = 0                    # bumped on every state change: results of older steps are dropped
        self._camera: Any = None
        self._executor: concurrent.futures.ThreadPoolExecutor | None = None
        self._created_folder = False
        self._strip_leader = 0.0          # the leader in front of the strip in the gate
        self._resume_to: Callable[[], None] | None = None   # where a plain Pause carries on
        self._needs_position = False      # after a fault or a restart: hello, then confirm the frame
        self._pause_requested = False
        self._stop_requested = False
        self._retake_requested = False
        self._moving = False
        self._target = 0                  # the frame a move under way brings to the gate (0: none)
        self._requested_mm = 0.0          # how far that move was asked to go
        self._carry_mm = 0.0              # what the last move fell short by (step rounding): added to the next
        self._capturing: Path | None = None   # the stem awaited from the camera
        self._capture_test = False
        self._readback: dict[str, str] | None = None
        self._settled = False
        self._awaiting_controls = False
        self._locking = False
        self._after_move = False          # the coming SETTLE follows an ADVANCE: let the strategy look
        self._corrected = False
        self._said_detection = False
        self._live_before: Any = None
        self._live: Any = None
        self._live_fresh = 0              # live frames received since the film last stopped
        self._live_gave_up = False        # live view sent nothing for LIVE_WAIT_MS this SETTLE
        self._live_timer = False          # that wait is armed
        self._mark_then: Callable[[float | None], None] | None = None   # what reads the position asked for
        self._short_mm = 0.0              # how far short of the expected frame the last move stopped on purpose
        self._landed_pos: float | None = None   # the device's position where that move ended
        self._recentre_requested = False  # Re-centre (C): centre the next frame to arrive
        self._recentre_at = 0             # the frame to be centred again when it has settled (0: none)
        self._handover_at = 0             # ... and the hand-over question asked there
        self._anchor: int | None = None   # the last frame the user centred on this strip (None: none since load)
        self._since = [0.0, 0.0]          # mm asked since then: while the first roller carried the film, the second
        self._plan = (0.0, 0.0)           # the move under way, split the same way

        self._device_result.connect(self._on_device_result)

    # --- What the UI calls ------------------------------------------------------------------------

    @property
    def frames_saved(self) -> int:
        return len(self.roll.saved)

    @property
    def running(self) -> bool:
        return self.state in RUNNING

    @property
    def pitch_mm(self) -> float:
        """The frame spacing the job moves by: the learned (or remembered) one, else the spec's."""
        override = self.roll.pitch_override_mm
        return self.spec.pitch_mm if override is None else override

    @property
    def second_scale(self) -> float:
        """How far the second roller alone moves the film per mm asked, over how far the first does: the
        one learned at the hand-over, else the lead and pre-tension the device gives it (see the module doc)."""
        if self.roll.second_scale is not None:
            return self.roll.second_scale
        return 1.0 + self.roll.lead_pct / 100.0 + self.roll.pretension_mm / self.pitch_mm

    @classmethod
    def restore(cls, folder: Path, **kwargs) -> RollJob:
        """The job saved in `folder/.roll.json` (after an app restart), paused: `resume()` carries on."""
        state = load_state(folder)
        if state is None:
            raise FileNotFoundError(f"no roll state in {folder}")
        job = cls(state.spec, **kwargs)
        job.folder = Path(folder)
        job.roll = state
        job.roll.folder = str(folder)
        if state.pitch_override_mm is not None:
            job._use_pitch(state.pitch_override_mm)
        job._needs_position = True
        job.state = State.PAUSE
        return job

    def start(self) -> None:
        """ARM: check everything, ask, test, lock and zero; then LOAD the first strip."""
        if self.state != State.IDLE:
            return
        self._enter(State.ARM)
        client = self._client()
        camera = self._camera_source()
        problem = (NOT_READY if client is None or not client.ready
                   else UNVERIFIED if client.unverified
                   else NO_CAMERA if not _camera_open(camera)
                   else self._strip_problem(self.spec.leader_mm))
        if problem:
            self._refuse(problem)
            return
        self._attach_camera(camera)
        output = Path(self.spec.output) if self.spec.output else roll_dir()
        folder = _unique_folder(output, self.spec.name)
        try:
            folder.mkdir(parents=True)
            (folder / SUPERSEDED).mkdir()
            (folder / LIVEVIEW).mkdir()
        except OSError as e:
            self._refuse(f"Could not make the roll's folder {folder}: {e.strerror or e}. Check that the folder "
                         "can be written to, then click Start Roll Scan again.")
            return
        self.folder, self._created_folder = folder, True
        self.roll = RollState(self.spec, str(folder), state=State.ARM, teach_frames=self.spec.frames_to_teach())
        self._save()
        if self.spec.strategy == s.DETECT or isinstance(self.strategy, s.FrameDetection):
            self._say(f"{s.DETECTION_PENDING} {NO_END_YET.format(n=self.spec.frames)}")
            self._said_detection = True
        self._ask(Prompt(PromptKind.FILM_PARTS, s.FILM_PARTS_CHECK))

    def answer(self, leader_mm: float | None = None) -> None:
        """Continue: the user answered the prompt shown (with the leader used, for a leader prompt)."""
        prompt, self.pending_prompt = self.pending_prompt, None
        if prompt is None:
            return
        if prompt.kind == PromptKind.FILM_PARTS:
            self._after_film_parts()
        elif prompt.kind == PromptKind.LEADER:
            self._after_leader(prompt.leader_mm if leader_mm is None else leader_mm)
        elif prompt.kind == PromptKind.LOAD:
            self._after_load(leader_mm)
        elif prompt.kind == PromptKind.POSITION:
            self._after_position()
        elif prompt.kind == PromptKind.TEACH:
            if prompt.saved_pitch_mm is not None:
                saved = prompt.saved_pitch_mm
                self._mark(lambda pos: self._use_saved(saved, pos))
            else:
                self._mark(self._after_teach)
        elif prompt.kind == PromptKind.RECENTRE:
            self._mark(self._after_recentre, State.RECENTRE)

    def teach_again(self) -> None:
        """Teach Again, on frame 1's offer of a remembered spacing: centred, and taught like the others."""
        prompt = self.pending_prompt
        if prompt is None or prompt.kind != PromptKind.TEACH or prompt.saved_pitch_mm is None:
            return
        self.pending_prompt = None
        self._mark(self._after_teach)

    def recentre(self) -> bool:
        """Re-centre (C): the next frame to arrive waits to be centred before it is scanned (the frame in
        the gate, if it has not been scanned yet). False when no scan is running or a question is open."""
        if self.state not in RUNNING or self.state == State.ARM or self.pending_prompt is not None:
            return False
        k = self.roll.gate_frame
        if self.state == State.SETTLE and k > self.frames_saved:
            self._say(f"Frame {k} will wait to be centred.")
        else:
            self._say("The next frame will wait to be centred.")
        self._recentre_requested = True
        return True

    def cancel(self) -> None:
        """The prompt was dismissed: at ARM nothing has moved, so the job ends there; later it stops."""
        if self.state == State.ARM:
            self.pending_prompt = None
            self._refuse("Roll scan cancelled.")
        else:
            self.stop()

    def pause(self) -> None:
        """Pause once the step under way ends (a move or a capture is never cut short). A prompt
        already waits for the user, so there is nothing to pause then."""
        if self.state not in RUNNING or self.state == State.ARM or self.pending_prompt is not None:
            return
        if self.state == State.SETTLE:
            self._pause(self._continue_at_settle)
        else:
            self._pause_requested = True

    def resume(self) -> None:
        """Carry on after Pause; after a fault or a restart run hello again and confirm the frame first."""
        if self.state not in (State.PAUSE, State.FAULT):
            return
        self._pause_requested = False
        if self.state == State.FAULT or self._needs_position:
            self._needs_position = True
            camera = self._camera_source()
            if not _camera_open(camera):
                self._fault(NO_CAMERA)
                return
            self._attach_camera(camera)
            self._step += 1                 # whatever was under way when it stopped is void
            self._say(f"Connecting to the {DEVICE_NAME}…")
            self._run("hello", lambda c: c.connect())
            return
        go, self._resume_to = self._resume_to, None
        if go is None:
            go = self._continue_at_settle
        go()

    def stop(self) -> None:
        """Stop the scan. A move is stopped at once; a capture under way is waited for (it is a frame)."""
        if self.state in (*ENDED, State.IDLE):
            return
        if self.state == State.ARM:
            self._refuse("Roll scan cancelled.")
            return
        self._stop_requested = True
        self.pending_prompt = None
        if self._moving:
            client = self._client()
            if client is not None:
                def job():
                    try:
                        client.stop()
                    except DeviceError as e:
                        log.info("stop: %s", e)
                threading.Thread(target=job, name="roll-stop", daemon=True).start()
            return
        if self._capturing is not None:
            return
        self._finish_stopped()

    def retake(self) -> bool:
        """Take the frame in the gate again, before the film moves on. False when the film has moved."""
        k = self.frames_saved
        in_gate = k >= 1 and self.roll.gate_frame == k
        if self.state == State.PAUSE and in_gate and not self._needs_position:
            self._supersede(k)
            self._capture(k, then_pause=True)
            return True
        if self.state in (State.CAPTURE, State.SAVED) or (self.state == State.SETTLE and in_gate):
            self._retake_requested = True
            return True
        self._say("Retake works on the frame in the gate, before the film moves on. "
                  "For an earlier frame, move the film back and use Capture Frame.")
        return False

    def shutdown(self) -> None:
        """End the device thread (the app is closing); the saved state stays for Resume Roll."""
        self._step += 1
        self._detach_camera()
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor = None

    # --- ARM --------------------------------------------------------------------------------------

    def _strip_problem(self, leader_mm: float) -> str:
        for frames in sorted(set(self.spec.strips())):
            strip = strip_length_mm(frames, self.spec.pitch_mm)
            if check_strip(strip, self.spec.leader_for(frames, leader_mm)) == StripCheck.REFUSED:
                return too_short_text(strip)
        return ""

    def _strip_short(self, leader_mm: float) -> bool:
        return any(check_strip(strip_length_mm(f, self.spec.pitch_mm), self.spec.leader_for(f, leader_mm))
                   == StripCheck.SHORT for f in set(self.spec.strips()))

    def _leader_needed(self) -> float:
        return max(leader_needed_mm(strip_length_mm(f, self.spec.pitch_mm)) for f in self.spec.strips())

    def _after_film_parts(self) -> None:
        needed = self._leader_needed()
        if needed > 0:
            detail = SHORT_STRIP_WARNING if self._strip_short(self.spec.leader_mm) else ""
            self._ask(Prompt(PromptKind.LEADER, f"Add a leader of at least {needed:g} mm.",
                             "How long is the leader you spliced on?" + (f" {detail}" if detail else ""),
                             leader_needed_mm=needed, leader_mm=self.spec.leader_mm))
        else:
            self._test_still()

    def _after_leader(self, leader_mm: float) -> None:
        leader_mm = max(s.LEADER_MIN_MM, min(s.LEADER_MAX_MM, float(leader_mm)))
        problem = self._strip_problem(leader_mm)
        if problem:
            self._refuse(problem)
            return
        self.spec.leader_mm = leader_mm
        if self._strip_short(leader_mm):
            self.warning.emit(SHORT_STRIP_WARNING)
            self._say(SHORT_STRIP_WARNING)
        self._save()
        self._test_still()

    def _test_still(self) -> None:
        assert self.folder is not None
        self._say("Taking a test picture…")
        self._capture_test = True
        self._capturing = self.folder / LIVEVIEW / "test"
        self._camera.capture(self.folder / LIVEVIEW, "test")

    def _after_test_still(self, path: Path) -> None:
        if not is_camera_raw(path):
            self._refuse(f"{NOT_RAW} ({path.suffix.lstrip('.').upper() or 'no suffix'})")
            return
        self.roll.raw_suffix = path.suffix
        self._locking = True
        self._awaiting_controls = True
        self._camera.refresh_controls()

    def _lock_exposure(self, controls: dict) -> None:
        """Set the exposure once, as it is now; it is read back before every shot."""
        self._locking = False
        locked: dict[str, str] = {}
        for name in LOCKED_CONTROLS:
            c = controls.get(name)
            if c is not None and c.available and c.value:
                locked[name] = c.value
                if c.writable:
                    self._camera.set_control(name, c.value)
        self.roll.exposure = locked
        self._save()
        self._run("zero", lambda c: (c.zero(), self._rollers(c))[1])

    @staticmethod
    def _rollers(client: RobolobsterClient) -> tuple[bool, float, float]:
        """On the device thread: whether its calib holds a measured trim, its lead_pct and pretension_mm.
        A device that does not say is taken as never set up, with no lead."""
        try:
            calib = str(client.get_config("calib"))
            lead = float(str(client.get_config("lead_pct")))
            pretension = float(str(client.get_config("pretension_mm")))
        except (DeviceCommandError, TypeError, ValueError) as e:
            log.info("could not read how the rollers are set up: %s", e)
            return False, 0.0, 0.0
        try:
            trim = CalibBlock.decode(calib).trim
        except CalibBlockError:
            trim = 1.0
        return abs(trim - 1.0) > 1e-9, lead, pretension

    # --- LOAD and the frames ----------------------------------------------------------------------

    def _at_strip_start(self) -> bool:
        k = self.roll.next_frame
        return k <= self.spec.frames and self.spec.strip_of(k)[1] == 1 and self.roll.gate_frame != k

    def _load(self) -> None:
        self._enter(State.LOAD)
        index, _, frames = self.spec.strip_of(self.roll.next_frame)
        first = index == 0 and not self.roll.saved
        text = ("Load the first strip, leader first, then click Continue." if first
                else "Load the next strip, then click Continue.")
        leader = self.spec.leader_for(frames)
        detail = f"Strip {index + 1} of {len(self.spec.strips())}: {frames} frame{'s' if frames != 1 else ''}"
        detail += f", with {leader:g} mm of leader in front." if leader else "."
        self._save()
        self._ask(Prompt(PromptKind.LOAD, text, detail, leader_mm=leader, frame=self.roll.next_frame))

    def _after_load(self, leader_mm: float | None) -> None:
        _, _, frames = self.spec.strip_of(self.roll.next_frame)
        leader = self.spec.leader_for(frames, leader_mm)
        strip = strip_length_mm(frames, self.spec.pitch_mm)
        if check_strip(strip, leader) == StripCheck.REFUSED:
            self._say(too_short_text(strip))
            self._load()
            return
        self._strip_leader = leader
        self.roll.teach_pos_mm = None         # the strip is zeroed again: positions before mean nothing
        self._say("Bringing the first frame to the gate…")
        self._centre_next(self.roll.next_frame)
        move = self._short(self.roll.next_frame, load_move_mm(leader, self.pitch_mm))
        self._moving_to(self.roll.next_frame, move)
        self._run("load", lambda c: (c.zero(), self._move(c, move))[1], moving=True)

    def _continue_at_settle(self) -> None:
        self._settle()

    def _settle(self) -> None:
        if self._interrupted(self._continue_at_settle):
            return
        self._enter(State.SETTLE)
        k = self.roll.gate_frame
        self._say(f"Scanning frame {k} of {self.spec.frames}…")
        self._settled = False
        self._readback = None
        self._live_gave_up = self._live_timer = False
        self._awaiting_controls = True
        self._camera.refresh_controls()
        clock = self._clock_now()
        settle = self.settle_s
        self._run("settle", lambda c: clock.sleep(settle), needs_device=False)

    def _settle_part_done(self) -> None:
        if self.state != State.SETTLE or not self._settled or self._readback is None or self._live_wanted():
            return
        changed = {n: (self._readback.get(n), v) for n, v in self.roll.exposure.items() if self._readback.get(n) != v}
        if changed:
            what = ", ".join(f"{n} {now or 'unknown'} (was {was})" for n, (now, was) in changed.items())
            self._fault(f"The camera's exposure changed: {what}. Set it back, then click Resume.")
            return
        if self._after_move and not self._check_move():
            return
        self._after_move = False
        k = self.roll.gate_frame
        if self._to_teach(k):
            self._recentre_requested, self._recentre_at, self._handover_at = False, 0, 0   # it is centred anyway
            self._ask_teach()
            return
        if self._recentre_requested and k > self.frames_saved:
            self._recentre_requested, self._recentre_at = False, k
        if k in (self._recentre_at, self._handover_at):
            self._ask_recentre()
            return
        self._capture(k)

    def _live_wanted(self) -> bool:
        """Live view is on and has not sent `FRESH_LIVE_FRAMES` frames since the film stopped: wait for
        them (`_on_live_frame` carries on), but no longer than `LIVE_WAIT_MS`."""
        if (self._live_fresh >= FRESH_LIVE_FRAMES or self._live_gave_up
                or not getattr(self._camera, "live_view_running", False)):
            return False
        if not self._live_timer:
            self._live_timer = True
            step = self._step
            QTimer.singleShot(LIVE_WAIT_MS, self, lambda: self._live_timeout(step))
        return True

    def _live_timeout(self, step: int) -> None:
        if step != self._step or self.state != State.SETTLE or self._live_fresh >= FRESH_LIVE_FRAMES:
            return
        log.warning("live view sent %d frames in %d ms; the frame is taken without looking",
                    self._live_fresh, LIVE_WAIT_MS)
        self._live_gave_up = True
        self._settle_part_done()

    def _fresh_live(self) -> Any:
        """The newest live frame if it was taken after the film stopped, else None."""
        return self._live if self._live_fresh >= FRESH_LIVE_FRAMES else None

    def _check_move(self) -> bool:
        """What the live view says after a move: a jam or no film pauses; an offset is corrected once."""
        after = self._fresh_live()
        corrections = []
        if self.frame_check is not None:
            corrections.append(self.frame_check(self._live_before, after))
        corrections.append(self.strategy.after_move(after))
        for c in corrections:
            if c is None:
                continue
            if c.verdict in (s.Verdict.JAM, s.Verdict.NO_FILM):
                default = ("The image did not move: the film may be jammed or slipping." if c.verdict == s.Verdict.JAM
                           else "The gate is empty: the film has run out or was not loaded.")
                self._fault(f"{c.reason or default} Check the film, then click Resume.")
                return False
            if (c.offset_mm is not None and not self._corrected and c.confidence >= CORRECTION_CONFIDENCE
                    and abs(c.offset_mm) >= CORRECTION_MIN_MM):
                self._corrected = True
                self._short_mm = 0.0      # the detector centres the frame: it no longer stands short
                mm = c.offset_mm
                self._enter(State.ADVANCE)
                self._moving_to(self.roll.gate_frame, mm)
                self._plan = (0.0, mm) if self._on_second(self.roll.gate_frame) else (mm, 0.0)
                self._run("advance", lambda cl, mm=mm: self._move(cl, mm), moving=True)
                return False
            if c.reason and not self._said_detection:
                self._said_detection = True
                self._say(f"{c.reason} {NO_END_YET.format(n=self.spec.frames)}")
        return True

    def _capture(self, k: int, then_pause: bool = False) -> None:
        assert self.folder is not None
        self._enter(State.CAPTURE)
        if then_pause:
            self._pause_requested = True
        stem = frame_stem(self.spec.name, k, self.spec.frames)
        self._capturing = self.folder / stem
        self._camera.capture(self.folder, stem)

    def _saved(self, path: Path) -> None:
        k = self.roll.gate_frame
        self._enter(State.SAVED)
        if not path.is_file():
            self._fault(f"{path.name} is not on disk. Check the Output folder, then click Resume.")
            return
        name = path.name
        if k <= self.frames_saved:            # a retake: same frame, same name
            self.roll.saved[k - 1] = name
        else:
            self.roll.saved.append(name)
        self._save()
        self.frame_saved.emit(k, path)
        self.progress.emit(self.frames_saved, self.spec.frames)
        if self.state != State.SAVED:          # a slot of those signals stopped the job already
            return
        if self._stop_requested:
            self._finish_stopped()
            return
        if self._retake_requested:
            self._retake_requested = False
            self._supersede(k)
            self._capture(k)
            return
        if self._interrupted(self._advance):
            return
        self._advance()

    def _advance(self) -> None:
        k = self.roll.gate_frame
        _, in_strip, frames = self.spec.strip_of(k)
        if k >= self.spec.frames or in_strip >= frames:
            self._enter(State.ADVANCE)
            last = k >= self.spec.frames
            self._say("Moving the strip out…")
            move = eject_move_mm(in_strip, frames, self.pitch_mm)
            self._moving_to(0, move)
            self._run("done" if last else "eject", lambda c: self._move(c, move), moving=True)
            return
        self._enter(State.ADVANCE)
        context = s.AdvanceContext(frame=k + 1, frame_in_strip=in_strip + 1, frames_per_strip=frames,
                                   leader_mm=self._strip_leader)
        first, second = self._split(k + 1, self.strategy.next_move_mm(context))
        self._centre_next(k + 1, second)
        mm = self._short(k + 1, first + second) + self._carry_mm
        parts = [first, second]
        parts[1 if second > 0 else 0] += mm - first - second    # stopped short, and the last move's rounding
        if parts[1] < 0:
            parts = [parts[0] + parts[1], 0.0]
        self._live_before = self._fresh_live()
        self._corrected = False
        self._moving_to(k + 1, mm)
        self._plan = (parts[0], parts[1])
        self._run("advance", lambda c: self._move(c, mm), moving=True)

    # --- Results from the device thread -----------------------------------------------------------

    def _on_device_result(self, step: int, what: str, result: object) -> None:
        if step != self._step:
            log.debug("dropped a late %s result: %r", what, result)
            return
        self._moving = False
        if isinstance(result, BaseException):
            if self._stop_requested:
                self._finish_stopped()
            elif self.state == State.ARM:
                self._refuse(self._device_text(result))
            else:
                self._fault(self._device_text(result))
            return
        if isinstance(result, p.StoppedEvent):
            if self._stop_requested:
                self._finish_stopped()
            else:
                why = result.reason.replace("_", " ")
                self._fault(f"The film stopped before the end of the move ({why}). Check the film, then click Resume.")
            return
        if what in ("load", "advance", "eject", "done"):
            self.roll.gate_frame = self._target    # the move ended where it was meant to: that frame is in the gate
            self._live_fresh = 0                   # live frames from here on show where it stopped
            if isinstance(result, p.DoneEvent):
                self._carry_mm = self._requested_mm - result.moved_mm
                self._landed_pos = result.pos_mm
                if what == "advance":
                    self._count(result.moved_mm)
            if what == "load":                     # the strip is zeroed again: nothing centred on it yet
                self._anchor, self._since = None, [0.0, 0.0]
        if self._stop_requested:
            self._finish_stopped()
            return
        if what == "zero":                      # ARM's last step
            if isinstance(result, tuple):
                self.roll.trim_measured, self.roll.lead_pct, self.roll.pretension_mm = result
            _set_active_roll(self.folder)
            self._load()
        elif what == "load":
            self._after_move = False
            self._save()
            self._settle()
        elif what == "advance":
            self._after_move = not self._corrected   # a correction is looked at once, not again
            self._save()
            self._settle()
        elif what == "eject":
            self._save()
            if self._interrupted(self._load):
                return
            self._load()
        elif what == "done":
            self._finish_done()
        elif what == "settle":
            self._settled = True
            self._settle_part_done()
        elif what == "hello":
            self._after_hello(result)
        elif what == "mark":
            then, self._mark_then = self._mark_then, None
            if then is not None:
                then(result if isinstance(result, float) else None)

    def _after_hello(self, hello: object) -> None:
        client = self._client()
        if client is not None and client.unverified:
            self._fault(UNVERIFIED)
            return
        if self._at_strip_start():
            self._needs_position = False
            self._load()
            return
        # The frame the film stood at, or (lost mid-move) the next one to scan.
        k = self.roll.gate_frame if self.roll.gate_frame else self.roll.next_frame
        k = max(1, min(k, self.spec.frames))
        self.roll.gate_frame = k
        self._ask(Prompt(PromptKind.POSITION, f"Check that frame {k} is centred in the gate, then click Continue.",
                         "Move the film with the arrows on the Manual panel if it is not.", frame=k))

    def _after_position(self) -> None:
        self._needs_position = False
        self._after_move = False          # the user has centred the frame: nothing to check against
        self._carry_mm = 0.0              # and the film stands where it should
        self._short_mm = 0.0
        if self._teaching(self.roll.gate_frame):     # a centred frame: the next spacing is measured from it
            self._mark(lambda pos: self._after_position_mark(pos))
            return
        self._carry_on_from_position()

    def _after_position_mark(self, pos: float | None) -> None:
        self._taught(self.roll.gate_frame, pos, measure=False)
        self._set_anchor(pos)
        self._carry_on_from_position()

    def _carry_on_from_position(self) -> None:
        k = self.roll.gate_frame
        if k <= self.frames_saved:        # that frame is already on disk: the film moves on from it
            self._save()
            self._advance()
        else:
            self._settle()

    # --- TEACH ------------------------------------------------------------------------------------

    def _teaching(self, k: int) -> bool:
        """Frame k is one of those still teaching the spacing."""
        return 1 <= k <= self.roll.teach_frames

    def _short(self, k: int, mm: float) -> float:
        """The move `mm` that brings frame k to the gate, stopped `TEACH_SHORT` short when k is to be
        centred (taught, re-centred or at the hand-over), so the user brings it forward."""
        centre = (self._teaching(k) and self.roll.teach_frame < k) or k in (self._recentre_at, self._handover_at)
        self._short_mm = TEACH_SHORT * mm if centre and mm > 0 else 0.0
        return mm - self._short_mm

    def _to_teach(self, k: int) -> bool:
        """Frame k, settled in the gate, still has to be centred to teach the spacing."""
        return self._teaching(k) and self.roll.teach_frame < k

    def _ask_teach(self) -> None:
        """The frame in the gate has settled and the picture moved: ask for it to be centred."""
        k = self.roll.gate_frame
        if self._interrupted(self._settle):
            return
        self._enter(State.TEACH)
        self._save()
        saved = None
        if k == 1:
            saved = s.taught_pitch_mm(self.spec.camera, self.spec.preset)
        n = self.roll.teach_frames
        if saved is not None:
            detail = (f"Saved spacing for this camera and format: {saved:.1f} mm. Teach Again centres the first "
                      f"{n} frames to learn it anew.")
        elif k == 1:
            detail = (f"The frame spacing is learned from the first {n} frames, each scanned as usual. Each "
                      "stops a little short: bring it forward onto the lines.")
        else:
            detail = f"Teaching the frame spacing: frame {k} of {n}. Bring it forward onto the lines."
        self._ask(Prompt(PromptKind.TEACH, teach_text(k), detail, frame=k, saved_pitch_mm=saved,
                         remember=bool(self.spec.camera)))

    def _mark(self, then: Callable[[float | None], None], state: State = State.TEACH) -> None:
        """Read the device's position (the frame in the gate is centred), then `then(pos_mm)`."""
        self._enter(state)
        self._mark_then = then
        self._run("mark", lambda c: float(c.status().pos_mm))

    def _untouched(self, pos: float | None) -> bool:
        """The film has not moved since the job's move stopped short: the user confirmed it as it was."""
        return pos is not None and self._landed_pos is not None and abs(pos - self._landed_pos) < 1e-4

    def _after_teach(self, pos: float | None) -> None:
        untouched = self._untouched(pos)
        if untouched and pos is not None:
            pos += self._short_mm          # where the job expected the frame
        self._taught(self.roll.gate_frame, pos)
        self._set_anchor(pos, untouched)
        self._centred(untouched)

    def _use_saved(self, pitch_mm: float, pos: float | None) -> None:
        """Frame 1 is centred and the remembered spacing is used: no more teaching on this roll."""
        self.roll.teach_frames = 0
        self._set_pitch(pitch_mm)
        self._say(f"Using the saved frame spacing: {pitch_mm:.1f} mm.")
        untouched = self._untouched(pos)
        self._set_anchor(pos, untouched)
        self._centred(untouched)

    def _centred(self, untouched: bool = False) -> None:
        """The user has centred the frame in the gate: scan it where it stands. Left `untouched`, it still
        stands short of where it was expected: the next move adds that back."""
        self._carry_mm = self._carry_mm + self._short_mm if untouched else 0.0
        self._short_mm = 0.0
        self._corrected = True            # no detector moves it off the centre again
        self._live_fresh = 0              # live frames from here on show where the user left it
        self._save()
        self._settle()

    def _taught(self, k: int, pos: float | None, measure: bool = True) -> None:
        """Frame k was centred at device position `pos`: the travel from the frame before is one spacing
        (unless `measure` is off: after a fault the position before is not trusted). The last frame to
        teach ends the teaching.

        The travel counted is what was commanded: the advance as asked plus the user's jogs. The device
        rounds the advance to whole steps, and `_carry_mm` (what it fell short by) adds that back, so a
        frame confirmed without a jog teaches exactly the spacing asked for, not one biased by a step."""
        roll = self.roll
        if measure and pos is not None and roll.teach_pos_mm is not None and roll.teach_frame == k - 1:
            roll.taught_mm.append(pos - roll.teach_pos_mm + self._carry_mm)
        roll.teach_frame, roll.teach_pos_mm = k, pos
        if k >= roll.teach_frames:
            self._learn()
        self._save()

    def _learn(self) -> None:
        roll = self.roll
        roll.teach_frames = 0
        if not roll.taught_mm:
            log.info("roll %s: no spacing measured while teaching; %g mm kept", self.spec.name, self.pitch_mm)
            return
        pitch = sum(roll.taught_mm) / len(roll.taught_mm)
        expected = self.pitch_mm
        if not s.PITCH_MIN_MM <= pitch <= s.PITCH_MAX_MM or abs(pitch - expected) > TEACH_MAX_CHANGE * expected:
            text = (f"The frames centred are {pitch:.1f} mm apart, too far from {expected:g} mm to be this "
                    f"film's spacing. The scan goes on at {expected:g} mm.")
            self.warning.emit(text)
            self._say(text)
            return
        self._set_pitch(pitch)
        roll.travels_mm = list(roll.taught_mm)    # where the running spacing of Re-centre starts
        if self.remember_spacing and self.spec.camera:
            try:
                s.set_taught_pitch_mm(self.spec.camera, self.spec.preset, round(pitch, 4))
            except Exception as e:  # noqa: BLE001 — the scan goes on without the remembered spacing
                log.warning("could not remember the spacing: %s", e)
        self._say(learned_text(pitch))

    def _set_pitch(self, pitch_mm: float) -> None:
        self.roll.pitch_override_mm = round(pitch_mm, 4)
        self._use_pitch(pitch_mm)
        self.spacing_set.emit(pitch_mm)

    def _use_pitch(self, pitch_mm: float) -> None:
        """Move by `pitch_mm` from now on (the strategy's distance)."""
        strategy = self.strategy
        if isinstance(strategy, s.FrameDetection):
            strategy.fallback.pitch_mm = float(pitch_mm)
        elif isinstance(strategy, s.FixedIncrement):
            strategy.pitch_mm = float(pitch_mm)
        else:
            log.info("strategy %r has no pitch to set; it keeps its own", strategy)

    # --- RECENTRE and the second roller ------------------------------------------------------------

    def _centre_next(self, k: int, second: float = 0.0) -> None:
        """Before the move that brings frame k to the gate (`second`: mm of it asked while the second roller
        carries the film alone): a Re-centre asked for makes k wait to be centred, and so does the
        hand-over question when it is due."""
        if self._to_teach(k):
            self._recentre_requested = False          # it is centred anyway
            return
        if self._recentre_requested:
            self._recentre_requested, self._recentre_at = False, k
        if self._handover_due(second):
            self._handover_at = k

    def _handover_due(self, second: float) -> bool:
        """The hand-over question is asked once on a roll of cut strips when the trim was never measured,
        at the first frame the second roller alone has carried `HANDOVER_LEVER_MM` towards."""
        r = self.roll
        if r.trim_measured or r.second_scale is not None or r.handover_asked or second <= 0:
            return False
        if len(self.spec.strips()) < 2:
            return False
        return (self._since[1] + second) * self.second_scale >= HANDOVER_LEVER_MM

    def _ask_recentre(self) -> None:
        k = self.roll.gate_frame
        if self._interrupted(self._settle):
            return
        self._enter(State.RECENTRE)
        self._save()
        if k == self._handover_at:
            text = HANDOVER_TEXT
            detail = ("Bring it forward onto the lines. This is asked once on the roll: Set Up Robolobster "
                      "with a cut strip makes it unnecessary.")
        else:
            text, detail = recentre_text(k), "Bring it forward onto the lines. The frames after it follow."
        self._ask(Prompt(PromptKind.RECENTRE, text, detail, frame=k))

    def _after_recentre(self, pos: float | None) -> None:
        """The frame in the gate is centred again at device position `pos`: learn from it, then scan it."""
        k = self.roll.gate_frame
        handover = k == self._handover_at
        self._recentre_at = self._handover_at = 0
        untouched = self._untouched(pos)
        move_anchor = True
        if pos is not None and self._landed_pos is not None:
            jog = self._short_mm if untouched else pos - self._landed_pos
            self._since[1 if self._on_second(k) else 0] += jog
            move_anchor = self._learn_second(k) if handover else self._follow(k)
        if move_anchor:
            self._set_anchor(pos, untouched)
        self._centred(untouched)

    def _set_anchor(self, pos: float | None, untouched: bool = False) -> None:
        """The frame in the gate was centred by the user: the next travel is measured from it. Confirmed
        `untouched`, it counts as standing where it was expected, `_short_mm` ahead of the film."""
        k = self.roll.gate_frame
        if pos is None or k < 1:
            self._anchor = None
            return
        self._anchor = k
        self._since = [0.0, 0.0]
        if untouched:
            self._since[1 if self._on_second(k) else 0] = -self._short_mm

    def _follow(self, k: int) -> bool:
        """Re-centre at frame k: the travel since the last frame centred, per frame, joins the running
        spacing. False when it is too far off to be used (the frame before stays the one measured from)."""
        if self._anchor is None or k <= self._anchor:
            return True
        n = k - self._anchor
        first, second = self._since
        travel = (first + self.second_scale * second) / n
        roll = self.roll
        so_far = statistics.median(roll.travels_mm[-RUNNING_TRAVELS:] or [self.pitch_mm])
        if abs(travel - so_far) > OUTLIER_MM:
            text = (f"Frame {k} was centred {abs(travel - so_far) * n:.1f} mm from where the spacing so far "
                    f"puts it, so the spacing stays {self.pitch_mm:.1f} mm.")
            self.warning.emit(text)
            self._say(text)
            return False
        if not roll.travels_mm:
            roll.travels_mm.append(round(self.pitch_mm, 4))
        roll.travels_mm.extend([round(travel, 4)] * n)
        del roll.travels_mm[:-RUNNING_TRAVELS]
        window = roll.travels_mm
        mid = statistics.median(window)
        pitch = statistics.median([v for v in window if abs(v - mid) <= OUTLIER_MM])
        if abs(pitch - self.pitch_mm) >= 0.0005:
            self._set_pitch(pitch)
            self._say(f"Frame spacing now {pitch:.1f} mm.")
        return True

    def _learn_second(self, k: int) -> bool:
        """The hand-over question at frame k was answered: the film the second roller alone should have
        carried since the last frame centred, over the mm asked of it, is its scale."""
        roll = self.roll
        roll.handover_asked = True
        if self._anchor is None or k <= self._anchor:
            log.info("roll %s: nothing centred before the hand-over; the second roller's scale is not learned",
                     self.spec.name)
            return True
        first, second = self._since
        film = (k - self._anchor) * self.pitch_mm - first
        if second <= 1.0 or film <= 0:
            return True
        scale, expected = film / second, self.second_scale
        change = scale / expected - 1.0
        if abs(change) > SECOND_MAX_CHANGE:
            text = (f"Frame {k} was centred too far from where it was expected to learn from it. The frames "
                    "after it are spaced as before.")
            self.warning.emit(text)
            self._say(text)
            return True
        roll.second_scale = round(scale, 6)
        self._say(f"The second roller moves the film {abs(change) * 100:.1f} % "
                  f"{'further' if change > 0 else 'less far'} than expected: the frames it carries follow.")
        self._save()
        return True

    def _edge_mm(self, in_strip: float) -> float:
        """The strip's leading edge past the gate centre when its frame `in_strip` is centred."""
        return self._strip_leader + (in_strip - 0.5) * self.pitch_mm

    def _lets_go_mm(self, frames: int) -> float:
        """Where the leading edge is when the strip's tail leaves the first roller."""
        return self._strip_leader + strip_length_mm(frames, self.pitch_mm) - ROLLER_X

    def _on_second(self, k: int) -> bool:
        """Roll frame k, centred, is carried by the second roller alone."""
        if not 1 <= k <= self.spec.frames:
            return False
        _, i, frames = self.spec.strip_of(k)
        return self._edge_mm(i) >= self._lets_go_mm(frames) - 1e-6

    def _split(self, k: int, film_mm: float) -> tuple[float, float]:
        """The advance that brings frame k to the gate, `film_mm` of film in the first roller's mm, as the mm
        to ask while the first roller carries the film and while the second carries it alone."""
        _, i, frames = self.spec.strip_of(k)
        if film_mm <= 0 or i < 2:
            return film_mm, 0.0
        first = min(max(self._lets_go_mm(frames) - self._edge_mm(i - 1), 0.0), film_mm)
        return first, (film_mm - first) / self.second_scale

    def _count(self, moved_mm: float) -> None:
        """An advance ended having moved `moved_mm`: add it to the mm asked since the last frame centred."""
        first, second = self._plan
        if second > 0:
            second += moved_mm - first - second
        else:
            first = moved_mm - second
        self._since[0] += first
        self._since[1] += second
        self._plan = (0.0, 0.0)

    def _moving_to(self, frame: int, mm: float) -> None:
        """A move of `mm` starts: until it ends the film's position is unknown (saved as gate_frame 0)."""
        self._target = frame
        self._requested_mm = mm
        self._live_fresh = 0
        self.roll.gate_frame = 0
        self._save()

    # --- The camera -------------------------------------------------------------------------------

    def _attach_camera(self, camera: Any) -> None:
        if camera is self._camera:
            return
        self._detach_camera()
        self._camera = camera
        camera.captured.connect(self._on_captured)
        camera.error.connect(self._on_camera_error)
        camera.controls_changed.connect(self._on_controls)
        if hasattr(camera, "live_frame"):
            camera.live_frame.connect(self._on_live_frame)

    def _detach_camera(self) -> None:
        camera, self._camera = self._camera, None
        if camera is None:
            return
        for signal, slot in ((camera.captured, self._on_captured), (camera.error, self._on_camera_error),
                             (camera.controls_changed, self._on_controls)):
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        if hasattr(camera, "live_frame"):
            try:
                camera.live_frame.disconnect(self._on_live_frame)
            except (RuntimeError, TypeError):
                pass

    def _on_live_frame(self, image: Any) -> None:
        self._live = image
        self._live_fresh += 1
        if self._live_fresh == FRESH_LIVE_FRAMES and self.state == State.SETTLE:
            self._settle_part_done()

    def _on_captured(self, path: Path) -> None:
        awaited = self._capturing
        if awaited is None or Path(path).parent != awaited.parent or Path(path).stem != awaited.name:
            return                                  # Manual mode's Capture Frame, not ours
        self._capturing = None
        if self._capture_test:
            self._capture_test = False
            self._after_test_still(Path(path))
            return
        self._saved(Path(path))

    def _on_camera_error(self, text: str) -> None:
        if self._capturing is None and not self._awaiting_controls:
            return
        self._capturing = None
        self._awaiting_controls = False
        if self._capture_test or self.state == State.ARM:
            self._capture_test = False
            self._refuse(text)
        elif self._stop_requested:
            self._finish_stopped()
        else:
            self._fault(f"{text} The scan is paused; click Resume to take the frame again.")

    def _on_controls(self, controls: dict) -> None:
        if not self._awaiting_controls:
            return
        self._awaiting_controls = False
        if self._locking:
            self._lock_exposure(controls)
            return
        self._readback = {n: c.value for n, c in controls.items() if n in LOCKED_CONTROLS and c.available}
        self._settle_part_done()

    # --- Retakes ----------------------------------------------------------------------------------

    def _supersede(self, k: int) -> None:
        """Move frame k's file into superseded/ as `<stem>_take<N>`, so the folder keeps one per frame."""
        assert self.folder is not None
        name = self.roll.saved[k - 1]
        src = self.folder / name
        stem, suffix = Path(name).stem, Path(name).suffix
        n = 1
        while (dst := self.folder / SUPERSEDED / f"{stem}_take{n}{suffix}").exists():
            n += 1
        try:
            dst.parent.mkdir(exist_ok=True)
            shutil.move(src, dst)
        except OSError as e:
            log.warning("could not move %s aside: %s", src, e)
            return
        self.roll.superseded.append(f"{SUPERSEDED}/{dst.name}")
        self._save()
        self._say(f"Retaking frame {k}: the earlier take is in {SUPERSEDED}.")

    # --- Ends -------------------------------------------------------------------------------------

    def _interrupted(self, carry_on: Callable[[], None]) -> bool:
        if self._stop_requested:
            self._finish_stopped()
            return True
        if self._pause_requested:
            self._pause(carry_on)
            return True
        return False

    def _pause(self, carry_on: Callable[[], None] | None) -> None:
        self._pause_requested = False
        self._resume_to = carry_on
        self.pending_prompt = None
        self._enter(State.PAUSE)
        self._save()
        self._say(f"Paused at frame {max(1, self.roll.gate_frame or self.roll.next_frame)} of "
                  f"{self.spec.frames}. Click Resume to carry on.")

    def _fault(self, text: str) -> None:
        log.warning("roll %s: %s", self.spec.name, text)
        self._capturing = None
        self._awaiting_controls = False
        self.pending_prompt = None
        self._mark_then = None
        self.roll.teach_pos_mm = None     # where the film stands is checked again before it is trusted
        self._anchor = None
        self._recentre_requested, self._recentre_at, self._handover_at = False, 0, 0
        self._enter(State.FAULT)
        self.roll.message = text
        self._save()
        self._say(text)
        self.faulted.emit(text)

    def _refuse(self, text: str) -> None:
        """Back to IDLE before the film has moved; a folder made for this attempt is removed again."""
        self._capturing = None
        self._capture_test = False
        self._awaiting_controls = False
        self.pending_prompt = None
        if self._created_folder and self.folder is not None and not self.roll.saved:
            shutil.rmtree(self.folder, ignore_errors=True)
            self.folder = None
            self._created_folder = False
        self._detach_camera()
        self._enter(State.IDLE)
        self._say(text)
        self.refused.emit(text)

    def _finish_done(self) -> None:
        assert self.folder is not None
        self._enter(State.DONE)
        self._save()
        _set_active_roll(None)
        n = self.frames_saved
        self._say(f"Roll scanned: {n} frame{'s' if n != 1 else ''}.")
        self._close()
        self.finished.emit(self.folder, self.spec.name)

    def _finish_stopped(self) -> None:
        self._stop_requested = False
        self._enter(State.STOPPED)
        self._save()
        _set_active_roll(None)
        n = self.frames_saved
        self._say(f"Roll scan stopped after {n} frame{'s' if n != 1 else ''}.")
        self._close()
        if self.folder is not None:
            self.stopped.emit(self.folder, n)

    def _close(self) -> None:
        self._detach_camera()
        if self._executor is not None:
            self._executor.shutdown(wait=False)
            self._executor = None

    # --- Plumbing ---------------------------------------------------------------------------------

    def _enter(self, state: State, quiet: bool = False) -> None:
        self._step += 1
        changed = state != self.state
        self.state = state
        self.roll.state = state
        if changed and not quiet:
            self.state_changed.emit(str(state))

    def _ask(self, prompt: Prompt) -> None:
        self.pending_prompt = prompt
        self._say(prompt.text)
        self.prompt.emit(prompt)

    def _say(self, text: str) -> None:
        self.last_message = text
        self.message.emit(text)

    def _save(self) -> None:
        if self.folder is None:
            return
        try:
            write_state(self.folder, self.roll)
        except OSError as e:
            log.warning("could not write %s in %s: %s", STATE_FILE, self.folder, e)

    def _client(self) -> RobolobsterClient | None:
        try:
            return self._device()
        except Exception as e:  # noqa: BLE001 — a provider that fails is "no device"
            log.info("no %s: %s", DEVICE_NAME, e)
            return None

    def _clock_now(self) -> Clock:
        if self._clock is not None:
            return self._clock
        client = self._client()
        return client.clock if client is not None else RealClock()

    def _run(self, what: str, fn: Callable[[RobolobsterClient], object], *, moving: bool = False,
             needs_device: bool = True) -> None:
        """Run `fn(client)` on the job's device thread; its result comes back to `_on_device_result`."""
        step = self._step
        client = self._client()
        if needs_device and client is None:
            self._device_result.emit(step, what, DeviceDisconnectedError("not connected"))
            return
        if self._executor is None:
            self._executor = concurrent.futures.ThreadPoolExecutor(1, thread_name_prefix="roll-job")
            app = QCoreApplication.instance()
            if app is not None:
                app.aboutToQuit.connect(self.shutdown)
        self._moving = moving

        def job():
            try:
                result: object = fn(client)  # type: ignore[arg-type]
            except DeviceError as e:
                result = e
            except Exception as e:  # noqa: BLE001 — the device thread must survive any one failed step
                log.exception("roll job step %s failed", what)
                result = DeviceError(str(e))
            try:
                self._device_result.emit(step, what, result)
            except RuntimeError:              # the job was deleted with its window
                pass
        self._executor.submit(job)

    @staticmethod
    def _move(client: RobolobsterClient, mm: float) -> p.DoneEvent | p.StoppedEvent:
        """Move `mm`, in pieces no longer than the device takes at once. Blocks until the film stops.
        The `done` returned has the pieces' `moved_mm` added up (each rounded to whole steps)."""
        limits = client.limits
        cap = float(limits.max_move_mm) if limits is not None else FALLBACK_MAX_MOVE_MM
        left, moved = mm, 0.0
        end: p.DoneEvent | p.StoppedEvent | None = None
        while abs(left) > 1e-6:
            piece = max(-cap, min(cap, left))
            end = client.move_mm(piece).wait()
            if isinstance(end, p.StoppedEvent):
                return end
            moved += end.moved_mm
            left -= piece
        if end is None:                   # nothing to move
            return p.DoneEvent(ref=1, moved_mm=0.0, pos_mm=client.pos_mm or 0.0)
        return replace(end, moved_mm=moved)

    @staticmethod
    def _device_text(e: BaseException) -> str:
        if isinstance(e, DeviceDisconnectedError):
            return f"The {DEVICE_NAME} disconnected. Plug it in again, then click Resume."
        if isinstance(e, DeviceRebootedError):
            return f"The {DEVICE_NAME} restarted. Click Resume, then check which frame is in the gate."
        if isinstance(e, DeviceTimeoutError):
            return f"The {DEVICE_NAME} stopped answering. Click Resume to connect again."
        if isinstance(e, DeviceCommandError):
            return refusal_text(e)
        return f"Something went wrong talking to the {DEVICE_NAME} ({e}). Click Resume to try again."


# --- Resume Roll at start -------------------------------------------------------------------------


class ResumeOffer(QObject):
    """At start, after DumbConvert's own `offer_restore()` has returned: if a roll was left unfinished,
    say "Roll_012 can be resumed at frame 14." in the status bar and show Resume Roll on the Capture page.
    No dialog: the restore question may just have been asked.

    A click connects Manual mode if needed, restores the job from `.roll.json` and resumes it; `resumed`
    hands the job to whoever shows its progress.
    """

    resumed = Signal(object)          # the RollJob
    RETRY_MS = 250                    # while a dialog (offer_restore's) is still open

    def __init__(self, page: Any, main_window: Any, manual: Any, *, job_kwargs: dict | None = None) -> None:
        super().__init__(page)
        self.page = page
        self.main_window = main_window
        self.manual = manual
        self.job_kwargs = job_kwargs or {}
        self.folder: Path | None = None
        self.state: RollState | None = None
        self.job: RollJob | None = None
        self._waiting = False
        page.resume_roll.connect(self.resume)

    def schedule(self) -> None:
        """Check once the event loop runs and no dialog is open (`offer_restore` runs one before it)."""
        QTimer.singleShot(0, self._check_when_idle)

    def _check_when_idle(self) -> None:
        from PySide6.QtWidgets import QApplication

        if QApplication.activeModalWidget() is not None:
            QTimer.singleShot(self.RETRY_MS, self._check_when_idle)
            return
        self.check()

    def check(self) -> RollState | None:
        folder = active_roll()
        state = load_state(folder) if folder is not None else None
        if not _resumable(state):
            self.folder = self.state = None
            self.page.show_resumable(None)
            return None
        assert folder is not None and state is not None
        self.folder, self.state = folder, state
        text = resumable_text(state.spec.name, min(state.next_frame, state.spec.frames))
        self.page.show_resumable(text)
        bar = getattr(self.main_window, "statusBar", None)
        if bar is not None:
            bar().showMessage(text, 0)
        return state

    def resume(self) -> None:
        """Resume Roll: once the Robolobster and the camera are connected, restore the job and resume it."""
        if self.folder is None or self.job is not None:
            return
        client = self.manual.client
        if client is None or not client.ready or not self.manual.camera_open:
            if not self._waiting:
                self._waiting = True
                self.manual.devices_ready.connect(self._devices_ready)
            self.manual.connect_device()
            return
        self.page.show_resumable(None)
        job = RollJob.restore(self.folder, device=lambda: self.manual.client,
                              camera=lambda: self.manual.camera, **self.job_kwargs)
        self.job = job
        self.resumed.emit(job)
        job.resume()

    def _devices_ready(self) -> None:
        if self._waiting:
            self._waiting = False
            try:
                self.manual.devices_ready.disconnect(self._devices_ready)
            except (RuntimeError, TypeError):
                pass
            self.resume()
