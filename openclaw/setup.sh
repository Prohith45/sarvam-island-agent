#!/usr/bin/env bash
set -euo pipefail
umask 077

if [[ "${1:-}" != "" && "${1:-}" != "--gateway" || "$#" -gt 1 ]]; then
    printf '%s\n' 'Usage: bash openclaw/setup.sh [--gateway]' >&2
    exit 2
fi

root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"
export OPENCLAW_STATE_DIR="$root/.openclaw"
export OPENCLAW_CONFIG_PATH="$OPENCLAW_STATE_DIR/openclaw.json"
mkdir -p "$OPENCLAW_STATE_DIR"

if [[ ! -f "$OPENCLAW_STATE_DIR/extensions/sarvam/openclaw.plugin.json" ]]; then
    openclaw plugins install @sarvamai/openclaw-provider --accept-capabilities
fi

exec "$root/.venv/bin/python" - "$root" "${1:-}" <<'PY'
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import NamedTemporaryFile
import tomllib

from dotenv import dotenv_values
from skills.fast_actions import TOOLS


def enable_wayland_restore(path):
    source = path.read_text()
    routes = tomllib.loads(source)
    control = routes.get("control", {})
    if control.get("wayland_restore_token") is True:
        return routes
    setting = "wayland_restore_token = true"
    if "control" not in routes:
        updated = source.rstrip("\n") + f"\n\n[control]\n{setting}\n"
    else:
        header = re.search(r'(?m)^[ \t]*\[[ \t]*(?:control|"control"|\'control\')[ \t]*\][ \t]*(?:#.*)?$', source)
        if header is None:
            raise SystemExit("Set wayland_restore_token = true in the DeskDive control table.")
        rest = source[header.end():]
        following = re.search(r"(?m)^[ \t]*\[", rest)
        end = following.start() if following else len(rest)
        section, replaced = re.subn(
            r"""(?m)^([ \t]*(?:wayland_restore_token|"wayland_restore_token"|'wayland_restore_token')[ \t]*=[ \t]*)false(?=[ \t]*(?:#.*)?$)""",
            r"\g<1>true", rest[:end], count=1,
        )
        if not replaced:
            section = f"\n{setting}" + (section if section.startswith("\n") else "\n" + section)
        updated = source[:header.end()] + section + rest[end:]
    routes.setdefault("control", {})["wayland_restore_token"] = True
    if tomllib.loads(updated) != routes:
        raise SystemExit("Could not safely update the DeskDive control table.")
    path = path.resolve()
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(updated)
            output.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    return routes


root = Path(sys.argv[1])
key = os.environ.get("SARVAM_API_KEY") or dotenv_values(root / ".env").get("SARVAM_API_KEY")
if not key or key.strip() in {"", "your_key_here"}:
    raise SystemExit("Set SARVAM_API_KEY in the environment or the project's .env.")
env = {**os.environ, "SARVAM_API_KEY": key.strip()}
subprocess.run(
    ["openclaw", "models", "list", "--refresh", "--provider", "sarvam"],
    env=env, check=True, stdout=subprocess.DEVNULL,
)
plugin = "sarvam-island-fast-actions"
deskdive_tools = [
    "desktop_observe", "desktop_act", "overlay_annotate",
    "session_status", "session_resume", "session_stop",
]
config = {
    "agents": {"defaults": {
        "model": {"primary": "sarvam/sarvam-105b", "fallbacks": []},
        "workspace": str(root),
        "contextInjection": "never",
        "skipBootstrap": True,
        "timeoutSeconds": 45,
    }},
    "plugins": {
        "allow": ["sarvam", plugin],
        "load": {"paths": [f"{root}/openclaw/fast-actions"]},
        "slots": {"memory": "none"},
        "entries": {plugin: {
            "enabled": True,
            "config": {"projectRoot": str(root)},
            "hooks": {
                "allowConversationAccess": True,
                "allowPromptModification": True,
            },
        }},
    },
    "tools": {
        "profile": "full",
        "codeMode": {"enabled": False},
        "toolSearch": False,
        "allow": list(TOOLS),
        "exec": {"security": "deny"},
    },
    "gateway": {
        "mode": "local",
        "port": 18827,
        "bind": "loopback",
        "auth": {"mode": "token"},
        "controlUi": {"enabled": False},
    },
}
deskdive = shutil.which("deskdive")
if deskdive:
    session_args = []
    session = os.environ.get("XDG_SESSION_TYPE")
    if session in {"wayland", "x11"}:
        session_args.extend(["--session", session])
    display_env = {
        name: os.environ[name]
        for name in (
            "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR",
            "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP", "DBUS_SESSION_BUS_ADDRESS",
        )
        if os.environ.get(name)
    }
    config["mcp"] = {"servers": {"deskdive": {
        "command": "bash",
        "args": [str(root / "openclaw/deskdive-mcp.sh"), deskdive, *session_args],
        "env": display_env,
        "transport": "stdio",
        "toolFilter": {"include": deskdive_tools},
        "requestTimeoutMs": 20000,
    }}}
    config["tools"]["allow"].extend(f"deskdive__{name}" for name in deskdive_tools)
    deskdive_config = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "deskdive/deskdive.toml"
    deskdive_config.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        with deskdive_config.open("x") as route_file:
            route_file.write("""[providers.sarvam_vision]
kind = "openai-compatible"
endpoint = "https://api.sarvam.ai/v2"
model = "gemma4"
api_key_env = "SARVAM_API_KEY"

[routing]
speech = "disabled"
brain = "sarvam_vision"
decide = "local"
motor = "direct"
verify = "os"

[control]
model_timeout_secs = 40
wayland_restore_token = true
""")
    except FileExistsError:
        pass
    routes = enable_wayland_restore(deskdive_config)
    brain = routes.get("routing", {}).get("brain")
    if isinstance(brain, str):
        provider = routes.get("providers", {}).get(brain, {})
        vision = config["plugins"]["entries"][plugin]["config"]
        if provider.get("kind") == "ollama" and provider.get("model"):
            vision.update(visionProvider="ollama", visionModel=provider["model"])
        elif (
            provider.get("kind") == "openai-compatible"
            and provider.get("endpoint", "").rstrip("/") == "https://api.sarvam.ai/v2"
            and provider.get("model")
        ):
            vision.update(visionProvider="sarvam", visionModel=provider["model"])
    owner = subprocess.run(
        [deskdive, "daemon", "status", "--json", *session_args],
        env=env, capture_output=True, text=True, timeout=5,
    )
    if owner.returncode:
        started = subprocess.run(
            [deskdive, "daemon", "start", "--json", *session_args],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
        )
        if started.returncode:
            print("DeskDive could not start a supervised owner. Visual tools will stay unavailable.", file=sys.stderr)
with NamedTemporaryFile(mode="w", suffix=".json") as patch:
    json.dump(config, patch)
    patch.flush()
    subprocess.run(["openclaw", "config", "patch", "--file", patch.name], env=env, check=True)
subprocess.run(["openclaw", "config", "validate"], env=env, check=True)
if sys.argv[2] == "--gateway":
    env["SARVAM_ISLAND_TOOL_PATH"] = os.environ.get("PATH", os.defpath)
    os.execvpe("openclaw", [
        "openclaw", "gateway", "run", "--bind", "loopback", "--port", str(config["gateway"]["port"]),
    ], env)
PY
