"""Tier 1 actions with no shell evaluation or GUI automation."""

import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import urlopen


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


if __name__ == "__main__":
    actions = {
        "play_youtube": play_youtube,
        "open_app": open_app,
        "open_url": open_url,
        "run_safe_command": run_safe_command,
    }
    try:
        action, argument = sys.argv[1:]
        output = actions[action](argument)
    except (ActionError, KeyError, ValueError) as error:
        print(json.dumps({"ok": False, "output": str(error)}))
    else:
        print(json.dumps({"ok": True, "output": output}))
