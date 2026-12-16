"""Copy NegPy's Qt-free capture layer from one NegPy tag into vendor/negpy-capture/.

Run:  .venv/bin/python tools/vendor_negpy_capture.py 0.71.1 [--fetch]

--fetch first fetches only that tag, under its own ref name (refs/negpy-tags/<tag>), so NegPy's tags
never enter the fork's tag namespace. The files are read with `git show`, their imports moved to the
`negpy_capture` package, and written over the vendored copy. Then update VENDORED.md by hand (tag,
commit, and any new local change) and run the tests. See vendor/negpy-capture/VENDORED.md.
"""

import argparse
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DEST = REPO / "vendor" / "negpy-capture" / "negpy_capture"

# NegPy path (under negpy/infrastructure/) -> path under negpy_capture/
FILES = {
    "capture/__init__.py": "__init__.py",
    "capture/base.py": "base.py",
    "capture/gphoto.py": "gphoto.py",
    "capture/settings.py": "settings.py",
    "capture/protocol.py": "protocol.py",
    "simulated/__init__.py": "simulated/__init__.py",
    "simulated/gphoto.py": "simulated/gphoto.py",
    "simulated/images.py": "simulated/images.py",
    "simulated/scanlight.py": "simulated/scanlight.py",
}

# Import rewrites, applied in this order.
REWRITES = (
    ("from negpy.infrastructure.capture import protocol", "from negpy_capture import protocol"),
    ("negpy.infrastructure.capture.", "negpy_capture."),
    ("from negpy.infrastructure import simulated", "from negpy_capture import simulated"),
    ("negpy.infrastructure.simulated.", "negpy_capture.simulated."),
)

# The only NegPy modules the vendored files may still import: they come from DumbConvert's vendor/negpy.
ALLOWED_NEGPY = {
    "negpy.kernel.system.i18n",
    "negpy.kernel.system.logging",
    "negpy.infrastructure.loaders.constants",
    "negpy.features.process.models",
}

NEGPY_IMPORT = re.compile(r"^\s*(?:from|import)\s+(negpy(?:\.[\w.]+)?)\b", re.MULTILINE)


def git(*args: str) -> str:
    return subprocess.run(("git", *args), cwd=REPO, check=True, capture_output=True, text=True).stdout


def vendor(tag: str, fetch: bool) -> list[str]:
    ref = f"refs/negpy-tags/{tag}"
    if fetch:
        git("config", "remote.negpy.tagOpt", "--no-tags")
        git("fetch", "negpy", f"refs/tags/{tag}:{ref}")
    commit = git("rev-parse", f"{ref}^{{commit}}").strip()
    problems = []
    for src, dst in FILES.items():
        text = git("show", f"{ref}:negpy/infrastructure/{src}")
        for old, new in REWRITES:
            text = text.replace(old, new)
        for name in NEGPY_IMPORT.findall(text):
            if name not in ALLOWED_NEGPY:
                problems.append(f"{dst}: imports {name}, which is neither vendored nor in DumbConvert's NegPy")
        header = f"# Vendored from NegPy {tag} ({commit[:7]}), negpy/infrastructure/{src}; imports moved, see VENDORED.md.\n"
        path = DEST / dst
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(header + text)
    print(f"NegPy {tag} at {commit}: {len(FILES)} files written to {DEST.relative_to(REPO)}")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("tag", help="NegPy release tag, e.g. 0.71.1")
    parser.add_argument("--fetch", action="store_true", help="fetch the tag from the negpy remote first")
    args = parser.parse_args()
    problems = vendor(args.tag, args.fetch)
    for line in problems:
        print(line, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
