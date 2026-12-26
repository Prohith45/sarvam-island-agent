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
import shutil
import subprocess
import sys
from tempfile import NamedTemporaryFile
import tomllib

from dotenv import dotenv_values

root = Path(sys.argv[1])
key = os.environ.get("SARVAM_API_KEY") or dotenv_values(root / ".env").get("SARVAM_API_KEY")
if not key or not key.strip():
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
        "allow": ["play_youtube", "open_app", "open_url", "run_safe_command"],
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
    args = ["mcp"]
    session = os.environ.get("XDG_SESSION_TYPE")
    if session in {"wayland", "x11"}:
        args.extend(["--session", session])
    display_env = {
        name: os.environ[name]
        for name in (
            "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR",
            "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP", "DBUS_SESSION_BUS_ADDRESS",
        )
        if os.environ.get(name)
    }
    config["mcp"] = {"servers": {"deskdive": {
        "command": deskdive,
        "args": args,
        "env": display_env,
        "transport": "stdio",
        "toolFilter": {"include": deskdive_tools},
        "requestTimeoutMs": 20000,
    }}}
    config["tools"]["allow"].extend(f"deskdive__{name}" for name in deskdive_tools)
    deskdive_config = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "deskdive/deskdive.toml"
    if deskdive_config.is_file():
        routes = tomllib.loads(deskdive_config.read_text())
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
