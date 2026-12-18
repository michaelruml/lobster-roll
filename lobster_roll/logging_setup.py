"""Lobster Roll's log and its error reporting, installed once by the launcher (`lobster_roll.__main__`).

    logging_setup.install()     # before DumbConvert's main(): the log file, the switch, the hooks

The log is `lobster-roll.log` in Lobster Roll's own data folder (`QStandardPaths.AppDataLocation`, a
`Lobster Roll` folder), beside the recovery file and the `dumbconvert.log` DumbConvert writes there when
it runs without a console. It rotates at 5 MB and keeps 5 older files (`lobster-roll.log.1` … `.5`).

Everything under the `lobster_roll` logger goes there at INFO, and every other logger's warnings.
The Robolobster's line traffic (`lobster_roll.device`) and the camera's calls (`lobster_roll.camera`,
with libgphoto2's own log when python-gphoto2 is installed) are DEBUG: they are written only while
Settings › About › Robolobster traffic is on (`TRAFFIC_KEY`, read through `lobster_roll.prefs.settings()`).

An exception nobody caught (in a Qt slot, on the GUI thread or on any other thread) is written to the
log with its traceback and shows `CRASH_TOAST` on the window (a Toast, and in the status bar); the app
keeps running.
"""

from __future__ import annotations

import logging
import logging.handlers
import sys
import threading
from pathlib import Path
from types import TracebackType
from typing import Any

from PySide6.QtCore import QObject, Signal

from lobster_roll import prefs

__all__ = [
    "BACKUPS",
    "CRASH_TOAST",
    "LOG_NAME",
    "MAX_BYTES",
    "TRAFFIC_KEY",
    "TRAFFIC_LOGGERS",
    "install",
    "log_dir",
    "log_files",
    "log_path",
    "set_traffic",
    "traffic_on",
    "uninstall",
]

log = logging.getLogger("lobster_roll")

LOG_NAME = "lobster-roll.log"
MAX_BYTES = 5 * 1024 * 1024
BACKUPS = 5
FORMAT = "%(asctime)s %(levelname)-7s %(threadName)s %(name)s: %(message)s"
TRAFFIC_KEY = "diagnostics/robolobster_traffic"
TRAFFIC_LOGGERS = ("lobster_roll.device", "lobster_roll.camera", "gphoto2")
CRASH_TOAST = "Something went wrong. Use Copy Diagnostics in Settings › About and send the file to us."
CRASH_STATUS_MS = 15000

_handler: logging.Handler | None = None
_path: Path | None = None
_previous_hooks: tuple[Any, Any] | None = None
_notifier: _Notifier | None = None
_gphoto_callback: Any = None          # python-gphoto2's log callback while traffic is on (keep it alive)


# --- Where -----------------------------------------------------------------------------------------


def log_dir() -> Path:
    """Lobster Roll's data folder: the folder of DumbConvert's recovery file, under the app's own name."""
    from dumbconvert.app import MainWindow  # tests point its recovery file at a scratch folder

    return MainWindow._recovery_path().parent


def log_path() -> Path:
    return log_dir() / LOG_NAME


def log_files() -> list[Path]:
    """The logs there are, newest first: Lobster Roll's (with its rotated files) and DumbConvert's."""
    folder = log_dir()
    names = [LOG_NAME, *(f"{LOG_NAME}.{i}" for i in range(1, BACKUPS + 1)), "dumbconvert.log", "dumbconvert.old.log"]
    return [folder / n for n in names if (folder / n).is_file()]


# --- Robolobster traffic ---------------------------------------------------------------------------


def traffic_on() -> bool:
    """Settings › About › Robolobster traffic: the device's and the camera's traffic in the log (DEBUG)."""
    return prefs.flag(TRAFFIC_KEY, False)


def set_traffic(on: bool) -> None:
    """Save the switch and apply it to the traffic loggers at once."""
    prefs.settings().setValue(TRAFFIC_KEY, bool(on))
    _apply_traffic(on)


def _apply_traffic(on: bool) -> None:
    global _gphoto_callback
    for name in TRAFFIC_LOGGERS:
        logging.getLogger(name).setLevel(logging.DEBUG if on else logging.NOTSET)
    if not on:
        _gphoto_callback = None       # dropping the callback object unregisters it from libgphoto2
        return
    if _gphoto_callback is None and _handler is not None:
        from lobster_roll.camera.gphoto_backend import route_library_log  # only the backend imports gphoto2

        try:
            _gphoto_callback = route_library_log()
        except Exception as e:  # noqa: BLE001 — the switch must work without libgphoto2's log
            log.warning("libgphoto2's log could not be routed to the log file: %s", e)


