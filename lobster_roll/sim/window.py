"""The Simulator window: load film into the simulated Robolobster, inject faults, watch what happens.

    window = show_simulator(sim)                          # the in-process simulator (LOBSTER_ROLL_SIMULATE=1)
    window = show_simulator("socket://localhost:5556")   # a simulator's control port (python -m lobster_roll.sim)

Three panels built like DumbConvert's own: **Film** (the format, an uncut roll or a strip, the leader,
Load Film and Unload), **Faults** (one button per fault the simulator can inject, with its parameters)
and **Readouts** (what the device knows, and under "Simulator truth (not available on the device)" what
only the simulator knows: the Robolobster has no sensors).

The window works on either a local `SimRobolobster` or a `ControlClient` through one small adapter,
`SimulatorLink`: both take the control port's commands (`lobster_roll/sim/control.py`) and report the
same `truth`. While the window is shown it follows the simulator through `subscribe` (at most 20
changes a second, delivered on a background thread and handed to the GUI thread by a queued signal);
each button also shows the truth its command returned at once.

Every film number shown here comes from its constant (`advance/strategy.py`, `advance/strip.py`,
`sim/robolobster.py`); see docs/SIMULATOR.md for each one's status and source.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

import dumbconvert.app as dc
from dumbconvert.exif_panel import ChevronCombo
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from lobster_roll import DEVICE_NAME
from lobster_roll.advance.settings_panel import NumberField
from lobster_roll.advance.strategy import DEFAULT_LEADER_MM, LEADER_MAX_MM, PRESETS
from lobster_roll.advance.strip import SIM_MAX_STRIP_MM, UNCUT_FRAMES, uncut_length_mm
from lobster_roll.device import protocol as p
from lobster_roll.sim.control import ControlClient, ControlError, ControlHandler
from lobster_roll.sim.robolobster import BOOT_REASONS, FAULTS, STEPS_PER_MM, SimRobolobster

__all__ = [
    "CALIBRATION_LABEL",
    "CUT_TONGUE_NOTE",
    "FAULT_PARAMS",
    "NO_SENSORS_NOTE",
    "SLIP_LABEL",
    "STRIP_CAP_NOTE",
    "TRUTH_HEADING",
    "SimulatorLink",
    "SimulatorWindow",
    "show_simulator",
]

log = logging.getLogger("lobster_roll.sim.window")

TITLE = f"{DEVICE_NAME} simulator"
TRUTH_HEADING = "Simulator truth (not available on the device)"
CALIBRATION_LABEL = f"{STEPS_PER_MM:g} half-steps per mm (estimate; no microstepping)"
SLIP_LABEL = "Slip (not measured on the hardware; constant fraction of each move)"
NO_SENSORS_NOTE = "The device has no sensors and still reports done; only the camera can see this."
CUT_TONGUE_NOTE = "The cut tongue at the start of a 35 mm roll is not modelled."
STRIP_CAP_NOTE = f"Up to {SIM_MAX_STRIP_MM:,.0f} mm (placeholder, not a device limit)."
UNCUT, STRIP = 0, 1                       # the Film panel's SlideTabs
OFF, ON = 0, 1
PANEL_W = {"film": 300, "faults": 420, "readouts": 400}

# The faults the window offers, in its order, with what each button is called and the parameters
# `parse_fault` takes for it: (key, label, lo, hi, decimals, default, unit) for a number, (key, label,
# choices) for a choice. An `at_mm` of 0 leaves it out: the fault happens at once.
SECTIONS = {"Both": None, "First": 0, "Second": 1}
FAULT_PARAMS: dict[str, tuple[str, tuple[tuple, ...]]] = {
    "jam": ("Jam", (("at_mm", "at", 0, SIM_MAX_STRIP_MM, 0, 0, "mm"),)),
    "stall": ("Stall", (("steps", "steps", 1, 100_000, 0, 200, ""), ("section", "section", tuple(SECTIONS)))),
    "film_end": ("Film End", (("at_mm", "at", 0, SIM_MAX_STRIP_MM, 0, 0, "mm"),)),
    "slip": ("Slip", (("rate", "rate", 0, 1, 2, 0.02, ""),)),
    "disconnect": ("Disconnect", (("at_mm", "at", 0, SIM_MAX_STRIP_MM, 0, 0, "mm"),)),
    "reset": ("Reset", (("at_mm", "at", 0, SIM_MAX_STRIP_MM, 0, 0, "mm"), ("reason", "reason", BOOT_REASONS))),
    "slow": ("Slow", (("ms", "delay", 0, 10_000, 0, 300, "ms"),)),
    "busy": ("Busy", (("count", "count", 1, 100, 0, 1, ""),)),
    "timeout": ("Timeout", (("cmd", "command", tuple(sorted(p.REQUEST_TYPES))),)),
    "garbage": ("Garbage", ()),
    "long_line": ("Long Line", ()),
}
assert set(FAULT_PARAMS) == set(FAULTS), "every fault the simulator supports has a button"
CAMERA_ONLY = ("jam", "stall", "film_end")   # the film stops or the gate empties; the device reports done
FAULT_TIPS = {
    "jam": "The film stops moving while the rollers keep turning",
    "stall": "The motor loses this many half-steps (a 28BYJ-48 overrun)",
    "film_end": "The film runs out: its tail leaves the second section and the gate is empty",
    "slip": "The film moves this fraction less than the rollers, on every move",
    "disconnect": "The cable is pulled: the link closes and a running move stops",
    "reset": "The device restarts and sends boot; its position is lost, its settings kept",
    "slow": "Every line the device sends waits this long first",
    "busy": "The next motion commands are refused with BUSY",
    "timeout": "Requests of this kind are read but never answered",
    "garbage": "The device sends a line that is not JSON",
    "long_line": "The device sends one line over the 512-byte limit",
}


# --- The adapter ----------------------------------------------------------------------------------


class SimulatorLink:
    """One simulator, local or behind a control port: `request(cmd, **params)`, `truth()`,
    `subscribe(on_truth)` and `close()`, as the control port's commands.

    `SimulatorLink(sim)` drives an in-process `SimRobolobster` through a `ControlHandler`;
    `SimulatorLink("socket://host:port")` or a `ControlClient` drives one through its control port.
    A link closes only what it opened: a `ControlClient` handed in is left open.
    """

    def __init__(self, source: SimRobolobster | ControlHandler | ControlClient | str):
        self._owned = not isinstance(source, ControlHandler | ControlClient)
        if isinstance(source, SimRobolobster):
            source = ControlHandler(source)
        elif isinstance(source, str):
            source = ControlClient(source)
        self.backend: ControlHandler | ControlClient = source
        self._subscription: Any = None

    def __repr__(self) -> str:
        return f"SimulatorLink({self.where})"

    @property
    def local(self) -> bool:
        return isinstance(self.backend, ControlHandler)

    @property
    def where(self) -> str:
        """For the window: "in-process" or the control port's address."""
        return "in-process" if isinstance(self.backend, ControlHandler) else self.backend.url

    @property
    def key(self) -> object:
        """The same simulator gives the same key: its object in-process, its address otherwise."""
        return self.backend.sim if isinstance(self.backend, ControlHandler) else self.backend.url

    def request(self, cmd: str, **params: Any) -> dict[str, Any]:
        """Run one control command; raises ControlError."""
        return self.backend.request(cmd, **params)

    def truth(self) -> dict[str, Any]:
        return self.backend.truth()

    def subscribe(self, on_truth: Callable[[dict[str, Any]], None]) -> None:
        """Follow the simulator (on a background thread) until `unsubscribe()`. Raises ControlError."""
        self.unsubscribe()
        self._subscription = self.backend.subscribe(on_truth)

    def unsubscribe(self) -> None:
        sub, self._subscription = self._subscription, None
        if sub is not None:
            sub.close()

    def close(self) -> None:
        self.unsubscribe()
        if self._owned:
            self.backend.close()


