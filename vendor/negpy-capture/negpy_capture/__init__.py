# Vendored from NegPy 0.71.1 (95003af), negpy/infrastructure/capture/__init__.py; imports moved, see VENDORED.md.
"""Camera + light-source capture layer — no Qt, no NegPy file model.

Drives a trichromatic narrowband-RGB film "scanner" built from a Scanlight
light source (USB-CDC serial) and a tethered camera (via libgphoto2).
One frame is captured as three exposures — red, then green, then blue — which
NegPy's existing RGB-Scan mode (`negpy.features.rgbscan`) merges and inverts.
"""

from negpy_capture.base import (
    CAPTURE_ORDER,
    Camera,
    CaptureResult,
    CaptureSettings,
    Channel,
    LightSource,
)

__all__ = [
    "CAPTURE_ORDER",
    "Camera",
    "CaptureResult",
    "CaptureSettings",
    "Channel",
    "LightSource",
]
