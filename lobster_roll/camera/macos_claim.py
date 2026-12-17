"""What to do when macOS holds the camera: name the app, retry the open, and (opt-in) take it back.

On macOS the system's PTP daemon, `ptpcamerad`, claims a camera as soon as anything is watching for
cameras: Photos, Preview, Image Capture, Nikon's and Adobe's apps, and sync clients such as Google
Drive and Dropbox wake it. libgphoto2 then fails with -53 ("Could not claim the USB device"), which a
backend turns into `CameraClaimed`. This module makes that error useful:

* `claimed_error()` looks at the running processes for the apps known to hold or wake the camera
  (`KNOWN_HOLDERS`) and builds the error with a specific message: "Photos is holding the camera.
  Quit Photos, then click Reconnect." The gphoto backend raises it on -53.
* `retry_open()` opens the camera with backoff, for Reconnect and for a camera that was only just
  plugged in.
* `take_from_macos()` is the experimental way out: it kills `ptpcamerad` and opens the camera in the
  same call, before launchd has started the daemon again (once open, Lobster Roll holds the camera
  until it is unplugged). It is never done on its own: it needs the "Take the camera from macOS
  (experimental)" setting, `TAKE_FROM_MACOS_KEY`, which is off by default.

On Linux and Windows the module imports and does nothing macOS-specific: no process is listed, nothing
is killed, and the message is a general one.
"""

from __future__ import annotations

import logging
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath

from lobster_roll.camera import base
from lobster_roll.camera.base import Camera, CameraClaimed, CameraError, CameraInfo, CameraUnavailable

__all__ = [
    "IS_MACOS",
    "KNOWN_HOLDERS",
    "PTPCAMERAD",
    "RETRY_DELAYS_S",
    "TAKE_FROM_MACOS_KEY",
    "TAKE_FROM_MACOS_LABEL",
    "Holder",
    "TakeoverDisabled",
    "claim_message",
    "claimed_error",
    "find_holders",
    "kill_ptpcamerad",
    "retry_open",
    "running_processes",
    "take_from_macos",
    "take_from_macos_enabled",
]

log = logging.getLogger("lobster_roll.camera.macos_claim")

IS_MACOS = sys.platform == "darwin"

#: The macOS daemon that claims PTP cameras: a per-user launch agent that launchd restarts at once.
PTPCAMERAD = "ptpcamerad"

#: The setting behind "Take the camera from macOS": off by default, and labelled experimental.
TAKE_FROM_MACOS_KEY = "camera/take_from_macos"
TAKE_FROM_MACOS_LABEL = "Take the camera from macOS (experimental)"

#: Waits between `retry_open()` attempts, doubling: five tries over about 7.5 s.
RETRY_DELAYS_S: tuple[float, ...] = (0.5, 1.0, 2.0, 4.0)


@dataclass(frozen=True)
class Holder:
    """An app known to hold the camera or wake `ptpcamerad`: its name as the message says it, and the
    pattern its executable's file name must match in full."""

    name: str
    executable: str

    def matches(self, executable: str) -> bool:
        return re.fullmatch(self.executable, executable) is not None


#: In the order the message names them. Executable names are the file in `<App>.app/Contents/MacOS/`.
KNOWN_HOLDERS: tuple[Holder, ...] = (
    Holder("Photos", r"Photos"),
    Holder("Preview", r"Preview"),
    Holder("Image Capture", r"Image Capture"),
    Holder("NX Studio", r"NX Studio"),
    Holder("NX Tether", r"NX Tether"),
    Holder("Lightroom Classic", r"Adobe Lightroom Classic"),
    Holder("Lightroom", r"Adobe Lightroom( CC)?|Lightroom"),
    Holder("Capture One", r"Capture One( Pro)?( \d+)?"),  # "Capture One 23" before the 2023 renaming
    Holder("Google Drive", r"Google Drive"),
    Holder("Dropbox", r"Dropbox"),
    Holder("D810 Remote", r"D810 ?Remote"),
)


class TakeoverDisabled(CameraError):
    """`take_from_macos()` was called while its setting is off."""


# --- Who holds the camera --------------------------------------------------------------------------


def running_processes() -> list[str]:
    """The executable file names of every running process (`Photos`, `ptpcamerad`, ...).

    Empty when not on macOS, or when `ps` cannot be run: the lookup only makes a message better, so it
    never fails.
    """
    if not IS_MACOS:
        return []
    try:
        out = subprocess.run(
            ["/bin/ps", "-axo", "comm="], capture_output=True, text=True, timeout=5, check=True
        ).stdout
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("could not list running processes: %s", e)
        return []
    # `comm` is the executable's full path ("/System/Applications/Photos.app/Contents/MacOS/Photos").
    return [PurePosixPath(line.strip()).name for line in out.splitlines() if line.strip()]


def find_holders(processes: Iterable[str] | None = None) -> list[str]:
    """The names of the known holders among `processes` (default: what is running now), in
    `KNOWN_HOLDERS` order, each once."""
    running = list(running_processes() if processes is None else processes)
    return [holder.name for holder in KNOWN_HOLDERS if any(holder.matches(p) for p in running)]


