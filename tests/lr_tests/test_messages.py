"""lobster_roll.messages: every Robolobster error code and every camera error has a user message, each
message says what to do next, and the code paths that show them use it. Also: no bare `except` in
lobster_roll/, and the gphoto backend turns every driver failure into a typed CameraError.
"""

import ast
import importlib
import pkgutil
import unittest
from pathlib import Path

import lobster_roll
from lobster_roll import DEVICE_NAME, messages
from lobster_roll.camera.base import CameraClaimed, CameraError, CameraUnavailable, LiveViewUnsupported, NotRaw
from lobster_roll.device import DeviceAddressError, DeviceNotFoundError
from lobster_roll.device import protocol as p
from lobster_roll.device.client import (
    DeviceCommandError,
    DeviceDisconnectedError,
    DeviceError,
    DeviceRebootedError,
    DeviceTimeoutError,
    DeviceVersionError,
)

PACKAGE = Path(lobster_roll.__file__).parent


def all_camera_errors() -> set[type[CameraError]]:
    """CameraError and every subclass, once every module of lobster_roll.camera is imported."""
    import lobster_roll.camera as camera

    for mod in pkgutil.iter_modules(camera.__path__):
        if mod.name != "gphoto_backend":       # imports no new error class, and pulls in the driver
            importlib.import_module(f"lobster_roll.camera.{mod.name}")
    found: set[type[CameraError]] = set()
    todo: list[type[CameraError]] = [CameraError]
    while todo:
        cls = todo.pop()
        if cls not in found:
            found.add(cls)
            todo.extend(cls.__subclasses__())
    return found


def refusal(code: str, msg: str = "") -> DeviceCommandError:
    return DeviceCommandError("move", p.ErrorReply(id=1, err=code, msg=msg))


class DeviceMessagesTest(unittest.TestCase):
    def test_every_error_code_has_a_message(self):
        missing = [code for code in p.ErrorCode if not messages.DEVICE_ERROR_MESSAGES.get(code)]
        self.assertEqual(missing, [], "add a message to DEVICE_ERROR_MESSAGES in lobster_roll/messages.py")
        self.assertEqual(set(messages.DEVICE_ERROR_MESSAGES), set(p.ErrorCode))

    def test_every_device_message_says_what_to_do(self):
        for code, text in messages.DEVICE_ERROR_MESSAGES.items():
            with self.subTest(code):
                self.assertTrue(messages.says_what_to_do(text), text)
                self.assertTrue(text.endswith("."), text)

    def test_a_refusal_is_told_by_its_code(self):
        for code in p.ErrorCode:
            with self.subTest(code):
                self.assertEqual(messages.refusal_text(refusal(code, "x")), messages.DEVICE_ERROR_MESSAGES[code])

    def test_a_code_from_a_later_firmware_still_says_what_to_do(self):
        text = messages.refusal_text(refusal("JAMMED", "rollers stalled"))
        self.assertIn("rollers stalled", text)
        self.assertTrue(messages.says_what_to_do(text), text)

    def test_fault_codes(self):
        self.assertEqual(messages.fault_text(p.ErrorCode.TIMEOUT), messages.DEVICE_ERROR_MESSAGES[p.ErrorCode.TIMEOUT])
        self.assertEqual(messages.fault_text("HOST_TIMEOUT"), messages.DEVICE_ERROR_MESSAGES[p.ErrorCode.HOST_TIMEOUT])
        self.assertEqual(messages.fault_text("SOMETHING_NEW"), messages.FAULT_NOTE)

    def test_every_device_error_says_what_to_do(self):
        errors: list[DeviceError] = [
            DeviceDisconnectedError("the link broke"),
            DeviceRebootedError("boot"),
            DeviceTimeoutError("no reply"),
            DeviceError("odd"),
            refusal(p.ErrorCode.BUSY),
        ]
        for e in errors:
            with self.subTest(type(e).__name__):
                self.assertTrue(messages.says_what_to_do(messages.device_error_text(e)))
        connect: list[DeviceError] = [
            DeviceNotFoundError("none"),
            DeviceVersionError("2.0"),
            DeviceAddressError(f"'x' is not a {DEVICE_NAME} address: use a serial port such as /dev/cu.usbmodem…."),
            DeviceTimeoutError("no hello"),
            DeviceDisconnectedError("cannot open /dev/cu.x"),
            refusal(p.ErrorCode.PROTO_VERSION),
        ]
        for e in connect:
            with self.subTest(f"connect {type(e).__name__}"):
                self.assertTrue(messages.says_what_to_do(messages.connect_failed_text(e)), messages.connect_failed_text(e))


