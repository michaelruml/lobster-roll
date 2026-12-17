"""lobster_roll/capture/camera_worker.py: one camera on its own QThread, results as queued signals.

Run offscreen with the simulated camera (and SimRobolobster where the film has to move). Each test
drives the real worker thread and waits for its signals by spinning the GUI thread's event loop.
"""

import ast
import os
import shutil
import tempfile
import threading
import time
import unittest
from io import BytesIO
from collections.abc import Callable
from pathlib import Path
from typing import cast
from unittest import mock

import numpy as np
from PIL import Image
from PySide6.QtCore import QObject
from PySide6.QtGui import QImage

import support
from lobster_roll import SIMULATE_ENV
from lobster_roll.camera import (
    CONTROL_NAMES,
    ISO,
    WHITE_BALANCE,
    CameraInfo,
    Capability,
    Control,
    NotRaw,
    base,
    macos_claim,
    simulated,
)
from lobster_roll.camera.simulated import SimulatedCamera
from lobster_roll.capture import camera_worker
from lobster_roll.capture.camera_worker import CameraWorker
from lobster_roll.device import protocol as p
from lobster_roll.device.clock import VirtualClock
from lobster_roll.sim.robolobster import DEFAULT_MM_PER_STEP, FilmTruth, SimRobolobster

ROOT = Path(__file__).resolve().parents[2]


def wait_until(cond, timeout: float = 5.0, what: str = "condition") -> None:
    """Spin the GUI thread's event loop until `cond()` holds."""
    end = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > end:
            raise AssertionError(f"timed out waiting for {what}")
        support.qapp.processEvents()
        time.sleep(0.002)


def jpeg(width: int, height: int = 20, level: int = 128) -> bytes:
    out = BytesIO()
    Image.new("RGB", (width, height), (level, level, level)).save(out, "JPEG")
    return out.getvalue()


def grey(image: QImage) -> np.ndarray:
    image = image.convertToFormat(QImage.Format.Format_Grayscale8)
    w, h = image.width(), image.height()
    return np.frombuffer(image.constBits(), np.uint8).reshape(h, image.bytesPerLine())[:, :w].astype(np.float64)


class Recorder(QObject):
    """A GUI-thread receiver of every public signal, noting the thread each one ran on."""

    def __init__(self, worker: CameraWorker) -> None:
        super().__init__()
        self.frames: list[QImage] = []
        self.controls: list[dict] = []
        self.captured: list[Path] = []
        self.errors: list[str] = []
        self.claimed: list[str] = []
        self.opened: list[CameraInfo] = []
        self.closed = 0
        self.live: list[bool] = []
        self.threads: set[str] = set()
        self.slow_s = 0.0  # how long showing a frame takes (a slow paint)
        worker.live_frame.connect(self.on_frame)
        worker.controls_changed.connect(self.on_controls)
        worker.captured.connect(self.on_captured)
        worker.error.connect(self.on_error)
        worker.claimed.connect(self.on_claimed)
        worker.opened.connect(self.on_opened)
        worker.closed.connect(self.on_closed)
        worker.live_view_changed.connect(self.on_live)

    def _note(self) -> None:
        self.threads.add(threading.current_thread().name)

    def on_frame(self, image: QImage) -> None:
        self._note()
        self.frames.append(image)
        if self.slow_s:
            time.sleep(self.slow_s)

    def on_controls(self, controls: dict) -> None:
        self._note()
        self.controls.append(controls)

    def on_captured(self, path: Path) -> None:
        self._note()
        self.captured.append(path)

    def on_error(self, message: str) -> None:
        self._note()
        self.errors.append(message)

    def on_claimed(self, message: str) -> None:
        self._note()
        self.claimed.append(message)

    def on_opened(self, info: CameraInfo) -> None:
        self._note()
        self.opened.append(info)

    def on_closed(self) -> None:
        self._note()
        self.closed += 1

    def on_live(self, running: bool) -> None:
        self._note()
        self.live.append(running)


class FeedCamera(SimulatedCamera):
    """A simulated camera whose live-view frames the test sends by hand, from a thread of its own."""

    feed: Callable[[bytes], None] | None = None
    live_view_stopped_reason: str | None = None  # as the gphoto backend reports live view dying

    def start_live_view(self, on_frame):
        self._check_open()
        self.feed = on_frame

    def stop_live_view(self):
        self.feed = None

    def send(self, *frames: bytes) -> None:
        def run():
            for data in frames:
                assert self.feed is not None
                self.feed(data)

        t = threading.Thread(target=run, name="feed")
        t.start()
        t.join()


