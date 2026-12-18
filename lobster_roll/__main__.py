"""The launcher: `python -m lobster_roll` starts DumbConvert under Lobster Roll's own name.

The name decides where the app keeps its data (QStandardPaths.AppDataLocation): the session, the
recovery file and the logs (Lobster Roll's rotating `lobster-roll.log`, see `logging_setup`) go to a
`Lobster Roll` folder, never to DumbConvert's, so Lobster Roll never offers DumbConvert's crashed work
or overwrites its saved session. The window title and
Settings › About follow the same name.

Lobster Roll's own options are read before DumbConvert starts; everything else (files and folders
to open) is left to DumbConvert:

- `--device URL`: use the Robolobster at this address (a port path, or `socket://host:port` for
  `python -m lobster_roll.sim --tcp PORT` or the firmware in QEMU). It is passed on as
  `LOBSTER_ROLL_DEVICE`, which `open_device()` reads.
- `--check-connection`: connect to the Robolobster the app would use, run `hello`, print the device
  line and exit (0 when it answered, 1 when not), without starting Qt.
- `--simulate`: the same as `LOBSTER_ROLL_SIMULATE=1`, for the packaged app, which Finder starts
  without your environment: `open -a "Lobster Roll" --args --simulate`.
- `--robolobster-sim [--tcp PORT]`: run the Robolobster simulator with its Simulator window instead of
  the app, as `python -m lobster_roll.sim --gui [--tcp PORT]` does (default port 5555, control port
  the next one up). Further arguments go to the simulator (`--fault ...`, `-v`). From the packaged
  app: `open -n -a "Lobster Roll" --args --robolobster-sim`.

Two checks for the packaged app (packaging/check_bundle.py and packaging/check_simulator.py run them),
which has no interpreter of its own to run a check script with, in the style of DumbConvert's
`DUMBCONVERT_SELFTEST`:

- `LOBSTER_ROLL_CHECK_BUNDLE=1`: before Qt starts, load libgphoto2's camera and port drivers, print
  how many there are and negpy_capture's version, and exit 0 when the camera drivers are there.
- `LOBSTER_ROLL_CHECK_SIMULATOR=1`: build the window offscreen on the in-process simulator, connect,
  print whether the Simulated Robolobster badge is shown and the device line, and exit 0 only when it is.

With the in-process simulator (`LOBSTER_ROLL_SIMULATE=1` and no device address) the window gets a
**Simulator** menu with "Show Simulator…", which opens the Simulator window (`lobster_roll/sim/window.py`).
DumbConvert's window has no menu bar of its own; the menu is added here, not in DumbConvert's files.
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import TYPE_CHECKING

import dumbconvert.app as dc

from . import APP_NAME, DEVICE_ENV, DEVICE_NAME, SIMULATE_ENV, simulating

if TYPE_CHECKING:
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QApplication

    from lobster_roll.device.client import RobolobsterClient

CHECK_BUNDLE_ENV = "LOBSTER_ROLL_CHECK_BUNDLE"        # "1": the packaged app's bundle check, see the module doc
CHECK_SIMULATOR_ENV = "LOBSTER_ROLL_CHECK_SIMULATOR"  # "1": the packaged app's simulator check
CHECK_TIMEOUT_S = 30.0                                # the simulator check's wait for hello

def install():
    """Gives the app Lobster Roll's name and installs Lobster Roll's hooks. Call before dc.main()."""
    dc.APP_NAME = APP_NAME
    if in_process_simulator() and not getattr(dc.MainWindow, "simulator_menu", False):
        dc.MainWindow = with_simulator_menu(dc.MainWindow)


def in_process_simulator() -> bool:
    """The app runs on the in-process simulator: LOBSTER_ROLL_SIMULATE=1 and no device address."""
    from lobster_roll.device import device_address

    return simulating() and device_address() is None


def add_simulator_menu(window) -> QAction:
    """The Simulator menu on `window`'s menu bar, with "Show Simulator…"; returns that action."""
    menu = window.menuBar().addMenu("Simulator")
    action = menu.addAction("Show Simulator…")
    action.setObjectName("showSimulator")
    action.setToolTip("Load film into the simulator, inject faults and see where the film really is")
    action.triggered.connect(lambda _checked=False: window.capture_manual.show_simulator())
    window.simulator_action = action
    return action


def with_simulator_menu(base: type) -> type:
    """DumbConvert's window class with the Simulator menu added once it is built."""

    class SimulatorMainWindow(base):
        simulator_menu = True

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            if in_process_simulator():
                add_simulator_menu(self)

    return SimulatorMainWindow


