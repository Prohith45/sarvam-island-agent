"""Desktop data sources and compact controls for the island's idle tray."""

from ast import literal_eval
from dataclasses import dataclass
from datetime import datetime, time as clock_time, timedelta
from html import escape
import json
import math
import re
import shutil
import subprocess
from threading import Event, Thread
from time import monotonic

from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from skills import browser_actions, fast_actions


MPRIS = "org.mpris.MediaPlayer2"
PLAYER = f"{MPRIS}.Player"
OBJECT = "/org/mpris/MediaPlayer2"
FORMAT = "{{status}}||{{title}}||{{artist}}"
WEATHER_URL = (
    "https://api.open-meteo.com/v1/forecast"
    "?latitude=16.5062&longitude=80.6480&current=temperature_2m,weather_code&forecast_days=1"
)
MEDIA_METHODS = {"previous": "Previous", "play-pause": "PlayPause", "next": "Next"}
STRING = r"""(?:'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")"""


@dataclass(frozen=True)
class MediaInfo:
    status: str
    title: str
    artist: str
    player: str
    backend: str
    can_previous: bool = True
    can_next: bool = True
    can_control: bool = True

    @property
    def playing(self) -> bool:
        return self.status == "Playing"

    @property
    def source(self) -> str:
        name = self.player.removeprefix(MPRIS + ".").split(".")[0]
        return {"chromium": "Chrome", "chrome": "Chrome", "spotify": "Spotify"}.get(name, name.title())


@dataclass(frozen=True)
class Weather:
    temperature: str
    condition: str


@dataclass(frozen=True)
class HudSnapshot:
    media: MediaInfo | None = None
    deadline: str = ""
    focus_until: float = 0


def _output(*args: str, timeout: float) -> str:
    return subprocess.check_output(args, text=True, errors="replace", stderr=subprocess.DEVNULL, timeout=timeout)


def parse_playerctl(output: str, player: str) -> MediaInfo | None:
    parts = output.strip().split("||", 2)
    if len(parts) == 3 and parts[0] in {"Playing", "Paused"}:
        return MediaInfo(*parts, player, "playerctl")
    return None


def _variant_text(output: str, key: str, *, array: bool = False) -> str:
    prefix = rf"'{re.escape(key)}':\s*<"
    pattern = rf"{prefix}\[({STRING}(?:,\s*{STRING})*)\]>" if array else rf"{prefix}({STRING})>"
    if match := re.search(pattern, output):
        values = re.findall(STRING, match[1])
        try:
            return ", ".join(str(literal_eval(value)) for value in values)
        except (ValueError, SyntaxError):
            pass
    return ""


def parse_mpris(output: str, player: str) -> MediaInfo | None:
    status = _variant_text(output, "PlaybackStatus")
    if status not in {"Playing", "Paused"}:
        return None
    return MediaInfo(
        status, _variant_text(output, "xesam:title"), _variant_text(output, "xesam:artist", array=True),
        player, "gdbus", "'CanGoPrevious': <false>" not in output, "'CanGoNext': <false>" not in output,
        "'CanControl': <false>" not in output,
    )


def _dbus(player: str, method: str, *args: str, timeout: float) -> str:
    return _output("gdbus", "call", "--session", "--dest", player, "--object-path", OBJECT,
                   "--method", method, *args, timeout=timeout)


def _media_players(executable: str | None, deadline: float):
    if executable:
        names = _output(executable, "--list-all", timeout=max(.05, deadline - monotonic()))
        for name in names.splitlines():
            if monotonic() >= deadline:
                break
            try:
                reply = _output(executable, "--player", name, "metadata", "--format", FORMAT,
                                timeout=max(.05, deadline - monotonic()))
                yield parse_playerctl(reply, name)
            except (OSError, subprocess.SubprocessError):
                continue
    else:
        names = _output("gdbus", "call", "--session", "--dest", "org.freedesktop.DBus",
                        "--object-path", "/org/freedesktop/DBus", "--method",
                        "org.freedesktop.DBus.ListNames", timeout=max(.05, deadline - monotonic()))
        for name in re.findall(r"'(org\.mpris\.MediaPlayer2\.[\w.-]+)'", names):
            if monotonic() >= deadline:
                break
            try:
                reply = _dbus(name, "org.freedesktop.DBus.Properties.GetAll", PLAYER,
                              timeout=max(.05, deadline - monotonic()))
                yield parse_mpris(reply, name)
            except (OSError, subprocess.SubprocessError):
                continue


