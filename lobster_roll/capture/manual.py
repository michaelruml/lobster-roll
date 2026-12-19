"""Manual mode: the Capture page's buttons, run on the Robolobster and the camera.

    manual = ManualMode(page, main_window)      # built with the window (hook `capture-tab`)
    # Connect on the page: the Robolobster says hello, then the camera opens and live view starts
    # ← → jog, Space advances one frame, Return captures one into the Manual folder
    manual.shutdown()                           # closes both; also runs when the app quits

Threads. The Robolobster client's blocking calls run on one command thread of their own (`_commands`),
in the order they were asked for: connect, a move and the wait for its end, reset. Stop and Emergency
Stop never wait behind that queue: each runs at once on a short thread of its own. The camera is a
`CameraWorker` on its `QThread`. Every result comes back to the GUI thread as a queued signal of this
object; the client's own callbacks (`on_event`, `on_disconnect`, on its reader thread) only emit one.

Nothing starts until the first Connect: a window that never shows the Capture tab runs no thread and
opens no device.

Set Up Robolobster… opens the set-up dialog (`lobster_roll.calibration.page`) on the same client and the
camera worker's live view; its Advanced… link closes it and opens the measuring Calibration dialog, the
only way to that one. What the set-up measured of the live view (the film across it, `view_mm`) is kept
per camera model and scales the live view's overlay, with the chosen format's frame (`update_overlay`). Check Calibration… opens the check dialog (`check_page`) on the client and live
view. Each runs its own moves while it is open and window-modal.

The words follow the page's rule: the film moves, never a motor; tension is not a control.
"""

from __future__ import annotations

import concurrent.futures
import logging
import re
import threading
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QObject, QTimer, Signal
from PySide6.QtWidgets import QDialog, QFileDialog, QLabel, QPushButton, QWidget

from lobster_roll import DEVICE_NAME, prefs, simulated_camera, simulating
from lobster_roll.advance.strategy import (
    DEFAULT_PRESET,
    PRESETS,
    preset_frames_per_strip,
    preset_pitch_mm,
    selected_preset,
)
from lobster_roll.advance.strip import strip_length_mm
from lobster_roll.camera.base import Capability, CameraInfo
from lobster_roll.capture.camera_worker import CameraWorker, Opener
from lobster_roll.capture.page import CapturePage, moved_text
from lobster_roll.device import open_device
from lobster_roll.device import protocol as p
from lobster_roll.device.client import (
    DeviceCommandError,
    DeviceDisconnectedError,
    DeviceError,
    DeviceRebootedError,
    DeviceTimeoutError,
    Motion,
    RobolobsterClient,
)
from lobster_roll.messages import (
    DISCONNECTED_STATUS,
    DISCONNECTED_TOAST,
    FAULT_NOTE,
    connect_failed_text,
    device_error_text,
    fault_text,
    refusal_text,
    sentence,
)

__all__ = [
    "DEFAULT_PITCH_MM",
    "DISCONNECTED_STATUS",
    "DISCONNECTED_TOAST",
    "MANUAL_DIR_KEY",
    "DeviceFactory",
    "ManualMode",
    "advance_pitch_mm",
    "build_settings_row",
    "default_manual_dir",
    "link_kind",
    "manual_dir",
    "next_stem",
    "set_manual_dir",
    "set_view_mm",
    "short_path",
    "view_mm",
]

log = logging.getLogger("lobster_roll.capture.manual")

#: Opens a client for the Robolobster; takes `on_event` and `on_disconnect` (as `open_device`).
DeviceFactory = Callable[..., RobolobsterClient]

MANUAL_DIR_KEY = "capture/manual_dir"     # where Capture Frame saves single frames ("" or unset: the default)
VIEW_KEY = "capture/view_mm"              # + "/<camera model>": the film across live view, measured by the set-up
DEFAULT_PITCH_MM = PRESETS[DEFAULT_PRESET].pitch_mm     # 38 mm: 35 mm film, the standard pitch
STEM = "frame-"                           # single frames are frame-0001, frame-0002, ...
DIGITS = 4



# --- Settings -------------------------------------------------------------------------------------


