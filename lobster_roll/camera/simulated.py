"""The simulated camera: `Camera` looking at a synthetic film strip in the Robolobster's gate.

It renders the strip at the offset a `film_offset_mm()` callable gives, normally
`SimRobolobster.film_offset_mm`, so when the simulated Robolobster moves the film, the frames move in
live view and in the stills. With the two simulators sharing one `FilmTruth`, frame spacing, jams
(the image does not move) and the end of the film (a blank bright gate) can be tested end to end
with no hardware.

    sim = SimRobolobster(clock)
    camera = SimulatedCamera(sim.film_offset_mm)     # the strip is read from sim.film
    jpeg = camera.live_view_frame()                  # or start_live_view(on_frame)
    raw = camera.capture(roll_dir, "frame-01")       # frame-01.DNG

`LOBSTER_ROLL_SIMULATE=1`, or a `socket://` device address (`lobster_roll.simulated_camera()`),
selects it: `camera.list_cameras()` then lists only this camera, and `camera.open()` opens it. The app
gives the backend its film source with `BACKEND.attach(sim)` (the in-process simulator is
`client.transport.sim` from `open_device()`), or through the control port of a simulator reached over
TCP (`lobster_roll.sim.control.attach_camera`); until then the gate is empty. A device with no film
model (the firmware in QEMU) gets `BACKEND.show_test_pattern()`: bars and a label saying so.

What it shows
-------------

The camera looks straight down on the lit gate; the view is `view_mm` (along the film, across it),
centred on the gate centre, and the film's forward travel moves the picture to the right. Where
there is no film the gate is bright and even. On the strip:

* **Frames** (`FilmFormat`): 35 mm is 36 x 24 mm on a 38 mm pitch with two rows of perforations
  (8 per frame, 4.75 mm apart); the 120 formats (6x4.5, 6x6, 6x7, 6x9) are 56 mm across and have no
  perforations, and their pitch varies by camera, so it is the film truth's `pitch_mm` that counts.
  Frame n (1 = the first) is centred in the gate when `film_offset_mm()` is
  `FilmTruth.frame_centre_mm(n)`. Each frame is a different picture, the gaps between them are bare
  base.
* **Base**: the orange mask of NegPy's simulated negative (`negpy_capture.simulated.images`).
* **Leader**: clear and plain, with no frames or perforations.

By default the view is wide enough to show the gaps on both sides of a centred frame. Live view is
lit the same whatever the exposure settings (as on a body with exposure preview off); white balance
tints it, and only it. Stills are DNGs (a Bayer mosaic with NegPy's simulated-camera tags, noise
included) that the DumbConvert engine opens like a camera RAW, exposed by shutter, aperture and ISO.

Frames need not be evenly spaced: a `FilmStrip` carries the film truth's `frame_pitches` and
`pitch_drift_mm_per_frame` (`advance/strip.py`, `frame_centre_mm`), and each frame is drawn centred on
its own centre.

Live-view effects
-----------------

`LiveViewEffects` makes live view less perfect, as a real body's is, for calibration tests. All are off
by default, and then live view is exactly as above:

* `latency_s`: a frame shows the film as it was that long ago (est. 0.1 s, `LATENCY_S`). The camera
  samples the film position every time it renders, so it shows the newest sample at least that old.
* `noise`: Gaussian noise on every live-view frame, its standard deviation as a share of full scale
  (est. 0.01, `NOISE`).
* `blur_px`: a Gaussian blur of that radius in pixels (est. 0.7, `BLUR_PX`). It stands for the lens, so
  with it the picture is also sampled over each pixel's area along the film (`AREA_SAMPLES` samples per
  pixel), as a sensor does, instead of at the pixel's centre: sharp edges do not alias, and a move of a
  fraction of a pixel shows as one.
* `crop`: a tighter view across the film, at 3:2: `"perforations"` leaves out the perforations and
  both film edges (the image area and 1 mm of base on each side), `"edges"` leaves out only both film
  edges (1 mm in from each).

They come from the `effects` argument, or from the film source: `SimRobolobster.camera_options`
(in process) or the control port's `camera` (over TCP), which the control port's `load` sets.
"""

from __future__ import annotations

import io
import logging
import math
import threading
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, cast

import numpy as np
import tifffile
from negpy_capture.simulated import gphoto as sim_gphoto
from negpy_capture.simulated.images import BASE_DENSITY
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from lobster_roll.advance.strip import frame_centre_mm, frame_spacing_mm
from lobster_roll.camera import macos_claim
from lobster_roll.camera.base import (
    APERTURE,
    COLOUR_TEMPERATURE,
    CONTROL_NAMES,
    ISO,
    SHUTTER,
    WHITE_BALANCE,
    CameraError,
    CameraInfo,
    CameraUnavailable,
    Capability,
    CaptureFailed,
    Control,
    ControlRejected,
    FrameCallback,
    LiveViewUnsupported,
    NotRaw,
)
from lobster_roll.device.clock import Clock, RealClock