def now_playing() -> MediaInfo | None:
    deadline = monotonic() + 1.15
    playerctl = shutil.which("playerctl")
    for executable in (playerctl, None) if playerctl else (None,):
        paused = None
        try:
            for track in _media_players(executable, deadline):
                if track and track.playing:
                    return track
                if track and paused is None:
                    paused = track
        except (OSError, subprocess.SubprocessError):
            pass
        if paused or monotonic() >= deadline:
            return paused
    return None


def control_media(track: MediaInfo, action: str) -> None:
    try:
        if track.backend == "playerctl":
            _output("playerctl", "--player", track.player, action, timeout=1.5)
            return
        supported = {"previous": track.can_previous, "play-pause": True, "next": track.can_next}
        if track.can_control and supported[action]:
            _dbus(track.player, f"{PLAYER}.{MEDIA_METHODS[action]}", timeout=1.5)
            return
    except (OSError, subprocess.SubprocessError):
        pass
    if track.source == "Chrome":
        browser_actions.control_active_youtube({"play-pause": "play_pause"}.get(action, action))


def fetch_weather() -> Weather | None:
    try:
        payload = _output("curl", "--fail", "--silent", "--max-time", "2.5", WEATHER_URL, timeout=2.5)
        current = json.loads(payload)["current"]
        temperature = float(current["temperature_2m"])
        code = int(current["weather_code"])
        if not math.isfinite(temperature):
            return None
    except (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError, OverflowError):
        return None
    if code == 0:
        condition = "Clear"
    elif code in {1, 2, 3}:
        condition = "Partly cloudy" if code < 3 else "Overcast"
    elif code in {45, 48}:
        condition = "Fog"
    elif code >= 95:
        condition = "Thunderstorms"
    elif code in {71, 73, 75, 77, 85, 86}:
        condition = "Snow"
    else:
        condition = "Rain"
    return Weather(f"{temperature:.0f}°C", condition)


def _deadline_time(value: str, now: datetime) -> datetime | None:
    value = value.strip()
    try:
        stamp = datetime.fromisoformat(value)
        if len(value) == 10:
            stamp = stamp.replace(hour=23, minute=59)
        return stamp.astimezone(now.tzinfo) if stamp.tzinfo else stamp.replace(tzinfo=now.tzinfo)
    except ValueError:
        pass
    match = re.fullmatch(r"(today|tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
                         r"(?:\s+(?:at\s+)?(.+))?", value.casefold())
    if not match:
        return None
    day, time_text = match.groups()
    weekdays = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
    if day in weekdays:
        offset = (weekdays.index(day) - now.weekday()) % 7
    else:
        offset = int(day == "tomorrow")
    if time_text in {None, "noon", "midnight"}:
        due_time = {None: clock_time(23, 59), "noon": clock_time(12), "midnight": clock_time()}[time_text]
    else:
        for layout in ("%I:%M %p", "%I %p", "%H:%M"):
            try:
                due_time = datetime.strptime(time_text, layout).time()
                break
            except ValueError:
                continue
        else:
            return None
    due = datetime.combine(now.date() + timedelta(days=offset), due_time, now.tzinfo)
    return due + timedelta(days=7) if day in weekdays and due < now else due


