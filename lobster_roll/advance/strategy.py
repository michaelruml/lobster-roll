"""Frame-advance strategies: how far the film moves between two frames, and what the live view says
about where it stopped.

    strategy = FixedIncrement(preset_pitch_mm("35 mm"))       # 38.0 mm, the standard 35 mm pitch
    move = strategy.next_move_mm(AdvanceContext(frame=2))     # 38.0
    correction = strategy.after_move(live_frame)              # None: a fixed step trusts the steps

Two strategies:

- `FixedIncrement(pitch_mm)`: the film moves by the same distance every frame. The distance is a user
  setting, with a preset per film format (`PRESETS`). 35 mm is standard (38.0 mm); every 120 pitch
  depends on the camera, so those are typical values to check.
- `FrameDetection`: will find the gap between two frames in the live view and correct the move. For
  now it is a stub that moves by the fixed increment and says so in its `Correction.reason`.

There are no film sensors (LH-AIO §8), so the device only knows the steps it has commanded. Neither
strategy can tell where the film ends yet; a Roll scan stops at the frame count the user set.

Presets are editable: the pitch and the frames per strip the user sets for a format are saved through
`lobster_roll.prefs.settings()` and replace the defaults below until `reset_preset()`.

A Roll scan learns the frame spacing from the first frames the user centres (`teach_frames()`, 3 by
default, 2-5): the travel commanded between two centred frames, in the device's own units. With
"Remember for this camera and format" it is kept per camera model and format (`taught_pitch_mm`,
`set_taught_pitch_mm`) and offered the next time.

The Settings page (`settings_panel`) also saves which strategy and format are chosen and the leader
length; `current_strategy()` builds the chosen strategy from them.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

from lobster_roll import prefs
from lobster_roll.advance.strip import strip_length_mm

__all__ = [
    "DEFAULT_LEADER_MM",
    "DEFAULT_PRESET",
    "DEFAULT_TEACH_FRAMES",
    "DETECT",
    "DETECTION_PENDING",
    "FILM_PARTS_CHECK",
    "FIXED",
    "FRAMES_PER_STRIP_MAX",
    "FRAMES_PER_STRIP_MIN",
    "LEADER_MAX_MM",
    "LEADER_MIN_MM",
    "PITCH_MAX_MM",
    "PITCH_MIN_MM",
    "PRESETS",
    "TEACH_FRAMES_MAX",
    "TEACH_FRAMES_MIN",
    "AdvanceContext",
    "AdvanceStrategy",
    "Correction",
    "FixedIncrement",
    "FrameDetection",
    "Preset",
    "Verdict",
    "current_strategy",
    "film_changes",
    "is_120",
    "leader_mm",
    "preset_frames_per_strip",
    "preset_pitch_mm",
    "reset_preset",
    "selected_preset",
    "selected_strategy",
    "set_leader_mm",
    "set_preset_frames_per_strip",
    "set_preset_pitch_mm",
    "set_selected_preset",
    "set_selected_strategy",
    "set_taught_pitch_mm",
    "set_teach_frames",
    "taught_pitch_mm",
    "teach_frames",
]

log = logging.getLogger("lobster_roll.advance")

PITCH_MIN_MM = 10.0                 # the range the Settings page offers for one frame
PITCH_MAX_MM = 120.0
FRAMES_PER_STRIP_MIN = 1
FRAMES_PER_STRIP_MAX = 99
LEADER_MIN_MM = 0.0
LEADER_MAX_MM = 300.0
DEFAULT_LEADER_MM = 70.0            # the clear leader that comes with the kit
TEACH_FRAMES_MIN = 2                # frames a Roll scan centres to learn the spacing (Michael, 2026-12-18)
TEACH_FRAMES_MAX = 5
DEFAULT_TEACH_FRAMES = 3

FIXED = "fixed"                     # the two strategies, as saved
DETECT = "detect"

DETECTION_PENDING = "Frame detection is coming in a later version."
#: Asked when the film format changes between 35 mm and 120, and before a Roll scan: 35 mm takes the
#: O-rings on the inner grooves, the 35 mm Insert and the two entry adapters; 120 the outer grooves.
FILM_PARTS_CHECK = "Check the O-rings, the film Insert and the 35 mm adapters match the film."

STRATEGY_KEY = "advance/strategy"
PRESET_KEY = "advance/preset"
LEADER_KEY = "advance/leader_mm"
TEACH_KEY = "advance/teach_frames"

STANDARD = "standard"
TYPICAL = "typical; check your camera"


# --- Presets --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Preset:
    """One film format's defaults. `key` names it in the settings store; `name` is what the user sees."""

    name: str
    key: str
    film: str                   # "35" or "120": a change between the two means other O-rings and Insert
    pitch_mm: float
    frames_per_strip: int       # decision D11
    label: str                  # STANDARD or TYPICAL
    frame_mm: tuple[float, float] = (36.0, 24.0)   # one frame's image (along the film, across it)

    @property
    def strip_mm(self) -> float:
        """The length of a default strip of this format."""
        return strip_length_mm(self.frames_per_strip, self.pitch_mm)


