"""Lobster Roll's settings. All lobster_roll code reads and writes preferences only through settings()."""

import logging

import dumbconvert

log = logging.getLogger("lobster_roll.prefs")


def settings():
    """The app's saved settings, the same store as DumbConvert's (see dumbconvert.settings()).
    Looked up at call time, so tests can point it at an isolated store."""
    return dumbconvert.settings()


def flag(key: str, default: bool = False) -> bool:
    """The saved on/off setting `key`; `default` when it was never set or the store cannot be read.

    For settings that only change how something behaves (a camera option, say), so that a broken store
    never stops the thing itself from working."""
    try:
        return bool(settings().value(key, default, type=bool))
    except Exception as e:  # noqa: BLE001 — a setting must never stop the caller
        log.warning("could not read %s: %s", key, e)
        return default