# --- Errors nobody caught --------------------------------------------------------------------------


class _Notifier(QObject):
    """Takes a crash notice from any thread to the GUI thread (made on the main thread at install)."""

    crashed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.crashed.connect(show_crash_toast)


def show_crash_toast() -> None:
    """`CRASH_TOAST` on the window: on the Capture page while it shows, else over the photo, and in the
    status bar as well (the photo's toast cannot show on a tab without a photo)."""
    try:
        from PySide6.QtWidgets import QApplication, QMainWindow

        app = QApplication.instance()
        if not isinstance(app, QApplication):
            return
        for w in app.topLevelWidgets():
            if not isinstance(w, QMainWindow) or not w.isVisible():
                continue
            w.statusBar().showMessage(CRASH_TOAST, CRASH_STATUS_MS)
            toast = _toast(w)
            if toast is not None:
                toast.show_text(CRASH_TOAST)
    except Exception:  # noqa: BLE001 — reporting an error must never raise another
        log.exception("could not show the error notice")


def _toast(window: Any) -> Any:
    page = getattr(window, "capture_page", None)
    if page is not None and page.isVisible():
        return page.toast
    toast = getattr(window, "toast", None)
    if toast is not None and toast.parentWidget() is not None and toast.parentWidget().isVisible():
        return toast
    return None


def _report(exc_type: type[BaseException], exc: BaseException, tb: TracebackType | None, where: str) -> None:
    log.critical("unhandled exception %s", where, exc_info=(exc_type, exc, tb))
    if _notifier is not None:
        try:
            _notifier.crashed.emit()
        except RuntimeError:          # the notifier went with the application
            pass


def _excepthook(exc_type: type[BaseException], exc: BaseException, tb: TracebackType | None) -> None:
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc, tb)
        return
    _report(exc_type, exc, tb, "on the main thread")
    previous = _previous_hooks[0] if _previous_hooks is not None else sys.__excepthook__
    if previous is not _excepthook:
        previous(exc_type, exc, tb)                 # the traceback on stderr too, as before


def _thread_excepthook(args: threading.ExceptHookArgs) -> None:
    if args.exc_type is SystemExit:
        return
    name = args.thread.name if args.thread is not None else "?"
    _report(args.exc_type, args.exc_value or args.exc_type(), args.exc_traceback, f"on thread {name}")


# --- Install ---------------------------------------------------------------------------------------


def install(folder: Path | None = None) -> Path | None:
    """Open the log in `folder` (default `log_dir()`), apply the traffic switch and catch every error
    nobody caught. Safe to call twice. Returns the log's path, or None when it cannot be written
    (the app then runs without a log file, the hooks still installed)."""
    global _handler, _path, _previous_hooks, _notifier
    if _handler is not None:
        return _path
    path: Path | None = (folder or log_dir()) / LOG_NAME
    try:
        (folder or log_dir()).mkdir(parents=True, exist_ok=True)
        handler: logging.Handler = logging.handlers.RotatingFileHandler(
            path, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8", delay=True)
    except OSError as e:
        print(f"Lobster Roll: no log file ({e})", file=sys.stderr)
        path, handler = None, logging.NullHandler()
    handler.setFormatter(logging.Formatter(FORMAT))
    handler.setLevel(logging.DEBUG)
    logging.getLogger().addHandler(handler)      # the root logger stays at WARNING for everyone else
    log.setLevel(logging.INFO)
    _handler, _path = handler, path
    _apply_traffic(traffic_on())
    _notifier = _Notifier()
    _previous_hooks = (sys.excepthook, threading.excepthook)
    sys.excepthook = _excepthook
    threading.excepthook = _thread_excepthook
    from lobster_roll import __version__

    log.info("Lobster Roll %s on %s, Python %s; log %s", __version__, sys.platform, sys.version.split()[0], path)
    return path


def uninstall() -> None:
    """Undo `install()` (for the tests): the log file closed, the previous hooks back."""
    global _handler, _path, _previous_hooks, _notifier
    if _handler is not None:
        logging.getLogger().removeHandler(_handler)
        _handler.close()
        _handler = _path = None
    if _previous_hooks is not None:
        sys.excepthook, threading.excepthook = _previous_hooks
        _previous_hooks = None
    _apply_traffic(False)
    log.setLevel(logging.NOTSET)
    _notifier = None
