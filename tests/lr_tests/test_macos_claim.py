"""lobster_roll.camera.macos_claim: naming the app that holds the camera, retry_open and take_from_macos.

The process list, `killall` and the camera are all mocked: nothing here looks at, kills or opens anything real.
"""

import os
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

from lobster_roll import camera, prefs
from lobster_roll.camera import base, macos_claim
from lobster_roll.camera.macos_claim import TAKE_FROM_MACOS_KEY

REPO = Path(__file__).resolve().parents[2]

# What `ps -axo comm=` prints on a Mac with Photos, Lightroom Classic and Dropbox open.
PS_OUTPUT = """\
/sbin/launchd
/usr/libexec/ptpcamerad
/System/Applications/Photos.app/Contents/MacOS/Photos
/System/Library/PrivateFrameworks/PhotoLibraryServices.framework/Versions/A/Support/photolibraryd
/Applications/Adobe Lightroom Classic/Adobe Lightroom Classic.app/Contents/MacOS/Adobe Lightroom Classic
/Applications/Dropbox.app/Contents/MacOS/Dropbox
/System/Library/Image Capture/Support/icdd
"""

CLAIMED = camera.CameraClaimed("Photos is holding the camera. Quit Photos, then click Reconnect.", ["Photos"])


class FakeOpener:
    """Stands in for `camera.open`: raises each queued error in turn, then returns a camera."""

    def __init__(self, *errors: Exception) -> None:
        self.errors = list(errors)
        self.calls: list[camera.CameraInfo | None] = []
        self.camera = mock.Mock(name="camera")

    def __call__(self, info: camera.CameraInfo | None) -> camera.Camera:
        self.calls.append(info)
        if self.errors:
            raise self.errors.pop(0)
        return self.camera


class OnMacTestCase(unittest.TestCase):
    """Every test runs as if on macOS, whatever the machine running it is."""

    def setUp(self) -> None:
        patcher = mock.patch.object(macos_claim, "IS_MACOS", True)
        patcher.start()
        self.addCleanup(patcher.stop)


class RunningProcessesTest(OnMacTestCase):
    def test_reads_the_executable_names_from_ps(self):
        done = subprocess.CompletedProcess(["/bin/ps"], 0, stdout=PS_OUTPUT, stderr="")
        with mock.patch.object(macos_claim.subprocess, "run", return_value=done) as run:
            names = macos_claim.running_processes()
        self.assertEqual(run.call_args.args[0], ["/bin/ps", "-axo", "comm="])
        self.assertIn("Photos", names)
        self.assertIn("Adobe Lightroom Classic", names)
        self.assertIn("ptpcamerad", names)
        self.assertNotIn("/usr/libexec/ptpcamerad", names)

    def test_a_failing_ps_gives_an_empty_list(self):
        with mock.patch.object(macos_claim.subprocess, "run", side_effect=OSError("no ps")):
            self.assertEqual(macos_claim.running_processes(), [])
        error = subprocess.CalledProcessError(1, ["/bin/ps"])
        with mock.patch.object(macos_claim.subprocess, "run", side_effect=error):
            self.assertEqual(macos_claim.running_processes(), [])

    def test_off_macos_nothing_is_listed(self):
        with (
            mock.patch.object(macos_claim, "IS_MACOS", False),
            mock.patch.object(macos_claim.subprocess, "run") as run,
        ):
            self.assertEqual(macos_claim.running_processes(), [])
        run.assert_not_called()


class FindHoldersTest(OnMacTestCase):
    def test_every_known_holder_is_recognised(self):
        executables = {
            "Photos": "Photos",
            "Preview": "Preview",
            "Image Capture": "Image Capture",
            "NX Studio": "NX Studio",
            "NX Tether": "NX Tether",
            "Lightroom Classic": "Adobe Lightroom Classic",
            "Lightroom": "Adobe Lightroom",
            "Capture One": "Capture One",
            "Google Drive": "Google Drive",
            "Dropbox": "Dropbox",
            "D810 Remote": "D810 Remote",
        }
        self.assertEqual(set(executables), {h.name for h in macos_claim.KNOWN_HOLDERS})
        for name, executable in executables.items():
            with self.subTest(name):
                self.assertEqual(macos_claim.find_holders(["launchd", executable]), [name])

    def test_older_and_alternative_executable_names(self):
        self.assertEqual(macos_claim.find_holders(["Capture One 23"]), ["Capture One"])
        self.assertEqual(macos_claim.find_holders(["Capture One Pro"]), ["Capture One"])
        self.assertEqual(macos_claim.find_holders(["Lightroom"]), ["Lightroom"])
        self.assertEqual(macos_claim.find_holders(["D810Remote"]), ["D810 Remote"])

    def test_lookalikes_are_not_holders(self):
        lookalikes = ["photolibraryd", "photoanalysisd", "PhotosReliveWidget", "QLPreviewGenerationExtension",
                      "icdd", "ptpcamerad", "Google Chrome", "DropboxMacUpdate", "Capture One Helper"]
        self.assertEqual(macos_claim.find_holders(lookalikes), [])

    def test_order_follows_the_known_list_and_each_is_named_once(self):
        holders = macos_claim.find_holders(["Dropbox", "Photos", "Dropbox", "Preview", "Adobe Lightroom Classic"])
        self.assertEqual(holders, ["Photos", "Preview", "Lightroom Classic", "Dropbox"])

    def test_defaults_to_the_running_processes(self):
        done = subprocess.CompletedProcess(["/bin/ps"], 0, stdout=PS_OUTPUT, stderr="")
        with mock.patch.object(macos_claim.subprocess, "run", return_value=done):
            self.assertEqual(macos_claim.find_holders(), ["Photos", "Lightroom Classic", "Dropbox"])


