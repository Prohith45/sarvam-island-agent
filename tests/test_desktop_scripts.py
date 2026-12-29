from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from core import agent_bridge
from skills import desktop_scripts as scripts


@pytest.fixture
def cli(monkeypatch):
    calls, launched, responses = [], [], {}
    monkeypatch.setattr(scripts.sys, "platform", "linux")
    monkeypatch.setattr(scripts.shutil, "which", lambda name: f"/usr/bin/{name}")

    def run(argv, *, shell, **options):
        assert isinstance(argv, list) and shell is False
        assert options["stderr"] == subprocess.DEVNULL
        calls.append((Path(argv[0]).name, *argv[1:]))
        reply = responses.get(calls[-1], (0, ""))
        if callable(reply):
            reply = reply(argv)
        code, stdout = reply
        return SimpleNamespace(returncode=code, stdout=stdout)

    def popen(argv, *, shell, **options):
        assert isinstance(argv, list) and shell is False
        launched.append((Path(argv[0]).name, *argv[1:]))

    monkeypatch.setattr(scripts.subprocess, "run", run)
    monkeypatch.setattr(scripts.subprocess, "Popen", popen)
    return SimpleNamespace(calls=calls, launched=launched, responses=responses)


@pytest.mark.parametrize(("prompt", "args", "reply"), [
    ("dark mode", ("desktop.interface", "color-scheme", "prefer-dark"), "Dark mode enabled."),
    ("light mode", ("desktop.interface", "color-scheme", "default"), "Light mode enabled."),
    ("turn on night light", ("settings-daemon.plugins.color", "night-light-enabled", "true"), "Night Light enabled."),
    ("night light off", ("settings-daemon.plugins.color", "night-light-enabled", "false"), "Night Light disabled."),
    ("do not disturb on", ("desktop.notifications", "show-banners", "false"), "Do Not Disturb enabled."),
    ("disable do not disturb", ("desktop.notifications", "show-banners", "true"), "Do Not Disturb disabled."),
])
def test_gnome_settings_are_shell_free(cli, prompt, args, reply):
    schema, key, value = args
    assert scripts.try_handle_desktop_script(prompt) == reply
    assert cli.calls == [("gsettings", "set", f"org.gnome.{schema}", key, value)]


def test_bluetooth_power_status_and_rfkill_fallback(cli):
    cli.responses[("bluetoothctl", "show")] = (0, "Controller fixture\n Powered: yes")
    cli.responses[("bluetoothctl", "power", "off")] = (1, "")
    assert scripts.try_handle_desktop_script("bluetooth on") == "Bluetooth turned on."
    assert scripts.try_handle_desktop_script("bluetooth status") == "Bluetooth is on."
    assert scripts.try_handle_desktop_script("bluetooth off") == "Bluetooth was blocked."
    assert cli.calls == [
        ("bluetoothctl", "power", "on"), ("bluetoothctl", "show"),
        ("bluetoothctl", "power", "off"), ("rfkill", "block", "bluetooth"),
    ]


@pytest.mark.parametrize(("prompt", "expected"), [
    ("airplane mode on", ("nmcli", "radio", "all", "off")),
    ("turn off airplane mode", ("nmcli", "radio", "all", "on")),
    ("mute microphone", ("wpctl", "set-mute", "@DEFAULT_AUDIO_SOURCE@", "1")),
    ("unmute mic", ("wpctl", "set-mute", "@DEFAULT_AUDIO_SOURCE@", "0")),
    ("mic toggle", ("wpctl", "set-mute", "@DEFAULT_AUDIO_SOURCE@", "toggle")),
    ("power saver", ("powerprofilesctl", "set", "power-saver")),
    ("set power profile to balanced", ("powerprofilesctl", "set", "balanced")),
    ("switch to performance", ("powerprofilesctl", "set", "performance")),
])
def test_native_controls_use_fixed_arguments(cli, prompt, expected):
    assert scripts.try_handle_desktop_script(prompt).endswith(".")
    assert cli.calls == [expected]


