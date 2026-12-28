"""Allowlisted desktop shortcuts matched locally before contacting OpenClaw."""

from __future__ import annotations

import ast
import csv
import datetime as dt
import json
import math
import operator
import os
import random
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from dataclasses import dataclass
from functools import lru_cache, partial
from pathlib import Path
from typing import Callable, Literal, overload
from urllib.parse import quote

import psutil
from rapidfuzz import fuzz, process, utils
from xdg.BaseDirectory import load_data_paths
from xdg.DesktopEntry import DesktopEntry
from xdg.Exceptions import ParsingError

_DATA = Path(__file__).resolve().parent.parent / "data"
_ADDRESS = re.compile(r"^(?:(?:hey\s+(?:sarvam|island|jarvis|lobo)|lobo)[,\s]+)?(?:please[,\s]+)?", re.I)
_BLOCKED = re.compile(r"\b(?:shut[\s-]*down|reboot|restart|sleep|suspend|delete|empty\s+(?:the\s+)?trash|format|kill|sudo|rm|mkfs)\b", re.I)
_OPEN = re.compile(r"(open|launch|start)\s+(?:(the|my|app|website|site|web)\s+)?([\w .+/-]{1,80})", re.I)
_SEARCH = re.compile(r"search\s+([\w /-]{1,60})\s+for\s+(.{1,300})", re.I)
_COMPOUND = re.compile(r"\b(?:and|then|with|tabs?|files?|folders?|project|script|navigate|timer|automation|workflow|service)\b", re.I)
_DOCUMENT_TARGET = re.compile(r"(?:^\.|\.(?:txt|md|pdf|py|js|ts|json|ya?ml|sh|csv|html|docx?|xlsx?|png|zip)$)", re.I)

# A slow desktop service may finish later. Keep the voice turn bounded and
# never queue unlimited work behind an unavailable desktop or browser.
_WORKERS = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sarvam-desktop")
_SLOTS = threading.BoundedSemaphore(3)
_REPLY_SECONDS = 0.075


def _run_bounded(action: Callable[[], str]) -> str:
    if not _SLOTS.acquire(blocking=False):
        return "The desktop is busy with earlier requests."
    try:
        work = _WORKERS.submit(action)
    except RuntimeError:
        _SLOTS.release()
        return "Desktop controls are unavailable."
    work.add_done_callback(lambda _: _SLOTS.release())
    try:
        return work.result(timeout=_REPLY_SECONDS)
    except TimeoutError:
        return "The desktop request is pending."
    except (OSError, ValueError, psutil.Error):
        return "The desktop request could not be completed."


