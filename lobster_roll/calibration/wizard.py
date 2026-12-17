"""The calibration wizard's logic: `CalibrationWizard`, a pure state machine (no Qt, no device).

The wizard measures film-level results only: the user (or, later, live view) reads how far the film
moved and where a mark on it is; the wizard asks the device for ordinary film moves and, for the
backlash, raw moves (SPEC §5.3), and solves the values of the `calib` block (protocol/CALIB.md) from
them. It never shows a motor or a nip: its strings say "roller", "first half" and "second half" of
the path.

    wiz = CalibrationWizard(current=CalibBlock.decode(client.get_config("calib")),
                            lead_pct=..., pretension_mm=...)        # the device's own settings
    while wiz.step.key is not StepKey.RESULT:
        for order in wiz.pending_moves:                          # run when the step is entered
            done = client.move_mm(order.mm, raw=order.raw).wait()
            wiz.moved(done.moved_mm)
        wiz.next(**answers)                                      # the step's fields, by key
    client.set_config("calib", wiz.result.encoded); wiz.saved()

Each section is measured on its own: while both hold the strip the film follows whichever does not
slip, so a move through both cannot give a per-section value. The steps:

- `STRIP`: the strip length. Under 228 mm (a 6-frame 35 mm strip) is refused; a leader is never
  used, because a strip shorter than the 203 mm between the sections cannot cross between them.
  From 400 mm (an uncut length) `CHECK_OFFER` offers the optional run through both sections.
- `FEED`: the leading edge to the crosshair. Only the first section holds the strip.
- **First half**: `FIRST_MARK` (a 3 mm move takes up the roller's play, then the user marks the
  film), `FIRST_DISTANCE` (a nominal 80 mm move, measured; the edge ends about 83 mm past the gate,
  short of the second roller at 101.5 mm), then the backlash: `FIRST_LOAD` (+5 mm, normal, so the
  gears are loaded forward; position A), `FIRST_BACK` (-5 mm raw; B), `FIRST_RETURN` (+5 mm raw; C).
- `BOTH_MARK`, `BOTH_DISTANCE`: the leading edge 5 mm past the second roller, then a measured
  80 mm with both sections holding the strip. Nothing is solved from it. It runs when the user asked
  for the check, and also, without the check's report, when the strip is too long to place for the
  second half without it (below).
- **Second half**: `SECOND_MARK` moves on until the tail has left the first section (the leading
  edge more than strip length - 101.5 mm past the gate, plus a margin), then the same four steps.
- `RESULT`: the solved block and a plain summary; `saved()` once it is written -> `DONE`.

Placing the strip for the second half. While both sections hold the strip the film follows either,
so a move there is known only to +-4.5 % (est.) until it has been measured. The margin past the first
roller grows with that uncertainty, and the tail must still be short of the gate after the second
half's 85 mm of moves (up to about 87 mm of film), so the film stays under the crosshair. That holds
up to about 297 mm of strip (`needs_both_run`); a longer strip gets the measured run through both
sections first, which brings the uncertainty down to 0.5 % (est.). That run needs a strip of about
292 mm or more (both sections must still hold it at its end), so every length is covered.

The solving (film mm per mm asked = `ratio`):

- first half: ratio = measured / moved_mm. The first section pulls nothing ahead going forward.
- second half: the section pulling the film runs `lead_pct` ahead and starts `pretension_mm` early
  (SPEC §8), so it turned `moved × (1 + lead_pct/100) + min(moved, pretension_mm)`; ratio = measured
  over that.
- the block: each section's film mm per step is its current one × its ratio (the second divided by
  the current trim, which it absorbs), trim 1.0 (protocol/CALIB.md: with both sections measured on
  their own the trim stays 1). The quotient of the two ratios is reported, not stored.
- backlash, per leg: the film travel the raw move should give (|moved_mm| × ratio) minus how far the
  mark moved, so `5 × ratio - |A - B|` and `5 × ratio - |C - B|`. A reading taken only at the end of
  the back-and-forth gives |C - A| = 0 whatever the backlash, hence one reading per leg. C must match
  A within 0.1 mm (est.); if not, the film slipped and the step repeats (C, with the gears loaded
  forward again, is the new A). The section's value is the mean of its two legs; the block stores
  the larger section's value, never less than 0.1 mm (est.): `backlash_mm` 0 would leave every later
  reverse move with the gears unloaded (decision D9), and the wizard never writes the setting itself.

Nothing reaches the device until `saved()`'s block is written, so Cancel leaves it as it was. Back
is offered only before the film has moved.

The figures marked (est.) are estimates to tune on the bench.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal

from lobster_roll import DEVICE_NAME
from lobster_roll.calibration.calib_block import CalibBlock

__all__ = [
    "BACKLASH_MOVE_MM",
    "CHECK_MIN_STRIP_MM",
    "CHECK_TOLERANCE",
    "MEASURE_MM",
    "MIN_BACKLASH_MM",
    "MIN_STRIP_MM",
    "PERFORATION_PITCH_MM",
    "SLIP_TOLERANCE_MM",
    "CalibResult",
    "CalibrationWizard",
    "Field",
    "MoveOrder",
    "Step",
    "StepKey",
    "WizardError",
    "WizardInputError",
    "leg_backlash",
]

SECTION_X = (-101.5, 101.5)  # the two transport sections, mm from the gate centre (203.0 mm apart, measured)
MIN_STRIP_MM = 228.0  # a 6-frame 35 mm strip: held by both sections for 25 mm of travel
CHECK_MIN_STRIP_MM = 400.0  # an uncut length: long enough to measure with both sections holding it
MEASURE_MM = 80.0  # the nominal measured move (est.)
TAKE_UP_MM = 3.0  # the move that loads the first roller's gears forward before the mark (est., above the backlash)
BACKLASH_MOVE_MM = 5.0  # each leg of the backlash measurement (a raw move is at most 10 mm)
SLIP_TOLERANCE_MM = 0.1  # C must match A within this (est.)
MIN_BACKLASH_MM = 0.1  # the block's backlash_mm is never below this (est.; never 0, decision D9)
MEASURE_TOLERANCE = 0.10  # a measured distance more than 10 % from the move is refused as a misreading
RATIO_SPREAD = 0.02  # each section's film mm per mm asked, before calibration: 1 +- this (est.; LH-AIO: +-1.6 %)
LEAD_SPREAD = 0.005  # what the lead and the pre-tension add to the pulling section's move (est.)
# The tail's room before it reaches the gate: 101.5 mm less the second half's 85 mm of moves at their most.
GATE_ROOM_MM = -SECTION_X[0] - (MEASURE_MM + BACKLASH_MOVE_MM) * (1 + RATIO_SPREAD + LEAD_SPREAD)  # 14.4
BOTH_INTO_MM = 5.0  # where the run through both sections starts: the leading edge this far past the second roller
HANDOVER_MARGIN_MM = 5.0  # the tail this far past the first roller before the second half is measured (est.)
FOLLOW_UNCERTAINTY = 2 * RATIO_SPREAD + LEAD_SPREAD  # 4.5 %: while both hold the strip the film follows either section
MEASURED_UNCERTAINTY = 0.005  # ... or, once the both-sections run has measured it, this
CHECK_TOLERANCE = 0.005  # the both-sections run agrees with a half within 0.5 % (est.)
PERFORATION_PITCH_MM = 4.75  # 35 mm perforations (KS), as camera/simulated.py's PERF_PITCH_MM
DEFAULT_MAX_MOVE_MM = 250.0  # the device's limits.max_move_mm (SPEC §3)

HALVES = ("first", "second")


class StepKey(StrEnum):
    STRIP = "strip"
    CHECK_OFFER = "check_offer"
    FEED = "feed"
    FIRST_MARK = "first_mark"
    FIRST_DISTANCE = "first_distance"
    FIRST_LOAD = "first_load"  # +5 mm normal: position A
    FIRST_BACK = "first_back"  # -5 mm raw: position B
    FIRST_RETURN = "first_return"  # +5 mm raw: position C
    BOTH_MARK = "both_mark"
    BOTH_DISTANCE = "both_distance"
    SECOND_MARK = "second_mark"
    SECOND_DISTANCE = "second_distance"
    SECOND_LOAD = "second_load"
    SECOND_BACK = "second_back"
    SECOND_RETURN = "second_return"
    RESULT = "result"
    DONE = "done"
    CANCELLED = "cancelled"


_SECTION_STEPS = (
    (StepKey.FIRST_MARK, StepKey.FIRST_DISTANCE, StepKey.FIRST_LOAD, StepKey.FIRST_BACK, StepKey.FIRST_RETURN),
    (StepKey.SECOND_MARK, StepKey.SECOND_DISTANCE, StepKey.SECOND_LOAD, StepKey.SECOND_BACK, StepKey.SECOND_RETURN),
)
_BEFORE_MOVING = (StepKey.STRIP, StepKey.CHECK_OFFER, StepKey.FEED)


class WizardError(RuntimeError):
    """A call the wizard cannot take in its current step (a programming error in the caller)."""


class WizardInputError(ValueError):
    """An answer the wizard refuses; the message is for the user, and the step stays where it is."""


@dataclass(frozen=True)
class MoveOrder:
    """A film move the device must make before the step can be answered: `move {mm, raw}`."""

    mm: float
    raw: bool = False


@dataclass(frozen=True)
class Field:
    """One answer a step asks for. `kind` "mm" is a number in mm; "yes_no" a bool."""

    key: str
    label: str
    kind: Literal["mm", "yes_no"] = "mm"
    hint: str = ""


@dataclass(frozen=True)
class Step:
    """What the user sees: a title, the instruction, the answers asked for, and the moves the device
    makes when the step is entered (before the answers). `notice` explains a repeat."""

    key: StepKey
    title: str
    text: str
    fields: tuple[Field, ...] = ()
    moves: tuple[MoveOrder, ...] = ()
    notice: str = ""


@dataclass(frozen=True)
class CalibResult:
    """What the wizard found. `ratio` is film mm per 1 mm asked, before calibration, per half;
    `backlash_mm` per half; `block` what to write with `config.set calib`."""

    block: CalibBlock
    ratio: tuple[float, float]
    backlash_mm: tuple[float, float]
    summary: str
    both_ratio: float | None = None  # the optional run through both sections
    both_ok: bool | None = None

    @property
    def encoded(self) -> str:
        return self.block.encode()

    @property
    def quotient(self) -> float:
        """The second half's ratio over the first's: reported, not stored (the trim stays 1.0)."""
        return self.ratio[1] / self.ratio[0]


def leg_backlash(expected_mm: float, before_mm: float, after_mm: float) -> float:
    """The backlash one leg of the back-and-forth shows: the film travel the move should give, less how
    far the mark moved."""
    return expected_mm - abs(after_mm - before_mm)


@dataclass
class _Section:
    ratio: float | None = None
    readings: dict[str, float] = field(default_factory=dict)  # "a", "b", "c"
    raw_moved: dict[str, float] = field(default_factory=dict)  # "b", "c": the raw moves' moved_mm
    backlash_mm: float | None = None
    repeats: int = 0


class CalibrationWizard:
    """See the module doc. `current` is the block the device holds now (the moves it makes follow it);
    `lead_pct` and `pretension_mm` are its settings of those names; `perforation_mm` the perforation
    pitch to offer for counting (None for film without perforations)."""

    def __init__(
        self,
        current: CalibBlock | None = None,
        *,
        lead_pct: float = 0.3,
        pretension_mm: float = 0.1,
        perforation_mm: float | None = PERFORATION_PITCH_MM,
        max_move_mm: float = DEFAULT_MAX_MOVE_MM,
    ):
        self.current = current if current is not None else CalibBlock.estimate()
        self.lead = 1.0 + lead_pct / 100.0
        self.pretension_mm = pretension_mm
        self.perforation_mm = perforation_mm
        self.max_move_mm = max_move_mm
        self.strip_mm: float | None = None
        self.check = False
        self._key = StepKey.STRIP
        self._sections = (_Section(), _Section())
        self._both_ratio: float | None = None
        self._edge = 0.0  # where the wizard thinks the leading edge is, mm past the gate centre
        self._moves: tuple[MoveOrder, ...] = ()
        self._moved: list[float] = []
        self._notice = ""  # shown on the current step
        self._next_notice = ""  # for the step about to be entered
        self._result: CalibResult | None = None

    # --- What the caller reads ------------------------------------------------------------------

    @property
    def step(self) -> Step:
        return self._build(self._key)

    @property
    def pending_moves(self) -> tuple[MoveOrder, ...]:
        """The moves of this step still to make, in order."""
        return self._moves[len(self._moved) :]

    @property
    def can_back(self) -> bool:
        return self._key in (StepKey.CHECK_OFFER, StepKey.FEED)

    @property
    def result(self) -> CalibResult | None:
        return self._result

    @property
    def finished(self) -> bool:
        return self._key in (StepKey.DONE, StepKey.CANCELLED)

    # --- What the caller does -------------------------------------------------------------------

    def moved(self, moved_mm: float) -> None:
        """The device finished the next pending move with `done` and this `moved_mm`."""
        if not self.pending_moves:
            raise WizardError(f"no move is pending in {self._key}")
        self._moved.append(moved_mm)

    def next(self, **answers: float | bool) -> None:
        """Answer the step (its fields by key) and go on. Raises WizardInputError for an answer it refuses."""
        if self.finished or self._key is StepKey.RESULT:
            raise WizardError(f"next() in {self._key}")
        if self.pending_moves:
            raise WizardError(f"{self._key}: the moves have not been made")
        step = self.step
        for f in step.fields:
            if f.key not in answers:
                raise WizardInputError(f"Enter {f.label.lower()}.")
        handler = getattr(self, f"_answer_{self._key.value}", None)
        nxt = handler(answers) if handler is not None else self._after(self._key)
        self._enter(nxt)

    def back(self) -> None:
        if not self.can_back:
            raise WizardError(f"back() in {self._key}")
        prev = StepKey.STRIP if self._key is StepKey.CHECK_OFFER or not self._offers_check() else StepKey.CHECK_OFFER
        self._enter(prev)

    def cancel(self) -> None:
        self._enter(StepKey.CANCELLED)

    def saved(self) -> None:
        """The result's block has been written with `config.set calib`."""
        if self._key is not StepKey.RESULT:
            raise WizardError(f"saved() in {self._key}")
        self._enter(StepKey.DONE)

    # --- Answers --------------------------------------------------------------------------------

    def _answer_strip(self, answers: dict[str, float | bool]) -> StepKey:
        length = float(answers["strip_mm"])
        if not length >= MIN_STRIP_MM:
            raise WizardInputError(
                f"The strip must be at least {MIN_STRIP_MM:g} mm long, a 6-frame strip of 35 mm film, "
                "so that both rollers hold it in turn. Calibration does not use a leader."
            )
        self.strip_mm = length
        self.check = False
        return StepKey.CHECK_OFFER if self._offers_check() else StepKey.FEED

    def _answer_check_offer(self, answers: dict[str, float | bool]) -> StepKey:
        self.check = bool(answers["check"])
        return StepKey.FEED

    def _answer_first_distance(self, answers: dict[str, float | bool]) -> StepKey:
        return self._distance(0, answers)

    def _answer_second_distance(self, answers: dict[str, float | bool]) -> StepKey:
        return self._distance(1, answers)

    def _answer_both_distance(self, answers: dict[str, float | bool]) -> StepKey:
        measured = self._measured(answers)
        self._both_ratio = measured / sum(self._moved)
        self._edge += measured
        return StepKey.SECOND_MARK

    def _answer_first_load(self, answers: dict[str, float | bool]) -> StepKey:
        return self._reading(0, "a", answers)

    def _answer_second_load(self, answers: dict[str, float | bool]) -> StepKey:
        return self._reading(1, "a", answers)

    def _answer_first_back(self, answers: dict[str, float | bool]) -> StepKey:
        return self._reading(0, "b", answers)

    def _answer_second_back(self, answers: dict[str, float | bool]) -> StepKey:
        return self._reading(1, "b", answers)

    def _answer_first_return(self, answers: dict[str, float | bool]) -> StepKey:
        return self._reading(0, "c", answers)

    def _answer_second_return(self, answers: dict[str, float | bool]) -> StepKey:
        return self._reading(1, "c", answers)

    def _measured(self, answers: dict[str, float | bool]) -> float:
        measured, asked = float(answers["measured_mm"]), sum(self._moved)
        if not abs(measured - asked) <= MEASURE_TOLERANCE * asked:
            raise WizardInputError(
                f"{measured:g} mm is too far from the {asked:g} mm asked to be right. Measure again."
            )
        return measured

    def _distance(self, i: int, answers: dict[str, float | bool]) -> StepKey:
        measured = self._measured(answers)
        moved = sum(self._moved)
        # The section pulling the film (the second, going forward) runs lead_pct ahead and starts
        # pretension_mm early (SPEC §8); the first section turns exactly the move.
        turned = moved if i == 0 else moved * self.lead + min(moved, self.pretension_mm)
        self._sections[i].ratio = measured / turned
        self._edge += measured
        return self._after(self._key)

    def _reading(self, i: int, which: str, answers: dict[str, float | bool]) -> StepKey:
        sec = self._sections[i]
        sec.readings[which] = float(answers["position_mm"])
        ratio = sec.ratio
        assert ratio is not None
        if which == "a":
            self._edge += sum(self._moved) * ratio
            return self._after(self._key)
        sec.raw_moved[which] = sum(self._moved)
        expected = abs(sec.raw_moved[which]) * ratio
        before = sec.readings["a" if which == "b" else "b"]
        shown = leg_backlash(expected, before, sec.readings[which])
        if not -0.2 <= shown <= BACKLASH_MOVE_MM / 2:
            moved = abs(sec.readings.pop(which) - before)
            raise WizardInputError(
                f"That reading means the film moved {moved:.2f} mm, which this step cannot give. "
                "Read the position again."
            )
        if which == "b":
            return self._after(self._key)
        a, c = sec.readings["a"], sec.readings["c"]
        if abs(c - a) > SLIP_TOLERANCE_MM:
            # The film slipped. The raw +5 mm left the gears loaded forward, so C is the new A.
            sec.repeats += 1
            sec.readings = {"a": c}
            sec.raw_moved = {}
            self._next_notice = (
                f"The film came back {abs(c - a):.2f} mm from where it started, so it slipped. "
                "Measuring this step again."
            )
            return _SECTION_STEPS[i][3]
        legs = (
            leg_backlash(abs(sec.raw_moved["b"]) * ratio, a, sec.readings["b"]),
            leg_backlash(abs(sec.raw_moved["c"]) * ratio, sec.readings["b"], c),
        )
        sec.backlash_mm = max(0.0, sum(legs) / 2)
        return self._after(self._key)

    # --- Flow -----------------------------------------------------------------------------------

    def needs_both_run(self) -> bool:
        """Whether the strip is too long to place for the second half without measuring a move through
        both sections first (module doc): the margin plus the spread of where the tail lands must fit
        in the tail's room before the gate."""
        assert self.strip_mm is not None
        both = (self.strip_mm + 2 * SECTION_X[0] + HANDOVER_MARGIN_MM) / (1 - FOLLOW_UNCERTAINTY)
        return HANDOVER_MARGIN_MM + 2 * FOLLOW_UNCERTAINTY * both > GATE_ROOM_MM

    def _offers_check(self) -> bool:
        return self.strip_mm is not None and self.strip_mm >= CHECK_MIN_STRIP_MM

    def _after(self, key: StepKey) -> StepKey:
        order = (StepKey.FEED, *_SECTION_STEPS[0])
        if key in order[:-1]:
            return order[order.index(key) + 1]
        if key is StepKey.FIRST_RETURN:
            return StepKey.BOTH_MARK if self.check or self.needs_both_run() else StepKey.SECOND_MARK
        if key is StepKey.BOTH_MARK:
            return StepKey.BOTH_DISTANCE
        if key in _SECTION_STEPS[1][:-1]:
            return _SECTION_STEPS[1][_SECTION_STEPS[1].index(key) + 1]
        if key is StepKey.SECOND_RETURN:
            self._result = self._solve()
            return StepKey.RESULT
        raise WizardError(f"no step after {key}")

    def _enter(self, key: StepKey) -> None:
        self._notice, self._next_notice = self._next_notice, ""
        self._key = key
        self._moved = []
        self._moves = self._plan(key)

    def _plan(self, key: StepKey) -> tuple[MoveOrder, ...]:
        """The moves to make when `key` is entered."""
        if key is StepKey.FEED:
            self._edge = 0.0
        if key is StepKey.FIRST_MARK:
            self._edge += TAKE_UP_MM
            return (MoveOrder(TAKE_UP_MM),)
        if key in (StepKey.FIRST_DISTANCE, StepKey.BOTH_DISTANCE, StepKey.SECOND_DISTANCE):
            return (MoveOrder(MEASURE_MM),)
        if key in (StepKey.FIRST_LOAD, StepKey.SECOND_LOAD):
            return (MoveOrder(BACKLASH_MOVE_MM),)
        if key in (StepKey.FIRST_BACK, StepKey.SECOND_BACK):
            return (MoveOrder(-BACKLASH_MOVE_MM, raw=True),)
        if key in (StepKey.FIRST_RETURN, StepKey.SECOND_RETURN):
            return (MoveOrder(BACKLASH_MOVE_MM, raw=True),)
        if key is StepKey.BOTH_MARK:
            return self._move_edge_to(SECTION_X[1] + BOTH_INTO_MM, None)
        if key is StepKey.SECOND_MARK:
            assert self.strip_mm is not None
            ratio, uncertainty = (
                (self._both_ratio, MEASURED_UNCERTAINTY) if self._both_ratio is not None else (None, FOLLOW_UNCERTAINTY)
            )
            target = self.strip_mm + SECTION_X[0] + HANDOVER_MARGIN_MM
            both = target - max(self._edge, SECTION_X[1])
            return self._move_edge_to(target + uncertainty * both, ratio)
        return ()

    def _move_edge_to(self, target: float, both_ratio: float | None) -> tuple[MoveOrder, ...]:
        """Moves that bring the leading edge from where the wizard thinks it is to `target`: at the first
        half's ratio up to the second roller, and beyond it at `both_ratio` (or the first half's)."""
        r0 = self._sections[0].ratio
        assert r0 is not None
        first_only = max(0.0, min(target, SECTION_X[1]) - self._edge)
        both = target - max(self._edge, SECTION_X[1])
        mm = first_only / r0 + both / (both_ratio if both_ratio is not None else r0)
        self._edge = target
        orders, left = [], mm
        while left > 1e-9:
            part = min(left, self.max_move_mm)
            orders.append(MoveOrder(round(part, 3)))
            left -= part
        return tuple(orders)

    def _solve(self) -> CalibResult:
        r0, r1 = (s.ratio for s in self._sections)
        b0, b1 = (s.backlash_mm for s in self._sections)
        assert r0 is not None and r1 is not None and b0 is not None and b1 is not None
        cur = self.current
        block = CalibBlock(
            mm_per_step=(cur.mm_per_step[0] * r0, cur.mm_per_step[1] / cur.trim * r1),
            trim=1.0,
            backlash_mm=max(b0, b1, MIN_BACKLASH_MM),
        )
        both_ok = None
        if self.check and self._both_ratio is not None:
            moved = MEASURE_MM
            second = r1 * (moved * self.lead + min(moved, self.pretension_mm)) / moved
            both_ok = any(abs(self._both_ratio - r) <= CHECK_TOLERANCE * r for r in (r0, second))
        return CalibResult(
            block=block,
            ratio=(r0, r1),
            backlash_mm=(b0, b1),
            summary=_summary(r0, r1, block.backlash_mm, self._both_ratio if self.check else None, both_ok),
            both_ratio=self._both_ratio if self.check else None,
            both_ok=both_ok,
        )

    # --- Steps ----------------------------------------------------------------------------------

    def _build(self, key: StepKey) -> Step:
        notice = self._notice
        moves = self._moves
        measured = Field("measured_mm", "Distance moved", hint=self._perforation_hint())
        position = Field("position_mm", "Position of your mark")
        if key is StepKey.STRIP:
            return Step(
                key,
                "Calibration strip",
                "Calibration needs a strip of film at least 228 mm long, such as a 6-frame strip of "
                "35 mm film, without a leader. Enter its length.",
                (Field("strip_mm", "Strip length"),),
            )
        if key is StepKey.CHECK_OFFER:
            return Step(
                key,
                "Check with both rollers",
                "This strip is long enough to also check a move while both rollers hold it. "
                "It takes one more measurement.",
                (Field("check", "Check with both rollers", kind="yes_no"),),
            )
        if key is StepKey.FEED:
            return Step(
                key,
                "Load the strip",
                "Feed the strip in from the left until its leading edge is at the crosshair, then click Next.",
            )
        half = 0 if key in _SECTION_STEPS[0] else 1 if key in _SECTION_STEPS[1] else None
        name = f"{HALVES[half].capitalize()} half of the path" if half is not None else ""
        if key in (StepKey.FIRST_MARK, StepKey.SECOND_MARK, StepKey.BOTH_MARK):
            why = {
                StepKey.FIRST_MARK: "The film moved a little so the first roller holds it firmly.",
                StepKey.SECOND_MARK: "The film moved on until only the second roller holds it.",
                StepKey.BOTH_MARK: "The film moved on until both rollers hold it."
                + (
                    ""
                    if self.check
                    else " This strip is long, so one move is measured here to place it for the second half."
                ),
            }[key]
            title = "Both rollers" if key is StepKey.BOTH_MARK else name
            return Step(
                key,
                title,
                f"{why} Mark where the film is now, for example the perforation at the crosshair, then click Next.",
                moves=moves,
                notice=notice,
            )
        if key in (StepKey.FIRST_DISTANCE, StepKey.SECOND_DISTANCE, StepKey.BOTH_DISTANCE):
            title = "Both rollers" if key is StepKey.BOTH_DISTANCE else name
            return Step(
                key,
                title,
                f"The film moved about {MEASURE_MM:g} mm. Measure how far the film moved from your mark, "
                "then click Next.",
                (measured,),
                moves,
                notice,
            )
        if key in (StepKey.FIRST_LOAD, StepKey.SECOND_LOAD):
            return Step(
                key,
                f"{name}: backlash",
                f"The film moved {BACKLASH_MOVE_MM:g} mm forward. Read the position of a mark on the film "
                "against a scale, in mm, then click Next.",
                (position,),
                moves,
                notice,
            )
        if key in (StepKey.FIRST_BACK, StepKey.SECOND_BACK):
            return Step(
                key,
                f"{name}: backlash",
                f"The roller turned back {BACKLASH_MOVE_MM:g} mm. Read the position of the same mark, then click Next.",
                (position,),
                moves,
                notice,
            )
        if key in (StepKey.FIRST_RETURN, StepKey.SECOND_RETURN):
            return Step(
                key,
                f"{name}: backlash",
                f"The roller turned forward {BACKLASH_MOVE_MM:g} mm. Read the position of the same mark, "
                "then click Next.",
                (position,),
                moves,
                notice,
            )
        if key is StepKey.RESULT:
            assert self._result is not None
            return Step(key, "Calibration result", self._result.summary)
        if key is StepKey.DONE:
            return Step(key, "Calibration saved", f"{DEVICE_NAME} now uses this calibration.")
        return Step(key, "Calibration cancelled", f"Nothing was changed on {DEVICE_NAME}.")

    def _perforation_hint(self) -> str:
        if self.perforation_mm is None:
            return ""
        count = round(MEASURE_MM / self.perforation_mm)
        return f"{count} perforations = {count * self.perforation_mm:g} mm"


def _summary(r0: float, r1: float, backlash: float, both: float | None, both_ok: bool | None) -> str:
    lines = [
        f"First half of the path: film moves {r0:.3f} mm for every 1 mm asked. "
        f"Second half: {r1:.3f} mm (the second half moves {r1 / r0:.3f} times as far as the first). "
        "Saving corrects both.",
        f"Backlash {backlash:.1f} mm.",
    ]
    if both is not None:
        if both_ok:
            lines.append(
                f"With both rollers holding the strip, film moved {both:.3f} mm for every 1 mm asked, as expected."
            )
        else:
            lines.append(
                f"With both rollers holding the strip, film moved {both:.3f} mm for every 1 mm asked, "
                "which matches neither half: the film may have slipped. Consider calibrating again."
            )
    return " ".join(lines)
