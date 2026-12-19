"""Scenario 7: the measuring wizard (Set Up Robolobster… › Advanced…) through Save to Robolobster, then
Check Calibration… measures the drift.

The person reads the film where it really is (the rig's truth, as they would read the leading edge
against the crosshair) for every mark, distance and position the wizard asks for, as
`lr_tests/test_calibration_page.py` does on a virtual clock. The strip is the 35 mm format's 6-frame
strip (228 mm, `strategy.PRESETS`), the shortest the wizard takes.
"""

from __future__ import annotations

from e2e_app import CENTRED_MM, App
from PySide6.QtWidgets import QCheckBox, QLineEdit

from lobster_roll.advance.strategy import PRESETS
from lobster_roll.calibration.check import ADVANCES
from lobster_roll.calibration.check_page import CheckCalibrationDialog
from lobster_roll.calibration.page import SAVE_TEXT, CalibrationDialog, SetUpDialog
from lobster_roll.calibration.wizard import StepKey

PRESET = PRESETS["35 mm"]
STRIP_MM = PRESET.strip_mm                 # 228 mm
STEP_S = 120.0                             # the longest one step's moves may take
DRIFT_READ_MM = 0.2                        # how closely live view reads the drift the film truth shows
CALIBRATED_DRIFT_MM = 1.0                  # after calibration (uncalibrated: about 2 % of 5 frames, 3.8 mm)


def edge(app: App) -> float:
    """The film's leading edge from the gate centre (the crosshair), as the person reads it."""
    return float(app.rig.film()["leading_edge_mm"])


def type_into(app: App, dlg, key: str, value: float | str) -> None:
    e = dlg.findChild(QLineEdit, f"calib_{key}")
    assert e is not None, key
    e.selectAll()
    app.qtbot.keyClicks(e, value if isinstance(value, str) else f"{value:.3f}")


def ready(app: App, dlg: CalibrationDialog) -> None:
    app.wait(lambda: not dlg.busy and dlg.wizard is not None and not dlg.wizard.pending_moves,
             "the calibration step's moves", STEP_S)
    assert dlg.error.isHidden(), dlg.error.text()


def test_calibrate_then_check_calibration(app: App):
    assert not app.page.calibrated
    app.rig.load("35 mm")
    app.jog_to(0.0)                              # feed the leading edge to the crosshair

    app.click("setUp")
    setup = app.manual.calibration
    assert isinstance(setup, SetUpDialog) and setup.isVisible()
    app.wait(lambda: setup.setup is not None, "the device's settings")
    setup.advanced_link.linkActivated.emit("advanced")          # Advanced…: the measuring wizard
    app.wait(lambda: isinstance(app.manual.calibration, CalibrationDialog), "the measuring wizard")
    dlg = app.manual.calibration
    assert isinstance(dlg, CalibrationDialog) and dlg.isVisible()
    ready(app, dlg)
    wiz = dlg.wizard
    assert wiz is not None
    seen: list[StepKey] = []
    mark = 0.0
    while True:
        key = wiz.step.key
        seen.append(key)
        if key is StepKey.STRIP:
            type_into(app, dlg, "strip_mm", f"{STRIP_MM:g}")
        elif key is StepKey.CHECK_OFFER:
            box = dlg.findChild(QCheckBox, "calib_check")
            assert box is not None
            box.setChecked(False)
        elif key is StepKey.FEED:
            assert abs(edge(app)) <= CENTRED_MM, "fed in to the crosshair"
        elif key in (StepKey.FIRST_MARK, StepKey.SECOND_MARK, StepKey.BOTH_MARK):
            mark = edge(app)
        elif key in (StepKey.FIRST_DISTANCE, StepKey.SECOND_DISTANCE, StepKey.BOTH_DISTANCE):
            type_into(app, dlg, "measured_mm", edge(app) - mark)
        elif key is StepKey.RESULT:
            assert dlg.next_btn.text() == SAVE_TEXT
        elif key is StepKey.DONE:
            assert dlg.next_btn.text() == "Done"
            dlg.next_btn.click()
            break
        else:                                    # the back-and-forth steps: where the mark is now
            type_into(app, dlg, "position_mm", edge(app))
        assert dlg.next_btn.isEnabled(), key
        dlg.next_btn.click()
        ready(app, dlg)

    assert StepKey.RESULT in seen and seen[-1] is StepKey.DONE
    app.wait(lambda: app.manual.calibration is None, "the dialog to close")
    assert app.page.calibrated
    assert app.page.note_label.isHidden(), "the Not calibrated note goes"
    assert app.rig.truth()["device"]["calibrated"], "the block was written to the Robolobster"
    assert "Calibration saved" in app.status()

    # Check Calibration: a fresh strip, frame 1 centred with the arrows, then five advances in live view
    app.rig.load("35 mm")
    app.jog_to(PRESET.pitch_mm / 2)
    start = app.rig.offset_mm()
    app.click("checkCalibration")
    check = app.manual.calibration
    assert isinstance(check, CheckCalibrationDialog) and check.isVisible()
    strip = check.findChild(QLineEdit, "calib_strip_mm")
    assert strip is not None and strip.text() == f"{STRIP_MM:g}", "the strip of the format in Settings"
    check.next_btn.click()                                           # Start
    app.wait(lambda: check.outcome is not None or check.failed, "the check to end", STEP_S)
    assert not check.failed, check.error.text()
    result = check.outcome
    assert result is not None
    truth = app.rig.offset_mm() - start - ADVANCES * PRESET.pitch_mm
    assert abs(result.drift_mm - truth) <= DRIFT_READ_MM, (result.drift_mm, truth)
    assert abs(truth) < CALIBRATED_DRIFT_MM, "a calibrated Robolobster hardly drifts"
    assert check.text.text() == result.summary and result.summary.startswith("Drift after 5 frames:")
    assert app.status() == result.summary
    check.next_btn.click()                                           # Done
    app.wait(lambda: app.manual.calibration is None, "the check to close")
