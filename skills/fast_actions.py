"""Tier 1 actions with no shell evaluation or GUI automation."""

from contextlib import contextmanager
from datetime import datetime
import fcntl
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import struct
import sys
import tempfile
from threading import Thread
import time
import wave
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import urlopen
from uuid import uuid4


if __package__:
    from .browser_actions import BrowserActionError, browser_click_text, gmail_navigate, launch_chrome, whatsapp_message, youtube_control
else:
    from browser_actions import BrowserActionError, browser_click_text, gmail_navigate, launch_chrome, whatsapp_message, youtube_control


ALLOWED_APPS = {
    "firefox", "google-chrome", "code", "nautilus", "spotify",
    "gnome-terminal", "gnome-text-editor",
}
APP_ALIASES = {
    "chrome": "google-chrome",
    "google chrome": "google-chrome",
    "browser": "google-chrome",
    "vs code": "code",
    "vscode": "code",
    "files": "nautilus",
    "file manager": "nautilus",
    "terminal": "gnome-terminal",
    "notes": "gnome-text-editor",
    "text editor": "gnome-text-editor",
    "editor": "gnome-text-editor",
}
WEB_APP_URLS = {
    "chatgpt": "https://chatgpt.com",
    "chat gpt": "https://chatgpt.com",
    "youtube": "https://www.youtube.com",
    "github": "https://github.com",
    "gmail": "https://mail.google.com",
    "whatsapp": "https://web.whatsapp.com",
    "whatsapp web": "https://web.whatsapp.com",
    "gemini": "https://gemini.google.com",
    "claude": "https://claude.ai",
    "linkedin": "https://www.linkedin.com",
}
BLOCKED_COMMANDS = {"rm", "mkfs", "dd", "sudo", "shutdown", "reboot", "chmod"}
INFO_ARGUMENTS = {
    "df": {(), ("-h",), ("-h", "/")},
    "free": {(), ("-h",)},
    "git": {("status",), ("status", "--short"), ("status", "-sb")},
    "nvidia-smi": {()},
    "uptime": {(), ("-p",)},
}
LS_FLAGS = {"-l", "-a", "-h", "-lh", "-la", "-al", "-lah", "-alh", "-1"}
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
MAX_OUTPUT = 2400


class ActionError(RuntimeError):
    """An action could not be completed safely."""


def _find_youtube_id(query: str) -> str:
    if shutil.which("yt-dlp"):
        try:
            result = subprocess.run(
                ["yt-dlp", "--ignore-config", "--no-warnings", "--flat-playlist",
                 "--skip-download", "--get-id", f"ytsearch1:{query}"],
                capture_output=True, text=True, timeout=3, check=True,
            )
            if VIDEO_ID.fullmatch(result.stdout.strip()):
                return result.stdout.strip()
        except (subprocess.SubprocessError, OSError):
            pass

    search = urlencode({"search_query": query})
    try:
        with urlopen(f"https://www.youtube.com/results?{search}", timeout=3) as response:
            page = response.read(4 * 1024 * 1024).decode("utf-8", errors="replace")
    except (URLError, TimeoutError) as error:
        raise ActionError("YouTube search is unavailable. Check your connection.") from error
    match = re.search(r'"(?:videoRenderer|compactVideoRenderer)"\s*:\s*\{\s*"videoId"\s*:\s*"([A-Za-z0-9_-]{11})"', page)
    if not match:
        raise ActionError("YouTube did not return a matching video.")
    return match[1]


def play_youtube(query: str) -> str:
    query = query.strip()
    if not query or len(query) > 240:
        raise ActionError("Enter a YouTube search of 1 to 240 characters.")
    return open_url(f"https://www.youtube.com/watch?v={_find_youtube_id(query)}")


