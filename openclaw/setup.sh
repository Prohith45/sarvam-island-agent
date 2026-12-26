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
import subprocess
import sys
from tempfile import NamedTemporaryFile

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