class NeutralCamera(SimulatedCamera):
    """A simulated camera with the gphoto backend's Neutral live view switch."""

    def __init__(self) -> None:
        super().__init__()
        self.neutral: list[bool] = []

    def set_neutral_live_view(self, on: bool) -> bool:
        self.neutral.append(on)
        return True


def sim_camera(worker: CameraWorker) -> SimulatedCamera:
    """The worker's open camera, which in these tests is always a SimulatedCamera."""
    return cast(SimulatedCamera, worker.camera)


class WorkerCase(unittest.TestCase):
    sim: SimRobolobster | None = None

    def start_worker(self, camera=None, opener=None) -> tuple[CameraWorker, Recorder]:
        self.cameras: list = []

        def make(info):
            cam = camera if camera is not None else SimulatedCamera(self.sim.film_offset_mm if self.sim else None)
            self.cameras.append(cam)
            return cam

        worker = CameraWorker(opener=opener or make)
        rec = Recorder(worker)
        worker.start()
        self.addCleanup(self._stop, worker)
        return worker, rec

    def _stop(self, worker: CameraWorker) -> None:
        self.assertTrue(worker.shutdown(), "the worker thread did not end")
        support.qapp.processEvents()

    def open(self, worker: CameraWorker, rec: Recorder) -> None:
        opened, controls = len(rec.opened), len(rec.controls)
        worker.open()
        wait_until(lambda: len(rec.opened) > opened and len(rec.controls) > controls, what="opened")

    def tmpdir(self) -> Path:
        d = Path(tempfile.mkdtemp(prefix="lr-camera-worker-"))
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        return d


class SessionTest(WorkerCase):
    def test_open_reports_the_camera_and_its_controls(self):
        worker, rec = self.start_worker()
        self.open(worker, rec)
        self.assertEqual(rec.opened[0].backend, "simulated")
        self.assertTrue(rec.opened[0].can(Capability.LIVE_VIEW))
        self.assertEqual(set(rec.controls[-1]), set(CONTROL_NAMES))
        self.assertIsInstance(rec.controls[-1][ISO], Control)
        self.assertTrue(rec.controls[-1][WHITE_BALANCE].live_view_only)
        self.assertEqual(rec.threads, {"MainThread"})  # every result arrives in the GUI thread

    def test_the_work_runs_on_the_worker_thread(self):
        threads = []

        def opener(info):
            threads.append(threading.current_thread())
            return SimulatedCamera()

        worker, rec = self.start_worker(opener=opener)
        self.open(worker, rec)
        self.assertIsNot(threads[0], threading.main_thread())
        self.assertTrue(worker.thread_running)

    def test_it_owns_exactly_one_camera(self):
        worker, rec = self.start_worker(opener=lambda info: SimulatedCamera())
        self.open(worker, rec)
        first = sim_camera(worker)
        worker.open()
        wait_until(lambda: len(rec.opened) == 2, what="second open")
        self.assertTrue(first.closed)  # opening another closes the first
        self.assertIsNot(worker.camera, first)
        self.assertEqual(rec.closed, 1)

    def test_close_and_shutdown_release_the_camera(self):
        worker, rec = self.start_worker()
        self.open(worker, rec)
        cam = sim_camera(worker)
        worker.close()
        wait_until(lambda: rec.closed == 1, what="closed")
        self.assertTrue(cam.closed)
        self.assertIsNone(worker.camera)
        self.assertTrue(worker.thread_running)  # close keeps the thread

        self.open(worker, rec)
        cam = sim_camera(worker)
        worker.start_live_view()
        wait_until(lambda: rec.frames, what="a frame")
        self.assertTrue(worker.shutdown())
        self.assertTrue(cam.closed)
        self.assertFalse(worker.thread_running)
        support.qapp.processEvents()
        self.assertEqual(rec.closed, 2)
        self.assertEqual(rec.live[-1], False)

    def test_calls_without_a_camera_report_an_error(self):
        worker, rec = self.start_worker()
        worker.start_live_view()
        worker.capture(self.tmpdir(), "frame-01")
        worker.set_control(ISO, "100")
        wait_until(lambda: len(rec.errors) == 3, what="errors")
        self.assertTrue(all(e == "No camera is connected. Click Reconnect." for e in rec.errors))
        self.assertTrue(worker.thread_running)  # the thread survives every failed call

    def test_an_unexpected_failure_is_an_error_not_a_dead_thread(self):
        worker, rec = self.start_worker()
        self.open(worker, rec)
        with (
            mock.patch.object(worker.camera, "get_controls", side_effect=ValueError("bad widget")),
            self.assertLogs("lobster_roll.capture.camera_worker", "ERROR"),
        ):
            worker.refresh_controls()
            wait_until(lambda: rec.errors, what="error")
        self.assertIn("bad widget", rec.errors[0])
        worker.refresh_controls()
        wait_until(lambda: len(rec.controls) == 2, what="controls again")
        self.assertEqual(len(rec.errors), 1)

    def test_calls_made_before_start_run_once_it_starts(self):
        worker = CameraWorker(opener=lambda info: SimulatedCamera())
        rec = Recorder(worker)
        worker.open()
        support.qapp.processEvents()
        self.assertEqual(rec.opened, [])
        worker.start()
        self.addCleanup(self._stop, worker)
        wait_until(lambda: rec.opened, what="opened")