def deadline_summary(rows: list[dict], now: datetime) -> str:
    upcoming = []
    unscheduled = []
    for row in rows:
        if row.get("done"):
            continue
        due = _deadline_time(row["when"], now)
        if due is None:
            unscheduled.append(row)
        elif due >= now:
            upcoming.append((due, row))
    if upcoming:
        next_row = min(upcoming, key=lambda entry: entry[0])[1]
    elif unscheduled:
        next_row = unscheduled[0]
    else:
        return "No upcoming deadlines"
    return f"Next · {next_row['title']} · {next_row['when']}"


def countdown(until: float, now: datetime) -> str:
    seconds = math.ceil(until - now.timestamp())
    return f"{seconds // 60:02}:{seconds % 60:02}" if seconds > 0 else ""


def _snapshot() -> HudSnapshot:
    try:
        deadline = deadline_summary(fast_actions.pending_deadlines(), datetime.now().astimezone())
    except (OSError, fast_actions.ActionError):
        deadline = ""
    return HudSnapshot(now_playing(), deadline, fast_actions.focus_ends_at())


class IslandWorker(QObject):
    snapshot = pyqtSignal(object)
    weather = pyqtSignal(object)
    finished = pyqtSignal(str, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._closed = Event()
        self._pending: set[str] = set()
        self._media_timer = QTimer(self, interval=1500)
        self._weather_timer = QTimer(self, interval=15 * 60 * 1000)
        self._media_timer.timeout.connect(self.refresh)
        self._weather_timer.timeout.connect(self._refresh_weather)
        self.finished.connect(self._deliver)

    def start(self) -> None:
        self._media_timer.start()
        self._weather_timer.start()
        self.refresh()
        self._refresh_weather()

    def close(self) -> None:
        self._closed.set()
        self._media_timer.stop()
        self._weather_timer.stop()

    def _run(self, key, action) -> bool:
        if self._closed.is_set() or key in self._pending:
            return False
        self._pending.add(key)

        def work():
            try:
                result = action()
            except (OSError, ValueError, subprocess.SubprocessError,
                    browser_actions.BrowserActionError, fast_actions.ActionError):
                result = None
            if not self._closed.is_set():
                try:
                    self.finished.emit(key, result)
                except RuntimeError:
                    pass  # Qt may already have released this object on shutdown.

        Thread(target=work, name=f"island-{key}", daemon=True).start()
        return True

    def _deliver(self, key, result) -> None:
        self._pending.discard(key)
        if self._closed.is_set():
            return
        if key == "media":
            self.snapshot.emit(result or HudSnapshot())
        elif key == "weather":
            self.weather.emit(result)
        else:
            self.refresh()

    def refresh(self) -> None:
        self._run("media", _snapshot)

    def _refresh_weather(self) -> None:
        self._run("weather", fetch_weather)

    def launch(self, name: str) -> bool:
        actions = {
            "Chrome": browser_actions.focus_chrome,
            "YouTube": lambda: browser_actions.launch_chrome(fast_actions.WEB_APP_URLS["youtube"]),
            "Gmail": lambda: browser_actions.launch_chrome(fast_actions.WEB_APP_URLS["gmail"]),
            "Focus": fast_actions.toggle_focus_session,
        }
        return self._run("launch", actions[name])

    def media_action(self, track: MediaInfo, action: str) -> None:
        self._run("transport", lambda: control_media(track, action))


class _ElidedLabel(QLabel):
    def __init__(self, name: str):
        super().__init__()
        self._full_text = ""
        self.setObjectName(name)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def set_content(self, text: str) -> None:
        self._full_text = text
        self.setToolTip(escape(text))
        self.setText(self.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, self.width()))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.set_content(self._full_text)


