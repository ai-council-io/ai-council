#!/bin/bash
# Start the AI Council agent-job worker on the host (ADR-055).
#
# Host-side Temporal worker that runs a headless `claude -p` agent for internal
# service jobs: ticket distillation, review groups and the second pass, the
# knowledge review, branch-name suggestions. It prints the list it actually
# registered at start ("Registered N host activities") — trust that line over
# this comment.
#
# While it is down those jobs are not kept for later: each dispatch waits one
# minute for a worker and fails (OUT_OF_BAND_PICKUP_BUDGET). How to tell it is
# down: docs/agent-job-worker-deploy.md.
# It must run on the host, not in Docker, because it needs the locally-installed
# `claude` CLI with a live vendor OAuth login (~/.claude) — same as the bridge.
#
# It holds NO Council secret: the orchestrator mints the owner-scoped MCP token
# in-stack and passes it in with each job. So there is nothing to
# configure beyond where Temporal and claude live — all defaulted.
#
# Automatically loads infrastructure/.env to share config with docker-compose.
#
# Usage:
#   bash scripts/start-agent-job-worker.sh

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

# Temporal is published on LOOPBACK ONLY (ADR-237). The Windows scan worker no longer
# polls it — its queue is served by the scan relay inside the stack — so no off-host
# component needs the port, and `AI_COUNCIL_SCAN_VM_BIND` no longer moves Temporal
# (SonarQube is the one endpoint it still moves). This worker runs on THIS host, so
# `127.0.0.1:7233` is where it dials. An explicit AI_COUNCIL_TEMPORAL_HOST still wins
# (a remote Temporal is a deliberate override).
export AI_COUNCIL_TEMPORAL_HOST="${AI_COUNCIL_TEMPORAL_HOST:-127.0.0.1:7233}"

# Where the local `claude` CLI lives (needs vendor OAuth in this user's ~/.claude).
export AI_COUNCIL_CLAUDE_BINARY="${AI_COUNCIL_CLAUDE_BINARY:-$(command -v claude || echo claude)}"

echo "Starting agent-job worker..."
echo "  Temporal:     ${AI_COUNCIL_TEMPORAL_HOST}"
echo "  Task queue:   ${AI_COUNCIL_TASK_QUEUE:-ai-council-agent-jobs} (dedicated host-jobs queue)"
echo "  Model:        ${AI_COUNCIL_CLAUDE_MODEL:-claude-sonnet-5}"
if [[ -x "${AI_COUNCIL_CLAUDE_BINARY}" ]] || command -v "${AI_COUNCIL_CLAUDE_BINARY}" >/dev/null 2>&1; then
    echo "  claude:       ${AI_COUNCIL_CLAUDE_BINARY} ✓"
else
    echo "  claude:       ${AI_COUNCIL_CLAUDE_BINARY} — WARNING: not found/executable."
    echo "    Install the Claude CLI and log in (vendor OAuth) under this user first."
fi
echo "  Council secret: not needed here (each job's token is minted in-stack by orchestrator)"

# A Council installed without a checkout runs this from the environment scripts/host_runtime.py
# built out of what its stack serves (AI_COUNCIL_HOST_VENV, set by the unit): complete, nothing to sync.
if [[ -n "${AI_COUNCIL_HOST_VENV:-}" ]]; then
    exec "$AI_COUNCIL_HOST_VENV/bin/python" -m agent_job_worker "$@"
fi

# Ensure the worker package + its deps are in the repo venv. `--inexact` is
# CRITICAL: bridge and worker share one .venv on the host, and a plain
# `uv sync --package` makes the env EXACT (uninstalling the bridge + every other
# member). `--inexact` adds what's missing without removing anything else.
uv sync --package agent-job-worker --inexact >/dev/null

# `--no-sync` so `uv run` doesn't re-narrow the env we just prepared.
exec uv run --no-sync python -m agent_job_worker "$@"
