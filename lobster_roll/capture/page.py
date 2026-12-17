"""The Capture tab: the page DumbConvert's window shows as tab 4 (hook `capture-tab` in dumbconvert/app.py).

    page = CapturePage(main_window)     # built once with the window, page 3 of its main_stack
    page.set_active(True)               # set_tab(4): the page's own keys on, the keyboard to the page
    page.set_active(False)              # any other tab: its keys off again

Left, the live view; right, three panels built like DumbConvert's own: Robolobster (the link and its
state), Camera (the body and its exposure) and Manual (move the film, advance one frame, capture one,
then open it in Convert).

The page only shows state and asks for things: every button emits a film-level signal (`jog(mm)`,
`advance()`, `capture()`, `stop()`, `estop()`, ...), and Manual mode (`lobster_roll.capture.manual`) runs
them on the devices and reports back through `show_connected`, `set_moving`, `show_estop`, `say`, ...
Nothing here names a motor or a nip, and tension is not a control: the UI speaks of the film only.

The page's keys are page-local `QShortcut`s in `shortcuts`, on only while the Capture tab shows.
DumbConvert's own keys (← → Space Return…) are off there: set_tab enables them on Convert and Exif only.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QImage, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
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
from lobster_roll import DEVICE_NAME
from lobster_roll.camera.base import APERTURE, ISO, SHUTTER, WHITE_BALANCE, Control

__all__ = ["CONTROL_ROWS", "JOGS", "CapturePage", "EstopButton", "JogButton", "LiveView", "connected_text", "moved_text"]

#: The jog buttons, left to right: (object name, film travel in mm, key). Negative is back.
JOGS = (
    ("jogBack10", -10.0, "Shift+Left"),
    ("jogBack1", -1.0, "Left"),
    ("jogForward1", 1.0, "Right"),
    ("jogForward10", 10.0, "Shift+Right"),
)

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
UNCALIBRATED_NOTE = "Not calibrated yet. Use Calibrate… for accurate frame spacing."
STATUS_MS = 5000                         # how long a status message stays


def _mm(mm: float) -> str:
    """10.0 -> "10", 0.5 -> "0.5": film travel as people write it."""
    return f"{abs(mm):g}"


def moved_text(mm: float) -> str:
    """The status message after a jog: "Moved the film 10 mm forward." / "Moved the film 1 mm back." """
    return f"Moved the film {_mm(mm)} mm {'forward' if mm >= 0 else 'back'}."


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
    """A label in one of the theme's colours (`"warn"`, `"danger"`), kept when the theme changes."""

    def __init__(self, token: str, wrap: bool = True):
        super().__init__()
        self.token = token
        self.setWordWrap(wrap)
        self._recolour()

    def _recolour(self):
        css = f"color: {dc.COLORS[self.token]}; font-size: 12px;"
        if self.styleSheet() != css:
            self.setStyleSheet(css)

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == QEvent.Type.StyleChange:
            self._recolour()


class LiveView(QWidget):
    """The live view: the newest frame scaled to fit, on the window's own backdrop (nothing painted
    behind it, as behind the photo on Convert). With no frame, one quiet line says why."""

    HINT = "No live view. Connect a camera to see the film."

    def __init__(self):
        super().__init__()
        self.setObjectName("liveView")
        self.setMinimumSize(200, 150)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.image: QImage | None = None
        self.hint = self.HINT

    def show_frame(self, image: QImage):
        self.image = image
        self.update()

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
        else:
            f = QFont(self.font())
            f.setPixelSize(13)
            p.setFont(f)
            p.setPen(QColor(dc.COLORS["muted"]))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.hint)
        p.end()


# --- The page ------------------------------------------------------------------------------------