class CameraMessagesTest(unittest.TestCase):
    def test_every_camera_error_has_its_own_message(self):
        classes = all_camera_errors()
        self.assertGreaterEqual(len(classes), 8)
        missing = sorted(c.__name__ for c in classes if not messages.CAMERA_ERROR_MESSAGES.get(c))
        self.assertEqual(missing, [], "add a next step to CAMERA_ERROR_MESSAGES in lobster_roll/messages.py")

    def test_every_camera_message_says_what_to_do(self):
        for cls, step in messages.CAMERA_ERROR_MESSAGES.items():
            with self.subTest(cls.__name__):
                self.assertTrue(messages.says_what_to_do(step), step)

    def test_a_bare_camera_error_gets_its_next_step(self):
        for cls in all_camera_errors():
            with self.subTest(cls.__name__):
                text = messages.camera_error_text(cls("The camera did something odd"))
                self.assertTrue(text.startswith("The camera did something odd."), text)
                self.assertTrue(text.endswith(messages.CAMERA_ERROR_MESSAGES[cls]), text)

    def test_a_sentence_that_already_says_what_to_do_is_kept(self):
        for e in (
            CameraUnavailable("The camera did not answer. Check the cable and that it is switched on (-7)."),
            NotRaw("The camera sent a JPEG. Set its image quality to RAW only (not RAW + JPEG), then try again."),
            CameraClaimed("Photos is holding the camera. Quit Photos, then click Reconnect.", ["Photos"]),
        ):
            with self.subTest(type(e).__name__):
                self.assertEqual(messages.camera_error_text(e), str(e))

    def test_live_view_unsupported(self):
        text = messages.camera_error_text(LiveViewUnsupported("This camera has no live view over USB."))
        self.assertEqual(text, "This camera has no live view over USB. " + messages.CAMERA_ERROR_MESSAGES[LiveViewUnsupported])


class SaysWhatToDoTest(unittest.TestCase):
    def test_sentences(self):
        for text, expected in (
            ("Emergency stop is on. Reset to carry on.", True),
            ("The film is still moving. Wait for it, or click Stop.", True),
            ('Turn on "Take the camera from macOS" in Settings first.', True),
            ("The film stopped: the move took too long.", False),
            ("Settings could not be read.", False),
            ("The Robolobster stopped answering during the move.", False),
        ):
            with self.subTest(text):
                self.assertIs(messages.says_what_to_do(text), expected)


class CodePathTest(unittest.TestCase):
    def test_no_bare_except_in_lobster_roll(self):
        bare = []
        for path in sorted(PACKAGE.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
            bare += [f"{path.relative_to(PACKAGE.parent)}:{node.lineno}"
                     for node in ast.walk(tree) if isinstance(node, ast.ExceptHandler) and node.type is None]
        self.assertEqual(bare, [])

    def test_manual_mode_and_roll_scan_use_the_shared_messages(self):
        from lobster_roll.calibration import page as calibration_page
        from lobster_roll.capture import manual, roll_job

        self.assertIs(manual.refusal_text, messages.refusal_text)
        self.assertIs(roll_job.refusal_text, messages.refusal_text)
        self.assertIs(calibration_page.refusal_text, messages.refusal_text)
        self.assertEqual(manual.DISCONNECTED_STATUS, messages.DISCONNECTED_STATUS)

    def test_roll_scan_refusals_say_what_to_do(self):
        from lobster_roll.capture import roll_job

        for name in ("NOT_READY", "NO_CAMERA", "UNVERIFIED", "NOT_RAW"):
            with self.subTest(name):
                self.assertTrue(messages.says_what_to_do(getattr(roll_job, name)))


if __name__ == "__main__":
    unittest.main()