def parse_args(argv: list[str]) -> tuple[argparse.Namespace, list[str]]:
    """Lobster Roll's options, and the arguments left over for DumbConvert. Exits (2) on a bad address."""
    parser = argparse.ArgumentParser(
        prog="python -m lobster_roll",
        description=f"{APP_NAME}: scan a roll of film with your camera and the {DEVICE_NAME}. "
        "Other arguments (files and folders) are opened in Convert.",
        allow_abbrev=False,
    )
    parser.add_argument(
        "--device",
        metavar="URL",
        help=f"the {DEVICE_NAME} to use: a serial port, or socket://host:port for the simulator "
        f"or the firmware in QEMU (default: ${DEVICE_ENV}, then the simulator when "
        "LOBSTER_ROLL_SIMULATE=1, then the first one on USB)",
    )
    parser.add_argument(
        "--check-connection",
        action="store_true",
        help=f"connect to the {DEVICE_NAME}, run hello, print what answered and exit",
    )
    parser.add_argument(
        "--simulate",
        action="store_true",
        help=f"use the simulated {DEVICE_NAME} and camera, as {SIMULATE_ENV}=1 does",
    )
    parser.add_argument(
        "--robolobster-sim",
        action="store_true",
        help=f"run the {DEVICE_NAME} simulator with its Simulator window instead of the app "
        "(as python -m lobster_roll.sim --gui); further arguments go to the simulator",
    )
    parser.add_argument(
        "--tcp",
        type=int,
        metavar="PORT",
        help="with --robolobster-sim: the simulator's TCP port (default 5555; the control port is the next one)",
    )
    args, rest = parser.parse_known_args(argv)
    if args.tcp is not None and not args.robolobster_sim:
        parser.error("--tcp goes with --robolobster-sim")
    if args.device is not None:
        from lobster_roll.device import DeviceAddressError, check_address

        try:
            args.device = check_address(args.device)
        except DeviceAddressError as e:
            parser.error(str(e))
    return args, rest


def device_line(client: RobolobsterClient) -> str:
    """One line on the connected device: name, firmware, hardware, serial, protocol, where, simulated."""
    hello = client.info
    assert hello is not None, "connect() first"
    where = getattr(client.transport, "url", None) or "the in-process simulator"
    calibrated = "calibrated" if hello.calibrated else "not calibrated"
    kind = ", simulated" if client.simulated else ""
    return (
        f"{hello.device} {hello.fw} (hw {hello.hw}, serial {hello.serial}, protocol {hello.proto}, "
        f"{calibrated}) at {where}{kind}"
    )


def check_connection(device: str | None = None) -> int:
    """Connect to the Robolobster `open_device()` picks, run `hello` and print the device line. 0 if it answered."""
    from lobster_roll.device import DeviceError, open_device

    client = None
    try:
        client = open_device(device=device)
        client.connect()
        print(device_line(client))
        return 0
    except DeviceError as e:
        print(f"Could not connect to the {DEVICE_NAME}: {e}", file=sys.stderr)
        return 1
    finally:
        if client is not None:
            client.close()
            sim = getattr(client.transport, "sim", None)  # LOBSTER_ROLL_SIMULATE=1: stop its threads
            if sim is not None:
                sim.close()


def prepare(argv: list[str]) -> tuple[argparse.Namespace, list[str]]:
    """Read Lobster Roll's options from `argv` and pass the device address on as `LOBSTER_ROLL_DEVICE`.

    Returns the options and the arguments left over for DumbConvert. `main()` starts with it, and the
    end-to-end tests (tests/e2e/) build their window through it and `install()` the same way."""
    args, rest = parse_args(argv)
    if args.device is not None:
        os.environ[DEVICE_ENV] = args.device  # read by open_device(); survives the restart in main()
    if args.simulate:
        os.environ[SIMULATE_ENV] = "1"        # read by simulating(); survives the restart too
    return args, rest


def robolobster_sim_args(args: argparse.Namespace, rest: list[str]) -> list[str]:
    """`--robolobster-sim [--tcp PORT] [more]` as `python -m lobster_roll.sim` takes it: `--gui`, the port, the rest."""
    return ["--gui", *(["--tcp", str(args.tcp)] if args.tcp is not None else []), *rest]


