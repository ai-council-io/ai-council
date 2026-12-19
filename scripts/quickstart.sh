#!/usr/bin/env bash
# quickstart.sh — install AI Council from this checkout on prebuilt images, or update it; with
# --from-source, on images built here from this checkout's source.
#
# One road, not two: this script does only what a first install needs and an update does not
# — check the machine, write the first values of infrastructure/.env, list the overlays of the
# stack — and then hands the deploy itself to scripts/deploy-stack.sh (secrets, free disk,
# pull, the store gates, bring-up). Run it again and it is an update: .env is kept, no question
# is asked, no secret is regenerated.
#
# It also runs the host processes behind chat, workspace tasks and the knowledge review
# (scripts/lib/host-workers.sh) — from this checkout, or, in a set scripts/install.sh unpacked, built
# from what the deployed stack serves — unless --no-host-workers declines them; every later run
# rewrites and restarts them. A choice given by option is kept in .env (AI_COUNCIL_HOST_WORKERS).
#
# On prebuilt images it never builds one: docker-compose.images.yml takes `build:` away, so a
# missing image fails the deploy instead of compiling it here. --from-source is the other road: the
# images overlay is not listed, and deploy-stack.sh --build pulls only other vendors' images and
# builds the rest from this checkout — none of this project's images comes from a registry.
#
# Usage and options: scripts/quickstart.sh --help.
set -euo pipefail

GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'; NC='\033[0m'
log()   { echo -e "${GREEN}[quickstart] $1${NC}"; }
warn()  { echo -e "${YELLOW}[quickstart] WARNING: $1${NC}"; }
error() { echo -e "${RED}[quickstart] ERROR: $1${NC}" >&2; exit 1; }

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STACK_DIR="$REPO_ROOT/infrastructure"
# shellcheck source=lib/stack-steps.sh
source "$REPO_ROOT/scripts/lib/stack-steps.sh"
# shellcheck source=lib/host-workers.sh
source "$REPO_ROOT/scripts/lib/host-workers.sh"
ENV_FILE="$STACK_DIR/.env"
STACK_FILES_LIST="$STACK_DIR/stack-compose-files"
IMAGES_OVERLAY="docker-compose.images.yml"
TLS_OVERLAY="docker-compose.tls.yml"
# `!reset` in the images overlay is read from compose 2.24 on; an older compose would merge
# `build:` back in and build from source without a word.
MIN_COMPOSE="2.24.0"
# The least machine the stack runs on is one of 8 GB. The kernel keeps part of it, so MemTotal
# reads below 8 GiB there (7.7 GiB measured): the bar is what such a machine reports, not 8 GiB.
MIN_MACHINE_GB=8
MIN_MEMTOTAL_MIB=7168
# Readiness is asked inside this stack's gateway container (stack_not_ready), not at a port of the
# host: whatever answers a host port may be another stack, and an overlay may publish this one
# elsewhere or not at all.
READY_WAIT_SECONDS="${AI_COUNCIL_QUICKSTART_READY_SECONDS:-300}"
# Where the machine's memory is read; a test points it at a file of its own.
MEMINFO="${AI_COUNCIL_QUICKSTART_MEMINFO:-/proc/meminfo}"

usage() {
    cat <<HELP
Usage: scripts/quickstart.sh [--registry REGISTRY] [--tag TAG] [--no-pull] | [--from-source]
                             [--tls-cert FILE --tls-key FILE] [--no-host-workers]

Installs AI Council from this checkout on prebuilt images, or with --from-source on images
built here from this checkout, and updates it when run again.
The first run asks three things — and a fourth when the address is not localhost — or reads
them from the environment, and writes them to infrastructure/.env; later runs ask nothing and
keep every value and secret there. With an address other than localhost it sets the preview
domain from that address and prints the wildcard DNS record workspace-task previews need.

Options:
  --registry REGISTRY  where the images live, e.g. registry.example.com/ai-council
                       (AI_COUNCIL_IMAGE_REGISTRY); needed on the first run
  --tag TAG            the release to run (AI_COUNCIL_IMAGE_TAG); needed on the first run,
                       and a new one on a later run is how you update
  --no-pull            the images are already on this host (docker load)
  --from-source        build every image of the stack here, from this clone of the
                       repository, instead of pulling prebuilt ones; images of other
                       vendors (PostgreSQL, Neo4j, ...) are still pulled. To update:
                       git pull, then the same command. Takes no --registry, --tag
                       or --no-pull
  --tls-cert FILE      serve the UI over HTTPS too: the fullchain PEM certificate ...
  --tls-key FILE       ... and its private key
  --no-host-workers    do not run chat, workspace tasks and the knowledge review here.
                       By default they run: three processes, as systemd user units of
                       your user — from this checkout, or built from what the stack serves
                       when there is no checkout. They need claude (signed in) and uv; a
                       first install without them stops before deploying anything. Later
                       runs keep them up to date. The workspace agent runs task code as
                       your user, and your user can use docker: whoever may start a
                       workspace task here gets that too. The choice is kept in .env
                       (AI_COUNCIL_HOST_WORKERS); --host-workers takes it back.
  -h, --help           this text

Answers for an unattended first run (otherwise asked, with the default in brackets):
  AIC_ADMIN_EMAIL      the administrator's e-mail          [admin@ai-council.local]
  AIC_PROJECTS_DIR     the directory with projects to analyse, mounted read-only
                                                           [\$HOME/ai-council/projects]
  AIC_UI_BASE_URL      the address browsers open AI Council on [http://localhost]
  AIC_PREVIEW_DOMAIN   the suffix workspace-task previews open under; a wildcard DNS
                       record *.DOMAIN must point at this host. Its default is
                       preview.<host of AIC_UI_BASE_URL> there; empty keeps previews on
                       this machine only (also the default for a localhost address)
The administrator's password is generated and printed at the end.
HELP
}

REGISTRY="${AI_COUNCIL_IMAGE_REGISTRY:-}"
TAG="${AI_COUNCIL_IMAGE_TAG:-}"
TLS_CERT=""
TLS_KEY=""
DEPLOY_ARGS=()
HOST_WORKERS=0
# on / off when an option asked for it; empty: the default, or what .env kept from an earlier choice.
HOST_WORKERS_ASKED=""
FROM_SOURCE=0
# The options that name prebuilt images: given with --from-source, they are refused.
IMAGE_OPTIONS=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --registry) [[ $# -ge 2 ]] || error "--registry needs a value"; REGISTRY="$2"; IMAGE_OPTIONS+=" $1"; shift 2 ;;
        --tag)      [[ $# -ge 2 ]] || error "--tag needs a value"; TAG="$2"; IMAGE_OPTIONS+=" $1"; shift 2 ;;
        --no-pull)  DEPLOY_ARGS+=(--no-pull); IMAGE_OPTIONS+=" $1"; shift ;;
        --from-source) FROM_SOURCE=1; shift ;;
        --tls-cert) [[ $# -ge 2 ]] || error "--tls-cert needs a file"; TLS_CERT="$2"; shift 2 ;;
        --tls-key)  [[ $# -ge 2 ]] || error "--tls-key needs a file"; TLS_KEY="$2"; shift 2 ;;
        --host-workers) HOST_WORKERS_ASKED=on; shift ;;
        --no-host-workers) HOST_WORKERS_ASKED=off; shift ;;
        -h|--help)  usage; exit 0 ;;
        *) error "unknown argument: $1 (see --help)" ;;
    esac
done

# The set scripts/install.sh unpacks carries the deploy engine and no service source.
HAS_SOURCE=0
[[ -d "$REPO_ROOT/services" ]] && HAS_SOURCE=1
if (( FROM_SOURCE )); then
    [[ -z "$IMAGE_OPTIONS" ]] || error "--from-source builds the images here, so it takes no${IMAGE_OPTIONS}"
    (( HAS_SOURCE )) || error "--from-source builds from a clone of the repository, and $REPO_ROOT holds
no service source: it is a release set unpacked by scripts/install.sh. Clone the repository and run
scripts/quickstart.sh --from-source there"
    DEPLOY_ARGS+=(--build)
fi

# --- The machine -------------------------------------------------------------
version_at_least() {
    [[ "$(printf '%s\n%s\n' "$2" "$1" | sort -V | head -1)" == "$2" ]]
}

