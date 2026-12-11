#!/bin/bash
# Start the Claude Code WebSocket bridge on the host.
#
# This service bridges the UI (running in Docker) to the locally-installed
# Claude Code CLI. It must run on the host, not in Docker.
#
# Automatically loads infrastructure/.env to share config with docker-compose.
#
# Usage:
#   bash scripts/start-bridge.sh

set -euo pipefail

cd "$(dirname "$0")/.."

# Load shared .env (same file used by docker-compose)
ENV_FILE="infrastructure/.env"
if [[ -f "$ENV_FILE" ]]; then
    set -a
    # shellcheck disable=SC1090  # the stack's own settings, written by the install engine
    source "$ENV_FILE"
    set +a
fi

# Map shared env vars to bridge-specific vars (bridge uses AI_COUNCIL_BRIDGE_ prefix)
export AI_COUNCIL_BRIDGE_JWT_SECRET="${AI_COUNCIL_BRIDGE_JWT_SECRET:-${AI_COUNCIL_JWT_SECRET:-}}"

# Map Docker volume path (/projects) → host path (AI_COUNCIL_PROJECTS_DIR)
# In docker-compose: ${AI_COUNCIL_PROJECTS_DIR:-..}:/projects:ro
export AI_COUNCIL_BRIDGE_PROJECTS_HOST_DIR="${AI_COUNCIL_BRIDGE_PROJECTS_HOST_DIR:-${AI_COUNCIL_PROJECTS_DIR:-}}"

# Map forge-clone path (/clones) → host path (AI_COUNCIL_CLONES_DIR)
# In docker-compose: ${AI_COUNCIL_CLONES_DIR:-../clones-data}:/clones — the
# orchestrator writes forge checkouts there and (being a bind mount) they show
# up on the host, so the bridge can read forge-project code for AI Chat.
# Only export when AI_COUNCIL_CLONES_DIR is set — otherwise the bridge's own
# default (<repo-root>/clones-data, matching the compose default) applies, so
# forge chat works without any .env config.
if [[ -n "${AI_COUNCIL_CLONES_DIR:-}" ]]; then
    export AI_COUNCIL_BRIDGE_CLONES_HOST_DIR="${AI_COUNCIL_BRIDGE_CLONES_HOST_DIR:-${AI_COUNCIL_CLONES_DIR}}"
fi

echo "Starting Claude Code bridge..."
echo "  Port: ${AI_COUNCIL_BRIDGE_PORT:-9100}"
echo "  Chat model: chosen per project (Settings → AI chat)"
if [[ -n "${AI_COUNCIL_BRIDGE_JWT_SECRET:-}" ]]; then
    echo "  JWT secret: configured (${#AI_COUNCIL_BRIDGE_JWT_SECRET} chars)"
else
    echo "  JWT secret: NOT SET (auth will fail)"
fi
echo "  Auth timeout: ${AI_COUNCIL_BRIDGE_AUTH_TIMEOUT_SECONDS:-2.0}s"
echo "  Max conn/IP: ${AI_COUNCIL_BRIDGE_MAX_CONNECTIONS_PER_IP:-100} (DDoS safeguard)"
echo "  Max sessions/user: ${AI_COUNCIL_BRIDGE_MAX_SESSIONS_PER_USER:-20} (LRU-evicted)"
echo "  Max concurrent: ${AI_COUNCIL_BRIDGE_MAX_CONCURRENT_SESSIONS:-100}"
echo "  Projects dir: ${AI_COUNCIL_BRIDGE_PROJECTS_HOST_DIR:-(not set)}"
echo "  Clones dir: ${AI_COUNCIL_BRIDGE_CLONES_HOST_DIR:-(bridge default: ~/.ai-council/clones)}"
# MCP delivery. Per turn the bridge renders a per-dialog-user MCP config carrying
# a token minted for the connected user (id + role + active company) and spawns
# claude with --strict-mcp-config, so the gateway's RBAC scopes each chat to that
# user's projects. The config dials the bridge's OWN endpoint,
# AI_COUNCIL_BRIDGE_MCP_SERVER_URL (default: mcp-server on this host, the port
# compose publishes). The host's ~/.claude.json registration is NOT read: it
# belongs to the interactive client and names the address that client can reach,
# usually the public one (ADR-090, amendment 2026-10-01). The value in force is
# printed by the bridge itself as `mcp_endpoint` in its "Starting Claude bridge" line.
echo "  MCP endpoint: ${AI_COUNCIL_BRIDGE_MCP_SERVER_URL:-bridge default, printed as mcp_endpoint below}"

# A Council installed without a checkout runs this from the environment scripts/host_runtime.py
# built out of what its stack serves (AI_COUNCIL_HOST_VENV, set by the unit): complete, nothing to sync.
if [[ -n "${AI_COUNCIL_HOST_VENV:-}" ]]; then
    exec "$AI_COUNCIL_HOST_VENV/bin/python" -m claude_bridge.main "$@"
fi

# Bridge service-mode deps (websockets / pyjwt / httpx) live behind the
# `service` extra (see services/claude-bridge/pyproject.toml). Default
# `uv sync` ships only runner-core deps, which keeps council-agent
# installs slim on developer VMs. The bridge __main__ on the host
# requires the extras, so we install them here just before launch —
# idempotent, fast when already satisfied. `--inexact` keeps peer host
# processes intact: bridge + agent-job-worker share one .venv, and a plain
# `uv sync --package` would uninstall the other's deps.
uv sync --package claude-bridge --extra service --inexact >/dev/null

# `--no-sync` so `uv run` doesn't re-narrow the env we just prepared (which would
# drop the `service` extra and every other member).
exec uv run --no-sync python -m claude_bridge.main "$@"
