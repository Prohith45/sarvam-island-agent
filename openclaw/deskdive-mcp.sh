#!/usr/bin/env bash
set -euo pipefail

deskdive="$1"
shift
case "${XDG_SESSION_TYPE:-}" in
    x11|wayland)
        if [[ "${1:-}" == "--session" ]]; then
            shift 2
        fi
        set -- --session "$XDG_SESSION_TYPE" "$@"
        ;;
esac
# A standalone MCP owner lacks the daemon's independent emergency-stop socket.
if ! "$deskdive" daemon status --json "$@" >/dev/null 2>&1; then
    printf '%s\n' 'DeskDive owner unavailable. Run bash openclaw/setup.sh before resuming visual control.' >&2
    exit 1
fi
exec "$deskdive" mcp "$@"
