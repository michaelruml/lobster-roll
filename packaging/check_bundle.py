"""Check a built Lobster Roll.app finds its camera drivers:  python packaging/check_bundle.py ["dist/Lobster Roll.app"]

A PyInstaller bundle has no interpreter of its own to run a check with, so the app checks itself: started
with LOBSTER_ROLL_CHECK_BUNDLE=1 (lobster_roll/__main__.py) it loads libgphoto2's camera and port drivers
before Qt starts, prints how many there are and negpy_capture's version, and exits. NEGPY_SIMULATE_HARDWARE=0
makes sure it is the real libgphoto2, not NegPy's simulator. Exits 0 when the app found camera drivers.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

DEFAULT_APP = Path("dist/Lobster Roll.app")
TIMEOUT_S = 120


def executable(app: Path) -> Path:
    return app / "Contents" / "MacOS" / "Lobster Roll"


def check(app: Path) -> int:
    exe = executable(app)
    if not exe.is_file():
        print(f"check_bundle: {exe} not found; build it first with packaging/build_lobster_roll.sh", file=sys.stderr)
        return 1
    env = {**os.environ, "LOBSTER_ROLL_CHECK_BUNDLE": "1", "NEGPY_SIMULATE_HARDWARE": "0"}
    env.pop("LOBSTER_ROLL_SIMULATE", None)
    try:
        run = subprocess.run([str(exe)], env=env, capture_output=True, text=True, timeout=TIMEOUT_S)
    except subprocess.TimeoutExpired:
        print(f"check_bundle: the app did not finish within {TIMEOUT_S} s", file=sys.stderr)
        return 1
    print(run.stdout, end="")
    camlibs = re.search(r"^camlibs: (\d+)", run.stdout, re.M)
    capture = re.search(r"^negpy_capture: (\S+)", run.stdout, re.M)
    problems = []
    if run.returncode != 0:
        problems.append(f"the app exited {run.returncode}")
    if camlibs is None or int(camlibs.group(1)) == 0:
        problems.append("no camera drivers (camlibs) found")
    if capture is None:
        problems.append("no negpy_capture version printed")
    if problems:
        print(run.stderr, end="", file=sys.stderr)
        print("check_bundle: FAILED: " + "; ".join(problems), file=sys.stderr)
        return 1
    print(f"check_bundle: OK ({camlibs.group(1) if camlibs else 0} camlibs, negpy_capture "
          f"{capture.group(1) if capture else '?'})")
    return 0


if __name__ == "__main__":
    sys.exit(check(Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_APP))