def default_manual_dir() -> Path:
    return Path.home() / "Pictures" / "Lobster Roll" / "Manual"


def manual_dir() -> Path:
    """The Manual folder chosen in Settings (default `~/Pictures/Lobster Roll/Manual`)."""
    try:
        value = str(prefs.settings().value(MANUAL_DIR_KEY, "", type=str) or "")
    except Exception as e:  # noqa: BLE001 — a broken store must not stop a capture
        log.warning("could not read %s: %s", MANUAL_DIR_KEY, e)
        value = ""
    return Path(value).expanduser() if value else default_manual_dir()


def set_manual_dir(path: Path | str | None) -> None:
    """Choose the Manual folder; None goes back to the default."""
    prefs.settings().setValue(MANUAL_DIR_KEY, "" if path is None else str(path))


def _view_key(model: str) -> str:
    return f"{VIEW_KEY}/{model.replace('/', '_')}"


def view_mm(model: str | None) -> float | None:
    """The film across this camera's live view in mm, as Set Up Robolobster… measured it; None when it
    has not run with this camera."""
    if not model:
        return None
    try:
        value = prefs.settings().value(_view_key(model), None)
        mm = float(str(value)) if value is not None else None
    except Exception as e:  # noqa: BLE001 — a broken store only loses the overlay's measured scale
        log.warning("could not read the live view's scale for %s: %s", model, e)
        return None
    return mm if mm is not None and mm > 0 else None


def set_view_mm(model: str, mm: float) -> None:
    prefs.settings().setValue(_view_key(model), float(mm))


def advance_pitch_mm() -> float:
    """How far Advance One Frame moves the film: the distance of the format chosen in Settings › Frame
    advance (default 38 mm, 35 mm film). Frame detection, not written yet, moves by it too."""
    return preset_pitch_mm(selected_preset())


_NUMBERED = re.compile(rf"^{re.escape(STEM)}(\d+)(\.|$)", re.IGNORECASE)


def next_stem(folder: Path) -> str:
    """The next free name in `folder`, zero-padded so file-name order is capture order: "frame-0003"."""
    taken = [int(m.group(1)) for f in (folder.iterdir() if folder.is_dir() else ()) if (m := _NUMBERED.match(f.name))]
    return f"{STEM}{max(taken, default=0) + 1:0{DIGITS}d}"


def short_path(path: Path, limit: int = 40) -> str:
    """`path` for a one-line Settings label: the home folder as "~", and only its last folders when
    it is still longer than `limit` ("…/Scans/Manual")."""
    try:
        text = "~/" + path.relative_to(Path.home()).as_posix()
    except ValueError:
        text = path.as_posix()
    parts = path.parts
    for keep in range(len(parts) - 1, 0, -1):
        if len(text) <= limit:
            break
        text = "…/" + "/".join(parts[-keep:])
    return text if len(text) <= limit else "…" + text[-(limit - 1):]


def build_settings_row(row: Callable[..., QLabel], lay, parent: QWidget) -> QPushButton:
    """The "Manual captures" row of Settings › Scanning setup (hook `manual-folder`): where Capture
    Frame saves, and a Choose… button. `row` is the Settings page's own row builder."""
    from dumbconvert.app import button  # the app module imports this one only once it is loaded

    tip = "Where Capture Frame on the Capture tab saves single frames"

    def show(label: QLabel):
        label.setText(short_path(manual_dir()))
        label.setToolTip(f"{tip}: {manual_dir()}")

    def choose():
        folder = QFileDialog.getExistingDirectory(parent, "Save manual captures to", str(manual_dir()))
        if folder:
            set_manual_dir(folder)
            show(about)

    choose_btn = button("Choose…", choose)
    choose_btn.setObjectName("chooseManualDir")
    choose_btn.setToolTip(tip)
    about = row(lay, "Manual captures", "", choose_btn, tip=tip)
    show(about)
    return choose_btn


def link_kind(client: RobolobsterClient | None) -> str | None:
    """What answered hello, for the page's badge: `"simulator"` (its `hw` names the simulator, in process
    or over TCP), `"qemu"` (any other device at a socket:// address: a real Robolobster is on a USB serial
    port, see `lobster_roll.simulated_camera`) or None (a real Robolobster, or nothing connected yet)."""
    if client is None or client.info is None:
        return None
    if client.simulated:
        return "simulator"
    url = getattr(client.transport, "url", None)
    if isinstance(url, str) and url.strip().lower().startswith("socket://"):
        return "qemu"
    return None


