"""Upstream's slim.py for Lobster Roll.app, plus removing the links slim.py leaves pointing at nothing.

Run by packaging/build_lobster_roll.sh after PyInstaller and before signing:

    python packaging/slim_lobster_roll.py "dist/Lobster Roll.app"

slim.py (DumbConvert's, never edited here) removes unused image codecs and Qt parts from
Contents/Frameworks, and proves nothing left links to them. It keeps libgphoto2, libusb and libltdl: it
only touches imagecodecs and Qt. But PyInstaller also puts a link to each top-level library and
framework in Contents/Frameworks (and the other way round in Contents/Resources), and slim.py leaves
those links behind. A link that points at nothing makes `codesign --verify --strict` fail ("No such
file or directory"), so they go here, after slim.py's own check has passed.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import slim  # noqa: E402  (packaging/slim.py, upstream's)


def dangling_links(app: Path) -> list[Path]:
    """Every link in the app whose target does not exist (a link to a removed link counts too)."""
    return sorted(p for p in app.rglob("*") if p.is_symlink() and not p.exists())


def remove_dangling_links(app: Path) -> int:
    removed = 0
    while links := dangling_links(app):         # again: removing one may leave another pointing at nothing
        for link in links:
            link.unlink()
        removed += len(links)
    print(f"slim_lobster_roll: removed {removed} links that pointed at what slim.py removed")
    return removed


def broken_references(app: Path) -> list[str]:
    """slim.py's proof again, now that the dangling links are gone: slim.py counted a library as still
    there when only a link of its name was left. Every @rpath/@loader_path library a binary loads must
    still exist in the app under its name."""
    left = {f.name for f in app.rglob("*") if f.exists()}
    broken = []
    for f in app.rglob("*"):
        if f.is_file() and not f.is_symlink() and slim.is_macho(f):
            broken += [f"{f.relative_to(app)} -> {ref}" for ref in slim.links(f)
                       if ref.startswith("@") and Path(ref).name not in left]
    return sorted(set(broken))


def main(app: Path) -> int:
    code = slim.main(app)
    if code != 0:
        return code
    remove_dangling_links(app)
    broken = broken_references(app)
    if broken:
        print("slim_lobster_roll: these load a library that is gone:\n  " + "\n  ".join(broken), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