check_machine() {
    [[ "$(uname -s)" == "Linux" ]] || warn "only Linux is checked; on $(uname -s) you are on your own"
    command -v docker >/dev/null || error "docker not found — install Docker Engine with the compose plugin:
  https://docs.docker.com/engine/install/"
    docker info >/dev/null 2>&1 || error "the Docker daemon does not answer — start it, or add your user
to the docker group (sudo usermod -aG docker \$USER, then log in again)"
    local compose_version
    compose_version="$(docker compose version --short 2>/dev/null || true)"
    compose_version="${compose_version#v}"
    [[ -n "$compose_version" ]] || error "Docker Compose v2 not found (the docker-compose-plugin package)"
    version_at_least "$compose_version" "$MIN_COMPOSE" \
        || error "Docker Compose $compose_version is older than $MIN_COMPOSE, which this stack needs"
    command -v python3 >/dev/null || error "python3 not found — the .env writer and the store gates need it"
    local memory_kib
    memory_kib="$(sed -n 's/^MemTotal: *\([0-9]*\) kB$/\1/p' "$MEMINFO" 2>/dev/null || true)"
    if [[ -n "$memory_kib" ]] && (( memory_kib < MIN_MEMTOTAL_MIB * 1024 )); then
        warn "this machine has $((memory_kib / 1024)) MiB of memory; the stack wants a machine of $MIN_MACHINE_GB GB or more"
    fi
}

# --- .env ----------------------------------------------------------------------
# The one writer of .env is env_reconcile.py; the value travels on stdin.
set_env() {
    printf '%s' "$2" | python3 "$REPO_ROOT/scripts/env_reconcile.py" set "$1" --env-file "$ENV_FILE" >/dev/null
}
get_env() {
    [[ -f "$ENV_FILE" ]] || return 0
    sed -nE "s|^${1}=(.*)|\1|p" "$ENV_FILE" 2>/dev/null | tail -1
}

ask() {
    local var="$1" label="$2" default="$3" override="AIC_$1" value=""
    if [[ -n "${!override:-}" ]]; then
        printf -v "$var" '%s' "${!override}"
    elif [[ -t 0 ]]; then
        read -r -p "$label [$default]: " value || value=""
        printf -v "$var" '%s' "${value:-$default}"
    else
        printf -v "$var" '%s' "$default"
    fi
}

# The UI address answers the preview question: preview.<host>, or nothing for an IP address
# (a wildcard DNS name cannot be built from one). Prints scheme, host, kind and the derived
# suffix, tab-separated.
preview_facts() {
    python3 - "$1" <<'PY'
import ipaddress
import sys
from urllib.parse import urlsplit

raw = sys.argv[1].strip()
parts = urlsplit(raw if "://" in raw else "http://" + raw)
host = (parts.hostname or "").strip().lower().rstrip(".")
scheme = (parts.scheme or "http").lower()
if not host:
    kind, derived = "none", ""
elif host == "localhost" or host.endswith(".localhost"):
    kind, derived = "local", ""
else:
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        kind, derived = "name", f"preview.{host}"
    else:
        kind, derived = ("local", "") if address.is_loopback else ("ip", "")
print(f"{scheme}\t{host}\t{kind}\t{derived}")
PY
}

valid_preview_domain() {
    [[ "$1" =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$ ]]
}

# Sets the preview domain the UI address implies and says which DNS record a remote server
# needs. Localhost keeps the stack default; an empty answer or an IP address leaves previews
# on this machine and says how to enable them.
write_preview_values() {
    local UI_SCHEME="$1" UI_HOST="$2" HOST_KIND="$3" PREVIEW_DOMAIN="$4"
    if [[ -n "$PREVIEW_DOMAIN" && "$PREVIEW_DOMAIN" != "preview.localhost" && "$PREVIEW_DOMAIN" != *.localhost ]]; then
        set_env AI_COUNCIL_PREVIEW_DOMAIN "$PREVIEW_DOMAIN"
        local tls_note=""
        if [[ "$UI_SCHEME" == https ]]; then
            tls_note=" The preview opens in its own tab from an HTTPS page; the preview embedded in the page needs preview TLS (acme with a DNS provider token — infrastructure/.env.example)."
        fi
        log "Workspace task previews: add the DNS record *.${PREVIEW_DOMAIN} (A/AAAA) pointing at this host; previews open at http://<task>.${PREVIEW_DOMAIN}:8081/ from another machine.${tls_note}"
    elif [[ "$HOST_KIND" == ip ]]; then
        warn "workspace task previews stay on this machine: ${UI_HOST} is an IP address, and a preview URL needs a DNS name. Set AI_COUNCIL_PREVIEW_DOMAIN=preview.<your-domain> (a wildcard DNS record *.preview.<your-domain> pointing at this host) and run this command again."
    elif [[ "$HOST_KIND" == name || "$HOST_KIND" == none ]]; then
        local example="preview.<your-domain>"
        [[ "$HOST_KIND" == name ]] && example="preview.${UI_HOST}"
        warn "workspace task previews stay on this machine. To open them from another machine, set AI_COUNCIL_PREVIEW_DOMAIN (for example ${example}) and add the DNS record *.${example} (A/AAAA) pointing at this host."
    fi
}

