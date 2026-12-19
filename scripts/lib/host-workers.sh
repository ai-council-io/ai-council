#!/usr/bin/env bash
# shellcheck disable=SC2034  # HOST_WORKERS_PROBLEM and the unit names are read by quickstart.sh
# host-workers.sh — the host processes behind chat, workspace tasks and the knowledge review:
# claude-bridge, agent-job-worker and the local council-agent, run as systemd USER units of the
# person who runs scripts/quickstart.sh. They run on the host, not in compose, because each one runs
# the person's own `claude` with the sign-in in their home.
#
# Where their code comes from depends on where the engine runs. In a checkout: its own .venv, synced
# with uv. In a set scripts/install.sh unpacked (no checkout, no source): an environment built out
# of what the stack's ui serves under /agent/ (scripts/host_runtime.py, OC-7.11), as a developer VM
# builds its agent; the units name it in AI_COUNCIL_HOST_VENV.
#
# Sourced by scripts/quickstart.sh; uses its REPO_ROOT, STACK_DIR, STACK_FILES, log, warn, error
# and get_env. The units only start the launchers (scripts/start-*.sh), which read
# infrastructure/.env themselves: there is one way to start each process, not two.
#
# What it does NOT do:
# * say whether the processes work. It starts them; the System health page asks them and shows
#   the answer.
# * isolate the local agent. It runs task code as this user, and this user can use docker: anyone
#   allowed to start a workspace task on this Council runs code with this user's rights.

HOST_CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}"
HOST_UNIT_DIR="$HOST_CONFIG_DIR/systemd/user"
# The local agent's token (written by scripts/local_agent.py) and name; 600, read by its unit only.
HOST_AGENT_ENV="$HOST_CONFIG_DIR/ai-council/council-agent.env"
HOST_AGENT_UNIT="ai-council-agent.service"
# Bridge and worker start whatever happens to the agent's registration.
HOST_WORKER_UNITS=(ai-council-bridge.service ai-council-agent-job-worker.service)
# Set by host_workers_check when it returns 1.
HOST_WORKERS_PROBLEM=""
# Without a checkout: where scripts/host_runtime.py keeps its bundles, and the venv the units run.
HOST_RUNTIME_DIR="$REPO_ROOT/host-runtime"
HOST_RUNTIME_VENV="$HOST_RUNTIME_DIR/current/venv"

host_workers_from_stack() {
    [[ ! -e "$REPO_ROOT/.git" ]]
}

# The units THIS checkout installed before; a later run rewrites and restarts them. They live in the
# user's home, so another checkout of the same user (a copy, a second clone) may own them: theirs
# are left alone unless --host-workers is asked for here.
host_workers_installed() {
    grep -qxF "WorkingDirectory=$REPO_ROOT" "$HOST_UNIT_DIR/${HOST_WORKER_UNITS[0]}" 2>/dev/null
}

# The checkout the installed units run from, "" when none are installed.
host_workers_owner() {
    local unit="$HOST_UNIT_DIR/${HOST_WORKER_UNITS[0]}"
    [[ -f "$unit" ]] || return 0
    sed -n 's/^WorkingDirectory=//p' "$unit" | head -1
}

