"""Scenarios 2-4: Roll scans. A whole uncut 35 mm roll, a whole uncut 120 roll, a short strip with the
70 mm leader, and the app's refusal of a strip and leader under 215 mm.

The film numbers are the reviewed constants (docs/SIMULATOR.md, "Film numbers"), read from their
modules, never written out here: the pitches and frames per strip from `strategy.PRESETS`, the uncut
rolls from `strip.UNCUT_FRAMES` and `uncut_length_mm` (placeholders, not defined in the design), the
leader from `DEFAULT_LEADER_MM` and the 215 mm minimum from `MIN_STRIP_MM`.
"""

from __future__ import annotations

from e2e_app import ROLLER_ERROR, App, assert_spacing

from lobster_roll.advance.strategy import DEFAULT_LEADER_MM, PRESETS
from lobster_roll.advance.strip import (
    MIN_STRIP_MM,
    NIP_SPACING_MM,
    UNCUT_FRAMES,
    UNCUT_LEADER_MM,
    load_move_mm,
    strip_length_mm,
    uncut_length_mm,
)
from lobster_roll.capture import roll_job as rj
from lobster_roll.capture.roll_job import SHORT_STRIP_WARNING, PromptKind, State, too_short_text
from lobster_roll.device import protocol as p

FRAME_S = 60.0                  # the longest one frame (or the first move to the gate) may take
TOP_LEVEL = {rj.STATE_FILE, rj.SUPERSEDED, rj.LIVEVIEW}


def frame_names(name: str, frames: int) -> list[str]:
    return [f"{rj.frame_stem(name, k, frames)}.DNG" for k in range(1, frames + 1)]


def scan_uncut_roll(app: App, fmt: str) -> None:
    """Scan a whole uncut roll of `fmt` as one strip: its default frame count, no leader."""
    frames = UNCUT_FRAMES[fmt][0]
    pitch = PRESETS[fmt].pitch_mm
    length = uncut_length_mm(frames, pitch)
    app.choose_format(fmt)
    job = app.start_roll("Roll_E2E", frames, frames)          # the whole roll is one strip
    loaded = []

    def handle(prompt):
        if prompt.kind == PromptKind.LOAD:
            loaded.append(app.rig.load(fmt, uncut=True))
    prompts = app.answer(State.DONE, handle=handle, timeout_s=FRAME_S)

    film = loaded[0]
    assert (film["uncut"], film["length_mm"], film["leader_mm"]) == (True, length, UNCUT_LEADER_MM)
    teach = [PromptKind.TEACH] * min(3, frames)                       # the first frames teach the spacing
    assert [pr.kind for pr in prompts] == [PromptKind.FILM_PARTS, PromptKind.LOAD, *teach], "no leader is asked for"
    assert prompts[1].detail == f"Strip 1 of 1: {frames} frames."
    assert prompts[1].leader_mm == 0.0
    assert job.spec.leader_for(frames) == 0.0

    folder = app.roll_folder()
    names = frame_names("Roll_E2E", frames)
    assert {f.name for f in folder.iterdir()} == TOP_LEVEL | set(names), "only the frames at the top"
    state = rj.load_state(folder)
    assert state is not None
    assert (state.state, state.saved) == (State.DONE, names)
    assert (state.spec.frames, state.spec.frames_per_strip, state.spec.pitch_mm) == (frames, frames, pitch)
    assert state.spec.preset == fmt

    shots = app.frame_shots()
    assert [sh.path.name for sh in shots] == names
    first = shots[0].film_offset_mm
    assert first is not None
    assert abs(first - pitch / 2) <= load_move_mm(0.0, pitch) * ROLLER_ERROR, "frame 1 right at the front"
    # The spacing is taught on the first roller. The last frames are carried by the second roller alone
    # (the roll's tail has left the first, half the rollers' spacing behind the gate), whose hidden error
    # differs from the first's (the trim, up to twice the rollers' error uncalibrated): this device was
    # never set up, and a whole uncut roll is not asked to re-centre at the hand-over.
    second = next(k for k in range(1, frames + 1) if (k - 0.5) * pitch >= length - NIP_SPACING_MM / 2)
    assert_spacing(shots[:second - 1], pitch)
    assert_spacing(shots[second - 2:], pitch, 2 * ROLLER_ERROR)
    # the load, the frame-to-frame advances and the move out: each ended with the device's done
    app.wait(lambda: len(app.done_events()) >= frames + 1, "the device's done for every move", 10)
    assert not [e for e in app.events if isinstance(e, p.StoppedEvent)], "no move was cut short"


