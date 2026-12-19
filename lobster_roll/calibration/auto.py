"""Set Up Robolobster: the automatic set-up, `AutoSetup`, a pure state machine (no Qt, no device).

Nobody measures anything. The set-up asks the device for film moves, and after each one for a live-view
frame; it reads how far the picture moved (`shift.shift_px`) and from that works out each roller's gear
play, how well the two rollers agree, and, on 35 mm film, the absolute scale from the perforations. It
writes the same `calib` block as the measuring wizard (`wizard.py`, protocol/CALIB.md, version 2).

    setup = AutoSetup(current=CalibBlock.decode(client.get_config("calib")),
                      lead_pct=..., pretension_mm=...)        # the device's own settings
    while setup.measuring:
        order = setup.next_move
        if order is not None:
            done = client.move_mm(order.mm, raw=order.raw).wait()
            setup.moved(done.moved_mm)
        else:
            setup.seen(live_frame_taken_after_the_move())    # None: no live view
    if setup.result is not None:                             # else setup.refusal says why
        client.set_config("calib", setup.result.encoded); setup.saved()

**Frames.** Each frame handed to `seen` must be one live view took after the last move ended. Live view
runs behind the film (latency), so the first frames after a move can still show it moving: the set-up
keeps asking until two frames in a row agree within `SETTLE_PX` and reads the later one, so a stale
frame cannot pass for the film's resting place. A missing frame (None) is no live view.

**The film** is a cut strip of at least 6 frames with no leader, or a whole roll, put in from the left
until a frame shows in the gate: then only the first roller holds it, and keeps holding it alone for that
roller's measurement (about 24 mm of travel on 35 mm, 39 mm on 120; frame 1 centred leaves 82 and 63 mm).
The steps, in order:

1. `START`: the first frame. No frame refuses (`NO_LIVE_VIEW`); a gate with nothing to measure, an empty
   gate, clear leader or film base, refuses (`NO_TEXTURE`). With perforations in view
   (`shift.perforation_period_px`) the picture's pixels per mm of film are known (4.75 mm apart).
2. `FIRST`: the first roller alone. A +2 mm move takes up its gear play (`TAKE_UP_MM`), +5 mm gives a
   rough scale and so the view's length, then a move and +5 mm, normal moves, together `SCALE_SHARE` of the
   view, are read as one shift: the roller's scale `k`, pixels per mm it turned. (Every reading is off by
   a fraction of a pixel however long it is, so one long reading is the most precise; a shift much longer
   than a third of the view loses the picture.) The last +5 mm leaves the gears loaded forward: position
   A. Then the backlash, as in the wizard, read from the picture: -5 mm raw (B) and +5 mm raw (C). Per
   leg, backlash = the travel the move should give (`5 × k` px) - the picture's shift, in mm. C must come
   back to A within `SLIP_TOLERANCE_MM`; if not, the film slipped and both legs repeat (C, with the gears
   loaded forward again, is the new A), at most `MAX_REPEATS` times. A leg outside -0.2 ... 2.5 mm is a
   misreading and repeats the same way. The roller's value is the mean of its two legs.
3. `SEARCH`: the strip's tail is found by moving on in steps of `SEARCH_STEP` of the view (so the tail
   cannot pass the view unseen) until the left edge of the view shows the empty gate (`tail_px`). The tail
   is then past the first roller (it is inside the view, and the view ends well short of the roller), so
   only the second roller holds the strip. No tail within `SEARCH_MM` of travel is a whole roll: the
   second roller never holds it alone, so the trim is "not measured" and left as it is (1.0 before any
   set-up). `whole_roll=True` skips the search.
4. `PLACE`: the film moves back until the second roller's measurement will leave the tail `PLACE_ROOM_MM`
   short of the view's left edge, so the gate stays full of film; and at least `ROLLER_CLEAR_MM` past the
   first roller, so that roller cannot take it again.
5. `SECOND`: the same moves as `FIRST`, on the second roller. Going forward it pulls the film, so it
   turns `moved × (1 + lead_pct/100) + min(moved, pretension_mm)` on a normal move (SPEC §8, as the
   wizard); a raw move turns exactly `moved`.
6. `RETURN`: the film goes back by all it travelled. The rollers need not agree yet, and the film follows
   whichever pulls it, so a long return can land a few mm off: it is then nudged until the picture is
   within `HOME_MM` of the first frame's, so the frame the user put in the gate is back in it.
7. `RESULT`: `result` holds the block and the summary; `saved()` once it is written -> `DONE`.

**Solving.** Both rollers are seen by the same camera, so the quotient of their scales `k0 / k1` is the
trim correction with no absolute scale needed: the block's trim is the current trim × that quotient. With
the perforation scale, the film mm per mm asked on the first roller is `r = k0 / (px per mm)`, and both
rollers' film mm per step become the current ones × r (the trim keeps the second in line). Without it
the film mm per step stay as they are (the 102.2 steps per mm estimate on a new device). Backlash is in
film mm when the scale is known, else in mm the roller turned (the same within the rollers' 2 %). The
block stores the larger roller's value, never below `MIN_BACKLASH_MM` (as the wizard).

**Refusing.** A refusal (`refusal`, a sentence for the user) after the film has moved first moves it back
by all it travelled (`RETURN`, without the nudge: live view may be what failed), then stops in `REFUSED`; `retry()` starts again (Try Again). `cancel()`
stops at once: `travel_mm` says how far the film is from where it started. Nothing reaches the device
until `saved()`'s block is written, so Cancel and a refusal leave its calibration as it was.

The figures marked (est.) are estimates, to be checked on the D810 bench with real negatives.
"""