def run_robolobster_sim(argv: list[str]) -> int:
    """The simulator with its Simulator window, the same entry point as `python -m lobster_roll.sim`."""
    from lobster_roll.sim.__main__ import main as sim_main

    return sim_main(argv)


def check_bundle() -> int:
    """`LOBSTER_ROLL_CHECK_BUNDLE=1`: libgphoto2's drivers and negpy_capture, before Qt starts. 0 when
    the camera drivers are there."""
    from lobster_roll.camera.gphoto_backend import driver_report

    try:
        report = driver_report()
    except ImportError as e:
        print(f"camlibs: 0 (python-gphoto2 is missing: {e})")
        return 1
    print(f"camlibs: {report.camlibs} camera drivers in {report.camlibs_dir}, {report.models} camera models")
    print(f"iolibs: {report.iolibs} port drivers, {report.ports} ports")
    print(f"libgphoto2: {report.library}")
    print(f"negpy_capture: {report.capture}")
    return 0 if report.camlibs > 0 else 1


def _qt_app() -> QApplication:
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if not isinstance(app, QApplication):
        app = QApplication(sys.argv[:1])
    app.setApplicationName(APP_NAME)
    return app


def check_simulator(timeout_s: float = CHECK_TIMEOUT_S) -> int:
    """`LOBSTER_ROLL_CHECK_SIMULATOR=1`: the window, offscreen, on the in-process simulator. Connects as
    Connect does, prints whether the Simulated Robolobster badge is shown and the device line, and
    returns 0 only when the badge is shown."""
    import time

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    os.environ[SIMULATE_ENV] = "1"
    install()
    app = _qt_app()
    from .capture.page import LINK_BADGES

    win = dc.MainWindow()
    manual = win.capture_manual
    try:
        win.show()
        win.set_tab(4)                                # the Capture tab, where the badge is
        manual.connect_device()
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline and (win.capture_page.connecting or not win.capture_page.connected):
            app.processEvents()
            if not win.capture_page.connecting and not win.capture_page.connected:
                break                                 # the connection failed: the page says why
            time.sleep(0.02)
        badge = win.capture_page.link_badge
        shown = win.capture_page.connected and badge.isVisible() and badge.text() == LINK_BADGES["simulator"][0]
        print(f"SIMULATED {DEVICE_NAME} badge: {'shown' if shown else 'not shown'}")
        client = manual.client
        if client is not None and client.info is not None:
            print(device_line(client))
        else:
            print(f"hello: no answer ({win.statusBar().currentMessage() or 'not connected'})")
        return 0 if shown else 1
    finally:
        client = manual.client
        sim = getattr(getattr(client, "transport", None), "sim", None)
        win.capture_roll.shutdown()
        manual.shutdown()
        if sim is not None:
            sim.close()
        win.hide()                                    # not close(): closeEvent would remove a real recovery file
        win.deleteLater()
        app.processEvents()


def start_logging():
    """The log file in Lobster Roll's data folder and the error hooks (`logging_setup`), before the
    window exists. The name is set here already, so the data folder is Lobster Roll's from the start."""
    from PySide6.QtCore import QCoreApplication

    from . import logging_setup

    QCoreApplication.setApplicationName(APP_NAME)    # dc.main() sets the same once the app exists
    logging_setup.install()


def main():
    if os.environ.get(CHECK_BUNDLE_ENV) == "1":
        sys.exit(check_bundle())
    args, rest = prepare(sys.argv[1:])
    if args.robolobster_sim:
        sys.exit(run_robolobster_sim(robolobster_sim_args(args, rest)))
    if args.check_connection:
        sys.exit(check_connection())
    if os.environ.get(CHECK_SIMULATOR_ENV) == "1":
        sys.exit(check_simulator())
    sys.argv = [sys.argv[0], *rest]  # DumbConvert opens the rest as files and folders
    # DumbConvert's main() starts again as `python -m dumbconvert` when MallocSpaceEfficient is
    # not set (macOS memory, see main() in dumbconvert/app.py), which would lose the name set
    # here. So set it first, and start again as Lobster Roll instead, for the same reason.
    if sys.platform == "darwin" and not os.environ.get("MallocSpaceEfficient") and not getattr(sys, "frozen", False):
        os.environ["MallocSpaceEfficient"] = "1"
        try:
            os.execv(sys.executable, [sys.executable, "-m", "lobster_roll", *sys.argv[1:]])
        except OSError:
            pass                          # could not restart: carry on as before
    install()
    start_logging()
    dc.main()


if __name__ == "__main__":
    main()
