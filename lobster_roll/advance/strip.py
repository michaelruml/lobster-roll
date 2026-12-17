"""Cut strips and leaders: whether a strip is long enough to cross from the first transport section to
the second, and where its first frame sits.

The two sections (nips) sit 203.0 mm apart (docs/ARCHITECTURE.md, "Film path"). A strip is handed from
the first to the second mid-strip, so it must be long enough for both to grip it at once for a moment:

    strip = strip_length_mm(2, 77.0)        # 154.0: a 2-frame 6x7 strip
    leader = leader_needed_mm(strip)        # 70.0: splice at least this much clear leader to its front
    check_strip(strip, leader)              # StripCheck.OK
    first_frame_offset_mm(leader, 77.0)     # 108.5: leading edge to the centre of frame 1

Lengths and margins:

- nip spacing 203.0 mm (measured from the model);
- grip margin about 6 mm per nip (estimated): how much film each nip must hold;
- minimum 215 mm (203 + 2 × 6, calculated from that estimate): shorter is refused;
- recommended 228 mm (a 6-frame 35 mm strip, standard): from here on the hand-over has room to spare.
"""

from __future__ import annotations

import math
from enum import StrEnum

__all__ = [
    "GRIP_MARGIN_MM",
    "LEADER_STEP_MM",
    "MIN_STRIP_MM",
    "NIP_SPACING_MM",
    "RECOMMENDED_STRIP_MM",
    "StripCheck",
    "check_strip",
    "first_frame_offset_mm",
    "leader_needed_mm",
    "strip_length_mm",
]

NIP_SPACING_MM = 203.0                                  # measured (model)
GRIP_MARGIN_MM = 6.0                                    # per nip, estimated
MIN_STRIP_MM = NIP_SPACING_MM + 2 * GRIP_MARGIN_MM      # 215 mm, calculated from the estimate above
RECOMMENDED_STRIP_MM = 228.0                            # a 6-frame 35 mm strip (6 × 38 mm), standard
LEADER_STEP_MM = 10.0                                   # leaders are asked for in whole 10 mm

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