from __future__ import annotations

import logging
from collections.abc import Generator
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import numpy as np

from lobster_roll import DEVICE_NAME
from lobster_roll.advance.motion_check import grey
from lobster_roll.advance.strip import NIP_SPACING_MM
from lobster_roll.calibration.calib_block import CalibBlock
from lobster_roll.calibration.shift import PERFORATION_PITCH_MM, perforation_period_px, shift_px, texture_ok
from lobster_roll.calibration.wizard import (
    BACKLASH_MOVE_MM,
    DEFAULT_MAX_MOVE_MM,
    MIN_BACKLASH_MM,
    SLIP_TOLERANCE_MM,
    MoveOrder,
    WizardError,
)

__all__ = [
    "EMPTY_LEVEL",
    "HOME_MM",
    "LOST",
    "MAX_LOOKS",
    "MAX_REPEATS",
    "MIN_CONFIDENCE",
    "NO_LIVE_VIEW",
    "NO_TEXTURE",
    "NOT_SETTLED",
    "PLACE_ROOM_MM",
    "SCALE_SHARE",
    "SEARCH_MM",
    "SEARCH_STEP",
    "SETTLE_PX",
    "SLIPPING",
    "TAKE_UP_MM",
    "AutoSetup",
    "Phase",
    "SetupResult",
    "tail_px",
]

log = logging.getLogger("lobster_roll.calibration.auto")

TAKE_UP_MM = 2.0  # the first move on each roller: takes up its gear play
SCALE_SHARE = 0.35  # the scale reading, the scale move and A's +5 mm: this share of the view (35 mm: 17 mm; 120: 31 mm; 224 px)
SETTLE_PX = 0.1  # est.: two frames in a row this close show film at rest
MAX_LOOKS = 40  # frames asked for after one move before live view counts as not settling
MIN_CONFIDENCE = 0.3  # est.: a shift less sure than this lost track of the film
MAX_REPEATS = 3  # backlash legs repeated after slip before the set-up gives up
LEG_RANGE_MM = (-0.2, BACKLASH_MOVE_MM / 2)  # a leg's backlash outside this is a misreading (as the wizard)
SEARCH_STEP = 0.4  # each search move: this share of the view, so the tail cannot pass it unseen
SEARCH_MM = 400.0  # est.: no tail within this much travel is a whole roll (the wizard's uncut length)
PLACE_ROOM_MM = 5.0  # est.: the tail is placed so the second roller's moves leave it this far before the view's left edge
ROLLER_CLEAR_MM = 5.0  # ... and at least this far past the first roller
EMPTY_LEVEL = 0.85  # est.: grey (0..1) at or above which an even column is the bare, lit gate
EVEN = 0.04  # est.: spread down a column below which it is even
MIN_EMPTY_COLUMNS = 3  # the empty gate must show in this many columns at the left edge
HOME_MM = 0.5  # est.: back where it was put when the picture is within this of the first frame's
HOME_TRIES = 2  # correction moves at most, after the return

