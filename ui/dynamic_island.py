"""Frameless PyQt6 overlay for the five voice-agent states."""

from collections import deque
from datetime import datetime
from math import sin
import os
from time import monotonic

from PyQt6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, QRect, QRectF, QPointF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QIcon, QKeySequence, QMouseEvent, QPainter, QPen, QPixmap, QShortcut
from PyQt6.QtWidgets import QApplication, QMenu, QPushButton, QWidget


from ui.island_widgets import HudSnapshot, IslandTray, Weather, countdown


LANGUAGES = {
    "auto": "Automatic · Code-mix",
    "en-IN": "English", "hi-IN": "Hindi", "te-IN": "Telugu", "ta-IN": "Tamil",
    "kn-IN": "Kannada", "ml-IN": "Malayalam", "bn-IN": "Bengali", "mr-IN": "Marathi",
    "gu-IN": "Gujarati", "pa-IN": "Punjabi", "od-IN": "Odia",
}

SIZES = {
    "IDLE": (338, 36),
    "TRAY": (398, 206),
    "NOTICE": (255, 36),
    "LISTENING": (420, 96),
    "THINKING": (420, 108),
    "EXECUTING": (420, 108),
    "SPEAKING": (420, 122),
}


def _microphone_icon() -> QIcon:
    canvas = QPixmap(36, 36)
    canvas.setDevicePixelRatio(2)
    canvas.fill(Qt.GlobalColor.transparent)
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor("#A9EFE3"), 1.5, cap=Qt.PenCapStyle.RoundCap))
    painter.drawRoundedRect(QRectF(6, 2, 6, 9), 3, 3)
    painter.drawArc(QRectF(3.5, 4.5, 11, 9), 180 * 16, 180 * 16)
    painter.drawLine(QPointF(9, 13.5), QPointF(9, 16))
    painter.drawLine(QPointF(6.5, 16), QPointF(11.5, 16))
    painter.end()
    return QIcon(canvas)