class MessageTest(OnMacTestCase):
    def test_one_holder(self):
        self.assertEqual(
            macos_claim.claim_message(["Photos"]), "Photos is holding the camera. Quit Photos, then click Reconnect."
        )

    def test_two_holders(self):
        self.assertEqual(
            macos_claim.claim_message(["Photos", "Dropbox"]),
            "Photos and Dropbox are holding the camera. Quit Photos and Dropbox, then click Reconnect.",
        )

    def test_three_holders(self):
        self.assertEqual(
            macos_claim.claim_message(["Photos", "Preview", "Dropbox"]),
            "Photos, Preview and Dropbox are holding the camera. Quit Photos, Preview and Dropbox, then click "
            "Reconnect.",
        )

    def test_no_known_holder_on_macos(self):
        message = macos_claim.claim_message([])
        self.assertTrue(message.startswith("The camera is connected, but macOS is holding it."))
        self.assertIn("then click Reconnect", message)
        self.assertIn("unplug the camera and plug it back in", message)

    def test_no_known_holder_elsewhere(self):
        message = macos_claim.claim_message([], macos=False)
        self.assertTrue(message.startswith("The camera is connected, but another program is holding it."))
        self.assertNotIn("macOS", message)

    def test_claimed_error_carries_the_holders(self):
        error = macos_claim.claimed_error(["ptpcamerad", "Preview", "Google Drive"])
        self.assertIsInstance(error, camera.CameraClaimed)
        self.assertEqual(error.holders, ("Preview", "Google Drive"))
        self.assertEqual(
            str(error),
            "Preview and Google Drive are holding the camera. Quit Preview and Google Drive, then click Reconnect.",
        )


class RetryOpenTest(unittest.TestCase):
    def test_opens_at_once_when_it_can(self):
        opener = FakeOpener()
        sleeps: list[float] = []
        self.assertIs(macos_claim.retry_open(opener=opener, sleep=sleeps.append), opener.camera)
        self.assertEqual(opener.calls, [None])
        self.assertEqual(sleeps, [])

    def test_backs_off_while_claimed_or_not_there_yet(self):
        info = camera.CameraInfo("D810", "Nikon DSC D810", backend="gphoto")
        opener = FakeOpener(CLAIMED, camera.CameraUnavailable("No camera found."), CLAIMED)
        sleeps: list[float] = []
        self.assertIs(macos_claim.retry_open(info, opener=opener, sleep=sleeps.append), opener.camera)
        self.assertEqual(opener.calls, [info] * 4)
        self.assertEqual(sleeps, [0.5, 1.0, 2.0])  # doubling

    def test_raises_the_last_error_when_every_attempt_fails(self):
        last = camera.CameraClaimed("Dropbox is holding the camera.", ["Dropbox"])
        opener = FakeOpener(CLAIMED, CLAIMED, CLAIMED, CLAIMED, last)
        sleeps: list[float] = []
        with self.assertRaises(camera.CameraClaimed) as caught:
            macos_claim.retry_open(opener=opener, sleep=sleeps.append)
        self.assertIs(caught.exception, last)
        self.assertEqual(len(opener.calls), 5)
        self.assertEqual(sleeps, list(macos_claim.RETRY_DELAYS_S))

    def test_other_errors_are_not_retried(self):
        opener = FakeOpener(camera.CaptureFailed("broken"))
        with self.assertRaises(camera.CaptureFailed):
            macos_claim.retry_open(opener=opener, sleep=lambda _: self.fail("slept"))
        self.assertEqual(len(opener.calls), 1)

    def test_a_set_stop_event_ends_the_waiting(self):
        stop = threading.Event()
        stop.set()
        opener = FakeOpener(CLAIMED, CLAIMED)
        with self.assertRaises(camera.CameraClaimed):
            macos_claim.retry_open(opener=opener, stop=stop)
        self.assertEqual(len(opener.calls), 1)

    def test_stop_event_waits_between_attempts(self):
        stop = mock.Mock(spec=threading.Event)
        stop.is_set.return_value = False
        stop.wait.return_value = False  # the wait ran out without a stop
        opener = FakeOpener(CLAIMED)
        self.assertIs(macos_claim.retry_open(opener=opener, stop=stop), opener.camera)
        stop.wait.assert_called_once_with(0.5)

    def test_defaults_to_the_registry_open(self):
        with mock.patch.object(base, "open", return_value="a camera") as opened:
            self.assertEqual(macos_claim.retry_open(), "a camera")
        opened.assert_called_once_with(None)


