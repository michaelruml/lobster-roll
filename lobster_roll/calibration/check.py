"""Check Calibration…: advance five frames and measure in live view how far the frames drift.

    check = CalibrationCheck(pitch_mm=38.0, strip_mm=228.0)   # frame 1 of a 6-frame strip at the crosshair
    check.start(frame_offset_mm(live, check.frame_mm))
    while not check.finished:
        done = client.move_mm(check.next_move_mm).wait()
        check.moved(done.moved_mm)
        check.measured(frame_offset_mm(fresh_live, check.frame_mm, near_mm=check.last_mm))
    check.result.summary                                      # "Drift after 5 frames: 0.3 mm."

A pure state machine with no Qt and no device: the dialog (`check_page.py`) makes the moves and hands
over the live-view frames. Each move is one pitch, plus whatever the moves so far fell short of in
whole steps (as a Roll scan moves), so the drift is the film's, not the step rounding's.

**Where the frame is.** `frame_offset_mm` finds the frame nearest the crosshair in a live-view frame and
says how far its centre is from the crosshair, in mm along the film (+: further forward, the way the
film travels, to the right in live view). It looks along the middle half of the picture across the
film, clear of the perforations: inside a frame every column of pixels has some picture in it, the gaps
between frames and an empty gate are even. The frame's width in pixels against its length on the film
(`frame_mm`, 36 mm for 35 mm film) gives the scale. That is what the simulated camera shows; real
negatives can have even, empty frames, and the real frame detector (frame detection v1, a later increment)
will replace this finder.

**The drift** after n advances is where the frame in the gate sits then less where frame 1 sat at the
start: 0 when every advance moved the film exactly one pitch.

**The hand-over.** Frame 1 at the crosshair puts the strip's leading edge half a pitch past the gate.
On a 6-frame 35 mm strip (228 mm) the third advance carries the leading edge from 95 to 133 mm, past
the second roller (101.5 mm) and past the point where the tail leaves the first roller (228 − 101.5 =
126.5 mm), so the strip passes from the first half of the path to the second there (`handover_advances`).
When the drift of a hand-over advance differs from the drift per advance before it by `JUMP_MM` or
more, the result says so: that is the hand-over, not the calibration of either roller.

Nothing here names a motor or a nip: the film moves, rollers hold it.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from typing import Any

import numpy as np

from lobster_roll.advance.motion_check import grey
from lobster_roll.advance.strip import NIP_SPACING_MM

__all__ = [
    "ADVANCES",
    "JUMP_MM",
    "CalibrationCheck",
    "CheckError",
    "CheckResult",
    "Handover",
    "frame_offset_mm",
    "frame_px_per_mm",
    "handover_advances",
    "min_strip_mm",
]

ADVANCES = 5                    # frames the check advances
JUMP_MM = 0.1                   # a hand-over advance off the drift per advance before it by this much jumped (est.)
MIN_TEXTURE = 0.01              # column spread (0..1 grey) above which a column has picture in it (est.)
BAND = 0.25                     # the rows looked at: the middle half across the film, clear of the perforations
ROLLER_X = NIP_SPACING_MM / 2   # each roller's distance from the gate centre: 101.5 mm

NOT_FOUND_AT_START = "No whole frame was found at the crosshair in live view. Centre frame 1 there, then click Start."


class CheckError(ValueError):
    """An answer or a reading the check cannot use; the text is for the user as it is."""


# --- Where the frame is -----------------------------------------------------------------------------


def frame_offset_mm(image: Any, frame_mm: float, near_mm: float = 0.0) -> float | None:
    """How far the centre of the frame nearest `near_mm` sits from the crosshair (the centre of the
    picture), in mm along the film; + is further forward (to the right). `image` is a live-view frame
    (QImage or numpy array, see `motion_check.grey`); `frame_mm` the frame's length along the film.

    None when there is no whole frame in the picture: an empty gate, a leader, or a frame cut off at the
    picture's edge."""
    found_runs = _frame_runs(image, frame_mm)
    if found_runs is None:
        return None
    runs, w, px_per_mm = found_runs
    found = []
    for lo, hi in runs:
        if (hi - lo) < 0.8 * frame_mm * px_per_mm:              # a sliver of picture, not a frame
            continue
        found.append(((lo + hi) / 2 - w / 2) / px_per_mm)
    if not found:
        return None
    return min(found, key=lambda mm: abs(mm - near_mm))


