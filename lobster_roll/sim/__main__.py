"""`python -m lobster_roll.sim --tcp 5555 [--fault KIND[:key=value,...]] ...`: serve the simulator.

The client then reaches it as `socket://localhost:5555`, as it reaches the firmware in QEMU. The
server prints `listening on socket://HOST:PORT` once it accepts connections (with `--tcp 0` the port
is a free one), then `control port on socket://HOST:PORT` for the control port (`--control-port`,
by default the next port up; 0 turns it off; see `lobster_roll/sim/control.py`), and runs until
interrupted. See `lobster_roll/sim/server.py` for how connections and faults behave.
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys

from lobster_roll.sim.robolobster import FAULTS, SimRobolobster
from lobster_roll.sim.server import SimServer, parse_fault


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m lobster_roll.sim",
        description="Serve a simulated Robolobster over TCP (socket://HOST:PORT).",
    )
    parser.add_argument("--tcp", type=int, required=True, metavar="PORT", help="TCP port; 0 picks a free one")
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
    parser.add_argument("-v", "--verbose", action="store_true", help="log every fault and connection")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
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
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