NO_LIVE_VIEW = "Live view is needed for set-up. Check the camera is on and in live view, then click Try Again."
NO_TEXTURE = "Put an exposed frame in the gate. Clear film or an empty gate has nothing to measure."
LOST = "Live view lost track of the film. Check that the camera shows the film sharply, then click Try Again."
NOT_SETTLED = "Live view did not settle after the film stopped. Check that nothing touches the film, then click Try Again."
SLIPPING = "The film kept slipping. Check that it lies flat and the rollers hold it, then click Try Again."


class Phase(StrEnum):
    START = "start"
    FIRST = "first"
    SEARCH = "search"
    PLACE = "place"
    SECOND = "second"
    RETURN = "return"
    RESULT = "result"
    REFUSED = "refused"
    DONE = "done"
    CANCELLED = "cancelled"


_PROGRESS = {
    Phase.START: 0.0,
    Phase.FIRST: 0.05,
    Phase.SEARCH: 0.35,
    Phase.PLACE: 0.55,
    Phase.SECOND: 0.6,
    Phase.RETURN: 0.9,
    Phase.RESULT: 1.0,
    Phase.REFUSED: 1.0,
    Phase.DONE: 1.0,
    Phase.CANCELLED: 1.0,
}


@dataclass(frozen=True)
class SetupResult:
    """What the set-up found. `scale_px` is each roller's pixels per mm it turned (the second None when
    it was not measured); `backlash_mm` each roller's gear play (None: not measured); `quotient` the
    second roller's film travel over the first's for the same turn, before the new trim (None: not
    measured); `film_per_mm` the first roller's film mm per mm asked, from the perforations (None: no
    perforations); `block` what to write with `config.set calib`; `view_mm` the film the live view shows
    across its width, in mm (from the perforations, else from the first roller's scale), which the Capture
    page's overlay is drawn to."""

    block: CalibBlock
    scale_px: tuple[float, float | None]
    backlash_mm: tuple[float, float | None]
    quotient: float | None
    film_per_mm: float | None
    summary: str
    view_mm: float | None = None

    @property
    def encoded(self) -> str:
        return self.block.encode()

    @property
    def trim_measured(self) -> bool:
        return self.quotient is not None


class _Refusal(Exception):
    pass


class _Look:
    """What the procedure yields when it wants a live-view frame."""


LOOK = _Look()
_Step = Generator[MoveOrder | _Look, Any, Any]


@dataclass
class _Roller:
    scale_px: float
    backlash_mm: float


def _width(frame: Any) -> int:
    """A live-view frame's width in pixels (along the film)."""
    a = grey(frame, None)
    if a is None:
        raise _Refusal(NO_LIVE_VIEW)
    return a.shape[1]


