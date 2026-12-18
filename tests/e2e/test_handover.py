"""Scenario 8: a scanned roll is handed to Convert under its name, then one frame is exported.

The export goes through DumbConvert's own Export button and window; only the window's `exec` is
answered here, the way a person fills it in: this frame only, into a folder in the test's `tmp_path`,
without revealing it in the Finder.
"""

from __future__ import annotations

import re

import pytest
from e2e_app import App

import dumbconvert.app as dc
import support
from lobster_roll.advance.strategy import PRESETS
from lobster_roll.capture.roll_job import State

FRAMES = PRESETS["35 mm"].frames_per_strip       # one 6-frame 35 mm strip
CONVERT_S = 600.0                                # Convert analyses and exports the roll in the background


def test_the_roll_goes_to_convert_and_one_frame_is_exported(app: App, tmp_path, monkeypatch: pytest.MonkeyPatch):
    app.start_roll("Roll_E2E", FRAMES, FRAMES)
    app.answer(State.DONE, handle=app.loading("35 mm"))

    folder = app.roll_folder()
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}_Roll_E2E", folder.name)
    win = app.win
    app.wait(lambda: win.main_stack.currentIndex() == 0, "the Convert tab")
    assert win.tab_buttons[0].isChecked()
    rolls = [g for g in win.groups if g.kind == "roll"]
    assert len(rolls) == 1, "handed over once"
    roll = rolls[0]
    assert roll.name == "Roll_E2E", "the roll's name, not the dated folder's"
    assert [ph.path for ph in roll.photos] == [folder / f"Roll_E2E_F0{k}.DNG" for k in range(1, FRAMES + 1)]
    assert win.group is roll
    support.idle(win, CONVERT_S)                 # "Analysing the roll…" ends

    dest = tmp_path / "Export"
    shown: list[list[str]] = []

    def fill_in(dlg: dc.ExportDialog) -> int:
        items = [dlg.scope.itemText(i) for i in range(dlg.scope.count())]
        shown.append(items)
        dlg.scope.setCurrentIndex(items.index("This frame"))
        dlg.dest.setText(str(dest))
        dlg.reveal.setChecked(False)
        dlg.trash.setChecked(False)
        return 1                                 # Export
    monkeypatch.setattr(dc.ExportDialog, "exec", fill_in)
    win.grid.clearSelection()
    win.grid.item(0).setSelected(True)           # frame 1, selected in the grid
    assert win.export_btn.isEnabled()
    win.export_btn.click()

    assert shown and "This frame" in shown[0]
    app.wait(lambda: win._export_left == 0 and dest.is_dir() and any(dest.iterdir()), "the export", CONVERT_S)
    support.idle(win, CONVERT_S)
    exported = [f for f in dest.rglob("*") if f.is_file()]
    assert len(exported) == 1, exported
    assert exported[0].stat().st_size > 0
    assert exported[0].stem == "Roll_E2E_F01", "named after frame 1 (the default pattern, {name})"
