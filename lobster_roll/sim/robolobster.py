"""`SimRobolobster`: a simulated Robolobster, the executable reference of protocol/SPEC.md.

It reads the same NDJSON requests as the firmware, keeps the same state machine (`IDLE`, `MOVING`,
`STOPPING`, `ESTOP`, `FAULT`) and answers with the same replies, events and error codes. Behind the
protocol it models two things separately:

- **What the device knows** (the firmware's view): the commanded position, a trapezoidal profile for
  every motion, the per-move, raw-move and tension caps, the time limit, the keep-alive watchdog,
  and how a film move is split between the two transport sections: each section's `mm_per_step`
  and the trim from the `calib` block (protocol/CALIB.md, read with the same decoder rules as the
  firmware's), the downstream section running `lead_pct` ahead and starting `pretension_mm` early
  (`backlash_mm` early after a change of direction), and the forward finish of every reverse move.
  "Downstream" is by the direction of travel: the second section going forward, the first going
  back. Writing a `calib` block also sets `backlash_mm` to the block's value.
- **What really happens to the film** (`FilmTruth`, hidden from the protocol): the true mm per step
  and the gearbox backlash of each section, slip, where the strip is, and which section holds it.
  The device cannot see any of it, so it reports `done` when the film is jammed, has stalled between
  the sections or has left them both (SPEC §8). `film_offset_mm()` is the hook for a simulated
  camera.

Time comes from an injected `Clock`. With a `VirtualClock` a test can drive the simulator directly
(`request()`, `advance()`, `run()`, `drain_events()`, no threads), or `serve()` it on a transport
(`SimRobolobster.loopback()` for an in-process device): a reader thread answers requests and a
motion thread waits for the next deadline through the same clock, so `VirtualClock(autojump=...)`
sees the simulator's deadlines too.

`moved_mm` and `pos_mm` are rounded to whole drive steps of the first section (SPEC §5.2), so at the
built-in calibration of 102.2 steps per mm a 38 mm move reports 38.004.

`inject(kind, **params)` scripts the faults of FAULTS (Autolobster §2.3); `clear()` removes them. The
ones that take `at_mm` fire that many mm of commanded travel into the running motion (or the next one
when none runs); without `at_mm` they fire at once.

`load_film()` puts another strip (or none, `FilmTruth.empty()`) in the device and `power_cycle()`
restarts it fresh with the same film: what the Simulator window and the control port
(`lobster_roll/sim/control.py`) do. A strip's frames need not be evenly spaced: `FilmTruth`'s
`frame_pitches` and `pitch_drift_mm_per_frame` move them (`advance/strip.py`, `frame_centre_mm`).
`camera_options` are the simulated camera's live-view effects (latency, noise, blur, crop; see
`camera/simulated.py`'s `LiveViewEffects`), kept here so a camera looking at this simulator, in process
or through the control port, reads them. `steps` counts the half-steps each section's motor was driven;
`linked`, `active_faults()` and `faults_injected` are what the window and `truth` show of the faults.
"""

from __future__ import annotations

import logging
import math
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import Literal

from lobster_roll import DEVICE_NAME
from lobster_roll.advance.strip import FEED_IN_MM, frame_centre_mm, frame_spacing_mm, frames_on_strip
from lobster_roll.calibration.calib_block import CalibBlock, CalibBlockError
from lobster_roll.device import protocol as p
from lobster_roll.device.clock import Clock, RealClock, VirtualClock
from lobster_roll.device.transport import LoopbackTransport, Transport, TransportError

__all__ = ["FAULTS", "FilmTruth", "SimRobolobster", "TruthSegment"]

log = logging.getLogger("lobster_roll.sim")

FW_VERSION = "0.1.0"
HW = "SIM"
SERIAL = "51D000000001"
CAPS = ("status", "move", "raw", "advance", "stop", "estop", "reset", "tension", "zero", "config", "ping")
LIMITS = p.Limits(max_move_mm=250, max_speed_mm_s=9, max_tension_mm=2, pitch_mm=(10, 120))
RAW_CAP_MM = 10.0  # SPEC §5.3
KEEPALIVE_LAPSE_S = 1.5  # SPEC §9
# The simulator's own scheduling lag. When its keep-alive check wakes this much later than due, the
# whole process was stalled (swap, a GIL-holding call): the host's pings may be waiting unread on the
# link. Silence is then measured from the moment it can read again, after READ_GRACE_S for the reader
# to drain them. A real Robolobster has its own processor and never shares the host's stalls. A host
# that really goes silent still trips the 1.5 s rule exactly (VirtualClock tests have no lag).
LATE_TOLERANCE_S = 0.1
READ_GRACE_S = 0.2
TIME_LIMIT_FACTOR = 1.5  # a motion must end within its profile time x 1.5 + 1 s (SPEC §9)
TIME_LIMIT_EXTRA_S = 1.0

STEPS_PER_MM = 102.2  # half-steps per mm of film at the built-in calibration (LH-AIO §3, est.)
DEFAULT_MM_PER_STEP = 1 / STEPS_PER_MM
SECTION_X = (-101.5, 101.5)  # the two transport sections, mm from the gate centre (203.0 mm apart)
CHUNK_MM = 0.05  # film truth is integrated in steps of at most this much commanded travel

# The faults `inject` takes. There is no e-stop button on the hardware (e-stop is a host command only),
# so there is no button fault.
FAULTS = (
    "disconnect",
    "reset",
    "jam",
    "slip",
    "stall",
    "timeout",
    "slow",
    "garbage",
    "long_line",
    "busy",
    "film_end",
)
TRIGGERED = ("disconnect", "reset", "jam", "film_end")  # the faults that take `at_mm`
BOOT_REASONS = ("por", "wdt", "brownout", "sw")
MOTION_CMDS = (p.Move.CMD, p.Advance.CMD, p.Tension.CMD)
GARBAGE = b'{"ev":"done","ref":\xff\xfe not json\n'
LONG_LINE = b'{"ev":"log","level":"info","msg":"' + b"x" * 600 + b'"}\n'  # over the 512-byte cap

DEFAULT_SETTINGS: dict[str, p.ConfigValue] = {
    "pitch_mm": None,
    "cruise_mm_s": 6.0,
    "accel_mm_s2": 20.0,
    "backlash_mm": 0.5,
    "pretension_mm": 0.1,
    "lead_pct": 0.3,
}


# --- Film truth -----------------------------------------------------------------------------------

Holders = Literal["first", "second", "both", "none"]


@dataclass
class TruthSegment:
    """A stretch of motion during which the same sections held the film.

    `film_mm` is how far the film moved; `roller_mm` how far each section's roller surface moved
    (after its gearbox backlash), in the film's direction of travel.
    """

    holders: Holders
    film_mm: float = 0.0
    roller_mm: list[float] = field(default_factory=lambda: [0.0, 0.0])