# --- Text -----------------------------------------------------------------------------------------


def _mm(v: float | None) -> str:
    return "–" if v is None else f"{v:,.1f} mm"


def fault_spec(kind: str, values: dict[str, Any]) -> str:
    """The `--fault` text for `kind` with the window's parameter values (`at_mm` 0 and section "Both"
    are left out)."""
    parts = []
    for key, value in values.items():
        if key == "at_mm" and not value:
            continue
        if key == "section":
            value = SECTIONS[value]
            if value is None:
                continue
        if isinstance(value, float) and value.is_integer() and key != "rate":
            value = int(value)
        parts.append(f"{key}={value}")
    return kind + (":" + ",".join(parts) if parts else "")


def faults_text(faults: dict[str, Any]) -> str:
    """The faults in force, for the readout: "jam, slip 0.02, armed: film end at 30 mm"."""
    if not faults:
        return "None"
    out = []
    for kind, value in faults.items():
        if kind == "armed":
            out += [f"{a['kind'].replace('_', ' ')} at {a['at_mm']:g} mm (armed)" for a in value]
        elif kind == "jam":
            out.append("jam")
        elif kind == "slip_rate":
            out.append(f"slip {value:g}")
        elif kind == "stall_steps":
            out.append(f"stall {'/'.join(str(n) for n in value)} half-steps")
        elif kind == "timeout":
            out.append(f"timeout on {', '.join(value)}")
        elif kind == "slow_ms":
            out.append(f"slow {value} ms")
        elif kind == "busy":
            out.append(f"busy ({value})")
    return ", ".join(out)


