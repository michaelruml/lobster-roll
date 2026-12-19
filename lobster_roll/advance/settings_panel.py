"""Settings › Frame advance (hook `frame-advance` in DumbConvert's `_build_settings`).

    lay = section("Frame advance")
    self.frame_advance = settings_panel.build(lay, row, self)

How far the film moves between frames, for which film format, how long a strip is, the leader
spliced to the front of a short one, and how many frames a Roll scan has the user centre to learn
the frame spacing ("Frames to teach", 2-5). Every change is saved at once through `lobster_roll.prefs.settings()`
(see `strategy.py`): the distance and the frames per strip belong to the format shown, so choosing
another format shows its own values. A change between 35 mm and 120 film asks the user to check the
O-rings, the Insert and the adapters (`FILM_PARTS_CHECK`).
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QObject, QRect, Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMessageBox, QWidget

from lobster_roll.advance import strategy as s
from lobster_roll.advance.strip import leader_needed_mm, strip_length_mm

__all__ = ["DETECT_NOTE", "LEADER_ABOUT", "TEACH_ABOUT", "FrameAdvancePanel", "NumberField", "build",
           "show_film_parts_check"]

DETECT_NOTE = f"{s.DETECTION_PENDING} Until then the film moves by the fixed increment."
LEADER_ABOUT = "Clear leader for the front of short strips."
TEACH_ABOUT = "Centred at the start to learn the spacing."
TABS = (s.FIXED, s.DETECT)          # SlideTabs index -> the saved strategy


def show_film_parts_check(parent: QWidget | None) -> None:
    """The O-ring, Insert and adapter reminder, with one Continue button."""
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Information)
    box.setText(s.FILM_PARTS_CHECK)
    go = box.addButton("Continue", QMessageBox.ButtonRole.AcceptRole)
    box.setDefaultButton(go)
    box.exec()


class NumberField(QWidget):
    """A number with its unit on a button; a click opens DumbConvert's `NumberEdit` over it to type a
    new one (Return or clicking away applies, Esc cancels). The value is kept within `lo`–`hi` and
    rounded to `decimals`."""

    changed = Signal(float)
    WIDTH = 84

    def __init__(self, value: float, lo: float, hi: float, decimals: int = 0, unit: str = "", tip: str = ""):
        super().__init__()
        from dumbconvert.app import button  # the app module imports this one only once it is loaded

        self.lo, self.hi, self.decimals, self.unit = lo, hi, decimals, unit
        self._value = self._fit(value)
        self.button = button("", self.edit)
        self.button.setToolTip(tip)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.button)
        self.setFixedWidth(self.WIDTH)
        self._show()

    def _fit(self, v: float) -> float:
        return round(min(max(float(v), self.lo), self.hi), self.decimals)

    def text(self) -> str:
        n = f"{self._value:.{self.decimals}f}"
        return f"{n} {self.unit}" if self.unit else n

    def _show(self):
        self.button.setText(self.text())

    def value(self) -> float:
        return self._value

    def set_value(self, v: float, emit: bool = False):
        v = self._fit(v)
        changed = v != self._value
        self._value = v
        self._show()
        if emit and changed:
            self.changed.emit(v)

    def edit(self):
        """Open the number for typing."""
        from dumbconvert.app import NumberEdit

        NumberEdit(self, QRect(0, 0, self.width(), self.height()), f"{self._value:.{self.decimals}f}",
                   lambda v: self.set_value(v, emit=True), px=12)


class FrameAdvancePanel(QObject):
    """The section's controls, kept in step with the saved settings."""

    def __init__(self, lay, row: Callable[..., QLabel], parent: QWidget | None):
        super().__init__(parent)
        from dumbconvert.app import SlideTabs
        from dumbconvert.exif_panel import ChevronCombo

        self.parent_widget = parent
        self.format = s.selected_preset()

        self.tabs = SlideTabs(["Fixed", "Detect"])
        self.tabs.setObjectName("advanceBy")
        self.tabs.setFixedWidth(150)
        self.tabs.select(TABS.index(s.selected_strategy()), animate=False)
        self.tabs.chosen.connect(self._strategy_chosen)
        row(lay, "Advance by", "How far the film moves between frames.", self.tabs,
            tip="Fixed: the same distance every frame. Detect: find the gap between frames in the live view")
        self.detect_note = QLabel(DETECT_NOTE)
        self.detect_note.setObjectName("rollSub")
        self.detect_note.setWordWrap(True)
        lay.addWidget(self.detect_note)

        self.combo = ChevronCombo()
        self.combo.setObjectName("filmFormat")
        for name, preset in s.PRESETS.items():
            self.combo.addItem(name, name)
            self.combo.setItemData(self.combo.count() - 1, f"{preset.pitch_mm:g} mm, {preset.label}",
                                   Qt.ItemDataRole.ToolTipRole)
        self.combo.setCurrentIndex(self.combo.findData(self.format))
        self.combo.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.combo.activated.connect(lambda i: self.choose_format(self.combo.itemData(i)))
        row(lay, "Film format", "Typical for each format; check your camera.", self.combo,
            tip="Sets the distance and the frames per strip. 35 mm is standard; each 120 pitch depends on the camera")

        self.distance = NumberField(s.preset_pitch_mm(self.format), s.PITCH_MIN_MM, s.PITCH_MAX_MM, 1, "mm",
                                    tip="One frame along the film, in 0.1 mm")
        self.distance.setObjectName("advanceDistance")
        self.distance.changed.connect(self._distance_set)
        self.distance_about = row(lay, "Distance", "", self.distance,
                                  tip="How far the film moves from one frame to the next, for this film format")

        self.frames = NumberField(s.preset_frames_per_strip(self.format), s.FRAMES_PER_STRIP_MIN,
                                  s.FRAMES_PER_STRIP_MAX, tip="Frames on one cut strip of this format")
        self.frames.setObjectName("framesPerStrip")
        self.frames.changed.connect(self._frames_set)
        self.frames_about = row(lay, "Frames per strip", "", self.frames,
                                tip="A Roll scan asks for the next strip after this many frames")

        self.leader = NumberField(s.leader_mm(), s.LEADER_MIN_MM, s.LEADER_MAX_MM, 0, "mm",
                                  tip="Length of the clear leader, in mm")
        self.leader.setObjectName("leaderLength")
        self.leader.changed.connect(self._leader_set)
        # DumbConvert keeps a setting's line under 45 characters; the whole sentence is the tooltip's
        row(lay, "Leader", LEADER_ABOUT, self.leader,
            tip=f"Clear leader spliced to the front of short strips. The kit comes with a "
                f"{s.DEFAULT_LEADER_MM:g} mm one. A strip needs it when it is too short to cross between the rollers")

        self.teach = NumberField(s.teach_frames(), s.TEACH_FRAMES_MIN, s.TEACH_FRAMES_MAX,
                                 tip=f"Frames to centre at the start of a roll, {s.TEACH_FRAMES_MIN}–{s.TEACH_FRAMES_MAX}")
        self.teach.setObjectName("teachFrames")
        self.teach.changed.connect(lambda n: s.set_teach_frames(int(n)))
        row(lay, "Frames to teach", TEACH_ABOUT, self.teach,
            tip="A Roll scan asks you to centre this many frames first, and learns the distance between "
                "frames from them. Each is scanned as usual. More frames, a more exact distance")
        self._refresh()

    # --- Changes --------------------------------------------------------------------------------

    def _strategy_chosen(self, i: int):
        s.set_selected_strategy(TABS[i])
        self._refresh()

    def choose_format(self, name: str):
        """Show and save format `name`; ask for the film parts when it swaps 35 mm for 120 or back."""
        old, self.format = self.format, name
        s.set_selected_preset(name)
        self.combo.setCurrentIndex(self.combo.findData(name))
        self.distance.set_value(s.preset_pitch_mm(name))
        self.frames.set_value(s.preset_frames_per_strip(name))
        self._refresh()
        if s.film_changes(old, name):
            show_film_parts_check(self.parent_widget)

    def reload(self):
        """Show the saved values again (the Capture page's Roll scan panel changes frames per strip)."""
        self.distance.set_value(s.preset_pitch_mm(self.format))
        self.frames.set_value(s.preset_frames_per_strip(self.format))
        self.leader.set_value(s.leader_mm())
        self.teach.set_value(s.teach_frames())
        self._refresh()

    def _distance_set(self, mm: float):
        s.set_preset_pitch_mm(self.format, mm)
        self._refresh()

    def _frames_set(self, n: float):
        s.set_preset_frames_per_strip(self.format, int(n))
        self._refresh()

    def _leader_set(self, mm: float):
        s.set_leader_mm(mm)

    def _refresh(self):
        self.detect_note.setVisible(s.selected_strategy() == s.DETECT)
        preset = s.PRESETS[self.format]
        self.distance_about.setText(f"One frame ({preset.label}).")
        strip = strip_length_mm(int(self.frames.value()), self.distance.value())
        need = leader_needed_mm(strip)
        about = "est." if s.is_120(self.format) else ""
        length = f"{strip:.0f} mm strip{f' ({about})' if about else ''}"
        self.frames_about.setText(f"{length}: needs a {need:.0f} mm leader." if need
                                  else f"{length}, no leader needed.")


def build(lay, row: Callable[..., QLabel], parent: QWidget | None) -> FrameAdvancePanel:
    """Fill Settings' "Frame advance" section `lay`; `row` is the Settings page's own row builder."""
    return FrameAdvancePanel(lay, row, parent)