def _and_list(names: Sequence[str]) -> str:
    """"Photos", "Photos and Preview", "Photos, Preview and Dropbox"."""
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def claim_message(holders: Sequence[str], *, macos: bool | None = None) -> str:
    """What the UI says when the camera is claimed: who holds it, and what to do about it."""
    if holders:
        verb = "is" if len(holders) == 1 else "are"
        names = _and_list(holders)
        return f"{names} {verb} holding the camera. Quit {names}, then click Reconnect."
    if IS_MACOS if macos is None else macos:
        return (
            "The camera is connected, but macOS is holding it. Quit any app that imports or syncs photos, "
            "then click Reconnect. If that does not help, unplug the camera and plug it back in."
        )
    return (
        "The camera is connected, but another program is holding it. Quit any app that imports photos, "
        "then click Reconnect."
    )


def claimed_error(processes: Iterable[str] | None = None) -> CameraClaimed:
    """A `CameraClaimed` naming the known holders that are running (default: looked up now)."""
    holders = find_holders(processes)
    return CameraClaimed(claim_message(holders), holders)


# --- Opening again ---------------------------------------------------------------------------------

Opener = Callable[[CameraInfo | None], Camera]


def retry_open(
    info: CameraInfo | None = None,
    *,
    opener: Opener | None = None,
    delays: Sequence[float] = RETRY_DELAYS_S,
    stop: threading.Event | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> Camera:
    """Open `info` (default: the first camera found), trying again after each wait in `delays`.

    Retries while the camera is claimed (the app holding it may just have been quit, and macOS lets
    go a moment later) or not there yet (it was only just plugged in or switched on). Raises the last
    error when every attempt failed, or as soon as `stop` is set. Any other error is raised at once.
    """
    opener = opener or base.open
    waits = list(delays)
    attempt = 0
    while True:
        attempt += 1
        try:
            return opener(info)
        except (CameraClaimed, CameraUnavailable) as e:
            if not waits or (stop is not None and stop.is_set()):
                log.info("camera open gave up after %d attempt(s): %s", attempt, e)
                raise
            wait = waits.pop(0)
            log.info("camera open attempt %d failed (%s); trying again in %.1f s", attempt, e, wait)
            if stop is not None:
                if stop.wait(wait):
                    raise
            else:
                sleep(wait)


# --- Taking the camera from macOS (experimental, opt-in) -------------------------------------------


def take_from_macos_enabled() -> bool:
    """The saved "Take the camera from macOS (experimental)" setting: off unless turned on, never on
    off macOS."""
    if not IS_MACOS:
        return False
    from lobster_roll import prefs

    return prefs.flag(TAKE_FROM_MACOS_KEY)


def kill_ptpcamerad() -> bool:
    """Run `killall -9 ptpcamerad`; True when one was killed.

    `ptpcamerad` runs as the logged-in user, so no administrator rights are needed (checked on
    macOS 26). launchd starts it again within moments, which is why the camera must be opened
    straight after.
    """
    try:
        result = subprocess.run(
            ["/usr/bin/killall", "-9", PTPCAMERAD], capture_output=True, text=True, timeout=5
        )
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("could not run killall %s: %s", PTPCAMERAD, e)
        return False
    if result.returncode != 0:  # none was running, or it would not die
        log.info("killall %s: %s", PTPCAMERAD, result.stderr.strip() or f"exit {result.returncode}")
        return False
    return True


def take_from_macos(
    info: CameraInfo | None = None,
    *,
    opener: Opener | None = None,
    kill: Callable[[], bool] = kill_ptpcamerad,
    enabled: bool | None = None,
    attempts: int = 3,
) -> Camera:
    """Kill `ptpcamerad` and open the camera in the same call, so it is held before macOS can claim it
    again. Experimental: only with the `TAKE_FROM_MACOS_KEY` setting on (`enabled` overrides it).

    Kills and opens up to `attempts` times with no wait in between, in case launchd was quicker.
    Raises TakeoverDisabled when the setting is off, and CameraClaimed (naming the apps still holding
    the camera) when every attempt lost. Off macOS it only opens the camera.
    """
    opener = opener or base.open
    if not IS_MACOS:
        return opener(info)
    if not (take_from_macos_enabled() if enabled is None else enabled):
        raise TakeoverDisabled(f'Turn on "{TAKE_FROM_MACOS_LABEL}" in Settings first.')
    last: CameraClaimed | None = None
    for attempt in range(1, max(1, attempts) + 1):
        killed = kill()
        try:
            camera = opener(info)
        except CameraClaimed as e:
            log.info("take from macOS, attempt %d (ptpcamerad %s): still claimed", attempt,
                     "killed" if killed else "not running")
            last = e
            continue
        log.info("took the camera from macOS on attempt %d", attempt)
        return camera
    assert last is not None
    raise CameraClaimed(f"Taking the camera from macOS did not work. {last}", last.holders) from last
