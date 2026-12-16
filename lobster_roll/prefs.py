"""Lobster Roll's settings. All lobster_roll code reads and writes preferences only through settings()."""

import dumbconvert


def settings():
    """The app's saved settings, the same store as DumbConvert's (see dumbconvert.settings()).
    Looked up at call time, so tests can point it at an isolated store."""
    return dumbconvert.settings()
