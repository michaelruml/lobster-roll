"""End-to-end tests: the real Lobster Roll window on a simulated Robolobster and the simulated camera.

Run them with `tools/run_e2e.sh` (pytest and pytest-qt, offscreen). This folder has no `__init__.py`,
so `python -m unittest discover -s tests` never collects it (docs/SIMULATOR.md, "Writing an E2E test").

Every test that takes the `app` fixture runs twice, once in each mode:

- `inprocess`: `LOBSTER_ROLL_SIMULATE=1`, the simulator inside the app (`SimTransport`), as
  `run-lobster-roll-sim.command` starts it;
- `simserver`: a `SimServer(port=0)` with its control port, and the app started with
  `--device socket://127.0.0.1:<port>`, as `python -m lobster_roll.sim --tcp PORT` and
  `run-robolobster-sim.command` serve it.

The window is DumbConvert's main window built through the launcher's own code path
(`lobster_roll.__main__.prepare()` and `install()`), with `tests/support.py`'s isolated settings and
Lobster Roll's `prefs` pointed at the same store (`lr_tests/__init__.py`). The test clicks the
Capture page's buttons and types into its fields with pytest-qt's `qtbot`, as a person would, and
handles the simulator the way a person at the bench does (loads film, pulls the cable, jams the
film) through `Rig`: the in-process simulator's `ControlHandler`, or a `ControlClient` on the
SimServer's control port. Where the film really is comes only from the rig's `truth` and the camera's
shots, never from the app.

Disk hygiene: every file a test writes is inside its `tmp_path` (the Output and Manual folders), which
is emptied when the test ends; `support`'s scratch folder is removed when the process exits.
"""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from typing import Any

import pytest
from e2e_app import App, Rig  # first: it puts tests/ on the path, for `support`

import support
from lobster_roll import DEVICE_ENV, SIMULATE_ENV
from lobster_roll import __main__ as launcher
from lobster_roll.camera import simulated
from lobster_roll.capture import manual as manual_mode
from lobster_roll.capture import roll_job as rj
from lobster_roll.sim import control
from lobster_roll.sim.robolobster import SimRobolobster
from lobster_roll.sim.server import SimServer

MODES = ("inprocess", "simserver")


@pytest.fixture(params=MODES)
def app(request, qtbot, tmp_path, monkeypatch) -> Iterator[App]:
    """The Lobster Roll window on a simulator in `mode`, connected, with live view running, film loaded
    by the test through `app.rig`. Torn down completely: threads, simulator, window, files."""
    mode = request.param
    store = support._isolated_settings()
    store.clear()                                     # every test starts from a fresh install
    store.sync()
    output, manual_folder = tmp_path / "Rolls", tmp_path / "Manual"
    rj.set_roll_dir(output)
    manual_mode.set_manual_dir(manual_folder)
    monkeypatch.delenv(DEVICE_ENV, raising=False)
    monkeypatch.delenv(SIMULATE_ENV, raising=False)

    server = None
    if mode == "inprocess":
        monkeypatch.setenv(SIMULATE_ENV, "1")
        args = []
    else:
        server = SimServer(SimRobolobster(), port=0, control=True).start()
        args = ["--device", server.url]
    _, rest = launcher.prepare(args)
    assert rest == []
    launcher.install()
    win = support.window()

    rig = None
    try:
        win.set_tab(4)
        if mode == "inprocess":
            sim = win.capture_manual.in_process_simulator()   # what the Simulator menu opens on
            assert isinstance(sim, SimRobolobster)
            rig = Rig(control.ControlHandler(sim))
        else:
            assert server is not None and server.control_url is not None
            rig = Rig(control.ControlClient(server.control_url).connect())
        e2e = App(mode, win, rig, qtbot, output, manual_folder)
        win.capture_manual._event.connect(e2e.events.append)
        e2e.connect()
        yield e2e
    finally:
        _teardown(win, rig, server)
        shutil.rmtree(tmp_path, ignore_errors=True)   # the DNGs: a roll is hundreds of MB


def _teardown(win: Any, rig: Rig | None, server: SimServer | None) -> None:
    manual = getattr(win, "capture_manual", None)
    sim = None
    if manual is not None:
        client = manual.client
        sim = getattr(getattr(client, "transport", None), "sim", None)
        win.capture_roll.shutdown()
        manual.shutdown()
    support.idle(win, 600)                            # Convert analyses a handed-over roll in the background
    support.close(win)
    simulated.BACKEND.attach(None)
    if control._attached is not None:
        control._attached.close()
        control._attached = None
    if rig is not None:
        rig.close()
    if sim is not None:
        sim.close()
    if server is not None:
        server.close()
        server.sim.close()
