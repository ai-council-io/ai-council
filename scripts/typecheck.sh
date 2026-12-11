#!/usr/bin/env bash
# Whole-repo pyright, the fast way. Use this instead of `uv run pyright`.
#
# Two hard-won lessons baked in (2026-07-20):
#   1. `uv run pyright` can silently block on the uv project lock while
#      long-lived `uv run` services (agent-job-worker, claude-bridge) hold it —
#      the venv binary needs no lock, so call it directly.
#   2. pyright is single-threaded by default; on a multi-core machine
#      `--threads` cuts a full run from tens of minutes to a few.
#
# Keep `[tool.pyright].exclude` in pyproject.toml honest: build artifacts with
# stray Python inside (e.g. dist/ offline kits carrying a .winrm-venv full of
# third-party site-packages) silently join the analysis set and blow the
# runtime up by an order of magnitude.
set -euo pipefail

cd "$(dirname "$0")/.."

if [[ ! -x .venv/bin/pyright ]]; then
    echo "error: .venv/bin/pyright not found — run 'uv sync --all-packages' first" >&2
    exit 1
fi

# Half the cores, not all-but-four. `nproc - 4` is 75% of a 16-core box and
# saturating the CPU here is not free: on the machine this was tuned on it
# drops the network, which takes the forge and every container with it. Half
# still runs the whole repo in well under a minute. Override deliberately with
# AI_COUNCIL_TYPECHECK_THREADS when the machine is yours alone.
THREADS=${AI_COUNCIL_TYPECHECK_THREADS:-$(( $(nproc) > 2 ? $(nproc) / 2 : 1 ))}
exec nice -n 10 .venv/bin/pyright --threads "$THREADS" "$@"