HOLDERS = {"first": "First section", "second": "Second section", "both": "Both sections", "none": "Neither"}


# --- The window -----------------------------------------------------------------------------------


class SimulatorWindow(QWidget):
    """The Simulator window on one simulator (see the module doc). `link` is a `SimulatorLink`, or
    anything one takes (a `SimRobolobster`, a `ControlClient`, a control port's address)."""

    _truth_arrived = Signal(object)          # from the subscription's thread to the GUI thread

    def __init__(self, link: SimulatorLink | SimRobolobster | ControlClient | str, parent: QWidget | None = None):
        super().__init__(parent, Qt.WindowType.Window)
        self.link = link if isinstance(link, SimulatorLink) else SimulatorLink(link)
        self.setObjectName("simulatorWindow")
        self.setWindowTitle(f"{TITLE} ({self.link.where})")
        self.truth: dict[str, Any] | None = None
        self.fault_buttons: dict[str, QPushButton] = {}
        self.fault_fields: dict[str, dict[str, NumberField | ChevronCombo]] = {}
        self.values: dict[str, QLabel] = {}

        self.status = QLabel("")
        self.status.setObjectName("simStatus")
        self.status.setWordWrap(True)

        cols = QHBoxLayout()
        cols.setSpacing(14)
        for key, build in (("film", self._build_film), ("faults", self._build_faults),
                           ("readouts", self._build_readouts)):
            col = QVBoxLayout()
            col.setSpacing(14)
            panel = build()
            panel.setFixedWidth(PANEL_W[key])
            col.addWidget(panel)
            col.addStretch(1)
            cols.addLayout(col)
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 14)
        root.setSpacing(10)
        root.addLayout(cols)
        root.addWidget(self.status)

        self._truth_arrived.connect(self.show_truth)
        self._film_kind_chosen(UNCUT)
        self.refresh()

    # --- Building ---------------------------------------------------------------------------------

    @staticmethod
    def _section(name: str) -> tuple[QFrame, QVBoxLayout]:
        frame, lay = dc.panel()
        h = QLabel(name.upper())
        h.setObjectName("header")
        lay.addWidget(h)
        return frame, lay

    @staticmethod
    def _note(text: str, name: str = "") -> QLabel:
        label = QLabel(text)
        label.setObjectName("rollSub")
        label.setWordWrap(True)
        if name:
            label.setAccessibleName(name)
        return label

    @staticmethod
    def _row(lay: QVBoxLayout, name: str, control: QWidget, about: QLabel | None = None, tip: str = "") -> None:
        text = QVBoxLayout()
        text.setSpacing(2)
        n = QLabel(name)
        n.setToolTip(tip)
        text.addWidget(n)
        if about is not None:
            text.addWidget(about)
        r = QHBoxLayout()
        r.setSpacing(6)
        r.addLayout(text, 1)
        r.addSpacing(12)
        r.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(r)

    def _build_film(self) -> QFrame:
        frame, lay = self._section("Film")
        self.format_combo = ChevronCombo()
        self.format_combo.setObjectName("simFormat")
        for name, preset in PRESETS.items():
            self.format_combo.addItem(name, name)
            self.format_combo.setItemData(self.format_combo.count() - 1, f"{preset.pitch_mm:g} mm pitch",
                                          Qt.ItemDataRole.ToolTipRole)
        self.format_combo.activated.connect(lambda _i: self._update_film())
        self._row(lay, "Format", self.format_combo, tip="The film and its frame pitch (the reviewed defaults)")

        self.kind_tabs = dc.SlideTabs(["Uncut roll", "Strip"])
        self.kind_tabs.setObjectName("simFilmKind")
        self.kind_tabs.setFixedWidth(170)
        self.kind_tabs.chosen.connect(self._film_kind_chosen)
        lay.addWidget(self.kind_tabs)

        # Uncut roll: a whole roll, frames × pitch long
        self.uncut_box = QWidget()
        ul = QVBoxLayout(self.uncut_box)
        ul.setContentsMargins(0, 0, 0, 0)
        ul.setSpacing(8)
        self.frames_combo = ChevronCombo()
        self.frames_combo.setObjectName("simUncutFrames")
        self.frames_combo.activated.connect(lambda _i: self._update_film())
        self.uncut_about = self._note("")
        self._row(ul, "Frames", self.frames_combo, self.uncut_about, "Frames on the whole roll")
        ul.addWidget(self._note(CUT_TONGUE_NOTE))
        lay.addWidget(self.uncut_box)

        # Strip: a cut strip of a length in mm
        self.strip_box = QWidget()
        sl = QVBoxLayout(self.strip_box)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.setSpacing(8)
        self.strip_length = NumberField(PRESETS[self.format].strip_mm, 1, SIM_MAX_STRIP_MM, 0, "mm",
                                        tip="The strip's length, without the leader")
        self.strip_length.setObjectName("simStripLength")
        self.strip_length.changed.connect(lambda _v: self._update_film())
        self._row(sl, "Length", self.strip_length)
        self.strip_about = self._note(STRIP_CAP_NOTE)
        sl.addWidget(self.strip_about)
        self.per_strip_note = self._note("")
        sl.addWidget(self.per_strip_note)
        lay.addWidget(self.strip_box)

        self.leader_tabs = dc.SlideTabs(["Off", "On"])
        self.leader_tabs.setObjectName("simLeader")
        self.leader_tabs.setFixedWidth(100)
        self.leader_tabs.chosen.connect(lambda _i: self._update_film())
        self._row(lay, "Leader", self.leader_tabs, tip="Clear leader spliced to the front of the film")
        self.leader_length = NumberField(DEFAULT_LEADER_MM, 1, LEADER_MAX_MM, 0, "mm",
                                         tip=f"The kit's leader is {DEFAULT_LEADER_MM:g} mm")
        self.leader_length.setObjectName("simLeaderLength")
        self._row(lay, "Leader length", self.leader_length)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.load_btn = dc.button("Load Film", self.load_film, "simLoad")
        self.load_btn.setToolTip("Take out the film in the device and feed this one in at the loading point")
        self.unload_btn = dc.button("Unload", self.unload, "simUnload")
        self.unload_btn.setToolTip("Take the film out: the device is empty")
        for b in (self.load_btn, self.unload_btn):
            row.addWidget(b, 1)
        lay.addLayout(row)
        return frame

    def _build_faults(self) -> QFrame:
        frame, lay = self._section("Faults")
        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)
        for i, (kind, (label, params)) in enumerate(FAULT_PARAMS.items()):
            b = dc.button(label, lambda k=kind: self.inject(k), f"simFault_{kind}")
            b.setToolTip(FAULT_TIPS[kind] + (f". {NO_SENSORS_NOTE}" if kind in CAMERA_ONLY else ""))
            self.fault_buttons[kind] = b
            grid.addWidget(b, i, 0)
            fields = QHBoxLayout()
            fields.setSpacing(4)
            self.fault_fields[kind] = {}
            for spec in params:
                key, name = spec[0], spec[1]
                if len(spec) == 3:
                    field: NumberField | ChevronCombo = ChevronCombo()
                    for choice in spec[2]:
                        field.addItem(str(choice), choice)
                    if key == "reason":
                        field.setCurrentIndex(field.findData("wdt"))
                    elif key == "cmd":
                        field.setCurrentIndex(field.findData("status"))
                else:
                    lo, hi, decimals, default, unit = spec[2:]
                    field = NumberField(default, lo, hi, decimals, unit,
                                        tip="0: at once; otherwise this far into the move" if key == "at_mm" else name)
                field.setObjectName(f"simFault_{kind}_{key}")
                fields.addWidget(QLabel(name))
                fields.addWidget(field)
                self.fault_fields[kind][key] = field
            fields.addStretch(1)
            grid.addLayout(fields, i, 1)
        lay.addLayout(grid)
        lay.addWidget(self._note(SLIP_LABEL))
        lay.addWidget(self._note(f"Jam, stall and film end: {NO_SENSORS_NOTE[0].lower()}{NO_SENSORS_NOTE[1:]}"))
        self.clear_btn = dc.button("Clear Faults", self.clear_faults, "simClearFaults")
        self.clear_btn.setToolTip("End a jam, a slip, a stall, slow lines, busy and timeouts; drop armed faults")
        lay.addWidget(self.clear_btn)
        return frame

    def _value_row(self, grid: QGridLayout, key: str, name: str, tip: str = "") -> None:
        row = grid.rowCount()
        n = QLabel(name)
        n.setToolTip(tip)
        v = QLabel("–")
        v.setObjectName(f"simValue_{key}")
        v.setWordWrap(True)
        v.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        grid.addWidget(n, row, 0, Qt.AlignmentFlag.AlignTop)
        grid.addWidget(v, row, 1)
        self.values[key] = v

    def _build_readouts(self) -> QFrame:
        frame, lay = self._section("Readouts")
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(4)
        self._value_row(grid, "state", "State")
        self._value_row(grid, "pos", "Position", "The commanded position, as the device reports it")
        self._value_row(grid, "link", "Link")
        self._value_row(grid, "first", "First section", "Half-steps driven, and the coils")
        self._value_row(grid, "second", "Second section", "Half-steps driven, and the coils")
        self._value_row(grid, "faults", "Faults in force")
        self._value_row(grid, "injected", "Faults injected")
        self.calibration_label = self._note(f"Calibration: {CALIBRATION_LABEL}")
        grid.addWidget(self.calibration_label, grid.rowCount(), 0, 1, 2)

        h = QLabel(TRUTH_HEADING)
        h.setObjectName("simTruthHeading")
        f = h.font()
        f.setBold(True)
        h.setFont(f)
        grid.addWidget(h, grid.rowCount(), 0, 1, 2)
        self._value_row(grid, "film", "Film")
        self._value_row(grid, "offset", "True film position", "Where the gate centre is, from the film's leading edge")
        self._value_row(grid, "holders", "Held by")
        self._value_row(grid, "leading", "Leading edge", "From the gate centre; forward is +")
        self._value_row(grid, "trailing", "Trailing edge", "From the gate centre; forward is +")
        self._value_row(grid, "gate", "Frame in gate")
        lay.addLayout(grid)

        self.power_btn = dc.button("Switch Off and On", self.power_cycle, "simPowerCycle")
        self.power_btn.setToolTip("Restart the simulated device fresh, with the same film fed in again")
        lay.addWidget(self.power_btn)
        return frame

    # --- The Film panel ---------------------------------------------------------------------------

    @property
    def format(self) -> str:
        return self.format_combo.currentData() or next(iter(PRESETS))

    @property
    def uncut(self) -> bool:
        return self.kind_tabs.current == UNCUT

    def _film_kind_chosen(self, i: int) -> None:
        # An uncut roll crosses on its own, so its leader is off by default (UNCUT_LEADER_MM).
        self.leader_tabs.select(OFF, animate=False)
        self.uncut_box.setVisible(i == UNCUT)
        self.strip_box.setVisible(i == STRIP)
        self._update_film()

    def _update_film(self) -> None:
        preset = PRESETS[self.format]
        frames = UNCUT_FRAMES[self.format]
        chosen = self.frames_combo.currentData()
        self.frames_combo.clear()
        for n in frames:
            self.frames_combo.addItem(f"{n} frames", n)
        self.frames_combo.setCurrentIndex(max(0, self.frames_combo.findData(chosen)))
        n = self.frames_combo.currentData() or frames[0]
        self.uncut_about.setText(f"{n} × {preset.pitch_mm:g} mm = {uncut_length_mm(n, preset.pitch_mm):,.0f} mm")
        self.per_strip_note.setText(f"{preset.frames_per_strip} frames per strip by default "
                                    f"({preset.strip_mm:,.0f} mm at {preset.pitch_mm:g} mm).")
        self.leader_length.setEnabled(self.leader_tabs.current == ON)

    def film_params(self) -> dict[str, Any]:
        """What Load Film sends: the control port's `load` parameters."""
        params: dict[str, Any] = {"format": self.format}
        if self.uncut:
            params["uncut"] = True
            params["frames"] = int(self.frames_combo.currentData() or UNCUT_FRAMES[self.format][0])
        else:
            params["length_mm"] = self.strip_length.value()
        params["leader_mm"] = self.leader_length.value() if self.leader_tabs.current == ON else 0.0
        return params

    # --- Actions ----------------------------------------------------------------------------------

    def _run(self, done: str, cmd: str, **params: Any) -> bool:
        """Run a control command; say what happened in the status line and show the new truth."""
        try:
            reply = self.link.request(cmd, **params)
        except ControlError as e:
            self.say(f"{str(e)[:1].upper()}{str(e)[1:]}", error=True)
            return False
        self.say(done)
        if "truth" in reply:
            self.show_truth(reply["truth"])
        else:
            self.refresh()
        return True

    def load_film(self) -> None:
        params = self.film_params()
        what = "uncut roll" if self.uncut else "strip"
        self._run(f"Loaded a {params['format']} {what}.", "load", **params)

    def unload(self) -> None:
        self._run("Film taken out.", "unload")

    def fault_values(self, kind: str) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for key, field in self.fault_fields[kind].items():
            values[key] = field.value() if isinstance(field, NumberField) else field.currentData()
        return values

    def inject(self, kind: str) -> None:
        """The fault button `kind`: inject it with the parameters shown."""
        spec = fault_spec(kind, self.fault_values(kind))
        self._run(f"Injected {FAULT_PARAMS[kind][0]} ({spec}).", "fault", spec=spec)

    def clear_faults(self) -> None:
        self._run("Faults cleared.", "clear")

    def power_cycle(self) -> None:
        self._run(f"The simulated {DEVICE_NAME} was switched off and on.", "reset")

    def say(self, text: str, error: bool = False) -> None:
        self.status.setText(text)
        self.status.setStyleSheet(f"color: {dc.COLORS['warn']};" if error else "")

    # --- Readouts ---------------------------------------------------------------------------------

    def refresh(self) -> None:
        """Ask the simulator for its truth now and show it."""
        try:
            self.show_truth(self.link.truth())
        except ControlError as e:
            self.say(f"Cannot reach the simulator: {e}", error=True)

    def show_truth(self, truth: dict[str, Any]) -> None:
        self.truth = truth
        d = truth["device"]
        v = self.values
        v["state"].setText(d["state"] + (f" ({d['fault']})" if d.get("fault") else ""))
        v["pos"].setText(_mm(d["pos_mm"]) + ("" if d.get("zeroed") else ", not zeroed"))
        v["link"].setText("Connected" if d.get("linked") else "No host connected")
        for key, s in zip(("first", "second"), truth["sections"], strict=True):
            v[key].setText(f"{s['steps']:,} half-steps, coils {s['coil']}")
        v["faults"].setText(faults_text(d.get("faults") or {}))
        v["injected"].setText(str(d.get("faults_injected", 0)))
        f = truth["film"]
        if f is None:
            for key in ("offset", "holders", "leading", "trailing", "gate"):
                v[key].setText("–")
            v["film"].setText("No film")
            return
        kind = "uncut roll" if f["uncut"] else "strip"
        leader = f", {f['leader_mm']:g} mm leader" if f["leader_mm"] else ""
        v["film"].setText(f"{f['format'] or ''} {kind}, {f['strip_mm']:,.0f} mm{leader}".strip())
        v["offset"].setText(_mm(f["offset_mm"]) + (", jammed" if f.get("jammed") else ""))
        v["holders"].setText(HOLDERS.get(f["holders"], str(f["holders"])))
        v["leading"].setText(_mm(f["leading_edge_mm"]))
        v["trailing"].setText(_mm(f["trailing_edge_mm"]))
        v["gate"].setText("Empty" if f["frame_in_gate"] is None else f"{f['frame_in_gate']:g}")

    def _on_truth(self, truth: dict[str, Any]) -> None:   # on the subscription's thread
        try:
            self._truth_arrived.emit(truth)
        except RuntimeError:
            pass                                          # the window is gone

    # --- Showing and closing ----------------------------------------------------------------------

    def showEvent(self, e):
        super().showEvent(e)
        try:
            self.link.subscribe(self._on_truth)
        except ControlError as err:
            self.say(f"Cannot follow the simulator: {err}", error=True)

    def hideEvent(self, e):
        self.link.unsubscribe()
        super().hideEvent(e)

    def shutdown(self) -> None:
        """Stop following the simulator and close what the window opened."""
        self.link.close()


_windows: dict[object, SimulatorWindow] = {}


def show_simulator(source: SimRobolobster | ControlClient | str, parent: QWidget | None = None) -> SimulatorWindow:
    """Show the Simulator window on `source`, raising the one already open on the same simulator."""
    link = SimulatorLink(source)
    window = _windows.get(link.key)
    if window is None:
        window = SimulatorWindow(link, parent)
        _windows[link.key] = window
        window.destroyed.connect(lambda *_: _windows.pop(link.key, None))
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(window.shutdown)
    else:
        link.close()
    window.show()
    window.raise_()
    window.activateWindow()
    return window
