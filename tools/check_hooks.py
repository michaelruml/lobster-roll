"""Check that every Lobster Roll hook in DumbConvert's own files is still there.

Run:  python tools/check_hooks.py

Lobster Roll changes DumbConvert's files only at a few hooks, each marked with a comment
`# LOBSTER-ROLL HOOK: <name>`. A merge from upstream can drop one without a conflict, so after
every merge (and in CI) this script checks the files below for each hook listed in HOOKS.
It fails if a listed hook is missing or appears twice, and if a file carries a marker that is not
listed, so the list and the code never drift apart. See docs/UPSTREAM.md.
"""

import re
import sys
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

# File (relative to the repository) -> the hooks it must carry. Add a hook here when you add one.
HOOKS = {
    "dumbconvert/__init__.py": ("settings-identity",),
    "dumbconvert/app.py": ("about", "capture-tab", "capture-tab-switch", "capture-tab-toolbars",
                           "frame-advance", "manual-folder"),
}

MARKER = re.compile(r"#\s*LOBSTER-ROLL HOOK:\s*([A-Za-z0-9_-]+)")


def check(root=REPO, hooks=HOOKS):
    """The problems found, one line each. An empty list means every hook is in place."""
    problems = []
    for name, expected in hooks.items():
        path = Path(root) / name
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as e:
            problems.append(f"{name}: cannot read it ({e.strerror or e})")
            continue
        found = Counter(MARKER.findall(text))
        for hook in expected:
            if found[hook] == 0:
                problems.append(f"{name}: hook '{hook}' is missing")
            elif found[hook] > 1:
                problems.append(f"{name}: hook '{hook}' is marked {found[hook]} times")
        for hook in sorted(set(found) - set(expected)):
            problems.append(f"{name}: hook '{hook}' is not listed in tools/check_hooks.py")
    return problems


def main():
    problems = check()
    if problems:
        for line in problems:
            print(line, file=sys.stderr)
        print(f"{len(problems)} hook problem(s). See docs/UPSTREAM.md.", file=sys.stderr)
        return 1
    count = sum(len(v) for v in HOOKS.values())
    print(f"All {count} Lobster Roll hooks in place.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