def test_power_status_gpu_and_audio_queries(cli):
    cli.responses[("powerprofilesctl", "get")] = (0, "balanced")
    gpu = ("nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu", "--format=csv,noheader")
    cli.responses[gpu] = (0, "NVIDIA Fixture, 18 %, 124 MiB, 512 MiB, 45")
    cli.responses[("wpctl", "inspect", "@DEFAULT_AUDIO_SINK@")] = (0, '  node.description = "USB Headphones"')
    assert scripts.try_handle_desktop_script("power profile status") == "The power profile is balanced."
    assert "45 degrees Celsius" in scripts.try_handle_desktop_script("GPU status")
    assert scripts.try_handle_desktop_script("active audio sink") == "The active audio output is USB Headphones."
    cli.responses[gpu] = (1, "")
    assert scripts.try_handle_desktop_script("VRAM") == "NVIDIA GPU readings are unavailable."


def test_active_window_screenshot_creates_named_png(cli, monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    original = scripts.subprocess.run

    def run(argv, **options):
        if Path(argv[0]).name == "gnome-screenshot":
            Path(argv[-1]).write_bytes(b"fixture png")
        return original(argv, **options)

    monkeypatch.setattr(scripts.subprocess, "run", run)
    assert scripts.try_handle_desktop_script("screenshot active window") == "Screenshot saved in Pictures, under Screenshots."
    target, = (tmp_path / "Pictures" / "Screenshots").glob("sarvam_island_*.png")
    assert cli.calls == [("gnome-screenshot", "-w", "-f", str(target))]


def test_screenshot_uses_mss_when_screenshot_binaries_are_missing(cli, monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(scripts.shutil, "which", lambda _: None)

    class Capture:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def shot(self, *, mon, output):
            assert mon == -1
            Path(output).write_bytes(b"fixture png")

    monkeypatch.setattr("mss.MSS", Capture)
    assert scripts.try_handle_desktop_script("screenshot") == "Screenshot saved in Pictures, under Screenshots."
    assert scripts.try_handle_desktop_script("active window screenshot") == "Screenshot capture is unavailable for this desktop."
    assert not cli.calls


def test_folder_uses_xdg_user_directory_with_spaces(cli, monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    folder = tmp_path / "My Downloads"
    folder.mkdir()
    cli.responses[("xdg-user-dir", "DOWNLOAD")] = (0, str(folder))
    assert scripts.try_handle_desktop_script("open downloads") == "Opening your downloads folder."
    assert cli.launched == [("xdg-open", str(folder))]


def test_wayland_window_message_and_clipboard_metadata_only(cli, monkeypatch, caplog):
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    assert "Wayland" in scripts.try_handle_desktop_script("maximize window")
    assert not cli.calls
    cli.responses[("wl-paste", "--list-types")] = (0, "text/plain\nfixture-private-metadata")
    assert scripts.try_handle_desktop_script("clipboard status") == "The clipboard has content."
    assert scripts.try_handle_desktop_script("clear clipboard") == "Clipboard cleared."
    assert cli.calls == [("wl-paste", "--list-types"), ("wl-copy", "--clear")]
    assert "fixture-private-metadata" not in caplog.text


@pytest.mark.parametrize(("prompt", "reply"), [
    ("calculate 245 * 18", "The answer is 4410."),
    ("calculate (3 + 7) / 2", "The answer is 5."),
    ("convert 30 C to F", "That is 86 degrees Fahrenheit."),
    ("10 km to miles", "That is 6.213711922 miles."),
    ("convert 2 GB to MB", "That is 2000 megabytes."),
    ("random number between 7 and 7", "The random number is 7."),
])
def test_local_utilities(cli, prompt, reply):
    assert scripts.try_handle_desktop_script(prompt) == reply
    assert not cli.calls and not cli.launched


def test_stopwatch_tracks_elapsed_time(monkeypatch):
    monkeypatch.setattr(scripts, "_started", None)
    monkeypatch.setattr(scripts, "_elapsed", 0)
    assert scripts.try_handle_desktop_script("start a stopwatch") == "Stopwatch is running."
    assert scripts.try_handle_desktop_script("stop stopwatch").startswith("Stopwatch stopped at ")
    assert scripts.try_handle_desktop_script("reset stopwatch") == "Stopwatch reset."


def test_discovery_prefers_registered_ids_and_finds_uncommon_flatpak_and_snap_apps(cli, monkeypatch, tmp_path):
    user = tmp_path / ".local/share/applications"
    system = tmp_path / "usr/share/applications"
    flatpak = tmp_path / "var/lib/flatpak/exports/share/applications"
    snap = tmp_path / "var/lib/snapd/desktop/applications"
    for directory in (user, system, flatpak, snap):
        directory.mkdir(parents=True)
    for directory, desktop_id, label in [
        (system, "org.gnome.Nautilus.desktop", "Files"),
        (user, "com.mitchellh.ghostty.desktop", "Ghostty"),
        (flatpak, "org.kicad.kicad.desktop", "KiCad"),
        (snap, "postman_postman.desktop", "Postman"),
        (snap, "custom_custom.desktop", "Uncommon Drawing Tool"),
    ]:
        (directory / desktop_id).write_text(f"[Desktop Entry]\nType=Application\nName={label}\nExec=/fixture %F\n")
    monkeypatch.setattr(scripts, "_app_paths", lambda: (user, system, flatpak, snap))
    assert scripts.try_handle_desktop_script("open file manager") == "Opening Files."
    assert scripts.try_handle_desktop_script("launch ghosty") == "Opening Ghostty."
    assert scripts.try_handle_desktop_script("open KiCad") == "Opening KiCad."
    assert scripts.try_handle_desktop_script("open Postman") == "Opening Postman."
    assert scripts.try_handle_desktop_script("open uncommon drawing tool") == "Opening Uncommon Drawing Tool."
    assert cli.launched == [
        ("gtk-launch", "--", "org.gnome.Nautilus.desktop"),
        ("gtk-launch", "--", "com.mitchellh.ghostty.desktop"),
        ("flatpak", "run", "org.kicad.kicad"),
        ("gtk-launch", "--", "postman_postman.desktop"),
        ("gtk-launch", "--", "custom_custom.desktop"),
    ]


def test_discovery_defaults_cover_all_requested_locations():
    paths = scripts._app_paths()
    assert {
        Path.home() / ".local/share/applications", Path("/usr/share/applications"),
        Path("/var/lib/flatpak/exports/share/applications"), Path("/var/lib/snapd/desktop/applications"),
    }.issubset(paths)


def test_unavailable_specialized_app_gets_local_reply_without_spawning(cli, monkeypatch):
    monkeypatch.setattr(scripts, "_app_paths", lambda: ())
    monkeypatch.setattr(scripts.shutil, "which", lambda _: None)
    assert scripts.try_handle_desktop_script("open LTspice") == "LTspice is not installed on this PC."
    assert not cli.calls and not cli.launched


@pytest.mark.parametrize(("site", "host", "key"), [
    ("github", "github.com", "q"),
    ("wikipedia", "en.wikipedia.org", "search"),
    ("amazon", "www.amazon.com", "k"),
    ("maps", "www.google.com", "query"),
])
def test_site_search_urls_encode_queries(cli, site, host, key):
    query = "USB-C & విజయవాడ"
    assert scripts.try_handle_desktop_script(f"search {site} for {query}").endswith("search results.")
    launcher, url = cli.launched[0]
    parts = urlsplit(url)
    assert launcher == "xdg-open" and parts.hostname == host
    assert parse_qs(parts.query)[key] == [query]
    assert "%26" in url


def test_website_shortcut_uses_xdg_open(cli):
    assert scripts.try_handle_desktop_script("open gmail") == "Opening Gmail."
    assert cli.launched == [("xdg-open", "https://mail.google.com/")]


@pytest.mark.parametrize("prompt", ["empty trash", "shutdown", "delete notes", "reboot", "sleep", "format the disk", "kill Firefox"])
def test_destructive_or_power_commands_are_not_consumed(cli, prompt):
    assert scripts.try_handle_desktop_script(prompt) is None
    assert not cli.calls and not cli.launched


def test_opening_document_or_starting_workflow_is_outside_app_launcher(cli):
    for prompt in ("open README.md", "start a focus timer", "open the marketing budget", "open ChatGPT and type Hi"):
        assert scripts.try_handle_desktop_script(prompt) is None
    assert not cli.calls and not cli.launched


def test_tier_zero_recognition_is_side_effect_free_and_execution_skips_llm(cli, monkeypatch):
    monkeypatch.setattr(agent_bridge, "_openclaw_turn", lambda *_: pytest.fail("Desktop command reached OpenClaw"))
    assert callable(scripts.try_handle_desktop_script("Hey Sarvam, dark mode", resolve_only=True))
    assert not cli.calls
    result = agent_bridge.handle_user_command("Hey Island, dark mode", speak=False)
    assert result["tool_used"] == "desktop_script"
    assert result["reply"] == "Dark mode enabled."
    assert len(cli.calls) == 1
    result = agent_bridge.handle_user_command("sudo rm -rf /", speak=False)
    assert "refused" in result["reply"]
    assert len(cli.calls) == 1


def test_slow_native_command_gets_prompt_pending_reply(cli):
    command = ("gsettings", "set", "org.gnome.desktop.interface", "color-scheme", "prefer-dark")
    release = threading.Event()
    finished = threading.Event()

    def slow(_):
        release.wait(2)
        finished.set()
        return 0, ""

    cli.responses[command] = slow
    try:
        started = time.monotonic()
        assert scripts.try_handle_desktop_script("dark mode") == "The desktop request is pending."
        assert time.monotonic() - started < 0.1
    finally:
        release.set()
        assert finished.wait(1)


@pytest.mark.parametrize(("percent", "plugged", "state"), [
    (73, True, "plugged in and charging"),
    (100, True, "plugged in and fully charged"),
    (42, False, "unplugged"),
    (60, None, "charging status is unavailable"),
])
def test_battery_reports_state(monkeypatch, percent, plugged, state):
    battery = SimpleNamespace(percent=percent, power_plugged=plugged)
    monkeypatch.setattr(scripts.psutil, "sensors_battery", lambda: battery)
    assert scripts.try_handle_desktop_script("Hey Jarvis, how much battery?") == (
        f"The battery is at {percent} percent, {state}."
    )


def test_battery_can_be_absent(monkeypatch):
    monkeypatch.setattr(scripts.psutil, "sensors_battery", lambda: None)
    assert scripts.try_handle_desktop_script("battery status") == "No battery is available."


@pytest.mark.parametrize(("prompt", "args"), [
    ("volume up", ("set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", "5%+")),
    ("volume down", ("set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", "5%-")),
    ("mute volume", ("set-mute", "@DEFAULT_AUDIO_SINK@", "1")),
    ("unmute volume", ("set-mute", "@DEFAULT_AUDIO_SINK@", "0")),
    ("set volume to 75%", ("set-volume", "@DEFAULT_AUDIO_SINK@", "75%")),
])
def test_volume(cli, prompt, args):
    assert "unavailable" not in scripts.try_handle_desktop_script(prompt)
    assert cli.calls == [("wpctl", *args)]


@pytest.mark.parametrize(("prompt", "level", "method"), [
    ("brightness up", "+5%", ("org.gnome.SettingsDaemon.Power.Screen.StepUp",)),
    ("brightness down", "5%-", ("org.gnome.SettingsDaemon.Power.Screen.StepDown",)),
    ("set brightness to 35 percent", "35%", (
        "org.freedesktop.DBus.Properties.Set", "org.gnome.SettingsDaemon.Power.Screen",
        "Brightness", "<int32 35>",
    )),
])
def test_brightness_uses_gnome_on_native_command_failure(cli, prompt, level, method):
    cli.responses[("brightnessctl", "--min-value=1", "set", level)] = (1, "")
    cli.responses[("brightnessctl", "set", level)] = (1, "")
    assert "unavailable" not in scripts.try_handle_desktop_script(prompt)
    assert cli.calls[-1] == (
        "gdbus", "call", "--session", "--dest", "org.gnome.SettingsDaemon.Power",
        "--object-path", "/org/gnome/SettingsDaemon/Power", "--method", *method,
    )


def test_volume_brightness_reject_out_of_range(cli):
    assert scripts.try_handle_desktop_script("set volume to 101") == "Choose a volume from zero to 100 percent."
    assert scripts.try_handle_desktop_script("set brightness to 0") == "Choose a brightness from 10 to 100 percent."
    assert not cli.calls
