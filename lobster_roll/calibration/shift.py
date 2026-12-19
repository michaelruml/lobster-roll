"""How far the picture moved between two live-view frames, whether there is enough in the gate to tell,
and the 35 mm perforation spacing in pixels.

    s = shift_px(before, after)            # Shift(px=26.71, confidence=0.93); None: nothing to compare
    texture_ok(frame)                      # False for an empty gate or clear film
    perforation_period_px(frame)           # 63.3 on 35 mm; None when no perforations are in view

The automatic set-up (`calibration/auto.py`) moves the film by a known commanded distance and reads how
far the picture moved, so it can measure the gear play and how well the two rollers agree from live
view, with nobody measuring anything.

Frames are a `QImage`, or a numpy array (h, w) or (h, w, channels) of 0..255 integers or 0..1 floats,
made grey at full size by `motion_check.grey`. The film runs across the image: the film axis is the
image's x axis, and the film's forward travel moves the picture to the right, so a forward move gives a
positive shift. `axis="across"` reads the other axis (+ down) instead.

Shift: phase correlation
------------------------

Both frames are made grey and the even part of each row (or column) is taken out, so the gate's edges
and the film's edges, which do not move with the film, do not pull the answer to 0. Both are windowed
(Hann) so the image borders do not either. Their cross-power spectrum, half whitened (each frequency
divided by the square root of its strength, `WHITEN`: full phase correlation lets the weak low
frequencies, where the window lives, drag a smooth picture's answer towards 0) and softened at the
highest frequencies where live-view noise and JPEG blocks live (`LOW_PASS`), gives a correlation
surface whose highest point is the shift in whole pixels. That point is refined along the asked axis by
evaluating the same correlation at fractions of a pixel (a matrix DFT around the peak, as
Guizar-Sicairos et al. 2008), to `SUBPIXEL` px.

A window that stays put while the picture moves under it still biases the answer towards 0, so the
estimate is then refined (`PASSES`): each frame is windowed over only the part of the picture both
show, the `after` window moved by the shift found so far, so the two windowed pictures are the same
picture, moved. On synthetic pictures this is exact to 0.01 px; on the simulator what is left is how
the simulated camera samples sharp edges (±0.1 px).

`confidence` (0..1) is how much the peak stands out on the fully whitened surface, whose peaks are
sharp: 1 - the highest correlation more than `PEAK_GUARD` px from it ÷ the peak's own. Two frames of the same detailed picture give close to 1; an empty gate, or
a move so long that little of the picture is in both frames, gives close to 0. Callers use it, with
`texture_ok`, to refuse rather than to report a made-up distance.

Texture
-------

`texture_ok` looks at the middle half of the image across the film (inside every format's frame, away
from 35 mm perforations, which repeat every 4.75 mm and would let a correlation slip a whole hole), and
asks whether the picture varies along the film by more than live-view noise can: the spread of a
smoothed copy, with each row's own level taken out, against `MIN_TEXTURE` (est.). An empty gate, clear
leader and bare base are even along the film and fail; an exposed frame passes.

Perforations
------------

`perforation_period_px` looks for rows whose brightness repeats along the film with one strong period
(the perforation rows: the holes are bright, the base between them dark), averages them, and finds the
period of their common profile to a small fraction of a pixel from the fundamental of its spectrum. It
needs at least `MIN_PERIODS` whole periods in view. 35 mm perforations are 4.75 mm apart
(`PERFORATION_PITCH_MM`, ISO 1007 / KS), so this gives pixels per mm independent of the transport: an
absolute scale for the steps per millimetre. 120 film has no perforations, and a view cropped inside
the film edges shows none; both give None.

Precision on the simulator (`tests/lr_tests/test_shift.py`): ±0.1 px on clean frames, ±0.2 px with the
estimated live-view noise and blur (est.; to be checked on the D810 bench with real negatives).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import numpy as np

from lobster_roll.advance.motion_check import grey

__all__ = [
    "AXES",
    "LOW_PASS",
    "PASSES",
    "MIN_PERIODS",
    "MIN_TEXTURE",
    "PEAK_GUARD",
    "PERFORATION_PITCH_MM",
    "SUBPIXEL",
    "WHITEN",
    "Shift",
    "perforation_period_px",
    "shift_px",
    "texture_ok",
]

log = logging.getLogger("lobster_roll.calibration.shift")

AXES = ("film", "across")
PERFORATION_PITCH_MM = 4.75  # 35 mm perforations, KS pitch (ISO 1007)

WHITEN = 0.5  # 1: phase correlation, 0: plain correlation (see the module doc)
PASSES = 3  # refinements with the window following the picture
LOW_PASS = 0.35  # Gaussian roll-off of the cross-power spectrum, as a share of the Nyquist frequency (est.)
PEAK_GUARD = 3  # px around the peak left out when looking for the next highest
SUBPIXEL = 0.01  # px: the refinement's resolution
MIN_TEXTURE = 0.012  # est.: spread (0..1) along the film a picture must have to be measured
TEXTURE_SMOOTH = 4  # px: block size of the smoothed copy texture_ok measures (averages noise away)
MIN_PERIODS = 4  # whole perforation periods that must be in view (a 35 mm view shows about 10)
PERIODIC_SHARE = 0.6  # est.: share of a row's varying power its strongest period must hold to be a perforation row
MIN_PERIODIC_ROWS = 3  # rows that must agree on the period


@dataclass(frozen=True)
class Shift:
    """How far the picture moved, in pixels (+: forward along the film, or down across it), and how sure
    the measurement is, 0 (not at all) to 1."""

    px: float
    confidence: float


def _image(frame: Any) -> np.ndarray | None:
    return grey(frame, size=None)


def _oriented(a: np.ndarray, axis: str) -> np.ndarray:
    """`a` with the asked axis as its x axis (columns)."""
    if axis not in AXES:
        raise ValueError(f"axis must be one of {', '.join(AXES)}, not {axis!r}")
    return a if axis == "film" else a.T


def _hann(n: int, lo: float, hi: float) -> np.ndarray:
    """A Hann window over [lo, hi) of n pixels (0 outside it), sampled at pixel centres."""
    t = (np.arange(n) + 0.5 - lo) / (hi - lo)
    return np.where((t >= 0) & (t <= 1), 0.5 - 0.5 * np.cos(2 * np.pi * t), 0.0)


def _cross(a: np.ndarray, b: np.ndarray, wa: np.ndarray, wb: np.ndarray, rows: np.ndarray,
           roll_off: np.ndarray) -> np.ndarray:
    """The half-whitened, low-passed cross-power spectrum of `a` and `b` under their windows along x."""
    cross = np.fft.fft2(b * rows * wb) * np.conj(np.fft.fft2(a * rows * wa))
    return cross / (np.abs(cross) ** WHITEN + 1e-12) * roll_off


def _confidence(cross: np.ndarray, py: int, px: int) -> float:
    """How much the correlation peak at (py, px) stands out on the fully whitened surface, whose peaks
    are sharp: 1 - the highest point more than `PEAK_GUARD` px from it ÷ its own height."""
    sharp = np.real(np.fft.ifft2(cross / (np.abs(cross) + 1e-12)))
    h, w = sharp.shape
    peak = float(sharp[py, px])
    if not np.isfinite(peak) or peak <= 0:
        return 0.0
    near_rows = [(py + i) % h for i in range(-PEAK_GUARD, PEAK_GUARD + 1)]
    near_cols = [(px + i) % w for i in range(-PEAK_GUARD, PEAK_GUARD + 1)]
    sharp[np.ix_(near_rows, near_cols)] = -np.inf
    return float(np.clip(1.0 - max(0.0, float(sharp.max())) / peak, 0.0, 1.0))


def shift_px(before: Any, after: Any, axis: str = "film") -> Shift | None:
    """How far the picture moved from `before` to `after` along `axis` (see the module doc). None when
    either frame is missing or their sizes differ (live view restarted at another size)."""
    a, b = _image(before), _image(after)
    if a is None or b is None or a.shape != b.shape:
        return None
    a, b = _oriented(a, axis), _oriented(b, axis)
    h, w = a.shape
    if h < 4 or w < 8:
        return None
    a = a - a.mean(axis=1, keepdims=True)
    b = b - b.mean(axis=1, keepdims=True)
    rows = np.hanning(h)[:, None]
    ky, kx = np.fft.fftfreq(h)[:, None], np.fft.fftfreq(w)[None, :]
    roll_off = np.exp(-((ky**2 + kx**2) / (2 * (LOW_PASS * 0.5) ** 2)))

    window = np.hanning(w)
    cross = _cross(a, b, window, window, rows, roll_off)
    surface = np.real(np.fft.ifft2(cross))
    if not np.isfinite(surface.max()) or surface.max() <= 0:
        return Shift(0.0, 0.0)
    py, px = np.unravel_index(int(np.argmax(surface)), surface.shape)
    dy = float(py if py <= h // 2 else py - h)
    dx = float(px if px <= w // 2 else px - w)
    confidence = _confidence(cross, int(py), int(px))

    d = _refine(cross, dy, dx)
    for _ in range(PASSES):
        lo, hi = max(0.0, -d), w - max(0.0, d)  # the part of `before` that `after` also shows
        if hi - lo < w / 4:
            break
        cross = _cross(a, b, _hann(w, lo, hi), _hann(w, lo + d, hi + d), rows, roll_off)
        last, d = d, _refine(cross, dy, float(round(d)))
        if abs(d - last) < SUBPIXEL:
            break
    return Shift(d, confidence)


def _refine(cross: np.ndarray, dy: float, dx: float) -> float:
    """The correlation's peak along x near (dy, dx), to `SUBPIXEL` px: the correlation evaluated at
    fractions of a pixel by a direct DFT of `cross` on row dy, in two passes (0.1 px, then `SUBPIXEL`)."""
    h, w = cross.shape
    ky, kx = np.fft.fftfreq(h), np.fft.fftfreq(w)
    line = (cross * np.exp(2j * np.pi * ky * dy)[:, None]).sum(axis=0)  # the cross-power on row dy, per kx

    def best(centre: float, step: float, half: int) -> float:
        xs = centre + step * np.arange(-half, half + 1)
        values = np.real(np.exp(2j * np.pi * np.outer(xs, kx)) @ line)
        i = int(np.argmax(values))
        if 0 < i < len(xs) - 1:  # parabola through the three best samples
            y0, y1, y2 = values[i - 1], values[i], values[i + 1]
            denom = y0 - 2 * y1 + y2
            if denom < 0:
                return float(xs[i] + step * 0.5 * (y0 - y2) / denom)
        return float(xs[i])

    coarse = best(dx, 0.1, 10)
    return best(coarse, SUBPIXEL, 10)


def texture_ok(image: Any, axis: str = "film") -> bool:
    """Whether `image` has enough detail along `axis` to measure a shift (see the module doc). False for
    no image."""
    a = _image(image)
    if a is None:
        return False
    a = _oriented(a, axis)
    h, w = a.shape
    band = a[h // 4: h - h // 4]
    k = TEXTURE_SMOOTH
    hh, ww = band.shape[0] // k * k, band.shape[1] // k * k
    if hh == 0 or ww < 2 * k:
        return False
    smooth = band[:hh, :ww].reshape(hh // k, k, ww // k, k).mean(axis=(1, 3))
    spread = float((smooth - smooth.mean(axis=1, keepdims=True)).std())
    log.debug("texture along the %s: spread %.4f (needs %.4f)", axis, spread, MIN_TEXTURE)
    return spread >= MIN_TEXTURE


def perforation_period_px(image: Any) -> float | None:
    """The 35 mm perforation spacing along the film in pixels, or None when no perforations are in view
    (see the module doc)."""
    a = _image(image)
    if a is None:
        return None
    h, w = a.shape
    if w < 16:
        return None
    rows = a - a.mean(axis=1, keepdims=True)
    window = np.hanning(w)
    power = np.abs(np.fft.rfft(rows * window, axis=1)) ** 2
    lowest = MIN_PERIODS  # bins: at least MIN_PERIODS periods across the image
    highest = w // 6  # periods of at least 6 px
    if highest <= lowest + 1:
        return None
    total = power[:, 1:].sum(axis=1)
    band = power[:, lowest:highest + 1]
    strongest = band.argmax(axis=1) + lowest
    held = np.take_along_axis(power, (strongest[:, None] + np.arange(-1, 2)[None, :]).clip(1, power.shape[1] - 1),
                              axis=1).sum(axis=1)
    share = np.where(total > 0, held / np.maximum(total, 1e-12), 0.0)
    level = rows.std(axis=1)
    periodic = (share >= PERIODIC_SHARE) & (level >= 0.05)
    if periodic.sum() < MIN_PERIODIC_ROWS:
        return None
    bins = strongest[periodic]
    mode = int(np.bincount(bins).argmax())
    agree = periodic.copy()
    agree[periodic] = np.abs(bins - mode) <= 1
    if agree.sum() < MIN_PERIODIC_ROWS:
        return None
    profile = rows[agree].mean(axis=0)
    period = _fundamental(profile * window, w / mode)
    if period is None or w / period < MIN_PERIODS:
        return None
    log.debug("perforations: %d rows, period %.3f px", int(agree.sum()), period)
    return period


def _fundamental(signal: np.ndarray, period: float) -> float | None:
    """The period (px) of `signal`'s strongest frequency near 1 / `period`, refined from the spectrum's
    magnitude at fractions of a bin."""
    w = len(signal)
    x = np.arange(w)
    f = 1.0 / period
    step = 1.0 / w  # one bin
    for _ in range(3):  # each pass: ±1 step in 40ths
        fs = f + step * np.linspace(-1.0, 1.0, 81)
        fs = fs[fs > 0]
        mags = np.abs(np.exp(-2j * np.pi * np.outer(fs, x)) @ signal)
        i = int(np.argmax(mags))
        if 0 < i < len(fs) - 1:
            y0, y1, y2 = mags[i - 1], mags[i], mags[i + 1]
            denom = y0 - 2 * y1 + y2
            f = float(fs[i] + (fs[1] - fs[0]) * 0.5 * (y0 - y2) / denom) if denom < 0 else float(fs[i])
        else:
            f = float(fs[i])
        step /= 20
    return 1.0 / f if f > 0 else None
