from datetime import datetime, timezone
from pathlib import Path
import subprocess

import pytest
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtTest import QSignalSpy, QTest
from PyQt6.QtWidgets import QApplication

from skills import fast_actions
from ui import island_widgets as hud
from ui.dynamic_island import DynamicIsland


def test_playerctl_parser():
    data = hud.parse_playerctl("Playing||Late night||An Artist\n", "spotify")
    assert data.playing and data.source == "Spotify"
    assert data.title == "Late night" and data.artist == "An Artist"
    assert hud.parse_playerctl("Stopped||||", "spotify") is None


def test_gdbus_mpris_metadata(monkeypatch):
    monkeypatch.setattr(hud.shutil, "which", lambda _name: None)

    def output(*args, timeout):
        assert 0 < timeout <= 1.15
        if args[-1] == "org.freedesktop.DBus.ListNames":
            return "(['org.freedesktop.DBus', 'org.mpris.MediaPlayer2.chromium.instance22'],)"
        assert args[-2:] == ("org.freedesktop.DBus.Properties.GetAll", hud.PLAYER)
        return ("({'PlaybackStatus': <'Playing'>, 'Metadata': <{'xesam:title': <\"Maya's Demo\">, "
                "'xesam:artist': <['Ada', 'Arun']>}>, 'CanGoPrevious': <false>},)")

    monkeypatch.setattr(hud, "_output", output)
    track = hud.now_playing()
    assert (track.title, track.artist, track.source, track.can_previous) == ("Maya's Demo", "Ada, Arun", "Chrome", False)


def test_media_controls_target_the_discovered_player(monkeypatch):
    calls = []
    monkeypatch.setattr(hud, "_output", lambda *args, **kwargs: calls.append(args))
    track = hud.MediaInfo("Paused", "Title", "", "org.mpris.MediaPlayer2.spotify", "gdbus")
    hud.control_media(track, "play-pause")
    assert calls[0][-1] == "org.mpris.MediaPlayer2.Player.PlayPause"
    assert track.player in calls[0]


def test_unavailable_chrome_transport_falls_back_to_cdp(monkeypatch):
    calls = []
    monkeypatch.setattr(hud.browser_actions, "control_active_youtube", calls.append)
    track = hud.MediaInfo("Playing", "Title", "", "org.mpris.MediaPlayer2.chromium",
                          "gdbus", can_previous=False)
    hud.control_media(track, "previous")
    assert calls == ["previous"]


def test_weather_offline_is_hidden(monkeypatch):
    def timeout(*_args, **kwargs):
        assert kwargs["timeout"] == 2.5
        raise subprocess.TimeoutExpired("curl", 2.5)
    monkeypatch.setattr(hud, "_output", timeout)
    assert hud.fetch_weather() is None


def test_weather_formats_current_conditions(monkeypatch):
    monkeypatch.setattr(hud, "_output", lambda *_a, **_kw: '{"current":{"temperature_2m":24.3,"weather_code":2}}')
    assert hud.fetch_weather() == hud.Weather("24°C", "Partly cloudy")


def test_next_deadline_skips_past_and_completed_entries():
    now = datetime(2026, 12, 29, 9, tzinfo=timezone.utc)
    rows = [
        {"title": "Friday plan", "when": "Friday at noon", "done": False},
        {"title": "Completed", "when": "today at 10 AM", "done": True},
        {"title": "Past", "when": "2026-12-20T17:00:00Z", "done": False},
        {"title": "Slides", "when": "tomorrow at 10 AM", "done": False},
    ]
    assert hud.deadline_summary(rows, now) == "Next · Slides · tomorrow at 10 AM"
    assert hud.deadline_summary(rows[1:3], now) == "No upcoming deadlines"


def test_focus_toggle_shares_the_productivity_store(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    actions = []
    monkeypatch.setattr(fast_actions, "_start_timer", lambda *args: actions.append(args))
    monkeypatch.setattr(fast_actions, "_set_dnd", lambda enabled: "Do Not Disturb on." if enabled else "Restored.")
    monkeypatch.setattr(fast_actions.subprocess, "check_output", lambda *_a, **_kw: "true")
    fast_actions.focus_session()
    assert fast_actions.focus_ends_at() > 0 and actions[0][:2] == (25, "Focus session")
    assert fast_actions.toggle_focus_session() == "Focus session ended."
    assert fast_actions.focus_ends_at() == 0


@pytest.fixture
def qt(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    yield app


def test_pill_tray_click_escape_and_voice_priority(qt):
    pill = DynamicIsland("auto")
    pill.show()
    voice = QSignalSpy(pill.listen_requested)
    stop = QSignalSpy(pill.stop_requested)
    try:
        QTest.mouseClick(pill, Qt.MouseButton.LeftButton, pos=QPoint(110, 17))
        assert pill.expanded and pill.tray.isVisible()
        assert not voice
        pill.handle_escape()
        assert not pill.expanded and not pill.tray.isVisible()
        QTest.mouseClick(pill.chevron, Qt.MouseButton.LeftButton)
        assert pill.expanded
        QTest.mouseClick(pill.mic_button, Qt.MouseButton.LeftButton)
        assert len(voice) == 1
        pill.show_state("LISTENING", "Listening…")
        assert not pill.expanded and not pill.tray.isVisible()
        assert pill.mic_button.isVisible() and pill.stop_button.isVisible()
        pill.handle_escape()
        assert len(stop) == 1
        pill.show_notice("Didn't catch that", "")
        pill.toggle_tray()
        assert not pill.expanded
        pill.show_state("IDLE")
        assert pill.mic_button.isVisible() and pill.chevron.isVisible()
    finally:
        pill.close()
