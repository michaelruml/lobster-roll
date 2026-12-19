#!/usr/bin/env bash
# The end-to-end tests (tests/e2e/): the real Lobster Roll window on a simulated Robolobster and the
# simulated camera, every scenario in both modes (in-process simulator and SimServer over TCP),
# offscreen, with pytest and pytest-qt (requirements-dev.txt). docs/SIMULATOR.md, "Writing an E2E test".
#
#   tools/run_e2e.sh                       every scenario, both modes (about 40 minutes: the film moves
#                                          in real time)
#   tools/run_e2e.sh -k inprocess          pytest's own arguments are passed on
#
# Nothing is left behind: pytest's temporary folders go to a fresh folder under $TMPDIR (--basetemp),
# and so does the scratch folder of tests/support.py (TMPDIR is pointed there for the run); the folder
# is removed on exit, also on failure. The run fails if it left a dumbconvert-tests-* or pytest-of-*
# folder behind, in $TMPDIR or in its own folder.
set -euo pipefail

cd "$(dirname "$0")/.."
python=${PYTHON:-.venv/bin/python}
[ -x "$python" ] || python=python3

tmp_root=${TMPDIR:-/tmp}
tmp_root=${tmp_root%/}
stamp=$(mktemp "$tmp_root/lobster-roll-e2e-stamp.XXXXXX")       # older than anything the run makes
base=$(mktemp -d "$tmp_root/lobster-roll-e2e.XXXXXX")
mkdir -p "$base/tmp"

leftovers() {  # dumbconvert-tests-* and pytest-of-* folders in $1, newer than the stamp
    find "$1" -mindepth 1 -maxdepth 1 -type d \( -name 'dumbconvert-tests-*' -o -name 'pytest-of-*' \) \
        -newer "$stamp" 2>/dev/null || true
}

finish() {
    local status=$? left
    left=$( { leftovers "$tmp_root"; leftovers "$base/tmp"; } )
    rm -rf "$base" "$stamp"
    if [ -n "$left" ]; then
        echo "run_e2e.sh: the run left scratch folders behind:" >&2
        echo "$left" >&2
        [ "$status" -ne 0 ] || status=1
    fi
    exit "$status"
}
trap finish EXIT

QT_QPA_PLATFORM=offscreen TMPDIR="$base/tmp" "$python" -m pytest tests/e2e \
    -p no:cacheprovider -o qt_api=pyside6 --basetemp="$base/pytest" -ra "$@"
