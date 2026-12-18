"""Repoint the bundle's shared liblcms2.2.dylib at imagecodecs' own copy, then prove every user of it still
finds its symbols. Run by packaging/build_lobster_roll.sh after slim.py and before signing:

    python packaging/fix_dylibs_lobster_roll.py "dist/Lobster Roll.app"

Taken from NegPy 0.71.1's `build.py` (`fix_lcms2_dylib_collision()`, tag `refs/negpy-tags/0.71.1`).
Pillow, rawpy and imagecodecs each ship a liblcms2.2.dylib; PyInstaller keeps one of them, picked at
random, at the top of Contents/Frameworks for all of them. NegPy found that the pick can lack symbols
another library needs, so it points the top-level name at imagecodecs' copy, which has them all, and
stops the build if any known user of liblcms2 would still miss a symbol. Exits 1 (and the build stops)
on any gap. Upstream's build.sh does not have this step; it is Lobster Roll's alone.
"""

import functools
import os
import subprocess
import sys
from pathlib import Path

# Every .so/.dylib under Contents/Frameworks known to link liblcms2.2.dylib (NegPy's list; the cv2 entry
# matches nothing here, DumbConvert has no OpenCV).
LCMS2_CONSUMER_GLOBS = (
    "PIL/_imagingcms*.so",
    "rawpy/libraw_r*.dylib",
    "imagecodecs/_cms.abi3.so",
    "imagecodecs/_jpeg2k.abi3.so",
    "libjxl_cms*.dylib",
    "cv2/*/libjxl_cms*.dylib",
)


@functools.lru_cache(maxsize=None)
def nm_symbols(path: str, *, defined: bool) -> frozenset[str]:
    """A Mach-O file's defined exported (-gU) or undefined (-u) symbol names."""
    flag = "-gU" if defined else "-u"
    out = subprocess.run(["nm", flag, path], capture_output=True, text=True, check=True).stdout
    if defined:
        return frozenset(line.split()[-1] for line in out.splitlines() if line.strip())
    return frozenset(line.strip() for line in out.splitlines() if line.strip())


def fix_lcms2_dylib_collision(app: Path) -> int:
    frameworks = app / "Contents" / "Frameworks"
    canonical = frameworks / "liblcms2.2.dylib"
    # PyInstaller keeps a package's `.dylibs` as `__dot__dylibs` with a `.dylibs` link to it: one file, two names
    matches = sorted({p.resolve() for p in frameworks.glob("imagecodecs/*/liblcms2.2.dylib")})
    if len(matches) != 1:
        print(f"fix_dylibs: expected exactly one imagecodecs liblcms2.2.dylib under {frameworks}, found "
              f"{[str(m) for m in matches]}", file=sys.stderr)
        return 1
    rel_target = os.path.relpath(matches[0], frameworks)
    if canonical.is_symlink() or canonical.exists():
        canonical.unlink()
    canonical.symlink_to(rel_target)
    print(f"fix_dylibs: Contents/Frameworks/liblcms2.2.dylib -> {rel_target} (imagecodecs' own liblcms2)")

    exports = nm_symbols(str(matches[0]), defined=True)
    gaps = []
    for pattern in LCMS2_CONSUMER_GLOBS:
        for consumer in frameworks.glob(pattern):
            needed = {s for s in nm_symbols(str(consumer), defined=False) if s.startswith("_cms")}
            missing = needed - exports
            if missing:
                gaps.append(f"  {consumer.relative_to(frameworks)}: missing {sorted(missing)}")
    if gaps:
        print("fix_dylibs: imagecodecs' liblcms2.2.dylib lacks symbols other libraries need:\n" + "\n".join(gaps),
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(fix_lcms2_dylib_collision(Path(sys.argv[1])))