#: The formats, in the order the Settings page lists them. Pitches: LH-AIO §7 (35 mm standard, each
#: 120 value the middle of its estimated range). Strips: 35 mm 6 frames, 228 mm (standard); 6×4.5 4,
#: about 188 mm; 6×6 3, about 189 mm; 6×7 2, about 154 mm; 6×9 2, about 184 mm (all estimated). Every
#: 120 default is under 215 mm and needs a leader (strip.leader_needed_mm). Frames: 35 mm 36 × 24 mm; the
#: 120 images 41.5, 56, 70 and 84 mm along the film, 56 mm across (est.), as the simulated camera draws them.
# FILM-NUMBER: reviewed by LH-AIO 2026-12-17 (fact sheet §7; 120 image sizes est.)
PRESETS: dict[str, Preset] = {
    p.name: p
    for p in (
        Preset("35 mm", "35", "35", 38.0, 6, STANDARD, (36.0, 24.0)),
        Preset("120 6×4.5", "120-645", "120", 47.0, 4, TYPICAL, (41.5, 56.0)),
        Preset("120 6×6", "120-66", "120", 63.0, 3, TYPICAL, (56.0, 56.0)),
        Preset("120 6×7", "120-67", "120", 77.0, 2, TYPICAL, (70.0, 56.0)),
        Preset("120 6×9", "120-69", "120", 92.0, 2, TYPICAL, (84.0, 56.0)),
    )
}
DEFAULT_PRESET = "35 mm"


def _preset(name: str) -> Preset:
    try:
        return PRESETS[name]
    except KeyError:
        raise KeyError(f"no film format called {name!r}; one of {', '.join(PRESETS)}") from None


def _key(preset: Preset, field: str) -> str:
    return f"advance/presets/{preset.key}/{field}"


def _saved(key: str, default: float, low: float, high: float) -> float:
    """The number saved under `key`, or `default` when it is unset, unreadable or out of range."""
    try:
        value = prefs.settings().value(key, None)
        if value is None:
            return default
        number = float(str(value))
    except Exception as e:  # noqa: BLE001 — a broken store must not stop a scan
        log.warning("could not read %s (%s); using %g", key, e, default)
        return default
    if not low <= number <= high:
        log.warning("%s is %g, outside %g–%g; using %g", key, number, low, high, default)
        return default
    return number


def is_120(name: str) -> bool:
    """Whether the format is 120 film (outer O-ring grooves, no 35 mm adapters)."""
    return _preset(name).film == "120"


def preset_pitch_mm(name: str) -> float:
    """The pitch for format `name`: the user's own when they set one, else the preset's."""
    preset = _preset(name)
    return _saved(_key(preset, "pitch_mm"), preset.pitch_mm, PITCH_MIN_MM, PITCH_MAX_MM)


def set_preset_pitch_mm(name: str, pitch_mm: float) -> None:
    """Save the user's pitch for format `name` (10–120 mm)."""
    if not PITCH_MIN_MM <= pitch_mm <= PITCH_MAX_MM:
        raise ValueError(f"a frame is {PITCH_MIN_MM:g}–{PITCH_MAX_MM:g} mm, not {pitch_mm:g} mm")
    prefs.settings().setValue(_key(_preset(name), "pitch_mm"), float(pitch_mm))


def preset_frames_per_strip(name: str) -> int:
    """The frames per strip for format `name`: the user's own when they set it, else the preset's."""
    preset = _preset(name)
    return int(_saved(_key(preset, "frames_per_strip"), preset.frames_per_strip,
                      FRAMES_PER_STRIP_MIN, FRAMES_PER_STRIP_MAX))


