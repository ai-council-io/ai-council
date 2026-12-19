#!/usr/bin/env bash
# deploy-stack.sh — upgrade a git-checkout deployment, Qdrant store included.
#
# WHY THIS EXISTS
# ---------------
# `docker compose pull && docker compose up -d` is how the production host
# deploys, and until 2026-08-17 nothing on that path moved the Qdrant store. The
# installer had a careful migration; this path had a comment. A release crossing
# more than one Qdrant minor therefore crash-looped qdrant and took vector-service
# and every analysis down with it.
#
# It now covers THREE stores on the same principle — Qdrant, the application
# PostgreSQL cluster and Temporal's — because a PostgreSQL major change has the
# same shape: only the old server can read its own data directory.
#
# WHY IT IS A SCRIPT AND NOT JUST COMPOSE
# ---------------------------------------
# The export can only be taken from the OLD server, and the old server is the
# first casualty of `compose up`: compose removes a container whose image changed
# during its CREATE phase, BEFORE it starts any dependency. Measured, not assumed
# — a `qdrant-preflight` wired as a dependency of `qdrant` runs with the old
# container already gone.
#
# So the preflight is brought up on its OWN, first, while the previous stack is
# still serving. That is the entire difference between this script and a bare
# `compose up -d`, and it is why the order below is not cosmetic.
#
# Running a bare `compose up -d` anyway is safe, just not automatic: the gate
# refuses the deploy, the old container keeps running, and it prints what to do.
#
# What it does for the person running it, and its options: `scripts/deploy-stack.sh --help`.
#
# Release images: the deploy keeps the release it brings and the one it replaces, and
# removes older release images from this host. Before pulling it needs
# AI_COUNCIL_DEPLOY_MIN_FREE_GB (default 20) GiB free where image layers live; short of
# that it first removes releases neither running nor incoming, then refuses.
set -euo pipefail

GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'; NC='\033[0m'
log()   { echo -e "${GREEN}[deploy] $1${NC}"; }
warn()  { echo -e "${YELLOW}[deploy] WARNING: $1${NC}"; }
error() { echo -e "${RED}[deploy] ERROR: $1${NC}" >&2; exit 1; }

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# The agent-job queue's contract version, read from the source of truth.
#
# `ai-council-agent-jobs` is served by a worker installed on the HOST, outside the
# stack — it needs the vendor Claude OAuth that lives there, so it cannot move into
# compose. This script therefore CANNOT update it, and until now did not say so
# (audit AF-344).
#
# Enumerated over every deploy road before adding this, rather than assumed:
#
#   the release build   does not move the worker, and says so    (audit AF-257)
#   deploy-stack.sh     does not move the worker  <- was silent
#   kit/install.sh      reinstalls and restarts it itself (HOST_UNITS)
#
# So this was the one road that both left the worker behind and told nobody — the
# third instance in this repository of a mechanism serving one channel out of two
# (ADR-068, ADR-094). Read rather than restated: the
# constant is bumped when a worker one release behind can no longer do its job, and a
# hand-copied number here would go stale at exactly the moment it matters.
agent_job_contract_version() {
    sed -n 's/^AGENT_JOB_CONTRACT_VERSION = \([0-9][0-9]*\).*/\1/p' \
        "$REPO_ROOT/packages/shared/src/ai_council_shared/agent_job_contract.py" \
        | head -1
}
STACK_DIR="$REPO_ROOT/infrastructure"
# shellcheck source=lib/stack-steps.sh
source "$REPO_ROOT/scripts/lib/stack-steps.sh"
# shellcheck source=lib/release-images.sh
source "$REPO_ROOT/scripts/lib/release-images.sh"

# The modes this checkout offers are its own: infrastructure/stack-modes (read by
# stack_load_modes, shared with the offline bundle's installer). A release branch writes the table;
# a source tree has none, and then there is no optional part to choose.
DEPLOY_MODES_TABLE="$STACK_DIR/stack-modes"
stack_load_modes "$DEPLOY_MODES_TABLE" || error "$STACK_MODES_FAILURE — nothing was deployed"
DEPLOY_MODES=("${STACK_MODES[@]+"${STACK_MODES[@]}"}")
DEPLOY_CONF="$STACK_DIR/deploy.conf"
DEPLOY_MODES_LIST=$(IFS=,; echo "${DEPLOY_MODES[*]+"${DEPLOY_MODES[*]}"}")
NO_MODES="this checkout has no optional modes"
ASKED_MODES=""
MODES_ASKED=0
DO_PULL=1
DO_BUILD=0
usage() {
    local now mode
    now="not chosen yet — the next deploy takes the modes the running stack has"
    if [[ -f "$DEPLOY_CONF" ]]; then
        now=$(sed -n 's/^MODES="\(.*\)"$/\1/p' "$DEPLOY_CONF" | tail -1)
        now="${now// /,}"
        now="${now:-none} (from infrastructure/deploy.conf)"
    fi
    cat <<HELP
Usage: scripts/deploy-stack.sh [--modes LIST] [--no-pull] [--build]

Deploys the release this checkout is on: pulls its images, moves the data a new
release cannot open as it is, brings the stack up and checks it came up. When a
mode connects AI Council to something after the stack is up, the last lines say
whether it did, and the exit code is 4 when it did not.

Options:
  --modes LIST   the optional parts to run, comma-separated, or "none":
HELP
    for mode in "${DEPLOY_MODES[@]+"${DEPLOY_MODES[@]}"}"; do
        printf '                   %-10s %s\n' "$mode" "$(stack_mode_meaning "$mode")"
    done
    (( ${#DEPLOY_MODES[@]} )) || printf '                   (%s — only "none")\n' "$NO_MODES"
    cat <<HELP
                 A mode left out of LIST is switched off. The choice is kept in
                 infrastructure/deploy.conf, and a deploy without --modes uses it.
  --no-pull      the images are already on this host
  --build        build this checkout's own images here, from its source, instead of
                 pulling them; the images of other vendors are still pulled
  -h, --help     this text

Now: $now

Examples:
  scripts/deploy-stack.sh                            deploy in the modes it runs in
  scripts/deploy-stack.sh --modes ${DEPLOY_MODES_LIST:-none}  with every optional part
  scripts/deploy-stack.sh --modes none               the base stack only

Free disk the pull or the build needs: AI_COUNCIL_DEPLOY_MIN_FREE_GB GiB (default 20), set
in the command's environment.
HELP
}
# The modes there are, as one phrase for a refusal or a hint.
modes_offered() {
    if (( ${#DEPLOY_MODES[@]} )); then echo "the modes are: ${DEPLOY_MODES[*]}"; else echo "$NO_MODES"; fi
}
# --modes a,b names the whole set; `none` is the empty one.
ask_modes() {
    local mode known
    MODES_ASKED=1
    ASKED_MODES=""
    [[ "$1" == "none" ]] && return 0
    for mode in ${1//,/ }; do
        known=0
        [[ " ${DEPLOY_MODES[*]+"${DEPLOY_MODES[*]}"} " == *" $mode "* ]] && known=1
        (( known )) || error "no mode '$mode' — $(modes_offered) (--modes a,b or --modes none)"
        ASKED_MODES="$ASKED_MODES $mode"
    done
}
while [[ $# -gt 0 ]]; do
    case "$1" in
        --modes) [[ $# -ge 2 ]] || error "--modes needs a list: ${DEPLOY_MODES_LIST:+$DEPLOY_MODES_LIST or }none"
                 ask_modes "$2"; shift 2 ;;
        --modes=*) ask_modes "${1#--modes=}"; shift ;;
        --no-pull) DO_PULL=0; shift ;;
        --build) DO_BUILD=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) error "unknown argument: $1 — the stack is chosen by its modes, not by compose files:
--modes ${DEPLOY_MODES_LIST:-none} (or --modes none), --no-pull, --build (see --help)" ;;
    esac
done

# The compose files this checkout's stack is made of: docker-compose.yml and what
# infrastructure/stack-compose-files lists (a release branch, or scripts/quickstart.sh).
stack_listed_files "$STACK_DIR" || error "$STACK_FILES_FAILURE — nothing was deployed"
FILES=("${STACK_FILES[@]}")

MIN_FREE_GB="${AI_COUNCIL_DEPLOY_MIN_FREE_GB:-20}"
[[ "$MIN_FREE_GB" =~ ^[0-9]+$ ]] \
    || error "AI_COUNCIL_DEPLOY_MIN_FREE_GB must be a whole number of GiB, got: $MIN_FREE_GB"

compose() { docker compose --project-directory "$STACK_DIR" "${FILES[@]}" "$@"; }

command -v docker >/dev/null || error "docker not found"
command -v python3 >/dev/null || error "python3 not found — the .env reconcile and the store gates need it"

# --- The modes: remembered, else those the running stack was created with; then the options ---
# Read off the running stack only while nothing is remembered: that is what keeps the first deploy
# after deploy.conf appeared from dropping an overlay the stack runs with. Never `source`d.
# An overlay is recognised by its file NAME: a stack created before the file moved carries the
# old directory in its label.
modes_of_the_running_stack() {
    local project files mode overlay
    project=$(sed -n 's/^name: *//p' "$STACK_DIR/docker-compose.yml" | head -1)
    files=$(docker ps --filter "label=com.docker.compose.project=${project:-ai-council}" \
        --format '{{.Label "com.docker.compose.project.config_files"}}' 2>/dev/null || true)
    files=",${files//$'\n'/,},"
    for mode in "${DEPLOY_MODES[@]+"${DEPLOY_MODES[@]}"}"; do
        overlay=$(stack_mode_overlay "$mode")
        [[ "$files" == *"/${overlay##*/},"* ]] && printf '%s ' "$mode"
    done
    return 0
}
# Read once: also tells a repeat whether the stack is already on the modes it asks for.
RUNNING_MODES="$(modes_of_the_running_stack)"
if (( MODES_ASKED )); then
    MODES="$ASKED_MODES"
    MODES_FROM="given with --modes"
elif [[ -f "$DEPLOY_CONF" ]]; then
    MODES=$(sed -n 's/^MODES="\(.*\)"$/\1/p' "$DEPLOY_CONF" | tail -1)
    MODES_FROM="remembered in $DEPLOY_CONF"
else
    MODES="$RUNNING_MODES"
    MODES_FROM="read off the running stack"
fi
CHOSEN=()
for mode in "${DEPLOY_MODES[@]+"${DEPLOY_MODES[@]}"}"; do
    if [[ " $MODES " == *" $mode "* ]]; then
        overlay="$(dirname "$DEPLOY_MODES_TABLE")/$(stack_mode_overlay "$mode")"
        [[ -f "$overlay" ]] \
            || error "the mode '$mode' adds $overlay ($DEPLOY_MODES_TABLE), which this checkout does not have — nothing was deployed"
        CHOSEN+=("$mode")
        FILES+=(-f "$overlay")
    fi
done
STACK_COMPOSE_HINT="docker compose ${FILES[*]}"
printf '%s\n' "# The modes this deployment runs in, written by scripts/deploy-stack.sh." \
    "# Change them with --modes a,b (or --modes none); $(modes_offered)." \
    "MODES=\"${CHOSEN[*]+"${CHOSEN[*]}"}\"" > "$DEPLOY_CONF"
# Said at the start and again in the summary: the first lines scroll away under a long deploy.
modes_hint() {
    log "Modes: ${CHOSEN[*]:-none} (${MODES_FROM}); the next deploy keeps them. $(modes_offered)"
    log "  to change them: bash scripts/deploy-stack.sh --modes ${DEPLOY_MODES_LIST:-none} (or --modes none)"
}
modes_hint
MODES_FROM="remembered in $DEPLOY_CONF"

# --- .env: what this release needs and the file lacks (ADR-094) ---------------
# Before anything reads .env. A release that introduces a variable used to reach
# production without it — no deploy path wrote new variables, and the bundle's
# installer backfilled three by hand. The reconcile writes what the manifest declares and the
# compose files reference, and never a value that would lock an existing volume out.
if [[ -f "$STACK_DIR/.env" ]]; then
    log "Reconciling $STACK_DIR/.env with env-manifest.json"
    set +e
    stack_reconcile_env "$REPO_ROOT/scripts/env_reconcile.py" "$STACK_DIR/env-manifest.json" \
        "$STACK_DIR/.env" "$STACK_DIR" "${FILES[@]}"
    reconcile_rc=$?
    set -e
    (( reconcile_rc == 0 )) || error "the .env reconcile needs a person (read the lines above) — nothing
was deployed and the running stack is untouched"
else
    warn "no $STACK_DIR/.env — compose defaults apply and nothing was reconciled"
fi

compose config >/dev/null || error "the compose files do not parse — nothing was touched"

# --- Which release arrives, and which one it replaces ------------------------
# Read BEFORE anything starts: the store gates below create containers from the new
# images, and after that the running containers no longer say what ran before.
incoming_refs="$(compose config --images 2>/dev/null || true)"
incoming_release="$(release_images_release_tags <<<"$incoming_refs" | release_images_single)"
mapfile -t image_prefixes < <(release_images_repo_prefixes <<<"$incoming_refs")
running_release="$(compose ps --format '{{.Image}}' 2>/dev/null \
    | release_images_release_tags | release_images_single || true)"
# A repeat of a delivery already done: this release is running in the modes asked for. Neither pull
# nor the store gates nor `up` run again. Another release, another mode set, or --build goes on.
if (( ! DO_BUILD )) && [[ -n "$incoming_release" && "$running_release" == "$incoming_release" ]] \
    && [[ "${CHOSEN[*]+"${CHOSEN[*]}"}" == "${RUNNING_MODES% }" ]]; then
    log "The stack already runs $incoming_release in modes: ${CHOSEN[*]:-none} — nothing to deploy"
    exit 0
fi
if [[ -n "$incoming_release" ]]; then
    log "Release images: deploying ${incoming_release}${running_release:+, replacing ${running_release}}"
else
    log "Release images: these compose files name no release tag, or more than one (a checkout
that builds its own images) — image retention is skipped"
fi

if (( DO_PULL || DO_BUILD )); then
    # Room before the pull or the build, not after it. Short of the floor, the only images that
    # may go are releases that neither run now nor arrive now — and only when both are known.
    make_room_keep=""
    if [[ -n "$incoming_release" && -n "$running_release" ]]; then
        make_room_keep="$incoming_release $running_release"
    fi
    set +e
    release_images_ensure_space "$MIN_FREE_GB" "$make_room_keep" "${image_prefixes[@]}"
    space_rc=$?
    set -e
    (( space_rc == 0 )) || error "not enough free disk to pull or build this release (read the lines
above) — nothing was deployed and the running stack is untouched"
fi
if (( DO_PULL && DO_BUILD )); then
    # A plain pull would ask a registry for this checkout's own images, which no registry has.
    log "Pulling the images of other vendors"
    compose pull --ignore-buildable
elif (( DO_PULL )); then
    log "Pulling images"
    compose pull
fi
# The services compose builds under a name of their own — `image:` beside `build:` — one per line.
# Such an image is what another Dockerfile names in FROM (vector-service on ai-council/vector-base).
services_built_under_their_own_name() {
    compose config --format json | python3 -c '
import json, sys
services = json.load(sys.stdin).get("services", {})
print("\n".join(name for name, service in services.items() if "build" in service and "image" in service))'
}
if (( DO_BUILD )); then
    # Before the store gates: they, and the stack after them, start on what is built here.
    log "Building this checkout's own images from its source"
    # compose builds every image at once, so an image built FROM another of ours would ask a
    # registry for it: the named ones are built first, alone. One level deep — a named image built
    # FROM another named image would need an order this does not give.
    mapfile -t named_builds < <(services_built_under_their_own_name)
    (( ${#named_builds[@]} == 0 )) || compose build "${named_builds[@]}"
    compose build
fi

# --- The stores, while the old servers can still read them -------------------
# Brought up ALONE on purpose, one at a time. Naming a service means compose
# touches only it, so the previous qdrant / postgres / temporal-db containers keep
# running and keep answering — which is the whole reason an export is possible at
# this moment and not at any later one.
#
# A non-zero exit here is a refusal, not a crash: a gate has decided its store
# cannot be carried across safely and has changed nothing. Stopping the deploy is
# the point — the running stack is still the old one, and still healthy.
#
# NOT `up -d`: detached returns the moment the container starts, so the stack came
# up on top of an export that was still running — measured, and the second gate run
# then refused the deploy it was part of. `--exit-code-from` waits for the one-shot
# and propagates its exit code, and streams the log while it works. It takes ONE
# service name, which is why this is a loop and not one invocation.
#
# A gate whose service the compose set does not define is skipped, not failed:
# `-f docker-compose.infra.yml` alone has no temporal-db.
gate_advice() {
    case "$1" in
        qdrant-preflight)
            echo "In particular: do not edit shard_key_mapping.json. It makes qdrant start, report
every collection green, and serve a store that has silently lost 99% of its points." ;;
        *)
            echo "The previous data directory is untouched. If the message above asks for a new
store generation, set it in .env and run this script again with the old stack still up." ;;
    esac
}

defined_services="$(compose config --services 2>/dev/null || true)"
for gate in qdrant-preflight postgres-preflight temporal-db-preflight; do
    grep -qx "$gate" <<<"$defined_services" || continue
    log "Checking the store behind $gate (exports it if this release cannot open it)"
    if ! compose up --exit-code-from "$gate" --abort-on-container-exit "$gate"; then
        error "$gate refused this deploy. NOTHING has been changed and the previous stack
is still running — read the message above before doing anything else.
$(gate_advice "$gate")"
    fi
done

# Prometheus's history, once, from the anonymous volume it lived in to the named one —
# before the `up` below recreates the container on the named volume. Never fatal: the
# history is worth a warning, not a deploy (the old volume stays on disk either way).
set +e
stack_carry_prometheus_history
carry_rc=$?
set -e
(( carry_rc == 0 )) || warn "Prometheus history was not carried over (read the lines above) — the deploy goes on"

log "Starting the stack"
set +e
stack_bring_up --remove-orphans
up_rc=$?
set -e
(( up_rc == 0 )) || error "The stack did not come up: $STACK_UP_FAILURE
Find the cause with 'docker compose ps -a' and 'docker compose logs <service>' in the same -f set, then
run this again: the volumes are untouched, and what is already running stays."

# qdrant-restore is a one-shot and `up -d` returned the moment it started, so its
# result has to be waited for. Reading the status straight after `up` sees a
# container that is still importing and reports nothing — which would make this
# script's last word "Deployed" while a verification was still able to fail.
#
# An import of a large store runs for minutes; the timeout is generous and its
# expiry is a warning, not a failure. The stack is already up either way, and
# vector-service is gated on the restore, so a stall is visible without our help.
restores_clean=1
for restore in qdrant-restore postgres-restore temporal-db-restore; do
    grep -qx "$restore" <<<"$defined_services" || continue
    log "Waiting for $restore to finish"
    waited=0
    state=unknown
    code=unknown
    while :; do
        # `|| true`: an empty read returns 1, and under `set -e` that would abort
        # the deploy over a status probe.
        read -r state code <<<"$(stack_container_state "$restore")" || true
        [[ "$state" == "running" || "$state" == "created" || "$state" == "restarting" ]] || break
        (( waited < 1800 )) || { state=timeout; break; }
        sleep 5; waited=$((waited + 5))
    done

    case "$state:$code" in
        exited:0)  log "$restore complete and verified" ;;
        absent:*)  : ;;   # declared but never created (a partial compose set)
        timeout:*) restores_clean=0
                   warn "$restore is still running after 30 minutes. Watch it with:
  docker compose logs -f $restore" ;;
        *) restores_clean=0
           warn "$restore finished with state=$state exit=$code — the services that depend on
it are held down ON PURPOSE until the data verifies. Read the reason with:
  docker compose logs $restore
The previous generation is untouched: put the matching AI_COUNCIL_*_STORE_GEN back to
its old value and redeploy the previous release to return to it." ;;
    esac
done

# --- Release images this host no longer needs --------------------------------
# The release that arrived and the one it replaced (the way back) stay; older releases
# go. Every image a container still holds stays whatever the list says — `docker rmi`
# without -f is refused for it.
if [[ -n "$incoming_release" ]]; then
    if (( restores_clean )); then
        previous_release="$(release_images_previous "$incoming_release" "$running_release" "${image_prefixes[@]}")"
        log "Keeping the images of ${incoming_release}${previous_release:+ and ${previous_release} (the way back)}"
        set +e
        release_images_prune "$incoming_release $previous_release" "${image_prefixes[@]}"
        prune_rc=$?
        set -e
        (( prune_rc == 0 )) || warn "release image retention could not decide what to remove — nothing was removed"
    else
        warn "a store restore did not verify — kept every release's images: going back may need them"
    fi
fi

# --- the one-shots the stack declares ------------------------------------------
# A service labelled `ai.council.after-up` connects AI Council to something once the
# stack is up (ADR-094). Each verdict is printed LAST, below, and the script exits 4
# when one did not connect: the stack stays up, and the deploy does not say
# "Deployed" and nothing else over a connection that does not work.
stack_run_after_up_one_shots

log "Deployed. Stack status:"
compose ps
modes_hint

# Last, so it is the line still on screen. Compose reached everything above; it did
# not reach this.
log "The host agent-job worker is NOT part of the stack — this deploy did not touch it:"
log "  this release speaks agent-job contract v$(agent_job_contract_version)"
log "  a worker left behind refuses every job on its queue (ticket distill, document"
log "  ingest) with a named error, on each sweep, until it is updated"
log "  see docs/agent-job-worker-deploy.md (section: Contract version)"

# The one-shots' verdicts are the very last thing on screen when there are any.
if (( ${#STACK_ONE_SHOTS[@]} )); then
    set +e
    stack_report_after_up_verdicts
    verdicts_rc=$?
    set -e
    exit "$verdicts_rc"
fi
