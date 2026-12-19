#!/usr/bin/env bash
# start-council-agent.sh — start the council-agent daemon on this machine
# (foreground) against a locally-running Council docker stack.
#
# Purpose: run the workspace feature (mentor/worker, conventions, knowledge, MCP)
# for ANY Council-registered project on your own machine, without provisioning a
# VM. The mentor/worker loop runs against the local stack and the agent clones
# each task into an isolated $HOME work tree. A notable special case is
# dogfooding — developing Council itself inside its own workspace.
#
# How this differs from install-council-agent.sh (the VM provisioner):
#   - runs as the current $USER, NOT a dedicated system user
#   - foreground process, NO systemd unit / supervision
#   - all state under $HOME, NOT /opt /var/lib /etc
#   - NO MTU/netplan tuning, NO blue/green updater, NO boot-guard
# It is a thin launcher: the agent itself is fully env-driven (see
# services/council-agent/src/council_agent/config.py), so this script only sets
# the right AI_COUNCIL_AGENT_* vars and execs the console script.
#
# Prerequisites:
#   1. `uv sync --all-packages` — builds <repo>/.venv with the `council-agent`
#      console script.
#   2. The local Council stack is up:
#        docker compose -f infrastructure/docker-compose.yml up -d
#      (agent-gateway on localhost:50100, mcp-server on localhost:8090,
#       api-gateway on localhost:8000).
#      No MCP env export needed — this script tells the agent to own its MCP
#      path (AI_COUNCIL_AGENT_MCP_CONFIG_PATH), overriding the orchestrator.
#   3. You are logged into the `claude` CLI — the agent spawns it per task.
#   4. A vm_agent JWT from Settings -> Developer VMs -> Enrol. You do NOT place
#      it manually: on first run the script prompts for it and saves it to
#      ~/.config/council-agent/token (chmod 600), so later runs need nothing.
#      Non-interactive alternatives: --token <JWT>, $AI_COUNCIL_AGENT_JWT_TOKEN,
#      or pre-writing the token file. Run with --enrol-help for the enrol curl.
#
# Usage: bash scripts/start-council-agent.sh [--token <JWT>] [--enrol-help]
set -euo pipefail

# --- Resolve repo root from this script's location (repo-root scripts/) -------
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

# --- Tunables (env-overridable; sensible localhost defaults) ------------------
# AI_COUNCIL_HOST_VENV: a Council installed without a checkout, whose unit names the environment
# scripts/host_runtime.py built from what its stack serves.
VENV="${COUNCIL_AGENT_VENV:-${AI_COUNCIL_HOST_VENV:-${REPO_ROOT}/.venv}}"
AGENT_BIN="${VENV}/bin/council-agent"

STATE_DIR="${COUNCIL_AGENT_STATE_DIR:-${HOME}/.local/share/council-agent}"
# Keep the MCP config path in lock-step with what the orchestrator was told to
# send (the env var the stack reads). Default to a $HOME path so neither side
# needs a root-owned /var/lib directory.
LOCAL_MCP_PATH="${AI_COUNCIL_WORKSPACE_MCP_CONFIG_PATH:-${STATE_DIR}/mcp.json}"

COUNCIL_HOST="${AI_COUNCIL_AGENT_COUNCIL_HOST:-localhost:50100}"
MCP_URL="${COUNCIL_MCP_URL:-http://localhost:8090/mcp}"
API_URL="${COUNCIL_API_URL:-http://localhost:8000}"
VM_HOST="${AI_COUNCIL_AGENT_VM_HOST:-host.docker.internal}"
VM_NAME="${AI_COUNCIL_AGENT_VM_NAME:-$(hostname)-local-dev}"
LOG_LEVEL="${AI_COUNCIL_AGENT_LOG_LEVEL:-INFO}"
TOKEN_FILE="${COUNCIL_AGENT_TOKEN_FILE:-${HOME}/.config/council-agent/token}"
HOOKS_LINK="${HOME}/.claude/hooks/ai-council-conventions"
HOOKS_SRC="${REPO_ROOT}/scripts/hooks/ai-council-conventions"

log()  { printf '\033[1;36m[local-agent]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[local-agent] WARNING:\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31m[local-agent] ERROR:\033[0m %s\n' "$*" >&2; exit 1; }

