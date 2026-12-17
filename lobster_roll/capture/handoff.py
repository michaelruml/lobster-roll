"""Hand a scanned roll to Convert: DumbConvert's own entry point for a finished folder, nothing patched.

    hand_over(main_window, folder, "Roll_012")

The folder is one roll as `MainWindow.add_rolls` takes it: every image directly in it, in file-name
order, names starting with "." skipped, so `.roll.json`, `superseded/` and `liveview/` stay out. DumbConvert
names the roll after the folder (`2026-12-17_Roll_012`); the roll's own name replaces it, then the Convert
tab shows and DumbConvert analyses the roll ("Analysing the roll…") by itself.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

__all__ = ["hand_over"]


def hand_over(main_window: Any, folder: Path | str, roll_name: str) -> Any:
    """Add `folder` to Convert as one roll titled `roll_name` and show the Convert tab.

    Returns the roll (DumbConvert's `Group`), or None when the folder held no image: then DumbConvert's
    own "No images found…" message stands and the tab stays as it is."""
    before = list(main_window.groups)
    main_window.add_rolls([Path(folder)])
    group = main_window.group                # add_rolls shows the roll it added
    if group is None or any(group is g for g in before):
        return None
    main_window.rename_group(group, roll_name)
    main_window.set_tab(0)
    return group