__all__ = [
    "BACKEND",
    "CROPS",
    "FORMAT_35",
    "FORMATS",
    "MODEL",
    "NO_FILM_MODEL",
    "FilmFormat",
    "FilmStrip",
    "LiveViewEffects",
    "Shot",
    "SimulatedBackend",
    "SimulatedCamera",
    "crop_view_mm",
    "format_for_pitch",
    "test_pattern",
]

log = logging.getLogger("lobster_roll.camera.simulated")

MODEL = "Simulated camera"
DRIVER = "Lobster Roll simulator"
NO_FILM_MODEL = "Test pattern: this device has no film model (QEMU)."

# --- Film ------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class FilmFormat:
    """One film format as the simulated camera draws it. Sizes in mm; `frame_mm` is (along, across)."""

    name: str
    width_mm: float
    frame_mm: tuple[float, float]
    pitch_mm: float
    perforations: bool = False

    @property
    def gap_mm(self) -> float:
        """The bare base between two frames."""
        return self.pitch_mm - self.frame_mm[0]

    def with_pitch(self, pitch_mm: float) -> FilmFormat:
        """This format on another camera's pitch; a pitch shorter than the frame shortens the frame."""
        along = min(self.frame_mm[0], pitch_mm - 1.0)
        return replace(self, pitch_mm=pitch_mm, frame_mm=(along, self.frame_mm[1]))


# 35 mm: 36 x 24 mm frames, 8 perforations per frame (KS: 2.8 x 1.98 mm, 2.0 mm in from the edge).
FORMAT_35 = FilmFormat("35 mm", 35.0, (36.0, 24.0), 38.0, perforations=True)
# 120: 61.5 mm wide (v16 model `filmHeight120`, corrected from 61.0 by LH-AIO, 2026-12-17; only changes
# how the strip is drawn), the image about 56 mm across; the pitch is typical and varies by camera (LH-AIO §2).
FORMATS: tuple[FilmFormat, ...] = (
    FORMAT_35,
    FilmFormat("120 6×4.5", 61.5, (41.5, 56.0), 47.0),
    FilmFormat("120 6×6", 61.5, (56.0, 56.0), 63.0),
    FilmFormat("120 6×7", 61.5, (70.0, 56.0), 77.0),
    FilmFormat("120 6×9", 61.5, (84.0, 56.0), 92.0),
)

PERF_PITCH_MM = 4.75
PERF_SIZE_MM = (2.8, 1.98)  # along, across
PERF_EDGE_MM = 2.0  # from the film's edge to the hole

LIGHT = 1.0  # transmittance of the bare gate
LEADER_T = 0.85  # clear leader: a little less than the bare gate, and neutral


def format_for_pitch(pitch_mm: float) -> FilmFormat:
    """The format whose typical pitch is nearest `pitch_mm`, on that pitch (how a `FilmTruth` is drawn)."""
    nearest = min(FORMATS, key=lambda f: abs(f.pitch_mm - pitch_mm))
    return nearest if nearest.pitch_mm == pitch_mm else nearest.with_pitch(pitch_mm)


@dataclass(frozen=True)
class FilmStrip:
    """The strip in the gate: its format, how long it is, the clear leader spliced on its leading end,
    and `seed`, which picks the pictures."""

    format: FilmFormat = FORMAT_35
    strip_mm: float = 228.0
    leader_mm: float = 0.0
    seed: int = 0
    frame_pitches: tuple[float, ...] = ()  # uneven spacing, as `FilmTruth.frame_pitches`
    pitch_drift_mm_per_frame: float = 0.0

    @property
    def length_mm(self) -> float:
        return self.leader_mm + self.strip_mm

    @property
    def uneven(self) -> bool:
        return bool(self.frame_pitches) or bool(self.pitch_drift_mm_per_frame)

    def centre_mm(self, n: int) -> float:
        """Frame n's centre, in mm from the strip's first end (after the leader)."""
        return frame_centre_mm(n, self.format.pitch_mm, self.frame_pitches, self.pitch_drift_mm_per_frame)

    @property
    def frames(self) -> int:
        """How many whole frames fit on the strip (6 on a 228 mm strip of 35 mm)."""
        f = self.format
        if not self.uneven:
            return max(0, math.floor((self.strip_mm - f.gap_mm / 2 - f.frame_mm[0]) / f.pitch_mm + 1e-9) + 1)
        n = 0
        while self.centre_mm(n + 1) + f.frame_mm[0] / 2 <= self.strip_mm + 1e-9:
            n += 1
        return n

    def slot_ends_mm(self) -> np.ndarray:
        """Where each frame's share of the film ends, from the strip's first end: half-way to the next
        frame's centre (frame n's share runs from end n - 1, or the start, to end n)."""
        f = self.format
        count = self.frames + 1
        return np.array([self.centre_mm(n) + frame_spacing_mm(n, f.pitch_mm, self.frame_pitches,
                                                               self.pitch_drift_mm_per_frame) / 2
                         for n in range(1, count + 1)])

    @classmethod
    def from_truth(cls, truth: Any, seed: int = 0) -> FilmStrip:
        """The strip a `FilmTruth` (or the control port's `truth` film) describes: its format by name when
        it has one, otherwise the one its pitch picks."""
        named = next((f for f in FORMATS if f.name == getattr(truth, "format", None)), None)
        fmt = format_for_pitch(truth.pitch_mm) if named is None else named.with_pitch(truth.pitch_mm)
        pitches = tuple(float(x) for x in getattr(truth, "frame_pitches", None) or ())
        drift = float(getattr(truth, "pitch_drift_mm_per_frame", 0.0) or 0.0)
        return cls(fmt, truth.strip_mm, truth.leader_mm, seed, pitches, drift)