class CapturePage(QWidget):
    """Tab 4 of the window: the Robolobster and the camera, for capturing a roll."""

    connect_requested = Signal()          # Connect: find the Robolobster on USB and say hello
    reconnect_requested = Signal()        # Reconnect, after the link was lost
    reset_requested = Signal()            # Reset: clear the emergency stop
    diagnostics_requested = Signal()      # Copy Diagnostics… (phase 10)
    jog = Signal(float)                   # move the film by mm; negative is back
    advance = Signal()                    # advance one frame
    capture = Signal()                    # capture one frame
    stop = Signal()
    estop = Signal()
    control_chosen = Signal(str, str)     # a camera setting picked: (control, the body's own label)
    open_in_convert = Signal()            # Open in Convert: the last frame captured, as a single frame
    resume_roll = Signal()                # Resume Roll: carry on with the roll left unfinished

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
        self.estopped = False
        self.moving = False
        self.camera_ready = False
        self.capturing = False

        self.viewer = LiveView()
        self.toast = dc.Toast(self.viewer)

        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(14)
        col.addWidget(self._build_robolobster())
        col.addWidget(self._build_camera())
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
        self.diagnostics_btn = self._button("Copy Diagnostics…", self.diagnostics_requested, "copyDiagnostics",
                                            f"Copy a report on the {DEVICE_NAME} and the camera, to send with a question")
        lay.addWidget(self.diagnostics_btn)
        self.diagnostics_btn.setEnabled(False)          # set_diagnostics_available() turns it on (phase 10)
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
    def _row(lay: QVBoxLayout, name: str, about: str, control: QWidget, tip: str):
        """One setting as on the Settings page: its name (and a short line under it) on the left,
        its control on the right."""
        text = QVBoxLayout()
        text.setSpacing(2)
        n = QLabel(name)
        n.setToolTip(tip)
        text.addWidget(n)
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

    def _build_manual(self) -> QFrame:
        frame, lay = self._section("Manual")
        row = QHBoxLayout()
        row.setSpacing(6)
        self.jog_buttons: dict[str, JogButton] = {}
        for name, mm, key in JOGS:
            way = "forward" if mm > 0 else "back"
            b = JogButton(mm, lambda m=mm: self.jog.emit(m), f"Move the film {_mm(mm)} mm {way} ({_key_text(key)})")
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
        self.resume_roll_btn = self._button("Resume Roll", self.resume_roll, "resumeRoll",
                                            "Carry on scanning the roll that was left unfinished")
        self.resume_roll_btn.setVisible(False)          # show_resumable() offers it at start
        lay.addWidget(self.resume_roll_btn)
        return frame

    def _add_keys(self):
        for name, _, key in JOGS:
            self.add_shortcut(key, self.jog_buttons[name].click)
        self.add_shortcut("Space", self.advance_btn.click)
        self.add_shortcut("Return", self.capture_btn.click)
        self.add_shortcut("Enter", self.capture_btn.click)
        self.add_shortcut("Esc", self.stop_btn.click)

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
        if on:
            self.setFocus()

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
        self.calibrated = bool(info.calibrated)
        self.link_label.setText("Connected")
        self.version_label.setText(f"Firmware {info.fw} · protocol {info.proto}")
        note = UNVERIFIED_NOTE if self.unverified else "" if self.calibrated else UNCALIBRATED_NOTE
        self.note_label.setText(note)
        self.note_label.setVisible(bool(note))
        self.say(connected_text(info.fw))
        self._update_buttons()

    def show_disconnected(self, lost: bool = True):
        """The link is closed. `lost`: it broke (unplugged, timed out), so Reconnect is offered."""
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

    def show_captured(self, path: Path):
        """A frame was saved at `path`: Open in Convert is offered for it."""
        self.open_btn.setEnabled(True)
        self.open_btn.setToolTip(f"Add {path.name} to Convert, as a single frame")

    def show_resumable(self, text: str | None):
        """A roll was left unfinished: offer Resume Roll, `text` ("Roll_012 can be resumed at frame 14.")
        as its tooltip. None hides it again."""
        self.resume_roll_btn.setVisible(text is not None)
        self.resume_roll_btn.setToolTip(text or "")

    def set_diagnostics_available(self, on: bool):
        self.diagnostics_btn.setEnabled(on)

    def _control_picked(self, name: str, box: QComboBox):
        self.control_chosen.emit(name, box.currentText())
        if self.active:
            self.setFocus()                       # the arrows move the film again, not the box

    def _update_buttons(self):
        can_move = self.connected and not self.unverified and not self.moving and not self.estopped
        self.connect_btn.setEnabled(not self.connected and not self.connecting)
        self.reconnect_btn.setEnabled(self.lost and not self.connected and not self.connecting)
        self.reset_btn.setEnabled(self.connected and self.estopped)
        for b in self.jog_buttons.values():
            b.setEnabled(can_move)
        self.advance_btn.setEnabled(can_move)
        self.capture_btn.setEnabled(self.camera_ready and not self.capturing and not self.moving)
        self.stop_btn.setEnabled(self.connected and not self.estopped)
        self.estop_btn.setEnabled(self.connected)
