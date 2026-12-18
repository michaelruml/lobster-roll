"""Check that importing Lobster Roll never imports a macOS-only module.

Run:  python tools/check_portable_imports.py [--package NAME]

Lobster Roll is developed on a Mac but must keep running on Linux (CI, and later users there). This
imports the package and every module in it (`pkgutil.walk_packages`, the `__main__` modules too: they
start nothing on import) in this fresh interpreter, then looks at everything that import pulled into
`sys.modules`. It fails when:

- a module cannot be imported at all (on Linux, a module-level `import AppKit` fails here), or
- a macOS-only module was imported: one named in MACOS_ONLY (Apple's frameworks through PyObjC, and
  rubicon-objc's bridge), or any module that comes from a PyObjC or rubicon-objc distribution.

macOS-only work belongs inside a function that runs only on macOS (`camera/macos_claim.py` runs
`/bin/ps` that way), never at import time. Standard-library modules that Python itself imports only on
macOS (ALLOWED, such as `_scproxy` for `urllib.request`) are not Lobster Roll's doing and are allowed.
"""

from __future__ import annotations

import argparse
import importlib
import importlib.metadata
import pkgutil
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

PACKAGE = "lobster_roll"

# Top-level modules that exist only on macOS. PyObjC's (any `pyobjc*` distribution) and rubicon-objc's
# are also found through their distributions, so this list does not need every framework.
MACOS_ONLY = frozenset({
    "objc", "PyObjCTools", "AppKit", "Foundation", "Cocoa", "CoreFoundation", "CoreServices", "Quartz",
    "LaunchServices", "ScriptingBridge", "SystemConfiguration", "Security", "IOKit", "IOBluetooth",
    "CoreBluetooth", "ImageCaptureCore", "AVFoundation", "ApplicationServices", "rubicon",
})

# Distributions whose modules are macOS-only (matched by name, lower case, as a prefix).
MACOS_ONLY_DISTRIBUTIONS = ("pyobjc", "rubicon-objc")

# Standard-library modules Python imports for itself only on macOS: not Lobster Roll's imports.
ALLOWED = frozenset({
    "_scproxy",   # urllib.request's proxy settings on macOS
})


def import_all(package: str) -> list[str]:
    """Imports `package` and every module in it. The failures, one line each."""
    try:
        root = importlib.import_module(package)
    except Exception as e:  # noqa: BLE001 - any import failure is a finding, reported by name
        return [f"{package}: cannot import it ({type(e).__name__}: {e})"]
    problems = []
    for module in pkgutil.walk_packages(getattr(root, "__path__", []), prefix=f"{package}."):
        try:
            importlib.import_module(module.name)
        except Exception as e:  # noqa: BLE001 - as above
            problems.append(f"{module.name}: cannot import it ({type(e).__name__}: {e})")
    return problems


def macos_only(names: Iterable[str], distributions: Mapping[str, list[str]] | None = None) -> list[str]:
    """The macOS-only modules among `names` (module names as in `sys.modules`), sorted.

    `distributions` maps a top-level module to the distributions that provide it, as
    `importlib.metadata.packages_distributions()` returns; that is the default.
    """
    if distributions is None:
        distributions = importlib.metadata.packages_distributions()
    found = []
    for name in names:
        top = name.split(".")[0]
        if top in ALLOWED:
            continue
        dists = [d.lower() for d in distributions.get(top, [])]
        if top in MACOS_ONLY or any(d.startswith(MACOS_ONLY_DISTRIBUTIONS) for d in dists):
            found.append(name)
    return sorted(found)


def check(package: str = PACKAGE) -> list[str]:
    """Imports `package` in this interpreter and returns the problems, one line each. An empty list
    means it imported everywhere and pulled in nothing macOS-only. Run it in a fresh interpreter (as
    the script does): a module imported earlier would not count."""
    before = set(sys.modules)
    problems = import_all(package)
    for name in macos_only(set(sys.modules) - before):
        problems.append(f"{name}: macOS-only module imported by `import {package}` and its modules")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--package", default=PACKAGE, help=f"the package to check (default {PACKAGE})")
    args = parser.parse_args(argv)
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))         # run as `python tools/...`: the package is in the repository
    problems = check(args.package)
    for line in problems:
        print(line)
    if problems:
        print(f"{len(problems)} problem(s): `import {args.package}` is not portable.", file=sys.stderr)
        return 1
    count = sum(1 for name in sys.modules if name == args.package or name.startswith(f"{args.package}."))
    print(f"OK: {count} {args.package} modules imported on {sys.platform}, nothing macOS-only.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