def default_view_mm(fmt: FilmFormat) -> tuple[float, float]:
    """A 3:2 view showing a whole frame and the gaps on both sides of it, 5 mm beyond each."""
    along = max(fmt.pitch_mm + 10.0, 1.5 * (fmt.frame_mm[1] + 4.0))
    return along, along / 1.5


CROPS = ("perforations", "edges")


def crop_view_mm(fmt: FilmFormat, crop: str) -> tuple[float, float]:
    """A tighter 3:2 view (`LiveViewEffects.crop`), still long enough for a whole frame and 1 mm past it.

    `"perforations"`: the image area and 1 mm of base on each side, never reaching the perforations
    (35 mm: 26 mm across). `"edges"`: 1 mm in from each film edge (35 mm: 33 mm across)."""
    if crop == "perforations":
        across = fmt.frame_mm[1] + 2.0
        if fmt.perforations:
            across = min(across, fmt.width_mm - 2 * (PERF_EDGE_MM + PERF_SIZE_MM[1]) - 1.0)
    elif crop == "edges":
        across = fmt.width_mm - 2.0
    else:
        raise ValueError(f"crop must be one of {', '.join(CROPS)}, not {crop!r}")
    return max(1.5 * across, fmt.frame_mm[0] + 2.0), across


# --- Live-view effects -----------------------------------------------------------------------------

LATENCY_S = 0.1  # est.: how far behind the film a body's live view runs
NOISE = 0.01  # est.: noise standard deviation, a share of full scale
BLUR_PX = 0.7  # est.: blur radius in live-view pixels
_EFFECT_LIMITS = {"latency_s": 2.0, "noise": 0.5, "blur_px": 10.0}
_EFFECT_DEFAULTS = {"latency_s": LATENCY_S, "noise": NOISE, "blur_px": BLUR_PX}
_HISTORY = 256  # film-position samples kept for the latency
AREA_SAMPLES = 3  # samples per pixel along the film when the view is blurred (each pixel's area)


@dataclass(frozen=True)
class LiveViewEffects:
    """How far live view falls short of perfect (see the module doc). All off by default."""

    latency_s: float = 0.0
    noise: float = 0.0
    blur_px: float = 0.0
    crop: str | None = None
    seed: int = 0  # picks the noise

    @property
    def off(self) -> bool:
        return self == LiveViewEffects(seed=self.seed)

    @classmethod
    def realistic(cls, crop: str | None = None, seed: int = 0) -> LiveViewEffects:
        """Every effect at its estimate: 0.1 s latency, 1 % noise, 0.7 px blur."""
        return cls(LATENCY_S, NOISE, BLUR_PX, crop, seed)

    @classmethod
    def from_options(cls, options: Mapping[str, object] | None) -> LiveViewEffects:
        """From the control port's `camera` options. `true` for a number takes its estimate; a missing
        key is off. Raises ValueError for an option the camera does not have or a bad value."""
        if not options:
            return cls()
        if not isinstance(options, Mapping):
            raise ValueError("camera options are an object: latency_s, noise, blur_px, crop, seed")
        extra = set(options) - {"latency_s", "noise", "blur_px", "crop", "seed"}
        if extra:
            raise ValueError(f"camera: unknown option(s) {', '.join(sorted(extra))}")
        values: dict[str, Any] = {}
        for key, top in _EFFECT_LIMITS.items():
            v = options.get(key)
            if v is None or v is False:
                continue
            if v is True:
                v = _EFFECT_DEFAULTS[key]
            if isinstance(v, bool) or not isinstance(v, int | float) or not 0 <= v <= top:
                raise ValueError(f"camera: {key} must be a number from 0 to {top:g} (or true), not {v!r}")
            values[key] = float(v)
        crop = options.get("crop")
        if crop is not None and crop not in CROPS:
            raise ValueError(f"camera: crop must be one of {', '.join(CROPS)}, not {crop!r}")
        seed = options.get("seed", 0)
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise ValueError(f"camera: seed must be a whole number, not {seed!r}")
        return cls(crop=crop, seed=seed, **values)

    def to_options(self) -> dict[str, object]:
        """The options that are on, as `from_options` reads them (empty: none)."""
        return {k: v for k, v in asdict(self).items() if v}


# --- Rendering -------------------------------------------------------------------------------------

_SHAPES = 10