def frame_px_per_mm(image: Any, frame_mm: float) -> float | None:
    """The live view's scale as the finder reads it: pixels per mm of film, from the widest whole frame in
    the picture (`frame_mm` long). None when there is no whole frame in it."""
    found = _frame_runs(image, frame_mm)
    return found[2] if found is not None else None


def _frame_runs(image: Any, frame_mm: float) -> tuple[list[tuple[int, int]], int, float] | None:
    """The runs of columns with picture in them that lie wholly inside the picture, its width and the
    scale (px per mm) from the widest run; None with no image or no whole run."""
    a = grey(image, None)
    if a is None or frame_mm <= 0:
        return None
    h, w = a.shape
    band = a[int(h * BAND): h - int(h * BAND)]
    if band.shape[0] < 2:
        return None
    picture = band.std(axis=0) > MIN_TEXTURE
    edges = np.flatnonzero(np.diff(np.concatenate(([0], picture.astype(np.int8), [0]))))
    runs = [(int(lo), int(hi)) for lo, hi in zip(edges[::2], edges[1::2]) if lo > 0 and hi < w]
    if not runs:
        return None
    return runs, w, max(hi - lo for lo, hi in runs) / frame_mm   # the widest whole run is a whole frame


# --- The hand-over ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Handover:
    """An advance during which the strip passes between the rollers. `takes`: the second roller takes
    hold of the strip; `lets_go`: the first lets go of it (on a 6-frame strip both in one advance)."""

    advance: int
    takes: bool
    lets_go: bool

    @property
    def where(self) -> str:
        if self.takes and self.lets_go:
            return "where the strip passes from the first roller to the second"
        if self.takes:
            return "where the second roller takes hold of the strip"
        return "where the first roller lets go of the strip"


def handover_advances(pitch_mm: float, strip_mm: float, advances: int = ADVANCES, start_frame: int = 1,
                      leader_mm: float = 0.0) -> tuple[Handover, ...]:
    """The advances (1 = the first) during which the strip passes between the rollers, starting with
    frame `start_frame` at the crosshair: the leading edge passes the second roller, or the tail leaves
    the first. A 6-frame 35 mm strip from frame 1: advance 3, both at once."""
    edge = leader_mm + (start_frame - 0.5) * pitch_mm         # leading edge past the gate centre
    takes_at = ROLLER_X
    lets_go_at = leader_mm + strip_mm - ROLLER_X
    out = []
    for i in range(1, advances + 1):
        before, after = edge + (i - 1) * pitch_mm, edge + i * pitch_mm
        takes = before < takes_at <= after
        lets_go = before < lets_go_at <= after
        if takes or lets_go:
            out.append(Handover(i, takes, lets_go))
    return tuple(out)


def min_strip_mm(pitch_mm: float, advances: int = ADVANCES) -> float:
    """The shortest strip the check takes: frame 1 and the `advances` frames after it."""
    return (advances + 1) * pitch_mm


# --- The check --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class CheckResult:
    """`positions_mm`: where the frame in the gate sat at the start and after each advance (+: forward);
    `drift_mm`: the last less the first; `handover`/`jump_mm`: the hand-over advance where the drift
    jumped, and by how much (None when it did not)."""

    positions_mm: tuple[float, ...]
    drift_mm: float
    handover: Handover | None
    jump_mm: float | None

    @property
    def steps_mm(self) -> tuple[float, ...]:
        """The drift of each advance on its own."""
        p = self.positions_mm
        return tuple(b - a for a, b in zip(p, p[1:]))

    @property
    def summary(self) -> str:
        """"Drift after 5 frames: 0.3 mm. The film moved further than asked." and, when the drift jumped
        at the hand-over, which advance that was."""
        n = len(self.positions_mm) - 1
        text = f"Drift after {n} frame{'s' if n != 1 else ''}: {abs(self.drift_mm):.1f} mm."
        if round(abs(self.drift_mm), 1) > 0:
            text += " The film moved further than asked." if self.drift_mm > 0 else " The film moved less than asked."
        if self.handover is not None and self.jump_mm is not None:
            text += (f" The drift jumped by {abs(self.jump_mm):.1f} mm on advance {self.handover.advance}, "
                     f"{self.handover.where}.")
        return text

    @property
    def details(self) -> str:
        """Where the frame sat after each advance, from the start: "Drift after each frame: +0.0, +0.1, … mm."."""
        p0 = self.positions_mm[0]
        drifts = ", ".join(f"{p - p0:+.1f}" for p in self.positions_mm[1:])
        return f"Drift after each frame: {drifts} mm."