def test_a_whole_uncut_35_mm_roll(app: App):
    assert UNCUT_FRAMES["35 mm"][0] == 36
    assert uncut_length_mm(36, PRESETS["35 mm"].pitch_mm) == 1368.0
    scan_uncut_roll(app, "35 mm")


def test_a_whole_uncut_120_roll(app: App):
    scan_uncut_roll(app, "120 6×9")                           # 8 frames, 92 mm apart: 736 mm


def test_a_short_strip_with_the_70_mm_leader(app: App):
    fmt = "120 6×7"
    preset = PRESETS[fmt]
    strip = strip_length_mm(preset.frames_per_strip, preset.pitch_mm)     # 2 frames: 154 mm
    assert MIN_STRIP_MM <= strip + DEFAULT_LEADER_MM < 228.0, "crosses, with little margin"
    app.choose_format(fmt)
    app.start_roll("Roll_E2E", preset.frames_per_strip, preset.frames_per_strip)
    prompts = app.answer(State.DONE, handle=app.loading(fmt, frames=preset.frames_per_strip,
                                                        leader_mm=DEFAULT_LEADER_MM), timeout_s=FRAME_S)

    kinds = [pr.kind for pr in prompts]
    assert kinds == [PromptKind.FILM_PARTS, PromptKind.LEADER, PromptKind.LOAD, PromptKind.TEACH, PromptKind.TEACH]
    leader = prompts[1]
    assert leader.text == "Add a leader of at least 70 mm."
    assert SHORT_STRIP_WARNING in leader.detail
    assert leader.leader_mm == DEFAULT_LEADER_MM, "the leader field offers the kit's 70 mm"
    assert prompts[2].detail == f"Strip 1 of 1: 2 frames, with {DEFAULT_LEADER_MM:g} mm of leader in front."
    assert app.page.roll_warning.text() == SHORT_STRIP_WARNING, "the short-strip warning stays on the page"

    shots = app.frame_shots()
    assert len(shots) == 2
    first = shots[0].film_offset_mm
    assert first is not None
    expected = DEFAULT_LEADER_MM + preset.pitch_mm / 2                   # frame 1 sits behind the leader
    assert abs(first - expected) <= load_move_mm(DEFAULT_LEADER_MM, preset.pitch_mm) * ROLLER_ERROR
    assert_spacing(shots, preset.pitch_mm)


def test_a_strip_and_leader_under_215_mm_is_refused_before_the_film_moves(app: App):
    """The app refuses it; the simulator is not expected to fail (`FilmTruth.holding()` would let a
    204-214 mm strip cross, docs/SIMULATOR.md, "Known differences")."""
    cases = (
        # format, frames on the strip, leader on the film and in the app, the questions before the refusal
        ("35 mm", 4, 0.0, [PromptKind.FILM_PARTS, PromptKind.LEADER]),   # 152 mm, "Leader used" 0 mm
        ("120 6×4.5", 3, DEFAULT_LEADER_MM, []),                         # 141 + 70 = 211 mm: refused at Start
    )
    for fmt, frames, leader, questions in cases:
        pitch = PRESETS[fmt].pitch_mm
        strip = strip_length_mm(frames, pitch)
        assert strip + leader < MIN_STRIP_MM
        refusal = too_short_text(strip)
        assert refusal.startswith("This strip is too short to cross between the rollers.")
        app.choose_format(fmt)
        app.rig.load(fmt, frames=frames, leader_mm=leader)
        before = app.rig.truth()
        job = app.start_roll("Roll_Short", frames, frames)

        def handle(prompt, typed=leader):
            if prompt.kind == PromptKind.LEADER:
                app.type_number(app.page.leader_used, typed)
        prompts = app.answer(handle=handle, stop=lambda said=refusal: app.status() == said)

        assert [pr.kind for pr in prompts] == questions, "never asked to load the strip"
        assert job.state == State.IDLE
        assert app.page.roll_prompt is None
        assert app.button("startRollScan").isEnabled(), "a new scan can start"
        after = app.rig.truth()
        assert after["film"]["offset_mm"] == before["film"]["offset_mm"], "the film never moved"
        assert after["device"]["pos_mm"] == before["device"]["pos_mm"]
        assert [sec["steps"] for sec in after["sections"]] == [sec["steps"] for sec in before["sections"]]
        assert not app.output.exists() or not any(app.output.glob("*Roll_Short*")), "no roll folder is left"
