"""The camera worker: one `Camera`, owned by a `QObject` on its own `QThread`, talking to the GUI through
queued signals.

    worker = CameraWorker()                 # in the GUI thread
    worker.live_frame.connect(viewer.show_frame)
    worker.claimed.connect(page.show_claimed)
    worker.start()                          # starts the thread
    worker.open()                           # the first camera found, with backoff while macOS holds it
    worker.start_live_view()
    worker.set_control("iso", "100")        # controls_changed follows, read back from the body
    worker.capture(roll_dir, "frame-01")    # captured(Path) follows when the RAW is on disk
    worker.shutdown()                       # closes the camera and ends the thread

Every public method only queues work and returns at once; the work runs on the worker thread in the
order it was asked for, and its result comes back as a signal. Camera errors become `error(str)`, a
camera held by another program `claimed(str)`; both carry a sentence the UI can show as it is.

Connect the signals to methods of objects that live in the GUI thread (`page.show_frame`), not to
lambdas or plain functions: PySide runs those in the thread of the worker, which is the camera thread.

The worker never calls the NegPy engine: an engine is made per thread (`dumbconvert.engine`), so a
camera thread that rendered would hold a second one. Rendering stays on DumbConvert's own pools.

Live view is latest-frame-only, like `preview_pending` in DumbConvert's `request_preview`: at most one
frame is on its way to the GUI at a time. Frames the backend sends meanwhile replace each other, and
only the newest is decoded and sent once the GUI has taken the last one, so a ~24 fps body can never
queue frames faster than the GUI paints them.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from functools import partial
from pathlib import Path

from PySide6.QtCore import QObject, QThread, QTimer, Signal, Slot
from PySide6.QtGui import QImage

from lobster_roll.camera import (
    Camera,
    CameraClaimed,
    CameraError,
    CameraInfo,
    CameraUnavailable,
)
from lobster_roll.camera import macos_claim
from lobster_roll.messages import CAMERA_STOPPED, camera_error_text

__all__ = ["LIVE_VIEW_WATCH_MS", "CameraWorker", "Opener"]

log = logging.getLogger("lobster_roll.capture.camera_worker")
# Every call the worker makes on the camera, at DEBUG: in the log only with Settings › About ›
# Robolobster traffic on (lobster_roll.logging_setup). Live-view frames are not logged.
traffic = logging.getLogger("lobster_roll.camera.calls")

#: Opens a camera: `info`, or the first one found when None.
Opener = Callable[[CameraInfo | None], Camera]

#: How often the worker checks whether live view stopped by itself (a body that stopped answering).
LIVE_VIEW_WATCH_MS = 1000

_NOT_OPEN = "No camera is connected. Click Reconnect."


def _call_name(fn: Callable[[], object]) -> str:
    """A queued call as the log shows it: "_set_control('iso', '200')"."""
    if isinstance(fn, partial):
        args = ", ".join(repr(a) for a in fn.args)
        return f"{getattr(fn.func, '__name__', fn.func)}({args})"
    return f"{getattr(fn, '__name__', fn)}()"


class _GuiRelay(QObject):
    """Lives in the thread that made the worker (the GUI thread) and hands each decoded frame on from there.

    `live_frame` is emitted here, so the GUI's slots run before the relay asks for the next frame: that
    is what keeps one frame, not a queue of them, between the camera and the screen.
    """

    def __init__(self, worker: CameraWorker) -> None:
        super().__init__()
        self._worker = worker

    @Slot(object, int)
    def deliver(self, image: QImage, generation: int) -> None:
        self._worker._frame_delivered(image, generation)


class CameraWorker(QObject):
    """Owns exactly one `Camera` on a `QThread` of its own; see the module docstring.

    `opener` opens the camera (default: `macos_claim.retry_open`, which waits and tries again while the
    camera is claimed or not there yet, and gives up at once on `shutdown()`). Tests pass one that
    returns a `SimulatedCamera`.
    """

    #: The newest live-view frame. Emitted in the GUI thread; the next one follows only after its slots return.
    live_frame = Signal(QImage)
    #: Every control (`CONTROL_NAMES` → `Control`) as the body reports it now.
    controls_changed = Signal(dict)
    #: A still is on disk at this path (with the camera's own suffix).
    captured = Signal(Path)
    #: Something failed; a sentence for the UI.
    error = Signal(str)
    #: Another program holds the camera; the sentence names it when it could ("Quit Photos, then ...").
    claimed = Signal(str)
    #: A camera was opened (its `CameraInfo`, with what this session can do).
    opened = Signal(object)
    #: The camera was closed (by `close()`, `shutdown()` or before another one was opened).
    closed = Signal()
    #: Live view started (True) or stopped (False), whether asked for or not.
    live_view_changed = Signal(bool)

    # Internal: run a callable on the worker thread; one decoded frame on its way to the relay.
    _call = Signal(object)
    _frame_decoded = Signal(object, int)
    _frame_waiting = Signal()

    def __init__(self, opener: Opener | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._stop = threading.Event()  # set by shutdown(): an open waiting to try again gives up
        self._opener: Opener = opener or (lambda info: macos_claim.retry_open(info, stop=self._stop))
        self._camera: Camera | None = None
        self._live = False
        self._watch: QTimer | None = None  # made on the worker thread, where it fires

        # Live view: what the backend sent last, and whether a frame is being decoded or shown.
        self._frame_lock = threading.Lock()
        self._pending: bytes | None = None
        self._decode_scheduled = False
        self._in_flight = False
        self._generation = 0  # bumped when live view stops: frames of an earlier run are dropped
        #: Frames the backend sent that were replaced by a newer one before the GUI could take them.
        self.frames_dropped = 0
        #: Frames emitted as `live_frame`.
        self.frames_shown = 0

        self._relay = _GuiRelay(self)  # stays in this (the GUI) thread
        self._frame_decoded.connect(self._relay.deliver)  # queued: emitted on the worker thread
        self._frame_waiting.connect(self._decode_latest)  # queued once the worker is moved
        self._call.connect(self._run)

        self._thread = QThread()
        self._thread.setObjectName("camera-worker")
        self.moveToThread(self._thread)

    # ----- the thread ----------------------------------------------------------------------------

    def start(self) -> None:
        """Start the worker thread. Calls made before this wait in the queue until it runs."""
        if not self._thread.isRunning():
            self._stop.clear()
            self._thread.start()

    def shutdown(self, timeout_ms: int = 5000) -> bool:
        """Close the camera and end the thread; waits up to `timeout_ms`. Call from the GUI thread.

        Returns False when the thread is still busy (a capture or USB call that has not returned): the
        camera is then closed when that call ends.
        """
        if not self._thread.isRunning():
            return True
        self._stop.set()
        self._call.emit(self._finish)
        done = self._thread.wait(timeout_ms)
        if not done:
            log.warning("camera worker did not stop within %d ms", timeout_ms)
        return done

    def _finish(self) -> None:
        self._close()
        if self._watch is not None:  # a timer must be stopped and freed on the thread it runs on
            self._watch.stop()
            self._watch = None
        self._thread.quit()

    @property
    def thread_running(self) -> bool:
        return self._thread.isRunning()

    @property
    def camera(self) -> Camera | None:
        """The open camera, or None. Use it from the worker thread only (or in tests, once idle)."""
        return self._camera

    @property
    def live_view_running(self) -> bool:
        return self._live

    # ----- what the GUI calls (queued, return at once) -------------------------------------------

    def open(self, info: CameraInfo | None = None) -> None:
        """Open `info` (default: the first camera found), closing any camera open now. `opened` follows."""
        self._call.emit(partial(self._open, info, False))

    def take_from_macos(self, info: CameraInfo | None = None) -> None:
        """Open the camera with `macos_claim.take_from_macos()`: experimental, only with its setting on."""
        self._call.emit(partial(self._open, info, True))

    def close(self) -> None:
        """Stop live view and release the camera; `closed` follows. The thread keeps running."""
        self._call.emit(self._close)

    def start_live_view(self) -> None:
        self._call.emit(self._start_live_view)

    def stop_live_view(self) -> None:
        self._call.emit(self._stop_live_view)

    def refresh_controls(self) -> None:
        """Read every control again; `controls_changed` follows."""
        self._call.emit(self._emit_controls)

    def set_control(self, name: str, value: str) -> None:
        """Write one control; `controls_changed` follows with what the body reads back (also after a refusal)."""
        self._call.emit(partial(self._set_control, name, value))

    def set_neutral_live_view(self, on: bool) -> None:
        """Daylight white balance on the body while live view shows (gphoto only; others ignore it)."""
        self._call.emit(partial(self._set_neutral_live_view, on))

    def capture(self, out_dir: Path, stem: str) -> None:
        """Take one still into `out_dir/stem` + the camera's suffix; `captured` follows."""
        self._call.emit(partial(self._capture, Path(out_dir), stem))

    # ----- on the worker thread ------------------------------------------------------------------

    @Slot(object)
    def _run(self, fn: Callable[[], object]) -> None:
        call = _call_name(fn)
        traffic.debug("%s", call)
        try:
            fn()
        except CameraClaimed as e:
            traffic.debug("%s: claimed: %s", call, e)
            self.claimed.emit(camera_error_text(e))
        except CameraError as e:
            traffic.debug("%s: %s: %s", call, type(e).__name__, e)
            self.error.emit(camera_error_text(e))
        except Exception as e:  # noqa: BLE001 — the worker thread must survive any one failed call
            log.exception("camera worker call failed")
            self.error.emit(CAMERA_STOPPED.format(e))

    def _require(self) -> Camera:
        if self._camera is None:
            raise CameraUnavailable(_NOT_OPEN)
        return self._camera

    def _open(self, info: CameraInfo | None, take: bool) -> None:
        self._close()
        if take:
            camera = macos_claim.take_from_macos(info, opener=self._opener)
        else:
            camera = self._opener(info)
        if self._stop.is_set():  # shut down while it was opening
            camera.close()
            return
        self._camera = camera
        self.opened.emit(camera.info)
        self._emit_controls()

    def _close(self) -> None:
        camera, self._camera = self._camera, None
        if camera is None:
            return
        self._stop_live_view(camera)
        try:
            camera.close()
        except Exception:  # noqa: BLE001 — closing must always let go of the camera object
            log.exception("camera close failed")
        self.closed.emit()

    def _start_live_view(self) -> None:
        camera = self._require()
        if self._live:
            return
        camera.start_live_view(self._on_frame)
        self._live = True
        if self._watch is None:
            self._watch = QTimer()  # made here, so it fires on the worker thread
            self._watch.setInterval(LIVE_VIEW_WATCH_MS)
            self._watch.timeout.connect(self._check_live_view)
        self._watch.start()
        self.live_view_changed.emit(True)

    def _stop_live_view(self, camera: Camera | None = None) -> None:
        camera = camera or self._camera
        with self._frame_lock:
            self._generation += 1
            self._pending = None
        if self._watch is not None:
            self._watch.stop()
        if not self._live:
            return
        self._live = False
        if camera is not None:
            try:
                camera.stop_live_view()
            except Exception:  # noqa: BLE001 — stopping must leave the worker in the stopped state
                log.exception("stopping live view failed")
        self.live_view_changed.emit(False)

    def _check_live_view(self) -> None:
        """A backend that stopped live view by itself says why in `live_view_stopped_reason` (gphoto)."""
        reason = getattr(self._camera, "live_view_stopped_reason", None)
        if self._live and reason:
            self._stop_live_view()
            self.error.emit(f"Live view stopped: {reason}. Click Reconnect if it does not come back.")

    def _emit_controls(self) -> None:
        self.controls_changed.emit(self._require().get_controls())

    def _set_control(self, name: str, value: str) -> None:
        camera = self._require()
        try:
            camera.set_control(name, value)
        finally:
            self.controls_changed.emit(camera.get_controls())  # the UI shows what the body has, even after a refusal

    def _set_neutral_live_view(self, on: bool) -> None:
        camera = self._require()
        setter = getattr(camera, "set_neutral_live_view", None)
        if setter is None:
            return
        setter(on)
        self._emit_controls()

    def _capture(self, out_dir: Path, stem: str) -> None:
        self.captured.emit(self._require().capture(out_dir, stem))

    # ----- live-view frames ----------------------------------------------------------------------

    def _on_frame(self, data: bytes) -> None:
        """The backend's frame callback, on its own thread: keep only the newest frame and return."""
        with self._frame_lock:
            if self._pending is not None:
                self.frames_dropped += 1
            self._pending = data
            if self._in_flight or self._decode_scheduled:
                return
            self._decode_scheduled = True
        self._frame_waiting.emit()

    @Slot()
    def _decode_latest(self) -> None:
        """On the worker thread: decode the newest frame and send it to the GUI thread's relay."""
        while True:
            with self._frame_lock:
                self._decode_scheduled = False
                data, self._pending = self._pending, None
                if data is None:
                    return
                self._in_flight = True
                generation = self._generation
            image = QImage.fromData(data)  # a JPEG; Qt finds the format from its header
            if not image.isNull():
                self._frame_decoded.emit(image, generation)
                return
            log.warning("live view: a frame of %d bytes could not be decoded", len(data))
            with self._frame_lock:
                self._in_flight = False

    def _frame_delivered(self, image: QImage, generation: int) -> None:
        """On the GUI thread (from the relay): show the frame, then let the next one through."""
        with self._frame_lock:
            current = generation == self._generation
        if current:
            self.frames_shown += 1
            self.live_frame.emit(image)  # direct: the GUI's slots run now, in this thread
        with self._frame_lock:
            self._in_flight = False
            if self._pending is None or self._decode_scheduled:
                return
            self._decode_scheduled = True
        self._frame_waiting.emit()