class ClaimedTest(WorkerCase):
    def setUp(self):
        self.addCleanup(setattr, simulated.BACKEND, "claimed_by", simulated.BACKEND.claimed_by)
        patcher = mock.patch.dict(os.environ, {SIMULATE_ENV: "1"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_claimed_camera_names_the_app(self):
        simulated.BACKEND.claimed_by = ("Photos",)
        worker, rec = self.start_worker(opener=base.open)
        worker.open()
        wait_until(lambda: rec.claimed, what="claimed")
        self.assertEqual(rec.claimed, ["Photos is holding the camera. Quit Photos, then click Reconnect."])
        self.assertEqual(rec.errors, [])
        self.assertIsNone(worker.camera)

    def test_the_default_opener_retries_until_the_app_lets_go(self):
        simulated.BACKEND.claimed_by = ("Photos",)
        attempts = []
        real_retry_open = macos_claim.retry_open

        def opener(info):
            attempts.append(simulated.BACKEND.claimed_by)
            if len(attempts) == 2:
                simulated.BACKEND.claimed_by = None  # Photos was quit while it waited
            return base.open(info)

        def retry_open(info, *, stop):
            self.assertIs(stop, worker._stop)  # shutdown() can cut the wait short
            return real_retry_open(info, stop=stop, opener=opener, delays=(0.0, 0.0))

        with mock.patch.object(camera_worker.macos_claim, "retry_open", side_effect=retry_open) as patched:
            worker = CameraWorker()  # the default opener
            rec = Recorder(worker)
            worker.start()
            self.addCleanup(self._stop, worker)
            self.open(worker, rec)
        self.assertEqual(patched.call_count, 1)
        self.assertEqual(attempts, [("Photos",), ("Photos",)])  # claimed once, then free
        self.assertEqual(rec.claimed, [])
        self.assertEqual(rec.opened[0].backend, "simulated")

    def test_shutdown_stops_waiting_for_a_claimed_camera(self):
        simulated.BACKEND.claimed_by = ("Photos",)
        worker = CameraWorker()  # the default opener: retry_open with backoff (0.5, 1, 2, 4 s)
        rec = Recorder(worker)
        worker.start()
        worker.open()
        time.sleep(0.1)
        started = time.monotonic()
        self.assertTrue(worker.shutdown(timeout_ms=3000))
        self.assertLess(time.monotonic() - started, 1.5)
        support.qapp.processEvents()
        self.assertEqual(len(rec.claimed), 1)

    def test_take_from_macos_stays_off_unless_turned_on(self):
        worker, rec = self.start_worker()
        with (
            mock.patch.object(macos_claim, "IS_MACOS", True),
            mock.patch.object(macos_claim, "kill_ptpcamerad") as kill,
        ):
            worker.take_from_macos()
            wait_until(lambda: rec.errors, what="error")
        kill.assert_not_called()
        self.assertIn(macos_claim.TAKE_FROM_MACOS_LABEL, rec.errors[0])
        self.assertIsNone(worker.camera)


class ControlsTest(WorkerCase):
    def test_set_control_reports_what_the_body_reads_back(self):
        worker, rec = self.start_worker()
        self.open(worker, rec)
        worker.set_control(ISO, "400")
        wait_until(lambda: len(rec.controls) == 2, what="controls")
        self.assertEqual(rec.controls[-1][ISO].value, "400")
        self.assertEqual(rec.errors, [])

    def test_a_refused_value_is_an_error_and_the_old_value_is_shown(self):
        worker, rec = self.start_worker()
        self.open(worker, rec)
        before = rec.controls[-1][ISO].value
        worker.set_control(ISO, "12")
        wait_until(lambda: rec.errors and len(rec.controls) == 2, what="refusal")
        self.assertIn("12", rec.errors[0])
        self.assertEqual(rec.controls[-1][ISO].value, before)

    def test_an_unavailable_control_is_reported_not_raised(self):
        worker, rec = self.start_worker(camera=SimulatedCamera(unavailable=("aperture",)))
        self.open(worker, rec)
        self.assertFalse(rec.controls[-1]["aperture"].available)
        self.assertEqual(rec.errors, [])

    def test_neutral_live_view_is_passed_on_where_the_backend_has_it(self):
        cam = NeutralCamera()
        worker, rec = self.start_worker(camera=cam)
        self.open(worker, rec)
        worker.set_neutral_live_view(True)
        wait_until(lambda: len(rec.controls) == 2, what="controls")
        self.assertEqual(cam.neutral, [True])

    def test_neutral_live_view_is_ignored_without_it(self):
        worker, rec = self.start_worker()
        self.open(worker, rec)
        worker.set_neutral_live_view(True)
        worker.refresh_controls()
        wait_until(lambda: len(rec.controls) == 2, what="controls")
        self.assertEqual(rec.errors, [])


class CaptureTest(WorkerCase):
    def test_capture_emits_the_real_path(self):
        worker, rec = self.start_worker()
        self.open(worker, rec)
        out = self.tmpdir()
        worker.capture(out, "frame-01")
        wait_until(lambda: rec.captured, what="captured")
        self.assertEqual(rec.captured, [out / "frame-01.DNG"])
        self.assertTrue(rec.captured[0].is_file())

    def test_capture_during_live_view(self):
        worker, rec = self.start_worker()
        self.open(worker, rec)
        worker.start_live_view()
        wait_until(lambda: rec.frames, what="a frame")
        worker.capture(self.tmpdir(), "frame-01")
        wait_until(lambda: rec.captured, what="captured")
        shown = len(rec.frames)
        wait_until(lambda: len(rec.frames) > shown, what="live view going on")

    def test_a_jpeg_or_a_misfire_is_an_error(self):
        cam = SimulatedCamera()
        worker, rec = self.start_worker(camera=cam)
        self.open(worker, rec)
        cam.raw = False
        worker.capture(self.tmpdir(), "frame-01")
        wait_until(lambda: rec.errors, what="NotRaw")
        self.assertIn("RAW only", rec.errors[0])
        cam.raw = True
        cam.fail_next_capture()
        worker.capture(self.tmpdir(), "frame-02")
        wait_until(lambda: len(rec.errors) == 2, what="CaptureFailed")
        self.assertEqual(rec.captured, [])
        self.assertTrue(issubclass(NotRaw, base.CaptureFailed))


class LiveViewTest(WorkerCase):
    def robolobster(self) -> SimRobolobster:
        mm = (DEFAULT_MM_PER_STEP, DEFAULT_MM_PER_STEP)
        self.sim = SimRobolobster(VirtualClock(), FilmTruth(mm_per_step=mm))
        self.sim.film.leading_edge_mm = self.sim.film.frame_centre_mm(2)
        return self.sim

    def test_frames_arrive_as_qimages_in_the_gui_thread(self):
        worker, rec = self.start_worker()
        self.open(worker, rec)
        worker.start_live_view()
        wait_until(lambda: len(rec.frames) >= 3, what="frames")
        self.assertEqual(rec.live, [True])
        self.assertTrue(worker.live_view_running)
        image = rec.frames[0]
        self.assertFalse(image.isNull())
        self.assertEqual((image.width(), image.height()), (640, 427))
        self.assertEqual(rec.threads, {"MainThread"})

    def test_no_frame_after_stop(self):
        worker, rec = self.start_worker()
        self.open(worker, rec)
        worker.start_live_view()
        wait_until(lambda: rec.frames, what="a frame")
        worker.stop_live_view()
        wait_until(lambda: rec.live == [True, False], what="stopped")
        shown = len(rec.frames)
        end = time.monotonic() + 0.3
        while time.monotonic() < end:
            support.qapp.processEvents()
            time.sleep(0.01)
        self.assertEqual(len(rec.frames), shown)
        worker.start_live_view()  # and it starts again
        wait_until(lambda: len(rec.frames) > shown, what="frames again")

    def test_frames_follow_the_film(self):
        sim = self.robolobster()
        worker, rec = self.start_worker()
        self.open(worker, rec)
        cam = sim_camera(worker)
        worker.start_live_view()
        wait_until(lambda: rec.frames, what="a frame")
        before = grey(rec.frames[-1])

        sim.request(p.Move(id=1, mm=38.0))
        sim.run()
        expected = grey(QImage.fromData(cam.live_view_frame()))
        shown = len(rec.frames)
        wait_until(lambda: len(rec.frames) > shown + 1, what="frames after the move")
        after = grey(rec.frames[-1])
        self.assertLess(np.abs(after - expected).mean(), 1.0)  # live view shows the film where it is now
        self.assertGreater(np.abs(after - before).mean(), 10.0)  # which is not where it was

    def test_latest_frame_only(self):
        """Frames that arrive while one is on its way to the GUI replace each other: only the newest is shown."""
        cam = FeedCamera()
        worker, rec = self.start_worker(camera=cam)
        self.open(worker, rec)
        worker.start_live_view()
        wait_until(lambda: getattr(cam, "feed", None), what="live view on")

        cam.send(jpeg(10))  # decoded at once and posted to the GUI thread, which has not run yet
        wait_until_flag = lambda: worker._in_flight  # noqa: E731
        end = time.monotonic() + 5
        while not wait_until_flag():  # no processEvents: the GUI thread is "busy painting"
            self.assertLess(time.monotonic(), end)
            time.sleep(0.002)
        cam.send(jpeg(11), jpeg(12), jpeg(13))  # arrive while the GUI is busy

        wait_until(lambda: len(rec.frames) == 2, what="two frames")
        end = time.monotonic() + 0.2
        while time.monotonic() < end:
            support.qapp.processEvents()
            time.sleep(0.01)
        self.assertEqual([f.width() for f in rec.frames], [10, 13])  # 11 and 12 were never decoded
        self.assertEqual(worker.frames_dropped, 2)
        self.assertEqual(worker.frames_shown, 2)

    def test_a_slow_gui_never_builds_a_queue(self):
        cam = SimulatedCamera(fps=200.0)
        worker, rec = self.start_worker(camera=cam)
        self.open(worker, rec)
        rec.slow_s = 0.03  # a 30 ms paint: about 33 frames a second at most
        worker.start_live_view()
        time.sleep(0.05)
        end = time.monotonic() + 0.6
        while time.monotonic() < end:
            support.qapp.processEvents()
        worker.stop_live_view()
        wait_until(lambda: rec.live == [True, False], what="stopped")
        self.assertGreater(worker.frames_dropped, 0)
        self.assertLessEqual(len(rec.frames), 0.6 / 0.03 + 2)  # never more than one per paint
        # Once stopped, nothing was left queued behind the last paint.
        shown = len(rec.frames)
        support.qapp.processEvents()
        self.assertLessEqual(len(rec.frames), shown + 1)

    def test_a_bad_frame_is_skipped(self):
        cam = FeedCamera()
        worker, rec = self.start_worker(camera=cam)
        self.open(worker, rec)
        worker.start_live_view()
        wait_until(lambda: getattr(cam, "feed", None), what="live view on")
        with self.assertLogs("lobster_roll.capture.camera_worker", "WARNING"):
            cam.send(b"not a jpeg")
            time.sleep(0.05)
            support.qapp.processEvents()
        cam.send(jpeg(14))
        wait_until(lambda: rec.frames, what="the good frame")
        self.assertEqual(rec.frames[0].width(), 14)

    def test_live_view_that_stops_by_itself_is_reported(self):
        cam = FeedCamera()
        cam.live_view_stopped_reason = None
        with mock.patch.object(camera_worker, "LIVE_VIEW_WATCH_MS", 20):
            worker, rec = self.start_worker(camera=cam)
            self.open(worker, rec)
            worker.start_live_view()
            wait_until(lambda: rec.live == [True], what="live view on")
        cam.live_view_stopped_reason = "the camera stopped answering"
        wait_until(lambda: rec.errors, what="error")
        self.assertIn("the camera stopped answering", rec.errors[0])
        self.assertEqual(rec.live, [True, False])
        self.assertFalse(worker.live_view_running)

    def test_a_body_without_live_view(self):
        worker, rec = self.start_worker(camera=SimulatedCamera(live_view=False))
        self.open(worker, rec)
        worker.start_live_view()
        wait_until(lambda: rec.errors, what="error")
        self.assertIn("no live view", rec.errors[0])
        self.assertEqual(rec.live, [])


class EngineFreeTest(unittest.TestCase):
    def test_the_worker_never_touches_the_engine(self):
        """A camera thread that rendered would make a second NegPy engine (codebase guide §6)."""
        tree = ast.parse((ROOT / "lobster_roll/capture/camera_worker.py").read_text())
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                names.add(node.module or "")
        for name in names:
            for banned in ("dumbconvert", "negpy", "negpy_capture", "gphoto2", "rawpy"):
                self.assertFalse(name == banned or name.startswith(banned + "."), name)


if __name__ == "__main__":
    unittest.main()