first_values() {
    local ADMIN_EMAIL PROJECTS_DIR UI_BASE_URL scheme=http
    local UI_SCHEME UI_HOST HOST_KIND PREVIEW_DEFAULT PREVIEW_DOMAIN=""
    [[ -n "$TLS_CERT" ]] && scheme=https
    ask ADMIN_EMAIL "Administrator e-mail" "admin@ai-council.local"
    ask PROJECTS_DIR "Directory with projects to analyse (absolute path)" "$HOME/ai-council/projects"
    ask UI_BASE_URL "Address browsers open AI Council on" "$scheme://localhost"
    [[ "$PROJECTS_DIR" == /* ]] || error "the projects directory must be an absolute path: $PROJECTS_DIR"
    mkdir -p "$PROJECTS_DIR"
    IFS=$'\t' read -r UI_SCHEME UI_HOST HOST_KIND PREVIEW_DEFAULT < <(preview_facts "$UI_BASE_URL")
    if [[ "$HOST_KIND" == name || "$HOST_KIND" == ip || -n "${AIC_PREVIEW_DOMAIN:-}" ]]; then
        ask PREVIEW_DOMAIN \
            "Preview domain for workspace tasks (a wildcard DNS record *.DOMAIN must point at this host; empty keeps previews on this machine)" \
            "$PREVIEW_DEFAULT"
    fi
    PREVIEW_DOMAIN="$(printf '%s' "$PREVIEW_DOMAIN" | tr '[:upper:]' '[:lower:]')"
    PREVIEW_DOMAIN="${PREVIEW_DOMAIN%.}"
    if [[ -n "$PREVIEW_DOMAIN" ]] && ! valid_preview_domain "$PREVIEW_DOMAIN"; then
        error "the preview domain must be a DNS name like preview.example.com, got: $PREVIEW_DOMAIN"
    fi
    set_env AI_COUNCIL_SEED_ADMIN_EMAIL "$ADMIN_EMAIL"
    set_env AI_COUNCIL_SEED_ADMIN_PASSWORD "$(python3 -c 'import secrets; print(secrets.token_urlsafe(16))')"
    set_env AI_COUNCIL_PROJECTS_DIR "$PROJECTS_DIR"
    set_env AI_COUNCIL_UI_BASE_URL "${UI_BASE_URL%/}"
    write_preview_values "$UI_SCHEME" "$UI_HOST" "$HOST_KIND" "$PREVIEW_DOMAIN"
}

write_env() {
    if [[ ! -f "$ENV_FILE" ]]; then
        log "Creating $ENV_FILE (infrastructure/.env.example explains every variable)"
        ( umask 077; printf '%s\n' "# AI Council settings, written by scripts/quickstart.sh and scripts/deploy-stack.sh." \
            "# Every variable is explained in infrastructure/.env.example." > "$ENV_FILE" )
    fi
    if [[ -z "$(get_env AI_COUNCIL_SEED_ADMIN_PASSWORD)" ]]; then
        first_values
    else
        log "Keeping $ENV_FILE as it is: an existing install — this run updates it"
    fi
    if (( ! FROM_SOURCE )); then
        local or_source=""
        (( HAS_SOURCE )) && or_source=", or build the images here with --from-source"
        [[ -n "$REGISTRY" ]] && set_env AI_COUNCIL_IMAGE_REGISTRY "$REGISTRY"
        [[ -n "$TAG" ]] && set_env AI_COUNCIL_IMAGE_TAG "$TAG"
        [[ -n "$(get_env AI_COUNCIL_IMAGE_REGISTRY)" ]] \
            || error "no image registry — pass --registry (or set AI_COUNCIL_IMAGE_REGISTRY)$or_source"
        [[ -n "$(get_env AI_COUNCIL_IMAGE_TAG)" ]] \
            || error "no release tag — pass --tag (or set AI_COUNCIL_IMAGE_TAG)$or_source"
    fi
    if [[ -n "$TLS_CERT" ]]; then
        set_env AI_COUNCIL_UI_TLS_CERT "$(cd "$(dirname "$TLS_CERT")" && pwd)/$(basename "$TLS_CERT")"
        set_env AI_COUNCIL_UI_TLS_KEY "$(cd "$(dirname "$TLS_KEY")" && pwd)/$(basename "$TLS_KEY")"
    fi
}

# --- The overlays the stack is deployed with -------------------------------------
# deploy-stack.sh reads infrastructure/stack-compose-files; a line is added once. The one line ever
# taken out is the images overlay's, when an install on prebuilt images moves to --from-source.
unlist_overlay() {
    [[ -f "$STACK_FILES_LIST" ]] && grep -qx "$1" "$STACK_FILES_LIST" || return 0
    grep -vx "$1" "$STACK_FILES_LIST" > "$STACK_FILES_LIST.new" || true
    mv "$STACK_FILES_LIST.new" "$STACK_FILES_LIST"
}

list_overlay() {
    if [[ ! -f "$STACK_FILES_LIST" ]]; then
        printf '%s\n' "# The compose files the stack is deployed with beyond docker-compose.yml," \
            "# one per line; written by scripts/quickstart.sh, read by scripts/deploy-stack.sh." > "$STACK_FILES_LIST"
    fi
    grep -qx "$1" "$STACK_FILES_LIST" || echo "$1" >> "$STACK_FILES_LIST"
}

# What is not ready yet, set by wait_ready for the message that stops the command.
NOT_READY=""

# "Up" is said only when the gateway answers AND every service behind it accepts connections: the
# gateway alone answered ten seconds before the orchestrator listened (clean VM, 2026-12-01), and
# Start Analysis in that window answered 503.
# The window is read off the clock: one probe can take tens of seconds, so counting the pauses
# alone stretched 300 s to about 23 minutes.
wait_ready() {
    local deadline=$((SECONDS + READY_WAIT_SECONDS)) switched_off
    log "Waiting for AI Council and the services behind its gateway (up to ${READY_WAIT_SECONDS}s)"
    switched_off=$(stack_switched_off --project-directory "$STACK_DIR" "${STACK_FILES[@]}" | paste -sd, - | sed 's/,/, /g')
    [[ -z "$switched_off" ]] || log "Not waited for — this stack does not run them: $switched_off"
    while :; do
        NOT_READY=$(stack_not_ready --project-directory "$STACK_DIR" "${STACK_FILES[@]}") && return 0
        [[ -n "$NOT_READY" ]] || NOT_READY="api-gateway (its container did not answer)"
        (( SECONDS < deadline )) || return 1
        sleep 5
    done
}

# --- Run -----------------------------------------------------------------------------
if [[ -n "$TLS_CERT" || -n "$TLS_KEY" ]]; then
    [[ -f "$TLS_CERT" && -f "$TLS_KEY" ]] || error "--tls-cert and --tls-key need both files, and both must exist"
fi
# Whether this run starts the host processes, decided before anything is deployed. Asked for, and on
# a first install by default, what they need stops the command. On an update an image update is not
# held up by them: they are left as they are, and it is said. Units another checkout of this user
# installed are taken over only when asked for here.
decide_host_workers() {
    local kept owner
    kept="$(get_env AI_COUNCIL_HOST_WORKERS)"
    owner="$(host_workers_owner)"
    if [[ "$HOST_WORKERS_ASKED" == off ]] || [[ -z "$HOST_WORKERS_ASKED" && "$kept" == off ]]; then
        return 0
    elif [[ "$HOST_WORKERS_ASKED" == on ]]; then
        host_workers_check || error "$HOST_WORKERS_PROBLEM"
    elif [[ -n "$owner" && "$owner" != "$REPO_ROOT" ]]; then
        warn "the host processes run from $owner and are left there; to run them from here: --host-workers"
        return 0
    elif [[ -z "$(get_env AI_COUNCIL_SEED_ADMIN_PASSWORD)" ]]; then
        host_workers_check || error "$HOST_WORKERS_PROBLEM
Chat, workspace tasks and the knowledge review run on them. To install without those, add --no-host-workers"
    elif ! host_workers_check; then
        warn "the host processes are not started or updated: $HOST_WORKERS_PROBLEM"
        return 0
    fi
    HOST_WORKERS=1
}

check_machine
decide_host_workers
write_env
[[ -z "$HOST_WORKERS_ASKED" ]] || set_env AI_COUNCIL_HOST_WORKERS "$HOST_WORKERS_ASKED"
if [[ "$HOST_WORKERS_ASKED" == off ]] && host_workers_installed; then
    host_workers_stop
fi
if (( FROM_SOURCE )); then
    unlist_overlay "$IMAGES_OVERLAY"
else
    list_overlay "$IMAGES_OVERLAY"
fi
[[ -n "$TLS_CERT" ]] && list_overlay "$TLS_OVERLAY"

if (( FROM_SOURCE )); then
    log "Deploying this checkout, its images built here from source ($(git -C "$REPO_ROOT" log -1 --format='%h %s' 2>/dev/null || echo "not a git checkout"))"
else
    log "Deploying release $(get_env AI_COUNCIL_IMAGE_TAG) from $(get_env AI_COUNCIL_IMAGE_REGISTRY)"
fi
set +e
bash "$REPO_ROOT/scripts/deploy-stack.sh" "${DEPLOY_ARGS[@]+"${DEPLOY_ARGS[@]}"}"
deploy_rc=$?
set -e
# 4: the stack is up and a one-shot it declares did not connect — said above, and kept as the code.
(( deploy_rc == 0 || deploy_rc == 4 )) || error "the deploy stopped (read the lines above). Fix what they name and run
scripts/quickstart.sh again: .env and the data are kept."

stack_listed_files "$STACK_DIR" || error "$STACK_FILES_FAILURE"
wait_ready || error "AI Council did not become ready within ${READY_WAIT_SECONDS}s. Not accepting connections yet:
  ${NOT_READY//$'\n'/$'\n'  }
look at: docker compose --project-directory infrastructure ${STACK_FILES[*]} ps -a"

if (( HOST_WORKERS )); then
    host_workers_run
fi

base_url="$(get_env AI_COUNCIL_UI_BASE_URL)"
log "AI Council is up."
echo
echo "  Open:          ${base_url:-http://localhost}/"
echo "  Administrator: $(get_env AI_COUNCIL_SEED_ADMIN_EMAIL) / $(get_env AI_COUNCIL_SEED_ADMIN_PASSWORD)"
echo "  Settings:      $ENV_FILE"
# A set unpacked by scripts/install.sh has no checkout: its update unpacks the next release's set.
# A source install takes its update from git, and every later run names --from-source again.
SOURCE_OPTION=""
(( FROM_SOURCE )) && SOURCE_OPTION=" --from-source"
if (( FROM_SOURCE )); then
    echo "  Update:        git pull, then scripts/quickstart.sh --from-source"
elif [[ -e "$REPO_ROOT/.git" ]]; then
    echo "  Update:        scripts/quickstart.sh --tag <new release>"
else
    echo "  Update:        $REPO_ROOT/scripts/install.sh --tag <new release>"
fi
if (( HOST_WORKERS )); then
    echo "  Host processes: systemctl --user status ${HOST_WORKER_UNITS[*]} $HOST_AGENT_UNIT"
    echo "                  whether they answer: System health, ${base_url:-http://localhost}/admin/system-health"
elif [[ -e "$REPO_ROOT/.git" ]]; then
    echo "  Chat, workspace tasks, knowledge review: scripts/quickstart.sh${SOURCE_OPTION} --host-workers"
else
    echo "  Chat, workspace tasks, knowledge review: $REPO_ROOT/scripts/install.sh --host-workers"
fi
exit "$deploy_rc"