def _picture(u: np.ndarray, v: np.ndarray, seed: int) -> np.ndarray:
    """Frame `seed`'s scene (0..1 per channel) at u (along) and v (across), both 0..1 over the frame.

    Like NegPy's simulated negative (a gradient, a ripple and tinted discs), but a function of
    position, so live view and stills of any size show the same picture.
    """
    rng = np.random.default_rng(seed)
    slope, phase = rng.uniform(0.3, 0.6), rng.uniform(0, 2 * np.pi)
    scene = np.repeat((0.2 + slope * u + 0.12 * np.sin(9 * v + phase))[..., None], 3, axis=-1)
    for i in range(_SHAPES):
        cu, cv, r = rng.uniform(0, 1), rng.uniform(0, 1), rng.uniform(0.05, 0.2)
        tint = rng.uniform(-0.35, 0.35, 3) if i < _SHAPES // 2 else np.repeat(rng.uniform(-0.35, 0.35), 3)
        scene[(u - cu) ** 2 + ((v - cv) * 0.67) ** 2 < r * r] += tint
    return np.clip(scene, 0.0, 1.0)


def render(strip: FilmStrip | None, offset_mm: float | None, view_mm: tuple[float, float],
           size: tuple[int, int]) -> np.ndarray:
    """What the camera sees: transmittance (h, w, 3) float32 of the gate, `size` = (h, w).

    `offset_mm` is how far along the film, from its leading edge, the gate centre is
    (`FilmTruth.film_offset_mm`); None or no `strip` is an empty gate.
    """
    h, w = size
    out = np.full((h, w, 3), LIGHT, np.float32)
    if strip is None or offset_mm is None:
        return out
    f = strip.format
    along, across = view_mm
    x = ((np.arange(w) + 0.5) / w - 0.5) * along  # mm from the gate centre, forward is +x
    y = ((np.arange(h) + 0.5) / h - 0.5) * across
    s = offset_mm - x  # mm from the leading edge
    on_film = (s >= 0) & (s <= strip.length_mm)
    rows = np.abs(y) <= f.width_mm / 2
    if not on_film.any() or not rows.any():
        return out

    leader = on_film & (s < strip.leader_mm)
    out[np.ix_(rows, leader)] = LEADER_T
    base = on_film & ~leader
    out[np.ix_(rows, base)] = np.power(10.0, -BASE_DENSITY).astype(np.float32)

    rel = s - strip.leader_mm  # mm into the strip
    if strip.uneven:  # each frame centred on its own centre, its share ending half-way to the next
        n = np.searchsorted(strip.slot_ends_mm(), rel, side="right") + 1
        centres = np.array([strip.centre_mm(k) for k in range(1, strip.frames + 2)])
        u = (rel - centres[np.clip(n, 1, len(centres)) - 1]) / f.frame_mm[0] + 0.5
    else:
        n = np.floor(rel / f.pitch_mm).astype(int) + 1
        u = (rel - (n - 1) * f.pitch_mm - f.gap_mm / 2) / f.frame_mm[0]
    in_frame = base & (u >= 0) & (u <= 1) & (n >= 1) & (n <= strip.frames)
    frame_rows = np.abs(y) <= f.frame_mm[1] / 2
    v = (y[frame_rows] + f.frame_mm[1] / 2) / f.frame_mm[1]
    for frame in np.unique(n[in_frame]):
        cols = in_frame & (n == frame)
        uu, vv = np.meshgrid(u[cols], v)
        density = BASE_DENSITY + 1.6 * _picture(uu, vv, strip.seed * 1000 + int(frame))
        out[np.ix_(frame_rows, cols)] = np.power(10.0, -density).astype(np.float32)

    if f.perforations:
        k = np.floor(rel / PERF_PITCH_MM)
        hole_cols = base & (np.abs(rel - (k + 0.5) * PERF_PITCH_MM) <= PERF_SIZE_MM[0] / 2)
        from_edge = f.width_mm / 2 - np.abs(y)
        hole_rows = (from_edge >= PERF_EDGE_MM) & (from_edge <= PERF_EDGE_MM + PERF_SIZE_MM[1])
        out[np.ix_(hole_rows, hole_cols)] = LIGHT
    return out


_BARS = ((0.75, 0.75, 0.75), (0.75, 0.75, 0.0), (0.0, 0.75, 0.75), (0.0, 0.75, 0.0),
         (0.75, 0.0, 0.75), (0.75, 0.0, 0.0), (0.0, 0.0, 0.75), (0.05, 0.05, 0.05))


