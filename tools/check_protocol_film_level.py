"""Check that the Robolobster protocol stays film-level: it never names the hardware behind it.

Run:  python tools/check_protocol_film_level.py

The protocol talks about the film only (protocol/SPEC.md §0). Its spec, schemas, golden examples and
the Python codec must not contain the words in WORDS (whole words, any case, plural too, also inside
snake_case and camelCase names), because each would name a part of the transport a host could then
expect to address on its own. The one exception is a fenced block whose info string is `internal` (an "Internal" note for the firmware
author, as in SPEC.md):

    ```internal
    Internal: the coils are switched off within 50 ms of the last step.
    ```

Everything else, including ```json examples, is checked. An `internal` block that is never closed
is reported too, since it would hide the rest of the file.
"""

import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

# The files checked, as glob patterns relative to the repository. A pattern that matches nothing
# is a problem, so a renamed file cannot silently drop out of the check.
FILES = (
    "protocol/*.md",
    "protocol/schema/*.json",
    "protocol/examples/*.md",
    "protocol/examples/*/*.ndjson",
    "lobster_roll/device/protocol.py",
)

WORDS = ("motor", "nip", "coil", "GPIO", "left", "right")

# A whole word, any case, plural too. Underscores and case changes also end a word, so the names
# `left_speed`, `MOTOR_A` and `nipCount` are caught; `copyright` and `snipped` are not.
WORD = re.compile(r"(?<![A-Za-z0-9])(" + "|".join(WORDS) + r")s?(?![A-Za-z0-9])", re.IGNORECASE)
CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
# A CommonMark code fence: 3+ backticks or tildes, indented at most 3 spaces, then an info string.
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})\s*(\S*)")


def scan(text, name):
    """The problems in one file's text, one line each, as `name:line: ...`."""
    problems = []
    fence = None  # the open fence's marker (e.g. "```"), or None outside a fence
    internal = False  # whether the open fence is an internal note
    opened_at = 0
    for number, line in enumerate(text.splitlines(), start=1):
        match = FENCE.match(line)
        if fence is None and match:
            fence, info = match.group(1), match.group(2)
            internal = info.lower() == "internal"
            opened_at = number
            continue
        if fence is not None and match and match.group(1)[0] == fence[0] and len(match.group(1)) >= len(fence) \
                and not match.group(2):
            fence, internal = None, False
            continue
        if internal:
            continue
        for word in WORD.finditer(CAMEL.sub(" ", line)):
            problems.append(f"{name}:{number}: '{word.group(0)}' outside an internal note")
    if fence is not None and internal:
        problems.append(f"{name}:{opened_at}: internal note is never closed")
    return problems


def check(root=REPO, files=FILES):
    """The problems found, one line each. An empty list means the protocol is film-level."""
    root = Path(root)
    problems = []
    for pattern in files:
        paths = sorted(root.glob(pattern))
        if not paths:
            problems.append(f"{pattern}: no such file")
        for path in paths:
            name = path.relative_to(root).as_posix()
            try:
                text = path.read_text(encoding="utf-8")
            except OSError as e:
                problems.append(f"{name}: cannot read it ({e.strerror or e})")
                continue
            problems.extend(scan(text, name))
    return problems


def main():
    problems = check()
    if problems:
        for line in problems:
            print(line, file=sys.stderr)
        print(f"{len(problems)} hardware word(s) in the protocol. Move them into an ```internal note "
              "(protocol/SPEC.md §0) or say it in film terms.", file=sys.stderr)
        return 1
    count = sum(len(list(REPO.glob(p))) for p in FILES)
    print(f"Protocol is film-level: {count} files checked.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
