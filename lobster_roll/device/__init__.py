"""The link to the Robolobster: the serial transport and the protocol client.

`open_device()` is how the app gets its client: the device at an address when one is given (`device=`
or `LOBSTER_ROLL_DEVICE`), the in-process simulator when `LOBSTER_ROLL_SIMULATE=1`, otherwise the
first Robolobster found on USB.
"""

from __future__ import annotations

import logging
import os
from urllib.parse import urlsplit

from lobster_roll import DEVICE_ENV, DEVICE_NAME, SIMULATE_ENV, simulating
from lobster_roll.device.client import DeviceError, RobolobsterClient
from lobster_roll.device.clock import Clock, RealClock
from lobster_roll.device.transport import SerialTransport, discover_devices

__all__ = ["DeviceAddressError", "DeviceNotFoundError", "check_address", "device_address", "open_device"]

log = logging.getLogger("lobster_roll.device")

# Schemes whose address is host:port; pyserial reads the port itself only when the link opens.
_HOST_PORT_SCHEMES = ("socket", "rfc2217")


class DeviceNotFoundError(DeviceError):
    """No Robolobster is plugged in (and the simulator is not switched on)."""


class DeviceAddressError(DeviceError):
    """The address given for the Robolobster (`--device`, `LOBSTER_ROLL_DEVICE`) is not one pyserial can open."""


def device_address() -> str | None:
    """The address in `LOBSTER_ROLL_DEVICE`, or None when it is unset or blank."""
    return os.environ.get(DEVICE_ENV, "").strip() or None


def check_address(url: str) -> str:
    """`url` without surrounding blanks, once it is an address `serial_for_url` can open.

    The scheme is checked now (pyserial knows it or not); `socket://` and `rfc2217://` must also name
    a host and a port from 1 to 65535. Whether something answers there is known only on `connect()`.
    Raises DeviceAddressError with what to write instead.
    """
    url = url.strip()
    hint = (
        "use a serial port such as /dev/cu.usbmodem…, or socket://host:port for the simulator or the firmware in QEMU"
    )
    if not url:
        raise DeviceAddressError(f"No {DEVICE_NAME} address given: {hint}.")
    import serial

    try:
        serial.serial_for_url(url, do_not_open=True)
    except (ValueError, serial.SerialException) as e:
        raise DeviceAddressError(f"{url!r} is not a {DEVICE_NAME} address ({e}): {hint}.") from e
    parts = urlsplit(url)
    if parts.scheme in _HOST_PORT_SCHEMES:
        try:
            port = parts.port
        except ValueError:
            port = None
        if not parts.hostname or port is None or not 0 < port < 65536:
            raise DeviceAddressError(
                f"{url!r} is not a {DEVICE_NAME} address: {parts.scheme}:// needs host:port, "
                f"e.g. {parts.scheme}://localhost:5555."
            )
    return url


def open_device(clock: Clock | None = None, device: str | None = None, **client_kwargs) -> RobolobsterClient:
    """A client for the Robolobster the app should use; call its `connect()` to open it and run `hello`.

    The first of these that applies decides:

    1. `device`: an address `serial_for_url` opens (a port path, `socket://host:port`, ...), through
       `SerialTransport`, the transport real ports use. A simulator served by `python -m
       lobster_roll.sim --tcp PORT` and the firmware in QEMU are both reached as `socket://`.
    2. `LOBSTER_ROLL_DEVICE`: the same, from the environment (`python -m lobster_roll --device URL`
       sets it).
    3. `LOBSTER_ROLL_SIMULATE=1`: a new in-process `SimRobolobster` running in real time (its
       transport is a `SimTransport`, so `client.transport.sim` is the simulator, for the simulated
       camera).
    4. The first port `discover_devices()` lists, which `hello` must still confirm.

    `client_kwargs` go to `RobolobsterClient` (`on_event`, `on_disconnect`, ...). Whether the device
    turned out to be a simulator is `client.simulated`, once connected.

    Raises DeviceAddressError for an address pyserial cannot open, DeviceNotFoundError when no
    Robolobster is plugged in.
    """
    clock = clock if clock is not None else RealClock()
    url = device if device is not None else device_address()
    if url is not None:
        url = check_address(url)
        log.info("using the %s at %s", DEVICE_NAME, url)
        return RobolobsterClient(SerialTransport(url), clock, **client_kwargs)
    if simulating():
        from lobster_roll.sim.transport import SimTransport  # the simulator imports this package

        log.info("%s=1: using the simulated %s", SIMULATE_ENV, DEVICE_NAME)
        return RobolobsterClient(SimTransport(clock=clock), clock, **client_kwargs)
    devices = discover_devices()
    if not devices:
        raise DeviceNotFoundError(
            f"no {DEVICE_NAME} found: plug it in over USB, give its address in {DEVICE_ENV}, "
            f"or set {SIMULATE_ENV}=1 to use the simulator"
        )
    if len(devices) > 1:
        log.warning("%d %s ports found, using the first: %s", len(devices), DEVICE_NAME, devices[0].url)
    log.info("using the %s on %s", DEVICE_NAME, devices[0].url)
    return RobolobsterClient(SerialTransport(devices[0].url), clock, **client_kwargs)