class CalibrationCheck:
    """See the module doc. `pitch_mm` is the frame advance from Settings; `strip_mm` the strip's length,
    for where the hand-over falls; `frame_mm` the frame's length along the film (the scale in live view).
    Raises CheckError for a strip too short for the check."""

    def __init__(self, pitch_mm: float, strip_mm: float, frame_mm: float, advances: int = ADVANCES) -> None:
        if pitch_mm <= 0 or frame_mm <= 0 or advances < 1:
            raise ValueError(f"pitch {pitch_mm}, frame {frame_mm} and advances {advances} must be positive")
        need = min_strip_mm(pitch_mm, advances)
        if strip_mm + 1e-6 < need:
            raise CheckError(f"The check advances {advances} frames, so it needs a strip of at least "
                             f"{advances + 1} frames: {need:g} mm or longer.")
        self.pitch_mm = float(pitch_mm)
        self.strip_mm = float(strip_mm)
        self.frame_mm = float(frame_mm)
        self.advances = advances
        self.handovers = handover_advances(self.pitch_mm, self.strip_mm, advances)
        self.positions_mm: list[float] = []
        self._asked_mm = 0.0                  # film travel asked for so far
        self._moved_mm = 0.0                  # film travel the device reported, in whole steps
        self._moving = False

    @property
    def started(self) -> bool:
        return bool(self.positions_mm)

    @property
    def done_advances(self) -> int:
        return max(0, len(self.positions_mm) - 1)

    @property
    def finished(self) -> bool:
        return self.done_advances >= self.advances

    @property
    def last_mm(self) -> float:
        """Where the frame in the gate sat at the last reading: the next frame should land there."""
        return self.positions_mm[-1] if self.positions_mm else 0.0

    def start(self, offset_mm: float | None) -> None:
        """Frame 1's position at the crosshair before the first advance (None: not found, CheckError)."""
        if self.started:
            raise RuntimeError("the check has started already")
        if offset_mm is None:
            raise CheckError(NOT_FOUND_AT_START)
        self.positions_mm.append(float(offset_mm))

    @property
    def next_move_mm(self) -> float:
        """The next advance: one pitch, plus what the moves so far fell short of in whole steps."""
        if not self.started or self.finished or self._moving:
            raise RuntimeError("no advance is due")
        return self.pitch_mm + (self._asked_mm - self._moved_mm)

    def moved(self, moved_mm: float) -> None:
        """The advance ended; `moved_mm` is what the device reported (`done.moved_mm`)."""
        if not self.started or self.finished or self._moving:
            raise RuntimeError("no advance was due")
        self._asked_mm += self.pitch_mm
        self._moved_mm += moved_mm
        self._moving = True

    def measured(self, offset_mm: float | None) -> None:
        """Where the frame in the gate sits after the advance (None: not found, CheckError)."""
        if not self._moving:
            raise RuntimeError("no advance to measure")
        if offset_mm is None:
            frame = self.done_advances + 2
            raise CheckError(f"Frame {frame} was not found in live view after the film advanced. "
                             "Check the film is in the gate, then start the check again.")
        self._moving = False
        self.positions_mm.append(float(offset_mm))

    @property
    def result(self) -> CheckResult | None:
        """The result once every advance is measured; None before."""
        if not self.finished:
            return None
        p = tuple(self.positions_mm)
        steps = [b - a for a, b in zip(p, p[1:])]
        handover, jump = self._jump(steps)
        return CheckResult(p, p[-1] - p[0], handover, jump)

    def _jump(self, steps: list[float]) -> tuple[Handover | None, float | None]:
        """The hand-over advance whose drift is furthest off the drift per advance before the hand-over
        (after it, when the hand-over is the first advance), if that is `JUMP_MM` or more."""
        if not self.handovers:
            return None, None
        at = {h.advance for h in self.handovers}
        first, last = min(at), max(at)
        others = steps[: first - 1] or steps[last:]
        if not others:
            return None, None
        usual = statistics.fmean(others)
        h = max(self.handovers, key=lambda h: abs(steps[h.advance - 1] - usual))
        jump = steps[h.advance - 1] - usual
        if abs(jump) + 1e-9 < JUMP_MM:
            return None, None
        return h, jump
