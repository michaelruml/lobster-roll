"""What Lobster Roll tells the user when something goes wrong, in one place.

Every message says what happened and then what to do next ("... Click Reconnect."), so nobody is left
with a dead end. There is one message for each Robolobster error code (SPEC §7, `ErrorCode`) and one
next step for each camera error class (`lobster_roll.camera.base.CameraError` and its subclasses);
`tests/lr_tests/test_messages.py` checks that none is missing and that each says what to do.

    refusal_text(e)           # a DeviceCommandError → "Emergency stop is on. Reset to carry on."
    fault_text(ev.code)       # a fault event's code → what stopped the film, and Reset
    device_error_text(e)      # any other DeviceError in Manual mode → the status-bar sentence
    camera_error_text(e)      # a CameraError → its own sentence, plus the next step when it has none

The words follow the Capture page's rule: the film moves, never a motor.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from lobster_roll import APP_NAME, DEVICE_NAME
from lobster_roll.camera.base import (
    CameraClaimed,
    CameraError,
    CameraUnavailable,
    CaptureFailed,
    ControlRejected,
    LiveViewUnsupported,
    NotRaw,
)
from lobster_roll.camera.macos_claim import TAKE_FROM_MACOS_LABEL, TakeoverDisabled
from lobster_roll.device.protocol import ErrorCode

if TYPE_CHECKING:
    from lobster_roll.device.client import DeviceCommandError

__all__ = [
    "ACTIONS",
    "CAMERA_ERROR_MESSAGES",
    "CAMERA_STOPPED",
    "DEVICE_ERROR_MESSAGES",
    "DEVICE_NOT_FOUND",
    "DISCONNECTED_STATUS",
    "DISCONNECTED_TOAST",
    "FAULT_NOTE",
    "REPORT_IT",
    "camera_error_text",
    "connect_failed_text",
    "device_error_text",
    "fault_text",
    "refusal_text",
    "says_what_to_do",
    "sentence",
]

#: The last resort, for what only a bug explains: the same words as the unhandled-error notice.
REPORT_IT = "If it happens again, use Copy Diagnostics in Settings › About and send the file to us."

DISCONNECTED_TOAST = f"{DEVICE_NAME} disconnected."
DISCONNECTED_STATUS = f"{DEVICE_NAME} disconnected. Click Reconnect when it is plugged in again."
DEVICE_NOT_FOUND = f"No {DEVICE_NAME} found. Plug it in over USB, then click Connect."
FAULT_NOTE = f"The {DEVICE_NAME} stopped the film after a fault. Reset to carry on."
CAMERA_STOPPED = "The camera stopped working ({}). Click Reconnect."

# --- The Robolobster's error codes (SPEC §7) -------------------------------------------------------

#: One message per error code: a refused request (reply) or what stopped the film (fault event).
DEVICE_ERROR_MESSAGES: dict[ErrorCode, str] = {
    ErrorCode.BUSY: "The film is still moving. Wait for it, or click Stop.",
    ErrorCode.BAD_ARG: (
        f"The {DEVICE_NAME} did not accept a value {APP_NAME} sent. Check the numbers in Settings › "
        f"Frame advance and the calibration, then try again. {REPORT_IT}"
    ),
    ErrorCode.LIMIT: f"That is further than the {DEVICE_NAME} moves the film at once. Move a shorter distance.",
    ErrorCode.ESTOP: "Emergency stop is on. Reset to carry on.",
    ErrorCode.FAULT: FAULT_NOTE,
    ErrorCode.UNKNOWN_CMD: (
        f"The {DEVICE_NAME} firmware is too old for this. Update the {DEVICE_NAME} firmware, then click Reconnect."
    ),
    ErrorCode.PROTO_VERSION: (
        f"The {DEVICE_NAME} and {APP_NAME} speak different protocol versions. Update {APP_NAME} or the "
        f"{DEVICE_NAME} firmware so they match, then click Reconnect."
    ),
    ErrorCode.LINE_TOO_LONG: (
        f"The {DEVICE_NAME} could not read a message from {APP_NAME}. Click Reconnect. {REPORT_IT}"
    ),
    ErrorCode.TIMEOUT: (
        f"The {DEVICE_NAME} stopped the film: the move took longer than it allows. Check that the film runs "
        "freely, then Reset to carry on."
    ),
    ErrorCode.NOT_CONFIGURED: (
        f"This {DEVICE_NAME} has not been set up yet, so it does not move the film. Update its firmware to "
        "a release, then click Reconnect."
    ),
    ErrorCode.HOST_TIMEOUT: (
        f"The {DEVICE_NAME} stopped the film: {APP_NAME} went quiet during the move. Reset to carry on, and "
        "check the USB cable if it happens again."
    ),
}


def refusal_text(e: DeviceCommandError) -> str:
    """A refused request, as the status bar says it. A code this app does not know (a later firmware
    may add one) still gets a sentence that says what to do."""
    known = DEVICE_ERROR_MESSAGES.get(e.code)  # type: ignore[call-overload]  # a str code is looked up too
    if known:
        return known
    return sentence(f"The {DEVICE_NAME} refused: {e.reply.msg or e.code}") + f" Click Reconnect. {REPORT_IT}"


def fault_text(code: ErrorCode | str) -> str:
    """What a fault event says stopped the film (its code: TIMEOUT, HOST_TIMEOUT, ...)."""
    if code in (ErrorCode.TIMEOUT, ErrorCode.HOST_TIMEOUT):
        return DEVICE_ERROR_MESSAGES[ErrorCode(code)]
    return FAULT_NOTE


def connect_failed_text(e: BaseException) -> str:
    """Connecting did not work: the error, then what to check (`DeviceVersionError` and the address
    errors already say what to change, so they are shown as they are)."""
    from lobster_roll.device import DeviceAddressError, DeviceNotFoundError
    from lobster_roll.device.client import DeviceCommandError, DeviceVersionError

    if isinstance(e, DeviceNotFoundError):
        return DEVICE_NOT_FOUND
    if isinstance(e, (DeviceVersionError, DeviceAddressError)):
        return sentence(str(e))
    if isinstance(e, DeviceCommandError):
        return refusal_text(e)
    return sentence(f"Could not connect to the {DEVICE_NAME}: {e}") + " Check the cable, then click Connect."


def device_error_text(e: BaseException) -> str:
    """A device call that failed in Manual mode, as the status bar says it."""
    from lobster_roll.device.client import (
        DeviceCommandError,
        DeviceDisconnectedError,
        DeviceRebootedError,
        DeviceTimeoutError,
    )

    if isinstance(e, DeviceCommandError):
        return refusal_text(e)
    if isinstance(e, DeviceDisconnectedError):
        return DISCONNECTED_STATUS
    if isinstance(e, DeviceRebootedError):
        return f"The {DEVICE_NAME} restarted. Check where the film is, then carry on."
    if isinstance(e, DeviceTimeoutError):
        return f"The {DEVICE_NAME} stopped answering. Click Reconnect."
    return sentence(f"The {DEVICE_NAME} did not answer: {e}") + " Click Reconnect."


# --- The camera ------------------------------------------------------------------------------------

#: The next step for each camera error class, added after the error's own sentence when that sentence
#: does not already say what to do. Every subclass of CameraError has its own entry.
CAMERA_ERROR_MESSAGES: dict[type[CameraError], str] = {
    CameraError: "Click Reconnect.",
    CameraUnavailable: "Check the cable and that the camera is switched on, then click Reconnect.",
    CameraClaimed: "Quit any app that imports or syncs photos, then click Reconnect.",
    LiveViewUnsupported: "Use the camera's own screen to frame the film; capture still works.",
    CaptureFailed: "Check the camera, then try again.",
    NotRaw: "Set the camera's image quality to RAW only (not RAW + JPEG), then try again.",
    ControlRejected: "Choose another value, or set it on the camera.",
    TakeoverDisabled: f'Turn on "{TAKE_FROM_MACOS_LABEL}" in Settings, then try again.',
}


def camera_next_step(error: CameraError | type[CameraError]) -> str:
    """The next step for `error`'s class, or the nearest base class's."""
    cls = error if isinstance(error, type) else type(error)
    for base in cls.__mro__:
        step = CAMERA_ERROR_MESSAGES.get(base)  # type: ignore[call-overload]
        if step:
            return step
    return CAMERA_ERROR_MESSAGES[CameraError]


def camera_error_text(error: CameraError) -> str:
    """The camera error as the status bar says it: its own sentence, and the next step when the
    sentence does not already say what to do."""
    text = sentence(str(error))
    if says_what_to_do(text):
        return text
    step = camera_next_step(error)
    return f"{text} {step}" if text else step


# --- Sentences -------------------------------------------------------------------------------------

#: The words a sentence that tells the user what to do starts with ("Click Reconnect.").
ACTIONS = (
    "Cancel", "Check", "Choose", "Click", "Connect", "Enter", "Move", "Plug", "Quit", "Reset", "Set",
    "Try", "Turn on", "Update", "Use", "Wait", "If it happens again", "If that does not help",
)

_ACTION = re.compile(rf"^(?:{'|'.join(map(re.escape, ACTIONS))})\b")
# "Wait for it, or click Stop.", "... then Reset to carry on."
_INLINE_ACTION = re.compile(r"(?:[,:;] (?:or |then )?|\bthen )(?:click|reset|check|quit|set|plug|update|use|wait)\b",
                            re.IGNORECASE)
_SENTENCES = re.compile(r"(?<=[.!?…])\s+")


def says_what_to_do(text: str) -> bool:
    """True when a sentence of `text` tells the user what to do: it starts with one of `ACTIONS`, or
    a clause does ("Wait for it, or click Stop.")."""
    parts = [p.strip() for p in _SENTENCES.split(text.strip()) if p.strip()]
    return any(_ACTION.match(p) for p in parts) or bool(_INLINE_ACTION.search(text))


def sentence(text: str) -> str:
    """A message as the status bar shows them: a capital first and a full stop last."""
    text = text.strip()
    if not text:
        return text
    text = text[0].upper() + text[1:]
    return text if text.endswith((".", "!", "?", "…")) else text + "."