# --- Manual mode ----------------------------------------------------------------------------------


class ManualMode(QObject):
    """Runs the Capture page's film-level requests on the Robolobster and the camera; see the module doc.

    `device_factory` makes the client (default: `open_device()`, the simulator with
    `LOBSTER_ROLL_SIMULATE=1`); `camera_opener` opens the camera (default: the camera worker's own).
    Tests pass a factory on a `VirtualClock` and a `SimulatedCamera`.
    """

    #: The Robolobster said hello and the camera is open: a Roll scan can use both.
    devices_ready = Signal()

    # From the device threads to the GUI thread (queued: this object lives in the GUI thread)
    _connected = Signal(object, object)   # HelloReply, StatusReply
    _connect_failed = Signal(str)
    _lost = Signal(str)
    _event = Signal(object)
    _motion_ended = Signal(str, float, object)   # "jog" or "advance", mm, the end event or the error
    _estopped = Signal()
    _reset_done = Signal()
    _failed = Signal(str)

    def __init__(
        self,
        page: CapturePage,
        main_window: QWidget,
        *,
        device_factory: DeviceFactory | None = None,
        camera_opener: Opener | None = None,
    ) -> None:
        super().__init__()
        self.page = page
        self.main_window = main_window
        self._factory: DeviceFactory = device_factory or open_device
        self._camera_opener = camera_opener
        self.client: RobolobsterClient | None = None     # set and replaced on the command thread
        self._client_lock = threading.Lock()             # the client is made once, on whichever thread asks first
        self.simulator: object = None                    # what the Simulator window opens on (see _ensure_client)
        self.camera: CameraWorker | None = None
        self.camera_open = False
        self._camera_opening = False
        self.last_capture: Path | None = None
        self.hello: p.HelloReply | None = None           # the Robolobster's last hello, for Copy Diagnostics
        self.camera_info: CameraInfo | None = None       # the camera last opened, for Copy Diagnostics
        self.calibration: QDialog | None = None          # the Set Up, Calibration or Check Calibration dialog while open
        self._capture_pending = False                    # Capture Frame asked; a Roll scan's stills are not ours
        self._pitch_on_device: float | None = None
        self._commands: concurrent.futures.ThreadPoolExecutor | None = None
        self._closing = False

        page.connect_requested.connect(self.connect_device)
        page.reconnect_requested.connect(self.connect_device)
        page.reset_requested.connect(self.reset)
        page.jog.connect(self.jog)
        page.advance.connect(self.advance)
        page.capture.connect(self.capture)
        page.stop.connect(self.stop)
        page.estop.connect(self.estop)
        page.control_chosen.connect(self.set_control)
        page.open_in_convert.connect(self.open_in_convert)
        page.set_up_requested.connect(self.set_up)
        page.check_calibration_requested.connect(self.check_calibration)
        page.simulator_requested.connect(self.show_simulator)
        page.diagnostics_requested.connect(self.copy_diagnostics)
        page.activated.connect(self.update_overlay)    # the format may have changed in Settings
        page.set_diagnostics_available(True)
        self.update_overlay()

        self._connected.connect(self._on_connected)
        self._connect_failed.connect(self._on_connect_failed)
        self._lost.connect(self._on_lost)
        self._event.connect(self._on_event)
        self._motion_ended.connect(self._on_motion_ended)
        self._estopped.connect(self._on_estopped)
        self._reset_done.connect(self._on_reset_done)
        self._failed.connect(self.page.say)

    # --- Threads ----------------------------------------------------------------------------------

    def _start_threads(self) -> None:
        if self._commands is not None:
            return
        self._commands = concurrent.futures.ThreadPoolExecutor(1, thread_name_prefix="robolobster-commands")
        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)

    def _submit(self, job: Callable[[], None]) -> None:
        self._start_threads()
        assert self._commands is not None
        self._commands.submit(self._guarded, job)

    def _urgent(self, job: Callable[[], None], name: str) -> None:
        """Run `job` now on a thread of its own, ahead of whatever the command thread is waiting for."""
        threading.Thread(target=self._guarded, args=(job,), name=name, daemon=True).start()

    def _guarded(self, job: Callable[[], None]) -> None:
        try:
            job()
        except Exception:  # noqa: BLE001 — a device thread must survive any one failed job
            log.exception("manual mode job failed")
            self._emit(self._failed, f"Something went wrong talking to the {DEVICE_NAME}. Click Reconnect.")

    def _emit(self, signal, *args) -> None:
        """Emit from a device thread; nothing once shut down (the window may already be gone)."""
        if self._closing:
            return
        try:
            signal.emit(*args)
        except RuntimeError:  # this object was deleted with its window
            pass

    def shutdown(self) -> None:
        """Close the Robolobster link and the camera and end their threads."""
        if self._closing:
            return
        self._closing = True
        if self.calibration is not None:
            self.calibration.reject()               # stops a move it has under way; writes nothing
        client = self.client
        if client is not None:
            client.close()                          # fails whatever waits on it, so the jobs end
        if self._commands is not None:
            self._commands.shutdown(wait=True, cancel_futures=True)
        if self.camera is not None:
            self.camera.shutdown()

    # --- Connecting -------------------------------------------------------------------------------

    def connect_device(self) -> None:
        """Connect (or Reconnect): hello to the Robolobster, then open the camera if it is not open."""
        if self._closing or self.page.connecting or self.page.connected:
            return
        self.page.show_connecting()
        self._submit(self._connect_job)

    def _ensure_client(self) -> RobolobsterClient:
        """The client, made now if there is none yet (connecting opens it; making it opens nothing)."""
        with self._client_lock:
            if self.client is None:
                client = self._factory(on_event=self._client_event, on_disconnect=self._client_lost)
                self.simulator = self._attach_simulated_camera(client)
                self.client = client
            return self.client

    def _connect_job(self) -> None:
        client = self.client
        try:
            client = self._ensure_client()
            hello = client.connect()
            status = client.status()
        except DeviceError as e:
            if isinstance(e, DeviceDisconnectedError) and client is not None and not client.connected:
                self.client = None                  # the port is gone: find the device again next time
                client.close()
            self._emit(self._connect_failed, connect_failed_text(e))
            return
        self._pitch_on_device = None
        self._emit(self._connected, hello, status)

    @staticmethod
    def _attach_simulated_camera(client: RobolobsterClient) -> object:
        """With the simulators, the simulated camera looks at the simulated Robolobster's film: the
        in-process one's, or through the control port of one reached at a socket:// address (the
        firmware in QEMU has none, and the camera shows a test pattern).

        Returns what the Simulator window can open on: the in-process `SimRobolobster`, the control
        port's address, or None (a real device, or the firmware in QEMU)."""
        sim = getattr(client.transport, "sim", None)
        url = getattr(client.transport, "url", None)
        if sim is not None and simulating():
            from lobster_roll.camera import simulated

            simulated.BACKEND.attach(sim)
            return sim
        if isinstance(url, str) and url.lower().startswith("socket://") and simulated_camera():
            from lobster_roll.sim import control

            attached = control.attach_camera(url)
            return attached.url if isinstance(attached, control.ControlClient) else None
        return None

    def in_process_simulator(self):
        """The in-process `SimRobolobster` (LOBSTER_ROLL_SIMULATE=1 with no device address), made now if
        Connect was not clicked yet, so film can be loaded first; None in any other mode."""
        from lobster_roll.device import device_address

        if not simulating() or device_address() is not None:
            return None
        try:
            client = self._ensure_client()
        except DeviceError:
            return None
        return getattr(client.transport, "sim", None)

    def show_simulator(self) -> None:
        """Simulator… on the page, or Show Simulator… in the Simulator menu: the Simulator window on
        the simulator this window uses."""
        source = self.simulator if self.simulator is not None else self.in_process_simulator()
        if source is None:
            self.page.say(f"The {DEVICE_NAME} in use is not a simulator.")
            return
        from lobster_roll.sim.window import show_simulator

        show_simulator(source, self.main_window)  # type: ignore[arg-type]  # a SimRobolobster or an address

    def _client_event(self, ev: p.Event) -> None:          # on the client's reader thread
        self._emit(self._event, ev)

    def _client_lost(self, reason: str) -> None:           # on a client thread
        self._emit(self._lost, reason)

    def _on_connected(self, hello: p.HelloReply, status: p.StatusReply) -> None:
        self.hello = hello
        self.page.show_connected(hello)
        client = self.client
        self.page.show_simulator_available(self.simulator is not None and client is not None and client.simulated)
        self.page.show_link_kind(link_kind(client))
        if status.state == p.State.ESTOP:
            self.page.show_estop(True)
        elif status.state == p.State.FAULT:
            self.page.show_estop(True, FAULT_NOTE)
        else:
            self.page.show_estop(False)
        self._open_camera()
        if self.camera_open:
            self.devices_ready.emit()

    def _on_connect_failed(self, text: str) -> None:
        self.page.show_disconnected(lost=self.page.lost)
        self.page.say(text, 0)
        self._open_camera()                         # the camera works without the Robolobster

    def _on_lost(self, reason: str) -> None:
        log.info("%s link lost: %s", DEVICE_NAME, reason)
        self.page.show_disconnected(lost=True)
        self.page.toast.show_text(DISCONNECTED_TOAST)
        self.page.say(DISCONNECTED_STATUS, 0)

    def _on_event(self, ev: p.Event) -> None:
        if isinstance(ev, p.EstopEvent):
            self.page.show_estop(True)
        elif isinstance(ev, p.FaultEvent):
            self.page.show_estop(True, FAULT_NOTE)
            self.page.say(fault_text(ev.code), 0)
        elif isinstance(ev, p.BootEvent) and self.page.connected and not self.page.connecting:
            self.page.show_disconnected(lost=False)
            self.page.say(f"The {DEVICE_NAME} restarted. Connecting again.")
            self.connect_device()

    # --- The film ---------------------------------------------------------------------------------

    def _can_move(self) -> bool:
        client = self.client
        page = self.page
        return (client is not None and client.ready and not client.unverified
                and page.connected and not page.moving and not page.estopped)

    def jog(self, mm: float) -> None:
        """Move the film by `mm` (negative: back; the device finishes every move back going forward)."""
        if not self._can_move():
            return
        self.page.set_moving(True)
        self._submit(lambda: self._motion_job("jog", mm, lambda c: c.move_mm(mm)))

    def advance(self) -> None:
        """Advance the film one frame: the pitch from Settings, sent to the device when it differs."""
        if not self._can_move():
            return
        pitch = advance_pitch_mm()
        self.page.set_moving(True)
        self._submit(lambda: self._motion_job("advance", pitch, lambda c: self._advance(c, pitch)))

    def _advance(self, client: RobolobsterClient, pitch: float) -> Motion:
        if self._pitch_on_device != pitch:
            client.set_config("pitch_mm", pitch)
            self._pitch_on_device = pitch
        return client.advance(1)

    def _motion_job(self, what: str, mm: float, start: Callable[[RobolobsterClient], Motion]) -> None:
        client = self.client
        try:
            if client is None:
                raise DeviceDisconnectedError("not connected")
            result: object = start(client).wait()   # the client's deadlines end it: done, stopped or an error
        except DeviceError as e:
            result = e
        self._emit(self._motion_ended, what, mm, result)

    def _on_motion_ended(self, what: str, mm: float, result: object) -> None:
        self.page.set_moving(False)
        if isinstance(result, p.DoneEvent):
            self.page.say(moved_text(mm) if what == "jog" else f"Advanced the film one frame ({mm:g} mm).")
        elif isinstance(result, p.StoppedEvent):
            if result.reason == "stop":
                self.page.say("Stopped the film.")
            elif result.reason in ("host_timeout", "timeout"):
                self.page.say(fault_text(p.ErrorCode(result.reason.upper())))
        elif isinstance(result, DeviceCommandError):
            self.page.say(refusal_text(result))
        elif isinstance(result, DeviceRebootedError):
            self.page.say(f"The {DEVICE_NAME} restarted during the move. Check where the film is.")
        elif isinstance(result, DeviceTimeoutError):
            self.page.say(f"The {DEVICE_NAME} stopped answering during the move. Click Reconnect.")
        # A lost link (DeviceDisconnectedError) is told by _on_lost.

    def stop(self) -> None:
        client = self.client
        if client is None or not self.page.connected:
            return
        def job():
            self._request(client.stop)
        self._urgent(job, "robolobster-stop")

    def estop(self) -> None:
        """Emergency stop: at once, ahead of anything queued; latched until Reset."""
        client = self.client
        if client is None or not client.connected:
            return

        def job():
            if self._request(client.estop) is not None:
                self._emit(self._estopped)
        self._urgent(job, "robolobster-estop")

    def reset(self) -> None:
        if self.client is None or not self.page.estopped:
            return

        def job():
            client = self.client
            if client is not None and self._request(client.reset) is not None:
                self._emit(self._reset_done)
        self._submit(job)

    def _request(self, call: Callable[[], object]) -> object | None:
        """Run one device request on this thread; a refusal or a lost link becomes a status message."""
        try:
            return call()
        except DeviceCommandError as e:
            self._emit(self._failed, refusal_text(e))
        except DeviceDisconnectedError:
            pass                                    # _on_lost tells
        except DeviceError as e:
            self._emit(self._failed, device_error_text(e))
        return None

    def _on_estopped(self) -> None:
        self.page.show_estop(True)
        self.page.say("Emergency stop: the film stopped at once. Reset to carry on.", 0)

    def _on_reset_done(self) -> None:
        self.page.show_estop(False)
        self.page.say("Reset. The film can move again.")

    # --- Calibration ------------------------------------------------------------------------------

    def set_up(self) -> None:
        """Set Up Robolobster…: open the set-up dialog on the connected Robolobster and live view
        (window-modal, so nothing else moves the film while it runs). Without a camera it opens all the
        same, and says live view is needed."""
        client = self.client
        if self.calibration is not None or client is None or not self._can_move() or self.page.capturing:
            return
        from lobster_roll.calibration.page import SetUpDialog   # it imports this package's page module

        dlg = SetUpDialog(self.main_window, client, self.camera if self.camera_open else None)
        dlg.saved.connect(self._on_calibrated)
        dlg.saved.connect(lambda _block, d=dlg: self._remember_view(d))
        dlg.advanced.connect(self._advanced_later)
        dlg.finished.connect(self._on_calibration_closed)
        self.calibration = dlg
        dlg.open()

    def _advanced_later(self) -> None:
        """Advanced… in the set-up dialog: the measuring wizard, once that dialog has closed."""
        QTimer.singleShot(0, self, self.calibrate)

    def calibrate(self) -> None:
        """Set Up Robolobster › Advanced…: open the measuring Calibration dialog on the connected
        Robolobster (window-modal, so nothing else moves the film while it runs)."""
        client = self.client
        if self.calibration is not None or client is None or not self._can_move() or self.page.capturing:
            return
        from lobster_roll.calibration.page import CalibrationDialog   # it imports this package's page module

        dlg = CalibrationDialog(self.main_window, client)
        dlg.saved.connect(self._on_calibrated)
        dlg.finished.connect(self._on_calibration_closed)
        self.calibration = dlg
        dlg.open()

    def check_calibration(self) -> None:
        """Check Calibration…: advance 5 frames of the strip in the gate and measure the drift in live
        view (window-modal, like Set Up Robolobster…). Needs the camera, for live view."""
        client = self.client
        camera = self.camera
        if (self.calibration is not None or client is None or camera is None or not self.camera_open
                or not self._can_move() or self.page.capturing):
            return
        from lobster_roll.calibration.check_page import CheckCalibrationDialog

        preset = selected_preset()
        pitch = advance_pitch_mm()
        dlg = CheckCalibrationDialog(self.main_window, client, camera, pitch_mm=pitch,
                                     strip_mm=strip_length_mm(preset_frames_per_strip(preset), pitch))
        dlg.checked.connect(self._on_checked)
        dlg.finished.connect(self._on_calibration_closed)
        self.calibration = dlg
        dlg.open()

    def _on_checked(self, summary: str) -> None:
        self.page.say(summary, 0)

    def _on_calibrated(self, _block: str) -> None:
        self.page.show_calibrated(True)
        self.page.say(f"Calibration saved. The {DEVICE_NAME} now moves the film by it.")

    def _remember_view(self, dlg) -> None:
        """The set-up was saved: keep what it measured of live view for this camera, for the overlay."""
        result = dlg.setup.result if dlg.setup is not None else None
        model = self.camera_info.model if self.camera_info is not None and self.camera_open else None
        if result is not None and result.view_mm and model:
            set_view_mm(model, result.view_mm)
        self.update_overlay()

    def update_overlay(self) -> None:
        """The live view's overlay: the frame of the format chosen in Settings, at the scale the set-up
        measured with this camera (else the frame finder's)."""
        model = self.camera_info.model if self.camera_info is not None and self.camera_open else None
        self.page.show_overlay(PRESETS[selected_preset()].frame_mm, view_mm(model))

    def _on_calibration_closed(self, _result: int) -> None:
        dlg, self.calibration = self.calibration, None
        if dlg is not None:
            dlg.deleteLater()

    # --- The camera -------------------------------------------------------------------------------

    def _open_camera(self) -> None:
        if self._closing or self.camera_open or self._camera_opening:
            return
        if self.camera is None:
            self._start_threads()
            cam = CameraWorker(self._camera_opener)
            cam.opened.connect(self._on_camera_opened)
            cam.closed.connect(self._on_camera_closed)
            cam.controls_changed.connect(self.page.show_controls)
            cam.live_frame.connect(self.page.show_frame)
            cam.captured.connect(self._on_captured)
            cam.error.connect(self._on_camera_error)
            cam.claimed.connect(self._on_camera_error)
            cam.start()
            self.camera = cam
        self._camera_opening = True
        self.camera.open()

    def _on_camera_opened(self, info: CameraInfo) -> None:
        self._camera_opening = False
        self.camera_open = True
        self.camera_info = info
        self.page.show_camera(info.model)
        self.update_overlay()
        if info.can(Capability.LIVE_VIEW) and self.camera is not None:
            self.camera.start_live_view()
        client = self.client
        if client is not None and client.ready and self.page.connected:
            self.devices_ready.emit()

    def _on_camera_closed(self) -> None:
        self.camera_open = False
        self.page.show_camera(None)

    def _on_camera_error(self, text: str) -> None:
        self._camera_opening = False
        self._capture_pending = False
        self.page.set_capturing(False)
        self.page.say(text, 0)

    def copy_diagnostics(self) -> None:
        """Copy Diagnostics… on the Robolobster panel: the same zip as in Settings › About."""
        from lobster_roll.diagnostics import copy_diagnostics

        copy_diagnostics(self.main_window)

    def set_control(self, name: str, value: str) -> None:
        if self.camera is not None and self.camera_open:
            self.camera.set_control(name, value)

    def capture(self) -> None:
        """Capture one frame into the Manual folder, as the next zero-padded name."""
        if self.camera is None or not self.camera_open or self.page.capturing or self.page.moving:
            return
        folder = manual_dir()
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            self.page.say(sentence(f"Could not make the Manual folder {folder}: {e.strerror or e}")
                          + " Choose another Manual folder in Settings.", 0)
            return
        self.page.set_capturing(True)
        self._capture_pending = True
        self.camera.capture(folder, next_stem(folder))

    def _on_captured(self, path: Path) -> None:
        if not self._capture_pending:
            return                                  # a Roll scan's frame: the roll job reports it
        self._capture_pending = False
        self.page.set_capturing(False)
        self.last_capture = path
        self.page.show_captured(path)
        self.page.say(f"Saved {path.name} in {path.parent}. Click Open in Convert to convert it.")

    def open_in_convert(self) -> None:
        """Add the last capture to Convert as a single frame, and show the Convert tab."""
        path = self.last_capture
        if path is None:
            return
        self.main_window.add_frames([path])  # type: ignore[attr-defined]
        set_tab = getattr(self.main_window, "set_tab", None)
        if set_tab is not None:
            set_tab(0)
