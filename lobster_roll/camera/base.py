"""The backend-neutral camera interface: `CameraInfo`, `Control`, the `Camera` protocol, typed errors and
the backend registry.

App code talks only to this module (through `lobster_roll.camera`). It never imports `gphoto2` or
`negpy_capture` itself: the gphoto backend (`lobster_roll.camera.gphoto_backend`) and the simulated
camera (`lobster_roll.camera.simulated`) implement `Camera` and are reached through the registry.

    info = list_cameras()[0]           # or open() for the first camera found
    camera = open(info)
    camera.start_live_view(on_frame)   # JPEG bytes, in memory, on the backend's thread
    camera.set_control("iso", "100")   # confirmed by reading it back
    raw = camera.capture(roll_dir, "frame-01")   # blocks until the RAW is on disk
    camera.close()

Backends
--------

A backend is an object with a `name`, a `simulated` flag, `list_cameras()` and `open(info)` (see
`Backend`). The built-in ones are registered by module path and imported only when first used, so a
Mac without python-gphoto2 still lists the simulated camera and app start-up never loads libgphoto2.
Each backend module exposes its backend as `BACKEND`.

Vendor SDKs (Canon EDSDK, Sony Camera Remote SDK, Fujifilm X Acquire and the like) can only be added
later, and only as a **separate helper process** with a thin backend here that talks to it: their
licences forbid redistribution or linking into a GPLv3 app, so none of them may ever be imported into
this process or bundled with it.
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Protocol, runtime_checkable

from lobster_roll import SIMULATE_ENV, simulated_camera

__all__ = [
    "APERTURE",
    "COLOUR_TEMPERATURE",
    "CONTROL_NAMES",
    "ISO",
    "SHUTTER",
    "WHITE_BALANCE",
    "Backend",
    "Camera",
    "CameraClaimed",
    "CameraError",
    "CameraInfo",
    "CameraUnavailable",
    "Capability",
    "CaptureFailed",
    "Control",
    "ControlRejected",
    "FrameCallback",
    "LiveViewUnsupported",
    "NotRaw",
    "backend_names",
    "get_backend",
    "list_cameras",
    "open",
    "register_backend",
]

log = logging.getLogger("lobster_roll.camera")

# --- Controls --------------------------------------------------------------------------------------

SHUTTER = "shutter"
APERTURE = "aperture"
ISO = "iso"
WHITE_BALANCE = "white_balance"
COLOUR_TEMPERATURE = "colour_temperature"

#: Every control `Camera.get_controls()` reports, in display order. Backends map them to the body's
#: own names (gphoto: `shutterspeed`, `f-number` or `aperture`, `iso`, `whitebalance`, `colortemperature`).
CONTROL_NAMES: tuple[str, ...] = (SHUTTER, APERTURE, ISO, WHITE_BALANCE, COLOUR_TEMPERATURE)


@dataclass(frozen=True)
class Control:
    """One camera setting as the body reports it now.

    `value` and `options` are the body's own labels (`"1/125"`, `"f/8"`, `"100"`, `"Daylight"`,
    `"5500"`), passed back unchanged to `Camera.set_control`. An empty `options` on a writable control
    means the body takes a free value (a Kelvin field on some bodies).

    A control the body does not expose is still reported, with `available` False, so the UI can grey
    it out: a missing control is a normal state, not an error. `live_view_only` marks settings that
    change only what live view looks like, never the scan (white balance: DumbConvert decodes the RAW
    on the film base's own balance, not the camera's).
    """

    name: str
    value: str | None = None
    options: tuple[str, ...] = ()
    writable: bool = False
    available: bool = True
    live_view_only: bool = False

    @classmethod
    def unavailable(cls, name: str, *, live_view_only: bool = False) -> Control:
        """`name` as reported for a body that does not expose it."""
        return cls(name=name, available=False, live_view_only=live_view_only)


# --- Discovery -------------------------------------------------------------------------------------


class Capability(StrEnum):
    """What a camera can do in this session. A missing one is reported, never attempted."""

    LIVE_VIEW = "live_view"
    CONTROLS = "controls"
    CAPTURE = "capture"


@dataclass(frozen=True)
class CameraInfo:
    """A camera a backend can open: what `list_cameras()` returns and `open()` takes.

    `driver` is the backend's own name for what it matched (for gphoto, the libgphoto2 driver entry,
    which may be the generic "USB PTP Class Camera"); `port` is how the backend finds the body again
    (`usb:020,007`), or None when it has only one.
    """

    model: str
    driver: str
    capabilities: frozenset[Capability] = field(default_factory=frozenset)
    backend: str = ""
    port: str | None = None

    def can(self, capability: Capability) -> bool:
        return capability in self.capabilities


# --- Errors ----------------------------------------------------------------------------------------


class CameraError(RuntimeError):
    """Base of every camera error; `str(error)` is a sentence the UI can show as it is."""


class CameraUnavailable(CameraError):
    """No camera answered, it went away, or the backend it needs is not installed."""


class CameraClaimed(CameraError):
    """The camera is on USB, but another program holds it (libgphoto2 -53 on macOS).

    `holders` names the running programs known to hold or wake the camera, when they were looked up
    (`lobster_roll.camera.macos_claim`); empty when nobody looked or none was found.
    """

    def __init__(self, message: str, holders: Iterable[str] = ()) -> None:
        super().__init__(message)
        self.holders: tuple[str, ...] = tuple(holders)


class LiveViewUnsupported(CameraError):
    """This body (or the USB mode it is in) has no live view. Capture may still work."""


class CaptureFailed(CameraError):
    """A still was not taken, or not downloaded whole."""


class NotRaw(CaptureFailed):
    """The camera sent a JPEG (or another non-RAW file): it is set to JPEG, or to RAW + JPEG."""


class ControlRejected(CameraError):
    """`set_control` did not take: the control is unavailable or read-only, the value is not one of its
    options, or the body still reports another value after the write."""


# --- The camera ------------------------------------------------------------------------------------

#: Receives each live-view frame as the bytes of one complete JPEG.
FrameCallback = Callable[[bytes], None]


@runtime_checkable
class Camera(Protocol):
    """One open camera session. Every backend implements it; nothing else is assumed.

    Methods may block on USB and are meant to be called from one worker thread (the camera worker),
    not the GUI thread. Live-view frames arrive on the backend's own thread.
    """

    @property
    def info(self) -> CameraInfo: ...

    def start_live_view(self, on_frame: FrameCallback) -> None:
        """Start sending frames to `on_frame`, in memory (no files), until `stop_live_view()`.

        `on_frame` runs on the backend's thread and must return quickly: copy the bytes or hand them
        on, never call back into the camera. Raises LiveViewUnsupported for a body without live view.
        """
        ...

    def stop_live_view(self) -> None:
        """Stop live view; no frame is delivered after this returns. Harmless when it is not running."""
        ...

    def get_controls(self) -> dict[str, Control]:
        """Every name in CONTROL_NAMES, mapped to its `Control`; unexposed ones have `available` False."""
        ...

    def set_control(self, name: str, value: str) -> Control:
        """Write `value` and return the control as read back from the body, which must show `value`.

        Raises ControlRejected when it cannot be set, and KeyError for a name not in CONTROL_NAMES.
        """
        ...

    def capture(self, out_dir: Path, stem: str) -> Path:
        """Take one still and block until the RAW is on disk as `out_dir/stem` + the camera's own suffix.

        Returns that real path (`frame-01.NEF`, `frame-01.ARW`, ...). Raises NotRaw when the body sends
        a non-RAW file and CaptureFailed for any other failure.
        """
        ...

    def close(self) -> None:
        """Stop live view and release the camera. Harmless when already closed."""
        ...


# --- Backends --------------------------------------------------------------------------------------


@runtime_checkable
class Backend(Protocol):
    """A source of cameras: libgphoto2, the simulator, and later perhaps a vendor-SDK helper process."""

    name: str
    simulated: bool

    def list_cameras(self) -> list[CameraInfo]:
        """The cameras this backend can open now; raises CameraUnavailable when it cannot look at all."""
        ...

    def open(self, info: CameraInfo) -> Camera:
        """Open `info` (one of this backend's `list_cameras()`) and return the session."""
        ...


# name -> the backend, or the module path that provides it as `BACKEND` (imported on first use).
# Order is the order `list_cameras()` reports cameras in.
_registry: dict[str, Backend | str] = {
    "gphoto": "lobster_roll.camera.gphoto_backend",
    "simulated": "lobster_roll.camera.simulated",
}


def register_backend(name: str, backend: Backend | str) -> None:
    """Add (or replace) a backend: the object itself, or a module path whose `BACKEND` is loaded on first use."""
    _registry[name] = backend


def backend_names() -> list[str]:
    """Every registered backend name, loaded or not."""
    return list(_registry)


def get_backend(name: str) -> Backend:
    """The backend registered as `name`, imported if needed.

    Raises CameraUnavailable when it is not registered or cannot be loaded (for example, python-gphoto2
    is missing).
    """
    entry = _registry.get(name)
    if entry is None:
        raise CameraUnavailable(f'There is no camera backend called "{name}".')
    if isinstance(entry, str):
        try:
            entry = importlib.import_module(entry).BACKEND
        except (ImportError, AttributeError) as e:
            raise CameraUnavailable(f'The "{name}" camera backend could not be loaded ({e}).') from e
        _registry[name] = entry
    return entry


def list_cameras() -> list[CameraInfo]:
    """Every camera the app can use now, from every backend that loads.

    The simulated camera is listed only with `LOBSTER_ROLL_SIMULATE=1` or a `socket://` device address
    (`lobster_roll.simulated_camera()`), and then it is the only one, so a test or a demo never picks
    up a real body by accident. A backend that cannot load or look is
    logged and skipped.
    """
    sim = simulated_camera()
    found: list[CameraInfo] = []
    for name in backend_names():
        try:
            backend = get_backend(name)
            if backend.simulated != sim:
                continue
            found.extend(backend.list_cameras())
        except CameraUnavailable as e:
            log.info("camera backend %s skipped: %s", name, e)
    return found


def open(info: CameraInfo | None = None) -> Camera:
    """Open `info`, or the first camera `list_cameras()` finds.

    Raises CameraUnavailable when there is none, CameraClaimed when another program holds it.
    """
    if info is None:
        cameras = list_cameras()
        if not cameras:
            if simulated_camera():
                raise CameraUnavailable("The simulated camera is not available.")
            raise CameraUnavailable(
                "No camera found. Connect it over USB, switch it on and set its USB mode for remote "
                f"shooting, or set {SIMULATE_ENV}=1 to use the simulated camera."
            )
        info = cameras[0]
    if not info.backend:
        raise CameraUnavailable(f"{info.model} has no backend to open it with.")
    camera = get_backend(info.backend).open(info)
    log.info("camera open: %s (%s, %s)", info.model, info.backend, info.driver)
    return camera