@dataclass
class FilmTruth:
    """What really happens to the film. Hidden from the protocol; tests and the camera read it.

    Positions are x in mm from the gate centre along the film path (forward is +x); the sections sit
    at `section_x`. The strip is `leader_mm + strip_mm` long, its leading end (the end fed in first,
    on the +x side) carrying the leader, which moves like film but holds no frames.
    """

    strip_mm: float = 228.0  # 6 frames of 35 mm (standard)
    pitch_mm: float = 38.0
    leader_mm: float = 0.0  # the kit's leader is 70 mm (documented)
    leading_edge_mm: float = SECTION_X[0] + FEED_IN_MM  # fed 5 mm into the first section
    # True film mm per step of each section: the built-in calibration off by the roller-diameter
    # uncertainty, +2 % and -2 % by default.
    mm_per_step: tuple[float, float] = (DEFAULT_MM_PER_STEP * 1.02, DEFAULT_MM_PER_STEP * 0.98)
    backlash_mm: tuple[float, float] = (0.5, 0.6)  # each gearbox and coupler has its own play
    slip_rate: float = 0.0  # fraction of every film move lost to slip, 0 ... 1
    follows: Literal["upstream", "downstream"] = "upstream"  # which section the film follows when both hold it
    jammed: bool = False
    lost_steps: list[float] = field(default_factory=lambda: [0.0, 0.0])  # steps each motor will still lose (stall)
    section_x: tuple[float, float] = SECTION_X
    segments: list[TruthSegment] = field(default_factory=list)
    format: str | None = None  # the film format's name (`strategy.PRESETS`) when it was loaded by name
    uncut: bool = False  # a whole roll, not a cut strip
    # Uneven frame spacing: the spacing after each frame (frame 1 to 2 first; `pitch_mm` past the list's
    # end), and the spool drift added per frame (est.), as cameras that space by the take-up spool do.
    frame_pitches: tuple[float, ...] = ()
    pitch_drift_mm_per_frame: float = 0.0

    def __post_init__(self) -> None:
        if self.follows not in ("upstream", "downstream"):
            raise ValueError("follows must be upstream or downstream")
        # Where each motor sits inside its gearbox play: backlash_mm when loaded forward, 0 when loaded
        # in reverse. The film was fed forward, so both start loaded forward.
        self._play = list(self.backlash_mm)

    @classmethod
    def empty(cls, like: FilmTruth | None = None) -> FilmTruth:
        """No film in the device: a strip of no length, which no section holds and which never moves.

        `like` keeps another film truth's rollers (their true mm per step, backlash and slip).
        """
        base = like if like is not None else cls()
        return base.reloaded(strip_mm=0.0, pitch_mm=base.pitch_mm)

    def reloaded(
        self, *, strip_mm: float, pitch_mm: float, leader_mm: float = 0.0, format: str | None = None,
        uncut: bool = False, frame_pitches: tuple[float, ...] = (), pitch_drift_mm_per_frame: float = 0.0,
    ) -> FilmTruth:
        """Another strip fed in at the loading point, on these rollers: the true mm per step, backlash,
        slip and lost steps carry over (they belong to the device), a jam does not (it was the film's),
        nor does the frame spacing (it is the new film's)."""
        return replace(
            self, strip_mm=strip_mm, pitch_mm=pitch_mm, leader_mm=leader_mm, format=format, uncut=uncut,
            frame_pitches=tuple(frame_pitches), pitch_drift_mm_per_frame=pitch_drift_mm_per_frame,
            leading_edge_mm=self.section_x[0] + FEED_IN_MM, jammed=False, lost_steps=list(self.lost_steps),
            segments=[],
        )

    def same_film(self) -> FilmTruth:
        """This strip fed in again at the loading point (a power cycle)."""
        return self.reloaded(strip_mm=self.strip_mm, pitch_mm=self.pitch_mm, leader_mm=self.leader_mm,
                             format=self.format, uncut=self.uncut, frame_pitches=self.frame_pitches,
                             pitch_drift_mm_per_frame=self.pitch_drift_mm_per_frame)

    @property
    def has_film(self) -> bool:
        """False for `empty()`: no film in the device."""
        return self.length_mm > 0

    @property
    def length_mm(self) -> float:
        return self.leader_mm + self.strip_mm

    @property
    def trailing_edge_mm(self) -> float:
        return self.leading_edge_mm - self.length_mm

    def holding(self) -> tuple[int, ...]:
        """The indexes (0: first section, 1: second) of the sections the film is in now."""
        lead, trail = self.leading_edge_mm, self.trailing_edge_mm
        return tuple(i for i, x in enumerate(self.section_x) if trail <= x <= lead)

    def holders(self) -> Holders:
        held = self.holding()
        return "both" if len(held) == 2 else "first" if held == (0,) else "second" if held == (1,) else "none"

    def film_offset_mm(self) -> float:
        """How far along the film, from its leading edge, the gate centre is: the simulated camera's input.

        Negative while the leading edge has not reached the gate. Frame n is centred in the gate when
        this equals `frame_centre_mm(n)`.
        """
        return self.leading_edge_mm

    @property
    def uneven(self) -> bool:
        """Whether the frames are spaced other than every `pitch_mm`."""
        return bool(self.frame_pitches) or bool(self.pitch_drift_mm_per_frame)

    @property
    def frames(self) -> int:
        """How many frames, each with its whole spacing, the strip holds."""
        return frames_on_strip(self.strip_mm, self.pitch_mm, self.frame_pitches, self.pitch_drift_mm_per_frame)

    def spacing_mm(self, k: int) -> float:
        """From frame k's centre to frame k + 1's."""
        return frame_spacing_mm(k, self.pitch_mm, self.frame_pitches, self.pitch_drift_mm_per_frame)

    def frame_centre_mm(self, n: int) -> float:
        """Where frame n (1 = the first frame) is centred, in mm from the leading edge."""
        return self.leader_mm + frame_centre_mm(n, self.pitch_mm, self.frame_pitches, self.pitch_drift_mm_per_frame)

    def frame_offset_mm(self, n: int) -> float:
        """How far frame n's centre sits from the gate centre, in mm along the film; + is further forward
        (as `calibration.check.frame_offset_mm` reads it in live view)."""
        return self.film_offset_mm() - self.frame_centre_mm(n)

    def nearest_frame(self) -> tuple[int, float]:
        """The frame whose centre is nearest the gate centre, and its `frame_offset_mm`."""
        n = min(max(1, round(self.frame_at_gate())), max(1, self.frames))
        for k in (n - 1, n + 1):  # uneven spacing: the rounded guess can be one off
            if 1 <= k <= max(1, self.frames) and abs(self.frame_offset_mm(k)) < abs(self.frame_offset_mm(n)):
                n = k
        return n, self.frame_offset_mm(n)

    def in_gate(self) -> bool:
        """Whether there is film (or leader) in the gate at all; False shows the camera an empty gate."""
        return self.trailing_edge_mm <= 0.0 <= self.leading_edge_mm

    def run_out(self) -> None:
        """The end of the film: the strip's tail leaves the second section, so no section holds it and the
        gate is empty. Later moves turn the rollers but move nothing."""
        self.leading_edge_mm = max(self.leading_edge_mm, self.section_x[1] + self.length_mm + 1.0)

    def frame_at_gate(self) -> float:
        """The frame number centred in the gate now; 1.5 is half-way between frames 1 and 2."""
        if not self.uneven:
            return (self.film_offset_mm() - self.leader_mm) / self.pitch_mm + 0.5
        offset, n = self.film_offset_mm(), 1
        while self.frame_centre_mm(n + 1) <= offset and n < self.frames + 1:
            n += 1
        return n + (offset - self.frame_centre_mm(n)) / self.spacing_mm(n)

    def drive(self, steps: tuple[float, float], direction: int) -> float:
        """Turn each section's motor by `steps` (signed) while the film travels in `direction`.

        Returns how far the film moved. A stalled motor first loses its `lost_steps`; each motor then
        takes up its gearbox play; the film moves only while a section holds it, following the one
        `follows` names when both do.
        """
        roller = [0.0, 0.0]
        for i in (0, 1):
            turned = steps[i]
            if self.lost_steps[i] > 0 and turned:
                lost = min(self.lost_steps[i], abs(turned))
                self.lost_steps[i] -= lost
                turned -= math.copysign(lost, turned)
            play = self._play[i] + turned * self.mm_per_step[i]
            if play > self.backlash_mm[i]:
                roller[i], play = play - self.backlash_mm[i], self.backlash_mm[i]
            elif play < 0:
                roller[i], play = play, 0.0
            self._play[i] = play
        held = self.holding()
        if self.jammed or not held:
            moved = 0.0
        elif len(held) == 2:
            upstream = 0 if direction > 0 else 1
            moved = roller[upstream if self.follows == "upstream" else 1 - upstream]
        else:
            moved = roller[held[0]]
        moved *= 1.0 - self.slip_rate
        label = self.holders()
        self.leading_edge_mm += moved
        if not self.segments or self.segments[-1].holders != label:
            self.segments.append(TruthSegment(label))
        seg = self.segments[-1]
        seg.film_mm += abs(moved)
        seg.roller_mm[0] += abs(roller[0])
        seg.roller_mm[1] += abs(roller[1])
        return moved

    def loaded(self) -> tuple[int, int]:
        """Which way each gearbox is loaded now: +1 forward, -1 reverse, 0 in the middle of its play."""
        a, b = (1 if pl >= bl else -1 if pl <= 0 else 0 for pl, bl in zip(self._play, self.backlash_mm))
        return a, b


