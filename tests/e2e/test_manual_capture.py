"""Scenario 1: manual capture. Jog, Advance One Frame, Capture Frame, the file on disk, Open in Convert."""

from __future__ import annotations

from e2e_app import ROLLER_ERROR, App

from lobster_roll.advance.strategy import PRESETS

PITCH_35_MM = PRESETS["35 mm"].pitch_mm     # 38 mm: reviewed by LH-AIO 2026-12-17 (fact sheet §7)


def test_jog_advance_capture_and_open_in_convert(app: App):
    app.rig.load("35 mm")                                     # a 6-frame strip at the loading point
    start = app.rig.offset_mm()

    app.click("jogForward10")
    app.wait_still()
    after_jog = app.rig.offset_mm()
    assert abs((after_jog - start) - 10.0) <= 10.0 * ROLLER_ERROR, "the film moved about 10 mm forward"
    assert app.status() == "Moved the film 10 mm forward."

    app.click("advanceFrame")
    app.wait_still()
    advanced = app.rig.offset_mm() - after_jog
    assert abs(advanced - PITCH_35_MM) <= PITCH_35_MM * ROLLER_ERROR, "one 35 mm frame"
    assert app.status() == "Advanced the film one frame (38 mm)."
    assert isinstance(app.done_events()[-1].moved_mm, float), "the device reported done"

    app.click("captureFrame")
    app.wait(lambda: app.manual.last_capture is not None, "the frame to be saved")
    path = app.manual.last_capture
    assert path == app.manual_folder / "frame-0001.DNG"
    assert path.is_file() and path.stat().st_size > 0
    assert [p.name for p in app.manual_folder.iterdir()] == ["frame-0001.DNG"]
    shot = app.frame_shots()[-1]
    assert shot.path == path
    assert shot.film_offset_mm is not None and abs(shot.film_offset_mm - app.rig.offset_mm()) < 0.01, \
        "the camera saw the film where it really stands"

    app.click("openInConvert")
    app.wait(lambda: app.win.main_stack.currentIndex() == 0, "the Convert tab")
    assert app.win.tab_buttons[0].isChecked()
    group = app.win.group
    assert group is not None and group.kind == "frames"
    assert [ph.path for ph in group.photos] == [path]