class TakeFromMacosTest(OnMacTestCase):
    def test_off_by_default(self):
        store = prefs.settings()
        store.remove(TAKE_FROM_MACOS_KEY)
        self.assertFalse(macos_claim.take_from_macos_enabled())
        kill = mock.Mock(return_value=True)
        opener = FakeOpener()
        with self.assertRaises(macos_claim.TakeoverDisabled) as caught:
            macos_claim.take_from_macos(opener=opener, kill=kill)
        self.assertIn("(experimental)", str(caught.exception))
        kill.assert_not_called()
        self.assertEqual(opener.calls, [])

    def test_the_setting_turns_it_on(self):
        store = prefs.settings()
        store.setValue(TAKE_FROM_MACOS_KEY, True)
        self.addCleanup(store.remove, TAKE_FROM_MACOS_KEY)
        self.assertTrue(macos_claim.take_from_macos_enabled())
        opener = FakeOpener()
        self.assertIs(macos_claim.take_from_macos(opener=opener, kill=lambda: True), opener.camera)

    def test_kills_then_opens_in_the_same_call(self):
        events: list[str] = []
        info = camera.CameraInfo("ILCE-7M4", "Sony Alpha-A7 IV (PC Control)", backend="gphoto")

        def kill() -> bool:
            events.append("kill")
            return True

        def opener(got: camera.CameraInfo | None) -> camera.Camera:
            events.append("open")
            self.assertIs(got, info)
            return mock.Mock(name="camera")

        macos_claim.take_from_macos(info, opener=opener, kill=kill, enabled=True)
        self.assertEqual(events, ["kill", "open"])

    def test_tries_again_when_macos_was_quicker(self):
        kill = mock.Mock(return_value=True)
        opener = FakeOpener(CLAIMED)
        self.assertIs(macos_claim.take_from_macos(opener=opener, kill=kill, enabled=True), opener.camera)
        self.assertEqual(kill.call_count, 2)
        self.assertEqual(len(opener.calls), 2)

    def test_gives_up_naming_the_apps_still_holding_it(self):
        kill = mock.Mock(return_value=False)
        opener = FakeOpener(CLAIMED, CLAIMED, CLAIMED)
        with self.assertRaises(camera.CameraClaimed) as caught:
            macos_claim.take_from_macos(opener=opener, kill=kill, enabled=True)
        self.assertEqual(kill.call_count, 3)
        self.assertEqual(caught.exception.holders, ("Photos",))
        self.assertEqual(
            str(caught.exception),
            "Taking the camera from macOS did not work. Photos is holding the camera. Quit Photos, then click "
            "Reconnect.",
        )

    def test_other_open_errors_are_raised_at_once(self):
        kill = mock.Mock(return_value=True)
        opener = FakeOpener(camera.CameraUnavailable("No camera found."))
        with self.assertRaises(camera.CameraUnavailable):
            macos_claim.take_from_macos(opener=opener, kill=kill, enabled=True)
        kill.assert_called_once()

    def test_kill_runs_killall_minus_9_ptpcamerad(self):
        done = subprocess.CompletedProcess([], 0, stdout="", stderr="")
        with mock.patch.object(macos_claim.subprocess, "run", return_value=done) as run:
            self.assertTrue(macos_claim.kill_ptpcamerad())
        self.assertEqual(run.call_args.args[0], ["/usr/bin/killall", "-9", "ptpcamerad"])

    def test_kill_reports_when_nothing_was_killed(self):
        none = subprocess.CompletedProcess([], 1, stdout="", stderr="No matching processes belonging to you were found")
        with mock.patch.object(macos_claim.subprocess, "run", return_value=none):
            self.assertFalse(macos_claim.kill_ptpcamerad())
        with mock.patch.object(macos_claim.subprocess, "run", side_effect=OSError("no killall")):
            self.assertFalse(macos_claim.kill_ptpcamerad())

    def test_off_macos_it_only_opens(self):
        kill = mock.Mock(return_value=True)
        opener = FakeOpener()
        with mock.patch.object(macos_claim, "IS_MACOS", False):
            self.assertFalse(macos_claim.take_from_macos_enabled())
            self.assertIs(macos_claim.take_from_macos(opener=opener, kill=kill), opener.camera)
        kill.assert_not_called()


class LinuxImportTest(unittest.TestCase):
    def test_imports_on_linux_and_does_nothing_there(self):
        # A fresh interpreter that believes it is on Linux, so the module-level platform check runs as there.
        code = (
            "import sys; sys.platform = 'linux'\n"
            "from lobster_roll.camera import macos_claim as m\n"
            "assert not m.IS_MACOS\n"
            "assert m.running_processes() == []\n"
            "assert m.find_holders() == []\n"
            "assert not m.take_from_macos_enabled()\n"
            "assert 'macOS' not in str(m.claimed_error())\n"
            "print('ok')\n"
        )
        env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(REPO), str(REPO / "vendor" / "negpy-capture")])}
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=REPO, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "ok")


if __name__ == "__main__":
    unittest.main()
