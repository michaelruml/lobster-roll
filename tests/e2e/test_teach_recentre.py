"""Scenario 9: teaching the frame spacing and Re-centre, on whole uncut 120 6×7 rolls.

A `SimulatedPerson` (tests/lr_tests/centring.py) centres every frame the roll asks for with the Capture
page's keys (Shift+arrow, arrow, Alt+arrow) and confirms it with Return, as at the bench: their aim is
off by up to `SIGMA_MM` (est. 0.2 mm), seeded as in the unit tests (test_teach.py, test_recentre.py).
They read live view as the film truth (`Rig.offset_mm`). The Robolobster is never set up here: its
rollers keep the simulator's hidden error (2 % fast on the first), which the taught spacing, in the
device's own mm, cancels out.

- Teaching: noise and latency on in live view (`LiveViewEffects`, at their estimates), frames 1-3
  taught, the rest scanned at the learned spacing.
- Re-centre: a roll whose spacing grows 0.02 mm a frame (est., `pitch_drift_mm_per_frame`), with
  Re-centre clicked (and C pressed) every second frame.

Frame 10, the last, is carried by the second roller alone (the roll's tail has left the first), whose
hidden error differs from the first's and is not asked about on a whole roll (test_roll_scan.py's uncut
rolls): it is checked to the rollers' uncalibrated error, not the centring.
"""

from __future__ import annotations

from typing import Any

from e2e_app import ROLLER_ERROR, App
from lr_tests.centring import SIGMA_MM, SimulatedPerson
from PySide6.QtCore import Qt

from lobster_roll.advance import strategy as s
from lobster_roll.advance.strategy import PRESETS
from lobster_roll.advance.strip import NIP_SPACING_MM, UNCUT_FRAMES, frame_centre_mm
from lobster_roll.capture import roll_job as rj
from lobster_roll.capture.roll_job import PromptKind, State, learned_text, recentre_text, teach_text
from lobster_roll.device import protocol as p

FORMAT = "120 6×7"
FRAMES = UNCUT_FRAMES[FORMAT][0]                  # 10 frames, 77 mm apart
PITCH = PRESETS[FORMAT].pitch_mm
FRAME_S = 120.0                                   # the longest one frame may take, centring included
LEARNED_MM = 0.1                                  # est.: the learned spacing (as film moved) from the truth
TAUGHT_MM = SIGMA_MM + 0.06                       # a centred frame is scanned where the person left it
KEPT_MM = 0.3                                     # est.: every frame, re-centred every second frame
DRIFT_MM = 0.02                                   # est.: spool drift per frame a running spacing follows
REALISTIC = {"latency_s": True, "noise": True, "blur_px": True}


def centres(film: dict[str, Any]) -> list[float]:
    """Where each frame of the loaded film is centred, from its leading edge (the film truth at load)."""
    return [film["leader_mm"] + frame_centre_mm(k, film["pitch_mm"], tuple(film["frame_pitches"]),
                                                film["pitch_drift_mm_per_frame"])
            for k in range(1, film["frames"] + 1)]


def second_roller_frame(film: dict[str, Any]) -> int:
    """The first frame the second roller carries alone: its centre is past where the tail leaves the first."""
    return next(k for k, c in enumerate(centres(film), 1) if c >= film["length_mm"] - NIP_SPACING_MM / 2)


def scan(app: App, seed: int, recentre_after: tuple[int, ...] = (), **film: Any):
    """Scan a whole uncut 120 6×7 roll, the person centring what the roll asks; Re-centre is clicked once
    the frames in `recentre_after` are saved (C pressed for every second one). Returns the job, the
    prompts, the film as loaded and every frame's offset from its centre when it was scanned (mm)."""
    app.choose_format(FORMAT)
    app.person = SimulatedPerson(seed=seed)
    loaded: list[dict[str, Any]] = []

    def handle(prompt):
        if prompt.kind == PromptKind.LOAD:
            loaded.append(app.rig.load(FORMAT, uncut=True, **film))
    job = app.start_roll("Roll_E2E", FRAMES, FRAMES)
    prompts = []
    for n, after in enumerate(recentre_after):
        prompts += app.answer(handle=handle, stop=lambda k=after: job.frames_saved >= k, timeout_s=FRAME_S)
        assert job.frames_saved == after and job.state not in (State.DONE, State.IDLE)
        if n % 2:
            app.press(Qt.Key.Key_C)                            # C, as the button
        else:
            app.click(app.page.recentre_btn)
    prompts += app.answer(State.DONE, handle=handle, timeout_s=FRAME_S)

    assert len(loaded) == 1, "one roll, loaded once"
    shots = app.frame_shots()
    assert [sh.path.name for sh in shots] == [f"{rj.frame_stem('Roll_E2E', k, FRAMES)}.DNG"
                                              for k in range(1, FRAMES + 1)], "every frame, none wasted"
    where = centres(loaded[0])
    offsets = [sh.film_offset_mm - c for sh, c in zip(shots, where, strict=True)]  # type: ignore[operator]
    assert not [e for e in app.events if isinstance(e, p.StoppedEvent)], "no move was cut short"
    return job, prompts, loaded[0], offsets