def set_preset_frames_per_strip(name: str, frames: int) -> None:
    """Save the user's frames per strip for format `name`."""
    if not FRAMES_PER_STRIP_MIN <= frames <= FRAMES_PER_STRIP_MAX or int(frames) != frames:
        raise ValueError(f"frames per strip is a whole number {FRAMES_PER_STRIP_MIN}–{FRAMES_PER_STRIP_MAX}, "
                         f"not {frames}")
    prefs.settings().setValue(_key(_preset(name), "frames_per_strip"), int(frames))


def film_changes(old: str, new: str) -> bool:
    """Whether going from format `old` to `new` swaps 35 mm for 120 film or back (other O-ring grooves,
    Insert and adapters), so the user is asked to check them."""
    return is_120(old) != is_120(new)


def _saved_text(key: str, default: str, allowed) -> str:
    try:
        value = prefs.settings().value(key, default)
    except Exception as e:  # noqa: BLE001 — a broken store must not stop a scan
        log.warning("could not read %s (%s); using %s", key, e, default)
        return default
    value = str(value) if value is not None else default
    if value not in allowed:
        log.warning("%s is %r, not one of %s; using %s", key, value, ", ".join(allowed), default)
        return default
    return value


def selected_preset() -> str:
    """The film format chosen in Settings (default 35 mm)."""
    return _saved_text(PRESET_KEY, DEFAULT_PRESET, PRESETS)


def set_selected_preset(name: str) -> None:
    prefs.settings().setValue(PRESET_KEY, _preset(name).name)


def selected_strategy() -> str:
    """`FIXED` (the default) or `DETECT`, as chosen in Settings."""
    return _saved_text(STRATEGY_KEY, FIXED, (FIXED, DETECT))


def set_selected_strategy(kind: str) -> None:
    if kind not in (FIXED, DETECT):
        raise ValueError(f"the frame advance is {FIXED!r} or {DETECT!r}, not {kind!r}")
    prefs.settings().setValue(STRATEGY_KEY, kind)


def leader_mm() -> float:
    """The clear leader spliced to the front of short strips (default 70 mm, the kit's)."""
    return _saved(LEADER_KEY, DEFAULT_LEADER_MM, LEADER_MIN_MM, LEADER_MAX_MM)


def set_leader_mm(mm: float) -> None:
    if not LEADER_MIN_MM <= mm <= LEADER_MAX_MM:
        raise ValueError(f"a leader is {LEADER_MIN_MM:g}–{LEADER_MAX_MM:g} mm, not {mm:g} mm")
    prefs.settings().setValue(LEADER_KEY, float(mm))


def teach_frames() -> int:
    """How many frames a Roll scan has the user centre to learn the frame spacing (default 3, 2-5)."""
    return int(_saved(TEACH_KEY, DEFAULT_TEACH_FRAMES, TEACH_FRAMES_MIN, TEACH_FRAMES_MAX))


def set_teach_frames(n: int) -> None:
    if not TEACH_FRAMES_MIN <= n <= TEACH_FRAMES_MAX or int(n) != n:
        raise ValueError(f"frames to teach is a whole number {TEACH_FRAMES_MIN}–{TEACH_FRAMES_MAX}, not {n}")
    prefs.settings().setValue(TEACH_KEY, int(n))


def _taught_key(camera: str, name: str) -> str:
    return _key(_preset(name), f"taught/{camera.replace('/', '_')}")


def taught_pitch_mm(camera: str | None, name: str) -> float | None:
    """The frame spacing a Roll scan learned and was asked to remember for camera model `camera` and
    format `name`, in the device's own mm; None when there is none."""
    if not camera:
        return None
    value = _saved(_taught_key(camera, name), 0.0, PITCH_MIN_MM, PITCH_MAX_MM)
    return value or None


def set_taught_pitch_mm(camera: str, name: str, pitch_mm: float | None) -> None:
    """Remember the learned spacing for camera model `camera` and format `name` (None forgets it)."""
    if not camera:
        raise ValueError("the spacing is remembered per camera model; there is none")
    key = _taught_key(camera, name)
    if pitch_mm is None:
        prefs.settings().remove(key)
        return
    if not PITCH_MIN_MM <= pitch_mm <= PITCH_MAX_MM:
        raise ValueError(f"a frame is {PITCH_MIN_MM:g}–{PITCH_MAX_MM:g} mm, not {pitch_mm:g} mm")
    prefs.settings().setValue(key, float(pitch_mm))


