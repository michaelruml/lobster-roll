"""The Capture tab: the page DumbConvert's window shows as tab 4 (hook `capture-tab` in dumbconvert/app.py).

    page = CapturePage(main_window)     # built once with the window, page 3 of its main_stack
    page.set_active(True)               # set_tab(4): the page's own keys on, the keyboard to the page
    page.set_active(False)              # any other tab: its keys off again

Left, the live view; right, four panels built like DumbConvert's own: Robolobster (the link and its
state, the Simulated Robolobster badge with a simulator, Set Up Robolobster…, Check Calibration…, Copy Diagnostics… and, with a simulator only, Simulator…), Camera (the body and its exposure), Roll scan (name, frames, strips; Start, Pause, Stop, Retake;
the job's questions with a Continue button, and while teaching the frame spacing Teach Again and
"Remember for this camera and format"; its own `RollProgress` under the panel) and Manual (move the
film, advance one frame, capture one, then open it in Convert).

The page only shows state and asks for things: every button emits a film-level signal (`jog(mm)`,
`advance()`, `capture()`, `stop()`, `estop()`, ...), and Manual mode (`lobster_roll.capture.manual`) runs
them on the devices and reports back through `show_connected`, `set_moving`, `show_estop`, `say`, ...
Roll scan (`lobster_roll.capture.roll_scan`) does the same for the `roll_*` signals and `show_roll*`.
While a roll scan is under way and not waiting for the user, the Manual panel's moves and Capture Frame
are off, so nothing moves the film or takes a picture behind the job's back.
Nothing here names a motor or a nip, and tension is not a control: the UI speaks of the film only.

The page's keys are page-local `QShortcut`s in `shortcuts`, on only while the Capture tab shows.
DumbConvert's own keys (← → Space Return…) are off there: set_tab enables them on Convert and Exif only.
← → move the film 1 mm, Shift 10 mm, Alt about 0.02 mm (`FINE_JOG_MM`), Space advances one frame, Esc
stops. Return captures a frame, except while the job asks for a frame to be centred (`CENTRING_PROMPTS`):
then it confirms, as Continue does. C asks to re-centre (`roll_recentre`), only while a scan runs, as the
Roll scan panel's Re-centre button does.

**The overlay.** Over the live view, a centre line across the film and the outline of one frame of the
chosen format (`show_overlay`), drawn to the film the view shows across its width: measured by Set Up
Robolobster… when it has run (`view_mm`), else read off the picture by the frame finder
(`check.frame_px_per_mm`), else only the line. While a frame is being centred, both are drawn in the accent.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, QLineF, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QImage, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStyle,
    QStyleOptionButton,
    QStylePainter,
    QVBoxLayout,
    QWidget,
)

from dumbconvert import app as dc
from dumbconvert.exif_panel import ChevronCombo
from lobster_roll import APP_NAME, DEVICE_NAME
from lobster_roll.advance import strategy as s
from lobster_roll.advance.settings_panel import NumberField
from lobster_roll.calibration.calib_block import ESTIMATE_STEPS_PER_MM
from lobster_roll.calibration.check import frame_px_per_mm
from lobster_roll.camera.base import APERTURE, ISO, SHUTTER, WHITE_BALANCE, Control
from lobster_roll.capture.roll_job import PromptKind, State

__all__ = ["CENTRING_PROMPTS", "CONTROL_ROWS", "FINE_JOGS", "FINE_JOG_MM", "JOGS", "LINK_BADGES", "RECENTRE_KEY",
           "CapturePage", "EstopButton", "JogButton", "LiveView", "connected_text", "convert_text", "moved_text"]

#: The jog buttons, left to right: (object name, film travel in mm, key). Negative is back.
JOGS = (
    ("jogBack10", -10.0, "Shift+Left"),
    ("jogBack1", -1.0, "Left"),
    ("jogForward1", 1.0, "Right"),
    ("jogForward10", 10.0, "Shift+Right"),
)
#: Alt+← →: a nudge of 2 half-steps at the built-in estimate, about 0.02 mm (est.), for centring a frame.
FINE_JOG_MM = 2 / ESTIMATE_STEPS_PER_MM
#: The nudges, keys only (the 1 mm tiles' tooltips name them): (key, film travel in mm, the tile it goes with).
FINE_JOGS = (
    ("Alt+Left", -FINE_JOG_MM, "jogBack1"),
    ("Alt+Right", FINE_JOG_MM, "jogForward1"),
)
RECENTRE_KEY = "C"                       # during a scan: the next frame waits to be centred again
#: The job's questions answered by centring the frame on the lines: Return confirms them, as Continue does.
CENTRING_PROMPTS = (PromptKind.POSITION, PromptKind.TEACH, PromptKind.RECENTRE)
#: The scan's states in which C asks to re-centre: running, past the questions asked before the film moves.
RECENTRE_STATES = (State.LOAD, State.SETTLE, State.CAPTURE, State.SAVED, State.ADVANCE)

#: The camera's rows: (control, name shown, the short line under it, tooltip).
CONTROL_ROWS = (
    (SHUTTER, "Shutter", "", "The camera's shutter speed for each frame"),
    (APERTURE, "Aperture", "", "The lens's aperture for each frame"),
    (ISO, "ISO", "", "The camera's ISO for each frame"),
    (WHITE_BALANCE, "White balance", "Live view only",
     "Changes only how live view looks. The scan is balanced on the film base when it converts"),
)

ESTOP_TIP = "Stops the film at once. Reset to carry on."
ESTOP_NOTE = "Emergency stop is on. Reset to carry on."
UNVERIFIED_NOTE = f"This {DEVICE_NAME} has not been set up yet. Moves are disabled."
UNCALIBRATED_NOTE = f"Not calibrated yet. Use Set Up {DEVICE_NAME}… for accurate frame spacing."
STATUS_MS = 5000                         # how long a status message stays

#: What answered hello when it is not a real Robolobster, for `CapturePage.show_link_kind()`:
#: kind -> (badge on the page, its tooltip, what the window title adds in brackets).
LINK_BADGES = {
    "simulator": (f"Simulated {DEVICE_NAME}",
                  f"{APP_NAME} is connected to a simulator, not to a real {DEVICE_NAME}.",
                  f"simulated {DEVICE_NAME}"),
    "qemu": (f"{DEVICE_NAME} firmware in QEMU",
             f"{APP_NAME} is connected to the {DEVICE_NAME} firmware running in QEMU, an emulator: "
             "nothing moves and there is no film.",
             f"{DEVICE_NAME} firmware in QEMU"),
}
ROLL_FRAMES_MAX = 999
CONTINUE_TIP = "Carry on with the scan"

# Roll scan states, as the page groups them
ROLL_IDLE = (State.IDLE, State.DONE, State.STOPPED)        # no job, or it ended: Start is offered
ROLL_HELD = (State.PAUSE, State.FAULT)                     # Resume is offered; the Manual panel works
ARM_PROMPTS = (PromptKind.FILM_PARTS, PromptKind.LEADER)   # asked before the film moves: Cancel ends the job


def _mm(mm: float) -> str:
    """10.0 -> "10", 0.5 -> "0.5", 0.0196 -> "0.02": film travel as people write it."""
    return f"{round(abs(mm), 2):g}"


def moved_text(mm: float) -> str:
    """The status message after a jog: "Moved the film 10 mm forward." / "Moved the film 1 mm back." """
    return f"Moved the film {_mm(mm)} mm {'forward' if mm >= 0 else 'back'}."


def convert_text(n: int) -> str:
    """The button offered after Stop: "Convert the 14 frames scanned" (one frame: "the 1 frame")."""
    return f"Convert the {n} frame{'s' if n != 1 else ''} scanned"


def connected_text(fw: str) -> str:
    """The status message once the Robolobster answers: "Robolobster connected: firmware 0.1.0." """
    return f"{DEVICE_NAME} connected: firmware {fw}."


def _key_text(key: str) -> str:
    """A key as the tooltips name it: "Shift+←", "Space", "Return", "Esc"."""
    return key.replace("Left", "←").replace("Right", "→")


# --- Pieces --------------------------------------------------------------------------------------


def _icon_chevrons(p: QPainter, arg):
    """One or two thin chevrons pointing back (left) or forward (right), drawn in a 20 x 20 box like
    the other `_icon_*` painters. `arg` = (forward, count)."""
    forward, count = arg
    if not forward:                               # the same drawing, mirrored
        p.translate(20, 0)
        p.scale(-1, 1)
    x0 = 10.0 - 1.8 - (2.2 if count > 1 else 0.0)
    for i in range(count):
        x = x0 + i * 4.4
        p.drawPolyline([QPointF(x, 6.5), QPointF(x + 3.6, 10.0), QPointF(x, 13.5)])


class JogButton(dc.IconButton):
    """A move tile: a painted chevron (two for the long move) beside its distance, "10 mm".
    The chevron sits on the side the film goes; the text is the button's own, so it is read out."""

    ICON = 14                                     # the chevron's box on the button, in px

    def __init__(self, mm: float, slot=None, tip: str = ""):
        super().__init__(_icon_chevrons, (mm > 0, 2 if abs(mm) >= 10 else 1), slot, tip)
        self.mm = mm
        self.setText(f"{_mm(mm)} mm")
        self.setMinimumHeight(30)

    def paintEvent(self, e):
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        opt.text = ""                             # the tile from the stylesheet, without its centred text
        sp = QStylePainter(self)
        sp.drawControl(QStyle.ControlElement.CE_PushButton, opt)
        sp.end()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rest = self.rest_color or dc.COLORS["soft_solid"]
        color = QColor(dc.COLORS["faint"] if not self.isEnabled() else dc.COLORS["text"] if self.isDown() else
                       dc.mix(rest, dc.ACCENT, self._t))
        fm = self.fontMetrics()
        text_w = fm.horizontalAdvance(self.text())
        gap = 3
        left = (self.width() - (self.ICON + gap + text_w)) / 2
        forward = self.mm > 0
        icon_x = left + text_w + gap if forward else left
        text_x = left if forward else left + self.ICON + gap
        p.setPen(color)
        p.setFont(self.font())
        p.drawText(QRectF(text_x, 0, text_w + 1, self.height()), Qt.AlignmentFlag.AlignVCenter, self.text())
        p.setPen(QPen(color, 1.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.translate(icon_x, (self.height() - self.ICON) / 2)
        p.scale(self.ICON / 20, self.ICON / 20)
        self._draw(p, self._arg)
        p.end()


class EstopButton(dc.FadeButton):
    """The red Emergency Stop. Painted from `COLORS["danger"]` at paint time, so it follows the theme;
    it lightens on hover and darkens while pressed, like the app's other buttons."""

    def __init__(self, text: str, slot=None):
        super().__init__(text)
        self._t = 0.0
        if slot:
            self.clicked.connect(lambda _checked=False: slot())

    def _tint(self, t: float):                    # glide the red, never the accent
        self._t = t
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        red = dc.COLORS["danger"]
        if not self.isEnabled():
            fill, text = dc.COLORS["button"], dc.COLORS["faint"]
        elif self.isDown():
            fill, text = dc.mix(red, "#000000", 0.25), dc.COLORS["on_accent"]
        else:
            fill, text = dc.mix(red, "#ffffff", 0.14 * self._t), dc.COLORS["on_accent"]
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(QPen(QColor(dc.COLORS["edge_lo"]), 1))
        p.setBrush(QColor(fill))
        p.drawRoundedRect(r, 4, 4)
        f = QFont(self.font())
        f.setWeight(QFont.Weight.DemiBold)
        p.setFont(f)
        p.setPen(QColor(text))
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, self.text())
        p.end()


class _Tinted(QLabel):
    """A label in one of the theme's colours (`"warn"`, `"danger"`), kept when the theme changes.
    `badge`: drawn as a small outlined tag in that colour (the Simulated Robolobster badge)."""

    def __init__(self, token: str, wrap: bool = True, badge: bool = False):
        super().__init__()
        self.token = token
        self.badge = badge
        self.setWordWrap(wrap)
        self._recolour()

    def _recolour(self):
        colour = dc.COLORS[self.token]
        css = f"color: {colour}; font-size: 12px;"
        if self.badge:
            css += f" font-weight: 600; border: 1px solid {colour}; border-radius: 4px; padding: 1px 6px;"
        if self.styleSheet() != css:
            self.setStyleSheet(css)

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == QEvent.Type.StyleChange:
            self._recolour()


class _NameEdit(QLineEdit):
    """A text field on the page: Return ends the typing there, rather than taking the page's Capture Frame."""

    def event(self, e):
        if e.type() == QEvent.Type.ShortcutOverride and e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            e.accept()
            return True
        return super().event(e)


class LiveView(QWidget):
    """The live view: the newest frame scaled to fit, on the window's own backdrop (nothing painted
    behind it, as behind the photo on Convert). With no frame, one quiet line says why.

    Over the frame, the overlay (see the module doc): a centre line across the film and one frame's
    outline, `frame_mm` (along, across) drawn at `film_mm()` across the picture's width."""

    HINT = "No live view. Connect a camera to see the film."
    FINDER_EVERY = 5                  # without a measured scale, the frame finder reads every 5th frame

    def __init__(self):
        super().__init__()
        self.setObjectName("liveView")
        self.setMinimumSize(200, 150)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.image: QImage | None = None
        self.hint = self.HINT
        self.frame_mm: tuple[float, float] | None = None   # the chosen format's frame: (along, across)
        self.view_mm: float | None = None       # film across the picture's width, measured by the set-up
        self.found_mm: float | None = None      # the same, as the frame finder last read it
        self.centring = False                   # a frame is being centred: the overlay in the accent
        self._frames = 0

    def show_frame(self, image: QImage):
        self.image = image
        if self.view_mm is None and self.frame_mm is not None and self._frames % self.FINDER_EVERY == 0:
            px_per_mm = frame_px_per_mm(image, self.frame_mm[0])
            if px_per_mm:                       # none found (a gap, the leader, a moving frame): keep the last
                self.found_mm = image.width() / px_per_mm
        self._frames += 1
        self.update()

    def set_overlay(self, frame_mm: tuple[float, float] | None, view_mm: float | None = None):
        """The frame to outline (None: only the centre line) and the measured film across the view."""
        if frame_mm != self.frame_mm:
            self.found_mm = None                # the finder's scale was read on the other format's frames
            self._frames = 0
        self.frame_mm = frame_mm
        self.view_mm = view_mm if view_mm and view_mm > 0 else None
        self.update()

    def set_centring(self, on: bool):
        if on != self.centring:
            self.centring = on
            self.update()

    def film_mm(self) -> float | None:
        """Film across the picture's width, in mm: measured, else found, else None (not known yet)."""
        return self.view_mm or self.found_mm

    def overlay(self) -> tuple[QLineF, QRectF | None] | None:
        """Where the overlay is drawn, in the widget's pixels: the centre line and the frame's outline
        (None while the scale is not known). None with no frame to draw it over."""
        r = self.view_rect()
        if r.isEmpty():
            return None
        x = r.center().x()
        line = QLineF(x, r.top(), x, r.bottom())
        mm = self.film_mm()
        if self.frame_mm is None or mm is None:
            return line, None
        along, across = (v * r.width() / mm for v in self.frame_mm)
        return line, QRectF(x - along / 2, r.center().y() - across / 2, along, across)

    def clear(self, hint: str = HINT):
        self.image = None
        self.hint = hint
        self.update()

    def view_rect(self) -> QRectF:
        """Where the frame is drawn: as large as fits, its shape kept, centred."""
        if self.image is None or self.image.isNull():
            return QRectF()
        iw, ih = self.image.width(), self.image.height()
        s = min(self.width() / iw, self.height() / ih)
        w, h = iw * s, ih * s
        return QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)

    def paintEvent(self, e):
        p = QPainter(self)
        if self.image is not None and not self.image.isNull():
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.drawImage(self.view_rect(), self.image)
            self._paint_overlay(p)
        else:
            f = QFont(self.font())
            f.setPixelSize(13)
            p.setFont(f)
            p.setPen(QColor(dc.COLORS["muted"]))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.hint)
        p.end()

    def _paint_overlay(self, p: QPainter):
        shapes = self.overlay()
        if shapes is None:
            return
        line, outline = shapes
        colour = QColor(dc.COLORS["accent"] if self.centring else dc.COLORS["accent2"])
        colour.setAlpha(255 if self.centring else 170)
        p.save()
        p.setClipRect(self.view_rect())
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(colour, 1.5 if self.centring else 1.0))
        p.drawLine(line)
        if outline is not None:
            p.setPen(QPen(colour, 1.0, Qt.PenStyle.DashLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(outline)
        p.restore()


# --- The page ------------------------------------------------------------------------------------


class CapturePage(QWidget):
    """Tab 4 of the window: the Robolobster and the camera, for capturing a roll."""

    connect_requested = Signal()          # Connect: find the Robolobster on USB and say hello
    reconnect_requested = Signal()        # Reconnect, after the link was lost
    reset_requested = Signal()            # Reset: clear the emergency stop
    diagnostics_requested = Signal()      # Copy Diagnostics…: the logs and versions in a zip (lobster_roll.diagnostics)
    set_up_requested = Signal()           # Set Up Robolobster…: the automatic set-up (lobster_roll.calibration.page)
    check_calibration_requested = Signal()  # Check Calibration…: five advances measured in live view (check_page)
    simulator_requested = Signal()        # Simulator…: the Simulator window (lobster_roll.sim.window), simulators only
    jog = Signal(float)                   # move the film by mm; negative is back
    advance = Signal()                    # advance one frame
    capture = Signal()                    # capture one frame
    stop = Signal()
    estop = Signal()
    control_chosen = Signal(str, str)     # a camera setting picked: (control, the body's own label)
    open_in_convert = Signal()            # Open in Convert: the last frame captured, as a single frame
    resume_roll = Signal()                # Resume Roll: carry on with the roll left unfinished
    roll_start = Signal()                 # Start Roll Scan
    roll_pause = Signal()
    roll_resume = Signal()                # Resume, after Pause or a fault
    roll_stop = Signal()
    roll_retake = Signal()                # Retake Frame: the frame in the gate, before the film moves on
    roll_continue = Signal(object)        # Continue on the job's question: the leader used (mm), or None
    roll_cancel = Signal()                # Cancel on a question asked before the film moved
    roll_teach_again = Signal()           # Teach Again: frame 1 offers a remembered spacing, teach it anyway
    roll_recentre = Signal()              # Re-centre (or C) during a scan: the next frame waits to be centred
    roll_convert = Signal()               # Convert the N frames scanned, after Stop
    roll_frames_set = Signal(int)         # the roll's frame count was changed
    roll_per_strip_set = Signal(int)      # frames per strip was changed
    activated = Signal()                  # the Capture tab is shown

    def __init__(self, main_window: QWidget):
        super().__init__()
        self.setObjectName("capturePage")
        self.main_window = main_window
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)          # takes the keyboard from the photo on its tab
        self.shortcuts: list[QShortcut] = []
        self.active = False

        # What the page shows; the buttons follow it in _update_buttons
        self.connected = False
        self.connecting = False
        self.lost = False                 # the link was lost: Reconnect is offered
        self.unverified = False
        self.calibrated = True
        self.link_kind: str | None = None   # show_link_kind(): "simulator", "qemu" or None
        self._plain_title: str | None = None   # the window title before show_link_kind() added to it
        self.estopped = False
        self.moving = False
        self.camera_ready = False
        self.capturing = False
        self.roll_state = State.IDLE      # the Roll scan job's state (IDLE: none)
        self.roll_prompt = None           # the job's question waiting for Continue, a roll_job.Prompt

        self.viewer = LiveView()
        self.toast = dc.Toast(self.viewer)

        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(14)
        col.addWidget(self._build_robolobster())
        col.addWidget(self._build_camera())
        col.addWidget(self._build_roll())
        # The scan's own progress line, under its panel: DumbConvert drives the window's roll_progress
        self.roll_progress = dc.RollProgress()
        self.roll_progress.setObjectName("rollScanProgress")
        col.addWidget(self.roll_progress)
        col.addWidget(self._build_manual())
        col.addStretch(1)
        right_w = QWidget()
        right_w.setLayout(col)
        right_w.setFixedWidth(dc.RIGHT_W - dc.SCROLL_ROOM)   # the scrollbar's room is kept, as on Convert
        scroll = QScrollArea()                                  # the column scrolls if the window is short
        scroll.setWidget(right_w)
        scroll.setWidgetResizable(True)
        scroll.setFixedWidth(dc.RIGHT_W)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        root = QHBoxLayout(self)
        root.setContentsMargins(18, 14, 18 - dc.SCROLL_ROOM, 10)   # the Convert page's margins
        root.setSpacing(22)
        root.addWidget(self.viewer, 1)
        root.addWidget(scroll)

        for b in self.findChildren(QPushButton):
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)    # Space and Return are the page's keys, not a button's
        self._add_keys()
        self._update_buttons()

    # --- Building ---------------------------------------------------------------------------------

    @staticmethod
    def _section(name: str) -> tuple[QFrame, QVBoxLayout]:
        frame, lay = dc.panel()
        h = QLabel(name.upper())
        h.setObjectName("header")
        lay.addWidget(h)
        return frame, lay

    @staticmethod
    def _button(text: str, signal, name: str, tip: str = "") -> QPushButton:
        b = dc.button(text, signal.emit)
        b.setObjectName(name)
        b.setToolTip(tip)
        return b

    def _build_robolobster(self) -> QFrame:
        frame, lay = self._section(DEVICE_NAME)
        text = QVBoxLayout()
        text.setSpacing(2)
        self.link_label = QLabel("Not connected")
        self.link_label.setObjectName("linkState")
        f = QFont(self.link_label.font())
        f.setWeight(QFont.Weight.DemiBold)
        self.link_label.setFont(f)
        self.version_label = QLabel("")
        self.version_label.setObjectName("rollSub")
        text.addWidget(self.link_label)
        text.addWidget(self.version_label)
        self.link_badge = _Tinted("warn", wrap=False, badge=True)
        self.link_badge.setObjectName("simulatedBadge")
        self.link_badge.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)   # never squeezed
        self.link_badge.setVisible(False)               # show_link_kind(): a simulator or QEMU only
        text.addWidget(self.link_badge, 0, Qt.AlignmentFlag.AlignLeft)
        lay.addLayout(text)
        self.estop_label = _Tinted("danger")
        self.estop_label.setText(ESTOP_NOTE)
        self.estop_label.setVisible(False)
        lay.addWidget(self.estop_label)
        self.note_label = _Tinted("warn")
        self.note_label.setVisible(False)
        lay.addWidget(self.note_label)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.connect_btn = self._button("Connect", self.connect_requested, "captureConnect",
                                        f"Find the {DEVICE_NAME} on USB and connect to it")
        self.reconnect_btn = self._button("Reconnect", self.reconnect_requested, "captureReconnect",
                                          f"Connect to the {DEVICE_NAME} again once it is plugged back in")
        self.reset_btn = self._button("Reset", self.reset_requested, "captureReset",
                                      "Clear the emergency stop, so the film can move again")
        for b in (self.connect_btn, self.reconnect_btn, self.reset_btn):
            row.addWidget(b, 1)
        lay.addLayout(row)
        self.set_up_btn = self._button(f"Set Up {DEVICE_NAME}…", self.set_up_requested, "setUp",
                                       "Measure the film's movement in live view, so frames are spaced accurately")
        self.check_calibration_btn = self._button(
            "Check Calibration…", self.check_calibration_requested, "checkCalibration",
            "Advance 5 frames and measure in live view how far the frames drift")
        self.diagnostics_btn = self._button("Copy Diagnostics…", self.diagnostics_requested, "copyDiagnostics",
                                            f"Copy a report on the {DEVICE_NAME} and the camera, to send with a question")
        lay.addWidget(self.set_up_btn)
        row = QHBoxLayout()
        row.setSpacing(6)
        for b in (self.check_calibration_btn, self.diagnostics_btn):
            b.setMinimumWidth(0)
            row.addWidget(b, 1)
        lay.addLayout(row)
        self.diagnostics_btn.setEnabled(False)          # set_diagnostics_available(): on once Manual mode handles it
        self.simulator_btn = self._button("Simulator…", self.simulator_requested, "showSimulator",
                                          "Load film into the simulator, inject faults and see where the film really is")
        self.simulator_btn.setVisible(False)            # show_simulator_available(): only with a simulator
        lay.addWidget(self.simulator_btn)
        return frame

    def _build_camera(self) -> QFrame:
        frame, lay = self._section("Camera")
        self.camera_label = QLabel("No camera")
        self.camera_label.setObjectName("cameraModel")
        f = QFont(self.camera_label.font())
        f.setWeight(QFont.Weight.DemiBold)
        self.camera_label.setFont(f)
        lay.addWidget(self.camera_label)
        self.control_boxes: dict[str, QComboBox] = {}
        for name, title, about, tip in CONTROL_ROWS:
            box = ChevronCombo()
            box.setObjectName(f"control_{name}")
            box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            box.setMinimumContentsLength(6)
            box.setFixedWidth(130)
            box.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
            box.setToolTip(tip)
            box.activated.connect(lambda _i, n=name, b=box: self._control_picked(n, b))
            self.control_boxes[name] = box
            self._row(lay, title, about, box, tip)
        self.show_controls({})
        return frame

    @staticmethod
    def _row(lay: QVBoxLayout, name: str, about: str, control: QWidget, tip: str) -> QLabel | None:
        """One setting as on the Settings page: its name (and a short line under it) on the left,
        its control on the right. Returns the short line, if there is one."""
        text = QVBoxLayout()
        text.setSpacing(2)
        n = QLabel(name)
        n.setToolTip(tip)
        text.addWidget(n)
        a = None
        if about:
            a = QLabel(about)
            a.setObjectName("rollSub")
            a.setToolTip(tip)
            text.addWidget(a)
        r = QHBoxLayout()
        r.setSpacing(6)
        r.addLayout(text, 1)
        r.addSpacing(18)
        r.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(r)
        return a

    def _build_roll(self) -> QFrame:
        frame, lay = self._section("Roll scan")
        self.roll_name_edit = _NameEdit()
        self.roll_name_edit.setObjectName("rollName")
        self.roll_name_edit.setFixedWidth(NumberField.WIDTH + 30)
        self.roll_name_edit.setMaxLength(40)
        self.roll_name_edit.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.roll_name_edit.returnPressed.connect(self.setFocus)     # the keys go back to the film
        tip = "Names the roll's folder, its frames and the roll in Convert"
        self.roll_name_edit.setToolTip(tip)
        self._row(lay, "Roll name", "", self.roll_name_edit, tip)
        self.roll_frames = NumberField(36, 1, ROLL_FRAMES_MAX, tip="Frames to scan on this roll")
        self.roll_frames.setObjectName("rollFrames")
        self.roll_frames.changed.connect(lambda v: self.roll_frames_set.emit(int(v)))
        self._row(lay, "Frames", "The scan stops after this many.", self.roll_frames,
                  "The scan stops after this many frames: without film sensors it cannot find the end itself")
        self.roll_per_strip = NumberField(6, s.FRAMES_PER_STRIP_MIN, s.FRAMES_PER_STRIP_MAX,
                                          tip="Frames on one cut strip of this format")
        self.roll_per_strip.setObjectName("rollFramesPerStrip")
        self.roll_per_strip.changed.connect(lambda v: self.roll_per_strip_set.emit(int(v)))
        self._row(lay, "Frames per strip", "", self.roll_per_strip,
                  "The scan asks for the next strip after this many frames (Settings › Frame advance)")
        self.roll_summary = QLabel("")
        self.roll_summary.setObjectName("rollSub")
        self.roll_summary.setWordWrap(True)
        self.roll_summary.setToolTip("Film format, distance and leader: Settings › Frame advance")
        self.roll_summary.setVisible(False)             # show_roll_fields() fills it
        lay.addWidget(self.roll_summary)

        # The job's question, with Continue (and Cancel before the film has moved)
        self.prompt_box = QWidget()
        self.prompt_box.setObjectName("rollPrompt")
        box = QVBoxLayout(self.prompt_box)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(8)
        self.prompt_label = QLabel("")
        self.prompt_label.setWordWrap(True)
        f = QFont(self.prompt_label.font())
        f.setWeight(QFont.Weight.DemiBold)
        self.prompt_label.setFont(f)
        box.addWidget(self.prompt_label)
        self.prompt_detail = QLabel("")
        self.prompt_detail.setObjectName("rollSub")
        self.prompt_detail.setWordWrap(True)
        box.addWidget(self.prompt_detail)
        self.leader_used = NumberField(s.DEFAULT_LEADER_MM, s.LEADER_MIN_MM, s.LEADER_MAX_MM, 0, "mm",
                                       tip="Length of the leader you spliced on, in mm")
        self.leader_used.setObjectName("leaderUsed")
        self.leader_row = QWidget()
        lr = QVBoxLayout(self.leader_row)
        lr.setContentsMargins(0, 0, 0, 0)
        self._row(lr, "Leader used", "", self.leader_used, "Length of the leader you spliced on, in mm")
        box.addWidget(self.leader_row)
        self.remember_spacing = QCheckBox("Remember for this camera and format")
        self.remember_spacing.setObjectName("rememberSpacing")
        self.remember_spacing.setChecked(True)
        self.remember_spacing.setFocusPolicy(Qt.FocusPolicy.NoFocus)     # Space and the arrows stay the film's
        self.remember_spacing.setToolTip("Offer the spacing learned on this roll the next time, for this "
                                         "camera and film format")
        self.remember_spacing.setVisible(False)
        box.addWidget(self.remember_spacing)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.continue_btn = dc.button("Continue", self._continue)
        self.continue_btn.setObjectName("rollContinue")
        self.continue_btn.setToolTip(CONTINUE_TIP)
        self.cancel_btn = self._button("Cancel", self.roll_cancel, "rollCancel", "Do not scan this roll")
        self.teach_again_btn = self._button("Teach Again", self.roll_teach_again, "teachAgain",
                                            "Learn the frame spacing anew from the frames you centre")
        row.addWidget(self.continue_btn, 1)
        row.addWidget(self.cancel_btn, 1)
        self.teach_again_btn.setVisible(False)          # a TEACH prompt that offers a saved spacing shows it
        row.addWidget(self.teach_again_btn, 1)
        box.addLayout(row)
        self.prompt_box.setVisible(False)
        lay.addWidget(self.prompt_box)
        self.roll_warning = _Tinted("warn")
        self.roll_warning.setVisible(False)
        lay.addWidget(self.roll_warning)
        self.roll_fault = _Tinted("danger")
        self.roll_fault.setVisible(False)
        lay.addWidget(self.roll_fault)

        self.start_roll_btn = self._button("Start Roll Scan", self.roll_start, "startRollScan",
                                           "Scan the roll frame by frame into its own folder, then open it in Convert")
        lay.addWidget(self.start_roll_btn)
        self.pause_roll_btn = dc.button("Pause", self._pause_or_resume)
        self.pause_roll_btn.setObjectName("pauseRollScan")
        self.stop_roll_btn = self._button("Stop", self.roll_stop, "stopRollScan",
                                          "End the scan after the frame under way; the frames scanned are kept")
        self.retake_btn = self._button("Retake Frame", self.roll_retake, "retakeFrame",
                                       "Take the frame in the gate again before the film moves on. For an earlier "
                                       "frame, move the film back and use Capture Frame")
        row = QHBoxLayout()
        row.setSpacing(6)
        for b in (self.pause_roll_btn, self.stop_roll_btn):
            b.setMinimumWidth(0)
            row.addWidget(b, 1)
        lay.addLayout(row)
        self.recentre_btn = self._button("Re-centre", self.roll_recentre, "recentre",
                                         f"Let the next frame wait to be centred on the lines before it is "
                                         f"scanned; the frames after it follow ({RECENTRE_KEY})")
        row = QHBoxLayout()
        row.setSpacing(6)
        for b in (self.retake_btn, self.recentre_btn):
            b.setMinimumWidth(0)
            row.addWidget(b, 1)
        lay.addLayout(row)
        self.convert_btn = self._button("", self.roll_convert, "convertScanned",
                                        "Open the frames scanned before Stop in Convert, as one roll")
        self.convert_btn.setVisible(False)              # offer_convert() shows it after Stop
        lay.addWidget(self.convert_btn)
        self.resume_roll_btn = self._button("Resume Roll", self.resume_roll, "resumeRoll",
                                            "Carry on scanning the roll that was left unfinished")
        self.resume_roll_btn.setVisible(False)          # show_resumable() offers it at start
        lay.addWidget(self.resume_roll_btn)
        return frame

    def _build_manual(self) -> QFrame:
        frame, lay = self._section("Manual")
        row = QHBoxLayout()
        row.setSpacing(6)
        self.jog_buttons: dict[str, JogButton] = {}
        fine = {tile: key for key, _, tile in FINE_JOGS}
        for name, mm, key in JOGS:
            way = "forward" if mm > 0 else "back"
            keys = _key_text(key)
            if name in fine:
                keys += f"; {_key_text(fine[name])} for about {_mm(FINE_JOG_MM)} mm"
            tip = f"Move the film {_mm(mm)} mm {way} ({keys})"
            b = JogButton(mm, lambda m=mm: self.jog.emit(m), tip)
            b.setObjectName(name)
            b.setMinimumWidth(0)
            row.addWidget(b, 1)
            self.jog_buttons[name] = b
        lay.addLayout(row)
        self.advance_btn = self._button("Advance One Frame", self.advance, "advanceFrame",
                                        "Advance the film by one frame (Space)")
        self.capture_btn = self._button("Capture Frame", self.capture, "captureFrame",
                                        "Take one picture of the frame in view and save it (Return)")
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(self.advance_btn, 1)
        row.addWidget(self.capture_btn, 1)
        lay.addLayout(row)
        self.open_btn = self._button("Open in Convert", self.open_in_convert, "openInConvert",
                                     "Add the frame you captured last to Convert, as a single frame")
        self.open_btn.setEnabled(False)                 # show_captured() offers it after a capture
        lay.addWidget(self.open_btn)
        self.stop_btn = self._button("Stop", self.stop, "stopFilm", "Stop the film (Esc)")
        self.estop_btn = EstopButton("Emergency Stop", self.estop.emit)
        self.estop_btn.setObjectName("emergencyStop")
        self.estop_btn.setToolTip(ESTOP_TIP)
        self.estop_btn.setMinimumHeight(30)
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(self.stop_btn, 1)
        row.addWidget(self.estop_btn, 1)
        lay.addLayout(row)
        return frame

    def _add_keys(self):
        for name, _, key in JOGS:
            self.add_shortcut(key, self.jog_buttons[name].click)
        for key, mm, tile in FINE_JOGS:
            self.add_shortcut(key, lambda m=mm, t=tile: self._nudge(m, t))
        self.add_shortcut("Space", self.advance_btn.click)
        self.add_shortcut("Return", self._return_key)
        self.add_shortcut("Enter", self._return_key)
        self.add_shortcut("Esc", self.stop_btn.click)
        self.recentre_key = self.add_shortcut(RECENTRE_KEY, self._recentre_key)

    def _nudge(self, mm: float, tile: str):
        """Alt+← →: the nudge, whenever its 1 mm tile could move the film."""
        if self.jog_buttons[tile].isEnabled():
            self.jog.emit(mm)

    def _return_key(self):
        """Return: confirms the centring the job asks for (as Continue), else Capture Frame."""
        if self.centring:
            if self.continue_btn.isEnabled():
                self.continue_btn.click()
        else:
            self.capture_btn.click()

    def _recentre_key(self):
        if self.recentre_allowed:
            self.roll_recentre.emit()

    # --- Keys and the tab ---------------------------------------------------------------------------

    def add_shortcut(self, key, fn) -> QShortcut:
        """A key for this page only: on while the Capture tab shows, off on every other tab."""
        sc = QShortcut(QKeySequence(key), self, fn)
        sc.setEnabled(self.active)
        self.shortcuts.append(sc)
        return sc

    def set_active(self, on: bool):
        """Called by the window's set_tab: True when the Capture tab is shown, False for any other."""
        self.active = on
        for sc in self.shortcuts:
            sc.setEnabled(on)
        self._sync_keys()
        if on:
            self.setFocus()
            self.activated.emit()

    def _continue(self):
        prompt = self.roll_prompt
        if prompt is None:
            return
        self.roll_continue.emit(self.leader_used.value() if prompt.kind == PromptKind.LEADER else None)

    def _pause_or_resume(self):
        (self.roll_resume if self.roll_state in ROLL_HELD else self.roll_pause).emit()

    # --- What the page shows ------------------------------------------------------------------------

    def say(self, text: str, ms: int = STATUS_MS):
        """A status message in the window's status bar (sentence case, ending with a full stop)."""
        if isinstance(self.main_window, QMainWindow):
            self.main_window.statusBar().showMessage(text, ms)

    def show_connecting(self):
        self.connecting = True
        self.link_label.setText("Connecting…")
        self._update_buttons()

    def show_connected(self, info):
        """The Robolobster answered hello: `info` is its `HelloReply` (fw, proto, caps, calibrated)."""
        self.connected, self.connecting, self.lost = True, False, False
        self.unverified = "unverified" in info.caps
        self.link_label.setText("Connected")
        self.version_label.setText(f"Firmware {info.fw} · protocol {info.proto}")
        self.show_calibrated(bool(info.calibrated))
        self.say(connected_text(info.fw))

    def show_calibrated(self, on: bool):
        """Whether the Robolobster holds a measured calibration: the note under the link says so when not."""
        self.calibrated = on
        note = UNVERIFIED_NOTE if self.unverified else "" if self.calibrated else UNCALIBRATED_NOTE
        self.note_label.setText(note)
        self.note_label.setVisible(bool(note) and self.connected)
        self._update_buttons()

    def show_simulator_available(self, on: bool):
        """Whether the connected Robolobster is a simulator the Simulator window can open on."""
        self.simulator_btn.setVisible(on)

    def show_link_kind(self, kind: str | None):
        """What answered hello: `"simulator"`, `"qemu"` (keys of `LINK_BADGES`) or None for a real
        Robolobster. A simulator or QEMU gets its badge on the page and its words in the window title."""
        badge = LINK_BADGES.get(kind) if kind else None
        self.link_kind = kind if badge else None
        self.link_badge.setText(badge[0] if badge else "")
        self.link_badge.setToolTip(badge[1] if badge else "")
        self.link_badge.setVisible(badge is not None)
        window = self.window()
        if window is self:
            return
        if self._plain_title is None:
            self._plain_title = window.windowTitle() or APP_NAME
        window.setWindowTitle(f"{self._plain_title} ({badge[2]})" if badge else self._plain_title)

    def show_disconnected(self, lost: bool = True):
        """The link is closed. `lost`: it broke (unplugged, timed out), so Reconnect is offered."""
        self.simulator_btn.setVisible(False)
        if self.link_kind is not None:
            self.show_link_kind(None)
        self.connected, self.connecting, self.moving = False, False, False
        self.lost = lost
        self.link_label.setText("Disconnected" if lost else "Not connected")
        self.version_label.setText("")
        self.note_label.setVisible(False)
        self._update_buttons()

    def show_estop(self, on: bool, text: str = ESTOP_NOTE):
        """The emergency stop latched (on) or was cleared by Reset (off). `text` says why the film
        stopped when it was not the emergency stop (a fault, which Reset clears the same way)."""
        self.estopped = on
        if on:
            self.moving = False
            self.estop_label.setText(text)
        self.estop_label.setVisible(on)
        self._update_buttons()

    def set_moving(self, on: bool):
        """A move runs: every move button waits, Stop and Emergency Stop stay."""
        self.moving = on
        self._update_buttons()

    def show_camera(self, model: str | None):
        """The camera that is open, or None when there is none."""
        self.camera_ready = model is not None
        self.camera_label.setText(model or "No camera")
        if model is None:
            self.capturing = False
            self.show_controls({})
            self.viewer.clear()
        self._update_buttons()

    def show_controls(self, controls: dict[str, Control]):
        """The body's settings as it reports them: each box lists its choices, greyed when unavailable."""
        for name, box in self.control_boxes.items():
            c = controls.get(name)
            box.blockSignals(True)
            box.clear()
            if c is None or not c.available:
                box.addItem("Not available")
                box.setEnabled(False)
            else:
                options = list(c.options)
                if c.value and c.value not in options:
                    options.insert(0, c.value)
                box.addItems(options)
                if c.value:
                    box.setCurrentText(c.value)
                box.setEnabled(c.writable and bool(c.options))
            box.blockSignals(False)

    def set_capturing(self, on: bool):
        self.capturing = on
        self._update_buttons()

    def show_frame(self, image: QImage):
        self.viewer.show_frame(image)

    def show_overlay(self, frame_mm: tuple[float, float] | None, view_mm: float | None = None):
        """The live view's overlay: the chosen format's frame (along, across, in mm; None: only the centre
        line) and the film across the view in mm when Set Up Robolobster… measured it (None: the frame
        finder reads it off the picture)."""
        self.viewer.set_overlay(frame_mm, view_mm)

    def show_captured(self, path: Path):
        """A frame was saved at `path`: Open in Convert is offered for it."""
        self.open_btn.setEnabled(True)
        self.open_btn.setToolTip(f"Add {path.name} to Convert, as a single frame")

    def show_resumable(self, text: str | None):
        """A roll was left unfinished: offer Resume Roll, `text` ("Roll_012 can be resumed at frame 14.")
        as its tooltip. None hides it again."""
        self.resume_roll_btn.setVisible(text is not None)
        self.resume_roll_btn.setToolTip(text or "")

    # --- Roll scan ---------------------------------------------------------------------------------

    def show_roll_fields(self, name: str, frames: int, per_strip: int, summary: str):
        """The roll to scan: its name, frame count, frames per strip and the frame-advance summary."""
        self.roll_name_edit.setText(name)
        self.roll_frames.set_value(frames)
        self.roll_per_strip.set_value(per_strip)
        self.roll_summary.setText(summary)
        self.roll_summary.setVisible(bool(summary))

    def roll_name(self) -> str:
        return self.roll_name_edit.text().strip()

    def show_roll(self, state: str):
        """The job's state (a roll_job.State): the Roll scan buttons, and the Manual panel's, follow it."""
        self.roll_state = State(state)
        if self.roll_state in ROLL_IDLE:
            self.roll_prompt = None
            self.prompt_box.setVisible(False)
        if self.roll_state not in ROLL_HELD:
            self.roll_fault.setVisible(False)
        self._update_buttons()

    def show_roll_prompt(self, prompt):
        """The job asks something (a roll_job.Prompt) and waits for Continue; None: nothing is asked."""
        self.roll_prompt = prompt
        self.prompt_box.setVisible(prompt is not None)
        if prompt is not None:
            self.prompt_label.setText(prompt.text)
            self.prompt_detail.setText(prompt.detail)
            self.prompt_detail.setVisible(bool(prompt.detail))
            leader = prompt.kind == PromptKind.LEADER
            self.leader_row.setVisible(leader)
            if leader:
                self.leader_used.set_value(prompt.leader_mm)
            self.cancel_btn.setVisible(prompt.kind in ARM_PROMPTS)
            teach = prompt.kind == PromptKind.TEACH
            offer = teach and prompt.saved_pitch_mm is not None
            self.continue_btn.setText(f"Use Saved Spacing ({prompt.saved_pitch_mm:.1f} mm)" if offer else "Continue")
            self.continue_btn.setToolTip("Scan the roll at the spacing saved for this camera and format (Return)"
                                         if offer else "The frame is centred: scan it (Return)"
                                         if teach or prompt.kind == PromptKind.RECENTRE else CONTINUE_TIP)
            self.teach_again_btn.setVisible(offer)
            self.remember_spacing.setVisible(teach and prompt.remember)
        self._update_buttons()

    def show_roll_warning(self, text: str | None):
        self.roll_warning.setText(text or "")
        self.roll_warning.setVisible(bool(text))

    def show_roll_fault(self, text: str | None):
        """Why the scan paused on its own; it goes once the scan carries on or ends."""
        self.roll_fault.setText(text or "")
        self.roll_fault.setVisible(bool(text))

    def offer_convert(self, frames: int):
        """After Stop: "Convert the 14 frames scanned". 0 hides it."""
        self.convert_btn.setText(convert_text(frames))
        self.convert_btn.setVisible(frames > 0)

    def set_diagnostics_available(self, on: bool):
        self.diagnostics_btn.setEnabled(on)

    def _control_picked(self, name: str, box: QComboBox):
        self.control_chosen.emit(name, box.currentText())
        if self.active:
            self.setFocus()                       # the arrows move the film again, not the box

    @property
    def centring(self) -> bool:
        """The job waits for the frame in the gate to be centred on the lines: Return confirms it."""
        prompt = self.roll_prompt
        return prompt is not None and prompt.kind in CENTRING_PROMPTS

    @property
    def recentre_allowed(self) -> bool:
        """A scan runs and asks nothing: C asks to re-centre."""
        return self.roll_state in RECENTRE_STATES and self.roll_prompt is None

    def _sync_keys(self):
        """The keys that work only in one stage are on only then, so elsewhere they reach the widget."""
        self.recentre_key.setEnabled(self.active and self.recentre_allowed)

    @property
    def roll_busy(self) -> bool:
        """A roll scan is moving the film or taking pictures, not waiting for the user."""
        return self.roll_state not in (*ROLL_IDLE, *ROLL_HELD) and self.roll_prompt is None

    def _update_buttons(self):
        busy = self.roll_busy
        can_move = self.connected and not self.unverified and not self.moving and not self.estopped and not busy
        self.connect_btn.setEnabled(not self.connected and not self.connecting)
        self.reconnect_btn.setEnabled(self.lost and not self.connected and not self.connecting)
        self.reset_btn.setEnabled(self.connected and self.estopped)
        for b in self.jog_buttons.values():
            b.setEnabled(can_move)
        self.advance_btn.setEnabled(can_move)
        self.capture_btn.setEnabled(self.camera_ready and not self.capturing and not self.moving and not busy)
        self.stop_btn.setEnabled(self.connected and not self.estopped)
        self.estop_btn.setEnabled(self.connected)
        self.set_up_btn.setEnabled(self.connected and not self.unverified and not self.moving and not self.estopped
                                   and not self.capturing and self.roll_state in ROLL_IDLE)
        self.check_calibration_btn.setEnabled(self.set_up_btn.isEnabled() and self.camera_ready)

        state = self.roll_state
        idle, held = state in ROLL_IDLE, state in ROLL_HELD
        self.start_roll_btn.setEnabled(idle and self.connected and self.camera_ready and not self.unverified
                                       and not self.estopped and not self.moving and not self.capturing)
        for w in (self.roll_name_edit, self.roll_frames, self.roll_per_strip):
            w.setEnabled(idle)
        self.pause_roll_btn.setText("Resume" if held else "Pause")
        self.pause_roll_btn.setToolTip("Carry on scanning" if held else "Pause once the frame under way is done")
        self.pause_roll_btn.setEnabled((held and self.roll_prompt is None) or (busy and state != State.ARM))
        self.stop_roll_btn.setEnabled(not idle)
        self.retake_btn.setEnabled(state in (State.SETTLE, State.CAPTURE, State.SAVED, State.PAUSE))
        self.recentre_btn.setEnabled(self.recentre_allowed)
        self.continue_btn.setEnabled(self.roll_prompt is not None and not self.moving)
        self.teach_again_btn.setEnabled(self.continue_btn.isEnabled())
        self.viewer.set_centring(self.centring)
        self._sync_keys()
