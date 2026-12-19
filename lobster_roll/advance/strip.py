"""Cut strips and leaders: whether a strip is long enough to cross from the first transport section to
the second, and where its first frame sits.

The two sections (nips) sit 203.0 mm apart (docs/ARCHITECTURE.md, "Film path"). A strip is handed from
the first to the second mid-strip, so it must be long enough for both to grip it at once for a moment:

    strip = strip_length_mm(2, 77.0)        # 154.0: a 2-frame 6x7 strip
    leader = leader_needed_mm(strip)        # 70.0: splice at least this much clear leader to its front
    check_strip(strip, leader)              # StripCheck.OK
    first_frame_offset_mm(leader, 77.0)     # 108.5: leading edge to the centre of frame 1
    load_move_mm(leader, 77.0)              # 205.0: from where it is fed in to frame 1 in the gate

Lengths and margins:

- nip spacing 203.0 mm (measured from the model);
- grip margin about 6 mm per nip (estimated): how much film each nip must hold;
- minimum 215 mm (203 + 2 × 6, calculated from that estimate): shorter is refused;
- recommended 228 mm (a 6-frame 35 mm strip, standard): from here on the hand-over has room to spare.

Loading. The gate sits half-way between the sections, 101.5 mm from each. A strip is fed in leader first
until the first section grips it, about 5 mm past its rollers (estimated), so its leading edge starts
96.5 mm before the gate centre. Positions below are film travel from that loading point.

Uncut rolls. A whole roll goes through in one piece, so it needs no leader (`UNCUT_LEADER_MM`, 0) and
its length is its frames times the pitch (`uncut_length_mm`): 35 mm has 36 or 24 frames (1,368 or
912 mm), 120 has 16, 12, 10 or 8 (6×4.5, 6×6, 6×7, 6×9). These, and the simulator's strip-length cap
(`SIM_MAX_STRIP_MM`, about 2,000 mm; the only device limit is 250 mm per move), are not defined in the
design: they are placeholders from standard film arithmetic (LH-AIO review, 2026-12-17).

Uneven spacing. A camera does not always space its frames evenly: `frame_spacing_mm` and
`frame_centre_mm` take a list of per-frame spacings and a spool drift (the gap growing by a fixed amount
every frame, as on cameras that space frames by turning the take-up spool), and `frames_length_mm` the
film those frames fill. With neither, they are the uniform `(n - 1/2) × pitch` arithmetic above.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from enum import StrEnum

__all__ = [
    "GRIP_MARGIN_MM",
    "LEADER_STEP_MM",
    "MIN_STRIP_MM",
    "NIP_SPACING_MM",
    "RECOMMENDED_STRIP_MM",
    "SIM_MAX_STRIP_MM",
    "StripCheck",
    "UNCUT_FRAMES",
    "UNCUT_LEADER_MM",
    "EJECT_MARGIN_MM",
    "FEED_IN_MM",
    "LOAD_TO_GATE_MM",
    "check_strip",
    "eject_move_mm",
    "first_frame_offset_mm",
    "frame_centre_mm",
    "frame_position_mm",
    "frame_spacing_mm",
    "frames_length_mm",
    "frames_on_strip",
    "leader_needed_mm",
    "load_move_mm",
    "strip_length_mm",
    "uncut_length_mm",
]

NIP_SPACING_MM = 203.0                                  # measured (model)
GRIP_MARGIN_MM = 6.0                                    # per nip, estimated
MIN_STRIP_MM = NIP_SPACING_MM + 2 * GRIP_MARGIN_MM      # 215 mm, calculated from the estimate above
RECOMMENDED_STRIP_MM = 228.0                            # a 6-frame 35 mm strip (6 × 38 mm), standard
LEADER_STEP_MM = 10.0                                   # leaders are asked for in whole 10 mm
FEED_IN_MM = 5.0                                        # fed this far past the first section's rollers, estimated
LOAD_TO_GATE_MM = NIP_SPACING_MM / 2 - FEED_IN_MM       # 96.5 mm: leading edge at loading -> gate centre
EJECT_MARGIN_MM = 10.0                                  # past the second section, so the next strip goes in clear

# Uncut rolls: frames per roll by format (`strategy.PRESETS` names), the first value the default.
# FILM-NUMBER: not defined in the design, placeholder (LH-AIO review 2026-12-17)
UNCUT_FRAMES: dict[str, tuple[int, ...]] = {
    "35 mm": (36, 24),
    "120 6×4.5": (16,),
    "120 6×6": (12,),
    "120 6×7": (10,),
    "120 6×9": (8,),
}
# FILM-NUMBER: not defined in the design, placeholder (LH-AIO review 2026-12-17)
UNCUT_LEADER_MM = 0.0                                   # an uncut roll crosses on its own: leader off by default
# FILM-NUMBER: not defined in the design, placeholder (LH-AIO review 2026-12-17)
SIM_MAX_STRIP_MM = 2000.0                               # the Simulator window's strip-length cap, not a device limit

_EPS = 1e-6                                             # float slack: 6 × 38.0 must count as 228


class StripCheck(StrEnum):
    """What `check_strip()` says about a strip and its leader."""

    OK = "ok"               # 228 mm or more in total: no warning
    SHORT = "short"         # 215 to 228 mm: it crosses, but warn that the hand-over has little margin
    REFUSED = "refused"     # under 215 mm: it cannot cross from one section to the other


def strip_length_mm(frames: int, pitch_mm: float) -> float:
    """The length of a strip of `frames` frames at `pitch_mm` apart."""
    if frames < 0 or pitch_mm < 0:
        raise ValueError(f"frames and pitch must not be negative: {frames}, {pitch_mm}")
    return frames * pitch_mm


# FILM-NUMBER: not defined in the design, placeholder (LH-AIO review 2026-12-17)
def uncut_length_mm(frames: int, pitch_mm: float) -> float:
    """The length of an uncut roll of `frames` frames at `pitch_mm` apart (35 mm: 36 × 38 = 1,368 mm)."""
    return strip_length_mm(frames, pitch_mm)


def leader_needed_mm(strip_mm: float) -> float:
    """The shortest leader to splice to the front of a strip: 215 mm minus the strip, rounded up to
    whole 10 mm. 0 from 228 mm on; below that, at least 10 mm, so a strip between 215 and 228 mm is
    still offered a leader that takes it away from the minimum."""
    if strip_mm < 0:
        raise ValueError(f"strip length must not be negative: {strip_mm}")
    if strip_mm >= RECOMMENDED_STRIP_MM - _EPS:
        return 0.0
    missing = MIN_STRIP_MM - strip_mm
    steps = math.ceil(missing / LEADER_STEP_MM - _EPS)
    return max(1, steps) * LEADER_STEP_MM


def check_strip(strip_mm: float, leader_mm: float = 0.0) -> StripCheck:
    """Whether a strip with `leader_mm` of leader in front of it can be scanned (see `StripCheck`)."""
    if strip_mm < 0 or leader_mm < 0:
        raise ValueError(f"lengths must not be negative: {strip_mm}, {leader_mm}")
    total = strip_mm + leader_mm
    if total >= RECOMMENDED_STRIP_MM - _EPS:
        return StripCheck.OK
    if total >= MIN_STRIP_MM - _EPS:
        return StripCheck.SHORT
    return StripCheck.REFUSED


def first_frame_offset_mm(leader_mm: float, pitch_mm: float) -> float:
    """From the strip's leading edge (the front of the leader) to the centre of its first frame:
    the leader plus half a frame."""
    if leader_mm < 0 or pitch_mm <= 0:
        raise ValueError(f"leader must not be negative and pitch must be positive: {leader_mm}, {pitch_mm}")
    return leader_mm + pitch_mm / 2


def frame_position_mm(n: int, leader_mm: float, pitch_mm: float) -> float:
    """How far the film has travelled from the loading point when frame `n` (1 = the first) is centred
    in the gate: the way to the gate, the leader and n - 1/2 frames."""
    if n < 1:
        raise ValueError(f"frames are counted from 1, not {n}")
    return LOAD_TO_GATE_MM + first_frame_offset_mm(leader_mm, pitch_mm) + (n - 1) * pitch_mm


def frame_spacing_mm(k: int, pitch_mm: float, frame_pitches: Sequence[float] = (), drift_mm: float = 0.0) -> float:
    """From the centre of frame `k` (1 = the first) to the centre of frame k + 1.

    `frame_pitches[k - 1]` when the list has it, otherwise `pitch_mm`; plus `drift_mm` for every frame
    before k (spool drift: the spacing grows by `drift_mm` per frame, est.)."""
    if k < 1:
        raise ValueError(f"frames are counted from 1, not {k}")
    base = frame_pitches[k - 1] if k <= len(frame_pitches) else pitch_mm
    return base + drift_mm * (k - 1)


def frame_centre_mm(n: int, pitch_mm: float, frame_pitches: Sequence[float] = (), drift_mm: float = 0.0) -> float:
    """From the first end of the strip (after any leader) to the centre of frame `n` (1 = the first).

    Frame 1 has half its spacing in front of it, as on an evenly spaced strip, where this is
    `(n - 1/2) × pitch_mm`."""
    if n < 1:
        raise ValueError(f"frames are counted from 1, not {n}")
    if not frame_pitches and not drift_mm:
        return (n - 0.5) * pitch_mm
    centre = frame_spacing_mm(1, pitch_mm, frame_pitches, drift_mm) / 2
    for k in range(1, n):
        centre += frame_spacing_mm(k, pitch_mm, frame_pitches, drift_mm)
    return centre


def frames_length_mm(frames: int, pitch_mm: float, frame_pitches: Sequence[float] = (), drift_mm: float = 0.0) -> float:
    """The length of film `frames` frames fill: up to half a spacing past the last frame's centre
    (`strip_length_mm` when they are evenly spaced)."""
    if frames < 0:
        raise ValueError(f"frames must not be negative: {frames}")
    if frames == 0:
        return 0.0
    return (frame_centre_mm(frames, pitch_mm, frame_pitches, drift_mm)
            + frame_spacing_mm(frames, pitch_mm, frame_pitches, drift_mm) / 2)


def frames_on_strip(strip_mm: float, pitch_mm: float, frame_pitches: Sequence[float] = (),
                    drift_mm: float = 0.0) -> int:
    """How many frames, each with its whole spacing, fit on `strip_mm` of film (`strip_mm // pitch_mm`
    when they are evenly spaced)."""
    if not frame_pitches and not drift_mm:
        return max(0, math.floor(strip_mm / pitch_mm + _EPS))
    n = 0
    while frames_length_mm(n + 1, pitch_mm, frame_pitches, drift_mm) <= strip_mm + _EPS:
        n += 1
    return n


def load_move_mm(leader_mm: float, pitch_mm: float) -> float:
    """The first move after loading a strip: from the loading point to frame 1 in the gate."""
    return frame_position_mm(1, leader_mm, pitch_mm)


def eject_move_mm(frame: int, frames: int, pitch_mm: float) -> float:
    """The move that takes a strip of `frames` frames out past the second section once frame `frame` is
    in the gate, so the next strip can be loaded. The leader is in front and has already gone through."""
    if not 1 <= frame <= frames:
        raise ValueError(f"frame {frame} is not on a strip of {frames}")
    return NIP_SPACING_MM / 2 + EJECT_MARGIN_MM + (frames - frame + 0.5) * pitch_mm