class IslandTray(QWidget):
    launch_requested = pyqtSignal(str)
    speak_requested = pyqtSignal()
    media_requested = pyqtSignal(str)

    def __init__(self, parent):
        super().__init__(parent)
        self.setStyleSheet("""
            QLabel { color: #DDEBEA; background: transparent; }
            QLabel#track { font-size: 14px; font-weight: 600; }
            QLabel#secondary { color: #91A8A7; font-size: 11px; }
            QLabel#today { font-size: 12px; font-weight: 600; }
            QLabel#schedule { color: #A7DFC9; font-size: 11px; }
            QWidget#strip { background: rgba(34, 48, 51, 155); border-radius: 12px; }
            QPushButton { color: #DDEBEA; background: #233537; border: 1px solid #344D4E;
                          border-radius: 10px; padding: 4px 6px; font-size: 11px; }
            QPushButton:hover { background: #355658; }
            QPushButton:disabled { color: #6F8787; background: transparent; }
            QPushButton#speak { color: #122826; background: #97DDCE; border-color: #97DDCE; font-weight: 600; }
            QPushButton#speak:hover { background: #BBF0E4; }
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        media = QWidget()
        media.setObjectName("strip")
        bar = QHBoxLayout(media)
        bar.setContentsMargins(11, 7, 8, 7)
        bar.setSpacing(4)
        details = QVBoxLayout()
        details.setSpacing(1)
        self.track = _ElidedLabel("track")
        self.artist = _ElidedLabel("secondary")
        details.addWidget(self.track)
        details.addWidget(self.artist)
        bar.addLayout(details, 1)
        self.transport = {}
        for name, symbol, accessible in (("previous", "⏮", "Previous track"),
                                          ("play-pause", "▶", "Play or pause"),
                                          ("next", "⏭", "Next track")):
            button = self._button(symbol, accessible)
            button.setFixedWidth(32)
            button.clicked.connect(lambda _checked=False, action=name: self.media_requested.emit(action))
            bar.addWidget(button)
            self.transport[name] = button
        layout.addWidget(media)

        today = QWidget()
        today.setObjectName("strip")
        today_layout = QVBoxLayout(today)
        today_layout.setContentsMargins(11, 7, 11, 7)
        today_layout.setSpacing(2)
        self.today = _ElidedLabel("today")
        self.weather = _ElidedLabel("secondary")
        self.schedule = _ElidedLabel("schedule")
        for label in (self.today, self.weather, self.schedule):
            today_layout.addWidget(label)
        layout.addWidget(today)

        launchers = QHBoxLayout()
        launchers.setSpacing(5)
        self.focus = None
        for name, caption in (("Chrome", "Chrome"), ("YouTube", "YouTube"), ("Gmail", "Gmail"),
                              ("Focus", "Focus 25m"), ("Speak", "🎙 Speak")):
            button = self._button(caption, caption)
            if name == "Speak":
                button.setObjectName("speak")
                button.clicked.connect(self.speak_requested.emit)
            else:
                button.clicked.connect(lambda _checked=False, target=name: self.launch_requested.emit(target))
            if name == "Focus":
                self.focus = button
            launchers.addWidget(button, 1)
        layout.addLayout(launchers)
        layout.addStretch()

    def _button(self, caption: str, accessible: str) -> QPushButton:
        button = QPushButton(caption)
        button.setAccessibleName(accessible)
        button.setToolTip(accessible)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFixedHeight(27)
        return button

    def refresh(self, snapshot: HudSnapshot, weather: Weather | None, now: datetime) -> None:
        track = snapshot.media
        timer = countdown(snapshot.focus_until, now)
        self.track.set_content((track.title or track.source) if track else "Nothing playing")
        self.artist.set_content(" · ".join(filter(None, (track.artist, track.source))) if track else "")
        self.artist.setVisible(bool(track))
        for button in self.transport.values():
            button.setEnabled(track is not None)
        self.transport["play-pause"].setText("‖" if track and track.playing else "▶")
        self.today.set_content(now.strftime("%A, %-d %b · %-I:%M %p"))
        self.weather.setVisible(weather is not None)
        self.weather.set_content(f"{weather.temperature} · {weather.condition} · Vijayawada" if weather else "")
        self.schedule.set_content(f"Focus · {timer} remaining" if timer else snapshot.deadline)
        self.schedule.setVisible(bool(timer or snapshot.deadline))
        self.focus.setText("End focus" if timer else "Focus 25m")
