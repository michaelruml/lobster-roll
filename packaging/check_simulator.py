"""Check a built Lobster Roll.app runs on the simulated Robolobster:  python packaging/check_simulator.py ["dist/Lobster Roll.app"]

Runs the app as `"Lobster Roll" --simulate` with QT_QPA_PLATFORM=offscreen and LOBSTER_ROLL_CHECK_SIMULATOR=1
(lobster_roll/__main__.py): it builds its window offscreen on the in-process simulator, connects, prints
whether the SIMULATED Robolobster badge is shown and the device line from `hello`, and exits. Exits 0 when
the badge is shown and the simulator answered.
"""

import os
import subprocess
import sys
from pathlib import Path

DEFAULT_APP = Path("dist/Lobster Roll.app")
TIMEOUT_S = 180
BADGE_SHOWN = "SIMULATED Robolobster badge: shown"


def check(app: Path) -> int:
    exe = app / "Contents" / "MacOS" / "Lobster Roll"
    if not exe.is_file():
        print(f"check_simulator: {exe} not found; build it first with packaging/build_lobster_roll.sh",
              file=sys.stderr)
        return 1
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "LOBSTER_ROLL_CHECK_SIMULATOR": "1"}
    env.pop("LOBSTER_ROLL_DEVICE", None)    # the in-process simulator, not an address
    try:
        run = subprocess.run([str(exe), "--simulate"], env=env, capture_output=True, text=True, timeout=TIMEOUT_S)
    except subprocess.TimeoutExpired:
        print(f"check_simulator: the app did not finish within {TIMEOUT_S} s", file=sys.stderr)
        return 1
    print(run.stdout, end="")
    lines = run.stdout.splitlines()
    problems = []
    if run.returncode != 0:
        problems.append(f"the app exited {run.returncode}")
    if BADGE_SHOWN not in lines:
        problems.append("the SIMULATED Robolobster badge is not shown")
    if not any(line.endswith("at the in-process simulator, simulated") for line in lines):
        problems.append("no hello from the in-process simulator")
    if problems:
        print(run.stderr, end="", file=sys.stderr)
        print("check_simulator: FAILED: " + "; ".join(problems), file=sys.stderr)
        return 1
    print("check_simulator: OK")
    return 0


if __name__ == "__main__":
    sys.exit(check(Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_APP))
