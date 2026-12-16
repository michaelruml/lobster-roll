"""The launcher: `python -m lobster_roll` starts DumbConvert under Lobster Roll's own name.

The name decides where the app keeps its data (QStandardPaths.AppDataLocation): the session, the
recovery file and the log go to a `Lobster Roll` folder, never to DumbConvert's, so Lobster Roll
never offers DumbConvert's crashed work or overwrites its saved session. The window title and
Settings › About follow the same name.
"""

import os
import sys

import dumbconvert.app as dc

from . import APP_NAME


def install():
    """Gives the app Lobster Roll's name and installs Lobster Roll's hooks. Call before dc.main()."""
    dc.APP_NAME = APP_NAME


def main():
    # DumbConvert's main() starts again as `python -m dumbconvert` when MallocSpaceEfficient is
    # not set (macOS memory, see main() in dumbconvert/app.py), which would lose the name set
    # here. So set it first, and start again as Lobster Roll instead, for the same reason.
    if sys.platform == "darwin" and not os.environ.get("MallocSpaceEfficient") and not getattr(sys, "frozen", False):
        os.environ["MallocSpaceEfficient"] = "1"
        try:
            os.execv(sys.executable, [sys.executable, "-m", "lobster_roll", *sys.argv[1:]])
        except OSError:
            pass                          # could not restart: carry on as before
    install()
    dc.main()


if __name__ == "__main__":
    main()
