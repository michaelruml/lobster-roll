"""The camera interface and its backends (gphoto, simulated).

App code imports from here only (`from lobster_roll import camera`, then `camera.open()`), never
`gphoto2` or `negpy_capture`: see `lobster_roll.camera.base`.
"""

from lobster_roll.camera.base import (
    APERTURE,
    COLOUR_TEMPERATURE,
    CONTROL_NAMES,
    ISO,
    SHUTTER,
    WHITE_BALANCE,
    Backend,
    Camera,
    CameraClaimed,
    CameraError,
    CameraInfo,
    CameraUnavailable,
    Capability,
    CaptureFailed,
    Control,
    ControlRejected,
    FrameCallback,
    LiveViewUnsupported,
    NotRaw,
    backend_names,
    get_backend,
    list_cameras,
    open,
    register_backend,
)

__all__ = [
    "APERTURE",
    "COLOUR_TEMPERATURE",
    "CONTROL_NAMES",
    "ISO",
    "SHUTTER",
    "WHITE_BALANCE",
    "Backend",
    "Camera",
    "CameraClaimed",
    "CameraError",
    "CameraInfo",
    "CameraUnavailable",
    "Capability",
    "CaptureFailed",
    "Control",
    "ControlRejected",
    "FrameCallback",
    "LiveViewUnsupported",
    "NotRaw",
    "backend_names",
    "get_backend",
    "list_cameras",
    "open",
    "register_backend",
]