def test_teaching_an_uncut_120_roll_with_noise_and_latency_then_scanning_it(app: App):
    assert (FRAMES, s.teach_frames()) == (10, 3)
    job, prompts, film, offsets = scan(app, seed=11, camera=REALISTIC)

    assert app.rig.truth()["camera"], "live view's effects were on"
    teach = [pr for pr in prompts if pr.kind == PromptKind.TEACH]
    assert [pr.kind for pr in prompts] == [PromptKind.FILM_PARTS, PromptKind.LOAD, *[PromptKind.TEACH] * 3]
    assert [(pr.frame, pr.text) for pr in teach] == [(k, teach_text(k)) for k in (1, 2, 3)]
    for k in (1, 2, 3):
        assert abs(offsets[k - 1]) <= TAUGHT_MM, f"taught frame {k} scanned where centred: {offsets[k - 1]:+.3f} mm"

    # The spacing learned, as the film moved: frames 4-9 are each one learned spacing apart (the first roller)
    learned = job.roll.pitch_override_mm
    assert learned is not None
    last = second_roller_frame(film)
    assert last == FRAMES, "only the last frame rides on the second roller alone"
    gaps = [b - a for a, b in zip(offsets[2:last - 1], offsets[3:last - 1])]   # frame 3 -> 4 ... 8 -> 9
    moved = PITCH + sum(gaps) / len(gaps)
    assert abs(moved - PITCH) <= LEARNED_MM, f"learned {moved:.3f} mm of film a frame, truth {PITCH:g}"
    assert abs(learned * 1.02 - PITCH) <= LEARNED_MM + PITCH * 0.005, "in the device's mm: the 2 % cancels out"
    assert abs(offsets[last - 1]) <= 2 * ROLLER_ERROR * PITCH, "the second roller, uncalibrated"

    state = rj.load_state(app.roll_folder())
    assert state is not None
    assert (state.state, state.pitch_override_mm, state.spec.teach_frames) == (State.DONE, learned, 3)
    assert learned_text(learned) == f"Frame spacing learned: {learned:.1f} mm."
    info = app.manual.camera_info
    assert info is not None
    assert s.taught_pitch_mm(info.model, FORMAT) == learned, "remembered for this camera and format"


def test_re_centre_mid_roll_keeps_a_drifting_roll_centred(app: App):
    job, prompts, film, offsets = scan(app, seed=2, recentre_after=(4, 6, 8), pitch_drift_mm_per_frame=DRIFT_MM)

    assert film["pitch_drift_mm_per_frame"] == DRIFT_MM
    recentred = [pr for pr in prompts if pr.kind == PromptKind.RECENTRE]
    assert [(pr.frame, pr.text) for pr in recentred] == [(k, recentre_text(k)) for k in (5, 7, 9)]
    assert [pr.frame for pr in prompts if pr.kind == PromptKind.TEACH] == [1, 2, 3]
    last = second_roller_frame(film)
    assert last == FRAMES
    bad = [(k, round(off, 3)) for k, off in enumerate(offsets[:last - 1], 1) if abs(off) > KEPT_MM]
    assert not bad, f"frames more than {KEPT_MM} mm from the centre (frame, offset): {bad}"
    assert abs(offsets[last - 1]) <= 2 * ROLLER_ERROR * PITCH, "the second roller, uncalibrated"
    assert len(job.roll.travels_mm) == rj.RUNNING_TRAVELS, "the running spacing: the last 5 travels"
    taught = job.roll.taught_mm
    assert taught and job.pitch_mm > sum(taught) / len(taught), "the spacing followed the drift"
    state = rj.load_state(app.roll_folder())
    assert state is not None and state.pitch_override_mm == job.roll.pitch_override_mm
