"""Copy Diagnostics…: one zip to send with a question, from Settings › About (hook `about`) and from the
Capture page's Robolobster panel.

    path = write_zip(Path("~/Desktop/Lobster Roll Diagnostics 2026-12-17.zip"), window)
    copy_diagnostics(window)            # asks where to save it, saves, puts the file on the clipboard

The zip holds the logs (`lobster_roll.logging_setup.log_files()`), `about.txt` (Lobster Roll's,
DumbConvert's and NegPy's versions, the Robolobster's firmware and protocol, the camera model, the
system) and the last roll's `.roll.json`. Never an image: only the files named here are added.

`build_about_rows()` adds the Robolobster traffic switch and the Copy Diagnostics… button to
Settings › About.
"""

from __future__ import annotations

import datetime as dt
import logging
import platform
import sys
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import QMimeData, QUrl
from PySide6.QtWidgets import QApplication, QFileDialog, QLabel, QMainWindow, QMessageBox, QPushButton, QWidget

from lobster_roll import APP_NAME, DEVICE_NAME, __version__, logging_setup
from lobster_roll.capture.roll_job import STATE_FILE, active_roll, roll_dir

__all__ = ["ABOUT_ROWS", "about_text", "build_about_rows", "copy_diagnostics", "default_name", "last_roll_state",
           "write_zip"]

log = logging.getLogger("lobster_roll.diagnostics")

TRAFFIC_TIP = (f"Write every line to and from the {DEVICE_NAME} and every camera call to the log. "
               "Turn it on before you reproduce a problem, then Copy Diagnostics")
DIAGNOSTICS_TIP = f"Save the logs, versions, the {DEVICE_NAME}'s firmware and the camera model in one zip, without images"
ABOUT_ROWS = (("Robolobster traffic", "Detailed device and camera log."),
              ("Diagnostics", "Logs and versions in a zip, to send us."))


def default_name(day: dt.date | None = None) -> str:
    return f"{APP_NAME} Diagnostics {(day or dt.date.today()).isoformat()}.zip"


def _negpy_version() -> str:
    try:
        base = Path(getattr(sys, "_MEIPASS", "")) if getattr(sys, "frozen", False) else \
            Path(__file__).resolve().parent.parent / "vendor" / "negpy"
        return (base / "VERSION").read_text().strip()
    except OSError:
        return "unknown"


def _manual(window: Any) -> Any:
    return getattr(window, "capture_manual", None)


def about_text(window: Any = None) -> str:
    """What runs where: versions, the Robolobster and the camera as Manual mode last saw them."""
    import dumbconvert

    manual = _manual(window)
    hello = getattr(manual, "hello", None)
    camera = getattr(manual, "camera_info", None)
    if hello is not None:
        device = (f"firmware {hello.fw}, protocol {hello.proto}, hardware {hello.hw}, serial {hello.serial}, "
                  f"{'calibrated' if hello.calibrated else 'not calibrated'}, caps {', '.join(hello.caps) or 'none'}")
    else:
        device = "not connected since the app started"
    cam = f"{camera.model} (driver {camera.driver}, backend {camera.backend or '?'})" if camera is not None else "none opened"
    from lobster_roll.camera.gphoto_backend import library_version  # only the backend imports gphoto2

    gp = library_version()
    try:
        from importlib.metadata import version

        capture_version = version("negpy-capture")
    except Exception:  # noqa: BLE001
        capture_version = "not available"
    mac = platform.mac_ver()[0]
    lines = [
        f"{APP_NAME} {__version__}",
        f"DumbConvert {dumbconvert.__version__}",
        f"NegPy {_negpy_version()}",
        f"negpy_capture {capture_version}",
        gp,
        f"{DEVICE_NAME}: {device}",
        f"Camera: {cam}",
        f"Robolobster traffic logging: {'on' if logging_setup.traffic_on() else 'off'}",
        f"System: {'macOS ' + mac if mac else platform.platform()} ({platform.machine()})",
        f"Python {sys.version.split()[0]}{', packaged' if getattr(sys, 'frozen', False) else ''}",
        f"Written {dt.datetime.now().astimezone().isoformat(timespec='seconds')}",
    ]
    return "\n".join(lines) + "\n"


def last_roll_state() -> Path | None:
    """The `.roll.json` of the roll not finished yet, else the newest one in the Roll scan output folder."""
    folder = active_roll()
    if folder is not None and (folder / STATE_FILE).is_file():
        return folder / STATE_FILE
    try:
        found = [p for p in roll_dir().glob(f"*/{STATE_FILE}") if p.is_file()]
    except OSError:
        return None
    return max(found, key=lambda p: p.stat().st_mtime, default=None)


def write_zip(path: Path, window: Any = None) -> Path:
    """Write the diagnostics zip to `path`; raises OSError when it cannot."""
    path = Path(path).expanduser()
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("about.txt", about_text(window))
        for f in logging_setup.log_files():
            z.write(f, f"logs/{f.name}")
        state = last_roll_state()
        if state is not None:
            z.write(state, f"roll/{state.parent.name}/{STATE_FILE}")
    log.info("diagnostics written to %s", path)
    return path


def _say(window: Any, text: str) -> None:
    if isinstance(window, QMainWindow):
        window.statusBar().showMessage(text, 8000)


def copy_diagnostics(window: Any, ask: Callable[[QWidget | None, Path], Path | None] | None = None) -> Path | None:
    """Ask where to save the zip (`ask`, default a Save dialog on the Desktop), save it and put the file on
    the clipboard, so it pastes into an email. Returns the zip's path, or None when cancelled or failed."""
    parent = window if isinstance(window, QWidget) else None
    suggested = Path.home() / "Desktop" / default_name()
    path = (ask or _ask_path)(parent, suggested)
    if path is None:
        return None
    try:
        write_zip(path, window)
    except OSError as e:
        log.warning("could not write the diagnostics to %s: %s", path, e)
        QMessageBox.warning(parent, "Copy Diagnostics",
                            f"The diagnostics could not be saved ({e.strerror or e}). Choose another folder and try again.")
        return None
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(path))])
    mime.setText(str(path))
    QApplication.clipboard().setMimeData(mime)
    _say(window, f"Diagnostics saved as {path.name} and copied. Paste the file into an email to us.")
    return path


def _ask_path(parent: QWidget | None, suggested: Path) -> Path | None:
    path, _ = QFileDialog.getSaveFileName(parent, "Copy Diagnostics", str(suggested), "Zip archives (*.zip)")
    if not path:
        return None
    return Path(path) if path.lower().endswith(".zip") else Path(path + ".zip")


def build_about_rows(row: Callable[..., QLabel], lay: Any, window: QWidget) -> tuple[QPushButton, QPushButton]:
    """Settings › About (hook `about`): the Robolobster traffic switch and Copy Diagnostics…. `row` is
    the Settings page's own row builder. Returns (switch, button)."""
    from dumbconvert.app import Switch, button  # the app module imports this one only once it is loaded

    switch = Switch(logging_setup.traffic_on())
    switch.setObjectName("robolobsterTraffic")
    switch.toggled.connect(logging_setup.set_traffic)
    (traffic, traffic_about), (diag, diag_about) = ABOUT_ROWS
    row(lay, traffic, traffic_about, switch, tip=TRAFFIC_TIP)
    copy = button("Copy Diagnostics…", lambda: copy_diagnostics(window))
    copy.setObjectName("copyDiagnosticsSettings")
    copy.setToolTip(DIAGNOSTICS_TIP)
    row(lay, diag, diag_about, copy, tip=DIAGNOSTICS_TIP)
    return switch, copy