# What the host processes need before anything is deployed. Returns 1 with HOST_WORKERS_PROBLEM.
# A claude nobody signed in to is not a stop: the processes start, and chat asks for the sign-in.
host_workers_check() {
    if ! command -v claude >/dev/null; then
        HOST_WORKERS_PROBLEM="claude (Claude Code) not found on PATH — the host processes run it.
Install it (https://docs.claude.com/en/docs/claude-code/setup), sign in with: claude auth login"
        return 1
    fi
    if ! command -v uv >/dev/null; then
        HOST_WORKERS_PROBLEM="uv not found on PATH — the host processes' Python environment is built with it.
Install it: https://docs.astral.sh/uv/getting-started/installation/"
        return 1
    fi
    if ! command -v node >/dev/null; then
        HOST_WORKERS_PROBLEM="node (Node.js) not found on PATH — the local workspace agent installs its browser tool (Playwright MCP) with it.
Install Node.js (https://nodejs.org/en/download), or your distribution's nodejs package"
        return 1
    fi
    if ! command -v npm >/dev/null; then
        HOST_WORKERS_PROBLEM="npm not found on PATH — the local workspace agent installs its browser tool (Playwright MCP) with it.
Install it with Node.js (https://nodejs.org/en/download), or your distribution's npm package"
        return 1
    fi
    if ! systemctl --user show-environment >/dev/null 2>&1; then
        HOST_WORKERS_PROBLEM="systemctl --user does not answer — the host processes run as units of your user.
Run this command from your own login session, not through sudo or su."
        return 1
    fi
    claude auth status >/dev/null 2>&1 \
        || warn "claude is not signed in for $(id -un): chat, workspace tasks and the knowledge review answer
only after you sign in — run: claude auth login"
    return 0
}

# Each process's package into the checkout's .venv, one at a time and before any unit starts: the
# three launchers sync the same .venv, and at the same moment they would undo one another.
# --inexact keeps what another process needs.
host_workers_install_packages() {
    log "Installing the host processes' packages into $REPO_ROOT/.venv"
    local spec
    for spec in "claude-bridge --extra service" "agent-job-worker" "council-agent"; do
        # shellcheck disable=SC2086  # spec is a package name with its own options
        (cd "$REPO_ROOT" && uv sync --frozen --inexact --package $spec >/dev/null) \
            || error "uv could not install ${spec%% *} into $REPO_ROOT/.venv (read the lines above)"
    done
}

# Without a checkout: the environment, built from the stack's /agent/ on the loopback port its ui
# publishes (plain HTTP is served there with and without --tls-cert).
host_workers_install_runtime() {
    local address port
    address="$(docker compose --project-directory "$STACK_DIR" "${STACK_FILES[@]}" port ui 80 | tail -1)" || address=""
    port="${address##*:}"
    [[ "$port" =~ ^[0-9]+$ ]] || error "the stack publishes no port for ui (docker compose port ui 80: ${address:-no answer});
the host processes are built from what it serves"
    log "Building the host processes from what AI Council serves at http://127.0.0.1:$port/agent/"
    python3 "$REPO_ROOT/scripts/host_runtime.py" install \
        --agent-url "http://127.0.0.1:$port/agent/" --dir "$HOST_RUNTIME_DIR" >/dev/null \
        || error "the host processes could not be built from what AI Council serves (the reason is above)"
}

# host_workers_write_unit <unit> <description> <launcher path> [extra [Service] lines…]
# PATH is the one this command runs with: it found claude and uv there, and the person's npx too.
host_workers_write_unit() {
    local unit="$1" description="$2" launcher="$3"
    shift 3
    printf '%s\n' \
        "# Written by scripts/quickstart.sh, and rewritten by every later run of it." \
        "[Unit]" \
        "Description=$description" \
        "After=network-online.target" \
        "StartLimitIntervalSec=0" \
        "" \
        "[Service]" \
        "Type=simple" \
        "WorkingDirectory=$REPO_ROOT" \
        "Environment=\"PATH=${PATH//%/%%}\"" \
        "$@" \
        "ExecStart=$launcher" \
        "Restart=on-failure" \
        "RestartSec=10s" \
        "" \
        "[Install]" \
        "WantedBy=default.target" > "$HOST_UNIT_DIR/$unit"
}

# The launchers are named in full: the installer set is read off the paths this script names.
host_workers_write_units() {
    local venv=()
    host_workers_from_stack && venv=("Environment=AI_COUNCIL_HOST_VENV=$HOST_RUNTIME_VENV")
    mkdir -p "$HOST_UNIT_DIR"
    host_workers_write_unit ai-council-bridge.service \
        "AI Council chat bridge (the UI to your claude)" "$REPO_ROOT/scripts/start-bridge.sh" "${venv[@]}"
    host_workers_write_unit ai-council-agent-job-worker.service \
        "AI Council agent-job worker (knowledge review, ticket and review jobs)" \
        "$REPO_ROOT/scripts/start-agent-job-worker.sh" "${venv[@]}"
    # Exit 2 is a configuration error and exit 3 a refused token: a restart changes neither.
    host_workers_write_unit "$HOST_AGENT_UNIT" \
        "AI Council local workspace agent (runs workspace tasks on this machine)" \
        "$REPO_ROOT/scripts/start-council-agent.sh" "${venv[@]}" \
        "EnvironmentFile=$HOST_AGENT_ENV" \
        "RestartPreventExitStatus=2 3"
}

# --no-host-workers on an install that runs them: stopped, and their units taken away, so that
# nothing runs this checkout's old code against the stack it updates. The agent's token file stays.
host_workers_stop() {
    local units=("${HOST_WORKER_UNITS[@]}" "$HOST_AGENT_UNIT") unit
    log "Stopping the host processes: ${units[*]}"
    systemctl --user disable --now "${units[@]}" \
        || warn "systemctl --user could not stop every host process (the reason is above)"
    for unit in "${units[@]}"; do
        rm -f "$HOST_UNIT_DIR/$unit"
    done
    systemctl --user daemon-reload || true
}

# Enrol this machine as the Council server's own, or renew its token (scripts/local_agent.py). The
# administrator's session comes from the stack itself — whoever can run docker here can read the
# signing key in .env anyway — and travels in the environment, never on a command line.
host_workers_register_agent() {
    local session rc=0
    session="$(docker compose --project-directory "$STACK_DIR" "${STACK_FILES[@]}" exec -T api-gateway \
        python -m api_gateway.operator_session --email "$(get_env AI_COUNCIL_SEED_ADMIN_EMAIL)")" || rc=$?
    (( rc == 0 )) || return "$rc"
    mkdir -p "$(dirname "$HOST_AGENT_ENV")"
    if [[ ! -f "$HOST_AGENT_ENV" ]]; then
        (umask 077; echo "AI_COUNCIL_AGENT_VM_NAME=$(hostname -s)-council" > "$HOST_AGENT_ENV")
    fi
    AIC_SESSION_TOKEN="$session" python3 "$REPO_ROOT/scripts/local_agent.py" register \
        --env-file "$HOST_AGENT_ENV" --name "$(hostname -s)-council"
}

host_workers_agent_has_token() {
    grep -q '^AI_COUNCIL_AGENT_JWT_TOKEN=.' "$HOST_AGENT_ENV" 2>/dev/null
}

# Packages, units, the agent's registration, then (re)start. The agent starts only with a token.
host_workers_run() {
    local units=("${HOST_WORKER_UNITS[@]}") rc owner
    owner="$(host_workers_owner)"
    [[ -z "$owner" || "$owner" == "$REPO_ROOT" ]] \
        || warn "the host processes ran from $owner; from now on they run from $REPO_ROOT"
    if host_workers_from_stack; then
        host_workers_install_runtime
    else
        host_workers_install_packages
    fi
    host_workers_write_units
    log "Registering this machine's workspace agent with AI Council"
    set +e
    host_workers_register_agent
    rc=$?
    set -e
    (( rc == 0 )) || warn "the workspace agent could not be registered (the reason is above).
To finish, run scripts/quickstart.sh --host-workers again once AI Council answers."
    if host_workers_agent_has_token; then
        units+=("$HOST_AGENT_UNIT")
    else
        warn "the workspace agent stays off: it has no token yet — workspace tasks wait for it"
    fi
    systemctl --user daemon-reload
    systemctl --user enable "${units[@]}"
    systemctl --user restart "${units[@]}"
    # Without lingering, user units stop at logout and do not start at boot.
    loginctl enable-linger "$(id -un)" 2>/dev/null \
        || warn "loginctl enable-linger $(id -un) was refused: the host processes stop when you log out
and do not start at boot until it is allowed (ask the machine's administrator)"
    log "Host processes started: ${units[*]}"
}
