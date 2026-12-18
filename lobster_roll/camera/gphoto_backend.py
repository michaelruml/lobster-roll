"""The libgphoto2 backend: `Camera` on top of the vendored NegPy driver, `negpy_capture.gphoto.GphotoCamera`.

The driver is wrapped, not copied. It keeps NegPy's guards as they are: the capture target is set to
the body's RAM on open, every still is deleted off the body after download, the event queue is
drained after each shot, and only a RAW file is accepted. Two things change for Lobster Roll:

* **Live view is in memory.** Frames reach `start_live_view`'s callback as JPEG bytes through the
  driver's `on_frame` hook (a local change in `vendor/negpy-capture`, see VENDORED.md); nothing is
  written to or polled from a file.
* **White balance is exposed**, as `white_balance` (`whitebalance`, every PTP body) and
  `colour_temperature` (`colortemperature`: Canon, Sony, Fujifilm, OM System, Panasonic). Both are
  marked live view only: DumbConvert decodes the RAW on the film base's own balance, never the
  camera's, so they only tint the preview. The body's white balance is never changed on open; the
  "Neutral live view" setting (off by default) sets it to daylight, and it is put back on close.

Vendors name a control differently (the aperture is `f-number` on Sony and Panasonic, `aperture` on
Canon, Nikon, Fujifilm and OM System), so each one is looked up on the body once per session, never
assumed. A control the body does not expose is reported unavailable, not raised.

Only one body is opened: libgphoto2 takes the first camera on USB, whatever `CameraInfo.port` says.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lobster_roll.camera import macos_claim
from lobster_roll.camera.base import (
    APERTURE,
    COLOUR_TEMPERATURE,
    CONTROL_NAMES,
    ISO,
    SHUTTER,
    WHITE_BALANCE,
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

__all__ = ["BACKEND", "NEUTRAL_LIVE_VIEW_KEY", "DriverReport", "GphotoBackend", "GphotoSession", "driver_report",
           "library_version", "route_library_log"]

log = logging.getLogger("lobster_roll.camera.gphoto")

#: The setting behind "Neutral live view" (off by default): set the body's white balance to daylight
#: while Lobster Roll holds it, so the preview of the film is not tinted by the camera's auto WB.
NEUTRAL_LIVE_VIEW_KEY = "camera/neutral_live_view"

#: libgphoto2 property names for each control, tried in order; the first the body has wins.
#: No body offers both aperture names.
PROPERTIES: dict[str, tuple[str, ...]] = {
    SHUTTER: ("shutterspeed",),
    APERTURE: ("f-number", "aperture"),
    ISO: ("iso",),
    WHITE_BALANCE: ("whitebalance",),
    COLOUR_TEMPERATURE: ("colortemperature",),
}

#: Controls that change only what live view looks like, never the scan.
LIVE_VIEW_ONLY = frozenset({WHITE_BALANCE, COLOUR_TEMPERATURE})

#: For messages.
LABELS = {
    SHUTTER: "shutter speed",
    APERTURE: "aperture",
    ISO: "ISO",
    WHITE_BALANCE: "white balance",
    COLOUR_TEMPERATURE: "colour temperature",
}

#: The daylight entry of `whitebalance`, as the vendors label it ("Daylight" on PTP, Canon, Nikon,
#: Sony and Panasonic; "Fine Weather" on Fujifilm and OM System bodies).
_DAYLIGHT = re.compile(r"daylight|sunny|fine weather", re.IGNORECASE)

def _neutral_live_view_setting() -> bool:
    """The saved "Neutral live view" setting; off when it was never set or settings cannot be read."""
    from lobster_roll import prefs

    return prefs.flag(NEUTRAL_LIVE_VIEW_KEY)


def _driver() -> Any:
    """The vendored driver module, imported on first use so app start-up never loads libgphoto2."""
    from negpy_capture import gphoto

    return gphoto


def _gp_module() -> Any:
    """python-gphoto2 (or NegPy's simulator under NEGPY_SIMULATE_HARDWARE=1), as the driver picks it."""
    gphoto = _driver()
    try:
        return gphoto._gp()
    except gphoto.CameraUnavailable as e:
        raise CameraUnavailable(f"Camera control needs python-gphoto2, which is not installed ({e}).") from e


def library_version() -> str:
    """python-gphoto2's and libgphoto2's versions, for Copy Diagnostics (lobster_roll.diagnostics)."""
    try:
        import gphoto2
    except ImportError:
        return "python-gphoto2 not available"
    try:
        library = gphoto2.gp_library_version(0)[0]  # pyright: ignore[reportAttributeAccessIssue]  (not in the stubs)
    except Exception:  # noqa: BLE001 — the report must be written whatever the library says
        library = "unknown"
    return f"python-gphoto2 {gphoto2.__version__}, libgphoto2 {library}"


def route_library_log() -> Any:
    """Send libgphoto2's own log to the `gphoto2` Python logger (Robolobster traffic on, see
    lobster_roll.logging_setup). Returns the callback object, which must be kept alive: dropping it
    unregisters the log. None without python-gphoto2."""
    try:
        import gphoto2
    except ImportError:
        return None
    return gphoto2.use_python_logging()


@dataclass(frozen=True)
class DriverReport:
    """What libgphoto2 found in this install (`driver_report()`)."""

    camlibs_dir: str          # where libgphoto2 looks for camera drivers (python-gphoto2 sets CAMLIBS)
    camlibs: int              # camera driver files (.so) there
    iolibs: int               # port driver files (.so) in IOLIBS
    models: int               # camera models libgphoto2 loaded from those drivers
    ports: int                # ports libgphoto2's port drivers list right now (disk, usb, ...)
    library: str              # library_version()
    capture: str              # negpy_capture's version


def driver_report() -> DriverReport:
    """Load libgphoto2's camera and port drivers the way opening a camera does, and count them.

    For the packaged app's bundle check (`LOBSTER_ROLL_CHECK_BUNDLE=1`, lobster_roll.__main__): a
    bundle that lost the camlibs/iolibs tree, or a driver that cannot load, shows up here as 0.
    Raises ImportError without python-gphoto2."""
    import gphoto2
    import negpy_capture  # noqa: F401  (proves the driver package is in the bundle)

    def drivers(variable: str) -> tuple[str, int]:
        folder = Path(os.environ.get(variable, ""))
        return str(folder), len(list(folder.glob("*.so"))) if folder.is_dir() else 0

    camlibs_dir, camlibs = drivers("CAMLIBS")
    _, iolibs = drivers("IOLIBS")
    abilities = gphoto2.CameraAbilitiesList()  # pyright: ignore[reportAttributeAccessIssue]  (not in the stubs)
    abilities.load()
    ports = gphoto2.PortInfoList()  # pyright: ignore[reportAttributeAccessIssue]
    ports.load()
    from importlib.metadata import PackageNotFoundError, version

    try:
        capture = version("negpy-capture")
    except PackageNotFoundError:
        capture = "unknown"
    return DriverReport(camlibs_dir, camlibs, iolibs, abilities.count(), ports.count(), library_version(), capture)


def _capabilities_for(gp: Any, driver: str) -> frozenset[Capability]:
    """What libgphoto2's database says the driver entry can do; everything when it cannot say.

    As in the driver, only absence is acted on: an unlisted body matches the generic PTP entry,
    which claims everything, and a failed lookup must never block a body that would have worked.
    """
    everything = frozenset(Capability)
    try:
        abilities_list = gp.CameraAbilitiesList()
        abilities_list.load()
        abilities = abilities_list[abilities_list.lookup_model(driver)]
        operations = int(abilities.operations)
    except Exception:  # noqa: BLE001 — introspection is advisory
        return everything
    found = set(everything)
    if not operations & gp.GP_OPERATION_CAPTURE_PREVIEW:
        found.discard(Capability.LIVE_VIEW)
    if not operations & gp.GP_OPERATION_CONFIG:
        found.discard(Capability.CONTROLS)
    if not operations & gp.GP_OPERATION_CAPTURE_IMAGE:
        found.discard(Capability.CAPTURE)
    return frozenset(found)


class GphotoBackend:
    """Cameras on USB through libgphoto2. `gp_module` and `neutral_live_view` are injectable for tests."""

    name = "gphoto"
    simulated = False

    def __init__(
        self, gp_module: Any = None, neutral_live_view: Callable[[], bool] = _neutral_live_view_setting
    ) -> None:
        self._gp_module = gp_module
        self._neutral_live_view = neutral_live_view

    @property
    def gp(self) -> Any:
        if self._gp_module is None:
            self._gp_module = _gp_module()
        return self._gp_module

    def list_cameras(self) -> list[CameraInfo]:
        gp = self.gp
        try:
            found = gp.Camera.autodetect()
        except gp.GPhoto2Error as e:
            raise CameraUnavailable(f"libgphoto2 could not look for cameras ({e}).") from e
        cameras = []
        for i in range(found.count()):
            driver = found.get_name(i)
            cameras.append(
                CameraInfo(
                    model=driver,
                    driver=driver,
                    capabilities=_capabilities_for(gp, driver),
                    backend=self.name,
                    port=found.get_value(i),
                )
            )
        return cameras

    def open(self, info: CameraInfo) -> GphotoSession:
        session = GphotoSession(info, gp_module=self.gp)
        session.open()
        if self._neutral_live_view():
            session.set_neutral_live_view(True)
        return session


class GphotoSession:
    """One open libgphoto2 session, implementing `Camera`. Made by `GphotoBackend.open`."""

    def __init__(self, info: CameraInfo, *, gp_module: Any) -> None:
        gphoto = _driver()
        self._gphoto = gphoto
        self._gp = gp_module
        # The driver still publishes its settings JSON (every 2 s while live view runs); keep it, and
        # the unused live-view path, in a folder of this session's own, removed on close.
        self._scratch = Path(tempfile.mkdtemp(prefix="lobster-roll-camera-"))
        self._driver = gphoto.GphotoCamera(
            jpeg_path=str(self._scratch / "live.jpg"),
            settings_path=str(self._scratch / "settings.json"),
            gp_module=gp_module,
            on_frame=self._deliver_frame,
            on_preview_died=self._live_view_stopped,
            on_preview_unusable=self._live_view_stopped,
        )
        self._info = info
        self._frame_lock = threading.RLock()
        self._on_frame: FrameCallback | None = None
        self._names: dict[str, str | None] = {}  # control → this body's property name, once looked up
        self._wb_before: str | None = None  # the body's own white balance, while Neutral live view holds it
        #: Why live view stopped by itself (the body stopped answering, or its stream broke), else None.
        self.live_view_stopped_reason: str | None = None

    # ----- session -------------------------------------------------------------------------------

    @property
    def info(self) -> CameraInfo:
        return self._info

    @property
    def _failures(self) -> tuple[type[BaseException], ...]:
        """What a driver call raises when the body stops answering: libgphoto2's own error, and the
        driver's (it reopens a closed session on demand, which can fail as an open does)."""
        return self._gp.GPhoto2Error, self._gphoto.GphotoError, self._gphoto.CameraUnavailable

    def open(self) -> None:
        gphoto = self._gphoto
        try:
            self._driver.open()
        except gphoto.CameraClaimedError as e:
            claimed = macos_claim.claimed_error()
            log.warning("camera claimed: %s (holders: %s)", e, ", ".join(claimed.holders) or "none found")
            raise claimed from e
        except gphoto.CameraUnavailable as e:
            raise CameraUnavailable(str(e)) from e
        except gphoto.GphotoError as e:
            raise CameraUnavailable(
                f"The camera did not answer. Check the cable and that it is switched on ({e})."
            ) from e
        caps = self._driver.capabilities
        found = set(Capability)
        if not caps.preview:
            found.discard(Capability.LIVE_VIEW)
        if not caps.config:
            found.discard(Capability.CONTROLS)
        self._info = CameraInfo(
            model=self._driver.model or self._info.model,
            driver=caps.driver_model or self._info.driver,
            capabilities=frozenset(found),  # the open session's driver entry is the word that counts
            backend=self._info.backend or GphotoBackend.name,
            port=self._info.port,
        )

    def close(self) -> None:
        self.stop_live_view()
        try:
            if self._wb_before is not None and self._driver.is_open():
                self.set_neutral_live_view(False)
        except Exception as e:  # noqa: BLE001 — teardown must not raise
            log.warning("could not put the white balance back: %s", e)
        self._driver.close()
        shutil.rmtree(self._scratch, ignore_errors=True)

    # ----- live view -----------------------------------------------------------------------------

    def start_live_view(self, on_frame: FrameCallback) -> None:
        with self._frame_lock:
            self._on_frame = on_frame
        self.live_view_stopped_reason = None
        try:
            self._driver.start()
        except self._gphoto.LiveViewUnsupported as e:
            with self._frame_lock:
                self._on_frame = None
            raise LiveViewUnsupported(str(e)) from e
        except self._gphoto.CameraClaimedError as e:  # start() reopens a closed session
            with self._frame_lock:
                self._on_frame = None
            raise macos_claim.claimed_error() from e
        except self._failures as e:
            with self._frame_lock:
                self._on_frame = None
            raise CameraUnavailable(f"Live view did not start ({e}).") from e

    def stop_live_view(self) -> None:
        with self._frame_lock:  # waits for a frame being delivered; none is delivered after this
            self._on_frame = None
        self._driver.stop()

    def _deliver_frame(self, data: bytes) -> None:
        """The driver's on_frame hook, on its preview thread. An empty frame (a stalled magnifier) is dropped."""
        if not data:
            return
        with self._frame_lock:
            if self._on_frame is None:
                return
            try:
                self._on_frame(data)
            except Exception:  # noqa: BLE001 — a failing receiver must not count as a camera failure
                log.exception("live-view frame callback failed")

    def _live_view_stopped(self, reason: str) -> None:
        log.warning("live view stopped: %s", reason)
        self.live_view_stopped_reason = reason
        with self._frame_lock:
            self._on_frame = None

    # ----- controls ------------------------------------------------------------------------------

    def _property(self, name: str) -> str | None:
        """This body's property for control `name`, or None. Looked up once per session."""
        if name in self._names:
            return self._names[name]
        camera = self._driver._require()
        found = None
        for prop in PROPERTIES[name]:
            try:
                camera.get_single_config(prop)
            except self._gp.GPhoto2Error:
                continue
            found = prop
            break
        if found is None:
            log.info("this body has no %s control", LABELS[name])
        self._names[name] = found
        return found

    def _is_range(self, widget: Any) -> bool:
        kind = getattr(self._gp, "GP_WIDGET_RANGE", None)
        return kind is not None and widget.get_type() == kind

    def _read(self, name: str) -> Control:
        """Control `name` as the body reports it now. Call with the driver's lock held."""
        live_only = name in LIVE_VIEW_ONLY
        prop = self._property(name)
        if prop is None:
            return Control.unavailable(name, live_view_only=live_only)
        gphoto = self._gphoto
        widget = self._driver._require().get_single_config(prop)
        options = gphoto._choices(self._gp, widget)
        if self._is_range(widget):
            value = gphoto._safe_value(self._gp, widget)
            shown = None if value is None else f"{float(value):g}"
            return Control(name, shown, (), not widget.get_readonly(), True, live_only)
        if widget.get_type() in (self._gp.GP_WIDGET_RADIO, self._gp.GP_WIDGET_MENU) and not options:
            # Nothing to offer (f-number with a manual lens), and reading the value would crash the process.
            return Control.unavailable(name, live_view_only=live_only)
        value = gphoto._safe_value(self._gp, widget)
        if name == ISO:
            # As NegPy: a scan wants a fixed ISO, so leave out Auto ISO and Sony's multi-frame pseudo-ISOs.
            options = [o for o in options if o.isdigit()] or options
        return Control(name, value, tuple(options), not widget.get_readonly(), True, live_only)

    def get_controls(self) -> dict[str, Control]:
        try:
            with self._driver._lock:
                return {name: self._read(name) for name in CONTROL_NAMES}
        except self._failures as e:
            raise CameraUnavailable(f"The camera stopped answering ({e}).") from e

    def set_control(self, name: str, value: str) -> Control:
        if name not in CONTROL_NAMES:
            raise KeyError(name)
        label = LABELS[name]
        try:
            with self._driver._lock:
                current = self._read(name)
                if not current.available:
                    raise ControlRejected(f"This camera has no {label} setting over USB.")
                if not current.writable:
                    raise ControlRejected(f"The camera does not let Lobster Roll change its {label}.")
                if current.options and value not in current.options:
                    raise ControlRejected(f"The camera does not offer {value} for its {label}.")
                prop = self._property(name)
                assert prop is not None  # noqa: S101 — available implies a property
                if self._is_range(self._driver._require().get_single_config(prop)):
                    try:
                        wanted = float(value)
                    except ValueError:
                        raise ControlRejected(f"{value} is not a number, which the camera's {label} needs.") from None
                    landed = self._driver._set_verified(prop, wanted, match=lambda got: float(got) == wanted)  # pyright: ignore[reportArgumentType]
                else:
                    landed = self._driver._set_verified(prop, value)
                after = self._read(name)
        except self._failures as e:
            raise CameraUnavailable(f"The camera stopped answering ({e}).") from e
        if not landed or not _same(after.value, value):
            raise ControlRejected(f"The camera did not take {value} for its {label}; it still shows {after.value}.")
        return after

    def set_neutral_live_view(self, on: bool) -> bool:
        """Set the body's white balance to daylight (on), or put back what it was (off).

        Returns False when the body has no settable daylight white balance; live view then keeps the
        camera's own. Only the preview changes: the scan is decoded on the film base, not this WB.
        Raises CameraUnavailable when the body stops answering.
        """
        try:
            return self._set_neutral_live_view(on)
        except self._failures as e:
            raise CameraUnavailable(f"The camera stopped answering ({e}).") from e

    def _set_neutral_live_view(self, on: bool) -> bool:
        with self._driver._lock:
            wb = self._read(WHITE_BALANCE)
            if not on:
                before, self._wb_before = self._wb_before, None
                if before is None or wb.value == before:
                    return True
                return self._driver._set_verified("whitebalance", before)
            daylight = next((o for o in wb.options if _DAYLIGHT.search(o)), None)
            if not wb.available or not wb.writable or daylight is None:
                log.info("neutral live view: this body has no daylight white balance to set")
                return False
            if self._wb_before is None:
                self._wb_before = wb.value
            return self._driver._set_verified("whitebalance", daylight)

    # ----- capture -------------------------------------------------------------------------------

    def capture(self, out_dir: Path, stem: str) -> Path:
        gphoto = self._gphoto
        # The driver swaps this placeholder suffix for the camera's own (.NEF, .ARW, .CR3, ...).
        try:
            return Path(self._driver.capture(str(Path(out_dir) / f"{stem}.raw")))
        except gphoto.NotRawError as e:
            raise NotRaw(
                f"The camera sent a JPEG or another non-RAW file ({e}). Set its image quality to RAW only "
                "(not RAW + JPEG), then try again."
            ) from e
        except gphoto.GphotoError as e:
            raise CaptureFailed(f"The camera did not take the picture ({e}).") from e
        except (gphoto.CameraUnavailable, self._gp.GPhoto2Error) as e:  # a closed session failed to reopen
            raise CameraUnavailable(f"The camera stopped answering ({e}).") from e
        except OSError as e:
            raise CaptureFailed(f"The picture could not be saved in {out_dir} ({e}).") from e


def _same(got: str | None, wanted: str) -> bool:
    """Read-back matches the write; a Kelvin value may come back as "5500.0" for "5500"."""
    if got == wanted:
        return True
    try:
        return got is not None and float(got) == float(wanted)
    except ValueError:
        return False


BACKEND = GphotoBackend()
