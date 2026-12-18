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

from . import APP_NAME, DEVICE_ENV, DEVICE_NAME, simulating

if TYPE_CHECKING:
    from PySide6.QtGui import QAction

    from lobster_roll.device.client import RobolobsterClient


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
    args, rest = parser.parse_known_args(argv)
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
    return args, rest


def start_logging():
    """The log file in Lobster Roll's data folder and the error hooks (`logging_setup`), before the
    window exists. The name is set here already, so the data folder is Lobster Roll's from the start."""
    from PySide6.QtCore import QCoreApplication

    from . import logging_setup

    QCoreApplication.setApplicationName(APP_NAME)    # dc.main() sets the same once the app exists
    logging_setup.install()


def main():
    args, rest = prepare(sys.argv[1:])
    if args.check_connection:
        sys.exit(check_connection())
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