def test_pattern(size: tuple[int, int], label: str) -> np.ndarray:
    """What the camera shows when the device has no film model: colour bars over a grey ramp, with
    `label` written across the top. Transmittance (h, w, 3) float32 like `render`, `size` = (h, w)."""
    h, w = size
    out = np.empty((h, w, 3), np.float32)
    split = h * 2 // 3
    cols = np.minimum((np.arange(w) * len(_BARS)) // max(1, w), len(_BARS) - 1)
    out[:split] = np.asarray(_BARS, np.float32)[cols][None, :, :]
    out[split:] = np.linspace(0.0, 1.0, w, dtype=np.float32)[None, :, None]
    img = Image.fromarray((out * 255 + 0.5).astype(np.uint8))
    draw = ImageDraw.Draw(img)
    size_px = max(8, h // 16)
    font = ImageFont.load_default(size=size_px)
    while size_px > 8 and draw.textlength(label, font=font) > 0.92 * w:
        size_px -= 1
        font = ImageFont.load_default(size=size_px)
    band = round(size_px * 1.8)
    draw.rectangle((0, 0, w, band), fill=(0, 0, 0))
    draw.text((w / 2, band / 2), label, fill=(255, 255, 255), font=font, anchor="mm")
    return np.asarray(img, np.float32) / 255.0


# --- Controls --------------------------------------------------------------------------------------

_SHUTTERS = tuple(s for s in sim_gphoto._SHUTTERS if s != "Bulb")  # NegPy's simulated body's speeds
_APERTURES = ("f/2.8", "f/4", "f/5.6", "f/8", "f/11", "f/16", "f/22")
_ISOS = ("100", "200", "400", "800", "1600", "3200")
KELVIN = "Colour temperature"
# White balance -> the gains it puts on live view (R, G, B). The light is daylight-balanced.
_WB_GAINS: dict[str, tuple[float, float, float]] = {
    "Auto": (1.0, 1.0, 1.0),
    "Daylight": (1.0, 1.0, 1.0),
    "Cloudy": (1.08, 1.0, 0.9),
    "Shade": (1.15, 1.0, 0.82),
    "Tungsten": (0.62, 1.0, 1.6),
    "Fluorescent": (0.85, 1.0, 1.25),
    KELVIN: (1.0, 1.0, 1.0),  # from the colour temperature
}
_KELVINS = tuple(str(k) for k in range(2500, 10001, 100))

DEFAULTS: dict[str, str] = {
    SHUTTER: "1/60",
    APERTURE: "f/8",
    ISO: "100",
    WHITE_BALANCE: "Auto",
    COLOUR_TEMPERATURE: "5500",
}
OPTIONS: dict[str, tuple[str, ...]] = {
    SHUTTER: _SHUTTERS,
    APERTURE: _APERTURES,
    ISO: _ISOS,
    WHITE_BALANCE: tuple(_WB_GAINS),
    COLOUR_TEMPERATURE: _KELVINS,
}
LIVE_VIEW_ONLY = frozenset({WHITE_BALANCE, COLOUR_TEMPERATURE})

#: A still at the default settings puts the bare gate at this share of full scale.
_STILL_LEVEL = 0.8
LIVE_VIEW_SIZE = (427, 640)  # h, w at the default 3:2 view
STILL_WIDTH = 3000  # a smaller frame fails NegPy's capture path's minimum RAW size


def _exposure(values: dict[str, str]) -> float:
    """Still exposure relative to the defaults (1/60 s, f/8, ISO 100)."""
    f_number = float(values[APERTURE].removeprefix("f/"))
    return sim_gphoto._seconds(values[SHUTTER]) * 60.0 * (int(values[ISO]) / 100.0) * (8.0 / f_number) ** 2


def _wb_gains(values: dict[str, str]) -> np.ndarray:
    if values[WHITE_BALANCE] == KELVIN:
        k = float(values[COLOUR_TEMPERATURE]) / 5500.0  # a lower setting makes daylight bluer
        return np.array([k**0.9, 1.0, k**-0.9], np.float32)
    return np.array(_WB_GAINS[values[WHITE_BALANCE]], np.float32)


# --- The camera ------------------------------------------------------------------------------------

OffsetSource = Callable[[], float | None]
StripSource = FilmStrip | Callable[[], FilmStrip | None] | None


@dataclass(frozen=True)
class Shot:
    """One still the camera took: where it went and where the film was."""

    path: Path
    film_offset_mm: float | None


def _strip_from_owner(offset: OffsetSource | None) -> Callable[[], FilmStrip | None] | None:
    """For `sim.film_offset_mm` or `truth.film_offset_mm`: read the strip from the same object, live."""
    owner = getattr(offset, "__self__", None)
    if owner is None:
        return None
    if hasattr(owner, "film") and hasattr(owner.film, "pitch_mm"):  # SimRobolobster
        return lambda: FilmStrip.from_truth(owner.film)
    if hasattr(owner, "pitch_mm") and hasattr(owner, "strip_mm"):  # FilmTruth
        return lambda: FilmStrip.from_truth(owner)
    return None


def _effects_from_owner(offset: OffsetSource | None) -> Callable[[], LiveViewEffects] | None:
    """For `sim.film_offset_mm`: read `sim.camera_options` live (the control port's `load` sets them)."""
    owner = getattr(offset, "__self__", None)
    if owner is None or not hasattr(owner, "camera_options"):
        return None
    return lambda: LiveViewEffects.from_options(owner.camera_options)


EffectsSource = LiveViewEffects | Callable[[], LiveViewEffects] | None


class SimulatedCamera:
    """A simulated camera looking at the film in the gate; implements `Camera`.

    `film_offset_mm` gives the offset of the gate centre from the film's leading edge (None: no film).
    `film` is the strip; leave it out when `film_offset_mm` is `sim.film_offset_mm` (or a
    `FilmTruth`'s), and it is read from that film truth at every frame, so a new strip loaded there
    shows up. `view_mm` is the camera's view (along, across); `unavailable` lists controls the body
    reports as unavailable (an aperture on a manual lens, say); `raw=False` makes it shoot JPEG, so
    `capture` raises NotRaw; `live_view=False` is a body without live view. `test_pattern`, a label,
    shows `test_pattern()` instead of any film (a device with no film model). `effects` are the
    live-view effects (`LiveViewEffects`, or a callable giving them); left out, they are read from
    `sim.camera_options` when `film_offset_mm` is `sim.film_offset_mm`, else off. `clock` times the
    latency: the simulator's clock by default, else the wall clock.
    """

    def __init__(
        self,
        film_offset_mm: OffsetSource | None = None,
        *,
        film: StripSource = None,
        view_mm: tuple[float, float] | None = None,
        info: CameraInfo | None = None,
        fps: float = 24.0,
        unavailable: Iterable[str] = (),
        raw: bool = True,
        live_view: bool = True,
        test_pattern: str | None = None,
        effects: EffectsSource = None,
        clock: Clock | None = None,
    ) -> None:
        self.test_pattern = test_pattern
        self._offset = film_offset_mm
        if film is None and film_offset_mm is not None:
            film = _strip_from_owner(film_offset_mm) or FilmStrip()
        self._film = film
        self._effects = effects if effects is not None else _effects_from_owner(film_offset_mm)
        self._clock: Clock = clock or getattr(getattr(film_offset_mm, "__self__", None), "clock", None) or RealClock()
        self._seen: deque[tuple[float, float | None]] = deque(maxlen=_HISTORY)  # (time, film offset) samples
        self._noise_rng: np.random.Generator | None = None
        self._view_mm = view_mm
        info = info or BACKEND.info()
        if not live_view:
            info = replace(info, capabilities=info.capabilities - {Capability.LIVE_VIEW})
        self._info = info
        self.fps = fps
        self.raw = raw
        self._unavailable = frozenset(unavailable)
        unknown = self._unavailable - set(CONTROL_NAMES)
        if unknown:
            raise KeyError(", ".join(sorted(unknown)))
        self._values = dict(DEFAULTS)
        self._lock = threading.RLock()  # controls, rendering state
        self._frame_lock = threading.RLock()  # held while a frame is delivered
        self._on_frame: FrameCallback | None = None
        self._lv_stop: threading.Event | None = None
        self._lv_thread: threading.Thread | None = None
        self._closed = False
        self._fail_next: CameraError | None = None
        #: Every still taken, in order.
        self.shots: list[Shot] = []

    def __repr__(self) -> str:
        return f"SimulatedCamera(offset={self.film_offset_mm()}, closed={self._closed})"

    # ----- what tests read and set ---------------------------------------------------------------

    @property
    def info(self) -> CameraInfo:
        return self._info

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def strip(self) -> FilmStrip | None:
        film = self._film
        return film() if callable(film) else film

    @property
    def effects(self) -> LiveViewEffects:
        """The live-view effects in force now."""
        e = self._effects
        try:
            return (e() if callable(e) else e) or LiveViewEffects()
        except ValueError:  # bad options on the film source: none rather than no live view
            log.exception("the simulated camera's effects cannot be read")
            return LiveViewEffects()

    @property
    def view_mm(self) -> tuple[float, float]:
        if self._view_mm is not None:
            return self._view_mm
        strip = self.strip
        fmt = strip.format if strip is not None else FORMAT_35
        crop = self.effects.crop
        return default_view_mm(fmt) if crop is None else crop_view_mm(fmt, crop)

    def film_offset_mm(self) -> float | None:
        return None if self._offset is None or self.test_pattern is not None else self._offset()

    def _seen_offset(self, latency_s: float) -> float | None:
        """The film offset live view shows now: sampled now, and with a latency the newest sample at
        least `latency_s` old (the oldest kept when none is that old)."""
        now, offset = self._clock.now(), self.film_offset_mm()
        seen = self._seen
        if seen and seen[-1][0] >= now:
            seen.pop()
        seen.append((now, offset))
        if latency_s <= 0:
            seen.clear()
            return offset
        due = now - latency_s + 1e-6  # slack for clock steps that do not add up exactly
        while len(seen) > 1 and seen[1][0] <= due:
            seen.popleft()
        return seen[0][1]

    def _transmittance(self, size: tuple[int, int], latency_s: float = 0.0,
                       oversample: int = 1) -> tuple[np.ndarray, float | None]:
        """What the sensor sees at `size` (h, w), and the film offset it was rendered at. `oversample`
        renders that many samples per pixel along the film and averages them (each pixel's area)."""
        if self.test_pattern is not None:
            return test_pattern(size, self.test_pattern), None
        with self._lock:
            strip, offset, view = self.strip, self._seen_offset(latency_s), self.view_mm
        if oversample <= 1:
            return render(strip, offset, view, size), offset
        h, w = size
        t = render(strip, offset, view, (h, w * oversample))
        return t.reshape(h, w, oversample, t.shape[2]).mean(axis=2), offset

    def px_per_mm(self, width: int | None = None) -> float:
        """Pixels per mm along the film in a live-view frame (or in an image `width` px wide)."""
        return (width or self._live_size()[1]) / self.view_mm[0]

    def fail_next_capture(self, error: CameraError | None = None) -> None:
        """Make the next `capture` raise `error` (default: CaptureFailed), as a body that misfires."""
        self._fail_next = error or CaptureFailed("The camera did not take the picture (simulated failure).")

    def _live_size(self) -> tuple[int, int]:
        along, across = self.view_mm
        w = LIVE_VIEW_SIZE[1]
        return max(1, round(w * across / along)), w

    def _check_open(self) -> None:
        if self._closed:
            raise CameraUnavailable("The camera is not connected. Click Reconnect.")

    # ----- live view -----------------------------------------------------------------------------

    def live_view_frame(self) -> bytes:
        """One live-view frame, rendered now, as JPEG bytes (what `start_live_view` sends), with the
        live-view effects in force."""
        with self._lock:
            values = dict(self._values)
        effects = self.effects
        # Blur is the lens's: it comes before the sensor, so a blurred view is also sampled over each
        # pixel's area along the film, not at its centre (sharp edges would otherwise alias).
        oversample = AREA_SAMPLES if effects.blur_px > 0 else 1
        t, _ = self._transmittance(self._live_size(), effects.latency_s, oversample)
        display = np.clip(t * 0.95 * _wb_gains(values), 0.0, 1.0) ** (1 / 2.2)
        img = Image.fromarray((display * 255 + 0.5).astype(np.uint8))
        if effects.blur_px > 0:
            img = img.filter(ImageFilter.GaussianBlur(effects.blur_px))
        if effects.noise > 0:
            with self._lock:
                if self._noise_rng is None:
                    self._noise_rng = np.random.default_rng(effects.seed)
                noise = self._noise_rng.normal(0.0, effects.noise * 255, (img.height, img.width, 1))
            img = Image.fromarray(np.clip(np.asarray(img, np.float32) + noise, 0, 255).astype(np.uint8))
        out = io.BytesIO()
        img.save(out, "JPEG", quality=92)
        return out.getvalue()

    def start_live_view(self, on_frame: FrameCallback) -> None:
        self._check_open()
        if not self._info.can(Capability.LIVE_VIEW):
            raise LiveViewUnsupported("This camera has no live view over USB.")
        with self._frame_lock:
            self._on_frame = on_frame
            if self._lv_thread is not None and self._lv_thread.is_alive():
                return  # already running: frames go to the new callback
            stop = threading.Event()
            self._lv_stop = stop
            self._lv_thread = threading.Thread(
                target=self._live_loop, args=(stop,), name="simulated-camera-live-view", daemon=True
            )
            self._lv_thread.start()

    def _live_loop(self, stop: threading.Event) -> None:
        interval = 1.0 / self.fps if self.fps > 0 else 0.0
        while not stop.is_set():
            try:
                data = self.live_view_frame()
            except Exception:  # noqa: BLE001 — a film source that fails must not kill the thread silently
                log.exception("simulated live view could not render a frame")
                data = b""
            with self._frame_lock:
                if stop.is_set() or self._on_frame is None:
                    return
                if data:
                    try:
                        self._on_frame(data)
                    except Exception:  # noqa: BLE001 — a failing receiver is not a camera failure
                        log.exception("live-view frame callback failed")
            stop.wait(interval)

    def stop_live_view(self) -> None:
        with self._frame_lock:  # waits for a frame being delivered; none is delivered after this
            self._on_frame = None
            stop, thread = self._lv_stop, self._lv_thread
            self._lv_stop = self._lv_thread = None
        if stop is not None:
            stop.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)

    # ----- controls ------------------------------------------------------------------------------

    def _read(self, name: str) -> Control:
        live_only = name in LIVE_VIEW_ONLY
        if name in self._unavailable:
            return Control.unavailable(name, live_view_only=live_only)
        return Control(name, self._values[name], OPTIONS[name], writable=True, live_view_only=live_only)

    def get_controls(self) -> dict[str, Control]:
        self._check_open()
        with self._lock:
            return {name: self._read(name) for name in CONTROL_NAMES}

    def set_control(self, name: str, value: str) -> Control:
        if name not in CONTROL_NAMES:
            raise KeyError(name)
        self._check_open()
        label = name.replace("_", " ")
        with self._lock:
            current = self._read(name)
            if not current.available:
                raise ControlRejected(f"This camera has no {label} setting over USB.")
            if value not in current.options:
                raise ControlRejected(f"The camera does not offer {value} for its {label}.")
            self._values[name] = value
            return self._read(name)

    # ----- capture -------------------------------------------------------------------------------

    def capture(self, out_dir: Path, stem: str) -> Path:
        self._check_open()
        if self._fail_next is not None:
            error, self._fail_next = self._fail_next, None
            raise error
        if not self.raw:
            raise NotRaw(
                "The camera sent a JPEG or another non-RAW file (simulated). Set its image quality to RAW "
                "only (not RAW + JPEG), then try again."
            )
        with self._lock:
            values = dict(self._values)
        t, offset = self._transmittance(_still_quad(self.view_mm))
        data = _still_dng(t, _exposure(values), len(self.shots))
        path = Path(out_dir) / f"{stem}.DNG"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        except OSError as e:
            raise CaptureFailed(f"The picture could not be saved in {out_dir} ({e}).") from e
        self.shots.append(Shot(path, offset))
        return path

    def close(self) -> None:
        self.stop_live_view()
        self._closed = True


def _still_quad(view_mm: tuple[float, float]) -> tuple[int, int]:
    """The size of one Bayer colour plane of a still: half the sensor's (h, w), both even."""
    w = STILL_WIDTH // 2
    return max(2, round(w * view_mm[1] / view_mm[0])), w


# DNG tags from NegPy's simulated camera, under this camera's name.
_DNG_TAGS = [(50708, "s", 0, MODEL, True) if tag[0] == 50708 else tag for tag in sim_gphoto._DNG_TAGS]


def _still_dng(transmittance: np.ndarray, exposure: float, seed: int) -> bytes:
    """A RGGB mosaic DNG of `transmittance` (one value per 2 x 2 photosites), as NegPy's simulated body writes."""
    black, white = sim_gphoto._BLACK, sim_gphoto._WHITE
    quad = transmittance * (_STILL_LEVEL * exposure)
    h, w = quad.shape[:2]
    cfa = np.empty((2 * h, 2 * w), np.float32)
    cfa[0::2, 0::2], cfa[0::2, 1::2] = quad[..., 0], quad[..., 1]
    cfa[1::2, 0::2], cfa[1::2, 1::2] = quad[..., 1], quad[..., 2]
    counts = cfa * (white - black)
    counts += np.random.default_rng(seed).normal(0.0, 1.0, cfa.shape).astype(np.float32) * np.sqrt(counts + 4.0)
    raw = np.clip(counts + black, 0, white).astype(np.uint16)
    out = io.BytesIO()
    tifffile.imwrite(out, raw, photometric=sim_gphoto._CFA_PHOTOMETRIC, subfiletype=0, extratags=_DNG_TAGS,
                     metadata=None)
    return out.getvalue()


# --- The backend -----------------------------------------------------------------------------------


class SimulatedBackend:
    """The simulated camera as a backend: one camera, listed only with `LOBSTER_ROLL_SIMULATE=1`.

    `attach(source)` sets what every camera it opens looks at: a `SimRobolobster`, a `FilmTruth` or a
    `film_offset_mm` callable; `show_test_pattern(label)` makes it show a labelled test pattern instead. `claimed_by` (process names, as `ps` shows them) makes `open` fail the
    way a camera held by macOS does, with a message naming the app. `camera_options` are passed to
    every `SimulatedCamera` it opens (`raw=False`, `unavailable=(...)`, ...).
    """

    name = "simulated"
    simulated = True

    def __init__(self) -> None:
        self.claimed_by: tuple[str, ...] | None = None
        self.camera_options: dict[str, Any] = {}
        self._offset: OffsetSource | None = None
        self._film: StripSource = None
        self._effects: EffectsSource = None
        self._pattern: str | None = None

    def show_test_pattern(self, label: str = NO_FILM_MODEL) -> None:
        """Show `test_pattern()` with `label` from now on, as for a device with no film model."""
        self._offset, self._film, self._effects, self._pattern = None, None, None, label

    def attach(self, source: Any, film: StripSource = None, effects: EffectsSource = None) -> None:
        """Look at `source`'s film from now on (None: an empty gate). `effects` as `SimulatedCamera`'s."""
        self._pattern = None
        self._effects = effects
        if source is None:
            self._offset, self._film = None, None
        elif callable(source):
            self._offset, self._film = cast(OffsetSource, source), film
        else:  # a SimRobolobster or a FilmTruth
            self._offset, self._film = source.film_offset_mm, film

    def info(self) -> CameraInfo:
        return CameraInfo(MODEL, DRIVER, frozenset(Capability), self.name)

    def list_cameras(self) -> list[CameraInfo]:
        return [self.info()]

    def open(self, info: CameraInfo) -> SimulatedCamera:
        if self.claimed_by is not None:
            raise macos_claim.claimed_error(self.claimed_by)
        options = {"effects": self._effects, **self.camera_options}
        return SimulatedCamera(self._offset, film=self._film, info=info, test_pattern=self._pattern, **options)


BACKEND = SimulatedBackend()