save_token() {
  # Persist the JWT to the token file, owner-only (it is a long-lived bearer
  # secret). Creates the parent dir if missing (without touching the mode of any
  # pre-existing dir). The next run reads it back, so the user lands the token
  # exactly once — the local analogue of the VM install command baking it into
  # config.env.
  mkdir -p "$(dirname "${TOKEN_FILE}")"
  ( umask 077; printf '%s\n' "$1" > "${TOKEN_FILE}" )
  chmod 600 "${TOKEN_FILE}"
}

enrol_help() {
  cat <<EOF
To enrol this machine as a developer VM and obtain a vm_agent JWT:

  A) UI:  open Council -> Settings -> Developer VMs -> Enrol, copy the token.

  B) curl (replace EMAIL/PASSWORD; needs a session login first):
       SESSION=\$(curl -fsS -X POST ${API_URL}/api/v1/auth/login \\
         -H 'content-type: application/json' \\
         -d '{"email":"EMAIL","password":"PASSWORD"}' | jq -r .access_token)
       curl -fsS -X POST ${API_URL}/api/v1/vms \\
         -H "authorization: Bearer \$SESSION" -H 'content-type: application/json' \\
         -d '{"name":"${VM_NAME}","scopes":["exec","dev_server","analysis"],"expires_days":365}' \\
         | jq -r .token > "${TOKEN_FILE}"

Then re-run this script. The token lives up to 365 days (no auto-rotation).
EOF
}

# --- CLI args (token can also come from env, the token file, or a prompt) -----
CLI_TOKEN=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --enrol-help) enrol_help; exit 0 ;;
    --token)      shift; CLI_TOKEN="${1:-}" ;;
    --token=*)    CLI_TOKEN="${1#--token=}" ;;
    -h|--help)
      printf 'Usage: bash scripts/start-council-agent.sh [--token <JWT>] [--enrol-help]\n'
      printf 'Token order: --token > $AI_COUNCIL_AGENT_JWT_TOKEN > %s > interactive prompt.\n' "${TOKEN_FILE}"
      exit 0 ;;
    *) die "unknown argument: $1 (try --help or --enrol-help)" ;;
  esac
  shift
done

# --- 1. Ensure the workspace venv has the agent console scripts ---------------
# Self-heal, don't just fail: ``uv run`` (used for tests/lint/pyright) re-syncs
# the venv WITHOUT --all-packages, which prunes workspace members and removes
# the council-agent console script. So it going missing between runs is routine,
# not a real breakage — re-install via the documented sync rather than dying.
# (See AI Council MEMORY: always ``--all-packages``.)
# Only the checkout's own .venv is synced: a given environment is complete or broken, not stale.
if [[ ! -x "${AGENT_BIN}" && "${VENV}" == "${REPO_ROOT}/.venv" ]]; then
  if command -v uv >/dev/null 2>&1; then
    log "agent console scripts missing — running 'uv sync --all-packages' to (re)install workspace members"
    ( cd "${REPO_ROOT}" && uv sync --all-packages ) \
      || die "uv sync --all-packages failed — build the workspace manually, then re-run."
  fi
fi
if [[ ! -x "${AGENT_BIN}" ]]; then
  die "council-agent console script still not found in ${VENV}/bin after sync.
       Expected: ${AGENT_BIN}
       Try manually:  uv sync --all-packages"
fi

# --- 2. Resolve the vm_agent JWT ----------------------------------------------
# Order: --token > env > token file > interactive prompt. A token from --token or
# the prompt is persisted (chmod 600) so subsequent runs are zero-friction.
JWT="${CLI_TOKEN:-${AI_COUNCIL_AGENT_JWT_TOKEN:-}}"
if [[ -n "${CLI_TOKEN}" ]]; then
  save_token "${JWT}"
  log "saved token -> ${TOKEN_FILE}"
fi
if [[ -z "${JWT}" && -r "${TOKEN_FILE}" ]]; then
  JWT="$(tr -d '[:space:]' < "${TOKEN_FILE}")"
fi
if [[ -z "${JWT}" ]]; then
  if [[ -t 0 ]]; then
    # Interactive first run: paste once, remember. -s hides the secret.
    warn "no vm_agent JWT found yet."
    enrol_help
    echo
    printf '\033[1;36m[local-agent]\033[0m paste enrolment token (hidden), Ctrl-C to abort: ' >&2
    read -r -s JWT || true
    echo >&2
    JWT="$(printf '%s' "${JWT}" | tr -d '[:space:]')"
    [[ -z "${JWT}" ]] && die "no token entered."
    save_token "${JWT}"
    log "saved token -> ${TOKEN_FILE} (won't ask again)"
  else
    warn "no vm_agent JWT (no --token, no AI_COUNCIL_AGENT_JWT_TOKEN, no ${TOKEN_FILE}); stdin is not a TTY so cannot prompt."
    echo
    enrol_help
    exit 1
  fi
