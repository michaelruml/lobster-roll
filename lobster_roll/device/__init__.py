"""The link to the Robolobster: the serial transport and the protocol client.

`open_device()` is how the app gets its client: the in-process simulator when `LOBSTER_ROLL_SIMULATE=1`,
otherwise the first Robolobster found on USB.
"""

from __future__ import annotations

import logging

from lobster_roll import DEVICE_NAME, SIMULATE_ENV, simulating
from lobster_roll.device.client import DeviceError, RobolobsterClient
from lobster_roll.device.clock import Clock, RealClock
from lobster_roll.device.transport import SerialTransport, discover_devices

__all__ = ["DeviceNotFoundError", "open_device"]

log = logging.getLogger("lobster_roll.device")


class DeviceNotFoundError(DeviceError):
    """No Robolobster is plugged in (and the simulator is not switched on)."""


def open_device(clock: Clock | None = None, **client_kwargs) -> RobolobsterClient:
    """A client for the Robolobster the app should use; call its `connect()` to open it and run `hello`.

    With `LOBSTER_ROLL_SIMULATE=1` the client talks to a new in-process `SimRobolobster` running in real
    time (its transport is a `SimTransport`, so `client.transport.sim` is the simulator, for the
    simulated camera). Otherwise it is the first port `discover_devices()` lists, which `hello` must
    still confirm. `client_kwargs` go to `RobolobsterClient` (`on_event`, `on_disconnect`, ...).

    Raises DeviceNotFoundError when no Robolobster is plugged in.
    """
    clock = clock if clock is not None else RealClock()
    if simulating():
        from lobster_roll.sim.transport import SimTransport  # the simulator imports this package

        log.info("%s=1: using the simulated %s", SIMULATE_ENV, DEVICE_NAME)
        return RobolobsterClient(SimTransport(clock=clock), clock, **client_kwargs)
    devices = discover_devices()
    if not devices:
        raise DeviceNotFoundError(
            f"no {DEVICE_NAME} found: plug it in over USB, or set {SIMULATE_ENV}=1 to use the simulator"
        )
    if len(devices) > 1:
        log.warning("%d %s ports found, using the first: %s", len(devices), DEVICE_NAME, devices[0].url)
    log.info("using the %s on %s", DEVICE_NAME, devices[0].url)
    return RobolobsterClient(SerialTransport(devices[0].url), clock, **client_kwargs)