def open_url(url: str) -> str:
    url = url.strip()
    if not url.startswith(("http://", "https://")):
        raise ActionError("Use a URL starting with http:// or https://.")
    if os.environ.get("SARVAM_ISLAND_CHROME") == "1":
        launch_chrome(url)
        return f"Opened {url}"
    try:
        subprocess.run(
            ["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=4, check=True,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise ActionError("Could not open the URL in the default browser.") from error
    return f"Opened {url}"


def open_app(app_name: str) -> str:
    name = " ".join(app_name.lower().split())
    if url := WEB_APP_URLS.get(name):
        return open_url(url)
    app = APP_ALIASES.get(name, name)
    if app not in ALLOWED_APPS:
        raise ActionError("That app is outside the desktop launcher allowlist.")
    try:
        subprocess.Popen(
            [app], start_new_session=True, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except OSError as error:
        raise ActionError(f"Could not launch {app}. Check that it is installed.") from error
    return f"Launched {app}"


def run_safe_command(cmd: str) -> str:
    if len(cmd) > 240 or any(char in cmd for char in ";|&<>`$\r\n\0"):
        raise ActionError("Run one read-only command at a time, without shell operators.")
    try:
        argv = shlex.split(cmd)
    except ValueError as error:
        raise ActionError("Command has invalid quoting.") from error
    if not argv:
        raise ActionError("Enter a read-only command.")
    command, *arguments = argv
    if command in BLOCKED_COMMANDS or command.startswith("mkfs."):
        raise ActionError("That command is blocked.")
    if command == "ls":
        flags = [arg for arg in arguments if arg.startswith("-")]
        paths = [arg for arg in arguments if not arg.startswith("-")]
        if not set(flags) <= LS_FLAGS or len(paths) > 1:
            raise ActionError("Use ls with supported flags and at most one path.")
        try:
            argv = [command, *flags, "--", *(str(Path(path).expanduser()) for path in paths)]
        except RuntimeError as error:
            raise ActionError("That home directory could not be resolved.") from error
    elif tuple(arguments) not in INFO_ARGUMENTS.get(command, set()):
        raise ActionError("That command or argument is outside the read-only allowlist.")
    if command == "git":
        argv = [command, "--no-optional-locks", "-c", "core.fsmonitor=false", *arguments]
    try:
        result = subprocess.run(
            argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            errors="replace", timeout=4, env={**os.environ, "LC_ALL": "C"},
        )
    except FileNotFoundError as error:
        raise ActionError(f"{command} is not installed.") from error
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ActionError(f"Could not complete {command} promptly.") from error
    output = result.stdout.strip()[:MAX_OUTPUT]
    if result.returncode:
        raise ActionError(f"{command} exited with status {result.returncode}. {output}")
    return output or "Command completed without output."


def _short_text(value: str, label: str, limit: int) -> str:
    value = " ".join(value.split())
    if not value or len(value) > limit:
        raise ActionError(f"Enter a {label} of 1 to {limit} characters.")
    return value


def _detach(argv: list[str]) -> None:
    process = subprocess.Popen(
        argv, shell=False, start_new_session=True, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    Thread(target=process.wait, daemon=True).start()


def find_file(query: str) -> str:
    from rapidfuzz import fuzz, utils

    target = utils.default_process(_short_text(query, "file search", 180))
    if not target:
        raise ActionError("Provide part of a file name.")
    best = None
    best_rank = (0, 0)
    home = Path.home()
    for folder in ("Documents", "Downloads", "Desktop"):
        root = home / folder
        if root.is_symlink():
            continue
        for directory, dirs, files in os.walk(root):
            dirs[:] = sorted(name for name in dirs if not name.startswith(".") and name != "node_modules")
            for name in sorted(files):
                path = Path(directory) / name
                if name.startswith(".") or path.suffix.lower() in {
                    ".desktop", ".appimage", ".exe", ".msi", ".sh", ".run",
                } or path.is_symlink() or not path.is_file() or os.access(path, os.X_OK):
                    continue
                filename = utils.default_process(name)
                stem = utils.default_process(path.stem)
                if target in {filename, stem}:
                    best = path
                    break
                score = 95 if target in stem else fuzz.WRatio(target, stem)
                rank = (score, -abs(len(stem) - len(target)))
                if score >= 80 and rank > best_rank:
                    best, best_rank = path, rank
            else:
                continue
            break
        else:
            continue
        break
    if best is None:
        raise ActionError("No matching file found in Documents, Downloads, or Desktop.")
    try:
        _detach(["xdg-open", str(best)])
    except OSError as error:
        raise ActionError("The file was found but could not be opened.") from error
    label = re.sub(r"[_-]+", " ", best.stem)
    return f"Opening {label}."


def _data_directory() -> Path:
    return Path.home() / "SarvamIslandData"


@contextmanager
def _locked_data():
    directory = _data_directory()
    directory.mkdir(mode=0o700, exist_ok=True)
    with (directory / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield directory


def take_note(text: str) -> str:
    note = _short_text(text, "note", 1000)
    stamp = datetime.now().astimezone().isoformat(timespec="minutes")
    with _locked_data() as directory:
        fd = os.open(directory / "notes.md", os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as notes:
            notes.write(f"- {stamp} | {note}\n")
    return "Note saved."


def read_notes() -> str:
    from collections import deque

    with _locked_data() as directory:
        path = directory / "notes.md"
        if not path.is_file():
            return "You have no saved notes."
        with path.open(encoding="utf-8") as notes:
            recent = deque((line.partition(" | ")[2].strip() for line in notes if " | " in line), maxlen=3)
    items = ", ".join(note[:125] for note in reversed(recent) if note)
    return f"Your latest notes are {items}." if items else "You have no saved notes."


def _deadlines(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(rows, list) or not all(
            isinstance(row, dict) and isinstance(row.get("title"), str)
            and isinstance(row.get("when"), str) and isinstance(row.get("done"), bool)
            for row in rows
        ):
            raise ValueError("Invalid deadline data")
        return rows
    except ValueError as error:
        raise ActionError("The saved deadlines could not be read.") from error


def _save_json(path: Path, data: object) -> None:
    fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}-")
    temporary = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(data, output, ensure_ascii=False, indent=2)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def add_deadline(title: str, when: str) -> str:
    title = _short_text(title, "deadline title", 120)
    when = _short_text(when, "deadline date or time", 120)
    with _locked_data() as directory:
        path = directory / "deadlines.json"
        rows = _deadlines(path)
        if any(row["title"].casefold() == title.casefold() and not row["done"] for row in rows):
            raise ActionError("A pending deadline already uses that title.")
        rows.append({"title": title, "when": when, "done": False})
        _save_json(path, rows)
    return f"Added {title}, due {when}."


def pending_deadlines() -> list[dict]:
    return [row for row in _deadlines(_data_directory() / "deadlines.json") if not row["done"]]


def list_deadlines() -> str:
    with _locked_data() as directory:
        pending = [row for row in _deadlines(directory / "deadlines.json") if not row["done"]]
    if not pending:
        return "You have no pending deadlines."
    details = ", ".join(f'{row["title"]} due {row["when"]}' for row in pending)
    if len(details) > MAX_OUTPUT:
        details = details[:MAX_OUTPUT].rsplit(", ", 1)[0] + ", and more"
    return f"You have {len(pending)} pending deadlines. {details}."


def finish_deadline(title: str) -> str:
    key = _short_text(title, "deadline title", 120).casefold()
    with _locked_data() as directory:
        path = directory / "deadlines.json"
        rows = _deadlines(path)
        for row in rows:
            if not row["done"] and row["title"].casefold() == key:
                row["done"] = True
                _save_json(path, rows)
                return f"Marked {row['title']} complete."
    raise ActionError("No pending deadline has that exact title.")


def _timer_minutes(minutes: float) -> float:
    if isinstance(minutes, bool) or not isinstance(minutes, (float, int)):
        raise ActionError("Enter a timer duration in minutes.")
    if not math.isfinite(minutes) or not 1 / 60 <= minutes <= 24 * 60:
        raise ActionError("Choose a timer duration from one second to 24 hours.")
    return minutes


def _timer_alert(seconds: float, label: str, focus_id: str | None = None) -> None:
    if focus_id is None:
        time.sleep(seconds)
    else:
        while (state := _focus_state()).get("id") == focus_id:
            remaining = state["ends_at"] - time.time()
            if remaining <= 0:
                break
            time.sleep(min(remaining, 2))
        with _locked_data() as directory:
            state = _focus_state()
            if state.get("id") != focus_id:
                return
            _end_focus(directory, state)
    try:
        _detach(["notify-send", "--urgency=critical", "--app-name=Sarvam Island", "Timer finished", "--", label])
    except OSError:
        pass
    player = shutil.which("pw-play") or shutil.which("aplay")
    if not player:
        return
    with tempfile.TemporaryDirectory(prefix="sarvam-timer-") as directory:
        chime = Path(directory) / "chime.wav"
        rate, length = 16000, 4000
        samples = [
            int(7000 * math.sin(2 * math.pi * freq * i / rate) * math.sin(math.pi * i / length) ** 2)
            for freq in (660, 880) for i in range(length)
        ]
        with wave.open(str(chime), "wb") as output:
            output.setparams((1, 2, rate, 0, "NONE", "not compressed"))
            output.writeframes(struct.pack(f"<{len(samples)}h", *samples))
        try:
            subprocess.run(
                [player, str(chime)], shell=False, timeout=4,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass


def set_timer(minutes: float, label: str = "timer") -> str:
    minutes = _timer_minutes(minutes)
    label = _short_text(label, "timer label", 100)
    _start_timer(minutes, label)
    duration = f"{minutes:g} minutes" if minutes >= 1 else f"{minutes * 60:g} seconds"
    return f"Started a timer for {duration}."


def _start_timer(minutes: float, label: str, focus_id: str | None = None) -> None:
    args = [sys.executable, str(Path(__file__).resolve()), "--timer-alert", str(minutes * 60), label]
    if focus_id is not None:
        args.append(focus_id)
    try:
        _detach(args)
    except OSError as error:
        raise ActionError("Could not start the timer.") from error


def _set_dnd(enabled: bool) -> str:
    try:
        subprocess.run(
            ["gsettings", "set", "org.gnome.desktop.notifications", "show-banners",
             "false" if enabled else "true"],
            shell=False, timeout=2, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise ActionError("GNOME Do Not Disturb is unavailable.") from error
    return "Do Not Disturb is on." if enabled else "Do Not Disturb is off."


def _focus_state() -> dict:
    try:
        state = json.loads((_data_directory() / "focus.json").read_text())
        if isinstance(state, dict):
            ends_at = state.get("ends_at")
            if type(ends_at) in (int, float) and math.isfinite(ends_at):
                return state
    except (OSError, ValueError, OverflowError):
        pass
    return {}


def focus_ends_at() -> float:
    return _focus_state().get("ends_at", 0)


def _end_focus(directory: Path, state: dict) -> None:
    (directory / "focus.json").unlink(missing_ok=True)
    if state.get("restore_banners"):
        try:
            _set_dnd(False)
        except ActionError:
            pass


def _begin_focus(minutes: float, *, toggle: bool = False) -> list[str]:
    with _locked_data() as directory:
        previous = _focus_state()
        if toggle and previous.get("ends_at", 0) > time.time():
            _end_focus(directory, previous)
            return ["Focus session ended."]
        restore_banners = bool(previous.get("restore_banners"))
        if not restore_banners:
            try:
                settings = subprocess.check_output(
                    ["gsettings", "get", "org.gnome.desktop.notifications", "show-banners"],
                    text=True, stderr=subprocess.DEVNULL, timeout=2,
                )
                restore_banners = settings.strip() == "true"
            except (OSError, subprocess.SubprocessError):
                pass
        token = uuid4().hex
        state = {"id": token, "ends_at": time.time() + minutes * 60, "restore_banners": restore_banners}
        path = directory / "focus.json"
        _save_json(path, state)
        try:
            _start_timer(minutes, "Focus session", token)
        except ActionError:
            if previous:
                _save_json(path, previous)
            else:
                path.unlink(missing_ok=True)
            raise
        replies = [f"Started a focus timer for {minutes:g} minutes."]
        try:
            replies.append(_set_dnd(True))
        except ActionError as error:
            replies.append(str(error))
        return replies


def toggle_focus_session() -> str:
    return " ".join(_begin_focus(25, toggle=True))


def focus_session(minutes: float = 25, topic: str = "", *, music: bool = False) -> str:
    minutes = _timer_minutes(minutes)
    replies = _begin_focus(minutes)
    actions = []
    if topic.strip():
        actions.append((find_file, topic))
    if music:
        search = urlencode({"search_query": "lofi focus music"})
        actions.append((open_url, f"https://www.youtube.com/results?{search}"))
    for action, argument in actions:
        try:
            replies.append(action(argument))
        except (ActionError, BrowserActionError) as error:
            replies.append(str(error))
    return " ".join(replies)


def run_routine(mode: str) -> str:
    from psutil import sensors_battery

    mode = mode.strip().casefold()
    routines = {
        "study": ((_set_dnd, True), (open_app, "code"), (open_url, WEB_APP_URLS["chatgpt"])),
        "work": ((open_app, "terminal"), (open_url, WEB_APP_URLS["github"]), (open_app, "code")),
        "chill": ((_set_dnd, False), (open_url, WEB_APP_URLS["youtube"])),
        "demo": ((run_safe_command, "nvidia-smi"), (open_app, "chrome")),
    }
    if mode not in routines:
        raise ActionError("Choose the study, work, chill, or demo routine.")
    outcomes = []
    for action, argument in routines[mode]:
        try:
            outcomes.append(action(argument))
        except (ActionError, BrowserActionError) as error:
            outcomes.append(str(error))
    if mode == "demo":
        battery = sensors_battery()
        outcomes.append(f"Battery at {battery.percent:.0f} percent." if battery else "No battery is available.")
    return "\n".join(outcomes)


def draft_email(to: str, subject: str, body: str) -> str:
    to = _short_text(to, "email recipient", 320)
    if not re.fullmatch(r"[^\s@,;]+@[^\s@,;]+\.[^\s@,;]+", to):
        raise ActionError("Enter one recipient email address.")
    if len(subject) > 220 or len(body) > 5000:
        raise ActionError("Keep the subject under 220 characters and the body under 5,000 characters.")
    url = "https://mail.google.com/mail/?" + urlencode({
        "view": "cm", "fs": "1", "to": to, "su": subject, "body": body,
    })
    try:
        _detach(["google-chrome", url])
    except OSError as error:
        raise ActionError("Could not open the Gmail draft. Check that Chrome is installed.") from error
    return "The Gmail draft is open. Review it in Chrome and send it when ready."


def media_control(action: str) -> str:
    action = action.strip().casefold()
    actions = {"play": "play", "pause": "pause", "toggle": "play-pause", "next": "next", "previous": "previous"}
    replies = {"play": "Playback started.", "pause": "Playback paused.", "toggle": "Playback toggled.",
               "next": "Skipped to the next track.", "previous": "Went to the previous track."}
    if action not in actions:
        raise ActionError("Choose play, pause, toggle, next, or previous.")
    if not shutil.which("playerctl"):
        raise ActionError("Media controls are unavailable because playerctl is missing.")
    try:
        subprocess.run(
            ["playerctl", actions[action]], shell=False, check=True, timeout=2,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise ActionError("No compatible media player responded.") from error
    return replies[action]


TOOLS = {action.__name__: action for action in (
    play_youtube, open_app, open_url, run_safe_command, find_file, take_note, read_notes,
    add_deadline, list_deadlines, finish_deadline, set_timer, focus_session, run_routine,
    draft_email, media_control, youtube_control, gmail_navigate, whatsapp_message, browser_click_text,
)}


def _main() -> None:
    if len(sys.argv) in (4, 5) and sys.argv[1] == "--timer-alert":
        _timer_alert(_timer_minutes(float(sys.argv[2]) / 60) * 60, sys.argv[3], *sys.argv[4:])
        return
    try:
        action, *arguments = sys.argv[1:]
        if arguments == ["--json"]:
            parameters = json.load(sys.stdin)
            output = TOOLS[action](**parameters)
        else:
            output = TOOLS[action](*arguments)
    except (ActionError, BrowserActionError) as error:
        result = {"ok": False, "output": str(error)}
    except (KeyError, TypeError, ValueError):
        result = {"ok": False, "output": "Invalid action or arguments."}
    except OSError:
        result = {"ok": False, "output": "A local desktop service or data file is unavailable."}
    else:
        result = {"ok": True, "output": output}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    _main()