# --- Motion profiles ------------------------------------------------------------------------------


class _Profile:
    """Distance over time as pieces of constant acceleration: (duration, start speed, acceleration)."""

    def __init__(self, pieces: list[tuple[float, float, float]], distance: float):
        self.pieces = [pc for pc in pieces if pc[0] > 0]
        self.distance = distance
        self.duration = sum(pc[0] for pc in self.pieces)

    @classmethod
    def trapezoid(cls, length: float, speed: float, accel: float) -> _Profile:
        if length <= 0:
            return cls([], 0.0)
        if length <= speed * speed / accel:  # no room to reach the cruise speed: a triangle
            t = math.sqrt(length / accel)
            return cls([(t, 0.0, accel), (t, accel * t, -accel)], length)
        ramp = speed / accel
        return cls([(ramp, 0.0, accel), ((length - speed * ramp) / speed, speed, 0.0), (ramp, speed, -accel)], length)

    def at(self, tau: float) -> tuple[float, float]:
        """Distance and speed `tau` seconds into the profile."""
        if tau >= self.duration:
            return self.distance, 0.0
        pos = 0.0
        for dur, v0, acc in self.pieces:
            if tau <= dur:
                return min(self.distance, pos + v0 * tau + 0.5 * acc * tau * tau), v0 + acc * tau
            pos += v0 * dur + 0.5 * acc * dur * dur
            tau -= dur
        return self.distance, 0.0

    def cut(self, tau: float, decel: float | None = None) -> _Profile:
        """This profile up to `tau`, then a ramp down at `decel` (None: stop at once)."""
        tau = max(0.0, min(tau, self.duration))
        pos, speed = self.at(tau)
        pieces: list[tuple[float, float, float]] = []
        left = tau
        for dur, v0, acc in self.pieces:
            if left <= 0:
                break
            pieces.append((min(dur, left), v0, acc))
            left -= dur
        if decel is not None and speed > 0:
            ramp = speed / decel
            pieces.append((ramp, speed, -decel))
            pos += speed * ramp / 2
        return _Profile(pieces, pos)


@dataclass
class _Leg:
    """One run in one direction: a move, its overshoot or forward finish, or a tension."""

    kind: Literal["move", "tension"]
    direction: int  # +1 forward, -1 reverse
    profile: _Profile
    t0: float
    lead: float = 1.0  # the downstream section runs this many times the upstream's travel
    early_mm: float = 0.0  # ... plus this much, taken at the start

    @property
    def end(self) -> float:
        return self.t0 + self.profile.duration

    def progress(self, t: float) -> float:
        return self.profile.at(t - self.t0)[0] if t > self.t0 else 0.0

    def downstream_mm(self, u: float) -> float:
        return u * self.lead + min(u, self.early_mm)


@dataclass
class _Motion:
    ref: int
    cmd: str
    legs: list[_Leg]
    accel: float
    start_pos: float
    moved_mm: float  # the net move promised in the reply
    limit_at: float
    leg_i: int = 0
    u_done: float = 0.0  # progress of legs[leg_i] already applied to the film truth
    stop_reason: str | None = None  # set by a ramped stop: "stop" or "host_timeout"

    @property
    def end(self) -> float:
        return self.legs[-1].end

    def net_mm(self, t: float) -> float:
        return sum(leg.direction * leg.progress(t) for leg in self.legs if leg.kind == "move")

    def travel_mm(self, t: float) -> float:
        """Commanded travel so far, every leg counted forward: rises from 0 over the whole motion."""
        return sum(leg.progress(t) for leg in self.legs)

    def time_at(self, mm: float) -> float | None:
        """When `travel_mm` reaches `mm`, or None when the motion ends before it does."""
        lo, hi = self.legs[0].t0, self.end
        if self.travel_mm(hi) < mm:
            return None
        for _ in range(60):
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if self.travel_mm(mid) < mm else (lo, mid)
        return hi


@dataclass
class _Armed:
    """A fault waiting to fire `at_mm` into a motion: the one with `ref`, or the next one (None)."""

    kind: str
    at_mm: float
    params: dict[str, object]
    ref: int | None = None


# --- The simulator --------------------------------------------------------------------------------


