"""DumbConvert: a simple film-negative converter on the NegPy engine."""

__version__ = "0.2.1"

_LEGACY = ("SimpleNeg", "SimpleNeg")     # where versions up to 0.1.0-beta.2 kept the settings
# LOBSTER-ROLL HOOK: settings-identity. Organisation and app name of the settings; upstream's are
# ("DumbConvert", "DumbConvert"). Under any other name the copy from the old name is off, so
# Lobster Roll never reads another app's settings.
IDENTITY = ("Lobster Roll", "Lobster Roll")


def settings():
    """The app's saved settings (preferences, key bindings, camera and lens presets). On the first run
    after an update, the settings an earlier version kept under its old name are copied over once."""
    from PySide6.QtCore import QSettings
    if IDENTITY != ("DumbConvert", "DumbConvert"):
        return QSettings(*IDENTITY)
    return move_legacy(QSettings(*IDENTITY), QSettings(*_LEGACY))


def move_legacy(new, old):
    """Copies every setting of `old` that `new` lacks, once (a flag in `new` remembers it); returns `new`."""
    if not new.value("moved_from_legacy", False, type=bool):
        for key in old.allKeys():
            if not new.contains(key):
                new.setValue(key, old.value(key))
        new.setValue("moved_from_legacy", True)
    return new