def tail_px(image: Any) -> int | None:
    """How many columns at the left of a live-view frame show the bare, lit gate: the strip's tail has
    come into view there. 0 when film fills the left edge; None for no image. The whole width when the
    gate is empty."""
    a = grey(image, None)
    if a is None:
        return None
    h, w = a.shape
    band = a[h // 4: h - h // 4]
    empty = (band.mean(axis=0) >= EMPTY_LEVEL) & (band.std(axis=0) <= EVEN)
    if empty.all():
        return w
    n = int(np.argmin(empty))  # the first column with film in it
    return n if n >= MIN_EMPTY_COLUMNS else 0


class AutoSetup:
    """See the module doc. `current` is the block the device holds now (its moves follow it); `lead_pct`
    and `pretension_mm` are the device's settings of those names; `whole_roll` skips the search for the
    strip's tail (the trim is then not measured); `max_move_mm` the device's longest move."""

    def __init__(
        self,
        current: CalibBlock | None = None,
        *,
        lead_pct: float = 0.3,
        pretension_mm: float = 0.1,
        whole_roll: bool = False,
        max_move_mm: float = DEFAULT_MAX_MOVE_MM,
    ):
        self.current = current if current is not None else CalibBlock.estimate()
        self.lead = 1.0 + lead_pct / 100.0
        self.pretension_mm = pretension_mm
        self.whole_roll = whole_roll
        self.max_move_mm = max_move_mm
        self._start()

    def _start(self) -> None:
        self._phase = Phase.START
        self._refusal: str | None = None
        self._result: SetupResult | None = None
        self.travel_mm = 0.0  # mm asked, net, since the start: how far the film is from where it was put
        self._ask: MoveOrder | _Look | None = None
        self._run = self._procedure()
        self._resume(None)

    # --- What the caller reads ------------------------------------------------------------------

    @property
    def phase(self) -> Phase:
        return self._phase

    @property
    def measuring(self) -> bool:
        """Whether the set-up still wants moves or frames."""
        return self._ask is not None

    @property
    def next_move(self) -> MoveOrder | None:
        """The move to make now; None when the set-up wants a frame (or is not measuring)."""
        return self._ask if isinstance(self._ask, MoveOrder) else None

    @property
    def wants_frame(self) -> bool:
        return self._ask is LOOK

    @property
    def progress(self) -> float:
        """0 ... 1, for a progress bar."""
        return _PROGRESS[self._phase]

    @property
    def refusal(self) -> str | None:
        """Why the set-up stopped, for the user (REFUSED), else None."""
        return self._refusal

    @property
    def result(self) -> SetupResult | None:
        return self._result

    @property
    def finished(self) -> bool:
        return self._phase in (Phase.DONE, Phase.CANCELLED)

    # --- What the caller does -------------------------------------------------------------------

    def moved(self, moved_mm: float) -> None:
        """The device finished `next_move` with `done` and this `moved_mm`."""
        if not isinstance(self._ask, MoveOrder):
            raise WizardError(f"no move is pending in {self._phase}")
        self.travel_mm += moved_mm
        self._resume(moved_mm)

    def seen(self, frame: Any) -> None:
        """A live-view frame taken after the last move ended (QImage or array; None: no live view)."""
        if self._ask is not LOOK:
            raise WizardError(f"no frame is wanted in {self._phase}")
        self._resume(frame)

    def retry(self) -> None:
        """Try Again after a refusal: start over from where the film is now."""
        if self._phase is not Phase.REFUSED:
            raise WizardError(f"retry() in {self._phase}")
        self._start()

    def cancel(self) -> None:
        self._run.close()
        self._ask = None
        self._phase = Phase.CANCELLED

    def saved(self) -> None:
        """The result's block has been written with `config.set calib`."""
        if self._phase is not Phase.RESULT:
            raise WizardError(f"saved() in {self._phase}")
        self._phase = Phase.DONE

    # --- Running the procedure ------------------------------------------------------------------

    def _resume(self, value: Any) -> None:
        try:
            self._ask = self._run.send(value)
        except StopIteration as stop:
            self._ask = None
            self._result = stop.value
            if self._result is not None:
                self._phase = Phase.RESULT

    def _procedure(self) -> Generator[MoveOrder | _Look, Any, SetupResult | None]:
        try:
            return (yield from self._measure_all())
        except _Refusal as refusal:
            self._refusal = str(refusal)
            log.info("set-up refused: %s", self._refusal)
            if abs(self.travel_mm) > 1e-6:
                self._phase = Phase.RETURN
                yield from self._return()
            self._phase = Phase.REFUSED
            return None

    def _measure_all(self) -> _Step:
        frame = home = yield from self._look()
        if not texture_ok(frame):
            raise _Refusal(NO_TEXTURE)
        period = perforation_period_px(frame)
        px_per_film_mm = period / PERFORATION_PITCH_MM if period is not None else None
        width = _width(frame)

        self._phase = Phase.FIRST
        first, frame = yield from self._roller(0, frame, px_per_film_mm)
        second = None
        if not self.whole_roll:
            self._phase = Phase.SEARCH
            found, frame = yield from self._search(frame, width / first.scale_px)
            if found:
                self._phase = Phase.SECOND
                second, frame = yield from self._roller(1, frame, px_per_film_mm)
        self._phase = Phase.RETURN
        yield from self._return(home, first.scale_px)
        return self._solve(first, second, px_per_film_mm, width)

    def _look(self) -> _Step:
        """A frame of film at rest: frames until two in a row agree within `SETTLE_PX`."""
        last = None
        for _ in range(MAX_LOOKS):
            frame = yield LOOK
            if frame is None or grey(frame, None) is None:
                raise _Refusal(NO_LIVE_VIEW)
            if last is not None:
                s = shift_px(last, frame)
                if s is not None and abs(s.px) <= SETTLE_PX:
                    return frame
            last = frame
        raise _Refusal(NOT_SETTLED)

    def _move(self, mm: float, raw: bool = False) -> _Step:
        """Make a move; return what the device says it moved."""
        moved = yield MoveOrder(round(mm, 3), raw)
        return float(moved)

    def _measured(self, before: Any, mm: float, raw: bool = False) -> _Step:
        """Make a move and read it in live view: (moved_mm, the picture's shift in px, the frame after)."""
        moved = yield from self._move(mm, raw)
        after = yield from self._look()
        s = shift_px(before, after)
        if s is None or s.confidence < MIN_CONFIDENCE:
            raise _Refusal(LOST)
        return moved, s.px, after

    def _turned(self, i: int, moved: float, raw: bool = False) -> float:
        """How far roller i turned (mm, at the current calibration) for a move of `moved` mm forward: the
        second roller pulls the film going forward and runs ahead on a normal move (SPEC §8)."""
        if i == 0 or raw:
            return moved
        return moved * self.lead + min(moved, self.pretension_mm)

    def _roller(self, i: int, frame: Any, px_per_film_mm: float | None) -> _Step:
        """Measure roller i, which alone holds the film: (its scale and backlash, the last frame)."""
        _, _, frame = yield from self._measured(frame, TAKE_UP_MM)
        p_mm, p_px, frame = yield from self._measured(frame, BACKLASH_MOVE_MM)
        view_mm = _width(frame) / max(p_px / self._turned(i, p_mm), 1e-6)
        before = frame
        m_mm, _, frame = yield from self._measured(frame, SCALE_SHARE * view_mm - BACKLASH_MOVE_MM)
        a_mm, _, frame = yield from self._measured(frame, BACKLASH_MOVE_MM)
        # One reading over both moves: each reading is off by a fraction of a pixel however long it is, so
        # one long one is the most precise scale.
        both = shift_px(before, frame)
        if both is None or both.confidence < MIN_CONFIDENCE or not both.px > 0:
            raise _Refusal(LOST)
        scale = both.px / (self._turned(i, m_mm) + self._turned(i, a_mm))
        per_mm = px_per_film_mm if px_per_film_mm is not None else scale
        for _ in range(MAX_REPEATS + 1):
            b_mm, b_px, frame = yield from self._measured(frame, -BACKLASH_MOVE_MM, raw=True)
            c_mm, c_px, frame = yield from self._measured(frame, BACKLASH_MOVE_MM, raw=True)
            legs = ((abs(b_mm) * scale - abs(b_px)) / per_mm, (abs(c_mm) * scale - c_px) / per_mm)
            came_back = abs(b_px + c_px) / per_mm
            log.info("roller %d: scale %.3f px/mm, legs %.3f %.3f mm, back to A within %.3f mm",
                     i + 1, scale, legs[0], legs[1], came_back)
            if came_back <= SLIP_TOLERANCE_MM and all(LEG_RANGE_MM[0] <= leg <= LEG_RANGE_MM[1] for leg in legs):
                return _Roller(scale, max(0.0, sum(legs) / 2)), frame
            # The film slipped (or a reading was wrong). C left the gears loaded forward: it is the new A.
        raise _Refusal(SLIPPING)

    def _search(self, frame: Any, view_mm: float) -> _Step:
        """Move on until the strip's tail is in view, then place it for the second roller. (found, frame):
        found is False for a whole roll (no tail within `SEARCH_MM`)."""
        step = SEARCH_STEP * view_mm
        travelled = 0.0
        width = _width(frame)
        while True:
            seen = tail_px(frame) or 0
            if seen >= width:  # the gate is empty: the tail went past the view; back up into it
                moved = yield from self._move(-step / 2)
                travelled += moved
                frame = yield from self._look()
                if (tail_px(frame) or 0) >= width:
                    raise _Refusal(NO_TEXTURE)
                continue
            if seen > 0:
                break
            if travelled >= SEARCH_MM:
                log.info("no tail within %.0f mm: a whole roll; the trim is not measured", travelled)
                return False, frame
            travelled += yield from self._move(step)
            frame = yield from self._look()
        # The tail is `seen` px into the view from its left edge; the view is `view_mm` wide. The second
        # roller's moves (as the first's) carry it forward by `_forward_mm(view_mm)`.
        tail_mm = seen / width * view_mm - view_mm / 2  # from the gate centre, + forward
        target = max(-view_mm / 2 - self._forward_mm(view_mm) - PLACE_ROOM_MM, -NIP_SPACING_MM / 2 + ROLLER_CLEAR_MM)
        self._phase = Phase.PLACE
        log.info("tail in view at %.1f mm after %.0f mm; back to %.1f mm", tail_mm, travelled, target)
        yield from self._move(target - tail_mm)
        frame = yield from self._look()
        if not texture_ok(frame) or (tail_px(frame) or 0) > 0:
            raise _Refusal(LOST)
        return True, frame

    @staticmethod
    def _forward_mm(view_mm: float) -> float:
        """How far one roller's measurement carries the film forward, net."""
        return TAKE_UP_MM + BACKLASH_MOVE_MM + SCALE_SHARE * view_mm

    def _return(self, home: Any = None, scale_px: float | None = None) -> _Step:
        """Back by all the film travelled, in moves the device takes. With `home`, the first frame, and the
        first roller's `scale_px`: then nudged until the picture is within `HOME_MM` of it, since the
        film follows whichever roller pulls it and they need not agree yet."""
        left = -self.travel_mm
        while abs(left) >= self.current.mm_per_step[0]:  # what is left under one step stays (moves are in whole steps)
            part = max(-self.max_move_mm, min(self.max_move_mm, left))
            left -= yield from self._move(part)
        if home is None or scale_px is None:
            return
        for _ in range(HOME_TRIES):
            frame = yield from self._look()
            s = shift_px(home, frame)
            if s is None or s.confidence < MIN_CONFIDENCE:
                return  # too far off to tell: it stays about where it was put
            off_mm = s.px / scale_px
            if abs(off_mm) <= HOME_MM:
                return
            yield from self._move(-off_mm)

    def _solve(self, first: _Roller, second: _Roller | None, px_per_film_mm: float | None,
               width: int) -> SetupResult:
        cur = self.current
        film_per_mm = first.scale_px / px_per_film_mm if px_per_film_mm is not None else None
        quotient = second.scale_px / first.scale_px if second is not None else None
        trim = cur.trim / quotient if quotient is not None else cur.trim
        mm_per_step = cur.mm_per_step
        if film_per_mm is not None:
            mm_per_step = (mm_per_step[0] * film_per_mm, mm_per_step[1] * film_per_mm)
        backlash = max(first.backlash_mm, second.backlash_mm if second is not None else 0.0, MIN_BACKLASH_MM)
        block = CalibBlock(mm_per_step=mm_per_step, trim=trim, backlash_mm=backlash)
        return SetupResult(
            block=block,
            scale_px=(first.scale_px, second.scale_px if second is not None else None),
            backlash_mm=(first.backlash_mm, second.backlash_mm if second is not None else None),
            quotient=quotient,
            film_per_mm=film_per_mm,
            summary=_summary(backlash, quotient, film_per_mm),
            view_mm=width / (px_per_film_mm or first.scale_px),
        )


def _summary(backlash: float, quotient: float | None, film_per_mm: float | None) -> str:
    play = f"gear play {backlash:.1f} mm"
    if quotient is not None:
        text = f"{DEVICE_NAME} is set up: {play}, the two rollers agree to {abs(quotient - 1) * 100:.1f} %."
    else:
        text = (f"{DEVICE_NAME} is set up: {play}. How well the two rollers agree was not measured: the "
                "film never left the first roller, as with a whole roll. Set up with a cut strip to measure it.")
    if film_per_mm is not None:
        text += " The film's perforations set the scale."
    return text