def _command(program: str, *args: str, discard: bool = False, input_text: str | None = None) -> str | None:
    if not (executable := shutil.which(program)):
        return None
    try:
        result = subprocess.run(
            [executable, *args], shell=False, stdin=subprocess.DEVNULL if input_text is None else None,
            input=input_text, text=True, timeout=2, stdout=subprocess.DEVNULL if discard else subprocess.PIPE,
            stderr=subprocess.DEVNULL, env={**os.environ, "LC_ALL": "C"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return (result.stdout or "").strip() if result.returncode == 0 else None


def _launch(program: str, *args: str) -> bool:
    if not (executable := shutil.which(program)):
        return False
    try:
        subprocess.Popen(
            [executable, *args], shell=False, start_new_session=True, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        return True
    except OSError:
        return False


def _open_web(label: str, url: str, shortcut: bool = False) -> str:
    if url.startswith(("https://", "http://")) and _launch("xdg-open", url):
        return f"Opening {label}."
    return f"Could not open {label} in the browser."


def _battery() -> str:
    battery = psutil.sensors_battery()
    if battery is None:
        return "No battery is available."
    if battery.power_plugged is None:
        state = "charging status is unavailable"
    elif battery.power_plugged:
        state = "plugged in and charging" if battery.percent < 100 else "plugged in and fully charged"
    else:
        state = "unplugged"
    return f"The battery is at {battery.percent:.0f} percent, {state}."


def _volume(action: str, percent: int | None = None) -> str:
    sink = "@DEFAULT_AUDIO_SINK@"
    if action in {"mute", "unmute"}:
        args = ("set-mute", sink, "1" if action == "mute" else "0")
        reply = "Speaker muted." if action == "mute" else "Speaker unmuted."
    elif percent is not None:
        if not 0 <= percent <= 100:
            return "Choose a volume from zero to 100 percent."
        args = ("set-volume", sink, f"{percent}%")
        reply = f"Volume set to {percent} percent."
    else:
        args = ("set-volume", "-l", "1.0", sink, "5%+" if action == "up" else "5%-")
        reply = "Volume increased." if action == "up" else "Volume decreased."
    return reply if _command("wpctl", *args, discard=True) is not None else "Speaker volume control is unavailable."


def _brightness(action: str, percent: int | None = None) -> str:
    screen = "org.gnome.SettingsDaemon.Power.Screen"
    if percent is None:
        level = "+5%" if action == "up" else "5%-"
        method = (f"{screen}.Step{'Up' if action == 'up' else 'Down'}",)
        reply = "Brightness increased." if action == "up" else "Brightness decreased."
    else:
        if not 10 <= percent <= 100:
            return "Choose a brightness from 10 to 100 percent."
        level = f"{percent}%"
        method = ("org.freedesktop.DBus.Properties.Set", screen, "Brightness", f"<int32 {percent}>")
        reply = f"Brightness set to {percent} percent."
    minimum = ("--min-value=1",) if percent is None else ()
    if _command("brightnessctl", *minimum, "set", level, discard=True) is not None:
        return reply
    result = _command(
        "gdbus", "call", "--session", "--dest", "org.gnome.SettingsDaemon.Power",
        "--object-path", "/org/gnome/SettingsDaemon/Power", "--method", *method, discard=True,
    )
    return reply if result is not None else "Screen brightness control is unavailable."


def _set_gnome(schema: str, key: str, value: str, label: str) -> str:
    if _command("gsettings", "set", f"org.gnome.{schema}", key, value) is None:
        return "That GNOME setting is unavailable."
    return f"{label}."


_SETTINGS = {
    "dark mode": ("desktop.interface", "color-scheme", "prefer-dark", "Dark mode enabled"),
    "light mode": ("desktop.interface", "color-scheme", "default", "Light mode enabled"),
    "night light on": ("settings-daemon.plugins.color", "night-light-enabled", "true", "Night Light enabled"),
    "night light off": ("settings-daemon.plugins.color", "night-light-enabled", "false", "Night Light disabled"),
    "do not disturb on": ("desktop.notifications", "show-banners", "false", "Do Not Disturb enabled"),
    "do not disturb off": ("desktop.notifications", "show-banners", "true", "Do Not Disturb disabled"),
}


def _toggle_dark_mode() -> str:
    current = _command("gsettings", "get", "org.gnome.desktop.interface", "color-scheme")
    if current is None:
        return "Dark mode is unavailable on this desktop."
    return _set_gnome(*_SETTINGS["light mode" if current.strip("'") == "prefer-dark" else "dark mode"])


def _bluetooth(state: str) -> str:
    if state == "status":
        controller = _command("bluetoothctl", "show") or ""
        if power := re.search(r"^\s*Powered:\s*(yes|no)\s*$", controller, re.M):
            return f"Bluetooth is {'on' if power[1] == 'yes' else 'off'}."
        radios = (_command("rfkill", "--noheadings", "--output", "SOFT,HARD", "list", "bluetooth") or "").splitlines()
        if radios:
            return f"Bluetooth is {'on' if any(row.split() == ['unblocked', 'unblocked'] for row in radios) else 'off'}."
        return "Bluetooth status is unavailable."
    if _command("bluetoothctl", "power", state) is None:
        fallback = "unblock" if state == "on" else "block"
        if _command("rfkill", fallback, "bluetooth") is None:
            return "Bluetooth control is unavailable."
        return "Bluetooth was unblocked." if state == "on" else "Bluetooth was blocked."
    return f"Bluetooth turned {state}."


def _airplane(state: str) -> str:
    radio = "off" if state == "on" else "on"
    if _command("nmcli", "radio", "all", radio) is None:
        return "Airplane mode is unavailable."
    return f"Airplane mode turned {state}."


def _microphone(mode: str) -> str:
    action = {"mute": "1", "unmute": "0", "toggle": "toggle"}[mode]
    if _command("wpctl", "set-mute", "@DEFAULT_AUDIO_SOURCE@", action) is None:
        return "Microphone mute control is unavailable."
    return {"mute": "Microphone muted.", "unmute": "Microphone unmuted.", "toggle": "Microphone mute toggled."}[mode]


def _power_profile(profile: str = "") -> str:
    if not profile:
        current = _command("powerprofilesctl", "get")
        return f"The power profile is {current.replace('-', ' ')}." if current else "The power profile is unavailable."
    if _command("powerprofilesctl", "set", profile.replace(" ", "-")) is None:
        return f"The {profile} power profile is unavailable."
    return f"Power profile set to {profile}."


def _gpu() -> str:
    output = _command("nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu", "--format=csv,noheader")
    if output:
        values = next(csv.reader(output.splitlines(), skipinitialspace=True))
        if len(values) == 5:
            name, usage, used, total, temperature = values
            degrees = f"{temperature} degrees Celsius" if temperature.isdigit() else "temperature unavailable"
            return f"{name} is at {usage.replace('%', 'percent')}, using {used} of {total} of VRAM, with {degrees}."
    return "NVIDIA GPU readings are unavailable."


def _local_ip() -> str:
    status = psutil.net_if_stats()
    for interface, addresses in psutil.net_if_addrs().items():
        if status.get(interface) and status[interface].isup:
            for address in addresses:
                if address.family == socket.AF_INET and not address.address.startswith("127."):
                    return f"The local IP address is {address.address}."
    return "No active local IPv4 address was found."


def _uptime() -> str:
    minutes = max(0, int((time.time() - psutil.boot_time()) // 60))
    hours, minutes = divmod(minutes, 60)
    return f"The computer has been up for {hours} hours and {minutes} minutes."


def _audio_sink() -> str:
    output = _command("wpctl", "inspect", "@DEFAULT_AUDIO_SINK@") or ""
    match = re.search(r'node\.description\s*=\s*"([^"\n]+)"', output)
    sink = match[1] if match else _command("pactl", "get-default-sink")
    return f"The active audio output is {sink}." if sink else "The active audio output is unavailable."


def _screenshot(window: bool) -> str:
    directory = Path.home() / "Pictures" / "Screenshots"
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / f"sarvam_island_{dt.datetime.now():%Y%m%d_%H%M%S_%f}.png"
    gnome = ("-w",) if window else ()
    scrot = ("-u",) if window else ()
    for program, args in (("gnome-screenshot", (*gnome, "-f", str(destination))),
                          ("scrot", (*scrot, str(destination)))):
        if _command(program, *args) is not None and destination.is_file():
            return "Screenshot saved in Pictures, under Screenshots."
    if not window:
        from mss import MSS, ScreenShotError

        try:
            with MSS() as capture:
                capture.shot(mon=-1, output=str(destination))
            if destination.is_file():
                return "Screenshot saved in Pictures, under Screenshots."
        except (OSError, ScreenShotError):
            pass
    return "Screenshot capture is unavailable for this desktop."


_FOLDERS = {name: name.upper() for name in ("downloads", "documents", "desktop", "pictures", "videos", "music")}
_FOLDERS["downloads"] = "DOWNLOAD"


def _open_folder(name: str) -> str:
    folder = Path.home()
    if name != "home":
        directory = _command("xdg-user-dir", _FOLDERS[name])
        preferred = Path(directory or "")
        folder = preferred if preferred.is_absolute() else folder / name.title()
    if not folder.is_dir() or not _launch("xdg-open", str(folder)):
        return f"The {name} folder could not be opened."
    return f"Opening your {name} folder."


_WINDOWS = {
    "minimize window": ("xdotool", "getactivewindow", "windowminimize"),
    "maximize window": ("wmctrl", "-r", ":ACTIVE:", "-b", "add,maximized_vert,maximized_horz"),
    "show desktop": ("wmctrl", "-k", "on"),
    "next workspace": ("xdotool", "set_desktop", "--relative", "1"),
    "previous workspace": ("xdotool", "set_desktop", "--relative", "-1"),
}


def _window_control(action: str) -> str:
    if os.getenv("XDG_SESSION_TYPE", "").lower() == "wayland" or os.getenv("WAYLAND_DISPLAY"):
        return "Window and workspace controls are unavailable on this Wayland session."
    if _command(*_WINDOWS[action]) is None:
        return "Window and workspace control is unavailable."
    return "Desktop window control requested."


def _clipboard(clear: bool) -> str:
    if os.getenv("WAYLAND_DISPLAY") or os.getenv("XDG_SESSION_TYPE", "").lower() == "wayland":
        if clear:
            output = _command("wl-copy", "--clear", discard=True)
        else:
            output = _command("wl-paste", "--list-types")
    elif clear:
        output = _command("xclip", "-selection", "clipboard", "-in", discard=True, input_text="")
    else:
        output = _command("xclip", "-selection", "clipboard", "-out", "-target", "TARGETS")
    if output is None:
        return "Clipboard status or control is unavailable."
    if clear:
        return "Clipboard cleared."
    return "The clipboard has content." if output else "The clipboard is empty."


_MATH_OPERATORS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
                   ast.Div: operator.truediv, ast.Mod: operator.mod, ast.USub: operator.neg, ast.UAdd: operator.pos}


def _evaluate(node: ast.AST) -> float:
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return float(node.value)
    if isinstance(node, ast.BinOp) and type(node.op) in _MATH_OPERATORS:
        return _MATH_OPERATORS[type(node.op)](_evaluate(node.left), _evaluate(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _MATH_OPERATORS:
        return _MATH_OPERATORS[type(node.op)](_evaluate(node.operand))
    raise ValueError("Unsupported arithmetic")


def _calculate(expression: str) -> str:
    try:
        value = _evaluate(ast.parse(expression.replace("×", "*").replace("÷", "/"), mode="eval").body)
        if math.isfinite(value):
            return f"The answer is {value:.10g}."
    except (SyntaxError, ArithmeticError, ValueError):
        pass
    return "I can only calculate basic arithmetic with valid numbers."


_CONVERT = {
    ("c", "f"): (1.8, 32, "degrees Fahrenheit"), ("f", "c"): (5 / 9, -32 * 5 / 9, "degrees Celsius"),
    ("km", "miles"): (1 / 1.609344, 0, "miles"), ("miles", "km"): (1.609344, 0, "kilometers"),
    ("gb", "mb"): (1000, 0, "megabytes"), ("mb", "gb"): (1 / 1000, 0, "gigabytes"),
}


def _convert(value: str, source: str, target: str) -> str:
    unit = {"celsius": "c", "fahrenheit": "f", "kilometers": "km", "kilometres": "km", "mile": "miles"}
    key = unit.get(source, source), unit.get(target, target)
    if key not in _CONVERT:
        return "That unit conversion is unavailable."
    scale, offset, label = _CONVERT[key]
    return f"That is {float(value) * scale + offset:.10g} {label}."


_STOPWATCH_LOCK = threading.Lock()
_started: float | None = None
_elapsed: float = 0


def _stopwatch(action: str) -> str:
    global _started, _elapsed
    with _STOPWATCH_LOCK:
        now = time.monotonic()
        if action == "start":
            _started = now if _started is None else _started
            return "Stopwatch is running."
        if action == "reset":
            _elapsed, _started = 0, None
            return "Stopwatch reset."
        elapsed = _elapsed + (now - _started if _started is not None else 0)
        if action == "stop":
            _started, _elapsed = None, elapsed
            return f"Stopwatch stopped at {elapsed:.1f} seconds."
        return f"The stopwatch reads {elapsed:.1f} seconds."


def _random_number(low: int, high: int) -> str:
    if low > high:
        return "Give the smaller number first."
    return f"The random number is {random.randint(low, high)}."


@lru_cache(maxsize=2)
def _registry(name: str) -> dict[str, dict]:
    try:
        rows = json.loads((_DATA / f"{name}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {utils.default_process(alias): row for row in rows for alias in row["aliases"]}


def _search_web(query: str, site: dict) -> str:
    label = f"public search results for {site['name']}" if site.get("public_search") else f"{site['name']} search results"
    return _open_web(label, site["search"].format(query=quote(query, safe="")))


@dataclass(frozen=True)
class _App:
    title: str
    desktop_id: str
    flatpak_id: str = ""


def _app_paths() -> tuple[Path, ...]:
    home = Path.home()
    return tuple(dict.fromkeys((
        home / ".local/share/applications", *map(Path, load_data_paths("applications")),
        Path("/usr/share/applications"), Path("/var/lib/flatpak/exports/share/applications"),
        Path("/var/lib/snapd/desktop/applications"),
    )))


@lru_cache(maxsize=4)
def _discover_applications(paths: tuple[tuple[Path, int], ...]) -> tuple[dict[str, _App], dict[str, _App]]:
    names, ids, seen = {}, {}, set()
    for directory, _ in paths:
        for path in sorted(directory.rglob("*.desktop")):
            desktop_id = "-".join(path.relative_to(directory).parts)
            if desktop_id in seen:
                continue
            seen.add(desktop_id)
            try:
                entry = DesktopEntry(str(path))
                if entry.getType() != "Application" or entry.getHidden() or entry.getNoDisplay():
                    continue
                title = entry.getName()
                if not title:
                    continue
                flatpak_id = entry.get("X-Flatpak")
                if not flatpak_id and "flatpak/exports/" in directory.as_posix():
                    flatpak_id = path.stem
                if not re.fullmatch(r"[A-Za-z0-9_][\w-]*(?:\.[\w-]+){2,}", flatpak_id):
                    flatpak_id = ""
                app = _App(title, desktop_id, flatpak_id)
                ids[desktop_id.casefold()] = app
                names.setdefault(utils.default_process(title), app)
                names.setdefault(utils.default_process(entry.get("Name")), app)
            except (OSError, UnicodeError, ParsingError):
                continue
    return names, ids


def _app_catalog() -> tuple[dict[str, _App], dict[str, _App]]:
    paths = []
    for path in _app_paths():
        try:
            paths.append((path, path.stat().st_mtime_ns))
        except OSError:
            continue
    return _discover_applications(tuple(paths))


def _open_app(app: _App | None, alias: dict | None = None) -> str:
    if alias:
        _, ids = _app_catalog()
        app = next((ids[item.casefold()] for item in alias["desktop_ids"] if item.casefold() in ids), app)
    label = alias["name"] if alias else app.title
    if app:
        if app.flatpak_id and _launch("flatpak", "run", app.flatpak_id):
            return f"Opening {label}."
        if _launch("gtk-launch", "--", app.desktop_id):
            return f"Opening {label}."
    if alias:
        for binary in alias["binaries"]:
            if _launch(binary, *alias.get("args", ())):
                return f"Opening {label}."
    return f"{label} could not be launched." if app else f"{label} is not installed on this PC."


_READS = {"gpu": _gpu, "gpu status": _gpu, "vram": _gpu, "gpu temperature": _gpu,
          "battery": _battery, "battery status": _battery, "how much battery": _battery,
          "local ip": _local_ip, "local ip address": _local_ip, "ip address": _local_ip, "uptime": _uptime,
          "active audio sink": _audio_sink, "active audio output": _audio_sink,
          "power profile": _power_profile, "power profile status": _power_profile}


def _clean(text: str) -> str:
    return _ADDRESS.sub("", text.strip(), count=1).rstrip("?!.").strip()


def is_blocked_command(text: str) -> bool:
    """Recognize direct destructive requests before they can reach the agent."""
    clean = _clean(text).casefold()
    command = re.sub(r"^(?:(?:can|could|would) you |please |run |execute )+", "", clean)
    return bool(_BLOCKED.match(command.strip("`")))


def _resolve(text: str) -> Callable[[], str] | None:
    clean = _clean(text)
    query = clean.casefold()
    if not clean or clean.startswith("/") or _BLOCKED.search(query):
        return None
    if search := _SEARCH.fullmatch(clean):
        if site := _registry("web_shortcuts").get(utils.default_process(search[1])):
            return partial(_search_web, search[2], site)
    if arithmetic := re.fullmatch(r"(?:calculate|compute)\s+([0-9.()+*/%×÷\s-]{1,100})", query):
        return partial(_calculate, arithmetic[1])
    if conversion := re.fullmatch(r"(?:convert\s+)?(-?\d{1,12}(?:\.\d{1,8})?)\s*°?([a-z]+)\s+(?:to|in)\s+°?([a-z]+)", query):
        return partial(_convert, *conversion.groups())
    if query in {"flip a coin", "flip coin", "coin flip"}:
        return lambda: f"It is {random.choice(('heads', 'tails'))}."
    if number := re.fullmatch(r"(?:pick (?:a )?)?random number(?:\s+(?:between|from)\s+(-?\d{1,9})\s+(?:and|to)\s+(-?\d{1,9}))?", query):
        return partial(_random_number, int(number[1] or 1), int(number[2] or 100))
    if watch := re.fullmatch(r"(start|stop|reset)\s+(?:(?:a|the)\s+)?stopwatch|stopwatch(?:\s+(start|stop|reset|status))?", query):
        return partial(_stopwatch, watch[1] or watch[2] or "status")
    if not sys.platform.startswith("linux"):
        return None
    if volume := re.fullmatch(r"volume (up|down)|(mute|unmute) volume|set volume to (-?\d{1,4})\s*(?:%|percent)?", query):
        return partial(_volume, volume[1] or volume[2] or "set", int(volume[3]) if volume[3] else None)
    if brightness := re.fullmatch(r"brightness (up|down)|set brightness to (-?\d{1,4})\s*(?:%|percent)?", query):
        return partial(_brightness, brightness[1] or "set", int(brightness[2]) if brightness[2] else None)
    if switch := re.fullmatch(r"(?:turn\s+)?(on|off)\s+(bluetooth|airplane mode|night light|do not disturb)", query):
        query = f"{switch[2]} {switch[1]}"
    if setting := re.fullmatch(r"(enable|disable)\s+(night light|do not disturb)", query):
        query = f"{setting[2]} {'on' if setting[1] == 'enable' else 'off'}"
    if query == "toggle dark mode":
        return _toggle_dark_mode
    if query in _READS:
        return _READS[query]
    if query in _WINDOWS:
        return partial(_window_control, query)
    if query in {"clear clipboard", "clipboard status"}:
        return partial(_clipboard, query == "clear clipboard")
    if query in {"screenshot", "full screenshot", "take screenshot", "take a screenshot", "take full screenshot"}:
        return partial(_screenshot, False)
    if query in {"active window screenshot", "screenshot active window", "screenshot window", "take a screenshot of the active window"}:
        return partial(_screenshot, True)
    if setting := _SETTINGS.get(query.removeprefix("enable ").removeprefix("turn ")):
        return partial(_set_gnome, *setting)
    if radio := re.fullmatch(r"(?:turn\s+)?(bluetooth|airplane mode)\s+(on|off|status)", query):
        if radio[1] == "bluetooth":
            return partial(_bluetooth, radio[2])
        if radio[2] != "status":
            return partial(_airplane, radio[2])
    if mic := re.fullmatch(r"(mute|unmute|toggle)\s+(?:the\s+)?(?:microphone|mic)(?:\s+mute)?|(?:microphone|mic)\s+(mute|unmute|toggle)", query):
        return partial(_microphone, mic[1] or mic[2])
    if profile := re.fullmatch(r"(?:(?:set\s+)?power profile\s+(?:to\s+)?|switch to\s+)?(power saver|balanced|performance)(?:\s+mode)?", query):
        return partial(_power_profile, profile[1])
    if opened := _OPEN.fullmatch(clean):
        verb, kind, target = opened.groups()
        normalized = target.casefold()
        kind = (kind or "").casefold()
        if verb.casefold() == "open" and kind in {"", "the", "my"} and (normalized in _FOLDERS or normalized == "home"):
            return partial(_open_folder, normalized)
        if kind != "app" and (site := _registry("web_shortcuts").get(utils.default_process(target))):
            return partial(_open_web, site["name"], site["url"], shortcut=True)
        if kind not in {"website", "site", "web"} and "/" not in target and not _DOCUMENT_TARGET.search(target):
            key = utils.default_process(target)
            aliases = _registry("app_aliases")
            if key in aliases:
                return partial(_open_app, None, aliases[key])
            if not _COMPOUND.search(target) and not re.search(r"[^\x00-\x7F]", target):
                names, _ = _app_catalog()
                candidates = {**aliases, **names}
                if match := process.extractOne(key, candidates.keys(), scorer=fuzz.ratio, score_cutoff=80):
                    return partial(_open_app, names.get(match[0]), aliases.get(match[0]))
    return None


@overload
def try_handle_desktop_script(text: str, *, resolve_only: Literal[True]) -> Callable[[], str] | None: ...


@overload
def try_handle_desktop_script(text: str, *, resolve_only: Literal[False] = False) -> str | None: ...


def try_handle_desktop_script(text: str, *, resolve_only: bool = False) -> str | Callable[[], str] | None:
    """Run a local shortcut, or return a side-effect-free callable."""
    if action := _resolve(text):
        prepared = partial(_run_bounded, action)
        return prepared if resolve_only else prepared()
    return None
