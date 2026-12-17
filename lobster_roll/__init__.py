"""Lobster Roll: scan a whole roll of film with your camera and the Robolobster film transport, then convert it in DumbConvert."""

import os

__version__ = "0.0.1"

APP_NAME = "Lobster Roll"
DEVICE_NAME = "Robolobster"

# Set to "1" to run the app on the simulators instead of hardware (as NegPy's NEGPY_SIMULATE_HARDWARE).
SIMULATE_ENV = "LOBSTER_ROLL_SIMULATE"


def simulating() -> bool:
    """True when LOBSTER_ROLL_SIMULATE is "1": use the simulated Robolobster (and camera), not hardware."""
    return os.environ.get(SIMULATE_ENV) == "1"