def reset_preset(name: str) -> None:
    """Forget the user's values for format `name`; the preset's defaults apply again."""
    preset = _preset(name)
    store = prefs.settings()
    store.remove(_key(preset, "pitch_mm"))
    store.remove(_key(preset, "frames_per_strip"))


# --- Strategies -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class AdvanceContext:
    """Where the roll is when the next move is asked for.

    `frame` is the frame about to be brought to the gate (1-based, over the whole roll);
    `frame_in_strip` the same within the current strip. The first move of a strip, which brings frame 1
    from the leading edge to the gate, is the Roll scan's own (`strip.first_frame_offset_mm`); a
    strategy is asked only for the moves from one frame to the next."""

    frame: int
    frame_in_strip: int = 0
    frames_per_strip: int = 0
    leader_mm: float = 0.0


class Verdict(StrEnum):
    """What a frame detector saw in the live view after a move."""

    FRAME = "frame"         # a frame gap was found; `Correction.offset_mm` says where
    NO_FILM = "no film"     # a blank, bright gate: the film has left, or none was loaded
    JAM = "jam"             # the image did not move although the film should have


@dataclass(frozen=True)
class Correction:
    """What a strategy asks for after a move.

    A real frame detector returns:

    - `offset_mm`: how far the gap between two frames sits from the gate centre, in mm along the film
      (positive: the film must move further forward to centre the frame); None when there is nothing
      to correct;
    - `confidence`: 0 to 1, how sure it is of `offset_mm` (a Roll scan ignores a weak one);
    - `verdict`: `Verdict.FRAME`, or `Verdict.NO_FILM` / `Verdict.JAM`, which pause the scan;
    - `reason`: one sentence for the user when the correction is not applied, or why the scan paused.
    """

    offset_mm: float | None
    confidence: float = 0.0
    verdict: Verdict | None = None
    reason: str = ""


@runtime_checkable
class AdvanceStrategy(Protocol):
    """How far to move the film to the next frame, and what to correct once it has moved."""

    def next_move_mm(self, context: AdvanceContext) -> float:
        """The distance to move forward from the frame in the gate to the next one, in mm."""
        ...

    def after_move(self, live_frame: Any) -> Correction | None:
        """Look at the live view after a move (a QImage, or None when there is none). None: nothing
        to correct."""
        ...


class FixedIncrement:
    """The film moves by the same `pitch_mm` every frame."""

    def __init__(self, pitch_mm: float) -> None:
        if not PITCH_MIN_MM <= pitch_mm <= PITCH_MAX_MM:
            raise ValueError(f"a frame is {PITCH_MIN_MM:g}–{PITCH_MAX_MM:g} mm, not {pitch_mm:g} mm")
        self.pitch_mm = float(pitch_mm)

    def next_move_mm(self, context: AdvanceContext) -> float:
        return self.pitch_mm

    def after_move(self, live_frame: Any) -> Correction | None:
        return None

    def __repr__(self) -> str:
        return f"FixedIncrement({self.pitch_mm:g})"


class FrameDetection:
    """Finds the gap between two frames in the live view and corrects the move (see `Correction`).

    Not written yet: this stub moves by the fixed increment `pitch_mm` and says so after every move,
    so the Roll scan can show why nothing is corrected. It cannot see the end of the film either."""

    def __init__(self, pitch_mm: float) -> None:
        self.fallback = FixedIncrement(pitch_mm)

    @property
    def pitch_mm(self) -> float:
        return self.fallback.pitch_mm

    def next_move_mm(self, context: AdvanceContext) -> float:
        return self.fallback.next_move_mm(context)

    def after_move(self, live_frame: Any) -> Correction | None:
        return Correction(None, reason=DETECTION_PENDING)

    def __repr__(self) -> str:
        return f"FrameDetection(fallback={self.fallback!r})"


def current_strategy() -> AdvanceStrategy:
    """The strategy chosen in Settings, at the chosen format's pitch."""
    pitch = preset_pitch_mm(selected_preset())
    return FrameDetection(pitch) if selected_strategy() == DETECT else FixedIncrement(pitch)
