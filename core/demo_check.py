"""Read-only readiness checks for the Ubuntu voice-agent demo."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from urllib.request import ProxyHandler, build_opener

from dotenv import dotenv_values

from core import agent_bridge
from core.sarvam_voice import ENV_PATH
from skills.fast_actions import TOOLS
from skills import browser_actions


def _command(*args: str, env: dict | None = None, timeout: int = 12) -> str:
    return subprocess.run(
        args, env=env, timeout=timeout, check=True, capture_output=True, text=True,
    ).stdout


def _microphone() -> tuple[bool, str]:
    source = _command("wpctl", "inspect", "@DEFAULT_AUDIO_SOURCE@", timeout=3)
    volume = _command("wpctl", "get-volume", "@DEFAULT_AUDIO_SOURCE@", timeout=3)
    match = re.search(r"Volume:\s+([\d.]+)", volume)
    if 'media.class = "Audio/Source"' not in source or match is None:
        return False, "Default PipeWire input not detected."
    level = float(match[1])
    muted = "[MUTED]" in volume
    return level >= 0.70 and not muted, f"Default input at {level:.0%}{' (muted)' if muted else ''}."


def demo_check(languages: set[str]) -> int:
    key = (os.environ.get("SARVAM_API_KEY") or dotenv_values(ENV_PATH).get("SARVAM_API_KEY") or "").strip()
    config_path = agent_bridge.STATE / "openclaw.json"
    try:
        config = json.loads(config_path.read_text())
    except (OSError, ValueError):
        config = {}
    env = {**os.environ, "OPENCLAW_STATE_DIR": str(agent_bridge.STATE), "OPENCLAW_CONFIG_PATH": str(config_path)}
    if key:
        env["SARVAM_API_KEY"] = key

    def gateway() -> tuple[bool, str]:
        port = int(config["gateway"]["port"])
        opener = build_opener(ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/readyz", timeout=2) as response:
            ready = json.load(response).get("ready")
        model = config["agents"]["defaults"]["model"]["primary"]
        catalog = json.loads(_command("openclaw", "models", "list", "--provider", "sarvam", "--json", env=env))
        available = any(item.get("key") == agent_bridge.MODEL and item.get("available") for item in catalog["models"])
        if ready and model == agent_bridge.MODEL and available:
            return True, f"Ready on loopback with {agent_bridge.MODEL}."
        return False, f"Expected a ready gateway with {agent_bridge.MODEL}."

    def tier_zero() -> tuple[bool, str]:
        started = perf_counter()
        result = agent_bridge.handle_user_command("calculate 7 + 5", speak=False)
        elapsed = (perf_counter() - started) * 1000
        # The bridge calls the same pre-agent gate used by real microphone turns.
        if not agent_bridge.is_blocked_command("sudo rm -rf /"):
            return False, "The destructive command guard did not match."
        refused = agent_bridge.handle_user_command("sudo rm -rf /", speak=False)
        ok = elapsed < 100 and result["tool_used"] == "desktop_script" and "12" in result["reply"]
        ok = ok and refused["tool_used"] is None and "refused" in refused["reply"]
        return ok, f"Local calculation took {elapsed:.1f} ms. Destructive command refused."

    def tier_one() -> tuple[bool, str]:
        inspection = json.loads(_command(
            "openclaw", "plugins", "inspect", "sarvam-island-fast-actions", "--runtime", "--json", env=env,
        ))
        registered = {name for tool in inspection["tools"] for name in tool["names"]}
        enabled = set(config["tools"]["allow"])
        if missing := set(TOOLS) - (registered & enabled):
            return False, "Missing " + ", ".join(sorted(missing)) + "."
        if not shutil.which("google-chrome"):
            return False, "Install Google Chrome for the CDP browser tools."
        if not callable(browser_actions.sync_playwright):
            return False, "Install the Playwright package in the project venv."
        return True, f"All {len(TOOLS)} tools loaded, including four Chrome CDP actions."

    def deskdive() -> tuple[bool, str]:
        server = config["mcp"]["servers"]["deskdive"]
        enabled = set(config["tools"]["allow"])
        args = server["args"]
        owner = json.loads(_command(
            args[1], "session", "status", "--json", *args[2:],
            env={**env, **server.get("env", {})}, timeout=5,
        ))
        if owner["status"]["session"]["state"] != "ready":
            return False, "DeskDive session is not ready. Resume it locally before the demo."
        # Probe transport and tool discovery without calling any screen tools or
        # changing the gateway's configuration or runtime state.
        with TemporaryDirectory(prefix="sarvam-mcp-check-") as directory:
            probe = Path(directory) / "openclaw.json"
            probe.write_text(json.dumps({"mcp": {"servers": {"deskdive": server}}}))
            isolated = {**env, "OPENCLAW_STATE_DIR": directory, "OPENCLAW_CONFIG_PATH": str(probe)}
            result = json.loads(_command("openclaw", "mcp", "probe", "deskdive", "--json", env=isolated, timeout=20))
        if set(result["tools"]) != agent_bridge.DESKDIVE_TOOLS or not agent_bridge.DESKDIVE_TOOLS <= enabled:
            return False, "Expected only the DeskDive observation tool."
        return True, "Observation tool available."

    functions = [
        ("PipeWire microphone", _microphone, "Check the default source with wpctl."),
        ("OpenClaw warm gateway", gateway, "Start it with bash openclaw/setup.sh --gateway."),
        ("Tier 0 shortcuts", tier_zero, "Local calculation or destructive-command check failed."),
        ("Tier 1 productivity", tier_one, "Reload the fast-actions plugin with openclaw/setup.sh."),
        ("DeskDive MCP", deskdive, "Check the DeskDive binary, display session, and MCP configuration."),
    ]
    def check(function, failure: str) -> tuple[bool, str]:
        try:
            return function()
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            return False, failure

    with ThreadPoolExecutor(max_workers=len(functions)) as pool:
        jobs = [pool.submit(check, function, failure) for _, function, failure in functions]
        checks = [("Sarvam API key", key not in {"", "your_key_here"}, "Use the local .env or environment.")]
        checks.extend((name, *job.result()) for (name, _, _), job in zip(functions, jobs))
    codes = languages - {"auto"}
    checks.append(("Sarvam languages", codes == agent_bridge.BULBUL_LANGUAGES and "auto" in languages,
                   f"{len(codes)} configured plus automatic code-mix."))
    for label, ok, detail in checks:
        color = ("\033[32m" if ok else "\033[31m") if sys.stdout.isatty() else ""
        reset = "\033[0m" if color else ""
        if label == "Sarvam API key" and ok:
            detail = "Configured."
        print(f"{color}[{'PASS' if ok else 'FAIL'}]{reset} {label} — {detail}")
    return 0 if all(ok for _, ok, _ in checks) else 1
