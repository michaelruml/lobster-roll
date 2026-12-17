"""Copy NegPy's Qt-free capture layer from one NegPy tag into vendor/negpy-capture/.

Run:  .venv/bin/python tools/vendor_negpy_capture.py 0.71.1 [--fetch]

--fetch first fetches only that tag, under its own ref name (refs/negpy-tags/<tag>), so NegPy's tags
never enter the fork's tag namespace. The files are read with `git show`, their imports moved to the
`negpy_capture` package, Lobster Roll's few patches applied (PATCHES), and written over the
vendored copy. Then update VENDORED.md by hand (tag,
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

# Lobster Roll's own changes, applied after the import rewrites as exact text replacements (see
# VENDORED.md, "Local changes"). Each `old` must occur exactly once, so a NegPy update that moves the
# code fails here instead of shipping unpatched.
PATCHES: dict[str, tuple[tuple[str, str], ...]] = {
    "gphoto.py": (
        # Live view in memory: an optional on_frame callback replaces the JPEG file.
        (
            "        on_magnifier_unusable: Optional[Callable[[str], None]] = None,\n    ) -> None:\n",
            "        on_magnifier_unusable: Optional[Callable[[str], None]] = None,\n"
            "        on_frame: Optional[Callable[[bytes], None]] = None,\n    ) -> None:\n",
        ),
        (
            "        self._on_magnifier_unusable = on_magnifier_unusable\n",
            "        self._on_magnifier_unusable = on_magnifier_unusable\n"
            "        # Lobster Roll: when set, each live-view frame goes to this callable, in memory, instead\n"
            "        # of to jpeg_path. It runs on the preview thread and must return quickly.\n"
            "        self._on_frame = on_frame\n",
        ),
        (
            "    def _publish_frame(self, data: bytes) -> None:\n",
            "    def _publish_frame(self, data: bytes) -> None:\n"
            "        if self._on_frame is not None:  # Lobster Roll: in memory, no file to poll\n"
            "            self._on_frame(data)\n"
            "            return\n",
        ),
        # A non-RAW still gets its own error type, so the app can tell it from a failed capture.
        (
            'class GphotoError(RuntimeError):\n    """A camera operation failed."""\n',
            'class GphotoError(RuntimeError):\n    """A camera operation failed."""\n\n\n'
            "class NotRawError(GphotoError):\n"
            '    """The camera sent a JPEG or another non-RAW file (Lobster Roll: typed so the app can say why)."""\n',
        ),
        (
            '        raise GphotoError(tr("camera returned {value}, not a RAW file',
            '        raise NotRawError(tr("camera returned {value}, not a RAW file',
        ),
    ),
}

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
        for old, new in PATCHES.get(dst, ()):
            if text.count(old) != 1:
                problems.append(
                    f"{dst}: the patch for {old.strip().splitlines()[0]!r} matches {text.count(old)} times, not once"
                )
                continue
            text = text.replace(old, new)
        for name in NEGPY_IMPORT.findall(text):
            if name not in ALLOWED_NEGPY:
                problems.append(f"{dst}: imports {name}, which is neither vendored nor in DumbConvert's NegPy")
        changed = "imports moved and patched for Lobster Roll" if dst in PATCHES else "imports moved"
        header = (
            f"# Vendored from NegPy {tag} ({commit[:7]}), negpy/infrastructure/{src}; {changed}, see VENDORED.md.\n"
        )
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