class SimRobolobster:
    """A simulated Robolobster. See the module doc; `film` is the hidden film truth."""

    time_limit_factor = TIME_LIMIT_FACTOR
    time_limit_extra_s = TIME_LIMIT_EXTRA_S

    def __init__(
        self,
        clock: Clock | None = None,
        film: FilmTruth | None = None,
        *,
        pinmap_verified: bool = True,
        serial: str = SERIAL,
        fw: str = FW_VERSION,
        hw: str = HW,
    ):
        self.clock: Clock = clock if clock is not None else RealClock()
        # Tolerate our own scheduling lag on real time only; a VirtualClock never lags (tests may set it).
        self.late_tolerance_s: float | None = None if isinstance(self.clock, VirtualClock) else LATE_TOLERANCE_S
        self.film = film if film is not None else FilmTruth()
        self.pinmap_verified = pinmap_verified
        # The simulated camera's live-view effects (`LiveViewEffects.to_options()`; empty: none). Set by
        # the control port's `load`; a power cycle keeps them (they belong to the camera, not the device).
        self.camera_options: dict[str, object] = {}
        self.serial = serial
        self.fw = fw
        self.hw = hw

        self._lock = threading.RLock()
        self._fresh()

        self.outbox: list[p.Message] = []  # what the device sent while no transport is attached
        self._sink: Callable[[bytes], None] | None = None
        self._link: Transport | None = None
        self._booted = False
        self._closing = threading.Event()
        self._wake = threading.Event()
        self._threads: list[threading.Thread] = []
        self._ticker: threading.Thread | None = None
        self.faults_injected = 0  # faults `inject` took since the simulator was made (a power cycle keeps it)

    def _fresh(self) -> None:
        """The state of a device just switched on: default settings, no calibration, no faults."""
        self.config: dict[str, p.ConfigValue] = dict(DEFAULT_SETTINGS)
        self._calib = CalibBlock.estimate()
        self.config["calib"] = self._calib.encode()
        self.calibrated = False

        self._boot_at = self.clock.now()
        self.state = p.State.IDLE
        self.fault: p.ErrorCode | None = None
        self._pos = 0.0
        self.zeroed = False
        self._loaded = [1, 1]  # the direction the device last drove each section (it assumes the film was fed forward)
        self._motion: _Motion | None = None
        self._last_rx = self._boot_at
        self._resumed_at = -math.inf  # when a late keep-alive check last found the process stalled
        self.steps = [0.0, 0.0]  # half-steps each section's motor has been driven, signed (forward +)

        # Injected faults (inject / clear)
        self._armed: list[_Armed] = []
        self._ignored: set[str] = set()  # timeout: commands never answered
        self._busy_left: int | None = 0  # busy: motion commands still to refuse (None: all)
        self._delay_s = 0.0  # slow: every line out waits this long
        self._delayed: list[tuple[float, bytes]] = []  # (send at, line), in order

    def __repr__(self) -> str:
        return f"SimRobolobster(state={self.state}, pos_mm={self.pos_mm}, film={self.film.holders()})"

    # --- What tests read ------------------------------------------------------------------------

    @property
    def coils_energised(self) -> bool:
        """The drive is energised only in MOVING and STOPPING (SPEC §9)."""
        return self.state in (p.State.MOVING, p.State.STOPPING)

    @property
    def pos_mm(self) -> float:
        """The commanded position (SPEC §8), mid-motion included."""
        with self._lock:
            m = self._motion
            if m is None:
                return self._pos
            return self._round_steps(m.start_pos + m.net_mm(self.clock.now()))

    @property
    def motion_direction(self) -> int | None:
        """The direction the drive is turning now (+1, -1), or None when no motion runs."""
        with self._lock:
            self._tick()
            m = self._motion
            return None if m is None or not m.legs else m.legs[m.leg_i].direction

    @property
    def loaded(self) -> tuple[int, int]:
        """The direction the device last drove each section in, i.e. how it thinks the drive train is loaded."""
        return self._loaded[0], self._loaded[1]

    @property
    def linked(self) -> bool:
        """Whether a host is connected (a `disconnect` fault or a hang-up ends it, `serve` starts it)."""
        return self._link is not None

    def active_faults(self) -> dict[str, object]:
        """The injected faults still in force, by kind (empty: none): armed ones waiting for their `at_mm`,
        a jam, the slip rate, the steps a stall will still lose, the commands `timeout` ignores, the
        `slow` delay and the motion commands `busy` still refuses. One-shot faults that already
        happened (disconnect, reset, film end, garbage, long line) are not listed."""
        with self._lock:
            out: dict[str, object] = {}
            if self._armed:
                out["armed"] = [{"kind": a.kind, "at_mm": a.at_mm} for a in self._armed]
            if self.film.jammed:
                out["jam"] = True
            if self.film.slip_rate:
                out["slip_rate"] = self.film.slip_rate
            if any(self.film.lost_steps):
                out["stall_steps"] = [round(n) for n in self.film.lost_steps]
            if self._ignored:
                out["timeout"] = sorted(self._ignored)
            if self._delay_s:
                out["slow_ms"] = round(self._delay_s * 1000)
            if self._busy_left != 0:
                out["busy"] = "all" if self._busy_left is None else self._busy_left
            return out

    def film_offset_mm(self) -> float:
        """The camera hook: see `FilmTruth.film_offset_mm`. Brings the film truth up to the clock first."""
        with self._lock:
            self._tick()
            return self.film.film_offset_mm()

    @contextmanager
    def synced(self) -> Iterator[SimRobolobster]:
        """Hold the simulator still, with the film truth brought up to the clock, to read several
        things from one moment (the control port's `truth`)."""
        with self._lock:
            self._tick()
            yield self

    # --- Film and power (the Simulator window, the control port) ---------------------------------

    def load_film(self, film: FilmTruth) -> None:
        """Take the film out and put `film` in (`FilmTruth.empty()`: none). A running motion goes on
        turning the rollers, now on the new film."""
        with self._lock:
            self._tick()
            self.film = film
            log.info("film loaded: %s", (film.format or f"{film.pitch_mm:g} mm pitch") if film.has_film else "none")
        self._wake.set()

    def power_cycle(self) -> None:
        """Switch the device off and on: a fresh device (default settings, no calibration, position 0,
        faults cleared) with the same film fed in again at the loading point. It sends `boot` "por" on
        the link it has; the rollers' hidden truth (true mm per step, backlash) stays, slip and lost
        steps go."""
        with self._lock:
            self._tick()
            film = self.film.same_film()
            film.slip_rate, film.lost_steps = 0.0, [0.0, 0.0]
            self.film = film
            self._fresh()
            log.info("power cycled")
            self._emit(p.BootEvent(reason="por"))
        self._wake.set()

    # --- Running on a transport -----------------------------------------------------------------

    @classmethod
    def loopback(cls, clock: Clock | None = None, **kwargs) -> tuple[LoopbackTransport, SimRobolobster]:
        """An in-process simulator served on one end of a loopback pair; returns the host's end."""
        host, dev = LoopbackTransport.pair("host", "sim")
        sim = cls(clock, **kwargs)
        sim.serve(dev)
        return host, sim

    def serve(self, transport: Transport, *, dtr: bool = True) -> None:
        """Answer requests from `transport` on a reader thread until it closes.

        The first `serve` sends `boot` (`"por"`). When the link hangs up and `dtr` is True (USB, or an
        in-process loopback) the device stops at once as on a DTR drop; with `dtr` False (TCP) it only
        loses the link and the keep-alive stops a running motion (SPEC §9).
        """
        if isinstance(self.clock, VirtualClock) and isinstance(transport, LoopbackTransport):
            self.clock.add_busy_check(transport.link_pending)  # autojump never skips past an unread line
        with self._lock:
            self._sink = transport.write_line
            self._link = transport
            if not self._booted:
                self._booted = True
                self._emit(p.BootEvent(reason="por"))
            if self._ticker is None:
                self._ticker = threading.Thread(target=self._tick_loop, name="sim-motion", daemon=True)
                self._ticker.start()
        reader = threading.Thread(target=self._read_loop, args=(transport, dtr), name="sim-reader", daemon=True)
        self._threads.append(reader)
        reader.start()

    def close(self) -> None:
        """Stop the simulator's threads."""
        self._closing.set()
        self._wake.set()
        for t in [*self._threads, *([self._ticker] if self._ticker else [])]:
            if t is not threading.current_thread():
                t.join(1.0)

    def _read_loop(self, transport: Transport, dtr: bool) -> None:
        while not self._closing.is_set():
            try:
                line = transport.read_line(0.05)
            except TransportError:
                self._hung_up(transport, dtr)
                return
            if line is not None:
                self.handle_line(line)

    def _hung_up(self, transport: Transport, dtr: bool) -> None:
        with self._lock:
            if self._link is not None and self._link is not transport:
                return  # an old link, already replaced by a new `serve`: the device is in use again
            self._sink = None
            self._link = None
            if dtr and self._motion is not None:
                self._tick()
                self._halt(self.clock.now(), "disconnect", p.State.IDLE)
            self.outbox.clear()  # nobody is listening
        log.info("the host hung up%s", "" if dtr else " (no DTR: the keep-alive guards the motion)")

    def _tick_loop(self) -> None:
        while not self._closing.is_set():
            self._wake.clear()
            with self._lock:
                self._tick()
                due = self._next_due()
                wait = None if due is None else max(0.0, due[0] - self.clock.now())
            self.clock.wait(self._wake, wait)

    # --- Driving it directly (tests) ------------------------------------------------------------

    def request(self, req: p.Request) -> p.Reply:
        """Handle one request as if it arrived now; return the reply. Events go to `outbox`."""
        with self._lock:
            if self._sink is not None:
                raise RuntimeError("the simulator is serving a transport; talk to it through that")
            self.handle_line(p.encode(req))
            reply = next(m for m in self.outbox if getattr(m, "id", None) == req.id)
            self.outbox.remove(reply)
            return reply  # type: ignore[return-value]  # only replies carry an id

    def drain_events(self) -> list[p.Message]:
        """Everything sent to `outbox` since the last drain (events, and replies `request` did not take)."""
        with self._lock:
            out, self.outbox = self.outbox, []
            return out

    def advance(self, seconds: float, keepalive: bool = True, step_s: float = 0.25) -> None:
        """Move a VirtualClock on by `seconds`, handling everything that falls due on the way.

        With `keepalive` the host is treated as sending a line every `step_s`, as the client does.
        """
        clock = self.clock
        if not isinstance(clock, VirtualClock):
            raise TypeError("advance() needs a VirtualClock")
        end = clock.now() + seconds
        while True:
            now = clock.now()
            clock.advance_to(min(end, now + step_s))
            with self._lock:
                if keepalive:
                    self._tick()
                    self._last_rx = clock.now()
                self._tick()
            if clock.now() >= end:
                return

    def run(self, keepalive: bool = True, limit_s: float = 600.0) -> None:
        """`advance` until the running motion has ended."""
        clock = self.clock
        assert isinstance(clock, VirtualClock), "run() needs a VirtualClock"
        start = clock.now()
        while self._motion is not None:
            if clock.now() - start > limit_s:
                raise TimeoutError("the motion did not end")
            self.advance(min(0.25, max(1e-6, self._motion.end - clock.now())), keepalive)

    # --- Fault injection ------------------------------------------------------------------------

    def inject(self, kind: str, **params: object) -> None:
        """Inject one fault of FAULTS (Autolobster §2.3):

        - `disconnect(at_mm=None)`: the cable is pulled. The link closes (the host's next read or write
          raises) and a running motion stops at once, as on a DTR drop. `serve` again to reconnect.
        - `reset(reason="wdt", at_mm=None)`: the device restarts and sends `boot`. A running motion
          ends without `done` or `stopped`; position, `zeroed` and the e-stop or fault are lost, the
          settings (non-volatile) are kept.
        - `jam(at_mm=None)`: the film stops moving; the device keeps stepping and reports `done`.
          Stays until `clear("jam")`.
        - `slip(rate)`: the film moves `1 - rate` of what the rollers do. `clear("slip")` ends it.
        - `stall(steps, section=None)`: lost steps, as a 28BYJ-48 overrun: the motor of `section`
          (0: first, 1: second, None: both) turns `steps` half-steps less than commanded.
        - `timeout(cmd)`: requests `cmd` are read (they count for the keep-alive) but neither run nor
          answered, until `clear("timeout")`.
        - `slow(ms)`: every line the device sends waits `ms` first, in order, until `clear("slow")`.
        - `garbage(data=GARBAGE)`: these bytes are sent as they are (no "\\n" added).
        - `long_line`: one line over the 512-byte cap is sent.
        - `busy(count=1)`: the next `count` motion commands (None: all, until `clear("busy")`) are
          refused with `BUSY`, as if a motion were running.
        - `film_end(at_mm=None)`: the film runs out: its tail leaves the second section, the gate is
          empty and later moves move nothing, while the device still reports `done`.
        """
        with self._lock:
            self._inject(kind, params)
            self.faults_injected += 1

    def _inject(self, kind: str, params: dict[str, object]) -> None:
        with self._lock:
            self._tick()
            if kind not in FAULTS:
                raise ValueError(f"unknown fault {kind!r}; known: {', '.join(FAULTS)}")
            log.info("fault injected: %s %s", kind, params)
            if kind in TRIGGERED:
                at_mm = params.pop("at_mm", None)
                self._check_params(kind, params, optional=("reason",) if kind == "reset" else ())
                if params.get("reason", "wdt") not in BOOT_REASONS:
                    raise ValueError(f"reset reason must be one of {', '.join(BOOT_REASONS)}")
                if at_mm is not None:
                    if not isinstance(at_mm, int | float) or at_mm < 0:
                        raise ValueError("at_mm must be a number >= 0")
                    m = self._motion
                    armed = _Armed(kind, float(at_mm), params, None if m is None else m.ref)
                    fires_at = None if m is None else m.time_at(armed.at_mm)
                    if fires_at is None or fires_at > self.clock.now():
                        self._armed.append(armed)
                        self._wake.set()
                        return
                self._fire(kind, params, self.clock.now())
            elif kind == "slip":
                self._check_params(kind, params, ("rate",))
                rate = params["rate"]
                if not isinstance(rate, int | float) or not 0 <= rate <= 1:
                    raise ValueError("slip rate must be 0 ... 1")
                self.film.slip_rate = float(rate)
            elif kind == "stall":
                self._check_params(kind, params, ("steps",), ("section",))
                count, section = params["steps"], params.get("section")
                if not isinstance(count, int | float) or count <= 0:
                    raise ValueError("stall steps must be a number > 0")
                if section not in (None, 0, 1):
                    raise ValueError("stall section must be 0, 1 or None")
                for i in (0, 1) if section is None else (section,):
                    self.film.lost_steps[i] += float(count)
            elif kind == "timeout":
                self._check_params(kind, params, ("cmd",))
                cmd = params["cmd"]
                if cmd not in p.REQUEST_TYPES:
                    raise ValueError(f"timeout: unknown command {cmd!r}")
                self._ignored.add(str(cmd))
            elif kind == "slow":
                self._check_params(kind, params, ("ms",))
                ms = params["ms"]
                if not isinstance(ms, int | float) or ms < 0:
                    raise ValueError("slow ms must be a number >= 0")
                self._delay_s = ms / 1000
            elif kind == "busy":
                count = params.pop("count", 1)
                self._check_params(kind, params)
                if count is not None and (not isinstance(count, int) or count < 1):
                    raise ValueError("busy count must be a whole number >= 1, or None")
                self._busy_left = None if count is None else (self._busy_left or 0) + count
            else:  # garbage, long_line
                data = params.pop("data", GARBAGE) if kind == "garbage" else LONG_LINE
                self._check_params(kind, params)
                if not isinstance(data, bytes):
                    raise ValueError("garbage data must be bytes")
                if self._link is None:
                    raise RuntimeError(f"{kind} needs a transport: serve() the simulator first")
                self._send(data, raw=True)

    def clear(self, kind: str | None = None) -> None:
        """Remove injected faults: all of them, or those of one kind. A jam or a slip ends, an armed
        fault no longer fires; a disconnect, reset or film end that already happened stays."""
        with self._lock:
            if kind is not None and kind not in FAULTS:
                raise ValueError(f"unknown fault {kind!r}")
            every = kind is None
            self._armed = [a for a in self._armed if not (every or a.kind == kind)]
            if every or kind == "jam":
                self.film.jammed = False
            if every or kind == "slip":
                self.film.slip_rate = 0.0
            if every or kind == "stall":
                self.film.lost_steps = [0.0, 0.0]
            if every or kind == "timeout":
                self._ignored.clear()
            if every or kind == "slow":
                self._delay_s = 0.0
            if every or kind == "busy":
                self._busy_left = 0
        self._wake.set()

    @staticmethod
    def _check_params(
        kind: str, params: dict[str, object], required: tuple[str, ...] = (), optional: tuple[str, ...] = ()
    ) -> None:
        extra = set(params) - set(required) - set(optional)
        if extra:
            raise TypeError(f"{kind}: unexpected parameter(s) {', '.join(sorted(extra))}")
        missing = [n for n in required if n not in params]
        if missing:
            raise TypeError(f"{kind}: missing parameter(s) {', '.join(missing)}")

    def _fire(self, kind: str, params: dict[str, object], t: float) -> None:
        """A triggered fault happens at `t`. Holds _lock; the motion is synced up to `t`."""
        log.info("fault %s at %.3f s", kind, t)
        if kind == "disconnect":
            link, self._link, self._sink = self._link, None, None
            self._delayed.clear()
            if self._motion is not None:
                self._halt(t, "disconnect", p.State.IDLE, emit=False)
            if link is not None:
                try:
                    link.close()
                except Exception as e:  # a socket may already be gone
                    log.debug("closing the link: %s", e)
        elif kind == "reset":
            self._reboot(t, str(params.get("reason", "wdt")))
        elif kind == "jam":
            self.film.jammed = True
        else:  # film_end
            self.film.run_out()

    def _reboot(self, t: float, reason: str) -> None:
        """Restart: RAM is lost, the settings in non-volatile storage are kept."""
        m = self._motion
        if m is not None:
            self._sync(t)
            self._motion = None
            self._drop_armed(m.ref)
        self._delayed.clear()  # the output buffer goes with the restart
        self.state = p.State.IDLE
        self.fault = None
        self._pos = 0.0
        self.zeroed = False
        self._loaded = [1, 1]
        self._boot_at = self._last_rx = t
        log.info("restarted (%s)", reason)
        self._emit(p.BootEvent(reason=reason))

    def _drop_armed(self, ref: int) -> None:
        for a in [a for a in self._armed if a.ref == ref]:
            log.info("fault %s at %g mm did not fire: motion %d ended first", a.kind, a.at_mm, ref)
            self._armed.remove(a)

    # --- Requests -------------------------------------------------------------------------------

    def handle_line(self, line: bytes) -> None:
        """One line from the host. Any line, an empty one too, counts for the keep-alive (SPEC §9)."""
        with self._lock:
            self._tick()
            self._last_rx = self.clock.now()
            if line.strip() == b"":
                return
            after: list[p.Message] = []
            try:
                req = p.decode_request(line)
            except p.ProtocolError as e:
                reply: p.Reply = e.reply()
            else:
                if req.CMD in self._ignored:
                    log.info("fault timeout: %s %s not answered", req.CMD, req.id)
                    self._tick()
                    return
                reply = self._dispatch(req, after)
            self._emit(reply)
            for msg in after:
                self._emit(msg)
            self._tick()
        self._wake.set()

    def _dispatch(self, req: p.Request, after: list[p.Message]) -> p.Reply:
        match req:
            case p.Hello():
                return self._hello(req)
            case p.Status():
                return self._status(req)
            case p.Move():
                return self._move(req, after)
            case p.Advance():
                return self._advance(req, after)
            case p.Tension():
                return self._tension(req, after)
            case p.Stop():
                return self._stop(req)
            case p.Estop():
                return self._estop(req, after)
            case p.Reset():
                return self._reset(req)
            case p.Zero():
                return self._zero(req)
            case p.ConfigGet():
                return p.ConfigReply(id=req.id, key=req.key, value=self.config[req.key])
            case p.ConfigSet():
                return self._config_set(req)
            case p.Ping():
                return p.PingReply(id=req.id)
        raise AssertionError(f"unhandled {req!r}")  # decode_request returns only the types above

    def _hello(self, req: p.Hello) -> p.Reply:
        if p.parse_proto(req.proto)[0] != p.PROTOCOL_VERSION[0]:
            return p.ErrorReply(
                id=req.id, err=p.ErrorCode.PROTO_VERSION, msg=f"device speaks {p.PROTOCOL}", proto=p.PROTOCOL
            )
        log.debug("hello from %s (protocol %s)", req.client, req.proto)
        caps = CAPS if self.pinmap_verified else (*CAPS, "unverified")
        return p.HelloReply(
            id=req.id,
            device=DEVICE_NAME,
            fw=self.fw,
            proto=p.PROTOCOL,
            hw=self.hw,
            serial=self.serial,
            caps=caps,
            calibrated=self.calibrated,
            limits=LIMITS,
        )

    def _status(self, req: p.Status) -> p.Reply:
        return p.StatusReply(
            id=req.id,
            state=self.state,
            pos_mm=self.pos_mm,
            zeroed=self.zeroed,
            drive="on" if self.coils_energised else "off",
            fault=self.fault,
            calibrated=self.calibrated,
            uptime_ms=int((self.clock.now() - self._boot_at) * 1000),
        )

    def _motion_refused(self, req_id: int) -> p.ErrorReply | None:
        """The state checks every motion command shares, in SPEC §7's order."""
        if not self.pinmap_verified:
            return _error(req_id, p.ErrorCode.NOT_CONFIGURED, "the transport wiring is not verified")
        refused = self._state_refused(req_id)
        if refused is None and self._busy_left != 0:
            if self._busy_left is not None:
                self._busy_left -= 1
            return _error(req_id, p.ErrorCode.BUSY, "a move is running (injected)")
        return refused

    def _state_refused(self, req_id: int) -> p.ErrorReply | None:
        if self.state == p.State.ESTOP:
            return _error(req_id, p.ErrorCode.ESTOP, "e-stop is latched; send reset")
        if self.state == p.State.FAULT:
            return _error(req_id, p.ErrorCode.FAULT, f"in fault {self.fault}; send reset")
        if self.state in (p.State.MOVING, p.State.STOPPING):
            return _error(req_id, p.ErrorCode.BUSY, "a move is running")
        return None

    def _speed(self, requested: float | None) -> float:
        cruise = self.config["cruise_mm_s"]
        assert isinstance(cruise, float)
        return min(requested if requested is not None else cruise, LIMITS.max_speed_mm_s)

    def _move(self, req: p.Move, after: list[p.Message]) -> p.Reply:
        refused = self._motion_refused(req.id)
        if refused is not None:
            return refused
        if abs(req.mm) > LIMITS.max_move_mm:
            return _error(req.id, p.ErrorCode.LIMIT, f"|mm| {req.mm:g} is above max_move_mm {LIMITS.max_move_mm:g}")
        if req.raw and abs(req.mm) > RAW_CAP_MM:
            return _error(req.id, p.ErrorCode.LIMIT, f"a raw move is limited to {RAW_CAP_MM:g} mm")
        return self._start(req.id, "move", req.mm, self._speed(req.speed_mm_s), bool(req.raw), after)

    def _advance(self, req: p.Advance, after: list[p.Message]) -> p.Reply:
        refused = self._motion_refused(req.id)
        if refused is not None:
            return refused
        frames = 1 if req.frames is None else req.frames
        pitch = self.config["pitch_mm"]
        if pitch is not None:
            assert isinstance(pitch, float)
            if frames * pitch > LIMITS.max_move_mm:
                msg = f"{frames} frames of {pitch:g} mm is above max_move_mm {LIMITS.max_move_mm:g}"
                return _error(req.id, p.ErrorCode.LIMIT, msg)
            return self._start(req.id, "advance", frames * pitch, self._speed(None), False, after)
        return _error(req.id, p.ErrorCode.NOT_CONFIGURED, "pitch_mm is not set")

    def _tension(self, req: p.Tension, after: list[p.Message]) -> p.Reply:
        refused = self._motion_refused(req.id)
        if refused is not None:
            return refused
        mm = req.mm if req.mm is not None else self.config["pretension_mm"]
        assert isinstance(mm, float)
        if mm > LIMITS.max_tension_mm:
            return _error(
                req.id, p.ErrorCode.LIMIT, f"tension mm {mm:g} is above max_tension_mm {LIMITS.max_tension_mm:g}"
            )
        now = self.clock.now()
        accel = self._setting("accel_mm_s2")
        legs = []
        if mm > 0:
            # The downstream section (forward: the second) turns forward by mm; the upstream holds still.
            legs.append(_Leg("tension", +1, _Profile.trapezoid(mm, self._speed(None), accel), now))
        return self._begin(req.id, "tension", legs, accel, 0.0, after)

    def _start(self, ref: int, cmd: str, mm: float, speed: float, raw: bool, after: list[p.Message]) -> p.Reply:
        """Plan a film move of `mm` and start it."""
        mm = self._round_steps(mm)
        accel = self._setting("accel_mm_s2")
        backlash = self._setting("backlash_mm")
        pretension = self._setting("pretension_mm")
        lead = 1.0 + self._setting("lead_pct") / 100.0
        loaded = list(self._loaded)
        legs: list[_Leg] = []
        t = self.clock.now()

        def leg(direction: int, length: float) -> None:
            nonlocal t
            down = 1 if direction > 0 else 0  # the section pulling the film in this direction
            if raw:
                run = _Leg("move", direction, _Profile.trapezoid(length, speed, accel), t)
            else:
                early = pretension if loaded[down] == direction else backlash
                run = _Leg("move", direction, _Profile.trapezoid(length, speed, accel), t, lead, early)
            legs.append(run)
            loaded[0] = loaded[1] = direction
            t = run.end

        if mm > 0 or (mm < 0 and raw):
            leg(1 if mm > 0 else -1, abs(mm))
        elif mm < 0:
            overshoot = max(2 * backlash, 1.0)
            leg(-1, abs(mm) + overshoot)
            leg(+1, overshoot)  # the forward finish
        return self._begin(ref, cmd, legs, accel, mm, after)

    def _begin(
        self, ref: int, cmd: str, legs: list[_Leg], accel: float, moved: float, after: list[p.Message]
    ) -> p.Reply:
        duration = sum(leg.profile.duration for leg in legs)
        reply = p.MotionReply(id=ref, state=p.State.MOVING, eta_ms=round(duration * 1000), moved_mm=moved)
        if not legs:  # nothing to do: done at once (SPEC §5.2)
            after.append(p.DoneEvent(ref=ref, moved_mm=moved, pos_mm=self._pos))
            return reply
        now = self.clock.now()
        self._motion = _Motion(
            ref=ref,
            cmd=cmd,
            legs=legs,
            accel=accel,
            start_pos=self._pos,
            moved_mm=moved,
            limit_at=now + duration * self.time_limit_factor + self.time_limit_extra_s,
        )
        self.state = p.State.MOVING
        for a in self._armed:
            if a.ref is None:
                a.ref = ref
        log.debug("%s %d: %s mm, %d leg(s), eta %d ms", cmd, ref, moved, len(legs), reply.eta_ms)
        return reply

    def _stop(self, req: p.Stop) -> p.Reply:
        if self.state == p.State.MOVING:
            self._ramp_down(self.clock.now(), "stop")
        return p.StateReply(id=req.id, state=self.state)

    def _estop(self, req: p.Estop, after: list[p.Message]) -> p.Reply:
        now = self.clock.now()
        stopped = self._halt(now, "estop", p.State.ESTOP, emit=False) if self._motion is not None else None
        self.state = p.State.ESTOP
        self.fault = None
        after.append(p.EstopEvent(pos_mm=self._pos))
        if stopped is not None:
            after.append(stopped)
        log.info("e-stop latched at %.3f mm", self._pos)
        return p.StateReply(id=req.id, state=self.state)

    def _reset(self, req: p.Reset) -> p.Reply:
        if self.state in (p.State.MOVING, p.State.STOPPING):
            return _error(req.id, p.ErrorCode.BUSY, "a move is running")
        if self.state in (p.State.ESTOP, p.State.FAULT):
            self.state = p.State.IDLE
            self.fault = None
            self._pos = 0.0
            self.zeroed = False
        return p.ResetReply(id=req.id, state=self.state, pos_mm=self._pos)

    def _zero(self, req: p.Zero) -> p.Reply:
        refused = self._state_refused(req.id)
        if refused is not None:
            return refused
        self._pos = 0.0
        self.zeroed = True
        return p.ZeroReply(id=req.id, pos_mm=0.0)

    def _config_set(self, req: p.ConfigSet) -> p.Reply:
        key, value = req.key, req.value
        problem = None
        if key == "pitch_mm" and value is not None:
            assert isinstance(value, float)
            lo, hi = LIMITS.pitch_mm
            if not lo <= value <= hi:
                problem = f"pitch_mm must be {lo:g} to {hi:g}"
        elif key == "cruise_mm_s" and isinstance(value, float) and value > LIMITS.max_speed_mm_s:
            problem = f"cruise_mm_s must be at most {LIMITS.max_speed_mm_s:g}"
        elif key == "pretension_mm" and isinstance(value, float) and value > LIMITS.max_tension_mm:
            problem = f"pretension_mm must be at most {LIMITS.max_tension_mm:g}"
        calib = None
        if key == "calib":
            assert isinstance(value, str)
            try:
                calib = CalibBlock.decode(value)
            except CalibBlockError as e:
                problem = f"calib block not readable: {e}"
        if problem is not None:
            return _error(req.id, p.ErrorCode.BAD_ARG, problem)
        if self.state in (p.State.MOVING, p.State.STOPPING):
            return _error(req.id, p.ErrorCode.BUSY, "a move is running")
        self.config[key] = value
        if calib is not None:
            self._calib = calib
            self.calibrated = True
            self.config["backlash_mm"] = calib.backlash_mm  # the measured backlash (protocol/CALIB.md)
        return p.ConfigReply(id=req.id, key=key, value=value)

    def _setting(self, key: str) -> float:
        value = self.config[key]
        assert isinstance(value, float)
        return value

    def _round_steps(self, mm: float) -> float:
        """`mm` rounded to whole drive steps of the first section, then to 0.001 mm (SPEC §1, §5.2)."""
        step = self._calib.mm_per_step[0]
        return round(round(mm / step) * step, 3) + 0.0  # + 0.0 turns -0.0 into 0.0

    # --- Motion over time -----------------------------------------------------------------------

    def _next_due(self) -> tuple[float, str, _Armed | None] | None:
        """The earliest thing due: the running motion's end, a keep-alive lapse, its time limit or an
        armed fault, or a delayed line to send."""
        due: list[tuple[float, str, _Armed | None]] = []
        m = self._motion
        if m is not None:
            due.append((m.end, "end", None))
            if m.stop_reason != "host_timeout":
                due.append((max(self._last_rx + KEEPALIVE_LAPSE_S, self._resumed_at + READ_GRACE_S), "keepalive", None))
            due.append((m.limit_at, "time_limit", None))
            for a in self._armed:
                at = m.time_at(a.at_mm) if a.ref == m.ref else None
                if at is not None:
                    due.append((at, "fault", a))
        if self._delayed:
            due.append((self._delayed[0][0], "send", None))
        return min(due, key=lambda d: d[0]) if due else None

    def _tick(self) -> None:
        """Handle everything due by now, in time order, and bring the film truth up to now."""
        now = self.clock.now()
        while True:
            due = self._next_due()
            if due is None or due[0] > now:
                break
            at, what, armed = due
            if what == "end":
                self._finish(at)
            elif what == "keepalive":
                if self.late_tolerance_s is not None and now - at > self.late_tolerance_s:
                    # Woken late: our own stall, not the host's silence. Let the reader drain the link.
                    log.info("keep-alive check %.2f s late: waiting %.1f s for queued host lines", now - at, READ_GRACE_S)
                    self._resumed_at = now
                    continue
                log.warning("no line from the host for %.1f s during a motion", KEEPALIVE_LAPSE_S)
                self._sync(at)
                self._ramp_down(at, "host_timeout")
            elif what == "time_limit":
                self._halt(at, "timeout", p.State.FAULT, fault=p.ErrorCode.TIMEOUT)
            elif what == "fault":
                assert armed is not None
                self._armed.remove(armed)
                self._sync(at)
                self._fire(armed.kind, armed.params, at)
            else:
                _, line = self._delayed.pop(0)
                self._write(line, raw=True)
        self._sync(now)

    def _sync(self, t: float) -> None:
        """Apply the motion up to time `t` to the film truth."""
        m = self._motion
        if m is None:
            return
        while True:
            leg = m.legs[m.leg_i]
            u = leg.progress(t)
            if u > m.u_done:
                self._drive(leg, m.u_done, u)
                m.u_done = u
            if t >= leg.end and m.leg_i + 1 < len(m.legs):
                m.leg_i += 1
                m.u_done = 0.0
                continue
            return

    def _drive(self, leg: _Leg, u0: float, u1: float) -> None:
        """Turn the motors for commanded progress u0 -> u1 of `leg`, in small chunks."""
        mps_a, mps_b = self._calib.mm_per_step
        down = 1 if leg.direction > 0 else 0
        u = u0
        while u < u1:
            nu = min(u1, u + CHUNK_MM)
            travel = [0.0, 0.0]
            if leg.kind == "tension":
                travel[down] = nu - u
            else:
                travel[1 - down] = nu - u
                travel[down] = leg.downstream_mm(nu) - leg.downstream_mm(u)
            steps = (leg.direction * travel[0] / mps_a, leg.direction * travel[1] * self._calib.trim / mps_b)
            self.steps[0] += steps[0]
            self.steps[1] += steps[1]
            self.film.drive(steps, leg.direction)
            u = nu

    def _cut(self, t: float, decel: float | None) -> None:
        """End the running motion's plan at `t`: ramp down at `decel`, or stop at once (None)."""
        m = self._motion
        assert m is not None
        self._sync(t)
        leg = m.legs[m.leg_i]
        leg.profile = leg.profile.cut(t - leg.t0, decel)
        del m.legs[m.leg_i + 1 :]

    def _ramp_down(self, t: float, reason: str) -> None:
        m = self._motion
        if m is None:
            return
        if m.stop_reason is None:
            self._cut(t, m.accel)
        m.stop_reason = reason
        self.state = p.State.STOPPING

    def _record_loaded(self, m: _Motion, t: float) -> None:
        for leg in m.legs:
            if leg.progress(t) > 0:
                if leg.kind == "tension":
                    self._loaded[1 if leg.direction > 0 else 0] = leg.direction
                else:
                    self._loaded = [leg.direction, leg.direction]

    def _finish(self, t: float) -> None:
        """The plan ran out at `t`: done, or the end of a ramped stop."""
        m = self._motion
        assert m is not None
        self._sync(t)
        self._record_loaded(m, t)
        self._motion = None
        self._drop_armed(m.ref)
        reason = m.stop_reason
        moved = m.moved_mm if reason is None else self._round_steps(m.net_mm(t))
        self._pos = self._round_steps(m.start_pos + moved)
        if reason is None:
            self.state = p.State.IDLE
            self._emit(p.DoneEvent(ref=m.ref, moved_mm=moved, pos_mm=self._pos))
            return
        self._emit(p.StoppedEvent(ref=m.ref, moved_mm=moved, pos_mm=self._pos, reason=reason))
        if reason == "host_timeout":
            self.state = p.State.FAULT
            self.fault = p.ErrorCode.HOST_TIMEOUT
            self._emit(p.FaultEvent(code=p.ErrorCode.HOST_TIMEOUT, msg="no line from the host during a motion"))
        else:
            self.state = p.State.IDLE

    def _halt(
        self, t: float, reason: str, state: p.State, *, fault: p.ErrorCode | None = None, emit: bool = True
    ) -> p.StoppedEvent:
        """Stop the running motion at once (no ramp): e-stop, disconnect, time limit."""
        m = self._motion
        assert m is not None
        self._cut(t, None)
        self._record_loaded(m, t)
        self._motion = None
        self._drop_armed(m.ref)
        moved = self._round_steps(m.net_mm(t))
        self._pos = self._round_steps(m.start_pos + moved)
        self.state = state
        self.fault = fault
        stopped = p.StoppedEvent(ref=m.ref, moved_mm=moved, pos_mm=self._pos, reason=reason)
        if emit:
            self._emit(stopped)
            if fault is not None:
                self._emit(p.FaultEvent(code=fault, msg=f"motion stopped: {reason}"))
        log.info("%s %d stopped at once (%s) at %.3f mm", m.cmd, m.ref, reason, self._pos)
        return stopped

    # --- Output ---------------------------------------------------------------------------------

    def _emit(self, msg: p.Message) -> None:
        if self._sink is None:
            self.outbox.append(msg)
            return
        self._send(p.encode(msg))

    def _send(self, line: bytes, raw: bool = False) -> None:
        """Send a line now, or after the `slow` delay (in order). `raw`: the bytes as they are."""
        if self._delay_s > 0 or self._delayed:
            self._delayed.append((self.clock.now() + self._delay_s, line if raw else line.rstrip(b"\n") + b"\n"))
            self._wake.set()
            return
        self._write(line, raw)

    def _write(self, line: bytes, raw: bool) -> None:
        link, sink = self._link, self._sink
        if sink is None or link is None:
            log.debug("not sent (no link): %r", line[:120])
            return
        try:
            write_raw = getattr(link, "write_raw", None) if raw else None
            (write_raw or sink)(line)
        except TransportError as e:
            log.debug("not sent (%s): %r", e, line[:120])


def _error(req_id: int, code: p.ErrorCode, msg: str) -> p.ErrorReply:
    return p.ErrorReply(id=req_id, err=code, msg=msg)
