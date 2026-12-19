"""Scenarios 5 and 6: Resume after a disconnect; jam, slip and film end.

The Robolobster has no sensors (docs/SIMULATOR.md, "Film numbers"): after a jam, a slip or the end of the
film it keeps stepping and still reports `done`. Only the camera can see what happened. These tests
check that the device said `done` and what the app makes of it today: the "image did not move" check
(`advance.motion_check`) pauses the scan on a jam, and on the end of the film one move later, when the
empty gate stays empty. A 2 % slip moves the picture as much as a frame, so the check passes it; it
shows only in the frame spacing the camera recorded. There is no "empty gate" verdict yet
(`strategy.Verdict.NO_FILM` comes with frame detection).

Every scan here is one 6-frame 35 mm strip (`strategy.PRESETS`, the default format), at the standard
distance saved for the camera (`App.use_saved_spacing`): frame 1 is centred and the rest are not taught,
so a fault on frame 2 or 3 meets the scan, not a frame waiting to be centred.
"""

from __future__ import annotations

from e2e_app import CENTRED_MM, App

from lobster_roll.advance.motion_check import JAM_TEXT
from lobster_roll.advance.strategy import PRESETS
from lobster_roll.capture.roll_job import PromptKind, State
from lobster_roll.device import protocol as p

PITCH = PRESETS["35 mm"].pitch_mm          # 38 mm
FRAMES = PRESETS["35 mm"].frames_per_strip  # 6, one strip (228 mm)
SLIP_RATE = 0.02                           # set explicitly: the simulator's default is no slip
JAM_FAULT = f"{JAM_TEXT} Check the film, then click Resume."


def start(app: App):
    app.use_saved_spacing("35 mm", PITCH)
    job = app.start_roll("Roll_E2E", FRAMES, FRAMES)
    states: list[str] = []
    job.state_changed.connect(states.append)
    return job, states


def frame_centre(app: App, k: int) -> float:
    """Where frame `k` is centred, from the film's leading edge (`FilmTruth.frame_centre_mm`)."""
    film = app.rig.film()
    return film["leader_mm"] + (k - 0.5) * film["pitch_mm"]


def test_resume_after_a_disconnect_mid_roll(app: App):
    job, _ = start(app)
    job.frame_saved.connect(lambda k, _path: app.rig.fault("disconnect:at_mm=10") if k == 3 else None)
    app.answer(State.FAULT, handle=app.loading("35 mm"))

    assert job.frames_saved == 3
    lost = "The Robolobster disconnected. Plug it in again, then click Resume."
    assert app.page.roll_fault.isVisibleTo(app.win) and app.page.roll_fault.text() == lost
    app.wait(lambda: app.button("captureReconnect").isEnabled(), "Reconnect to be offered")

    app.click("captureReconnect")                                   # plugged in again
    app.wait(lambda: app.page.connected, "the Robolobster to connect again")
    app.wait(lambda: app.button("pauseRollScan").isEnabled(), "Resume")
    assert app.button("pauseRollScan").text() == "Resume"
    app.click("pauseRollScan")

    centred: list[float] = []

    def centre(prompt):
        assert prompt.kind == PromptKind.POSITION
        assert prompt.text == "Check that frame 4 is centred in the gate, then click Continue."
        app.jog_to(frame_centre(app, 4))                            # with the Manual panel's arrows
        centred.append(app.rig.offset_mm())
    prompts = app.answer(State.DONE, handle=centre)

    assert [pr.kind for pr in prompts] == [PromptKind.POSITION]
    assert job.frames_saved == FRAMES
    names = [f"Roll_E2E_F0{k}.DNG" for k in range(1, FRAMES + 1)]
    assert sorted(f.name for f in app.roll_folder().glob("*.DNG")) == names
    shots = app.frame_shots()
    assert [sh.path.name for sh in shots] == names, "each frame once, none taken twice"
    assert shots[3].film_offset_mm is not None
    assert abs(shots[3].film_offset_mm - frame_centre(app, 4)) <= CENTRED_MM, "frame 4 where it was centred"


def test_a_jam_is_seen_only_by_the_camera(app: App):
    job, _ = start(app)
    job.frame_saved.connect(lambda k, _path: app.rig.fault("jam") if k == 2 else None)
    app.answer(State.FAULT, handle=app.loading("35 mm"))

    assert app.page.roll_fault.text() == JAM_FAULT
    assert job.frames_saved == 2, "frame 3 is not taken"
    film = app.rig.film()
    assert film["jammed"]
    shots = app.frame_shots()
    assert abs(film["offset_mm"] - shots[-1].film_offset_mm) < 0.01, "the film stayed at frame 2"
    assert_done_for_a_full_frame(app)

    app.rig.clear("jam")
    app.click("stopRollScan")
    app.wait(lambda: job.state == State.STOPPED, "the scan to stop")


def test_slip_is_not_seen_by_the_device(app: App):
    job, states = start(app)
    job.frame_saved.connect(lambda k, _path: app.rig.fault(f"slip:rate={SLIP_RATE}") if k == 2 else None)
    app.answer(State.DONE, handle=app.loading("35 mm"))

    assert app.rig.film()["slip_rate"] == SLIP_RATE
    assert State.FAULT not in states, "the picture moved after every move: the motion check passes a 2 % slip"
    assert job.frames_saved == FRAMES
    app.wait(lambda: len(app.done_events()) >= FRAMES + 1, "the device's done for every move", 10)
    assert not [e for e in app.events if isinstance(e, p.StoppedEvent)]
    # Frames 1-3 are held by the first section only (`FilmTruth.holding`), so the move to frame 2 (no
    # slip) and the move to frame 3 (slip) ran on the same rollers: the camera sees the second 2 % short.
    o = [sh.film_offset_mm for sh in app.frame_shots()]
    assert None not in o
    before, after = o[1] - o[0], o[2] - o[1]  # type: ignore[operator]
    assert abs(after / before - (1 - SLIP_RATE)) < 0.004, (before, after)
    app.rig.clear("slip")


def test_the_end_of_the_film_is_seen_only_by_the_camera(app: App):
    job, _ = start(app)
    job.frame_saved.connect(lambda k, _path: app.rig.fault("film_end") if k == 2 else None)
    app.answer(State.FAULT, handle=app.loading("35 mm"))

    # The gate emptied on the move to frame 3: the picture changed (film to empty gate), so frame 3 was
    # taken of the empty gate; on the next move nothing changed, and the scan paused.
    assert app.page.roll_fault.text() == JAM_FAULT
    assert job.frames_saved == 3
    film = app.rig.film()
    assert not film["in_gate"] and film["holders"] == "none", "the film has left the device"
    assert_done_for_a_full_frame(app)

    app.click("stopRollScan")
    app.wait(lambda: job.state == State.STOPPED, "the scan to stop")


def assert_done_for_a_full_frame(app: App) -> None:
    """The move the camera caught ended with `done` for a whole frame, and none was cut short."""
    app.wait(lambda: app.done_events(), "the device's done", 10)
    assert abs(app.done_events()[-1].moved_mm - PITCH) < 0.1, "the device reports the whole frame moved"
    assert not [e for e in app.events if isinstance(e, p.StoppedEvent)]
