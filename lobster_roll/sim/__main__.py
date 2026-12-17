"""`python -m lobster_roll.sim --tcp 5555 [--fault KIND[:key=value,...]] [--gui] ...`: serve the simulator.

The client then reaches it as `socket://localhost:5555`, as it reaches the firmware in QEMU. The
server prints `listening on socket://HOST:PORT` once it accepts connections (with `--tcp 0` the port
is a free one), then `control port on socket://HOST:PORT` for the control port (`--control-port`,
by default the next port up; 0 turns it off; see `lobster_roll/sim/control.py`), and runs until
interrupted. See `lobster_roll/sim/server.py` for how connections and faults behave.

`--gui` also opens the Simulator window (`lobster_roll/sim/window.py`) on the control port, and the
simulator runs until the window is closed; `--tcp` is then optional (default 5555).
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys

from lobster_roll.sim.robolobster import FAULTS, SimRobolobster
from lobster_roll.sim.server import SimServer, parse_fault

GUI_PORT = 5555  # --gui without --tcp: the address the docs and run-robolobster-sim.command use


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m lobster_roll.sim",
        description="Serve a simulated Robolobster over TCP (socket://HOST:PORT).",
    )
    parser.add_argument(
        "--tcp", type=int, metavar="PORT", help=f"TCP port; 0 picks a free one (with --gui default {GUI_PORT})"
    )
    parser.add_argument("--host", default="127.0.0.1", help="address to listen on (default: %(default)s)")
    parser.add_argument(
        "--control-port",
        type=int,
        metavar="PORT",
        help="the control port (JSON lines: film truth, load film, faults, reset); default the --tcp port + 1, "
        "0 for none",
    )
    parser.add_argument(
        "--fault",
        action="append",
        default=[],
        metavar="KIND[:key=value,...]",
        help=f"inject a fault once the first client connects; repeatable. Kinds: {', '.join(FAULTS)}",
    )
    parser.add_argument(
        "--unverified",
        action="store_true",
        help='report "unverified" and refuse motion with NOT_CONFIGURED, as firmware with an unchecked pin map',
    )
    parser.add_argument(
        "--gui", action="store_true", help="open the Simulator window on it (film, faults, readouts)"
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="log every fault and connection")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.tcp is None:
        if not args.gui:
            parser.error("give --tcp PORT (or --gui)")
        args.tcp = GUI_PORT
    if args.gui and args.control_port == 0:
        parser.error("--gui needs the control port; leave out --control-port 0")
    try:
        faults = [parse_fault(spec) for spec in args.fault]
    except ValueError as e:
        parser.error(f"--fault: {e}")
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING, format="%(name)s: %(message)s")

    try:
        server = SimServer(
            SimRobolobster(pinmap_verified=not args.unverified),
            host=args.host,
            port=args.tcp,
            faults=faults,
            control=args.control_port != 0,
            control_port=args.control_port or None,
        )
    except (ValueError, TypeError) as e:  # a fault the simulator refuses
        parser.error(f"--fault: {e}")
    except OSError as e:
        print(f"cannot listen on {args.host}:{args.tcp}: {e}", file=sys.stderr)
        return 1
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))  # a CI job's kill ends it cleanly
    print(f"listening on {server.url}", flush=True)
    if server.control_url is not None:
        print(f"control port on {server.control_url}", flush=True)
    if args.gui:
        assert server.control_url is not None
        return run_gui(server)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.close()
    return 0


def run_gui(server: SimServer) -> int:
    """Serve on a background thread and show the Simulator window on the control port until it closes."""
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    import dumbconvert.app as dc
    from lobster_roll.sim.window import SimulatorWindow

    server.start()
    app = QApplication.instance()
    if not isinstance(app, QApplication):
        app = QApplication(sys.argv[:1])
    app.setStyleSheet(dc.make_style())
    assert server.control_url is not None
    window = SimulatorWindow(server.control_url)
    window.say(f"Serving on {server.url}. Start the app with --device {server.url}")
    window.show()
    signal.signal(signal.SIGINT, lambda *_: app.quit())
    tick = QTimer()  # lets Python see Ctrl-C while Qt's loop runs
    tick.start(200)
    tick.timeout.connect(lambda: None)
    try:
        return app.exec()
    finally:
        window.shutdown()
        server.close()


if __name__ == "__main__":
    sys.exit(main())
