"""`SimulatedPerson`: a person centring a frame on the live-view centre line with the jog keys.

Not a test module (no `test_` prefix): the teach, re-centre and end-to-end tests drive the app's jog
moves with it. The person looks at live view, which here is the film truth: the true offset of the
nearest frame from the gate centre (`FilmTruth.nearest_frame()`, or the control port's truth), + when the
frame sits further forward. They press one key, look again, and so on until the frame sits where they
think the centre is. That aim is off by a seeded error of at most `sigma_mm` (est. 0.2 mm), drawn afresh
for every frame they centre; where they stop is within `ACCEPT_MM` of their aim.

How they press, as at the bench: Shift+arrow (10 mm) while far off, the arrow (1 mm) when close, and
Alt+arrow (2 half-steps at the estimate, about 0.02 mm) for the last bit, always finishing forward. When
the frame has to go back they back off past the line by at least 1 mm and come forward again: a reverse
move ends with the device's forward finish, and on a section that is not the downstream one that finish
takes up the gear play, so a small reverse move lands up to the backlash (about 0.5 mm) off. A last
Alt press that jumps past the line by less than `ACCEPT_MM` is as close as that step gets, and stays.

    person = SimulatedPerson(sigma_mm=0.2, seed=1)
    person.moves(+3.47)                  # [-1.0, -1.0, -1.0, -1.0, 0.0196, ...]: the film moves, + forward
    error = person.centre(lambda: sim.film.nearest_frame()[1], jog)   # press, look, press ...
"""

from __future__ import annotations

from collections.abc import Callable

import numpy as np

from lobster_roll.sim.robolobster import STEPS_PER_MM

__all__ = ["ACCEPT_MM", "COARSE_MM", "FINE_MM", "SIGMA_MM", "STEP_MM", "SimulatedPerson"]

SIGMA_MM = 0.2  # est.: the most a person centring by eye is off
COARSE_MM = 10.0  # Shift+arrow
STEP_MM = 1.0  # arrow
FINE_MM = 2 / STEPS_PER_MM  # Alt+arrow: 2 half-steps at the estimate, about 0.02 mm
ACCEPT_MM = 0.05  # est.: an Alt press that jumps past the line by less than this is accepted
# Forward approach: Shift+arrow only while it cannot overshoot (10 mm on rollers up to 8 % fast), the
# arrow only while it cannot either.
COARSE_FROM_MM = 12.0
STEP_FROM_MM = 1.5


def _press(need: float, last: float | None) -> float | None:
    """The key a person presses when the film still has to move `need` mm (+ forward) to their aim, after
    pressing `last` (None at the first look); None when they are done."""
    if abs(need) <= FINE_MM / 2:
        return None
    if need < 0:
        if last == FINE_MM and -need <= ACCEPT_MM:
            return None  # the last Alt press jumped just past: as close as it gets
        return -COARSE_MM if need <= -COARSE_MM else -STEP_MM  # back off past the line
    if need >= COARSE_FROM_MM:
        return COARSE_MM
    if need >= STEP_FROM_MM:
        return STEP_MM
    return FINE_MM


class SimulatedPerson:
    """See the module doc. `sigma_mm` is the most the person's aim is off (two standard deviations of a
    normal error, cut off there); `seed` makes their errors repeatable."""

    def __init__(self, sigma_mm: float = SIGMA_MM, seed: int = 0) -> None:
        if sigma_mm < 0:
            raise ValueError(f"sigma_mm must not be negative, not {sigma_mm}")
        self.sigma_mm = sigma_mm
        self._rng = np.random.default_rng(seed)
        self.aim_mm: float | None = None  # where they think the centre is, relative to the true centre
        self.presses = 0  # jog keys pressed so far

    def new_frame(self) -> float:
        """Start centring another frame: draw where this person will think it is centred."""
        if self.sigma_mm == 0:
            self.aim_mm = 0.0
            return 0.0
        while True:
            aim = float(self._rng.normal(0.0, self.sigma_mm / 2))
            if abs(aim) <= self.sigma_mm:
                self.aim_mm = aim
                return aim

    def _aim(self) -> float:
        if self.aim_mm is None:
            self.new_frame()
        assert self.aim_mm is not None
        return self.aim_mm

    def moves(self, offset_mm: float) -> list[float]:
        """The jogs (film moves in mm, + forward) the person makes for a frame whose centre sits
        `offset_mm` from the gate centre (+ forward), on film that follows every jog exactly; empty when
        it already looks centred. A frame at +d needs the film moved back by about d."""
        aim, out, last = self._aim(), [], None
        while (mm := _press(aim - offset_mm, last)) is not None:
            out.append(mm)
            offset_mm += mm
            last = mm
        return out

    def centre(self, read_offset: Callable[[], float], jog: Callable[[float], None], presses: int = 400) -> float:
        """Centre a new frame: look (`read_offset()`), press one key (`jog(mm)`), look again, until it
        looks centred. Returns the offset it is left at. Raises AssertionError when it is not centred
        after `presses` presses (the film is not following the jogs)."""
        aim, last = self.new_frame(), None
        for _ in range(presses):
            offset = read_offset()
            mm = _press(aim - offset, last)
            if mm is None:
                return offset
            jog(mm)
            self.presses += 1
            last = mm
        raise AssertionError(f"not centred after {presses} presses: {read_offset():+.3f} mm off")