class DynamicIsland(QWidget):
    listen_requested = pyqtSignal()
    language_changed = pyqtSignal(str)
    quit_requested = pyqtSignal()
    stop_requested = pyqtSignal()
    expanded_changed = pyqtSignal(bool)
    launch_requested = pyqtSignal(str)
    media_requested = pyqtSignal(str)


    def __init__(self, language: str):
        super().__init__(flags=(
            Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus
        ))
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setWindowTitle("Sarvam Island")
        self.setAccessibleName("Sarvam Island. Open the tray, use the microphone, or right-click for language.")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.language = language
        self.detected_language = None
        self.state = "IDLE"
        self.caption = ""
        self.detail = ""
        self._levels = deque([0.0] * 26, maxlen=26)
        self._started = monotonic()
        self._screen = None
        self.expanded = False
        self.hud = HudSnapshot()
        self.weather: Weather | None = None
        self._now = datetime.now().astimezone()
        self.tray = IslandTray(self)
        self.tray.launch_requested.connect(self.launch_requested.emit)
        self.tray.media_requested.connect(self.media_requested.emit)
        self.tray.speak_requested.connect(self.listen_requested.emit)
        self.tray.hide()
        self.chevron = QPushButton("⌄", self)
        self.chevron.setToolTip("Expand tray")
        self.chevron.setAccessibleName("Expand tray")
        self.chevron.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.chevron.setFixedSize(25, 24)
        self.chevron.setStyleSheet("""
            QPushButton { color: #8FAEAA; background: transparent; border: 0; font-size: 17px; }
            QPushButton:hover { color: #C9F3E8; background: #213334; border-radius: 8px; }
        """)
        self.chevron.clicked.connect(self.toggle_tray)

        self.mic_button = QPushButton(_microphone_icon(), "", self)
        self.mic_button.setAccessibleName("Start or send voice recording")
        self.mic_button.setToolTip("Start listening (Alt+Space)")
        self.mic_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.mic_button.setFixedSize(27, 24)
        self.mic_button.move(9, 6)
        self.mic_button.setStyleSheet("""
            QPushButton { background: #17302E; border: 1px solid #32524F; border-radius: 9px; }
            QPushButton:hover, QPushButton:pressed { background: #274742; }
        """)
        self.mic_button.clicked.connect(self.listen_requested.emit)
        self.stop_button = QPushButton("■", self)
        self.stop_button.setAccessibleName("Stop active turn")
        self.stop_button.setToolTip("Stop active turn (Esc)")
        self.stop_button.setFixedSize(25, 22)
        self.stop_button.setStyleSheet("""
            QPushButton { color: #F6AAAA; background: #271B1D; border: 1px solid #55343A; border-radius: 8px; }
            QPushButton:hover, QPushButton:focus { background: #4B272E; }
        """)
        self.stop_button.clicked.connect(self.stop_requested.emit)
        self.stop_button.hide()
        self.escape = QShortcut(QKeySequence("Escape"), self)
        self.escape.activated.connect(self.handle_escape)
        self.escape.setEnabled(False)

        self._animation = QPropertyAnimation(self, b"geometry", self)
        self._animation.setDuration(240)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._timer = QTimer(self, interval=40)
        self._timer.timeout.connect(self.update)
        self._timer.start()
        self._clock = QTimer(self, interval=1000)
        self._clock.timeout.connect(self._update_clock)
        self._clock.start()
        QApplication.instance().primaryScreenChanged.connect(self._use_screen)
        self._use_screen(QApplication.primaryScreen())

    def _use_screen(self, screen) -> None:
        if self._screen is not None:
            try:
                self._screen.availableGeometryChanged.disconnect(self._anchor)
            except (TypeError, RuntimeError):
                pass
        self._screen = screen
        if screen is not None:
            screen.availableGeometryChanged.connect(self._anchor)
        self._anchor()

    def _geometry(self) -> QRect:
        area = self._screen.availableGeometry() if self._screen else QRect(0, 0, 800, 600)
        width, height = SIZES["TRAY" if self.expanded else self.state]
        width = min(width, area.width() - 16)
        y = area.y() + 8
        if (self._screen and os.environ.get("XDG_SESSION_TYPE") == "wayland"
                and "gnome" in os.environ.get("XDG_CURRENT_DESKTOP", "").lower()):
            # GNOME may advertise the entire XWayland screen as the work area.
            y = max(y, self._screen.geometry().y() + 36)
        return QRect(area.x() + (area.width() - width) // 2, y, width, height)

    def _anchor(self, *_args) -> None:
        self._animation.stop()
        self.setGeometry(self._geometry())

    def _animate_geometry(self) -> None:
        self._animation.stop()
        self._animation.setStartValue(self.geometry())
        self._animation.setEndValue(self._geometry())
        self._animation.start()

    def show_state(self, state: str, caption: str = "", detail: str = "") -> None:
        changed = state != self.state
        self.state, self.caption, self.detail = state, caption, detail
        if changed:
            self._started = monotonic()
            if state == "LISTENING":
                self._levels.extend([0.0] * self._levels.maxlen)
            if self.expanded:
                self.set_expanded(False)
            else:
                self._animate_geometry()
        self.chevron.setVisible(state == "IDLE")
        self.stop_button.setVisible(state not in {"IDLE", "NOTICE"})
        self.mic_button.setVisible(state in {"IDLE", "LISTENING"})
        self.mic_button.setToolTip(
            "Finish and send recording (Alt+Space)" if state == "LISTENING" else "Start listening (Alt+Space)"
        )
        self.escape.setEnabled(self.expanded or state not in {"IDLE", "NOTICE"})
        self._place_controls()
        self.update()

    def show_notice(self, caption: str, detail: str) -> None:
        self.setToolTip(detail)
        self.show_state("NOTICE", caption)

    def toggle_tray(self) -> None:
        self.set_expanded(not self.expanded)

    def set_expanded(self, expanded: bool) -> None:
        expanded = expanded and self.state == "IDLE"
        if expanded == self.expanded:
            return
        self.expanded = expanded
        self.tray.setVisible(expanded)
        label = "Collapse tray" if expanded else "Expand tray"
        self.chevron.setText("⌃" if expanded else "⌄")
        self.chevron.setToolTip(label)
        self.chevron.setAccessibleName(label)
        self.escape.setEnabled(expanded or self.state not in {"IDLE", "NOTICE"})
        self._update_clock()
        self._animate_geometry()
        self.expanded_changed.emit(expanded)

    def handle_escape(self) -> None:
        if self.expanded:
            self.set_expanded(False)
        elif self.state not in {"IDLE", "NOTICE"}:
            self.stop_requested.emit()

    def update_hud(self, data: HudSnapshot) -> None:
        self.hud = data
        self._update_clock()

    def update_weather(self, weather: Weather | None) -> None:
        self.weather = weather
        self._update_clock()

    def _update_clock(self) -> None:
        self._now = datetime.now().astimezone()
        if self.expanded:
            self.tray.refresh(self.hud, self.weather, self._now)
        self.update()

    def _place_controls(self) -> None:
        self.stop_button.move(self._badge()[0].x() - 32, 7)
        self.chevron.move(self.width() - 31, 6)
        self.tray.setGeometry(12, 41, max(0, self.width() - 24), max(0, self.height() - 52))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._place_controls()

    def add_mic_level(self, rms: float) -> None:
        self._levels.append(min(1, rms * 9))

    def set_detected_language(self, language: str) -> None:
        self.detected_language = language
        self._place_controls()
        self.update()

    def _badge(self) -> tuple[QRect, str]:
        if self.language != "auto":
            label = self.language[:2].upper()
        elif self.detected_language in LANGUAGES and self.detected_language != "auto":
            label = f"{self.detected_language[:2].upper()} · AUTO"
        else:
            label = "AUTO"
        width = 72 if "·" in label else 48
        inset = 38 if self.state == "IDLE" else 12
        return QRect(self.width() - width - inset, 8, width, 20), label

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        elapsed = monotonic() - self._started
        bounds = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        radius = min(24, bounds.height() / 2)
        painter.setPen(QPen(QColor("#293339"), 1.4))
        painter.setBrush(QColor(16, 26, 29, 248) if self.expanded else QColor("#0B0B0D"))
        painter.drawRoundedRect(bounds, radius, radius)

        badge, label = self._badge()
        painter.setPen(QPen(QColor("#263338"), 1))
        painter.setBrush(QColor("#151C1F"))
        painter.drawRoundedRect(badge, 9, 9)
        painter.setFont(QFont("Sans Serif", 8, QFont.Weight.DemiBold))
        painter.setPen(QColor("#B4D4D3"))
        painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, label)

        color = QColor("#80E9D2")
        if self.state in {"IDLE", "NOTICE"}:
            painter.setPen(QColor("#F6C58B" if self.state == "NOTICE" else "#E5EEEF"))
            painter.setFont(QFont("Sans Serif", 10, QFont.Weight.DemiBold))
            text = self.caption
            left = 15 if self.state == "NOTICE" else 43
            if not text:
                track = self.hud.media
                if self.expanded:
                    text = "Sarvam Island"
                elif track and track.playing:
                    painter.setPen(QColor(104, 225, 196, 180 + round(65 * (1 + sin(elapsed * 4)) / 2)))
                    painter.drawText(QRect(43, 8, 15, 20), Qt.AlignmentFlag.AlignVCenter, "♪")
                    painter.setPen(QColor("#E5EEEF"))
                    left = 61
                    text = track.title or track.source
                elif timer := countdown(self.hud.focus_until, self._now):
                    text = f"Focus · {timer}"
                else:
                    text = self._now.strftime("%-I:%M %p · %a %-d %b")
                    if self.weather:
                        text += f" · {self.weather.temperature}"
            area = QRect(left, 8, max(0, badge.x() - left - 4), 20)
            painter.drawText(area, Qt.AlignmentFlag.AlignVCenter,
                             painter.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, area.width()))
            return

        painter.setPen(color)
        painter.setFont(QFont("Sans Serif", 10, QFont.Weight.DemiBold))
        caption = self.caption
        if self.state == "THINKING":
            caption = caption.rstrip(".…") + "." * (1 + int(elapsed * 3) % 3)
        start = 43 if self.state == "LISTENING" else 18
        area = QRect(start, 8, max(0, badge.x() - 39 - start), 22)
        painter.drawText(area, Qt.AlignmentFlag.AlignVCenter,
                         painter.fontMetrics().elidedText(caption, Qt.TextElideMode.ElideRight, area.width()))

        if self.detail:
            painter.setPen(QColor("#F1F4F4"))
            painter.setFont(QFont("Sans Serif", 11))
            painter.drawText(QRect(18, 35, self.width() - 36, 61),
                             int(Qt.TextFlag.TextWordWrap), self.detail)
        if self.state == "LISTENING":
            self._wave(painter, self._levels, self.height() - 31, 35)
        elif self.state == "SPEAKING":
            wave = [0.17 + 0.56 * abs(sin(elapsed * 8 - i * 0.64)) for i in range(26)]
            self._wave(painter, wave, self.height() - 15, 14)

    def _wave(self, painter: QPainter, levels, y: int, height: int) -> None:
        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#6BD4C1"))
        step = (self.width() - 44) / len(levels)
        for i, level in enumerate(levels):
            bar_height = max(3, height * level)
            painter.drawRoundedRect(QRectF(22 + i * step, y - bar_height / 2, 4, bar_height), 2, 2)
        painter.restore()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        in_badge = self._badge()[0].contains(event.position().toPoint())
        if event.button() == Qt.MouseButton.RightButton or (
            event.button() == Qt.MouseButton.LeftButton and in_badge
        ):
            self._show_menu()
        elif event.button() == Qt.MouseButton.LeftButton:
            if self.state == "IDLE":
                self.toggle_tray()
            elif self.state == "LISTENING":
                self.listen_requested.emit()

    def _show_menu(self) -> None:
        menu = QMenu(self)
        menu.setStyleSheet("""
            QMenu { background: #141618; color: #F0F4F4; border: 1px solid #334247;
                    border-radius: 8px; padding: 5px; }
            QMenu::item { padding: 6px 20px 6px 12px; }
            QMenu::item:selected { background: #233C3A; border-radius: 4px; }
        """)
        for code, name in LANGUAGES.items():
            action = menu.addAction(name)
            action.setData(code)
            action.setCheckable(True)
            action.setChecked(code == self.language)
        menu.addSeparator()
        quit_action = menu.addAction("Quit Sarvam Island")
        chosen = menu.exec(self.mapToGlobal(QPoint(self.width() - 130, self.height())))
        if chosen == quit_action:
            self.quit_requested.emit()
        elif chosen is not None and chosen.data() in LANGUAGES:
            self.language = chosen.data()
            self.language_changed.emit(self.language)
            self.update()
