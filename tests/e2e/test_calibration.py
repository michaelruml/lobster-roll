"""Scenario 7: Set Up Robolobster… through Save to Robolobster with nobody measuring anything, then Check
Calibration… agrees; and the measuring wizard behind its Advanced… link (bench testing), the same way.

Set-up: the person only puts a strip in with frame 1 in the gate and clicks Continue; the set-up reads
live view (with its latency, noise and blur on, `LiveViewEffects.realistic`) on a Robolobster whose
rollers are off by the simulator's hidden error. Check Calibration then advances a fresh strip five frames
and reads the drift, checked against the film truth.

Measuring wizard: the person reads the film where it really is (the rig's truth, as they would read the leading edge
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
from lobster_roll.calibration.auto import Phase
from lobster_roll.calibration.page import SAVE_TEXT, SETUP_INTRO, SETUP_RUNNING, CalibrationDialog, SetUpDialog
from lobster_roll.calibration.wizard import StepKey

PRESET = PRESETS["35 mm"]
STRIP_MM = PRESET.strip_mm                 # 228 mm
STEP_S = 120.0                             # the longest one step's moves may take
DRIFT_READ_MM = 0.2                        # how closely live view reads the drift the film truth shows
CALIBRATED_DRIFT_MM = 1.0                  # after calibration (uncalibrated: about 2 % of 5 frames, 3.8 mm)
SET_UP_DRIFT_MM = 0.5                      # est.: after Set Up Robolobster (perforations give the scale)
SETUP_S = 300.0                            # the longest the whole set-up may take, in real time
REALISTIC = {"latency_s": True, "noise": True, "blur_px": True}   # live view's effects at their estimates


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


def check_calibration(app: App, within_mm: float) -> None:
    """Check Calibration… on a fresh strip, frame 1 centred with the arrows: five advances in live view.
    The drift it reads matches the film truth, and the truth is within `within_mm`."""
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
    assert abs(truth) < within_mm, f"a calibrated Robolobster hardly drifts: {truth:+.2f} mm"
    assert check.text.text() == result.summary and result.summary.startswith("Drift after 5 frames:")
    assert app.status() == result.summary
    check.next_btn.click()                                           # Done
    app.wait(lambda: app.manual.calibration is None, "the check to close")


def test_set_up_robolobster_then_check_calibration_agrees(app: App):
    assert not app.page.calibrated
    app.rig.load("35 mm", camera=REALISTIC)
    app.jog_to(PRESET.pitch_mm / 2)              # step 1: frame 1 in the gate
    start = app.rig.offset_mm()

    app.click("setUp")
    dlg = app.manual.calibration
    assert isinstance(dlg, SetUpDialog) and dlg.isVisible()
    app.wait(lambda: dlg.setup is not None and not dlg.busy, "the device's settings")
    assert dlg.text.text() == SETUP_INTRO
    assert not dlg.advanced_link.isHidden(), "Advanced… is offered before the film moves"
    app.click(dlg.next_btn)                      # Continue
    assert dlg.text.text() == SETUP_RUNNING
    assert not dlg.next_btn.isEnabled(), "nothing to click while it runs"
    app.wait(lambda: not dlg.running and not dlg.busy, "the set-up to end", SETUP_S)
    setup = dlg.setup
    assert setup is not None
    assert setup.phase is Phase.RESULT, setup.refusal
    result = setup.result
    assert result is not None
    assert result.summary.startswith("Robolobster is set up"), result.summary
    assert dlg.text.text() == result.summary
    assert result.trim_measured, "a cut strip's tail leaves the first roller: the trim is measured"
    assert result.film_per_mm is not None, "35 mm: the scale from the perforations"
    assert all(b is not None for b in result.backlash_mm), "both rollers' gear play"
    assert abs(app.rig.offset_mm() - start) <= 1.0, "frame 1 is back in the gate"
    assert not app.rig.truth()["device"]["calibrated"], "nothing is written before Save"

    assert dlg.next_btn.text() == SAVE_TEXT
    app.click(dlg.next_btn)                      # Save to Robolobster
    app.wait(lambda: setup.phase is Phase.DONE, "the block to be written")
    assert app.rig.truth()["device"]["calibrated"], "the block was written to the Robolobster"
    assert app.page.calibrated
    assert app.page.note_label.isHidden(), "the Not calibrated note goes"
    assert "Calibration saved" in app.status()
    assert dlg.next_btn.text() == "Done"
    app.click(dlg.next_btn)
    app.wait(lambda: app.manual.calibration is None, "the dialog to close")

    check_calibration(app, SET_UP_DRIFT_MM)


def test_the_measuring_wizard_behind_advanced_then_check_calibration(app: App):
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

    check_calibration(app, CALIBRATED_DRIFT_MM)