fi

# --- 3. Create $HOME-local state dirs -----------------------------------------
mkdir -p "${STATE_DIR}/dev" "${STATE_DIR}/update" "${STATE_DIR}/health"
mkdir -p "$(dirname "${LOCAL_MCP_PATH}")" "$(dirname "${TOKEN_FILE}")"

# --- 4. Browser tool and the MCP config the orchestrator points sessions at ----
# Mirrors install-council-agent.sh's template, retargeted at the local stack.
#
# Playwright MCP (headless browser for workspace tasks) runs from a directory of its own under the
# state dir, installed once with the person's npm — no root, no global npm (OC-7.16). The agent
# reconciles its `playwright` entry to the `playwright-mcp` launcher; the exported PATH and
# PLAYWRIGHT_BROWSERS_PATH reach the agent and the vendor CLI it starts.
# A unit that ships the browser (host-runtime) names it in AI_COUNCIL_AGENT_BROWSER_MCP_COMMAND:
# nothing is installed here and the agent owns the entry (reconcile_shipped_browser).
PLAYWRIGHT_MCP_VERSION="${PLAYWRIGHT_MCP_VERSION:-0.0.76}"
BROWSER_DIR="${COUNCIL_AGENT_BROWSER_DIR:-${STATE_DIR}/browser}"
BROWSER_OUTPUT_DIR="${COUNCIL_AGENT_BROWSER_OUTPUT_DIR:-${STATE_DIR}/browser-output}"
BROWSER_MCP="${BROWSER_DIR}/node_modules/.bin/playwright-mcp"
PLAYWRIGHT_MCP_ENTRY=""
if [[ -n "${AI_COUNCIL_AGENT_BROWSER_MCP_COMMAND:-}" ]]; then
  log "browser tool: the shipped runtime names it (${AI_COUNCIL_AGENT_BROWSER_MCP_COMMAND})"
elif ! command -v node >/dev/null 2>&1 || ! command -v npm >/dev/null 2>&1; then
  warn "Node.js and npm not found on PATH — the workspace browser tool (Playwright MCP) is not installed;
       install Node.js and re-run this script (browser e2e will fail)"
else
  if [[ "$(cat "${BROWSER_DIR}/VERSION" 2>/dev/null || true)" != "${PLAYWRIGHT_MCP_VERSION}" ]] \
     || [[ ! -x "${BROWSER_MCP}" ]]; then
    log "installing Playwright MCP ${PLAYWRIGHT_MCP_VERSION} -> ${BROWSER_DIR}"
    if npm install --prefix "${BROWSER_DIR}" --no-audit --no-fund --no-save \
         "@playwright/mcp@${PLAYWRIGHT_MCP_VERSION}" >/dev/null 2>&1 && [[ -x "${BROWSER_MCP}" ]]; then
      printf '%s\n' "${PLAYWRIGHT_MCP_VERSION}" > "${BROWSER_DIR}/VERSION"
    else
      warn "Playwright MCP could not be installed (network?) — browser tasks will fail; re-run this script once it is reachable"
    fi
  fi
  if [[ -x "${BROWSER_MCP}" ]]; then
    export PATH="${BROWSER_DIR}/node_modules/.bin:${PATH}"
    export PLAYWRIGHT_BROWSERS_PATH="${BROWSER_DIR}/ms-playwright"
    if ! compgen -G "${PLAYWRIGHT_BROWSERS_PATH}/chromium-*" >/dev/null; then
      log "chromium for Playwright MCP is missing — downloading once (matching the MCP server's revision)"
      "${BROWSER_MCP}" install-browser chromium >/dev/null 2>&1 \
        || warn "chromium download failed (network?) — re-run '${BROWSER_MCP} install-browser chromium' or browser e2e will fail"
    fi
    mkdir -p "${BROWSER_OUTPUT_DIR}"
    # --browser chromium: @playwright/mcp defaults to the `chrome` CHANNEL (branded Google Chrome),
    # which isn't installed on a server — force chromium.
    PLAYWRIGHT_MCP_ENTRY=",
    \"playwright\": {
      \"command\": \"playwright-mcp\",
      \"args\": [\"--headless\", \"--no-sandbox\", \"--isolated\", \"--browser\", \"chromium\", \"--output-dir\", \"${BROWSER_OUTPUT_DIR}\"]
    }"
  fi
fi
# The mcp-server forwards the caller's Authorization header to api-gateway
# (per-user auth — no shared server token), so embed the vm_agent JWT here; the
# gateway scopes every MCP call to the VM owner. Inlined by the shell (unquoted
# heredoc) — Claude's --mcp-config does not expand ${VAR}.
cat > "${LOCAL_MCP_PATH}" <<MCPJSON
{
  "mcpServers": {
    "ai-council": {
      "type": "http",
      "url": "${MCP_URL}",
      "headers": {
        "Authorization": "Bearer ${JWT}"
      }
    }${PLAYWRIGHT_MCP_ENTRY}
  }
}
MCPJSON
chmod 600 "${LOCAL_MCP_PATH}"  # embeds the JWT — owner-only
log "wrote MCP config -> ${LOCAL_MCP_PATH} (url=${MCP_URL}${PLAYWRIGHT_MCP_ENTRY:+ + playwright})"
# The agent OWNS its MCP path: it tells the agent to use exactly the file we just
# wrote, overriding whatever path the orchestrator sends. This removes the old
# footgun (having to export AI_COUNCIL_WORKSPACE_MCP_CONFIG_PATH for the docker
# stack, or every turn silently fails with "MCP config file not found"). Now the
# host-dev path and the orchestrator agree out-of-box, no extra exports.
export AI_COUNCIL_AGENT_MCP_CONFIG_PATH="${LOCAL_MCP_PATH}"

# --- 5. Convention hooks (optional) -------------------------------------------
# The agent resolves convention hooks at ~/.claude/hooks/ai-council-conventions
# (council_agent dispatcher). If absent and the in-repo package is present, link
# it (read-only use — the .sh scripts only READ config.json). Never edit the
# committed config.json from here (it would dirty git); the token is the dev's
# call. Missing/inert hooks degrade gracefully to no hooks (permission gating is
# the control protocol's job, not a hook).
if [[ -e "${HOOKS_LINK}" ]]; then
  log "convention hooks present -> ${HOOKS_LINK} (reused)"
elif [[ -d "${HOOKS_SRC}" ]]; then
  mkdir -p "$(dirname "${HOOKS_LINK}")"
  ln -s "${HOOKS_SRC}" "${HOOKS_LINK}"
  log "linked convention hooks ${HOOKS_LINK} -> ${HOOKS_SRC}"
  warn "convention delivery needs an api_token in ${HOOKS_SRC}/config.json (REST is auth-required).
       That file is committed — to enable authed conventions without dirtying git,
       replace the symlink with a private copy and set api_token to your VM JWT.
       Until then the workspace runs without convention delivery (not a blocker)."
else
  warn "no convention hooks at ${HOOKS_LINK} and none in repo (${HOOKS_SRC}); conventions off."
fi

# --- 6. Exec the daemon in the foreground -------------------------------------
log "starting council-agent (vm_name=${VM_NAME})"
log "  council_host=${COUNCIL_HOST}  vm_host=${VM_HOST}  work_dir=${STATE_DIR}/dev"
log "  Ctrl-C to stop. Watch Settings -> Developer VMs for 'online'."

export AI_COUNCIL_AGENT_JWT_TOKEN="${JWT}"
export AI_COUNCIL_AGENT_COUNCIL_HOST="${COUNCIL_HOST}"
export AI_COUNCIL_AGENT_VM_NAME="${VM_NAME}"
export AI_COUNCIL_AGENT_VM_HOST="${VM_HOST}"
export AI_COUNCIL_AGENT_LOG_LEVEL="${LOG_LEVEL}"
export AI_COUNCIL_AGENT_WORK_DIR="${STATE_DIR}/dev"
export AI_COUNCIL_AGENT_UPDATE_DIR="${STATE_DIR}/update"
export AI_COUNCIL_AGENT_HEALTH_DIR="${STATE_DIR}/health"
# Live mentor supervision (workspace dual-session). On by default for local
# dogfooding; set AI_COUNCIL_AGENT_MENTOR_LIVE=false to disable. Each worker
# MUTATION (Write/Edit/Bash) triggers a mentor claude -p check that can block it
# with a correction; reads (Read/Grep/Glob) flow free.
export AI_COUNCIL_AGENT_MENTOR_LIVE="${AI_COUNCIL_AGENT_MENTOR_LIVE:-true}"
log "  mentor_live=${AI_COUNCIL_AGENT_MENTOR_LIVE}"

exec "${AGENT_BIN}"
